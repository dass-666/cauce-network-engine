"""API HTTP local, versionada (/api/v1), solo en 127.0.0.1.

Seguridad:
- Escucha únicamente en 127.0.0.1 (validado en config y aquí).
- Token de sesión aleatorio por arranque (permiso ``admin``), exigido en todas las
  rutas /api/v1 salvo /api/v1/ping. Se envía como ``Authorization: Bearer <token>``.
- Credenciales ``read`` por sistema consumidor (cauce/tokens.py). Cada ruta declara
  en el servidor el permiso que exige (por defecto ``admin``); si falta, 403
  ``insufficient_scope``. Un token ``read`` solo llega a /status/*.
- Comprobación de cabecera Host (protección frente a DNS rebinding) y de
  Origin en peticiones que modifican estado (protección frente a CSRF desde
  páginas web abiertas en el navegador).
- Cuerpos JSON limitados a 256 KiB.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlsplit

from . import API_VERSION, DEFAULT_API_PORT, __version__
from .engine import Engine, EngineError
from .policy import PolicyError, RotationDisabled
from .routing import RouteError
from .sessions import SessionError
from .status import MAX_EVENTS, connectivity_view, events_view, routers_view, sessions_view
from .tokens import (ISSUED_PREFIX, SCOPE_ADMIN, SCOPE_ISSUER, SCOPE_READ, SCOPE_REVIEW, SCOPE_SESSION, AccessLog,
                     Principal, TokenError, TokenStore)


def _allowed(have: str, need: str) -> bool:
    """admin llega a todo; read y session solo a las rutas de su mismo permiso (no son jerárquicos)."""
    return have == SCOPE_ADMIN or have == need

MAX_BODY = 256 * 1024
WEB_DIR = os.path.join(os.path.dirname(__file__), "web")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


Route = tuple[str, re.Pattern, Callable, str]   # método, patrón, función, permiso exigido


class _Server(ThreadingHTTPServer):
    """E5: un cliente que se va a mitad de petición (p. ej. Monitor terminado con taskkill /F) provoca un RST. La clase
    base imprimía una traza completa por ello, y el laboratorio la contaba como error del motor (causa demostrada:
    ConnectionResetError [WinError 10054] en la CI de Windows; reproducido en Linux con SO_LINGER 0). Solo esas
    desconexiones del cliente se anotan en una línea; cualquier otra excepción sigue saliendo con su traza completa."""

    _CLIENTE_SE_FUE = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, self._CLIENTE_SE_FUE):
            sys.stderr.write(f"aviso: un cliente local cerró la conexión a mitad de petición ({type(exc).__name__})\n")
            return
        super().handle_error(request, client_address)


class CauceAPI:
    def __init__(self, engine: Engine, host: str = "127.0.0.1", port: int = DEFAULT_API_PORT, token: Optional[str] = None):
        if host != "127.0.0.1":
            raise ValueError("La API solo puede escuchar en 127.0.0.1")
        self.engine = engine
        self.token = token or secrets.token_urlsafe(32)
        self.host = host
        data_dir = engine.cfg.get("data_dir")
        self.tokens = TokenStore(os.path.join(data_dir, "tokens.dat") if data_dir else None)
        self.access = AccessLog(os.path.join(data_dir, "access.jsonl") if data_dir else None)
        self.routes: list[Route] = []
        self._register()
        api = self

        class Handler(BaseHTTPRequestHandler):
            server_version = f"Cauce/{__version__}"
            sys_version = ""

            def log_message(self, fmt, *args):  # sin ruido en consola; los errores van a auditoría
                pass

            def do_GET(self):
                api._dispatch(self, "GET")

            def do_POST(self):
                api._dispatch(self, "POST")

            def do_DELETE(self):
                api._dispatch(self, "DELETE")

        self.httpd = _Server((host, port), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self._thread: Optional[threading.Thread] = None
        self.shutdown_requested = threading.Event()

    # ------------------------------------------------------------------
    def _route(self, method: str, pattern: str, scope: str = SCOPE_ADMIN):
        """Registra una ruta. El permiso por defecto es ``admin``: una ruta nueva nunca queda abierta a ``read`` por olvido."""
        def deco(fn):
            self.routes.append((method, re.compile("^" + pattern + "$"), fn, scope))
            return fn
        return deco

    def _register(self) -> None:
        e = self.engine
        r = self._route
        P = f"/api/{API_VERSION}"

        @r("GET", P + "/ping")
        def ping(req, m, q, body):
            return {"ok": True, "service": "cauce-network-engine", "version": __version__, "api": API_VERSION}

        @r("GET", P + "/status/connectivity", SCOPE_READ)
        def status_connectivity(req, m, q, body):
            self._only_params(q, ())
            return connectivity_view(e, time.time())

        @r("GET", P + "/status/routers", SCOPE_READ)
        def status_routers(req, m, q, body):
            self._only_params(q, ())
            return routers_view(e, time.time())

        @r("GET", P + "/status/events", SCOPE_READ)
        def status_events(req, m, q, body):
            self._only_params(q, ("since", "limit"))
            since = int(q.get("since", ["0"])[0] or 0)
            limit = int(q.get("limit", ["200"])[0] or 200)
            if since < 0 or limit < 1:
                raise ApiError(400, "invalid_request", "since >= 0 y limit >= 1")
            return events_view(e, since, min(limit, MAX_EVENTS))

        @r("GET", P + "/status/sessions", SCOPE_READ)
        def status_sessions(req, m, q, body):
            self._only_params(q, ())
            return sessions_view(e, time.time())

        # --- sesiones de navegador (solo estado; ver cauce/sessions.py) ---
        def _session_principal(req, owner_only: bool = True) -> Principal:
            p = req._cauce_principal
            if owner_only and p.scope != SCOPE_SESSION:
                raise ApiError(403, "session_credential_required",
                               "Solo una credencial 'session' puede registrar o enviar latidos a una sesión")
            return p

        @r("POST", P + "/sessions", SCOPE_SESSION)
        def sess_register(req, m, q, body):
            p = _session_principal(req)
            s = e.sessions.register(p.token_id, p.name, body)
            return dict(e.sessions.view(s), network_gate=e.network_gate()), 201

        @r("GET", P + r"/sessions/(?P<sid>bs_[0-9a-f]{12})", SCOPE_SESSION)
        def sess_get(req, m, q, body):
            p = _session_principal(req, owner_only=False)
            e.sessions.evaluate()
            s = e.sessions.get(m["sid"], p.token_id, admin=p.scope == SCOPE_ADMIN)
            return dict(e.sessions.view(s), network_gate=e.network_gate())

        @r("POST", P + r"/sessions/(?P<sid>bs_[0-9a-f]{12})/heartbeat", SCOPE_SESSION)
        def sess_heartbeat(req, m, q, body):
            p = _session_principal(req)
            s = e.sessions.heartbeat(m["sid"], p.token_id, body)
            return dict(e.sessions.view(s), network_gate=e.network_gate())

        @r("DELETE", P + r"/sessions/(?P<sid>bs_[0-9a-f]{12})", SCOPE_SESSION)
        def sess_close(req, m, q, body):
            p = _session_principal(req, owner_only=False)
            admin = p.scope == SCOPE_ADMIN
            return e.sessions.close(m["sid"], p.token_id, admin=admin,
                                    reason="cerrada por el operador" if admin else "cerrada por su dueño")

        @r("POST", P + r"/sessions/(?P<sid>bs_[0-9a-f]{12})/resolve")
        def sess_resolve(req, m, q, body):
            # solo admin (el operador humano): el dueño de la sesión no puede darse por revisado a sí mismo
            # E10 S2: 409 condition_persists si la condición sigue (la marca no se toca)
            p = req._cauce_principal
            return e.sessions.view(e.sessions.resolve(m["sid"], body if isinstance(body, dict) else {},
                                                      resolved_by=getattr(p, "name", "operator")))

        # E10 S3: el DUEÑO consulta qué revisiones administrativas tuvieron las marcas de su credencial o etiqueta.
        # Solo informativo: confirms_receipt es siempre false (no es un acuse ni desbloquea nada).
        @r("GET", P + r"/sessions/(?P<sid>bs_[0-9a-f]{12})/reviews", SCOPE_SESSION)
        def sess_reviews(req, m, q, body):
            p = _session_principal(req)
            return e.sessions.reviews_for(m["sid"], p.token_id)

        # E7: marcas de «revisar a mano» cuya sesión ya no existe. admin o (E8) la credencial «review».
        @r("GET", P + "/sessions/pending", SCOPE_REVIEW)
        def sess_pending(req, m, q, body):
            return {"pending": e.sessions.pending()}

        @r("POST", P + r"/sessions/pending/(?P<pid>pm_[0-9a-f]{12})/resolve", SCOPE_REVIEW)
        def sess_pending_resolve(req, m, q, body):
            p = req._cauce_principal
            return e.sessions.resolve_pending(m["pid"], body, resolved_by=p.name)

        @r("GET", P + "/tokens")
        def tokens_list(req, m, q, body):
            return dict(self.tokens.status(), tokens=self.tokens.list())

        @r("POST", P + "/tokens")
        def tokens_create(req, m, q, body):
            rec, secret = self.tokens.create(str(body.get("name") or ""), str(body.get("scope") or SCOPE_READ))
            e.audit.record("token.created", f"Credencial creada para {rec['name']} (permiso {rec['scope']})",
                           grant_id=rec["id"], name=rec["name"], scope=rec["scope"])
            return dict(rec, token=secret, note="Este es el único momento en que se muestra el token."), 201

        @r("POST", P + "/tokens/recover")
        def tokens_recover(req, m, q, body):
            res = self.tokens.recover()
            if res["recovered"]:
                e.audit.record("token.recovered", "Almacén de credenciales verificado; bloqueo levantado")
            return res

        @r("DELETE", P + r"/tokens/(?P<tid>[0-9a-f]{8})")
        def tokens_revoke(req, m, q, body):
            try:
                rec = self.tokens.revoke(m["tid"])
            except TokenError as err:
                if err.code == "revocation_not_persisted":   # sin secretos: solo el id
                    e.audit.record("token.revocation_failed", "Revocación NO persistida; credenciales read bloqueadas",
                                   grant_id=m["tid"])
                raise
            e.audit.record("token.revoked", f"Credencial revocada: {rec['name']}", grant_id=rec["id"], name=rec["name"])
            # E10: su sesión de navegador (si la había) se cierra; la marca queda pendiente para su etiqueta
            cerradas = e.sessions.close_for_revoked_owner(rec["id"])
            return dict(rec, sessions_closed=len(cerradas)) if cerradas else rec

        # --- E17b · emisor (Monitor): credenciales «session» de corta vida para el puesto Forms aislado ---------
        @r("GET", P + "/issued-sessions", SCOPE_ISSUER)
        def issued_list(req, m, q, body):
            p = req._cauce_principal
            return {"issued": self.tokens.issued_by(p.token_id)}

        @r("POST", P + "/issued-sessions", SCOPE_ISSUER)
        def issued_create(req, m, q, body):
            p = req._cauce_principal
            extra = sorted(set(body) - {"name", "ttl_s"})
            if extra:
                raise ApiError(400, "unsupported_field", f"Campo no admitido: {', '.join(extra)}")
            name = str(body.get("name") or "")
            if not name.startswith(ISSUED_PREFIX):
                raise ApiError(400, "invalid_name", f"El nombre debe empezar por {ISSUED_PREFIX}")
            rec, secret = self.tokens.create(name, SCOPE_SESSION, issued_by=p.token_id,
                                             ttl_s=float(body.get("ttl_s") or 12 * 3600))
            e.audit.record("token.issued", f"{p.name} emitió una credencial session para {rec['name']}",
                           grant_id=rec["id"], name=rec["name"], issuer=p.token_id, expires_at=rec.get("expires_at"))
            return dict(rec, token=secret, note="Este es el único momento en que se muestra el token."), 201

        @r("DELETE", P + r"/issued-sessions/(?P<tid>[0-9a-f]{8})", SCOPE_ISSUER)
        def issued_revoke(req, m, q, body):
            p = req._cauce_principal
            mine = {t["id"] for t in self.tokens.issued_by(p.token_id)}
            if m["tid"] not in mine:
                raise ApiError(403, "not_issuer", "Solo se pueden revocar las credenciales que emitió esta credencial")
            rec = self.tokens.revoke(m["tid"])
            e.audit.record("token.revoked", f"Credencial revocada por su emisor: {rec['name']}", grant_id=rec["id"],
                           name=rec["name"], issuer=p.token_id)
            cerradas = e.sessions.close_for_revoked_owner(rec["id"])
            return dict(rec, sessions_closed=len(cerradas))

        @r("GET", P + "/diagnostics")
        def diag(req, m, q, body):
            return e.diagnostics()

        # --- E17 · pantalla «Conexiones» (solo admin: muestra IP, adaptadores y operaciones de todos) ---------
        @r("GET", P + "/management")
        def management(req, m, q, body):
            from .vista_gestion import management_view
            self._only_params(q, ())
            return management_view(e)

        # --- E18 · continuidad: principal/respaldo y consultas seguras a un servicio propio -------------------
        def _cont(fn):
            from .continuidad import ContinuidadError
            try:
                return fn()
            except ContinuidadError as err:
                raise ApiError(err.status, err.code, err.message)

        @r("GET", P + "/status/continuity", SCOPE_READ)
        def status_continuity(req, m, q, body):
            self._only_params(q, ())
            return dict(e.continuity.status_view(), schema="cauce.continuity/1", api=API_VERSION)

        @r("GET", P + "/continuity/source", SCOPE_ISSUER)
        def cont_source(req, m, q, body):
            return e.continuity.source_for_consumer()

        @r("GET", P + "/continuity")
        def cont_view(req, m, q, body):
            return e.continuity.view()

        @r("POST", P + "/continuity")
        def cont_cfg(req, m, q, body):
            return _cont(lambda: e.continuity.configure(body, str(body.get("actor") or "operador")))

        @r("POST", P + r"/continuity/(?P<action>[a-z]+)")
        def cont_action(req, m, q, body):
            if m["action"] not in ("start", "stop", "query"):
                raise ApiError(404, "not_found", "Acción inexistente: start | stop | query")
            actor = str(body.get("actor") or "operador")
            if m["action"] == "start":
                return _cont(lambda: e.continuity.start(actor))
            if m["action"] == "stop":
                return _cont(lambda: e.continuity.stop(actor))
            return _cont(lambda: {"consulta": e.continuity.consulta(manual=True), "estado": e.continuity.view()})

        @r("GET", P + "/status/remote-nodes", SCOPE_READ)
        def status_remote_nodes(req, m, q, body):
            from . import nodos_remotos as NR
            self._only_params(q, ())
            return NR.status_view(e.cfg["data_dir"], time.time())

        @r("GET", P + "/remote-nodes")
        def remote_nodes(req, m, q, body):
            from .vista_gestion import remote_nodes_view
            self._only_params(q, ())
            return remote_nodes_view(e.cfg["data_dir"], time.time())

        # --- E20 · gestión de nodos remotos: órdenes para el publicador (el motor no habla con los nodos) --------
        def _order(op, node_id, body, **kw):  # noqa: C901
            from . import nodos_remotos as NR
            actor = str(body.get("actor") or "operador")
            try:
                res = NR.submit_order(e.cfg["data_dir"], op, node_id, actor, **kw)
            except NR.OrderError as err:
                raise ApiError(err.status, err.code, err.message)
            # la auditoría NUNCA lleva la credencial
            e.audit.record("remote.order", f"{actor[:40]}: {op} del nodo {node_id}", node_id=node_id, op=op,
                           order_id=res["order_id"], actor=actor[:40])
            return res, 202

        @r("POST", P + "/remote-nodes")
        def remote_register(req, m, q, body):
            extra = sorted(set(body) - {"id", "url", "name", "token", "actor", "location_id"})
            if extra:
                raise ApiError(400, "unsupported_field", f"Campo no admitido: {', '.join(extra)}")
            return _order("register", str(body.get("id") or ""), body, url=body.get("url"), name=body.get("name"),
                          token=body.get("token"), extra={"location_id": body.get("location_id")})

        @r("DELETE", P + r"/remote-nodes/(?P<nid>[a-z0-9_-]{2,32})")
        def remote_remove(req, m, q, body):
            return _order("remove", m["nid"], body if isinstance(body, dict) else {})

        @r("POST", P + r"/remote-nodes/(?P<nid>[a-z0-9_-]{2,32})/name")
        def remote_name(req, m, q, body):
            return _order("rename", m["nid"], body, name=body.get("name"))

        @r("POST", P + r"/remote-nodes/(?P<nid>[a-z0-9_-]{2,32})/queries")
        def remote_queries(req, m, q, body):
            extra = sorted(set(body) - {"action", "interval_s", "actor"})
            if extra:
                raise ApiError(400, "unsupported_field", f"Campo no admitido: {', '.join(extra)}")
            return _order("queries", m["nid"], body, queries=body.get("action"), interval_s=body.get("interval_s"))

        # --- E27 · administración de la flota (todo son ÓRDENES para el publicador; el motor no habla con los nodos) ---
        def _only(body, allowed):
            extra = sorted(set(body) - set(allowed) - {"actor"})
            if extra:
                raise ApiError(400, "unsupported_field", f"Campo no admitido: {', '.join(extra)}")

        @r("POST", P + r"/remote-nodes/(?P<nid>[a-z0-9_-]{2,32})/revoke")
        def remote_revoke(req, m, q, body):
            _only(body, {"reason"})
            return _order("revoke", m["nid"], body, extra={"reason": body.get("reason")})

        @r("POST", P + r"/remote-nodes/(?P<nid>[a-z0-9_-]{2,32})/state")
        def remote_state(req, m, q, body):
            _only(body, {"action", "reason"})
            if body.get("action") not in ("pause", "resume"):
                raise ApiError(400, "invalid_request", "action: pause o resume")
            op = "node_pause" if body["action"] == "pause" else "node_resume"
            return _order(op, m["nid"], body, extra={"reason": body.get("reason")})

        @r("POST", P + "/remote-locations")
        def remote_location_add(req, m, q, body):
            _only(body, {"id", "name", "authorized_by", "authorization_ref", "services", "expires_at"})
            return _order("location_add", str(body.get("id") or ""), body, name=body.get("name"),
                          extra={k: body.get(k) for k in ("authorized_by", "authorization_ref", "services", "expires_at")})

        @r("POST", P + r"/remote-locations/(?P<lid>[a-z0-9_-]{2,32})/retire")
        def remote_location_retire(req, m, q, body):
            _only(body, {"reason"})
            return _order("location_retire", m["lid"], body, extra={"reason": body.get("reason")})

        # dos rutas literales (no un grupo «pause|resume»): las pruebas de cobertura de permisos recorren cada ruta
        @r("POST", P + "/remote-fleet/pause")
        def remote_fleet_pause(req, m, q, body):
            _only(body, {"reason"})
            return _order("fleet_pause", "flota", body, extra={"reason": body.get("reason")})

        @r("POST", P + "/remote-fleet/resume")
        def remote_fleet_resume(req, m, q, body):
            _only(body, {"reason"})
            return _order("fleet_resume", "flota", body, extra={"reason": body.get("reason")})

        @r("POST", P + "/remote-fleet/services/lift")
        def remote_service_lift(req, m, q, body):
            _only(body, {"service"})
            return _order("service_lift", "servicio", body, extra={"service": body.get("service")})

        @r("POST", P + "/remote-fleet/services/limits")
        def remote_service_limits(req, m, q, body):
            ks = {"service", "per_minute", "min_interval_s", "max_concurrent", "block_pause_s", "authorization_ref"}
            _only(body, ks)
            return _order("service_limits", "servicio", body, extra={k: body.get(k) for k in ks})

        @r("POST", P + "/remote-fleet/guard/repair")
        def remote_guard_repair(req, m, q, body):
            _only(body, {"reason"})
            return _order("guard_repair", "flota", body, extra={"reason": body.get("reason")})

        @r("POST", P + r"/remote-fleet/operations/(?P<op>[A-Za-z0-9_-]{8,64})/resolve")
        def remote_op_resolve(req, m, q, body):
            _only(body, {"decision"})
            return _order("op_resolve", "operacion", body, extra={"op_id": m["op"], "decision": body.get("decision")})

        @r("GET", P + "/capabilities")
        def caps(req, m, q, body):
            from .capacidades import capabilities
            return capabilities(e.mode, e.rotation_enabled, e.watcher.view() if e.watcher else {})

        @r("POST", P + "/discovery/refresh")
        def rediscover(req, m, q, body):
            e.refresh("manual")
            e.health.check_all(force=True)
            e.update_recovery()
            return {"connections": len(e.connections()), "found": len(e._all_found), "last": e.last_refresh}

        @r("POST", P + r"/connections/(?P<cid>[\w.:-]+)/policy")
        def policy(req, m, q, body):
            extra = sorted(set(body) - {"use", "actor"})
            if extra:
                raise ApiError(400, "unsupported_field", f"Campo no admitido: {', '.join(extra)}")
            return e.set_policy(m["cid"], str(body.get("use") or ""), str(body.get("actor") or "operador"))

        @r("GET", P + "/route-probe")
        def route_probe(req, m, q, body):
            self._only_params(q, ("host", "port"))
            host = q.get("host", [""])[0]
            try:
                port = int(q.get("port", ["443"])[0])
            except ValueError:
                raise ApiError(400, "invalid_request", "puerto inválido")
            return e.route_probe(host, port)

        @r("POST", P + r"/operations/interrupted/(?P<tid>tk_[0-9a-f]+)/resolve")
        def resolve_interrupted(req, m, q, body):
            try:
                return e.journal.resolve(m["tid"], str(body.get("actor") or "operador"))
            except KeyError:
                raise ApiError(404, "unknown_task", "No hay ninguna tarea interrumpida con ese id")

        @r("GET", P + "/connections")
        def conns(req, m, q, body):
            if q.get("refresh", ["0"])[0] == "1":
                e.refresh()
            return {"connections": [e.connection_view(c) for c in e.connections()],
                    "operator_selected": e.routes.operator_choice}

        @r("GET", P + r"/connections/(?P<cid>[\w.:-]+)")
        def conn(req, m, q, body):
            c = e.connection(m["cid"])
            if not c:
                raise ApiError(404, "unknown_connection", "Conexión inexistente")
            return e.connection_view(c)

        @r("POST", P + r"/connections/(?P<cid>[\w.:-]+)/check")
        def check(req, m, q, body):
            c = e.connection(m["cid"])
            if not c:
                raise ApiError(404, "unknown_connection", "Conexión inexistente")
            e.health.check(c)
            return e.connection_view(c)

        @r("POST", P + "/selection")
        def select(req, m, q, body):
            cid = body.get("connection_id")
            if cid is None:
                e.routes.operator_choice = None
                e.audit.record("route.selected", "Selección del operador anulada (automática)", actor="api")
                return {"operator_selected": None}
            e.routes.select(cid, actor=str(body.get("actor", "api")))
            return {"operator_selected": cid}

        @r("GET", P + "/routes")
        def leases(req, m, q, body):
            return {"routes": [l.to_dict() for l in e.routes.leases()]}

        @r("POST", P + "/routes")
        def acquire(req, m, q, body):
            lease = e.routes.acquire(str(body.get("owner") or ""), str(body.get("purpose") or "externa"),
                                     body.get("connection_id"), bool(body.get("allow_failover", True)),
                                     bool(body.get("allow_failback", True)))
            return self._route_payload(lease), 201

        @r("GET", P + r"/routes/(?P<lid>ls_[0-9a-f]+)")
        def get_lease(req, m, q, body):
            l = e.routes.get(m["lid"])
            if not l:
                raise ApiError(404, "unknown_lease", "Lease inexistente")
            return self._route_payload(l)

        @r("DELETE", P + r"/routes/(?P<lid>ls_[0-9a-f]+)")
        def release(req, m, q, body):
            owner = q.get("owner", [""])[0] or body.get("owner", "")
            e.routes.release(m["lid"], owner)
            return {"released": m["lid"]}

        @r("GET", P + "/tasks")
        def tasks(req, m, q, body):
            return {"tasks": [t.to_dict() for t in e.executor.all()]}

        @r("POST", P + "/tasks")
        def start(req, m, q, body):
            t = e.start_task(body)
            return t.to_dict(), 202

        @r("GET", P + r"/tasks/(?P<tid>tk_[0-9a-f]+)")
        def task(req, m, q, body):
            t = e.executor.get(m["tid"])
            if not t:
                raise ApiError(404, "unknown_task", "Tarea inexistente")
            return t.to_dict()

        @r("POST", P + r"/tasks/(?P<tid>tk_[0-9a-f]+)/stop")
        def stop(req, m, q, body):
            try:
                return e.executor.stop(m["tid"], str(body.get("reason") or "detenida vía API")).to_dict()
            except KeyError:
                raise ApiError(404, "unknown_task", "Tarea inexistente")

        @r("POST", P + "/stop-all")
        def stop_all(req, m, q, body):
            return e.stop_all(str(body.get("reason") or "parada general vía API"))

        @r("GET", P + "/rotation")
        def rot(req, m, q, body):
            return {"policies": [p.to_dict() for p in e.rotation.all()]}

        @r("POST", P + "/rotation")
        def rot_create(req, m, q, body):
            p = e.rotation.create(str(body.get("name") or ""), list(body.get("pool") or []),
                                  float(body.get("interval_s", 60)), int(body.get("max_changes_per_hour", 20)))
            return p.to_dict(), 201

        @r("POST", P + r"/rotation/(?P<name>[\w-]+)/(?P<action>activate|pause|stop)")
        def rot_state(req, m, q, body):
            st = {"activate": "active", "pause": "paused", "stop": "stopped"}[m["action"]]
            return e.rotation.set_state(m["name"], st, str(body.get("reason") or "operador")).to_dict()

        @r("GET", P + "/events")
        def events(req, m, q, body):
            since = int(q.get("since", ["0"])[0] or 0)
            kind = q.get("kind", [None])[0]
            limit = min(int(q.get("limit", ["200"])[0] or 200), 1000)
            return {"events": e.audit.events(since, kind, limit), "last_seq": e.audit.last_seq}

        @r("POST", P + "/shutdown")
        def shutdown(req, m, q, body):
            self.shutdown_requested.set()
            return {"shutting_down": True}, 202

    def enable_sim_control(self, sim) -> None:
        """Solo en modo simulación: permite cambiar el estado de una conexión ficticia."""
        e = self.engine

        @self._route("POST", f"/api/{API_VERSION}" + r"/sim/connections/(?P<cid>[\w.:-]+)/state")
        def sim_state(req, m, q, body):
            st = body.get("state")
            if m["cid"] not in sim.links or st not in ("up", "down", "disconnected"):
                raise ApiError(400, "invalid_request", "conexión simulada o estado inválido")
            sim.set_state(m["cid"], st)
            e.audit.record("sim.state", f"[SIMULACIÓN] {m['cid']} -> {st}", connection_id=m["cid"], state=st)
            e.refresh()
            c = e.connection(m["cid"])
            if c:
                e.health.check(c)
            return {"connection_id": m["cid"], "state": st}

        @self._route("POST", f"/api/{API_VERSION}/sim/phone/(?P<action>[a-z]+)")
        def sim_phone(req, m, q, body):
            """E17 · [SIMULACIÓN] enchufar/desenchufar un teléfono por USB (anclaje) para ver la detección en caliente."""
            if m["action"] not in ("plug", "unplug"):
                raise ApiError(400, "invalid_request", "acción: plug | unplug")
            from .models import Kind
            from .simulator import SimLink
            if m["action"] == "plug":
                sim.plug(SimLink("sim-usb", "SIM Teléfono USB (anclaje)", Kind.TETHER, "192.168.42.129", "192.168.42.1",
                                 "203.0.113.77", 60, "up", 70.0, mac="02:00:00:00:42:01"))
            else:
                sim.unplug("sim-usb")
            e.audit.record("sim.phone", f"[SIMULACIÓN] teléfono USB: {m['action']}", action=m["action"])
            e.refresh("aviso_del_sistema")
            c = e.connection("sim-usb")
            if c:
                e.health.check(c)
            e.update_recovery()
            return {"action": m["action"]}

    def _route_payload(self, lease) -> dict[str, Any]:
        d = lease.to_dict()
        d["bind"] = {"source_ip": lease.local_ip, "source_port": 0,
                     "how": "Enlaza tu socket a source_ip antes de conectar (p.ej. socket.create_connection(dst, source_address=(source_ip, 0)))."}
        return d

    # ------------------------------------------------------------------
    def _host_ok(self, h: BaseHTTPRequestHandler) -> bool:
        host = (h.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}")

    def _origin_ok(self, h: BaseHTTPRequestHandler) -> bool:
        origin = h.headers.get("Origin")
        return origin is None or origin in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}")

    @staticmethod
    def _only_params(q: dict, allowed: tuple[str, ...]) -> None:
        """Las vistas de lectura rechazan parámetros desconocidos (p. ej. ``refresh=1``) en vez de ignorarlos."""
        bad = sorted(set(q) - set(allowed))
        if bad:
            raise ApiError(400, "unsupported_parameter", f"Parámetro no admitido en esta vista: {', '.join(bad)}")

    def _authenticate(self, h: BaseHTTPRequestHandler) -> Principal:
        a = h.headers.get("Authorization") or ""
        presented = a[7:].strip() if a.startswith("Bearer ") else ""
        if presented and hmac.compare_digest(presented, self.token):
            return Principal(SCOPE_ADMIN, "session", "operator")
        try:
            return self.tokens.verify(presented)
        except TokenError as e:
            raise ApiError(e.status, e.code, e.message)

    def _send(self, h: BaseHTTPRequestHandler, status: int, payload: Any, ctype: str = "application/json; charset=utf-8") -> None:
        self._log_access(h, status)
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        h.send_response(status)
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(data)))
        h.send_header("Cache-Control", "no-store")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.send_header("X-Frame-Options", "DENY")
        h.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'")
        h.end_headers()
        h.wfile.write(data)

    def _error(self, h, status: int, code: str, message: str, details: Optional[dict] = None) -> None:
        h._cauce_code = code
        err = {"code": code, "message": message, "status": status}
        if details:
            err["details"] = details              # E10: p. ej. retry_after_s (S1) o condition (S2); sin secretos
        self._send(h, status, {"error": err})

    def _dispatch(self, h: BaseHTTPRequestHandler, method: str) -> None:
        h._cauce_principal = None
        h._cauce_code = ""
        h._cauce_method = method
        self._dispatch_inner(h, method)

    def _log_access(self, h: BaseHTTPRequestHandler, status: int) -> None:
        """Se anota ANTES de enviar la respuesta (así el registro existe cuando el cliente la recibe)."""
        url = urlsplit(getattr(h, "path", ""))
        if url.path.startswith("/api/"):   # solo se anotan las claves de la consulta, nunca los valores
            keys = ",".join(sorted(parse_qs(url.query)))
            self.access.record(getattr(h, "_cauce_principal", None), getattr(h, "_cauce_method", "?"),
                               url.path + (f"?{keys}" if keys else ""), status, getattr(h, "_cauce_code", ""))

    def _dispatch_inner(self, h: BaseHTTPRequestHandler, method: str) -> None:
        try:
            if not self._host_ok(h):
                return self._error(h, 421, "bad_host", "Cabecera Host no permitida")
            url = urlsplit(h.path)
            if method == "GET" and url.path in ("/", "/index.html"):
                t = parse_qs(url.query).get("t", [""])[0]
                if not hmac.compare_digest(t, self.token):
                    return self._send(h, 401, "<h1>Cauce</h1><p>Abre el panel con <code>cauce panel</code> "
                                      "(incluye el token de sesión en la URL).</p>".encode("utf-8"), "text/html; charset=utf-8")
                with open(os.path.join(WEB_DIR, "index.html"), "rb") as fh:
                    html = fh.read().replace(b"__CAUCE_TOKEN__", self.token.encode())
                return self._send(h, 200, html, "text/html; charset=utf-8")
            if method == "GET" and url.path == "/conexiones":
                # E17: pantalla central de conexiones. Mismo token de sesión (admin) que el panel.
                t = parse_qs(url.query).get("t", [""])[0]
                if not hmac.compare_digest(t, self.token):
                    return self._send(h, 401, "<h1>Cauce</h1><p>Abre «Conexiones» desde el acceso de Cauce "
                                      "(incluye el token de sesión en la URL).</p>".encode("utf-8"), "text/html; charset=utf-8")
                with open(os.path.join(WEB_DIR, "conexiones.html"), "rb") as fh:
                    html = fh.read().replace(b"__CAUCE_TOKEN__", self.token.encode())
                return self._send(h, 200, html, "text/html; charset=utf-8")
            if not url.path.startswith(f"/api/{API_VERSION}/"):
                return self._error(h, 404, "not_found", "Ruta inexistente")
            if url.path != f"/api/{API_VERSION}/ping":
                h._cauce_principal = principal = self._authenticate(h)
                # Autorización en el servidor, ANTES de leer el cuerpo o ejecutar nada.
                for m_, pat, _fn, need in self.routes:
                    if m_ == method and pat.match(url.path):
                        if not _allowed(principal.scope, need):
                            raise ApiError(403, "insufficient_scope",
                                           f"Esta credencial ({principal.scope}) no tiene permiso {need} para {method} {url.path}")
                        break
            if method != "GET" and not self._origin_ok(h):
                return self._error(h, 403, "bad_origin", "Origin no permitido")
            body: dict = {}
            if method in ("POST", "DELETE"):
                n = int(h.headers.get("Content-Length") or 0)
                if n < 0:   # E7: rfile.read(-1) esperaría hasta que el cliente cerrara, ocupando el hilo
                    return self._error(h, 400, "invalid_request", "Content-Length negativo")
                if n > MAX_BODY:
                    return self._error(h, 413, "too_large", "Cuerpo demasiado grande")
                if n:
                    try:
                        body = json.loads(h.rfile.read(n).decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        return self._error(h, 400, "invalid_json", "JSON inválido")
                    if not isinstance(body, dict):
                        return self._error(h, 400, "invalid_json", "Se esperaba un objeto JSON")
            q = parse_qs(url.query)
            for m_, pat, fn, _need in self.routes:
                if m_ != method:
                    continue
                match = pat.match(url.path)
                if match:
                    out = fn(h, match.groupdict(), q, body)
                    status = 200
                    if isinstance(out, tuple):
                        out, status = out
                    return self._send(h, status, out)
            return self._error(h, 404, "not_found", "Ruta inexistente")
        except ApiError as e:
            self._error(h, e.status, e.code, e.message)
        except TokenError as e:
            self._error(h, e.status, e.code, e.message)
        except SessionError as e:
            self._error(h, e.status, e.code, e.message, getattr(e, "details", None))
        except EngineError as e:
            self._error(h, e.status, e.code, e.message)
        except RouteError as e:
            status = {"not_owner": 403, "unknown_lease": 404, "unknown_connection": 404}.get(e.code, 409)
            self._error(h, status, e.code, e.message)
        except RotationDisabled as e:
            self._error(h, 403, "rotation_disabled", str(e))
        except PolicyError as e:
            self._error(h, 409, "policy_error", str(e))
        except (ValueError, TypeError) as e:
            self._error(h, 400, "invalid_request", str(e))
        except Exception as e:
            self.engine.audit.record("error", f"Error interno de API: {e!r}"[:500],
                                     path=urlsplit(getattr(h, "path", "")).path)   # E7: sin valores de la consulta
            self._error(h, 500, "internal_error", "Error interno; ver registro de errores")

    # ------------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="cauce-api", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        if self._thread:
            self._thread.join(timeout=5)
