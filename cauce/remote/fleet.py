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
# Por defecto los límites globales NO son más estrictos que los del propio nodo (no cambia el comportamiento anterior);
# cada servicio puede tener los suyos en service_guard.json -> "limits". El BLOQUEO global por 403/429 sí es siempre.
DEFAULT_SERVICE_LIMITS = {"per_minute": 60, "min_interval_s": 0.0, "max_concurrent": 4, "block_pause_s": 900.0}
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
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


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
        d = _read_json(self.path, {})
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
        return list(self._all().values())

    def permits(self, loc_id: Optional[str], service: str) -> tuple[bool, str]:
        """¿Puede un nodo de esta ubicación consultar ese servicio? Sin ubicación = nodo anterior a E27 (se permite, como
        hasta ahora; la vista lo marca «sin ubicación»)."""
        if not loc_id:
            return True, "sin_ubicacion"
        loc = self.get(loc_id)
        if not loc:
            return False, "ubicación desconocida"
        if loc.get("status") != "activa":
            return False, "ubicación retirada"
        exp = (loc.get("authorization") or {}).get("expires_at")
        if exp and self.clock() > float(exp):
            return False, "autorización del propietario caducada"
        if service not in (loc.get("services") or []) and "*" not in (loc.get("services") or []):
            return False, f"el servicio {service} no está permitido en esta ubicación"
        return True, "ok"


