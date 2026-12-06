"""E20 · PUBLICADOR de nodos remotos para «Conexiones» de E14. Reutiliza el coordinador de la rama de nodos remotos.

Cada ~2 s: late (estado + pid), atiende las órdenes que dejó la pantalla (registrar, retirar, nombrar, activar o pausar
consultas) y, según toca, comprueba cada nodo (cada CHECK_S) y lanza las consultas autorizadas de los nodos con consultas
activas. Publica nodos_remotos.json en la carpeta de datos de Network Engine de E14 (sin credenciales).

Reglas (las del coordinador y del nodo; aquí no se relajan):
- Solo se ejecutan los destinos de la lista blanca del PROPIO nodo, con el coordinador (``run``). Sin proxy ni destino libre.
- Un rechazo del servicio (``blocked_by_target``), un límite del nodo o un cortafuegos de destino PAUSA las consultas de
  ESE nodo con el motivo; nunca se pasa a otro nodo ni se reintenta para superarlo. Se reanudan solo a mano.
- Disponibilidad (E22): UNA comprobación fallida NO es una desconexión. Se clasifica así (``clasificar``):
    · fallo puntual → «degradado» (evento ``fallo_puntual``, cada fallo queda en nodos_remotos_disponibilidad.jsonl) y
      se vuelve a comprobar a los RECHECK_S en vez de a los CHECK_S;
    · OFFLINE_AFTER fallos de conectividad SEGUIDOS → «desconectado» (evento ``desconexion``, una vez);
    · tras una desconexión, RECOVER_OK comprobaciones correctas seguidas → «recuperado» (evento ``recuperado``, una vez);
      con una sola, «recuperando» (sin evento ni consultas);
    · DEGRADED_RECENT o más fallos entre las últimas WINDOW comprobaciones, aunque la última fuera bien → «degradado»;
    · credencial rechazada, identidad distinta o bloqueo → «rechazado» (el nodo SÍ respondió: no es conectividad).
  Un nodo desconectado no se consulta; al volver, las consultas siguen con su ritmo normal (sin ponerse al día: nada
  se repite). Cada consulta lleva un identificador por hueco de
  tiempo: si el publicador se reinicia dentro del mismo hueco, el nodo no la ejecuta dos veces.
- Las credenciales de las órdenes (archivos .tok con DPAPI) se leen una vez, las guarda el coordinador (DPAPI) y el
  archivo se sobrescribe y se borra. Una orden de más de 10 min se descarta.

Uso: python nodos_remotos_publicador.py --coordinador C:\\ruta\\cauce-nodo-remoto --datos C:\\ruta\\datos\\network-engine
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Callable, Optional

AQUI = os.path.dirname(os.path.abspath(__file__))
VERSION = "2"                # E27: ubicaciones, conexiones por nodo, restricciones globales, comprobaciones en paralelo
CHECK_S = 30.0
RECHECK_S = 10.0             # tras un fallo (o durante una recuperación) se confirma antes
TICK_S = 2.0
REPLACE_INTENTOS = 10           # E25: reintentos de os.replace con el destino abierto por otro proceso (Windows)
REPLACE_PAUSA_S = 0.1
# Disponibilidad (ver ``clasificar``). Con RECHECK_S = 10 y el timeout de 10 s del coordinador, una desconexión real
# se declara unos 50 s después del primer fallo; un corte de red de 2-6 s (los del 03-12) queda en «fallo puntual».
OFFLINE_AFTER = 3            # fallos de conectividad SEGUIDOS para declarar «desconectado»
RECOVER_OK = 2               # comprobaciones correctas SEGUIDAS para confirmar la recuperación
WINDOW = 20                  # comprobaciones recientes que se recuerdan
DEGRADED_RECENT = 2          # fallos dentro de WINDOW para seguir mostrando «degradado» aunque la última fuera bien
RECOVERED_SHOW_S = 600.0     # «recuperado» se muestra 10 min y después pasa a «disponible»
CONNECTIVITY_FAIL = {"offline", "error"}                 # sin respuesta, o respuesta que no es del agente
REJECTED = {"unauthorized", "mismatch", "locked"}        # el nodo respondió, pero rechaza o no es quien debe
AVAIL_FILE = "nodos_remotos_disponibilidad.jsonl"
QUERY_MIN_S, QUERY_DEFAULT_S = 60.0, 120.0
CONFIG_FILE = "nodos_remotos_config.json"
RESTRICTION_CODES = {"target_cooling_down", "rate_limited", "too_many_requests", "node_busy",
                     # E27: restricciones GLOBALES del coordinador (el servicio ya dijo basta en algún nodo)
                     "service_restricted", "service_rate_limited"}
# E27.1: falta una autorización o el estado no da garantías: se pausan las consultas del nodo con el motivo (no es un error)
CONFIG_CODES = {"location_not_permitted", "service_limits_undeclared", "guard_state_invalid", "guard_storage_failed",
                "ledger_state_invalid", "ledger_storage_failed", "locations_state_invalid", "storage_unavailable"}
SKIP_CODES = {"duplicate_operation", "service_busy", "paused", "node_paused", "node_revoked"}   # E27: no son errores


# Constantes COMUNES con cauce/nodos_remotos.py (la prueba tests/test_e20_nodos_remotos.py comprueba que coinciden). No se
# importa ese módulo: este proceso usa el paquete «cauce» del coordinador (otra copia de Network Engine) y los dos
# paquetes no pueden convivir en el mismo intérprete.
STATUS_FILE = "nodos_remotos.json"
ORDERS_DIR = "nodos_ordenes"
PID_FILE = "nodos_remotos_publicador.pid"
HISTORY_FILE = "nodos_remotos_historial.jsonl"
ORDER_TTL_S = 600.0
HISTORY_KEEP, HISTORY_TRIM_AT, HISTORY_SHOWN = 3000, 4000, 30


class _OrdenError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _links_publicables(raw, checked_at, now: float, stale: bool):
    """E27: conexiones del nodo para publicar. Usa la vista del coordinador si existe (agente y coordinador E27)."""
    try:
        from cauce.remote.fleet import independence, link_view
    except ImportError:              # coordinador anterior a E27
        return None
    v = link_view(raw, checked_at, now, stale)
    if v.get("reported"):
        v["independence"] = independence(v["links"])
    return v


def pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
    if not h:
        return False
    code = ctypes.c_ulong()
    ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(h)
    return code.value == 259


def _avail_inicial(last_state: Optional[str]) -> dict:
    """Disponibilidad de partida. Con una configuración anterior (solo ``last_state``) se parte de lo que constaba: un
    nodo que estaba ``offline`` cuenta como desconectado (su vuelta tendrá que confirmarse)."""
    st = {"online": "disponible", None: "desconocido"}.get(last_state)
    if st is None:
        st = "desconectado" if last_state in CONNECTIVITY_FAIL else ("rechazado" if last_state in REJECTED else "desconocido")
    return {"state": st, "fails": 0, "oks": 0, "recent": [], "since": None, "down_since": None, "recovered_at": None,
            "last_failure": None}


def clasificar(prev: Optional[dict], chk: dict, now: float) -> tuple[dict, list[tuple[str, str]], dict]:
    """Aplica UNA comprobación a la disponibilidad anterior. Pura y determinista (sin E/S ni reloj propio).

    Devuelve (disponibilidad nueva, eventos [(tipo, texto)], fila para el registro de disponibilidad)."""
    a = dict(prev or _avail_inicial(None))
    a["recent"] = list(a.get("recent") or [])
    old = a.get("state") or "desconocido"
    raw = str(chk.get("state") or "error")
    ev: list[tuple[str, str]] = []
    if raw == "online":
        a["oks"], a["fails"] = int(a.get("oks") or 0) + 1, 0
        a["recent"] = (a["recent"] + [1])[-WINDOW:]
        if old in ("desconectado", "recuperando"):
            if a["oks"] >= RECOVER_OK:
                new = "recuperado"
                a["recovered_at"] = now
                fuera = round(now - a["down_since"], 1) if isinstance(a.get("down_since"), (int, float)) else None
                ev.append(("recuperado", f"Recuperación confirmada: {a['oks']} comprobaciones correctas seguidas"
                                         + (f" tras {fuera:g} s sin respuesta" if fuera is not None else "")
                                         + f" ({chk.get('rtt_ms')} ms)"))
                a["down_since"] = None
            else:
                new = "recuperando"
        elif old == "recuperado" and now - float(a.get("recovered_at") or now) < RECOVERED_SHOW_S:
            new = "recuperado"
        elif a["recent"].count(0) >= DEGRADED_RECENT:
            new = "degradado"
        else:
            new = "disponible"
        if old == "rechazado":
            ev.append(("cambio", "El nodo vuelve a aceptar la credencial y su identidad coincide"))
    elif raw in REJECTED:
        a["oks"] = a["fails"] = 0
        new = "rechazado"
        if old != "rechazado":
            ev.append(("cambio", f"El nodo respondió pero rechaza la comprobación ({raw}): {str(chk.get('detail'))[:100]}"))
    else:                                           # offline / error: fallo de conectividad
        a["fails"], a["oks"] = int(a.get("fails") or 0) + 1, 0
        a["recent"] = (a["recent"] + [0])[-WINDOW:]
        a["last_failure"] = {"at": chk.get("ts") if isinstance(chk.get("ts"), (int, float)) else now,
                             "code": chk.get("error_code") or raw, "call": chk.get("failed_call"),
                             "phase": chk.get("failed_phase"), "after_ms": chk.get("failed_after_ms")}
        if a["fails"] == 1 and old not in ("desconectado", "recuperando"):
            a["down_since"] = a["last_failure"]["at"]
        if old in ("desconectado", "recuperando"):
            new = "desconectado"                    # sigue (o vuelve a estar) caído: sin evento nuevo
            if old == "recuperando":
                a["fails"] = max(a["fails"], OFFLINE_AFTER)
        elif a["fails"] >= OFFLINE_AFTER:
            new = "desconectado"
            ev.append(("desconexion", f"Sin respuesta en {a['fails']} comprobaciones seguidas: el nodo se considera "
                                      f"desconectado ({str(chk.get('detail'))[:80]})"))
        else:
            new = "degradado"
            if a["fails"] == 1:
                donde = f" en {chk['failed_call']}" if chk.get("failed_call") else ""
                fase = {"connect": " al conectar", "read": " esperando la respuesta"}.get(chk.get("failed_phase"), "")
                ev.append(("fallo_puntual", f"Una comprobación falló{donde}{fase} ({str(chk.get('detail'))[:80]}). "
                                            f"No es una desconexión: se confirma con {OFFLINE_AFTER - 1} más"))
    if new != old or a.get("since") is None:
        a["since"] = now
    a["state"] = new
    row = {"ts": round(now, 3), "node_id": chk.get("node_id"), "check": raw, "availability": new, "from": old,
           "fails": a["fails"], "oks": a["oks"], "rtt_ms": chk.get("rtt_ms"),
           "code": chk.get("error_code"), "call": chk.get("failed_call"), "phase": chk.get("failed_phase"),
           "after_ms": chk.get("failed_after_ms")}
    return a, ev, row


def avail_publica(a: dict) -> dict:
    """Lo que se publica de la disponibilidad (sin listas internas)."""
    rec = a.get("recent") or []
    return {"state": a.get("state") or "desconocido", "since": a.get("since"), "consecutive_failures": a.get("fails") or 0,
            "consecutive_ok": a.get("oks") or 0, "recent_checks": len(rec), "recent_failures": rec.count(0),
            "down_since": a.get("down_since"), "recovered_at": a.get("recovered_at"), "last_failure": a.get("last_failure"),
            "thresholds": {"offline_after": OFFLINE_AFTER, "recover_ok": RECOVER_OK, "window": WINDOW,
                           "degraded_recent": DEGRADED_RECENT}}


class Publicador:
    def __init__(self, co, datos: str, clock: Callable[[], float] = time.time, pid: Optional[int] = None,
                 read_secret: Optional[Callable[[str], str]] = None):
        self.co, self.datos, self.clock = co, datos, clock
        self.pid = pid if pid is not None else os.getpid()
        self.started = clock()
        self.errors, self.last_error = 0, None
        self.cfg_path = os.path.join(datos, CONFIG_FILE)
        self.status_path = os.path.join(datos, STATUS_FILE)
        self.orders_dir = os.path.join(datos, ORDERS_DIR)
        self._read_secret = read_secret
        self.cfg = self._load()
        self.nodes: dict[str, dict] = {}          # último check publicado por nodo
        self.recent: dict[str, list] = {}
        self.orders: list[dict] = self.cfg.setdefault("orders", [])
        self.events: list[dict] = self.cfg.setdefault("events", [])
        self.history_path = os.path.join(datos, HISTORY_FILE)
        self.history: list[dict] = self._load_history_tail()
        self.avail_path = os.path.join(datos, AVAIL_FILE)
        self._pause_all_on_start()
        self._next_check = 0.0
        self.tick_at = clock()

    # ------------------------------------------------------------------------------------------ persistencia
    def _pause_all_on_start(self) -> None:
        """Las consultas arrancan SIEMPRE pausadas: tras un reinicio del publicador (o del equipo) una persona decide
        volver a activarlas. Se anota una sola vez por nodo."""
        for nid, c in (self.cfg.get("nodes") or {}).items():
            if c.get("queries"):
                c.update(queries=False, paused_reason="pausadas al iniciar el publicador (por defecto)", paused_by_restriction=False)
                self._event(nid, "consultas", "Consultas pausadas al iniciar el publicador (por defecto)")
        if self.cfg.get("nodes"):
            self._save()

    def _load_history_tail(self) -> list[dict]:
        out: list[dict] = []
        try:
            with open(self.history_path, encoding="utf-8") as fh:
                lines = fh.readlines()[-HISTORY_SHOWN:]
            for ln in lines:
                try:
                    out.append(json.loads(ln))
                except ValueError:
                    continue
        except OSError:
            pass
        return out[::-1]

    def _append_history(self, rows: list[dict]) -> None:
        if not rows:
            return
        with open(self.history_path, "a", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + chr(10))
        self.history = (rows[::-1] + self.history)[:HISTORY_SHOWN]
        try:
            with open(self.history_path, encoding="utf-8") as fh:
                lines = fh.readlines()
            if len(lines) > HISTORY_TRIM_AT:
                tmp = self.history_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.writelines(lines[-HISTORY_KEEP:])
                os.replace(tmp, self.history_path)
        except OSError:
            pass

    def _append_avail(self, row: dict) -> None:
        """Registro de CADA comprobación fallida y de cada cambio de disponibilidad (no se resume ni se suaviza)."""
        try:
            with open(self.avail_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + chr(10))
            if os.path.getsize(self.avail_path) > 2_000_000:
                with open(self.avail_path, encoding="utf-8") as fh:
                    lines = fh.readlines()
                tmp = self.avail_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.writelines(lines[-HISTORY_KEEP:])
                os.replace(tmp, self.avail_path)
        except OSError as e:
            self._error(e)

    def _ingest(self, nid: str, results: list[dict]) -> None:
        """Pasa al historial SOLO lo que no estaba: la marca (ts, seq) del último resultado visto por nodo se guarda en la
        configuración, así un reinicio del publicador, un nodo que repite lo que ya dio o una lectura doble no duplican."""
        c = self._node_cfg(nid)
        last = c.get("hist_last") or [0.0, 0]
        new = []
        for r in sorted(results, key=lambda x: (float(x.get("finished_at") or x.get("ts") or 0), int(x.get("seq") or 0))):
            key = [float(r.get("finished_at") or r.get("ts") or 0), int(r.get("seq") or 0)]
            if key <= last:
                continue
            lk, h = r.get("link") or {}, r.get("http") or {}
            new.append({"ts": key[0], "seq": key[1], "node_id": nid, "node_name": c.get("name") or "", "target": r.get("target"),
                        "kind": r.get("kind"), "outcome": r.get("outcome"), "http_status": h.get("status"),
                        "total_ms": (r.get("latency_ms") or {}).get("total"), "interface": (lk.get("interface") or {}).get("name"),
                        "origin": "automatica" if str(r.get("request_id") or "").startswith("auto-") else "manual"})
            last = key
        if new:
            c["hist_last"] = last
            self._append_history(new)

    def _load(self) -> dict:
        try:
            with open(self.cfg_path, encoding="utf-8") as fh:
                d = json.load(fh)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        self.cfg["orders"], self.cfg["events"] = self.orders[:10], self.events[:30]
        self._write(self.cfg_path, self.cfg)

    @staticmethod
    def _write(path: str, doc: Any) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        # E25: en Windows, os.replace falla con «Acceso denegado» (WinError 5) mientras otro proceso tiene abierto el
        # destino (Network Engine o Monitor leyéndolo). Es momentáneo: se reintenta un poco antes de rendirse. El 04-12
        # ese error sin reintento tumbó el publicador de E14 y los nodos quedaron «sin actualizar».
        for intento in range(REPLACE_INTENTOS):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if intento == REPLACE_INTENTOS - 1:
                    raise
                time.sleep(REPLACE_PAUSA_S)

    def _node_cfg(self, nid: str) -> dict:
        return self.cfg.setdefault("nodes", {}).setdefault(nid, {"name": "", "queries": False, "interval_s": QUERY_DEFAULT_S})

    def _event(self, nid: str, kind: str, text: str) -> None:
        self.events.insert(0, {"ts": round(self.clock(), 3), "node_id": nid, "kind": kind, "text": text[:200]})
        del self.events[30:]

    # ------------------------------------------------------------------------------------------ órdenes
    def _done(self, oid: str, op: str, nid: str, ok: bool, code: str, message: str) -> None:
        self.orders.insert(0, {"order_id": oid, "op": op, "node_id": nid, "ok": ok, "code": code, "message": message[:200],
                               "ts": round(self.clock(), 3)})
        del self.orders[10:]

    def _borrar_tok(self, path: str) -> None:
        try:
            n = os.path.getsize(path)
            with open(path, "r+b") as fh:
                fh.write(b"\0" * n)
                fh.flush()
                os.fsync(fh.fileno())
        except OSError:
            pass
        try:
            os.remove(path)
        except OSError:
            pass

    def process_orders(self) -> int:
        try:
            names = sorted(n for n in os.listdir(self.orders_dir) if n.endswith(".json"))
        except OSError:
            return 0
        n_done = 0
        for fname in names:
            oid, path = fname[:-5], os.path.join(self.orders_dir, fname)
            try:
                with open(path, encoding="utf-8") as fh:
                    o = json.load(fh)
            except (OSError, ValueError):
                self._borrar_tok(path)
                continue
            op, nid = str(o.get("op")), str(o.get("node_id"))
            tok = os.path.join(self.orders_dir, str(o.get("token_file") or "_"))
            try:
                if self.clock() - float(o.get("created_at") or 0) > ORDER_TTL_S:
                    self._done(oid, op, nid, False, "expired", "La orden caducó sin atenderse (10 min): repítala")
                else:
                    self._run_order(oid, op, nid, o, tok)
            except Exception as e:  # noqa: BLE001 - una orden mala no para al publicador
                code = getattr(e, "code", type(e).__name__)
                self._done(oid, op, nid, False, str(code)[:40], getattr(e, "message", None) or "No se pudo ejecutar la orden")
            finally:
                self._borrar_tok(tok)
                self._borrar_tok(path)
            n_done += 1
        if n_done:
            self._save()
        return n_done

    def _run_order(self, oid: str, op: str, nid: str, o: dict, tokfile: str) -> None:
        if op == "register":
            token = self._secret(tokfile)
            if o.get("location_id"):
                if not getattr(self.co, "locations", None) or not self.co.locations.get(o["location_id"]):
                    raise _OrdenError("unknown_location", "Registre antes la ubicación con la autorización de su propietario")
                self.co.registry.add(nid, o["url"], token, note=str(o.get("name") or ""), location_id=o["location_id"])
            else:
                self.co.registry.add(nid, o["url"], token, note=str(o.get("name") or ""))
            del token
            c = self._node_cfg(nid)
            c.update(name=str(o.get("name") or ""), queries=False, paused_reason=None)
            chk = self.co.check(nid)                       # primera comprobación con la credencial nueva
            self._absorb(nid, chk)
            self._done(oid, op, nid, chk["state"] == "online", chk["state"],
                       f"Nodo registrado ({chk['state']}" + (f", {chk['rtt_ms']} ms)" if chk.get("rtt_ms") else ")")
                       + ("" if chk["state"] == "online" else f": {chk['detail'][:100]}"))
            self._event(nid, "registrado", f"Registrado desde la pantalla ({chk['state']})")
        elif op == "remove":
            self.co.registry.remove(nid)
            self.cfg.get("nodes", {}).pop(nid, None)
            self.nodes.pop(nid, None)
            self.recent.pop(nid, None)
            self._done(oid, op, nid, True, "ok", "Nodo retirado y credencial local borrada. Revoque también la credencial EN EL NODO (token revoke).")
            self._event(nid, "retirado", "Retirado del registro")
        elif op == "rename":
            self.co.registry.get(nid)
            self._node_cfg(nid)["name"] = str(o.get("name") or "")
            self._done(oid, op, nid, True, "ok", "Nombre guardado")
        elif op == "queries":
            self.co.registry.get(nid)
            c = self._node_cfg(nid)
            if o.get("queries") == "start":
                c.update(queries=True, paused_reason=None, paused_by_restriction=False, next_run=0.0)
                if o.get("interval_s"):
                    c["interval_s"] = max(QUERY_MIN_S, float(o["interval_s"]))
                self._event(nid, "consultas", f"Consultas activadas cada {c['interval_s']:g} s")
                self._done(oid, op, nid, True, "ok", "Consultas activadas")
            else:
                c.update(queries=False, paused_reason="pausadas por el operador", paused_by_restriction=False)
                self._event(nid, "consultas", "Consultas pausadas por el operador")
                self._done(oid, op, nid, True, "ok", "Consultas pausadas")
        elif op == "revoke":
            self.co.registry.revoke(nid, str(o.get("reason") or ""))
            c = self._node_cfg(nid)
            c.update(queries=False, paused_reason="nodo revocado", paused_by_restriction=False)
            self._event(nid, "revocado", f"Credencial revocada en el coordinador: {o.get('reason')}")
            self._done(oid, op, nid, True, "ok", "Revocado en el coordinador. Revoque también la credencial EN EL NODO "
                                                 "(python -m cauce.remote token revoke <id>).")
        elif op in ("node_pause", "node_resume"):
            st = "pausado" if op == "node_pause" else "activo"
            self.co.registry.update(nid, status=st)
            if st == "pausado":
                self._node_cfg(nid).update(queries=False, paused_reason=f"nodo pausado: {o.get('reason')}",
                                           paused_by_restriction=False)
            self._event(nid, "estado", f"Nodo {st}" + (f": {o.get('reason')}" if o.get("reason") else ""))
            self._done(oid, op, nid, True, "ok", f"Nodo {st}")
        elif op == "location_add":
            self.co.locations.add(nid, str(o.get("name") or ""), str(o.get("authorized_by") or ""),
                                  str(o.get("authorization_ref") or ""), list(o.get("services") or []),
                                  o.get("expires_at"), actor=str(o.get("actor") or ""))
            self._event(nid, "ubicacion", f"Ubicación registrada (autoriza: {o.get('authorized_by')})")
            self._done(oid, op, nid, True, "ok", "Ubicación registrada con su autorización")
        elif op == "location_retire":
            self.co.locations.retire(nid, str(o.get("reason") or ""), actor=str(o.get("actor") or ""))
            for n in self.co.registry.list():
                if n.get("location_id") == nid:
                    self._node_cfg(n["id"]).update(queries=False, paused_reason="ubicación retirada", paused_by_restriction=False)
            self._event(nid, "ubicacion", f"Ubicación retirada: {o.get('reason')}")
            self._done(oid, op, nid, True, "ok", "Ubicación retirada; sus nodos dejan de recibir consultas")
        elif op == "service_lift":
            self.co.guard.lift(str(o.get("service")), str(o.get("actor") or ""))
            self._event("flota", "servicio", f"Restricción del servicio {o.get('service')} levantada a mano")
            self._done(oid, op, nid, True, "ok", "Restricción levantada. Las consultas pausadas siguen pausadas.")
        elif op == "fleet_pause":
            self.co.guard.pause_all(str(o.get("actor") or ""), str(o.get("reason") or ""))
            self._event("flota", "pausa", f"Todas las consultas pausadas: {o.get('reason')}")
            self._done(oid, op, nid, True, "ok", "Toda la flota en pausa")
        elif op == "fleet_resume":
            self.co.guard.resume_all(str(o.get("actor") or ""))
            self._event("flota", "pausa", "Pausa general retirada (cada nodo conserva su propia pausa)")
            self._done(oid, op, nid, True, "ok", "Pausa general retirada")
        elif op == "service_limits":
            self.co.guard.set_limits(str(o.get("service")), dict(o.get("limits") or {}), str(o.get("authorization_ref") or ""),
                                     str(o.get("actor") or ""))
            self._event("flota", "servicio", f"Límites del servicio {o.get('service')} declarados "
                                             f"(autorización: {o.get('authorization_ref')})")
            self._done(oid, op, nid, True, "ok", "Límites declarados")
        elif op == "guard_repair":
            r = self.co.guard.repair(str(o.get("actor") or ""), str(o.get("reason") or ""))
            self._event("flota", "pausa", "Estado de restricciones recuperado; TODO queda en pausa general hasta reanudar "
                                          f"(archivo dañado apartado: {os.path.basename(r.get('aside') or '') or 'ninguno'})")
            self._done(oid, op, nid, True, "ok", "Estado recuperado y en pausa general: revise antes de reanudar")
        elif op == "op_resolve":
            self.co.ledger.resolve(str(o.get("op_id")), str(o.get("decision")), str(o.get("actor") or ""))
            self._event("flota", "incierta", f"Operación {o.get('op_id')} resuelta a mano: {o.get('decision')}")
            self._done(oid, op, nid, True, "ok", "Operación resuelta (no se ha reenviado nada)")
        else:
            self._done(oid, op, nid, False, "invalid_op", "Orden desconocida")

    def _secret(self, path: str) -> str:
        if self._read_secret:
            return self._read_secret(path)
        from cauce.secrets_store import read_secret
        return read_secret(path).strip()

    # ------------------------------------------------------------------------------------------ comprobación y consultas
    def _absorb(self, nid: str, chk: dict) -> None:
        cn = self._node_cfg(nid)
        # la disponibilidad sobrevive a un reinicio del publicador: no se repite un evento que ya consta
        prev_raw = cn.get("last_state")
        prev = cn.get("availability") or _avail_inicial(prev_raw)
        now = self.clock()
        a, eventos, row = clasificar(prev, chk, now)
        new = chk["state"]
        cn["last_state"], cn["availability"] = new, a
        if new != "online" or a["state"] != prev.get("state"):
            self._append_avail(row)
        for kind, text in eventos:
            self._event(nid, kind, text)
        old_node = self.nodes.get(nid) or {}
        old_raw = old_node.get("state") or prev_raw
        # E25: hora (de ESTE equipo) a la que arrancó el proceso del agente = hora de la comprobación − tiempo que el
        # agente dice llevar vivo (``uptime_s`` de su /info, relativo a su propio reloj: no se comparan horas de dos
        # equipos). Solo con respuesta del agente; sin ella se conserva la última conocida.
        up = ((chk.get("info") or {}).get("uptime_s") if isinstance(chk.get("info"), dict) else None) \
            if new == "online" else None
        arranque = (round(float(chk.get("ts") or now) - float(up), 1)
                    if isinstance(up, (int, float)) and not isinstance(up, bool) and up >= 0 else old_node.get("agent_started_at"))
        node = {"state": new, "rtt_ms": chk.get("rtt_ms"), "detail": chk.get("detail") or "", "checked_at": chk.get("ts"),
                "version": chk.get("version"), "hostname": chk.get("hostname"),
                "targets": chk.get("targets") or [], "cooling_down": chk.get("cooling_down") or {},
                "interfaces": chk.get("interfaces") or [],
                # medición de adaptadores del agente (None = agente anterior que no la informa, o nodo sin respuesta)
                "interfaces_meta": chk.get("interfaces_meta"),
                "egress_configured": chk.get("egress_check_configured"),
                "availability": avail_publica(a), "agent_started_at": arranque,
                # E27
                "location_id": chk.get("location_id"), "features": chk.get("features") or [],
                "links": _links_publicables(chk.get("links") if new == "online" else old_node.get("links_raw"),
                                            chk.get("ts"), now, new != "online"),
                "links_raw": chk.get("links") if new == "online" else old_node.get("links_raw"),
                "since": (old_node.get("since") or cn.get("since")) if old_raw == new else now}
        cn["since"] = node["since"]
        self.nodes[nid] = node

    def needs_confirmation(self) -> bool:
        """¿Hay algún nodo con un fallo sin confirmar o una recuperación en curso? Entonces se comprueba antes."""
        for c in (self.cfg.get("nodes") or {}).values():
            a = c.get("availability") or {}
            if a.get("state") == "recuperando" or (0 < int(a.get("fails") or 0) < OFFLINE_AFTER):
                return True
        return False

    def check_all(self) -> None:
        regs = self.co.registry.list()
        ids = [n["id"] for n in regs if n.get("status") != "revocado"]
        # E27: en paralelo (un nodo caído tarda el tiempo de espera completo y no debe retrasar a los demás)
        if hasattr(self.co, "check_many"):
            try:
                checks = self.co.check_many(ids)
            except Exception as e:  # noqa: BLE001
                self._error(e)
                checks = {}
        else:
            checks = {}
            for nid in ids:
                try:
                    checks[nid] = self.co.check(nid)
                except Exception as e:  # noqa: BLE001
                    self._error(e)
        for n in regs:
            nid = n["id"]
            if n.get("status") == "revocado":
                self.nodes[nid] = {"state": "revoked", "detail": "Nodo revocado: no se comprueba", "checked_at": None,
                                   "status": "revocado", "location_id": n.get("location_id")}
                continue
            if nid not in checks:
                continue
            try:
                self._absorb(nid, checks[nid])
            except Exception as e:  # noqa: BLE001
                self._error(e)
            if (self.nodes.get(nid) or {}).get("state") == "online":
                self._refresh_recent(nid)
        known = {n["id"] for n in self.co.registry.list()}
        for nid in list(self.nodes):
            if nid not in known:
                self.nodes.pop(nid, None)

    @staticmethod
    def _resumen(r: dict) -> dict:
        lk, h = r.get("link") or {}, r.get("http") or {}
        return {"target": r.get("target"), "kind": r.get("kind"), "outcome": r.get("outcome"), "http_status": h.get("status"),
                "total_ms": (r.get("latency_ms") or {}).get("total"), "local_ip": lk.get("local_ip"),
                "interface": (lk.get("interface") or {}).get("name"), "seq": r.get("seq"),
                "ts": r.get("finished_at") or r.get("ts"), "egress_verified": bool(lk.get("egress_verified"))}

    def run_queries(self) -> None:
        now = self.clock()
        for nid, c in list((self.cfg.get("nodes") or {}).items()):
            node = self.nodes.get(nid) or {}
            if not c.get("queries") or node.get("state") != "online" or \
                    (c.get("availability") or {}).get("state") == "recuperando":
                continue                                          # pausadas, el nodo no está o su vuelta no está confirmada
            if now < float(c.get("next_run") or 0):
                continue
            iv = max(QUERY_MIN_S, float(c.get("interval_s") or QUERY_DEFAULT_S))
            slot = int(now // iv)
            c["next_run"] = (slot + 1) * iv
            for target in node.get("targets") or []:
                if target in (node.get("cooling_down") or {}):
                    continue                                      # el nodo ya dijo que ese destino está en enfriamiento: se respeta
                try:
                    rec = self.co.run(nid, target, request_id=f"auto-{nid}-{target}-{slot}")
                    c["runs"] = int(c.get("runs") or 0) + 1
                    c["last_run_at"] = round(self.clock(), 3)
                except Exception as e:  # noqa: BLE001
                    code = getattr(e, "code", type(e).__name__)
                    if code in RESTRICTION_CODES:
                        self._pause_restriction(nid, c, f"{target}: {code}")
                        break
                    if code in CONFIG_CODES:
                        c.update(queries=False, paused_by_restriction=False,
                                 paused_reason=f"Pausadas: {target}: {code}. {getattr(e, 'message', '')}"[:300])
                        self._event(nid, "consultas", f"Consultas pausadas: {code} ({target})")
                        break
                    if code == "operation_uncertain":
                        c.update(queries=False, paused_reason=f"Pausadas: la consulta {target} quedó con resultado "
                                                              "INCIERTO. Revísela antes de reanudar (no se reenvía).",
                                 paused_by_restriction=False)
                        self._event(nid, "incierta", f"Resultado incierto en {target}: consultas pausadas, sin reenvío")
                        break
                    if code in SKIP_CODES:
                        continue
                    self._error(e)
                    continue
                if (rec.get("result") or {}).get("outcome") == "blocked_by_target":
                    self._pause_restriction(nid, c, f"{target}: el servicio rechazó la consulta")
                    break
            self._refresh_recent(nid)

    def _refresh_recent(self, nid: str) -> None:
        try:
            res = self.co.fetch_results(nid, 0, 100).get("results") or []
            self.recent[nid] = [self._resumen(r) for r in res[-8:]][::-1]
            self._ingest(nid, res)
        except Exception as e:  # noqa: BLE001
            self._error(e)

    def _pause_restriction(self, nid: str, c: dict, why: str) -> None:
        c.update(queries=False, paused_reason=f"Pausadas por una restricción ({why}). No se cambia de nodo ni se reintenta; "
                                              "reanúdelas a mano cuando proceda.", paused_by_restriction=True)
        self._event(nid, "restriccion", f"Consultas pausadas por una restricción del servicio: {why}")

    def _error(self, e: Exception) -> None:
        self.errors += 1
        self.last_error = f"{type(e).__name__}: {getattr(e, 'code', '')}"[:120]

    # ------------------------------------------------------------------------------------------ publicación
    def publish(self) -> dict:
        nodes = []
        for n in self.co.registry.list():
            nid, c = n["id"], (self.cfg.get("nodes") or {}).get(n["id"]) or {}
            d = self.nodes.get(nid) or {}
            nodes.append({
                "id": nid, "name": c.get("name") or "", "hostname": d.get("hostname"), "address": n["url"].split("//", 1)[-1],
                "state": d.get("state") or "desconocido", "rtt_ms": d.get("rtt_ms"), "version": d.get("version"),
                "detail": d.get("detail") or "", "checked_at": d.get("checked_at"), "since": d.get("since"),
                "agent_started_at": d.get("agent_started_at"),
                "targets": d.get("targets") or [], "cooling_down": d.get("cooling_down") or {},
                "interfaces": d.get("interfaces") or [], "interfaces_meta": d.get("interfaces_meta"),
                "availability": d.get("availability") or avail_publica(c.get("availability") or _avail_inicial(c.get("last_state"))),
                "recent": self.recent.get(nid, []),
                "egress_verified": any(r.get("egress_verified") for r in self.recent.get(nid, [])),
                "egress_note": "" if any(r.get("egress_verified") for r in self.recent.get(nid, [])) else
                ("Sin servidor propio que informe la IP de salida." if not d.get("egress_configured") else
                 "Aún sin una consulta que informe la IP de salida."),
                "queries": {"active": bool(c.get("queries")), "interval_s": c.get("interval_s"),
                            "paused_reason": c.get("paused_reason"), "paused_by_restriction": bool(c.get("paused_by_restriction")),
                            "last_run_at": c.get("last_run_at"), "runs": c.get("runs") or 0},
                # E27
                "location_id": n.get("location_id"), "status": n.get("status") or "activo",
                "features": d.get("features") or [], "links": d.get("links")})
        doc = {"updated_at": round(self.clock(), 3), "nodes": nodes, "orders": self.orders[:10], "events": self.events[:30],
               "locations": self._locations(), "fleet": self._fleet(),
               "history": self.history[:HISTORY_SHOWN],
               "publisher": {"pid": self.pid, "started_at": round(self.started, 3), "tick_at": round(self.clock(), 3),
                             "version": VERSION, "errors": self.errors, "last_error": self.last_error}}
        self._write(self.status_path, doc)
        return doc

    def _locations(self) -> list:
        loc = getattr(self.co, "locations", None)
        if loc is None:
            return []
        try:
            return loc.list()
        except Exception as e:  # noqa: BLE001
            self._error(e)
            return []

    def _fleet(self) -> dict:
        g, led = getattr(self.co, "guard", None), getattr(self.co, "ledger", None)
        if g is None or led is None:
            return {}
        try:
            return {"guard": g.view(), "operations": {"summary": led.summary(), "uncertain": led.uncertain()[:20]}}
        except Exception as e:  # noqa: BLE001
            self._error(e)
            return {}

    # ------------------------------------------------------------------------------------------ bucle
    def tick(self) -> None:
        now = self.clock()
        self.tick_at = now
        try:
            self.process_orders()
            if now >= self._next_check:
                self.check_all()
                self._next_check = now + (RECHECK_S if self.needs_confirmation() else CHECK_S)
            self.run_queries()
            self._save()
        except Exception as e:  # noqa: BLE001 - nunca se cae por un nodo
            self._error(e)
        try:
            self.publish()
        except OSError as e:          # E25: un archivo bloqueado no para al publicador; se publica en la siguiente vuelta
            self._error(e)


def autorizado(datos: str) -> bool:
    """E30 · T1: con ``--exigir-autorizacion`` (lo pasa e14.py) el publicador solo funciona mientras
    ``publicador_nodos.json`` diga ``activo: true`` y no haya apagado forzado. Falla cerrado ante cualquier duda."""
    if os.environ.get("CAUCE_E14_SIN_NODOS") == "1":
        return False
    try:
        with open(os.path.join(datos, "publicador_nodos.json"), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return False
    return isinstance(d, dict) and d.get("esquema") == "cauce.e30.publicador/1" and d.get("activo") is True


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    def opt(n, d=None):
        return argv[argv.index(n) + 1] if n in argv else d
    home = os.path.expanduser("~")
    coord_dir = opt("--coordinador", os.path.join(home, "cauce-nodo-remoto"))
    datos = opt("--datos", os.path.join(home, "cauce-lab-e14", "datos", "network-engine"))
    exigir = "--exigir-autorizacion" in argv
    if exigir and not autorizado(datos):
        print("Publicador de nodos remotos SIN autorización (apagado por defecto): no se contacta ningún nodo.")
        return 0
    sys.path.insert(0, coord_dir)
    try:
        from cauce.remote.coordinator import Coordinator
    except ImportError:
        print("No se encuentra el coordinador de nodos remotos en", coord_dir)
        return 2
    pf = os.path.join(datos, PID_FILE)
    try:
        with open(pf) as fh:
            otro = int(fh.read().strip())
        if otro != os.getpid() and pid_alive(otro):
            print(f"Ya hay un publicador en marcha (PID {otro}).")
            return 0
    except (OSError, ValueError):
        pass
    os.makedirs(datos, exist_ok=True)
    with open(pf, "w") as fh:
        fh.write(str(os.getpid()))
    pub = Publicador(Coordinator(opt("--datos-coordinador")), datos)
    while True:
        if exigir and not autorizado(datos):            # E30 · T1: retirar la autorización lo para en la vuelta siguiente
            print("Autorización del publicador retirada: se detiene sin contactar más nodos.")
            try:
                os.unlink(pf)
            except OSError:
                pass
            return 0
        pub.tick()
        time.sleep(TICK_S)


if __name__ == "__main__":
    raise SystemExit(main())
