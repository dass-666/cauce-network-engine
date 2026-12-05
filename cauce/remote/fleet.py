"""E27 · Coordinación de varios domicilios: ubicaciones, restricciones GLOBALES por servicio y registro de operaciones.

Jerarquía que representa Cauce Central::

    Ubicación autorizada (domicilio)  ->  Nodos (equipos con el agente)  ->  Conexiones físicas  ->  Servicios permitidos

Tres piezas, cada una con su archivo en la carpeta del coordinador (sin credenciales):

- ``LocationRegistry`` (``locations.json``): domicilios con la autorización EXPLÍCITA de su propietario (quién, cuándo,
  referencia del documento, servicios permitidos y caducidad). Un nodo de una ubicación retirada, caducada o sin ese
  servicio permitido no recibe consultas.
- ``ServiceGuard`` (``service_guard.json``): límites y bloqueos por SERVICIO consultado, comunes a todos los nodos y
  conexiones. Si un servicio responde 403/429/CAPTCHA/cuota en CUALQUIER nodo, queda bloqueado para TODOS hasta que
  pase la pausa o una persona lo levante: otra conexión u otro domicilio nunca continúan esa operación.
- ``OperationLedger`` (``operations.jsonl``): cada consulta con su identificador. Un identificador ya usado no se
  vuelve a enviar. Una operación con resultado desconocido queda INCIERTA y solo se concilia LEYENDO los resultados
  del nodo (nunca reenviándola); si no aparece, la resuelve una persona.
"""
from __future__ import annotations

import collections
import contextlib
import json
import os
import re
import threading
import time
from typing import Any, Callable, Optional

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
# servicio = nombre declarado en el nodo (``service``) o, si no lo declara, el NOMBRE DEL EQUIPO de destino
SERVICE_RE = re.compile(r"^(\*|[a-z0-9]([a-z0-9.:_-]{0,251}[a-z0-9])?)$")
RESTRICTION_OUTCOMES = {"blocked_by_target", "captcha", "quota_exhausted", "rejected_by_service"}
RESTRICTION_CODES = {"target_cooling_down"}          # el nodo ya está en pausa para ese destino
# E27.1: NO hay límites por defecto para EJECUTAR. Cada servicio necesita límites DECLARADOS con la referencia de la
# autorización real del servicio (quién lo permite y en qué condiciones). Sin ellos, el servicio no se consulta.
LIMIT_BOUNDS = {"per_minute": (1, 600), "min_interval_s": (0.0, 3600.0), "max_concurrent": (1, 16),
                "block_pause_s": (60.0, 7 * 86400.0)}
LEASE_TTL_S = 120.0          # un permiso de ejecución que nadie libera (proceso caído) caduca solo
GUARD_SCHEMA = 2
LEDGER_FINAL = ("ok", "failed", "blocked", "uncertain", "resolved")


class FleetError(Exception):
    def __init__(self, code: str, message: str, status: int = 409, extra: Optional[dict] = None):
        super().__init__(message)
        self.code, self.message, self.status, self.extra = code, message, status, extra or {}


def _write_json(path: str, doc: Any) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    for i in range(10):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:          # Windows: otro proceso lo está leyendo en ese instante
            if i == 9:
                raise
            time.sleep(0.1)


def _read_json(path: str, default: Any) -> Any:
    """Lectura tolerante: SOLO para vistas. Lo que decide si se consulta usa ``_read_json_strict``."""
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


class StateInvalid(Exception):
    """Un archivo de estado existe pero no se puede leer o está dañado: nunca se toma como «vacío»."""


def _read_json_strict(path: str, default: Any) -> Any:
    """``default`` solo si el archivo NO existe. Ilegible o dañado -> StateInvalid (falla cerrado)."""
    try:
        with open(path, encoding="utf-8") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return default
    except OSError as e:
        raise StateInvalid(f"no se puede leer {os.path.basename(path)}: {type(e).__name__}") from e
    try:
        return json.loads(raw)
    except ValueError as e:
        raise StateInvalid(f"{os.path.basename(path)} está dañado (JSON inválido)") from e


