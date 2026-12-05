"""E20 · Gestión de nodos remotos desde «Conexiones» (lado del motor).

Reparto, a propósito:
- Este motor NO habla con los nodos, no importa el código del coordinador y no guarda credenciales de nodos. Solo
  (1) deja ÓRDENES en ``nodos_ordenes/`` y (2) MUESTRA el estado que publica el coordinador en ``nodos_remotos.json``.
- El proceso PUBLICADOR (scripts/e14/nodos_remotos_publicador.py) usa el coordinador existente: ejecuta las órdenes
  (registrar, retirar, nombrar, activar/pausar consultas), comprueba los nodos, lanza las consultas autorizadas y
  publica el estado con su latido.

Credenciales: la de un nodo nuevo viaja SOLO en un archivo de la orden protegido con DPAPI (``.tok``, solo lo lee el
mismo usuario de Windows), nunca en la auditoría ni en el estado; el publicador la lee, la guarda con el coordinador
(también DPAPI) y borra el archivo de la orden. Una orden sin atender caduca a los 10 min y su archivo se borra.

Restricciones que se conservan: solo IP de Tailscale (100.64.0.0/10) o 127.0.0.1; los nodos solo ejecutan los destinos
de SU lista blanca; no hay proxy ni elección de destino; ante un rechazo del servicio las consultas del nodo se PAUSAN
y NO se pasa a otro nodo.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import sys
import threading
import time
from typing import Any, Optional
from urllib.parse import urlsplit

STATUS_FILE = "nodos_remotos.json"
ORDERS_DIR = "nodos_ordenes"
PID_FILE = "nodos_remotos_publicador.pid"
HISTORY_FILE = "nodos_remotos_historial.jsonl"
STALE_S = 90.0                  # estado de un nodo más viejo que esto = información antigua
PUBLISHER_STALE_S = 20.0        # el publicador late cada ~2 s
ORDER_TTL_S = 600.0
OPS = ("register", "remove", "rename", "queries")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
TOKEN_RE = re.compile(r"^cr1\.[0-9a-f]{8}\.[A-Za-z0-9_-]{20,128}$")
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")


class OrderError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def clean_name(name: Any) -> str:
    n = " ".join(str(name or "").split())[:60]
    if any(ord(c) < 32 for c in n):
        raise OrderError("invalid_name", "El nombre solo puede llevar texto")
    return n


def check_url(url: Any) -> str:
    u = urlsplit(str(url or ""))
    try:
        port = u.port
    except ValueError:
        port = None
    if u.scheme != "http" or u.path not in ("", "/") or u.query or u.fragment or u.username or u.password or not u.hostname or not port:
        raise OrderError("invalid_url", "La dirección debe ser http://<IP de Tailscale>:<puerto>, sin ruta")
    try:
        ip = ipaddress.ip_address(u.hostname)
    except ValueError:
        raise OrderError("address_not_allowed", "Solo se admite una IP de Tailscale (100.64.0.0/10), no un nombre") from None
    if not (ip in TAILSCALE or str(ip) == "127.0.0.1"):
        raise OrderError("address_not_allowed", f"{ip} no es una IP de Tailscale: la credencial no se envía ahí", 403)
    return f"http://{ip}:{port}"


_seq_lock = threading.Lock()
_last_seq = 0


def _next_seq() -> int:
    """Número creciente (nunca repetido en este proceso): dos órdenes seguidas se atienden en el orden en que se dieron."""
    global _last_seq
    with _seq_lock:
        _last_seq = max(time.time_ns(), _last_seq + 1)
        return _last_seq


def _dir(data_dir: str) -> str:
    d = os.path.join(data_dir, ORDERS_DIR)
    os.makedirs(d, exist_ok=True)
    return d


def submit_order(data_dir: str, op: str, node_id: str, actor: str, *, url: Optional[str] = None, name: Optional[str] = None,
                 token: Optional[str] = None, queries: Optional[str] = None, interval_s: Optional[float] = None) -> dict:
    """Valida y deja una orden para el publicador. Devuelve {order_id, op, node_id, publisher}. Nunca devuelve el token."""
    if op not in OPS:
        raise OrderError("invalid_op", "Orden desconocida")
    if not ID_RE.match(node_id or ""):
        raise OrderError("invalid_id", "Identificador: 2-32 caracteres, minúsculas, dígitos, '-' o '_'")
    body: dict[str, Any] = {"op": op, "node_id": node_id, "actor": str(actor)[:40], "created_at": round(time.time(), 3)}
    oid = f"or_{_next_seq():020d}{secrets.token_hex(2)}"      # el nombre ordena las órdenes por antigüedad (estrictamente)
    tokfile = None
    if op == "register":
        body["url"] = check_url(url)
        body["name"] = clean_name(name)
        if not TOKEN_RE.match(token or ""):
            raise OrderError("invalid_token", "La credencial debe tener el formato cr1.<id>.<secreto>")
        tokfile = os.path.join(_dir(data_dir), oid + ".tok")
        from .secrets_store import write_secret
        write_secret(tokfile, token, atomic=True)
        body["token_file"] = os.path.basename(tokfile)
    elif op == "rename":
        body["name"] = clean_name(name)
    elif op == "queries":
        if queries not in ("start", "pause"):
            raise OrderError("invalid_request", "queries debe ser start o pause")
        body["queries"] = queries
        if interval_s is not None:
            iv = float(interval_s)
            if not (60 <= iv <= 3600):
                raise OrderError("invalid_request", "El intervalo de las consultas va de 60 a 3600 s")
            body["interval_s"] = iv
    path = os.path.join(_dir(data_dir), oid + ".json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(body, fh, ensure_ascii=False)
    os.replace(tmp, path)
    return {"order_id": oid, "op": op, "node_id": node_id, "publisher": publisher_view(data_dir, time.time())["state"]}


# ------------------------------------------------------------------------------------------------- supervisión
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


def _status(data_dir: str) -> Optional[dict]:
    try:
        with open(os.path.join(data_dir, STATUS_FILE), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def publisher_view(data_dir: str, now: float, doc: Optional[dict] = None) -> dict:
    """Estado del PROCESO que publica: activo | sin_latidos (vivo pero no late) | detenido | no_iniciado."""
    doc = doc if doc is not None else _status(data_dir)
    p = (doc or {}).get("publisher") or {}
    pid = p.get("pid") if isinstance(p.get("pid"), int) else None
    tick = p.get("tick_at") if isinstance(p.get("tick_at"), (int, float)) else None
    age = round(now - tick, 1) if tick is not None else None
    alive = pid_alive(pid) if pid else False
    if doc is None or pid is None:
        state = "no_iniciado"
    elif not alive:
        state = "detenido"
    elif age is None or age > PUBLISHER_STALE_S:
        state = "sin_latidos"
    else:
        state = "activo"
    return {"state": state, "pid": pid, "alive": alive, "age_s": age, "started_at": p.get("started_at"),
            "errors": int(p.get("errors") or 0), "last_error": str(p.get("last_error") or "")[:120] or None,
            "version": str(p.get("version") or "")[:20] or None}


def pending_orders(data_dir: str, now: float) -> list[dict]:
    out = []
    d = os.path.join(data_dir, ORDERS_DIR)
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    for n in names:
        if not n.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, n), encoding="utf-8") as fh:
                o = json.load(fh)
            out.append({"order_id": n[:-5], "op": o.get("op"), "node_id": o.get("node_id"),
                        "age_s": round(now - float(o.get("created_at") or now), 1)})
        except (OSError, ValueError, TypeError):
            continue
    return out[:20]


AVAIL_STATES = ("disponible", "degradado", "desconectado", "recuperando", "recuperado", "rechazado", "desconocido")
IFACE_STATES = ("pending", "fresh", "stale", "expired", "disabled")
_LEGACY_AVAIL = {"online": "disponible", "offline": "sin_confirmar", "error": "sin_confirmar",
                 "unauthorized": "rechazado", "mismatch": "rechazado", "locked": "rechazado"}


def _num(v: Any) -> Optional[float]:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _availability(n: dict, antigua: bool) -> dict[str, Any]:
    """Disponibilidad que se muestra. ``display``: la de la clasificación del publicador; ``sin_actualizar`` si la
    información es antigua; con un publicador ANTERIOR (sin clasificación) se deduce del estado bruto y un fallo queda
    como ``sin_confirmar`` (nunca como «desconectado», que exige varios fallos seguidos)."""
    a = n.get("availability") if isinstance(n.get("availability"), dict) else None
    if a is None:
        st = _LEGACY_AVAIL.get(str(n.get("state") or ""), "desconocido")
        return {"display": "sin_actualizar" if antigua else st, "state": st, "classified": False}
    st = a.get("state") if a.get("state") in AVAIL_STATES else "desconocido"
    lf = a.get("last_failure") if isinstance(a.get("last_failure"), dict) else None
    return {"display": "sin_actualizar" if antigua else st, "state": st, "classified": True, "since": _num(a.get("since")),
            "consecutive_failures": int(_num(a.get("consecutive_failures")) or 0),
            "consecutive_ok": int(_num(a.get("consecutive_ok")) or 0),
            "recent_checks": int(_num(a.get("recent_checks")) or 0), "recent_failures": int(_num(a.get("recent_failures")) or 0),
            "down_since": _num(a.get("down_since")), "recovered_at": _num(a.get("recovered_at")),
            "last_failure": {"at": _num(lf.get("at")), "code": str(lf.get("code") or "")[:30] or None,
                             "call": lf.get("call") if lf.get("call") in ("/ping", "/info") else None,
                             "phase": lf.get("phase") if lf.get("phase") in ("connect", "read") else None,
                             "after_ms": _num(lf.get("after_ms"))} if lf else None}


def _adapters(n: dict, checked: Optional[float], now: float) -> dict[str, Any]:
    """Antigüedad de la medición de adaptadores del nodo, recalculada a «ahora» con la edad que dio el agente al
    comprobar (relojes de cada equipo por separado: no se comparan horas de dos máquinas). ``no_informado``: agente
    anterior o nodo sin respuesta en la última comprobación."""
    m = n.get("interfaces_meta") if isinstance(n.get("interfaces_meta"), dict) else None
    if m is None:
        return {"state": "no_informado", "age_s": None}
    st = m.get("state") if m.get("state") in IFACE_STATES else "desconocido"
    age = _num(m.get("age_s"))
    if age is not None and checked is not None:
        age = round(age + max(0.0, now - checked), 1)
    max_age, stale_after = _num(m.get("max_age_s")), _num(m.get("stale_after_s"))
    if age is not None and st in ("fresh", "stale"):
        if max_age is not None and age > max_age:
            st = "expired"
        elif stale_after is not None and age > stale_after:
            st = "stale"
    return {"state": st, "age_s": age, "max_age_s": max_age, "refreshing": bool(m.get("refreshing")),
            "last_error": str(m.get("last_error"))[:40] if m.get("last_error") else None}


def view(data_dir: str, now: float) -> dict[str, Any]:
    """Todo lo que muestra la sección de nodos remotos. Lista blanca de campos; nada de credenciales."""
    doc = _status(data_dir)
    pub = publisher_view(data_dir, now, doc)
    pend = pending_orders(data_dir, now)
    if doc is None:
        return {"configured": False, "nodes": [], "publisher": pub, "pending_orders": pend, "orders": [], "events": [],
                "note": "Sin publicador: el coordinador de nodos remotos no ha publicado estado todavía."}
    updated = doc.get("updated_at")
    age = round(now - updated, 1) if isinstance(updated, (int, float)) else None
    stale_all = pub["state"] != "activo" or age is None or age > STALE_S
    nodes = []
    for n in (doc.get("nodes") or [])[:20]:
        if not isinstance(n, dict):
            continue
        state = str(n.get("state") or "desconocido")[:20]
        checked = n.get("checked_at") if isinstance(n.get("checked_at"), (int, float)) else None
        node_age = round(now - checked, 1) if checked is not None else None
        antigua = stale_all or node_age is None or node_age > STALE_S
        q = n.get("queries") if isinstance(n.get("queries"), dict) else {}
        nodes.append({
            "id": str(n.get("id") or "")[:40], "name": str(n.get("name") or "")[:60] or None,
            "hostname": str(n.get("hostname") or "")[:60] or None, "address": str(n.get("address") or "")[:60],
            "state": "sin_actualizar" if antigua else state, "last_state": state, "info_antigua": antigua, "info_age_s": node_age,
            "rtt_ms": n.get("rtt_ms") if isinstance(n.get("rtt_ms"), (int, float)) else None,
            "version": str(n.get("version") or "")[:20] or None, "detail": str(n.get("detail") or "")[:160],
            "checked_at": checked, "since": n.get("since") if isinstance(n.get("since"), (int, float)) else None,
            "agent_started_at": _num(n.get("agent_started_at")),
            "targets": [str(t)[:40] for t in (n.get("targets") or [])][:20],
            "cooling_down": {str(k)[:40]: v for k, v in (n.get("cooling_down") or {}).items() if isinstance(v, (int, float))}
            if isinstance(n.get("cooling_down"), dict) else {},
            "interfaces": [{"name": str(i.get("name"))[:60], "kind": str(i.get("kind"))[:12],
                            "ips": [str(x)[:45] for x in (i.get("ips") or [])][:4], "gateway": i.get("gateway")}
                           for i in (n.get("interfaces") or []) if isinstance(i, dict)][:12],
            "availability": _availability(n, antigua), "adapters": _adapters(n, checked, now),
            "egress_verified": bool(n.get("egress_verified")), "egress_note": str(n.get("egress_note") or "")[:200],
            "queries": {"active": bool(q.get("active")), "interval_s": q.get("interval_s"),
                        "paused_reason": str(q.get("paused_reason") or "")[:200] or None,
                        "paused_by_restriction": bool(q.get("paused_by_restriction")),
                        "last_run_at": q.get("last_run_at"), "runs": int(q.get("runs") or 0)},
            "recent": [{k: r.get(k) for k in ("target", "kind", "outcome", "http_status", "total_ms", "local_ip",
                                               "interface", "seq", "ts") if k in r}
                       for r in (n.get("recent") or []) if isinstance(r, dict)][:8],
        })
    orders = [{k: o.get(k) for k in ("order_id", "op", "node_id", "ok", "code", "message", "ts")}
              for o in (doc.get("orders") or []) if isinstance(o, dict)][:10]
    events = [{k: e.get(k) for k in ("ts", "node_id", "kind", "text")} for e in (doc.get("events") or []) if isinstance(e, dict)][:20]
    if pub["state"] == "activo" and not stale_all:
        note = "Estado vigente, publicado por el coordinador; este motor no se conecta a los nodos."
    elif pub["state"] == "activo":
        note = "El publicador está vivo pero su último estado es antiguo."
    else:
        note = {"detenido": "El publicador está DETENIDO: lo que se ve es información antigua.",
                "sin_latidos": "El publicador no da señales: lo que se ve es información antigua.",
                "no_iniciado": "El publicador no está iniciado."}[pub["state"]]
    history = [_hist_row(h) for h in (doc.get("history") or []) if isinstance(h, dict)][:30]
    return {"configured": True, "updated_at": updated, "age_s": age, "stale": stale_all, "nodes": nodes, "publisher": pub,
            "pending_orders": pend, "orders": orders, "events": events, "history": history, "note": note}


def _hist_row(h: dict) -> dict:
    return {"ts": h.get("ts") if isinstance(h.get("ts"), (int, float)) else None, "seq": h.get("seq"),
            "node_id": str(h.get("node_id") or "")[:40], "node_name": str(h.get("node_name") or "")[:60] or None,
            "target": str(h.get("target") or "")[:40], "kind": str(h.get("kind") or "")[:20],
            "outcome": str(h.get("outcome") or "")[:30], "http_status": h.get("http_status"),
            "total_ms": h.get("total_ms") if isinstance(h.get("total_ms"), (int, float)) else None,
            "interface": str(h.get("interface") or "")[:60] or None,
            "origin": "automatica" if h.get("origin") == "automatica" else "manual"}


def status_view(data_dir: str, now: float) -> dict[str, Any]:
    """Vista para consumidores con permiso ``read`` (Monitor, «Jornada»): qué nodo ejecuta cada consulta, su estado y el
    historial. Sin direcciones IP ni nombres de interfaz, sin credenciales ni rutas."""
    v = view(data_dir, now)
    if not v["configured"]:
        return {"schema": "cauce.remote-nodes/1", "configured": False, "publisher": v["publisher"]["state"], "stale": True,
                "nodes": [], "history": [], "events": []}
    nodes = [{"id": n["id"], "name": n["name"], "state": n["state"], "last_state": n["last_state"], "info_antigua": n["info_antigua"],
              "rtt_ms": n["rtt_ms"], "since": n["since"], "targets": n["targets"],
              # E25 (campo añadido, opcional): hora de este equipo a la que arrancó el proceso del agente; None = no informado
              "agent_started_at": n["agent_started_at"], "checked_at": n["checked_at"],
              "cooling_down": sorted(n["cooling_down"]),
              "queries": {k: n["queries"][k] for k in ("active", "interval_s", "paused_reason", "paused_by_restriction", "last_run_at", "runs")},
              "egress_verified": n["egress_verified"],
              # E22: disponibilidad clasificada y antigüedad de la medición de adaptadores (sin nombres ni IP)
              "availability": n["availability"], "adapters": {k: n["adapters"].get(k) for k in ("state", "age_s", "max_age_s")}}
             for n in v["nodes"]]
    hist = [{k: h[k] for k in ("ts", "node_id", "node_name", "target", "kind", "outcome", "http_status", "total_ms", "origin")}
            for h in v["history"]]
    return {"schema": "cauce.remote-nodes/1", "configured": True, "publisher": v["publisher"]["state"], "stale": v["stale"],
            "age_s": v["age_s"], "nodes": nodes, "history": hist, "events": v["events"]}
