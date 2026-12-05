"""Coordinador (MSI): registro de nodos remotos, envío de consultas y archivo de resultados.

- La credencial de cada nodo se guarda con el almacén protegido del motor (DPAPI en Windows) y solo se
  envía a direcciones de Tailscale (100.64.0.0/10) o a 127.0.0.1. Va como ``Authorization: Bearer``
  por HTTP dentro del túnel cifrado de Tailscale (WireGuard); fuera de él el coordinador se niega a enviarla.
- No hay conmutación entre nodos: si un destino responde 429/403 en un nodo, el coordinador NO lo repite
  desde otro. Cada resultado queda asociado al nodo que lo obtuvo.
- Usa sus propios archivos (``<datos>/remote/``); no toca el registro de auditoría ni la API del motor.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import secrets
import socket
import threading
import time
from typing import Any, Optional
from urllib.parse import urlsplit

from concurrent.futures import ThreadPoolExecutor

from ..audit import AuditLog
from ..config import default_data_dir
from ..secrets_store import read_secret, write_secret
from . import NODE_PREFIX, SERVICE
from .fleet import FleetError, LocationRegistry, OperationLedger, ServiceGuard, _file_lock, link_view
from .netcheck import is_allowed_peer_address

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
_TOKEN_RE = re.compile(r"^cr1\.[0-9a-f]{8}\.[A-Za-z0-9_-]{20,128}$")
MAX_RESPONSE = 2 * 1024 * 1024


class CoordinatorError(Exception):
    def __init__(self, code: str, message: str, status: Optional[int] = None, extra: Optional[dict] = None):
        super().__init__(message)
        self.code, self.message, self.status, self.extra = code, message, status, extra or {}


def default_coordinator_dir() -> str:
    return os.path.join(default_data_dir(), "remote")


def check_node_url(url: str) -> tuple[str, int]:
    u = urlsplit(url)
    if u.scheme != "http" or u.path not in ("", "/") or u.query or u.fragment or u.username or u.password:
        raise CoordinatorError("invalid_url", "La dirección del nodo debe ser http://<IP de Tailscale>:<puerto>, sin ruta")
    try:
        port = u.port
    except ValueError:
        port = None
    if not u.hostname or not port:
        raise CoordinatorError("invalid_url", "Falta la IP o el puerto del nodo")
    if not is_allowed_peer_address(u.hostname):
        raise CoordinatorError("address_not_allowed",
                               f"{u.hostname} no es una IP de Tailscale (100.64.0.0/10) ni 127.0.0.1: la credencial no se envía ahí")
    return u.hostname, port


class NodeRegistry:
    def __init__(self, data_dir: str):
        self.dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self._path = os.path.join(data_dir, "nodes.json")

    def _read(self) -> dict[str, dict[str, Any]]:
        if not os.path.exists(self._path):
            return {}
        with open(self._path, encoding="utf-8") as fh:
            return {n["id"]: n for n in json.load(fh).get("nodes", [])}

    def _write(self, nodes: dict[str, dict[str, Any]]) -> None:
        tmp = self._path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "nodes": list(nodes.values())}, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self._path)

    def _token_path(self, node_id: str) -> str:
        return os.path.join(self.dir, f"node-{node_id}.token")

    def add(self, node_id: str, url: str, token: str, note: str = "", location_id: Optional[str] = None) -> dict[str, Any]:
        if not _ID_RE.match(node_id or ""):
            raise CoordinatorError("invalid_id", "Identificador de nodo inválido (2-32: minúsculas, dígitos, '-' o '_')")
        host, port = check_node_url(url)
        if not _TOKEN_RE.match(token or ""):
            raise CoordinatorError("invalid_token", "La credencial no tiene el formato cr1.<id>.<secreto>")
        nodes = self._read()
        rec = {"id": node_id, "url": f"http://{host}:{port}", "note": note[:200],
               "token_id": token.split(".")[1], "added_at": round(time.time(), 3)}
        if location_id:                    # E27: un registro sin ubicación sigue siendo válido (nodos anteriores)
            rec["location_id"] = location_id
        rec["status"] = "activo"
        rec["token_storage"] = write_secret(self._token_path(node_id), token)
        nodes[node_id] = rec
        self._write(nodes)
        return rec

    def remove(self, node_id: str) -> None:
        nodes = self._read()
        if node_id not in nodes:
            raise CoordinatorError("unknown_node", "Nodo no registrado")
        del nodes[node_id]
        self._write(nodes)
        try:
            os.remove(self._token_path(node_id))
        except OSError:
            pass

    def list(self) -> list[dict[str, Any]]:
        return list(self._read().values())

    def update(self, node_id: str, **fields: Any) -> dict[str, Any]:
        """E27: estado (activo/pausado/revocado), ubicación. Nunca toca la credencial."""
        nodes = self._read()
        if node_id not in nodes:
            raise CoordinatorError("unknown_node", "Nodo no registrado")
        nodes[node_id].update(fields)
        self._write(nodes)
        return nodes[node_id]

    def revoke(self, node_id: str, reason: str = "") -> dict[str, Any]:
        """E27: revocación en el COORDINADOR: se borra la credencial guardada y el nodo queda «revocado» (sigue en el
        registro para la auditoría; no se le envía nada). Hay que revocarla también EN EL NODO (token revoke)."""
        rec = self.update(node_id, status="revocado", revoked_at=round(time.time(), 3), revoked_reason=reason[:200])
        p = self._token_path(node_id)
        try:
            n = os.path.getsize(p)
            with open(p, "r+b") as fh:
                fh.write(b"\0" * n)
            os.remove(p)
        except OSError:
            pass
        return rec

    def get(self, node_id: str) -> dict[str, Any]:
        n = self._read().get(node_id)
        if not n:
            raise CoordinatorError("unknown_node", f"Nodo no registrado: {node_id}")
        return n

    def token(self, node_id: str) -> str:
        if (self._read().get(node_id) or {}).get("status") == "revocado":
            raise CoordinatorError("node_revoked", f"El nodo {node_id} está revocado: no se le envía la credencial")
        try:
            return read_secret(self._token_path(node_id)).strip()
        except OSError as e:
            raise CoordinatorError("token_unreadable", f"No se pudo leer la credencial del nodo {node_id}: {e.__class__.__name__}")


class NodeClient:
    """Cliente HTTP del agente. No usa proxies del sistema ni sigue redirecciones."""

    def __init__(self, url: str, token: str, timeout: float = 40.0):
        self.host, self.port = check_node_url(url)
        self._token = token
        self.timeout = timeout

    def call(self, method: str, path: str, body: Optional[dict] = None, auth: bool = True) -> tuple[dict[str, Any], float]:
        hc = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        headers = {"Host": f"{self.host}:{self.port}", "Accept": "application/json"}
        if auth:
            headers["Authorization"] = f"Bearer {self._token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        t0 = time.perf_counter()
        phase = "connect"            # en qué fase falló: al conectar (red/ruta) o esperando la respuesta (nodo/ruta lenta)
        try:
            try:
                hc.connect()
                phase = "read"
                hc.request(method, NODE_PREFIX + path, body=data, headers=headers)
                r = hc.getresponse()
                raw = r.read(MAX_RESPONSE + 1)
            except (socket.timeout, TimeoutError) as e:
                raise CoordinatorError("node_timeout", "El nodo no respondió a tiempo", None,
                                       {"phase": phase, "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1)}) from e
            except (OSError, http.client.HTTPException) as e:
                raise CoordinatorError("node_unreachable", f"No se pudo hablar con el nodo: {e.__class__.__name__}", None,
                                       {"phase": phase, "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1)}) from e
        finally:
            hc.close()
        rtt = round((time.perf_counter() - t0) * 1000, 2)
        if len(raw) > MAX_RESPONSE:
            raise CoordinatorError("bad_response", "Respuesta del nodo demasiado grande", r.status)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise CoordinatorError("bad_response", "El nodo no devolvió JSON (¿otro servicio en ese puerto?)", r.status)
        if r.status != 200:
            err = payload.get("error", {}) if isinstance(payload, dict) else {}
            raise CoordinatorError(str(err.get("code") or "node_error"), str(err.get("message") or f"HTTP {r.status}"),
                                   r.status, {k: v for k, v in err.items() if k not in ("code", "message", "status")})
        if not isinstance(payload, dict):
            raise CoordinatorError("bad_response", "Respuesta inesperada del nodo", r.status)
        return payload, rtt


def _iface_meta(m: Any) -> Optional[dict[str, Any]]:
    """Antigüedad de la medición de adaptadores del nodo (lista blanca de campos; sin texto de error)."""
    if not isinstance(m, dict):
        return None
    num = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None  # noqa: E731
    state = m.get("state") if m.get("state") in ("pending", "fresh", "stale", "expired", "disabled") else "unknown"
    return {"state": state, "measured_at": num(m.get("measured_at")), "age_s": num(m.get("age_s")),
            "stale_after_s": num(m.get("stale_after_s")), "max_age_s": num(m.get("max_age_s")),
            "refreshing": bool(m.get("refreshing")),
            "last_error": str(m["last_error"])[:40] if m.get("last_error") else None}


class Coordinator:
    # E27: las comprobaciones de varios nodos se hacen en paralelo, con este máximo de hilos (un nodo caído tarda el
    # tiempo de espera completo y antes bloqueaba a todos los demás)
    MAX_PARALLEL_CHECKS = 8

    def __init__(self, data_dir: Optional[str] = None):
        self.dir = data_dir or default_coordinator_dir()
        self.registry = NodeRegistry(self.dir)
        self.audit = AuditLog(os.path.join(self.dir, "coordinator-audit.jsonl"))
        self._results = os.path.join(self.dir, "results.jsonl")
        self._health = os.path.join(self.dir, "health.jsonl")
        # E27: ubicaciones autorizadas, restricciones globales por servicio y registro de operaciones
        self.locations = LocationRegistry(self.dir)
        # el historial de operaciones delata un service_guard.json borrado (falla cerrado en vez de «sin bloqueos»)
        self.guard = ServiceGuard(self.dir, history_marker=os.path.join(self.dir, "operations.jsonl"))
        self.ledger = OperationLedger(self.dir)
        self._targets: dict[str, dict[str, Any]] = {}      # último /info de cada nodo: destino -> {kind, destination, service}
        self.calls = 0                                      # peticiones HTTP a nodos (para medir la supervisión)
        self._last_state: dict[str, str] = {}

    _append_lock = threading.Lock()

    def _append(self, path: str, rec: dict[str, Any]) -> None:
        """E27.1 (hallado en la MSI): las comprobaciones en paralelo escribían health.jsonl a la vez y en Windows una
        escritura en modo «a» NO es atómica: se mezclaban líneas (~1,5 %). Ahora: candado del proceso + candado de
        archivo entre procesos, y una sola escritura de la línea completa."""
        data = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
        with self._append_lock, _file_lock(path + ".lock"):
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)

    HEALTH_ROTATE_BYTES = 5_000_000     # E27: health.jsonl ya no crece sin límite: al pasar de 5 MB se archiva una vez
                                        # (health.jsonl.1) y se empieza de nuevo; como máximo ~10 MB en disco

    def _rotate(self, path: str) -> None:
        try:
            with self._append_lock, _file_lock(path + ".lock"):
                if os.path.getsize(path) > self.HEALTH_ROTATE_BYTES:
                    os.replace(path, path + ".1")
        except OSError:
            pass

    def _client(self, node_id: str, timeout: float = 40.0) -> NodeClient:
        n = self.registry.get(node_id)
        return _CountingClient(self, n["url"], self.registry.token(node_id), timeout)

    def check(self, node_id: str) -> dict[str, Any]:
        """Disponibilidad, latencia hasta el nodo y estado. Deja constancia en health.jsonl."""
        n = self.registry.get(node_id)
        rec: dict[str, Any] = {"ts": round(time.time(), 3), "node_id": node_id, "url": n["url"], "state": "offline",
                               "rtt_ms": None, "detail": "", "version": None, "targets": [], "cooling_down": {},
                               "location_id": n.get("location_id")}
        if n.get("status") == "revocado":
            rec.update(state="revoked", detail="Nodo revocado en el coordinador: no se comprueba ni se le envía nada")
            return rec
        call = "/ping"
        try:
            c = self._client(node_id, timeout=10.0)
            ping, rtt = c.call("GET", "/ping", auth=False)
            if ping.get("service") != SERVICE:
                raise CoordinatorError("bad_response", "En esa dirección responde otro servicio")
            rec["rtt_ms"] = rtt
            call = "/info"
            info, rtt2 = c.call("GET", "/info")
            rec["rtt_ms"] = min(rtt, rtt2)
            if info.get("node_id") != node_id:
                rec.update(state="mismatch", detail=f"El nodo se identifica como {info.get('node_id')!r}, no como {node_id!r}")
            else:
                rec.update(state="online", version=info.get("version"), targets=sorted(info.get("targets", {})),
                           cooling_down=info.get("cooling_down", {}), hostname=info.get("hostname"),
                           egress_check_configured=info.get("egress_check_configured"),
                           interfaces=info.get("interfaces"), last_seq=info.get("last_seq"), info=info,
                           # agentes anteriores no lo devuelven: None = «no informado», nunca «medición actual»
                           interfaces_meta=_iface_meta(info.get("interfaces_meta")),
                           # E27: un agente anterior no los devuelve (None = no informado)
                           features=[str(f)[:20] for f in (info.get("features") or [])][:10],
                           links=info.get("links") if isinstance(info.get("links"), dict) else None,
                           node_location=(info.get("location") or {}).get("id") if isinstance(info.get("location"), dict) else None)
                self._targets[node_id] = {k: v for k, v in (info.get("targets") or {}).items() if isinstance(v, dict)}
                if rec["node_location"] and n.get("location_id") and rec["node_location"] != n["location_id"]:
                    rec.update(state="mismatch", detail=f"El nodo dice pertenecer a la ubicación {rec['node_location']!r}, "
                                                        f"no a {n['location_id']!r}")
        except CoordinatorError as e:
            state = {"node_unreachable": "offline", "node_timeout": "offline", "unauthorized": "unauthorized",
                     "token_revoked": "unauthorized", "peer_not_allowed": "unauthorized",
                     "credentials_locked": "locked"}.get(e.code, "error")
            rec.update(state=state, detail=f"{e.code}: {e.message}", error_code=e.code, failed_call=call,
                       failed_phase=e.extra.get("phase"), failed_after_ms=e.extra.get("elapsed_ms"))
        self._append(self._health, {k: v for k, v in rec.items() if k not in ("info", "interfaces", "links")})
        self._rotate(self._health)
        # E27: la auditoría encadenada solo anota los CAMBIOS de estado de cada nodo (y la primera comprobación tras
        # arrancar). Cada comprobación sigue en health.jsonl. Antes, con 50 nodos cada 30 s, eran ~120 MB al día.
        if self._last_state.get(node_id) != rec["state"]:
            self.audit.record("remote.check", f"Nodo {node_id}: {rec['state']}", node_id=node_id, state=rec["state"],
                              rtt_ms=rec["rtt_ms"], previous=self._last_state.get(node_id))
            self._last_state[node_id] = rec["state"]
        return rec

    def service_of(self, node_id: str, target: str) -> str:
        """E27: identidad GLOBAL del servicio consultado, común a todos los nodos. Si el nodo declara ``service`` en su
        lista se usa; si no, el NOMBRE DEL EQUIPO de destino (lo que el servicio ve como un mismo sitio)."""
        return self.service_keys(node_id, target)[0]

    def service_keys(self, node_id: str, target: str) -> list[str]:
        """E27.1: TODAS las claves con las que se bloquea un destino: el servicio declarado y el equipo de destino. Así
        un bloqueo no se esquiva declarando otro nombre de servicio, ni desde otro nodo, conexión o identidad."""
        t = (self._targets.get(node_id) or {}).get(target)
        if t is None:
            chk = self.check(node_id)
            if node_id not in self._targets:
                raise CoordinatorError("node_unreachable" if chk["state"] == "offline" else "node_not_ready",
                                       f"No se conoce la lista de destinos del nodo {node_id} ({chk['state']}): no se envía nada",
                                       503)
            t = self._targets[node_id].get(target)
            if t is None:
                raise CoordinatorError("unknown_target", "Destino no incluido en la lista blanca de este nodo", 404)
        dest = str(t.get("destination") or "")
        host = (urlsplit(dest).hostname if "://" in dest else dest.rpartition(":")[0] or dest) or ""
        keys = [str(t["service"]).lower()] if t.get("service") else []
        keys.append((host or f"{node_id}:{target}").lower())
        return list(dict.fromkeys(keys))

    LOOKUP_ATTEMPTS = 3
    LOOKUP_PAUSE_S = 1.0

    def lookup(self, node_id: str, request_id: str) -> dict[str, Any]:
        """E27.1: busca el resultado de ``request_id`` LEYENDO el nodo (GET), nunca reenviando la consulta.
        Devuelve {"state": "found"|"in_progress"|"unknown", "result": ...}. Con un agente anterior (sin búsqueda por
        identificador) lee los últimos resultados y filtra aquí."""
        c = self._client(node_id, timeout=10.0)
        try:
            payload, _ = c.call("GET", f"/results?request_id={request_id}")
            st = payload.get("state")
            if st in ("found", "in_progress", "unknown"):
                return {"state": st, "result": payload.get("result")}
        except CoordinatorError as e:
            if e.code != "unsupported_parameter":
                raise
        info, _ = c.call("GET", "/info")
        last = int(info.get("last_seq") or 0)
        payload, _ = c.call("GET", f"/results?since={max(0, last - 200)}&limit=200")
        hit = next((r for r in payload.get("results") or [] if r.get("request_id") == request_id), None)
        return {"state": "found" if hit else "unknown", "result": hit}

    def _recover_by_read(self, node_id: str, request_id: str) -> Optional[dict[str, Any]]:
        """Tras perder la respuesta: unas pocas LECTURAS espaciadas. None si el resultado sigue sin conocerse."""
        for i in range(self.LOOKUP_ATTEMPTS):
            time.sleep(self.LOOKUP_PAUSE_S)
            try:
                found = self.lookup(node_id, request_id)
            except CoordinatorError:
                continue
            if found["state"] == "found" and isinstance(found.get("result"), dict):
                return found["result"]
        return None

    def run(self, node_id: str, target: str, request_id: Optional[str] = None, link: Optional[str] = None,
            actor: str = "") -> dict[str, Any]:
        """Pide al nodo una consulta de su lista blanca.

        E27/E27.1, en este orden y fallando cerrado:
        1. estado del nodo y su domicilio (sin domicilio registrado: solo supervisión, no ejecuta);
        2. registro de la operación ANTES de enviar (identificador ya usado -> no se envía);
        3. permiso GLOBAL del servicio (bloqueos, límites declarados y cupos, compartidos entre procesos);
        4. envío UNA vez. Si la respuesta se pierde, se recupera LEYENDO el nodo (GET por identificador), nunca
           reenviando el POST; si no aparece, queda INCIERTA;
        5. una restricción del servicio se registra ANTES de liberar el permiso de ejecución."""
        request_id = request_id or secrets.token_urlsafe(12)
        n = self.registry.get(node_id)
        if n.get("status") in ("revocado", "pausado", "retirado"):
            raise CoordinatorError("node_" + {"revocado": "revoked", "pausado": "paused", "retirado": "removed"}[n["status"]],
                                   f"El nodo {node_id} está {n['status']}: no se le envían consultas", 409)
        keys = self.service_keys(node_id, target)
        service = keys[0]
        ok_loc, why = self.locations.permits(n.get("location_id"), keys)
        if not ok_loc:
            self.audit.record("remote.job_refused", f"{node_id}/{target}: {why}", node_id=node_id, target=target, code="location")
            raise CoordinatorError("location_not_permitted", f"No se consulta desde {node_id}: {why}", 403)
        try:
            prev = self.ledger.begin(request_id, node_id, target, service, link, actor)
        except FleetError as e:
            raise CoordinatorError(e.code, e.message, e.status, e.extra) from e
        if prev is not None:
            raise CoordinatorError("duplicate_operation",
                                   f"La operación {request_id} ya consta ({prev.get('state')}): no se vuelve a enviar", 409,
                                   {"operation": {k: prev.get(k) for k in ("op_id", "state", "node_id", "target", "ts")}})
        try:
            lease = self.guard.admit(keys)
        except FleetError as e:
            self._finish(request_id, "blocked", code=e.code)
            raise CoordinatorError(e.code, e.message, e.status, e.extra)
        c = self._client(node_id)
        t0 = time.time()
        body: dict[str, Any] = {"target": target, "request_id": request_id}
        if link:
            body["link"] = link
        block = None
        try:
            try:
                result, rtt = c.call("POST", "/jobs", body)
            except CoordinatorError as e:
                sent = e.code == "node_timeout" or e.extra.get("phase") == "read"
                if not sent:
                    # El nodo respondió con un rechazo (no ejecutó) o no se pudo conectar (no llegó): no es incierto.
                    self._finish(request_id, "failed", code=e.code)
                    self.audit.record("remote.job_failed", f"{node_id}/{target}: {e.code}", node_id=node_id, target=target,
                                      code=e.code, ledger="failed")
                    if e.code in ("target_cooling_down",):
                        self.guard.note(keys, "blocked_by_target", node_id, link, e.extra.get("retry_after_s"))
                    raise
                # Respuesta perdida con la consulta ya enviada: se LEE el nodo; NUNCA se reenvía el POST.
                recovered = self._recover_by_read(node_id, request_id)
                if recovered is None:
                    self._finish(request_id, "uncertain", code=e.code,
                                 reason="respuesta perdida y el nodo no muestra el resultado al leerlo")
                    self.audit.record("remote.job_uncertain", f"{node_id}/{target}: resultado incierto", node_id=node_id,
                                      target=target, request_id=request_id)
                    raise CoordinatorError("operation_uncertain",
                                           "Resultado DESCONOCIDO: no se reenvía. Se concilia leyendo los resultados del "
                                           "nodo o lo resuelve una persona.", 409, {"op_id": request_id}) from e
                result, rtt = dict(recovered, recovered_by_read=True), None
            link_used = (result.get("link_used") or {}).get("link_id") if isinstance(result.get("link_used"), dict) else None
            http = result.get("http") if isinstance(result.get("http"), dict) else {}
            # la restricción consta en disco ANTES de soltar el permiso: ningún otro proceso puede colarse entre medias
            block = self.guard.note(keys, result.get("outcome"), node_id, link_used, _num(http.get("retry_after")),
                                    http.get("status"))
        except FleetError as e:
            self._finish(request_id, "uncertain", code=e.code, reason="no se pudo registrar el resultado del servicio")
            raise CoordinatorError(e.code, e.message, e.status, {"op_id": request_id}) from e
        finally:
            self.guard.release(keys, lease)
        state = ("uncertain" if result.get("outcome") == "uncertain" else "blocked" if block else
                 "ok" if result.get("ok") else "failed")
        self._finish(request_id, state, outcome=result.get("outcome"), node_seq=result.get("seq"),
                     link=link_used, replayed=bool(result.get("replayed")))
        rec = {"received_at": round(time.time(), 3), "coordinator": socket.gethostname(), "node_id": node_id,
               "round_trip_ms": rtt, "requested_at": round(t0, 3), "result": result, "service": service}
        if block:
            rec["service_blocked"] = block
        self._append(self._results, rec)
        lk = result.get("link") or {}
        self.audit.record("remote.job", f"{node_id}/{target}: {result.get('outcome')}", node_id=node_id, target=target,
                          outcome=result.get("outcome"), node_seq=result.get("seq"), request_id=request_id,
                          local_ip=lk.get("local_ip"), egress_ip=lk.get("egress_ip"),
                          egress_verified=lk.get("egress_verified"), link_id=link_used, service=service,
                          service_blocked=bool(block))
        return rec

    def _finish(self, op_id: str, state: str, **summary: Any) -> None:
        try:
            self.ledger.finish(op_id, state, **summary)
        except OSError as e:
            raise CoordinatorError("ledger_storage_failed", "No se pudo anotar el resultado de la operación: el registro "
                                   "queda bloqueado y no se envía nada más hasta recuperarlo.", 503,
                                   {"op_id": op_id, "state": state}) from e

    def reconcile(self, op_id: str) -> dict[str, Any]:
        """E27: concilia una operación INCIERTA LEYENDO los resultados del nodo (nunca reenviándola)."""
        op = self.ledger.ops.get(op_id)
        if not op or op.get("state") != "uncertain":
            raise CoordinatorError("not_uncertain", "Solo se concilian operaciones inciertas", 409)
        found = self.lookup(op["node_id"], op_id)
        hit = found.get("result") if found["state"] == "found" else None
        if hit is None:
            return {"op_id": op_id, "state": "uncertain", "found": False, "node_state": found["state"],
                    "detail": "El nodo no muestra ese resultado: decide una persona (ejecutada/no_ejecutada)"}
        st = "uncertain" if hit.get("outcome") == "uncertain" else ("ok" if hit.get("ok") else "failed")
        if st != "uncertain":
            self._finish(op_id, st, outcome=hit.get("outcome"), node_seq=hit.get("seq"), reconciled=True)
        return {"op_id": op_id, "state": st, "found": True, "outcome": hit.get("outcome")}

    def fetch_results(self, node_id: str, since: int = 0, limit: int = 100) -> dict[str, Any]:
        payload, _ = self._client(node_id).call("GET", f"/results?since={int(since)}&limit={int(limit)}")
        return payload

    def check_many(self, node_ids: list[str]) -> dict[str, dict[str, Any]]:
        """E27: comprueba varios nodos EN PARALELO (máximo MAX_PARALLEL_CHECKS a la vez). El resultado es el mismo que
        llamar a check() con cada uno; solo cambia el tiempo total cuando hay nodos caídos."""
        if len(node_ids) <= 1:
            return {i: self.check(i) for i in node_ids}
        with ThreadPoolExecutor(max_workers=min(self.MAX_PARALLEL_CHECKS, len(node_ids)),
                                thread_name_prefix="cauce-check") as ex:
            return dict(zip(node_ids, ex.map(self.check, node_ids)))

    def sweep(self, node_ids: Optional[list[str]] = None) -> dict[str, Any]:
        """Una pasada: comprueba cada nodo y ejecuta UNA vez cada destino de su lista. Sin reintentos ni conmutación."""
        out: dict[str, Any] = {"started_at": round(time.time(), 3), "nodes": []}
        ids = [n["id"] for n in self.registry.list() if not node_ids or n["id"] in node_ids]
        checks = self.check_many(ids)
        for nid in ids:
            n = {"id": nid}
            chk = checks[nid]
            entry: dict[str, Any] = {"check": chk, "jobs": []}
            if chk["state"] == "online":
                for target in chk["targets"]:
                    try:
                        entry["jobs"].append(self.run(n["id"], target))
                    except CoordinatorError as e:
                        entry["jobs"].append({"node_id": n["id"], "error": {"target": target, "code": e.code,
                                                                            "message": e.message, **e.extra}})
            out["nodes"].append(entry)
        out["finished_at"] = round(time.time(), 3)
        return out


def _num(v: Any) -> Optional[float]:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


class _CountingClient(NodeClient):
    """NodeClient que cuenta las peticiones (supervisión medible en el laboratorio de rendimiento)."""

    def __init__(self, co: "Coordinator", url: str, token: str, timeout: float):
        super().__init__(url, token, timeout)
        self._co = co

    def call(self, method: str, path: str, body: Optional[dict] = None, auth: bool = True):
        self._co.calls += 1
        return super().call(method, path, body, auth)


def render_report(sweep: dict[str, Any], simulated: bool) -> str:
    """Informe en Markdown de una pasada, con la evidencia del enlace por consulta."""
    L: list[str] = ["# Informe de nodos remotos", ""]
    L.append("**SIMULACIÓN LOCAL: agente y coordinador en la misma máquina por 127.0.0.1. No demuestra nada sobre "
             "Tailscale ni sobre la conexión de otro domicilio.**" if simulated else
             "Pasada real del coordinador. Lo que cada fila demuestra depende de la columna «Salida verificada».")
    L += ["", f"- Inicio: {time.strftime('%Y-%m-%d %H:%M:%S %z', time.localtime(sweep['started_at']))}",
          f"- Coordinador: {socket.gethostname()}", ""]
    for entry in sweep["nodes"]:
        c = entry["check"]
        L += [f"## Nodo `{c['node_id']}` — {c['state']}", "",
              f"- Dirección: {c['url']}", f"- Latencia MSI→nodo (ida y vuelta HTTP): {c['rtt_ms']} ms",
              f"- Versión: {c.get('version')}; equipo: {c.get('hostname')}",
              f"- Servidor propio de comprobación de salida configurado: {'sí' if c.get('egress_check_configured') else 'NO'}"]
        if c["detail"]:
            L.append(f"- Detalle: {c['detail']}")
        for i in c.get("interfaces") or []:
            L.append(f"- Interfaz: {i.get('name')} ({i.get('kind')}), IP {', '.join(i.get('ips') or []) or '-'}, puerta {i.get('gateway') or '-'}")
        if entry["jobs"]:
            L += ["", "| Destino | Tipo | Resultado | HTTP | Total ms | IP local | Interfaz | IP vista por servidor propio | Salida a internet verificada |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for j in entry["jobs"]:
            if "error" in j:
                e = j["error"]
                L.append(f"| {e['target']} | - | NO EJECUTADO: {e['code']} | - | - | - | - | - | no |")
                continue
            r = j["result"]
            link = r.get("link") or {}
            iface = (link.get("interface") or {}).get("name") or "no identificada"
            L.append(f"| {r['target']} | {r['kind']} | {r['outcome']} | {(r.get('http') or {}).get('status', '-')} | "
                     f"{r['latency_ms'].get('total')} | {link.get('local_ip') or '-'} | {iface if link else '-'} | "
                     f"{link.get('egress_ip') or '-'} | "
                     f"{('sí (' + str(link.get('egress_source')) + ')') if link.get('egress_verified') else 'NO'} |")
            if link.get("via_tailscale"):
                L.append(f"| ↳ aviso | | la consulta salió por la IP de Tailscale del nodo, no por su conexión de internet | | | | | | |")
        L.append("")
    return "\n".join(L) + "\n"