# ============================================================================ restricciones globales por servicio
class ServiceGuard:
    def __init__(self, data_dir: str, clock: Callable[[], float] = time.time, limits: Optional[dict] = None):
        self.path = os.path.join(data_dir, "service_guard.json")
        self.clock = clock
        self._lock = threading.Lock()
        d = _read_json(self.path, {})
        self.blocks: dict[str, dict[str, Any]] = d.get("blocks") or {}
        self.paused_all: Optional[dict[str, Any]] = d.get("paused_all")
        self.limits: dict[str, dict[str, Any]] = {**(d.get("limits") or {}), **(limits or {})}
        self._recent: dict[str, collections.deque] = collections.defaultdict(collections.deque)
        self._last: dict[str, float] = {}
        self._running: dict[str, int] = collections.defaultdict(int)
        self.counters: dict[str, int] = collections.defaultdict(int)

    def _save(self) -> None:
        _write_json(self.path, {"version": 1, "blocks": self.blocks, "paused_all": self.paused_all, "limits": self.limits})

    def limits_for(self, service: str) -> dict[str, Any]:
        return {**DEFAULT_SERVICE_LIMITS, **(self.limits.get(service) or {})}

    def admit(self, service: str) -> None:
        """Reserva un hueco para UNA consulta a ``service`` (de cualquier nodo). Lanza FleetError si no procede."""
        now = self.clock()
        with self._lock:
            if self.paused_all:
                self.counters["refused_paused"] += 1
                raise FleetError("paused", f"Consultas pausadas por {self.paused_all.get('by') or 'el operador'}: "
                                           f"{self.paused_all.get('reason') or ''}".strip(), 409)
            b = self.blocks.get(service)
            if b and (b.get("until") is None or b["until"] > now):
                self.counters["refused_restricted"] += 1
                raise FleetError("service_restricted",
                                 f"El servicio {service} está RESTRINGIDO ({b.get('reason')}, visto en {b.get('node_id')}"
                                 f"{'/' + b['link_id'] if b.get('link_id') else ''}). No se consulta desde ningún nodo "
                                 "ni conexión hasta que pase la pausa o una persona lo levante.", 409,
                                 {"service": service, "until": b.get("until")})
            if b:
                self.blocks.pop(service, None)       # la pausa terminó
                self._save()
            lim = self.limits_for(service)
            q = self._recent[service]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= int(lim["per_minute"]):
                self.counters["refused_rate"] += 1
                raise FleetError("service_rate_limited", f"Límite GLOBAL del servicio {service}: {lim['per_minute']}/min "
                                                         "entre todos los nodos", 429,
                                 {"retry_after_s": round(60 - (now - q[0]), 1)})
            gap = float(lim["min_interval_s"]) - (now - self._last.get(service, -1e18))
            if gap > 0:
                self.counters["refused_rate"] += 1
                raise FleetError("service_rate_limited", f"Intervalo mínimo GLOBAL del servicio {service}", 429,
                                 {"retry_after_s": round(gap, 1)})
            if self._running[service] >= int(lim["max_concurrent"]):
                self.counters["refused_busy"] += 1
                raise FleetError("service_busy", f"Ya hay {self._running[service]} consulta(s) en curso a {service}", 429,
                                 {"retry_after_s": 1.0})
            q.append(now)
            self._last[service] = now
            self._running[service] += 1
            self.counters["admitted"] += 1

    def release(self, service: str) -> None:
        with self._lock:
            self._running[service] = max(0, self._running[service] - 1)

    def note(self, service: str, outcome: Optional[str], node_id: str, link_id: Optional[str] = None,
             retry_after: Optional[float] = None, http_status: Optional[int] = None) -> Optional[dict[str, Any]]:
        """Registra el resultado. Una restricción del servicio bloquea el servicio para TODA la flota."""
        if outcome not in RESTRICTION_OUTCOMES and http_status not in (403, 429):
            return None
        lim = self.limits_for(service)
        pause = max(float(lim["block_pause_s"]), float(retry_after or 0))
        now = self.clock()
        b = {"reason": f"{outcome}" + (f" HTTP {http_status}" if http_status else ""), "node_id": node_id,
             "link_id": link_id, "at": round(now, 3), "until": round(now + pause, 3), "by": "automatica"}
        with self._lock:
            self.blocks[service] = b
            self.counters["blocks"] += 1
            self._save()
        return b

    def lift(self, service: str, actor: str) -> None:
        with self._lock:
            self.blocks.pop(service, None)
            self._save()

    def pause_all(self, actor: str, reason: str) -> None:
        with self._lock:
            self.paused_all = {"by": _clean(actor, 60), "reason": _clean(reason, 200), "at": round(self.clock(), 3)}
            self._save()

    def resume_all(self, actor: str) -> None:
        with self._lock:
            self.paused_all = None
            self._save()

    def view(self) -> dict[str, Any]:
        now = self.clock()
        with self._lock:
            return {"paused_all": self.paused_all,
                    "blocks": {k: {**v, "remaining_s": round(v["until"] - now, 1) if v.get("until") else None}
                               for k, v in self.blocks.items() if v.get("until") is None or v["until"] > now},
                    "running": {k: v for k, v in self._running.items() if v},
                    "counters": dict(self.counters)}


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
        try:
            with open(self.path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    oid = r.get("op_id")
                    if oid:
                        self.ops[oid] = {**self.ops.get(oid, {}), **r}
        except OSError:
            pass
        # Reinicio del coordinador: lo que estaba «enviada» queda INCIERTO (no sabemos si el nodo la ejecutó).
        for oid, r in self.ops.items():
            if r.get("state") == "sent":
                self._append({"op_id": oid, "state": "uncertain", "reason": "coordinador reiniciado con la operación en curso"})

    def _append(self, rec: dict[str, Any]) -> dict[str, Any]:
        rec = {**rec, "ts": round(self.clock(), 3)}
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.ops[rec["op_id"]] = {**self.ops.get(rec["op_id"], {}), **rec}
        return self.ops[rec["op_id"]]

    def begin(self, op_id: str, node_id: str, target: str, service: str, link: Optional[str], actor: str = "") -> Optional[dict]:
        """None si se puede enviar. Si el identificador ya consta:
        - terminada (ok/failed) en el MISMO nodo y destino: se permite pedirla otra vez con el mismo identificador,
          porque el nodo NO la ejecuta de nuevo, solo devuelve el resultado guardado (recuperar una respuesta);
        - enviada, incierta, bloqueada, resuelta, o de otro nodo/destino: se devuelve el registro y NO se envía."""
        with self._lock:
            prev = self.ops.get(op_id)
            if prev is not None:
                if prev.get("state") in ("ok", "failed") and prev.get("node_id") == node_id and prev.get("target") == target:
                    return None
                return dict(prev)
            self._append({"op_id": op_id, "state": "sent", "node_id": node_id, "target": target, "service": service,
                          "link": link, "actor": actor[:60], "sent_at": round(self.clock(), 3)})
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