@contextlib.contextmanager
def _file_lock(path: str, timeout_s: float = 10.0):
    """Candado ENTRE PROCESOS (publicador, línea de órdenes, otra copia del coordinador) sobre ``path``."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + timeout_s
        if os.name == "nt":
            import msvcrt
            while True:
                try:
                    os.lseek(fd, 0, 0)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.02)
        else:
            import fcntl
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.01)
        try:
            yield
        finally:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _clean(text: Any, n: int) -> str:
    t = " ".join(str(text or "").split())[:n]
    if any(ord(c) < 32 for c in t):
        raise FleetError("invalid_text", "Solo texto", 400)
    return t


# ============================================================================ ubicaciones
class LocationRegistry:
    def __init__(self, data_dir: str, clock: Callable[[], float] = time.time):
        self.path = os.path.join(data_dir, "locations.json")
        self.clock = clock
        self._lock = threading.Lock()

    def _all(self) -> dict[str, dict[str, Any]]:
        """Ilegible o dañado -> FleetError: nunca se sobrescribe ni se toma como «sin domicilios»."""
        try:
            d = _read_json_strict(self.path, {})
        except StateInvalid as e:
            raise FleetError("locations_state_invalid", f"Registro de domicilios inutilizable: {e}. No se ejecuta "
                             "ninguna consulta hasta recuperarlo.", 503) from e
        if not isinstance(d, dict) or not isinstance(d.get("locations", []), list):
            raise FleetError("locations_state_invalid", "Registro de domicilios con formato inválido", 503)
        return {x["id"]: x for x in (d.get("locations") or []) if isinstance(x, dict) and x.get("id")}

    def _save(self, locs: dict[str, dict[str, Any]]) -> None:
        _write_json(self.path, {"version": 1, "locations": list(locs.values())})

    def add(self, loc_id: str, name: str, authorized_by: str, authorization_ref: str, services: list[str],
            expires_at: Optional[float] = None, note: str = "", actor: str = "") -> dict[str, Any]:
        if not ID_RE.match(loc_id or ""):
            raise FleetError("invalid_id", "Identificador de ubicación inválido (2-32: minúsculas, dígitos, '-' o '_')", 400)
        if not _clean(authorized_by, 80) or not _clean(authorization_ref, 120):
            raise FleetError("authorization_required",
                             "Hace falta la autorización EXPLÍCITA del propietario: quién autoriza y la referencia del "
                             "documento o mensaje (no se registra un domicilio sin ella)", 400)
        if not isinstance(services, list) or not services or any(not SERVICE_RE.match(str(s)) for s in services):
            raise FleetError("invalid_services", "Indique los servicios permitidos en esta ubicación (lista de nombres)", 400)
        with self._lock:
            locs = self._all()
            if loc_id in locs and locs[loc_id].get("status") == "activa":
                raise FleetError("exists", "Esa ubicación ya está registrada", 409)
            rec = {"id": loc_id, "name": _clean(name, 60) or loc_id, "status": "activa",
                   "authorization": {"by": _clean(authorized_by, 80), "ref": _clean(authorization_ref, 120),
                                     "at": round(self.clock(), 3), "recorded_by": _clean(actor, 60),
                                     "expires_at": float(expires_at) if expires_at else None},
                   "services": sorted(set(services)), "note": _clean(note, 200), "created_at": round(self.clock(), 3)}
            locs[loc_id] = rec
            self._save(locs)
        return rec

    def retire(self, loc_id: str, reason: str, actor: str = "") -> dict[str, Any]:
        with self._lock:
            locs = self._all()
            if loc_id not in locs:
                raise FleetError("unknown_location", "Ubicación no registrada", 404)
            locs[loc_id].update(status="retirada", retired_at=round(self.clock(), 3), retired_reason=_clean(reason, 200),
                                retired_by=_clean(actor, 60))
            self._save(locs)
            return locs[loc_id]

    def get(self, loc_id: Optional[str]) -> Optional[dict[str, Any]]:
        return self._all().get(loc_id) if loc_id else None

    def list(self) -> list[dict[str, Any]]:
        try:
            return list(self._all().values())
        except FleetError:
            return []                                   # vista: el fallo se ve en ``state_error``

    def state_error(self) -> Optional[str]:
        try:
            self._all()
            return None
        except FleetError as e:
            return e.message

    def permits(self, loc_id: Optional[str], services: Any) -> tuple[bool, str]:
        """¿Puede un nodo de esta ubicación EJECUTAR consultas a ese servicio? E27.1: un nodo sin domicilio registrado
        (p. ej. un agente anterior) sigue SUPERVISÁNDOSE (/ping, /info), pero no recibe consultas: no se conceden
        permisos de ejecución por defecto. ``services``: un nombre o la lista de claves del destino (todas deben estar
        permitidas)."""
        if not loc_id:
            return False, ("nodo sin domicilio autorizado: solo supervisión. Asígnele un domicilio registrado con la "
                           "autorización de su propietario para que ejecute consultas")
        try:
            loc = self.get(loc_id)
        except FleetError as e:
            return False, e.message
        services = [services] if isinstance(services, str) else list(services)
        if not loc:
            return False, "ubicación desconocida"
        if loc.get("status") != "activa":
            return False, "ubicación retirada"
        exp = (loc.get("authorization") or {}).get("expires_at")
        if exp and self.clock() > float(exp):
            return False, "autorización del propietario caducada"
        allowed = loc.get("services") or []
        if "*" not in allowed and not any(x in allowed for x in services):
            return False, f"el servicio {services[0]} no está permitido en esta ubicación"
        return True, "ok"


# ============================================================================ restricciones globales por servicio
class ServiceGuard:
    """Restricciones y límites GLOBALES por servicio, compartidos por todos los nodos, conexiones y PROCESOS.

    E27.1 (falla cerrado):
    - El estado vive SOLO en ``service_guard.json`` y cada decisión lo relee bajo un candado entre procesos: dos
      coordinadores (publicador y línea de órdenes) ven los mismos bloqueos, cupos y consultas en curso.
    - Archivo ilegible, dañado, de formato desconocido, o ausente cuando el coordinador ya tenía historial ->
      NINGUNA consulta hasta que una persona lo recupere (``repair``), y aun así quedan en pausa general.
    - Un error al GUARDAR también bloquea: no se ejecuta nada cuyo bloqueo o cupo no conste en disco.
    - Una restricción (403/429/CAPTCHA/cuota) se registra ANTES de liberar el permiso de ejecución.
    - Un servicio sin límites DECLARADOS (con la referencia de su autorización) no se consulta.
    - Las claves de un destino son su servicio declarado Y su equipo de destino: cambiar el nombre declarado, el nodo,
      la conexión o la identidad no esquiva un bloqueo.
    """

    def __init__(self, data_dir: str, clock: Callable[[], float] = time.time, limits: Optional[dict] = None,
                 history_marker: Optional[str] = None):
        self.path = os.path.join(data_dir, "service_guard.json")
        self._lock_path = self.path + ".lock"
        self._history_marker = history_marker
        self.clock = clock
        self._lock = threading.Lock()
        self.counters: dict[str, int] = collections.defaultdict(int)
        self.invalid: Optional[str] = None
        # Un fallo al GUARDAR deja este proceso bloqueado aunque luego el disco vuelva: lo que no constó en disco (un
        # bloqueo, un cupo) ya no se puede garantizar. Solo lo levanta una persona con ``repair``.
        self._sticky: Optional[str] = None
        self._code_limits = {k: self._check_limits(k, v, "programa", "límites fijados por el programa (pruebas)")
                             for k, v in (limits or {}).items()}
        try:
            # Si no existe y no hay historial, se crea YA: así un borrado posterior siempre se delata.
            with self._state(write=not os.path.exists(self.path)):
                pass
        except FleetError:
            pass                                   # queda en self.invalid; las vistas lo muestran

    # ------------------------------------------------------------------ estado en disco
    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"schema": GUARD_SCHEMA, "blocks": {}, "paused_all": None, "limits": {}, "recent": {}, "leases": {}}

    def _load(self) -> dict[str, Any]:
        if not os.path.exists(self.path):
            if self._history_marker and os.path.exists(self._history_marker) and os.path.getsize(self._history_marker) > 0:
                raise StateInvalid("service_guard.json no existe pero el coordinador ya tiene historial de operaciones "
                                   "(¿borrado?): se perderían restricciones")
            return self._empty()
        d = _read_json_strict(self.path, None)
        if not isinstance(d, dict):
            raise StateInvalid("service_guard.json con formato inválido")
        if d.get("schema") is None and d.get("version") == 1:          # formato E27 (antes de E27.1): se conserva
            d = {**self._empty(), "blocks": d.get("blocks") or {}, "paused_all": d.get("paused_all"),
                 "limits": {k: {**v, "authorization_ref": v.get("authorization_ref") or "migrado de E27",
                                "declared_by": v.get("declared_by") or "migración"}
                            for k, v in (d.get("limits") or {}).items() if isinstance(v, dict)}}
        if d.get("schema") != GUARD_SCHEMA:
            raise StateInvalid(f"service_guard.json de un formato desconocido ({d.get('schema')})")
        for k, typ in (("blocks", dict), ("limits", dict), ("recent", dict), ("leases", dict)):
            if not isinstance(d.get(k), typ):
                raise StateInvalid(f"service_guard.json: «{k}» inválido")
        if d.get("paused_all") is not None and not isinstance(d["paused_all"], dict):
            raise StateInvalid("service_guard.json: «paused_all» inválido")
        return d

    @contextlib.contextmanager
    def _state(self, write: bool = True):
        """Candado del hilo + candado entre procesos; relee, deja modificar y guarda. Cualquier fallo -> FleetError."""
        with self._lock:
            try:
                with _file_lock(self._lock_path):
                    st = self._load()
                    self.invalid = self._sticky
                    if self._sticky and write:
                        raise FleetError("guard_storage_failed", f"Estado de restricciones sin garantías ({self._sticky}): "
                                         "no se consulta hasta que una persona lo recupere.", 503)
                    yield st
                    if write:
                        try:
                            _write_json(self.path, st)
                        except OSError as e:
                            self.invalid = self._sticky = f"no se pudo guardar service_guard.json ({type(e).__name__})"
                            raise FleetError("guard_storage_failed", "No se pudo guardar el estado de restricciones: "
                                             "no se ejecuta nada sin que conste en disco.", 503) from e
            except StateInvalid as e:
                self.invalid = str(e)
                self.counters["refused_invalid"] += 1
                raise FleetError("guard_state_invalid", f"Estado de restricciones inutilizable: {e}. Ninguna consulta "
                                 "hasta recuperarlo (Conexiones → «Recuperar estado de restricciones»).", 503) from e
            except OSError as e:                     # el candado entre procesos o la lectura fallaron
                self.invalid = f"candado o lectura de service_guard.json: {type(e).__name__}"
                raise FleetError("guard_storage_failed", "Estado de restricciones no accesible: no se consulta.", 503) from e

    # ------------------------------------------------------------------ límites declarados
    @staticmethod
    def _check_limits(service: str, lim: Any, actor: str, authorization_ref: str) -> dict[str, Any]:
        if not SERVICE_RE.match(str(service or "")) or service == "*":
            raise FleetError("invalid_service", "Nombre de servicio inválido", 400)
        if not isinstance(lim, dict) or set(lim) - set(LIMIT_BOUNDS) - {"authorization_ref", "declared_by", "at"}:
            raise FleetError("invalid_limits", f"Límites: {', '.join(LIMIT_BOUNDS)}", 400)
        out: dict[str, Any] = {}
        for k, (lo, hi) in LIMIT_BOUNDS.items():
            if k not in lim:
                raise FleetError("invalid_limits", f"Falta el límite «{k}» (todos son obligatorios)", 400)
            v = float(lim[k])
            if not lo <= v <= hi:
                raise FleetError("invalid_limits", f"{k} entre {lo} y {hi}", 400)
            out[k] = int(v) if isinstance(lo, int) else v
        ref = _clean(lim.get("authorization_ref") or authorization_ref, 160)
        if not ref:
            raise FleetError("authorization_required", "Indique la referencia de la autorización del servicio (quién "
                             "permite consultarlo y con qué límites)", 400)
        return {**out, "authorization_ref": ref, "declared_by": _clean(lim.get("declared_by") or actor, 60)}

    def set_limits(self, service: str, limits: dict[str, Any], authorization_ref: str, actor: str) -> dict[str, Any]:
        rec = self._check_limits(service, limits, actor, authorization_ref)
        rec["at"] = round(self.clock(), 3)
        with self._state() as st:
            st["limits"][service] = rec
        return rec

    def limits_for(self, service: str, st: Optional[dict] = None) -> Optional[dict[str, Any]]:
        if service in self._code_limits:
            return self._code_limits[service]
        if st is None:
            try:
                with self._state(write=False) as cur:
                    st = cur
            except FleetError:
                return None
        return st["limits"].get(service)

    # ------------------------------------------------------------------ decisiones
    @staticmethod
    def _keys(service: Any) -> list[str]:
        keys = [service] if isinstance(service, str) else [k for k in service if k]
        return list(dict.fromkeys(keys))

    def _active_block(self, st: dict, keys: list[str], now: float) -> Optional[tuple[str, dict]]:
        for k in keys:
            b = st["blocks"].get(k)
            if b and (b.get("until") is None or b["until"] > now):
                return k, b
        return None

    def admit(self, service: Any) -> str:
        """Reserva UN permiso de ejecución para el destino (``service``: su clave o la lista de claves; la primera es
        la que lleva los límites). Devuelve el identificador del permiso; lanza FleetError si no procede."""
        keys = self._keys(service)
        primary = keys[0]
        now = self.clock()
        with self._state() as st:
            if st["paused_all"]:
                self.counters["refused_paused"] += 1
                raise FleetError("paused", f"Consultas pausadas por {st['paused_all'].get('by') or 'el operador'}: "
                                           f"{st['paused_all'].get('reason') or ''}".strip(), 409)
            hit = self._active_block(st, keys, now)
            if hit:
                k, b = hit
                self.counters["refused_restricted"] += 1
                raise FleetError("service_restricted",
                                 f"El servicio {k} está RESTRINGIDO ({b.get('reason')}, visto en {b.get('node_id')}"
                                 f"{'/' + b['link_id'] if b.get('link_id') else ''}). No se consulta desde ningún nodo "
                                 "ni conexión hasta que pase la pausa o una persona lo levante.", 409,
                                 {"service": k, "until": b.get("until")})
            for k in keys:                                   # pausas ya vencidas: se retiran
                b = st["blocks"].get(k)
                if b and b.get("until") is not None and b["until"] <= now:
                    st["blocks"].pop(k, None)
            lim = self.limits_for(primary, st)
            if not lim:
                self.counters["refused_undeclared"] += 1
                raise FleetError("service_limits_undeclared",
                                 f"El servicio {primary} no tiene límites declarados con la referencia de su "
                                 "autorización: no se consulta (Conexiones → límites del servicio).", 409,
                                 {"service": primary})
            recent = [t for t in st["recent"].get(primary, []) if now - t <= 60]
            leases = {lid: exp for lid, exp in (st["leases"].get(primary) or {}).items() if exp > now}
            if len(recent) >= int(lim["per_minute"]):
                self.counters["refused_rate"] += 1
                raise FleetError("service_rate_limited", f"Límite GLOBAL del servicio {primary}: {lim['per_minute']}/min "
                                                         "entre todos los nodos", 429,
                                 {"retry_after_s": round(60 - (now - recent[0]), 1)})
            gap = float(lim["min_interval_s"]) - (now - (recent[-1] if recent else -1e18))
            if gap > 0:
                self.counters["refused_rate"] += 1
                raise FleetError("service_rate_limited", f"Intervalo mínimo GLOBAL del servicio {primary}", 429,
                                 {"retry_after_s": round(gap, 1)})
            if len(leases) >= int(lim["max_concurrent"]):
                self.counters["refused_busy"] += 1
                raise FleetError("service_busy", f"Ya hay {len(leases)} consulta(s) en curso a {primary}", 429,
                                 {"retry_after_s": 1.0})
            lease = f"{os.getpid()}-{threading.get_ident()}-{now:.6f}"
            leases[lease] = now + LEASE_TTL_S
            recent.append(now)
            st["recent"][primary] = recent
            st["leases"][primary] = leases
            self.counters["admitted"] += 1
            return lease

    def release(self, service: Any, lease: Optional[str] = None) -> None:
        primary = self._keys(service)[0]
        try:
            with self._state() as st:
                ls = st["leases"].get(primary) or {}
                if lease:
                    ls.pop(lease, None)
                elif ls:
                    ls.pop(next(iter(ls)))
                st["leases"][primary] = ls
        except FleetError:
            pass                       # el permiso caduca solo (LEASE_TTL_S); el estado inválido ya bloquea

    def note(self, service: Any, outcome: Optional[str], node_id: str, link_id: Optional[str] = None,
             retry_after: Optional[float] = None, http_status: Optional[int] = None) -> Optional[dict[str, Any]]:
        """Registra el resultado. Una restricción bloquea TODAS las claves del destino para TODA la flota. Si no se
        puede guardar, lanza FleetError (el estado queda inválido y nada más se consulta)."""
        if outcome not in RESTRICTION_OUTCOMES and http_status not in (403, 429):
            return None
        keys = self._keys(service)
        now = self.clock()
        with self._state() as st:
            lim = self.limits_for(keys[0], st) or {"block_pause_s": 900.0}
            pause = max(float(lim["block_pause_s"]), float(retry_after or 0))
            b = {"reason": f"{outcome}" + (f" HTTP {http_status}" if http_status else ""), "node_id": node_id,
                 "link_id": link_id, "at": round(now, 3), "until": round(now + pause, 3), "by": "automatica",
                 "keys": keys}
            for k in keys:
                prev = st["blocks"].get(k)
                if not prev or (prev.get("until") or 0) < b["until"]:
                    st["blocks"][k] = b
            self.counters["blocks"] += 1
        return b

    def lift(self, service: str, actor: str) -> None:
        with self._state() as st:
            b = st["blocks"].pop(service, None)
            for k in (b or {}).get("keys") or []:         # se levanta el bloqueo entero, no media clave
                if (st["blocks"].get(k) or {}).get("at") == b.get("at"):
                    st["blocks"].pop(k, None)

    def pause_all(self, actor: str, reason: str) -> None:
        with self._state() as st:
            st["paused_all"] = {"by": _clean(actor, 60), "reason": _clean(reason, 200), "at": round(self.clock(), 3)}

    def resume_all(self, actor: str) -> None:
        with self._state() as st:
            st["paused_all"] = None

    def repair(self, actor: str, reason: str) -> dict[str, Any]:
        """Una PERSONA recupera un estado inválido: aparta el archivo dañado (no lo borra), conserva lo que se pueda
        leer de él y deja TODO en pausa general hasta que alguien reanude a mano."""
        with self._lock:
            with _file_lock(self._lock_path):
                kept: dict[str, Any] = {}
                aside = None
                if os.path.exists(self.path):
                    aside = self.path + time.strftime(".danado-%Y%m%d-%H%M%S")
                    os.replace(self.path, aside)
                    try:
                        old = _read_json_strict(aside, {})
                        if isinstance(old, dict):
                            kept = {k: old.get(k) for k in ("blocks", "limits") if isinstance(old.get(k), dict)}
                    except StateInvalid:
                        pass
                st = {**self._empty(), **kept}
                st["paused_all"] = {"by": _clean(actor, 60), "at": round(self.clock(), 3),
                                    "reason": _clean("estado de restricciones recuperado: revisar bloqueos y límites "
                                                     "antes de reanudar. " + (reason or ""), 200)}
                _write_json(self.path, st)
                self.invalid = self._sticky = None
        return {"aside": aside, "kept_blocks": len(kept.get("blocks") or {}), "kept_limits": len(kept.get("limits") or {})}

    def view(self) -> dict[str, Any]:
        now = self.clock()
        try:
            with self._state(write=False) as st:
                return {"paused_all": st["paused_all"], "invalid": None,
                        "blocks": {k: {**v, "remaining_s": round(v["until"] - now, 1) if v.get("until") else None}
                                   for k, v in st["blocks"].items() if v.get("until") is None or v["until"] > now},
                        "running": {k: len([1 for e in v.values() if e > now]) for k, v in st["leases"].items()
                                    if any(e > now for e in v.values())},
                        "limits": {**st["limits"], **self._code_limits},
                        "counters": dict(self.counters)}
        except FleetError:
            return {"paused_all": None, "invalid": self.invalid, "blocks": {}, "running": {}, "limits": {},
                    "counters": dict(self.counters)}

    # compatibilidad con código y pruebas que leían los atributos
    @property
    def blocks(self) -> dict[str, dict[str, Any]]:
        return self.view()["blocks"]

    @property
    def paused_all(self) -> Optional[dict[str, Any]]:
        return self.view()["paused_all"]


# ============================================================================ registro de operaciones
class OperationLedger:
    """Diario de operaciones del coordinador. Una línea por cambio de estado; el índice se reconstruye al arrancar."""

    def __init__(self, data_dir: str, clock: Callable[[], float] = time.time):
        self.path = os.path.join(data_dir, "operations.jsonl")
        self.clock = clock
        self._lock = threading.Lock()
        self.ops: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        """E27.1: un diario ilegible o con líneas dañadas en medio NO se toma como vacío: el libro queda inválido y no
        se envía nada (podría ocultar una operación ya enviada). Solo se tolera la ÚLTIMA línea cortada (corte de luz
        mientras se escribía; esa operación aún no se había enviado o queda «enviada» -> incierta)."""
        self.invalid: Optional[str] = None
        try:
            with open(self.path, encoding="utf-8") as fh:
                lines = fh.read().split("\n")
        except FileNotFoundError:
            lines = []
        except OSError as e:
            self.invalid = f"no se puede leer operations.jsonl ({type(e).__name__})"
            return
        while lines and not lines[-1].strip():
            lines.pop()
        for i, line in enumerate(lines):
            try:
                r = json.loads(line)
                if not isinstance(r, dict):
                    raise ValueError
            except ValueError:
                if i == len(lines) - 1:
                    continue
                self.invalid = f"operations.jsonl dañado en la línea {i + 1}"
                return
            oid = r.get("op_id")
            if oid:
                self.ops[oid] = {**self.ops.get(oid, {}), **r}
        # Reinicio del coordinador: lo que estaba «enviada» queda INCIERTO (no sabemos si el nodo la ejecutó).
        for oid, r in list(self.ops.items()):
            if r.get("state") == "sent":
                try:
                    self._append({"op_id": oid, "state": "uncertain", "reason": "coordinador reiniciado con la operación en curso"})
                except OSError as e:
                    self.invalid = f"no se puede escribir operations.jsonl ({type(e).__name__})"
                    return

    def _append(self, rec: dict[str, Any]) -> dict[str, Any]:
        """Escribe y SINCRONIZA antes de actualizar la memoria. Si falla, el libro queda inválido y lanza OSError."""
        rec = {**rec, "ts": round(self.clock(), 3)}
        try:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as e:
            self.invalid = f"no se puede escribir operations.jsonl ({type(e).__name__})"
            raise
        self.ops[rec["op_id"]] = {**self.ops.get(rec["op_id"], {}), **rec}
        return self.ops[rec["op_id"]]

    def begin(self, op_id: str, node_id: str, target: str, service: str, link: Optional[str], actor: str = "") -> Optional[dict]:
        """None si se puede enviar. Si el identificador ya consta:
        - terminada (ok/failed) en el MISMO nodo y destino: se permite pedirla otra vez con el mismo identificador,
          porque el nodo NO la ejecuta de nuevo, solo devuelve el resultado guardado (recuperar una respuesta);
        - enviada, incierta, bloqueada, resuelta, o de otro nodo/destino: se devuelve el registro y NO se envía."""
        with self._lock:
            if self.invalid:
                raise FleetError("ledger_state_invalid", f"Registro de operaciones inutilizable: {self.invalid}. No se "
                                 "envía nada hasta recuperarlo.", 503)
            prev = self.ops.get(op_id)
            if prev is not None:
                if prev.get("state") in ("ok", "failed") and prev.get("node_id") == node_id and prev.get("target") == target:
                    return None
                return dict(prev)
            try:
                self._append({"op_id": op_id, "state": "sent", "node_id": node_id, "target": target, "service": service,
                              "link": link, "actor": actor[:60], "sent_at": round(self.clock(), 3)})
            except OSError as e:
                raise FleetError("ledger_storage_failed", "No se pudo registrar la operación ANTES de enviarla: no se "
                                 "envía.", 503) from e
            return None

    def finish(self, op_id: str, state: str, **summary: Any) -> dict[str, Any]:
        if state not in LEDGER_FINAL:
            raise ValueError(state)
        with self._lock:
            return dict(self._append({"op_id": op_id, "state": state, **summary}))

    def resolve(self, op_id: str, decision: str, actor: str) -> dict[str, Any]:
        """Una persona resuelve una operación incierta (``ejecutada`` / ``no_ejecutada``). No reenvía nada."""
        if decision not in ("ejecutada", "no_ejecutada"):
            raise FleetError("invalid_decision", "Decisión: ejecutada o no_ejecutada", 400)
        with self._lock:
            r = self.ops.get(op_id)
            if not r:
                raise FleetError("unknown_operation", "Operación desconocida", 404)
            if r.get("state") != "uncertain":
                raise FleetError("not_uncertain", "Solo se resuelven a mano las operaciones inciertas", 409)
            return dict(self._append({"op_id": op_id, "state": "resolved", "decision": decision,
                                      "resolved_by": _clean(actor, 60)}))

    def uncertain(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.ops.values() if r.get("state") == "uncertain"]

    def summary(self) -> dict[str, int]:
        with self._lock:
            c = collections.Counter(r.get("state") for r in self.ops.values())
        return dict(c)


# ============================================================================ estados de nodos y conexiones
NODE_STATES = ("disponible", "degradado", "desconectado", "recuperando", "recuperado", "rechazado", "desconocido",
               "sin_actualizar", "retirado", "revocado", "pausado")
LINK_VIEW_STATES = ("disponible", "degradado", "recuperando", "sin_internet", "sin_enlace", "restringido",
                    "desconocido", "caducada", "no_informado")


def link_view(links_snapshot: Any, checked_at: Optional[float], now: float, node_stale: bool) -> dict[str, Any]:
    """Vista de las conexiones de un nodo a partir del /info del agente. Recalcula la antigüedad a «ahora» con la EDAD
    que dio el agente (no se comparan relojes de dos equipos). Si el nodo no informa conexiones (agente anterior) o la
    información del nodo es antigua, se dice así: nunca se presenta como medición actual."""
    if not isinstance(links_snapshot, dict):
        return {"reported": False, "state": "no_informado", "links": [], "continuity": None}
    extra = max(0.0, now - checked_at) if isinstance(checked_at, (int, float)) else 0.0
    out = []
    for ln in links_snapshot.get("links") or []:
        if not isinstance(ln, dict):
            continue
        st = ln.get("state") if ln.get("state") in LINK_VIEW_STATES else "desconocido"
        age = ln.get("age_s")
        age = round(float(age) + extra, 1) if isinstance(age, (int, float)) else None
        max_age = float(((links_snapshot.get("continuity") or {}).get("max_age_s")) or 120.0)
        if node_stale or (age is not None and age > max(max_age, 2 * float(links_snapshot.get("probe_interval_s") or 30))
                          and st != "restringido"):
            st = "caducada"
        out.append({k: ln.get(k) for k in ("id", "name", "role", "provider", "adapter", "kind", "local_ip", "gateway",
                                            "shares_gateway_with", "latency_ms", "latency_avg_ms", "loss_pct",
                                            "availability_pct", "samples", "consecutive_failures", "down_since",
                                            "last_outcome", "socket_verified", "active", "restricted_for_s")}
                   | {"state": st, "age_s": age})
    return {"reported": True, "links": out, "continuity": links_snapshot.get("continuity"),
            "events": [e for e in (links_snapshot.get("events") or []) if isinstance(e, dict)][:10]}


def independence(links: list[dict[str, Any]], egress_by_link: Optional[dict[str, str]] = None) -> list[dict[str, Any]]:
    """Qué se sabe de la independencia entre conexiones de un mismo nodo. NUNCA se infiere proveedor distinto:
    - misma puerta de enlace -> «misma_red» (p. ej. Ethernet y Wi-Fi del mismo router);
    - misma IP pública verificada -> «misma_salida»;
    - IP públicas verificadas distintas -> «salidas_distintas_verificadas»;
    - en otro caso -> «sin_verificar» (aunque el proveedor declarado sea distinto)."""
    egress_by_link = egress_by_link or {}
    out = []
    for i, a in enumerate(links):
        for b in links[i + 1:]:
            if a.get("gateway") and a.get("gateway") == b.get("gateway"):
                v = "misma_red"
            elif egress_by_link.get(a["id"]) and egress_by_link.get(a["id"]) == egress_by_link.get(b["id"]):
                v = "misma_salida"
            elif egress_by_link.get(a["id"]) and egress_by_link.get(b["id"]):
                v = "salidas_distintas_verificadas"
            else:
                v = "sin_verificar"
            out.append({"a": a["id"], "b": b["id"], "verdict": v,
                        "declared_providers": [a.get("provider"), b.get("provider")]})
    return out
