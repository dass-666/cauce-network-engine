"""Agente remoto: servidor HTTP mínimo que ejecuta consultas de solo lectura de una lista blanca.

Lo que hace que NO sea un proxy:

- La petición ``POST /node/v1/jobs`` solo admite ``{"target": "<nombre>", "request_id": "<opcional>"}``.
  Cualquier otro campo (``url``, ``headers``, ``method``, ``body``...) se rechaza con 400.
- El nombre debe existir en la configuración LOCAL del nodo; el coordinador no puede añadir destinos.
- No hay CONNECT, no hay reenvío de cuerpos ni de cabeceras, no se siguen redirecciones.

Controles de acceso, en este orden: IP de origen en ``allowed_peers`` → cabecera Host exacta → sin
cabecera Origin (ningún navegador) → credencial ``read`` del almacén del nodo (mismo modelo que
cauce/tokens.py: solo se guarda el hash, DPAPI en Windows, revocación verificada).

No modifica rutas, adaptadores ni cortafuegos: solo abre un puerto de escucha en una IP ya existente.
"""
from __future__ import annotations

import collections
import json
import os
import platform
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlsplit

from .. import __version__
from ..audit import AuditLog
from ..tokens import SCOPE_READ, AccessLog, Principal, TokenError, TokenStore
from . import NODE_API, NODE_PREFIX, SERVICE
from . import probes
from .ifcache import FRESH, InterfaceCache
from .links import LinkError, LinkManager
from .netcheck import detect_tailscale_ip, resolve_listen_host

MAX_BODY = 4096
MAX_RESULTS_MEMORY = 500
EGRESS_TTL_S = 60.0
INTERFACES_TTL_S = 60.0          # cada cuánto se vuelve a medir la lista de adaptadores (en segundo plano)
INTERFACES_MAX_AGE_S = 300.0     # más antigua que esto, la medición no se usa ni se muestra
# Al arrancar NO se espera a la primera medición: el servidor atiende enseguida y responde «pending» hasta que llegue.
_REQ_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
JOB_FIELDS = {"target", "request_id", "link"}     # E27: «link» opcional (id de conexión del nodo o «auto»)
FEATURES = ["links", "ops_journal", "location"]   # E27: el coordinador detecta así un agente multiconexión
RESULTS_ROTATE_BYTES = 5_000_000
RESULTS_KEEP_LINES = 2000


class NodeError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


class _ReadOnlyTokenStore(TokenStore):
    """El agente SOLO lee el almacén de credenciales; quien lo escribe es ``cauce.remote token ...``.

    Así no hay dos procesos escribiendo el mismo archivo: una recarga del agente nunca puede pisar una
    revocación recién guardada por la línea de órdenes.
    """

    def _write_verified(self) -> None:
        return None


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # En Windows SO_REUSEADDR permitiría a otro proceso apropiarse del puerto.
    allow_reuse_address = sys.platform != "win32"


