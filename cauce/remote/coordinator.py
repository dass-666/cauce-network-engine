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
import time
from typing import Any, Optional
from urllib.parse import urlsplit

from ..audit import AuditLog
from ..config import default_data_dir
from ..secrets_store import read_secret, write_secret
from . import NODE_PREFIX, SERVICE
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

    def add(self, node_id: str, url: str, token: str, note: str = "") -> dict[str, Any]:
        if not _ID_RE.match(node_id or ""):
            raise CoordinatorError("invalid_id", "Identificador de nodo inválido (2-32: minúsculas, dígitos, '-' o '_')")
        host, port = check_node_url(url)
        if not _TOKEN_RE.match(token or ""):
            raise CoordinatorError("invalid_token", "La credencial no tiene el formato cr1.<id>.<secreto>")
        nodes = self._read()
        rec = {"id": node_id, "url": f"http://{host}:{port}", "note": note[:200],
               "token_id": token.split(".")[1], "added_at": round(time.time(), 3)}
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

    def get(self, node_id: str) -> dict[str, Any]:
        n = self._read().get(node_id)
        if not n:
            raise CoordinatorError("unknown_node", f"Nodo no registrado: {node_id}")
        return n

    def token(self, node_id: str) -> str:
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
    def __init__(self, data_dir: Optional[str] = None):
        self.dir = data_dir or default_coordinator_dir()
        self.registry = NodeRegistry(self.dir)
        self.audit = AuditLog(os.path.join(self.dir, "coordinator-audit.jsonl"))
        self._results = os.path.join(self.dir, "results.jsonl")
        self._health = os.path.join(self.dir, "health.jsonl")

    def _append(self, path: str, rec: dict[str, Any]) -> None:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _client(self, node_id: str, timeout: float = 40.0) -> NodeClient:
        n = self.registry.get(node_id)
        return NodeClient(n["url"], self.registry.token(node_id), timeout)

    def check(self, node_id: str) -> dict[str, Any]:
        """Disponibilidad, latencia hasta el nodo y estado. Deja constancia en health.jsonl."""
        n = self.registry.get(node_id)
        rec: dict[str, Any] = {"ts": round(time.time(), 3), "node_id": node_id, "url": n["url"], "state": "offline",
                               "rtt_ms": None, "detail": "", "version": None, "targets": [], "cooling_down": {}}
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
                           interfaces_meta=_iface_meta(info.get("interfaces_meta")))
        except CoordinatorError as e:
            state = {"node_unreachable": "offline", "node_timeout": "offline", "unauthorized": "unauthorized",
                     "token_revoked": "unauthorized", "peer_not_allowed": "unauthorized",
                     "credentials_locked": "locked"}.get(e.code, "error")
            rec.update(state=state, detail=f"{e.code}: {e.message}", error_code=e.code, failed_call=call,
                       failed_phase=e.extra.get("phase"), failed_after_ms=e.extra.get("elapsed_ms"))
        self._append(self._health, {k: v for k, v in rec.items() if k not in ("info", "interfaces")})
        self.audit.record("remote.check", f"Nodo {node_id}: {rec['state']}", node_id=node_id, state=rec["state"], rtt_ms=rec["rtt_ms"])
        return rec

    def run(self, node_id: str, target: str, request_id: Optional[str] = None) -> dict[str, Any]:
        """Pide al nodo una consulta de su lista blanca. Si la respuesta se pierde, se recupera con el mismo request_id."""
        request_id = request_id or secrets.token_urlsafe(12)
        c = self._client(node_id)
        t0 = time.time()
        body = {"target": target, "request_id": request_id}
        try:
            result, rtt = c.call("POST", "/jobs", body)
        except CoordinatorError as e:
            if e.code != "node_timeout":
                self.audit.record("remote.job_failed", f"{node_id}/{target}: {e.code}", node_id=node_id, target=target, code=e.code)
                raise
            time.sleep(1.0)   # el nodo guarda el resultado por request_id: no se ejecuta dos veces
            result, rtt = c.call("POST", "/jobs", body)
        rec = {"received_at": round(time.time(), 3), "coordinator": socket.gethostname(), "node_id": node_id,
               "round_trip_ms": rtt, "requested_at": round(t0, 3), "result": result}
        self._append(self._results, rec)
        link = result.get("link") or {}
        self.audit.record("remote.job", f"{node_id}/{target}: {result.get('outcome')}", node_id=node_id, target=target,
                          outcome=result.get("outcome"), node_seq=result.get("seq"), request_id=request_id,
                          local_ip=link.get("local_ip"), egress_ip=link.get("egress_ip"),
                          egress_verified=link.get("egress_verified"))
        return rec

    def fetch_results(self, node_id: str, since: int = 0, limit: int = 100) -> dict[str, Any]:
        payload, _ = self._client(node_id).call("GET", f"/results?since={int(since)}&limit={int(limit)}")
        return payload

    def sweep(self, node_ids: Optional[list[str]] = None) -> dict[str, Any]:
        """Una pasada: comprueba cada nodo y ejecuta UNA vez cada destino de su lista. Sin reintentos ni conmutación."""
        out: dict[str, Any] = {"started_at": round(time.time(), 3), "nodes": []}
        for n in self.registry.list():
            if node_ids and n["id"] not in node_ids:
                continue
            chk = self.check(n["id"])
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