class NodeAgent:
    def __init__(self, cfg: dict, detector: Callable[[], Optional[str]] = detect_tailscale_ip,
                 interfaces: Optional[Callable[[], list[dict[str, Any]]]] = probes.system_interfaces,
                 ssl_context=None):
        self.cfg = cfg
        self.node_id: str = cfg["node_id"]
        self.host = resolve_listen_host(cfg["listen"]["host"], detector)   # nunca 0.0.0.0
        self.peers = set(cfg["allowed_peers"])
        self.targets: dict[str, dict[str, Any]] = cfg["targets"]
        self.limits = cfg["limits"]
        self._ssl_context = ssl_context
        d = cfg["data_dir"]
        os.makedirs(d, exist_ok=True)
        self._token_path = os.path.join(d, "tokens.dat")
        self._tokens_lock = threading.Lock()
        self._load_tokens()
        self.access = AccessLog(os.path.join(d, "access.jsonl"))
        self.audit = AuditLog(os.path.join(d, "node-audit.jsonl"))
        self._results_path = os.path.join(d, "results.jsonl")
        self._ops_path = os.path.join(d, "ops.jsonl")
        self._results: collections.deque[dict[str, Any]] = collections.deque(maxlen=MAX_RESULTS_MEMORY)
        self._state = threading.Lock()
        self._by_request: collections.OrderedDict[str, Optional[dict[str, Any]]] = collections.OrderedDict()
        self._seq = self._resume_seq()
        self._recent_jobs: collections.deque[float] = collections.deque()
        self._last_run: dict[str, float] = {}
        self._cooldown: dict[str, float] = {}
        self._slots = threading.BoundedSemaphore(int(self.limits["max_concurrent"]))
        self._egress_cache: Optional[dict[str, Any]] = None
        # La detección de adaptadores (PowerShell en Windows) tarda segundos: la hace un hilo aparte y las peticiones
        # solo leen la última medición, con su hora y su edad. Ver ifcache.py.
        self._ifaces: Optional[InterfaceCache] = (
            InterfaceCache(interfaces, INTERFACES_TTL_S, INTERFACES_MAX_AGE_S, on_error=self._iface_error)
            if interfaces else None)
        self.location = cfg.get("location")
        self.links: Optional[LinkManager] = None
        if cfg.get("links"):
            self.links = LinkManager(cfg["links"], cfg.get("continuity") or {}, self._iface_snapshot, self._link_probe, d,
                                     audit=self.audit, node_id=self.node_id)
        self._recover_ops()
        self.started = time.time()
        agent = self

        class Handler(BaseHTTPRequestHandler):
            server_version = f"CauceNode/{__version__}"
            sys_version = ""

            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                agent._dispatch(self, "GET")

            def do_POST(self):
                agent._dispatch(self, "POST")

        self.httpd = _Server((self.host, int(cfg["listen"]["port"])), Handler)
        self.port = self.httpd.server_address[1]
        self._thread: Optional[threading.Thread] = None
        self.audit.record("node.started", f"Agente {self.node_id} escuchando en {self.host}:{self.port}",
                          node_id=self.node_id, listen=f"{self.host}:{self.port}", peers=sorted(self.peers),
                          targets=sorted(self.targets))

    # --- credenciales ---------------------------------------------------
    def _mtime(self) -> tuple[int, int]:
        try:
            st = os.stat(self._token_path)
            return st.st_mtime_ns, st.st_size
        except OSError:
            return 0, 0

    def _load_tokens(self) -> None:
        self.tokens = _ReadOnlyTokenStore(self._token_path)
        self._tokens_mtime = self._mtime()
        self._tokens_loaded = time.monotonic()

    def _authenticate(self, h: BaseHTTPRequestHandler) -> Principal:
        a = h.headers.get("Authorization") or ""
        presented = a[7:].strip() if a.startswith("Bearer ") else ""
        with self._tokens_lock:
            # 'cauce.remote token create|revoke' escribe el almacén desde otro proceso: se relee al cambiar.
            stale = self._mtime() != self._tokens_mtime
            locked_retry = self.tokens.locked and time.monotonic() - self._tokens_loaded > 5.0
            if stale or locked_retry:
                self._load_tokens()
            store = self.tokens
        try:
            p = store.verify(presented)
        except TokenError as e:
            raise NodeError(e.status, e.code, e.message)
        if p.scope != SCOPE_READ:
            raise NodeError(403, "insufficient_scope", "El agente solo admite credenciales read creadas en este nodo")
        return p

    # --- interfaces y salida --------------------------------------------
    def interfaces(self) -> list[dict[str, Any]]:
        """Última lista utilizable de adaptadores. Nunca espera a la detección (vacía si no hay o está caducada)."""
        return self._ifaces.interfaces() if self._ifaces else []

    def _iface_error(self, kind: str, detail: str, failures: int) -> None:
        """Fallo de la detección de adaptadores: el detalle solo va a la auditoría LOCAL del nodo, una vez por racha."""
        if failures == 1:
            self.audit.record("node.interfaces_failed", f"La detección de adaptadores falló ({kind})", node_id=self.node_id,
                              error_type=kind, detail=detail)

    def _iface_snapshot(self) -> dict[str, Any]:
        if not self._ifaces:
            return {"state": "disabled", "measured_at": None, "age_s": None, "interfaces": []}
        return self._ifaces.snapshot()

    def interfaces_meta(self, snap: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Estado de la medición de adaptadores: hora, edad, estado (pending/fresh/stale/expired) y último error."""
        meta = dict(snap if snap is not None else self._iface_snapshot())
        meta.pop("interfaces", None)
        return meta

    def _annotate_link(self, link: dict[str, Any], snap: dict[str, Any]) -> None:
        """Deja en la evidencia de enlace de qué medición de adaptadores sale el campo ``interface``."""
        meta = self.interfaces_meta(snap)
        link["interfaces_measured_at"] = meta.get("measured_at")
        link["interfaces_age_s"] = meta.get("age_s")
        link["interfaces_state"] = meta.get("state")
        if meta.get("state") != FRESH and meta.get("state") != "disabled":
            link["interfaces_note"] = {
                "pending": "Aún no hay medición de adaptadores: interfaz sin identificar.",
                "stale": f"Medición de adaptadores de hace {meta.get('age_s')} s (renovación retrasada o fallida): "
                         "la interfaz puede no ser la actual.",
                "expired": f"Medición de adaptadores de hace {meta.get('age_s')} s, más que el máximo admitido: "
                           "no se usa; interfaz sin identificar.",
            }.get(meta.get("state"), "")

    def _egress(self, link: dict[str, Any], source_ip: Optional[str] = None) -> None:
        """Completa la evidencia de salida con el servidor propio, si está configurado y la IP local coincide.
        E27: con conexiones declaradas, la comprobación se hace enlazada a la MISMA IP local (una caché por IP)."""
        if link.get("egress_ip"):
            return
        eg = self.cfg.get("egress_check")
        if not eg:
            return
        key = source_ip or "_"
        with self._state:
            if not isinstance(self._egress_cache, dict) or "by_ip" not in self._egress_cache:
                self._egress_cache = {"by_ip": {}}
            cached = self._egress_cache["by_ip"].get(key)
        if not cached or time.time() - cached["checked_at"] > EGRESS_TTL_S:
            cached = probes.egress_lookup(eg["url"], float(self.limits["timeout_s"]), None, self._ssl_context,
                                          source_ip=source_ip)
            with self._state:
                self._egress_cache["by_ip"][key] = cached
        if not cached["ok"]:
            link["egress_note"] = f"El servidor propio de comprobación no dio una IP ({cached['detail']}): salida NO verificada."
        elif cached["local_ip"] != link.get("local_ip"):
            link["egress_note"] = ("La comprobación de salida usó otra IP local "
                                   f"({cached['local_ip']}) que esta consulta: salida NO verificada para este enlace.")
        else:
            probes.apply_egress(link, cached["ip"], "egress_check",
                                "IP informada por el servidor propio de comprobación desde la misma IP local "
                                "(otra conexión, hasta 60 s antes).")
            link["egress_checked_at"] = cached["checked_at"]

    # --- resultados -----------------------------------------------------
    def _resume_seq(self) -> int:
        seq = 0
        if os.path.exists(self._results_path):
            with open(self._results_path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    seq = max(seq, int(r.get("seq", 0)))
                    self._results.append(r)
                    # E27: tras un reinicio, el mismo request_id NO vuelve a ejecutarse: se devuelve el resultado guardado
                    if r.get("request_id"):
                        self._by_request[r["request_id"]] = r
                        while len(self._by_request) > MAX_RESULTS_MEMORY:
                            self._by_request.popitem(last=False)
        return seq

    def _recover_ops(self) -> None:
        """E27: una consulta que empezó y no terminó (corte de luz, cierre del proceso) queda como resultado INCIERTO.
        No se repite sola: quien la pidió decide. El diario ops.jsonl solo guarda «empezada» y se vacía al arrancar."""
        pend: dict[str, dict[str, Any]] = {}
        try:
            with open(self._ops_path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    rid = o.get("request_id")
                    if not rid:
                        continue
                    if o.get("phase") == "started":
                        pend[rid] = o
                    else:
                        pend.pop(rid, None)
        except OSError:
            return
        for rid, o in pend.items():
            if rid in self._by_request:
                continue
            res = {"ok": False, "outcome": "uncertain", "uncertain": True,
                   "detail": "El agente se detuvo durante esta consulta: resultado DESCONOCIDO. No se repite sola.",
                   "latency_ms": {}, "link": None, "node_id": self.node_id, "target": o.get("target"),
                   "kind": (self.targets.get(o.get("target")) or {}).get("kind"), "request_id": rid,
                   "requested_link": o.get("link"), "started_at": o.get("ts"), "finished_at": round(time.time(), 3),
                   "requested_by": o.get("by"), "replayed": False}
            self._store(res)
            self._by_request[rid] = res
            self.audit.record("node.job_uncertain", f"{o.get('target')}: resultado incierto tras reinicio", request_id=rid)
        try:
            os.replace(self._ops_path, self._ops_path + ".prev")
        except OSError:
            pass

    def _op_mark(self, rid: Optional[str], phase: str, **extra: Any) -> None:
        if not rid:
            return
        try:
            with open(self._ops_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"request_id": rid, "phase": phase, "ts": round(time.time(), 3), **extra}) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError:
            pass

    def _store(self, result: dict[str, Any]) -> dict[str, Any]:
        with self._state:
            self._seq += 1
            result["seq"] = self._seq
            self._results.append(result)
            try:
                with open(self._results_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(result, ensure_ascii=False) + "\n")
                result["persisted"] = True
                if os.path.getsize(self._results_path) > RESULTS_ROTATE_BYTES:
                    self._rotate_results()
            except OSError:
                result["persisted"] = False
        return result

    def _rotate_results(self) -> None:
        """E27: el archivo de resultados ya no crece sin límite (se conservan las últimas RESULTS_KEEP_LINES)."""
        with open(self._results_path, encoding="utf-8") as fh:
            lines = fh.readlines()[-RESULTS_KEEP_LINES:]
        tmp = self._results_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
        os.replace(tmp, self._results_path)

    # --- conexiones (E27) ---------------------------------------------
    def _link_probe(self, target: str, source_ip: str) -> dict[str, Any]:
        """Medición de una conexión: consulta del destino de medición enlazada a la IP de esa conexión."""
        t = self.targets[target]
        timeout = min(float(self.limits["timeout_s"]), 5.0)
        snap = self._iface_snapshot()
        ifaces = (lambda: snap["interfaces"]) if self._ifaces else None
        if t["kind"] == "tcp_connect":
            return probes.tcp_connect(t["address"], timeout, ifaces, source_ip=source_ip)
        return probes.http_query(t["url"], "GET" if t["kind"] == "http_get" else "HEAD", timeout, 0, ifaces,
                                 self._ssl_context, source_ip=source_ip)

    # --- trabajos -------------------------------------------------------
    def _admit(self, name: str, request_id: Optional[str]) -> Optional[dict[str, Any]]:
        """Comprueba límites. Devuelve un resultado anterior si ``request_id`` ya se ejecutó."""
        now = time.time()
        with self._state:
            if request_id:
                if request_id in self._by_request:
                    prev = self._by_request[request_id]
                    if prev is None:
                        raise NodeError(409, "request_in_progress", "Esa petición sigue en curso")
                    if prev["target"] != name:
                        raise NodeError(409, "request_id_reused", "request_id ya usado con otro destino")
                    return dict(prev, replayed=True)
            until = self._cooldown.get(name, 0)
            if until > now:
                raise NodeError(409, "target_cooling_down",
                                "El destino pidió parar (429/403). No se insiste hasta que pase la pausa.",
                                retry_after_s=round(until - now, 1))
            gap = float(self.limits["min_interval_per_target_s"]) - (now - self._last_run.get(name, 0))
            if gap > 0:
                raise NodeError(429, "rate_limited", "Demasiado pronto para repetir este destino", retry_after_s=round(gap, 1))
            while self._recent_jobs and now - self._recent_jobs[0] > 60:
                self._recent_jobs.popleft()
            if len(self._recent_jobs) >= int(self.limits["jobs_per_minute"]):
                raise NodeError(429, "rate_limited", "Límite de consultas por minuto del nodo alcanzado",
                                retry_after_s=round(60 - (now - self._recent_jobs[0]), 1))
            if not self._slots.acquire(blocking=False):
                raise NodeError(429, "busy", "El nodo ya ejecuta el máximo de consultas simultáneas", retry_after_s=1.0)
            self._recent_jobs.append(now)
            self._last_run[name] = now
            if request_id:
                self._by_request[request_id] = None
                while len(self._by_request) > MAX_RESULTS_MEMORY:
                    self._by_request.popitem(last=False)
        return None

    def _exec(self, t: dict[str, Any], source_ip: Optional[str]) -> dict[str, Any]:
        timeout = float(self.limits["timeout_s"])
        # Una sola lectura de la caché por consulta: la interfaz atribuida y su hora/edad salen de la misma medición.
        snap = self._iface_snapshot()
        ifaces = (lambda: snap["interfaces"]) if self._ifaces else None
        kw = {"source_ip": source_ip} if source_ip else {}          # sin conexiones declaradas: llamada de siempre
        if t["kind"] == "tcp_connect":
            r = probes.tcp_connect(t["address"], timeout, ifaces, **kw)
        elif t["kind"] == "dns_resolve":
            r = probes.dns_resolve(t["host"], timeout, ifaces)      # el DNS del sistema no se puede enlazar a una IP
        else:
            r = probes.http_query(t["url"], "GET" if t["kind"] == "http_get" else "HEAD", timeout,
                                  t.get("return_body_bytes", 0), ifaces, self._ssl_context, **kw)
        if r.get("link"):
            self._annotate_link(r["link"], snap)
            self._egress(r["link"], source_ip) if source_ip else self._egress(r["link"])
        return r

    def run_job(self, body: dict, principal: Principal) -> dict[str, Any]:
        extra = sorted(set(body) - JOB_FIELDS)
        if extra:
            raise NodeError(400, "unsupported_field",
                            f"Campos no admitidos: {', '.join(extra)}. El agente no acepta direcciones, cabeceras ni cuerpos.")
        name = body.get("target")
        if not isinstance(name, str) or name not in self.targets:
            raise NodeError(404, "unknown_target", "Destino no incluido en la lista blanca de este nodo")
        request_id = body.get("request_id")
        if request_id is not None and (not isinstance(request_id, str) or not _REQ_ID_RE.match(request_id)):
            raise NodeError(400, "invalid_request", "request_id: 8-64 caracteres [A-Za-z0-9_-]")
        link_req = body.get("link")
        if link_req is not None and (not isinstance(link_req, str) or len(link_req) > 32):
            raise NodeError(400, "invalid_request", "link: identificador de conexión del nodo o «auto»")
        t = self.targets[name]
        if request_id:
            with self._state:
                done = self._by_request.get(request_id)
            if done is not None:            # ya ejecutada (o incierta): se devuelve lo guardado, sin elegir conexión
                if done.get("target") != name:
                    raise NodeError(409, "request_id_reused", "request_id ya usado con otro destino")
                return dict(done, replayed=True)
        sel: Optional[tuple[str, str]] = None
        if self.links is None:
            if link_req not in (None, "auto"):
                raise NodeError(400, "links_not_configured", "Este nodo no declara conexiones: no se puede elegir una")
        else:
            try:
                sel = self.links.select(link_req, t.get("links"))
            except LinkError as e:
                raise NodeError(e.status, e.code, e.message)
        prev = self._admit(name, request_id)
        if prev is not None:
            return prev
        started = round(time.time(), 3)
        continuity: Optional[dict[str, Any]] = None
        try:
            self._op_mark(request_id, "started", target=name, link=sel[0] if sel else None, by=principal.name)
            try:
                r = self._exec(t, sel[1] if sel else None)
                if sel and self.links is not None and link_req in (None, "auto") and \
                        r.get("outcome") in ("connect_failed", "timeout") and t["kind"] != "dns_resolve":
                    # Continuidad: SOLO ante pérdida confirmada de la conexión (medición inmediata) y SOLO consultas de
                    # lectura de la lista blanca. Un 403/429 o un error HTTP nunca llegan aquí: no se cambia de conexión.
                    first = sel[0]
                    if self.links.confirm_down(first):
                        bk = self.links.backup_for(first, t.get("links"))
                        if bk:
                            continuity = {"first_link": first, "first_outcome": r.get("outcome"), "switched_to": bk[0],
                                          "reason": "pérdida de conectividad confirmada por medición inmediata"}
                            sel = bk
                            r = self._exec(t, bk[1])
                        else:
                            continuity = {"first_link": first, "first_outcome": r.get("outcome"), "switched_to": None,
                                          "reason": "pérdida confirmada, sin respaldo disponible o autorizado"}
            finally:
                self._slots.release()
            result = dict(r, node_id=self.node_id, target=name, kind=t["kind"],
                          destination=t.get("url") or t.get("address") or t.get("host"),
                          request_id=request_id, started_at=started, finished_at=round(time.time(), 3),
                          requested_by=principal.name, replayed=False)
            if t.get("service"):
                result["service"] = t["service"]
            if sel and self.links is not None:
                result["requested_link"] = link_req or "auto"
                result["link_used"] = self.links.note_job_link(sel[0], (r.get("link") or {}).get("local_ip"))
            if continuity:
                result["continuity"] = continuity
            if r["outcome"] == "blocked_by_target":
                pause = float(self.limits["block_cooldown_s"])
                ra = (r.get("http") or {}).get("retry_after") or ""
                if ra.isdigit():
                    pause = max(pause, min(float(ra), 3600.0))
                with self._state:
                    self._cooldown[name] = time.time() + pause
                result["cooldown_s"] = pause
            self._store(result)
            self._op_mark(request_id, "finished", seq=result["seq"])
        except BaseException:
            if request_id:
                with self._state:
                    self._by_request.pop(request_id, None)
                self._op_mark(request_id, "aborted")
            raise
        if request_id:
            with self._state:
                self._by_request[request_id] = result
        link = result.get("link") or {}
        self.audit.record("node.job", f"{name}: {result['outcome']} ({result['latency_ms'].get('total')} ms)",
                          seq=result["seq"], target=name, outcome=result["outcome"], requested_by=principal.name,
                          request_id=request_id, local_ip=link.get("local_ip"), egress_verified=link.get("egress_verified"),
                          link_id=(result.get("link_used") or {}).get("link_id"),
                          switched=bool(continuity and continuity.get("switched_to")))
        return result

    def info(self) -> dict[str, Any]:
        now = time.time()
        with self._state:
            cooling = {k: round(v - now, 1) for k, v in self._cooldown.items() if v > now}
            last_seq = self._seq
        snap = self._iface_snapshot()
        meta, ifaces = self.interfaces_meta(snap), snap["interfaces"]
        return {
            "node_id": self.node_id, "service": SERVICE, "version": __version__, "api": NODE_API,
            "hostname": socket.gethostname(), "platform": platform.platform(),
            "listen": {"host": self.host, "port": self.port},
            "uptime_s": round(now - self.started, 1), "last_seq": last_seq,
            "targets": {n: {"kind": t["kind"], "destination": t.get("url") or t.get("address") or t.get("host"),
                            "note": t.get("note", "")}
                        | ({"service": t["service"]} if t.get("service") else {})
                        | ({"links": t["links"]} if t.get("links") else {}) for n, t in self.targets.items()},
            "limits": self.limits, "cooling_down": cooling,
            "egress_check_configured": bool(self.cfg.get("egress_check")),
            # La lista NO es una medición de este instante: ver interfaces_meta (hora, edad y estado).
            "interfaces": [{k: i.get(k) for k in ("name", "kind", "gateway")} | {"ips": i.get("ips")}
                           for i in ifaces],
            "interfaces_meta": meta,
            "credentials_locked": self.tokens.locked,
            # E27 (campos añadidos; un coordinador anterior los ignora)
            "features": FEATURES,
            "location": self.location,
            "links": self.links.snapshot() if self.links else None,
        }

    def results(self, since: int, limit: int) -> dict[str, Any]:
        with self._state:
            evs = [r for r in self._results if r["seq"] > since]
            oldest = self._results[0]["seq"] if self._results else self._seq + 1
            return {"results": evs[:limit], "more": len(evs) > limit, "last_seq": self._seq,
                    "gap": since + 1 < oldest and since < self._seq}

    # --- HTTP -----------------------------------------------------------
    def _send(self, h: BaseHTTPRequestHandler, status: int, payload: dict[str, Any], code: str = "") -> None:
        url = urlsplit(getattr(h, "path", ""))
        keys = ",".join(sorted(parse_qs(url.query)))
        self.access.record(getattr(h, "_principal", None), h.command or "?", url.path + (f"?{keys}" if keys else ""), status,
                           code or f"peer={h.client_address[0]}")
        data = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        h.send_response(status)
        h.send_header("Content-Type", "application/json; charset=utf-8")
        h.send_header("Content-Length", str(len(data)))
        h.send_header("Cache-Control", "no-store")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.send_header("Connection", "close")
        h.end_headers()
        h.wfile.write(data)

    def _error(self, h, status: int, code: str, message: str, **extra: Any) -> None:
        self._send(h, status, {"error": dict({"code": code, "message": message, "status": status}, **extra)}, code)

    def _dispatch(self, h: BaseHTTPRequestHandler, method: str) -> None:
        h._principal = None
        h.close_connection = True
        try:
            if h.client_address[0] not in self.peers:
                return self._error(h, 403, "peer_not_allowed", "Este equipo no está autorizado a hablar con el nodo")
            if (h.headers.get("Host") or "").lower() != f"{self.host}:{self.port}":
                return self._error(h, 421, "bad_host", "Cabecera Host no permitida")
            if h.headers.get("Origin") is not None:
                return self._error(h, 403, "bad_origin", "El agente no atiende peticiones de navegadores")
            url = urlsplit(h.path)
            q = parse_qs(url.query)
            if url.path == NODE_PREFIX + "/ping" and method == "GET":
                return self._send(h, 200, {"ok": True, "service": SERVICE, "api": NODE_API})
            h._principal = principal = self._authenticate(h)
            if url.path == NODE_PREFIX + "/info" and method == "GET":
                return self._send(h, 200, self.info())
            if url.path == NODE_PREFIX + "/results" and method == "GET":
                bad = sorted(set(q) - {"since", "limit"})
                if bad:
                    raise NodeError(400, "unsupported_parameter", f"Parámetro no admitido: {', '.join(bad)}")
                since = int(q.get("since", ["0"])[0] or 0)
                limit = int(q.get("limit", ["100"])[0] or 100)
                if since < 0 or limit < 1:
                    raise NodeError(400, "invalid_request", "since >= 0 y limit >= 1")
                return self._send(h, 200, self.results(since, min(limit, 200)))
            if url.path == NODE_PREFIX + "/jobs" and method == "POST":
                n = int(h.headers.get("Content-Length") or 0)
                if n > MAX_BODY:
                    raise NodeError(413, "too_large", "Cuerpo demasiado grande")
                try:
                    body = json.loads(h.rfile.read(n).decode("utf-8")) if n else {}
                except (ValueError, UnicodeDecodeError):
                    raise NodeError(400, "invalid_json", "JSON inválido")
                if not isinstance(body, dict):
                    raise NodeError(400, "invalid_json", "Se esperaba un objeto JSON")
                return self._send(h, 200, self.run_job(body, principal))
            return self._error(h, 404, "not_found", "Ruta inexistente")
        except NodeError as e:
            self._error(h, e.status, e.code, e.message, **e.extra)
        except ValueError as e:
            self._error(h, 400, "invalid_request", str(e))
        except Exception as e:   # nunca se devuelve una traza al otro extremo
            self.audit.record("error", f"Error interno del agente: {e!r}", path=h.path)
            self._error(h, 500, "internal_error", "Error interno; ver node-audit.jsonl en el nodo")

    def start(self) -> "NodeAgent":
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="cauce-node", daemon=True)
        self._thread.start()
        if self._ifaces:
            # Después de atender: ninguna petición espera a PowerShell, tampoco al arrancar («pending» hasta la 1.ª).
            self._ifaces.start()
        if self.links:
            self.links.start()                     # E27: mediciones de cada conexión en su propio hilo
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        if self._thread:
            self._thread.join(timeout=5)
        ifaces_stopped = self._ifaces.stop() if self._ifaces else True
        if self.links:
            self.links.stop()
        self.audit.record("node.stopped", f"Agente {self.node_id} detenido", node_id=self.node_id,
                          interfaces_thread_stopped=ifaces_stopped)
