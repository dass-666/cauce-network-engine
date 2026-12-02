"""Orquestador: une detección, salud, rutas, rotación, ejecutor y auditoría."""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Optional
from urllib.parse import urlsplit

from . import __version__
from .audit import AuditLog
from .capacidades import capabilities
from .executor import Step, TaskExecutor
from .gestion import EGRESS_REFERENCE, USES, ConnectionPolicyStore, route_for, simulated_route_for
from .health import HealthConfig, HealthMonitor
from .independence import analyze
from .models import Connection, Health, TERMINAL_TASK_STATES
from .net import Network
from .policy import RotationController
from .recovery import RecoveryCoordinator, TaskJournal
from .routing import RouteError, RouteManager
from .session_store import ReviewStore, SessionStore
from .sessions import SessionRegistry


def _mac_key(mac: Optional[str]) -> Optional[str]:
    m = "".join(ch for ch in str(mac or "").lower() if ch in "0123456789abcdef")
    return m if len(m) == 12 and m.strip("0") and m != "f" * 12 else None


class EngineError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class Engine:
    def __init__(self, cfg: dict, discovery, network: Network, audit: Optional[AuditLog] = None,
                 mode: str = "real"):
        self.cfg = cfg
        self.mode = mode
        self.discovery = discovery
        self.network = network
        os.makedirs(cfg["data_dir"], exist_ok=True)
        self.audit = audit or AuditLog(os.path.join(cfg["data_dir"], "audit.jsonl"))
        self._conns: dict[str, Connection] = {}
        self._conn_lock = threading.RLock()
        self.started_at = time.time()
        self.last_discovery_error: Optional[str] = None
        self._egress_cache: dict = {}
        hc = cfg["health"]
        self.health = HealthMonitor(network, self.audit, HealthConfig(
            targets=list(hc["targets"]), interval_s=hc["interval_s"], max_interval_s=hc["max_interval_s"],
            timeout_s=hc["timeout_s"], fail_threshold=hc["fail_threshold"],
            recover_threshold=hc["recover_threshold"], degraded_latency_ms=hc["degraded_latency_ms"],
        ), self.connections)
        # E17: uso por conexión que decide el operador, sin tocar Windows (cauce/gestion.py)
        self.policies = ConnectionPolicyStore(os.path.join(cfg["data_dir"], "gestion_conexiones.json"))
        self.routes = RouteManager(self.audit, self.connections, self.health.state_of,
                                   use_of=lambda cid: self.policies.use_of(self.connection(cid)),
                                   continuity_of=lambda: self.continuity.ids() if getattr(self, "continuity", None)
                                   else (None, None))
        self.rotation_enabled = mode != "real" or bool(cfg["lab"].get("rotation_enabled", False))
        self.rotation = RotationController(self.routes, self.audit, enabled=self.rotation_enabled)
        from .routers import build_observers
        self.routers = build_observers(cfg.get("routers") or [], self.audit)
        self.executor = TaskExecutor(network, self.routes, self.health, self.rotation, self.audit, self.connection)
        self.health.on_change(self._on_health_change)
        sc = cfg.get("sessions") or {}
        self.sessions = SessionRegistry(self.audit, self._session_network_state,
                                        lambda cid: self.connection(cid) is not None,
                                        max_sessions=int(sc.get("max", 2)),
                                        default_timeout_s=float(sc.get("heartbeat_timeout_s", 30.0)),
                                        store=(SessionStore(os.path.join(cfg["data_dir"], "sessions_state.json"))
                                               if sc.get("persist", True) else None),
                                        restore_max_age_s=float(sc.get("restore_max_age_s", 3600.0)),
                                        review_store=(ReviewStore(os.path.join(cfg["data_dir"], "sessions_reviews.json"))
                                                      if sc.get("persist", True) else None))
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        # E17 · detección completa, salida del sistema, recuperación e historial de tareas
        self._all_found: list[Connection] = []
        self.last_refresh: dict[str, Any] = {"at": None, "reason": None, "duration_ms": None}
        self.system_egress: Optional[dict] = None
        self._egress_history: list[tuple[float, Optional[str]]] = []
        self._change_signal = threading.Event()
        self._change_signal_at = 0.0
        self.watcher = None
        rc = cfg.get("recovery") or {}
        self.recovery = RecoveryCoordinator(self.audit, os.path.join(cfg["data_dir"], "incidentes_red.json"),
                                            stabilize_s=float(rc.get("stabilize_s", 20.0)))
        self.journal = TaskJournal(os.path.join(cfg["data_dir"], "diario_tareas.json"), self.audit)
        self.audit.subscribe(self._on_audit)
        from .continuidad import ContinuityService
        self.continuity = ContinuityService(self, os.path.join(cfg["data_dir"], "continuidad.json"))

    # --- inventario -----------------------------------------------------
    def refresh(self, reason: str = "periodica") -> list[Connection]:
        t0 = time.time()
        try:
            found = self.discovery.discover()
            self.last_discovery_error = None
        except Exception as e:
            self.last_discovery_error = f"{type(e).__name__}: {e}"
            self.audit.record("error", f"Fallo en detección de interfaces: {e}")
            self.last_refresh = {"at": time.time(), "reason": reason, "duration_ms": round((time.time() - t0) * 1000),
                                 "error": self.last_discovery_error}
            return self.connections()
        self._all_found = list(found)
        d = self.cfg["discovery"]
        excl = set(d.get("exclude") or [])
        only = set(d.get("only") or [])
        kept = []
        for c in found:
            if c.id in excl or c.name in excl:
                continue
            if only and c.id not in only and c.name not in only:
                continue
            if c.is_virtual and not d.get("include_virtual"):
                continue
            kept.append(c)
        self._apply_egress_check(kept)
        analyze(kept)
        with self._conn_lock:
            old = self._conns
            self._conns = {c.id: c for c in kept}
        # Mismo adaptador con otro identificador (Windows le da otro ifIndex al cambiarlo de puerto USB, por
        # ejemplo): se reconoce por la MAC y se anota como cambio de identificador, no como alta y baja.
        removed = {cid: c for cid, c in old.items() if cid not in self._conns}
        renamed: dict[str, str] = {}
        by_mac = {_mac_key(c.mac): cid for cid, c in removed.items() if _mac_key(c.mac)}
        for c in kept:
            if c.id not in old and _mac_key(c.mac) in by_mac:
                prev_id = by_mac.pop(_mac_key(c.mac))
                renamed[c.id] = prev_id
                self.audit.record("inventory.reidentified", f"{c.name}: identificador {prev_id} -> {c.id} (misma MAC)",
                                  connection_id=c.id, previous_id=prev_id)
        for cid, c in removed.items():
            if cid in renamed.values():
                self.health.forget(cid)
                continue
            self.audit.record("inventory.removed", f"Conexión desaparecida: {c.name}", connection_id=cid)
            self.health.forget(cid)
            # Un adaptador que desaparece (teléfono desenchufado) no pasa por DOWN: se libera igual
            for lease in self.routes.leases():
                if lease.connection_id == cid:
                    self.routes.failover(lease, f"la conexión {c.name} desapareció del sistema")
        for c in kept:
            prev = old.get(c.id) or old.get(renamed.get(c.id, ""))
            if prev is None:
                self.audit.record("inventory.added", f"Conexión detectada: {c.name} ({c.kind.value}, {c.link.value})",
                                  connection_id=c.id, ip=c.primary_ip, gateway=c.gateway, independence=c.independence.value)
            elif (prev.link, prev.ipv4, prev.gateway) != (c.link, c.ipv4, c.gateway):
                self.audit.record("inventory.changed", f"Cambio en {c.name}: enlace {prev.link.value}->{c.link.value}, IP {prev.primary_ip}->{c.primary_ip}",
                                  connection_id=c.id)
        self.sessions.evaluate()
        self._measure_egress()
        self.last_refresh = {"at": time.time(), "reason": reason, "duration_ms": round((time.time() - t0) * 1000),
                             "error": None}
        if reason != "periodica":
            self.audit.record("inventory.refreshed", f"Detección repetida ({reason}): {len(found)} interfaces",
                              reason=reason, found=len(found))
        self.update_recovery()
        return kept

    # --- E17 · salida del sistema, uso por conexión, recuperación ------------------------------------------
    def _measure_egress(self) -> None:
        """Qué interfaz usa Windows para salir a internet (sin enviar nada). Se mide en cada detección."""
        try:
            if self.mode == "real":
                r = route_for(EGRESS_REFERENCE, 443, self._all_found)
            else:
                cands = self.routes.candidates()
                r = simulated_route_for(EGRESS_REFERENCE, 443, cands[0] if cands else None)
        except (OSError, ValueError) as e:
            r = {"kind": "error", "connection": None, "note": f"{type(e).__name__}: {e}"}
        r["measured_at"] = time.time()
        cid = (r.get("connection") or {}).get("id")
        prev = self._egress_history[-1][1] if self._egress_history else "__nada__"
        if cid != prev:
            self._egress_history.append((time.time(), cid))
            del self._egress_history[:-20]
            if prev != "__nada__":
                self.audit.record("inventory.system_egress_changed",
                                  f"Windows sale ahora por {(r.get('connection') or {}).get('name') or 'ninguna interfaz'}",
                                  connection_id=cid, previous=prev)
        self.system_egress = r

    def egress_at(self, ts: float) -> Optional[str]:
        cid = None
        for at, c in self._egress_history:
            if at <= ts:
                cid = c
        return cid

    def route_probe(self, host: str, port: int) -> dict:
        if self.mode == "real":
            return route_for(host, port, self._all_found or self.connections())
        cands = self.routes.candidates()
        return simulated_route_for(host, port, cands[0] if cands else None)

    def set_policy(self, conn_id: str, use: str, actor: str = "operador") -> dict:
        c = self.connection(conn_id) or next((x for x in self._all_found if x.id == conn_id), None)
        if c is None:
            raise EngineError("unknown_connection", f"No existe la conexión {conn_id}", 404)
        if use not in USES:
            raise EngineError("invalid_request", f"uso debe ser uno de: {', '.join(USES)}")
        old = self.policies.use_of(c)
        out = self.policies.set(c, use, actor)
        self.audit.record("route.policy", f"{actor}: uso de {c.name} {old} -> {use}", connection_id=c.id,
                          old=old, new=use, actor=actor[:40])
        moved, kept = 0, 0
        if use == "excluida":
            if self.routes.operator_choice == c.id:
                self.routes.operator_choice = None
            for lease in self.routes.leases():
                if lease.connection_id == c.id:
                    if self.routes.failover(lease, f"{c.name} excluida por el operador"):
                        moved += 1
                    else:
                        kept += 1
                        self.audit.record("route.on_excluded",
                                          f"'{lease.purpose}' sigue en {c.name}: no permite conmutar o no hay alternativa",
                                          lease_id=lease.id)
        self.update_recovery()
        return {**out, "previous": old, "leases_moved": moved, "leases_without_alternative": kept}

    def network_gate(self) -> dict[str, Any]:
        """E17c: ¿puede EMPEZAR ahora un envío que depende de internet? Lo consulta el dueño de cada sesión (Forms) en
        cada latido. Solo sí con mediciones REALES, conectividad comprobada (no vieja, no sin medir) y la red estable
        (ni sin conexión, ni conmutada, ni estabilizándose). Es una puerta para EMPEZAR: no repite ni anula nada."""
        from .status import connectivity_view
        v = connectivity_view(self, time.time())
        rc = self.recovery.view()
        out = {"mode": self.mode, "connectivity": v["state"], "phase": rc["phase"], "stable_in_s": rc.get("stable_in_s")}
        if self.mode != "real":
            return {**out, "external_sends_allowed": False, "code": "simulated_measurements",
                    "text": "Las mediciones de la red son simuladas: no se envía a portales externos."}
        if v["state"] not in ("usable", "degraded"):
            return {**out, "external_sends_allowed": False, "code": "no_verified_connectivity",
                    "text": "No hay conectividad comprobada ahora mismo (sin conexión, sin medir o medición vieja)."}
        if rc["phase"] != "estable" or not rc["unsafe_operations_allowed"]:
            return {**out, "external_sends_allowed": False, "code": "network_recovering",
                    "text": "La red se está recuperando de un corte: se espera a que esté estable."}
        return {**out, "external_sends_allowed": True, "code": "ok", "text": "Conectividad comprobada y estable."}

    def _healthy(self) -> set[str]:
        return {c.id for c in self.connections() if c.usable and self.health.state_of(c.id) in (Health.HEALTHY, Health.DEGRADED)}

    def _operations(self) -> list[dict]:
        egress = (self.system_egress or {}).get("connection") or {}
        ops: list[dict] = []
        for s in self.sessions.all():
            ops.append({"type": "session", "id": s.id, "label": s.label,
                        "connection_id": s.connection_id or egress.get("id"),
                        "in_progress": s.operation == "in_progress", "requires_human": s.requires_human})
        task_leases = set()
        for t in self.executor.all():
            if t.state not in TERMINAL_TASK_STATES:
                task_leases.add(t.lease.id)
                ops.append({"type": "task", "id": t.id, "label": t.name, "connection_id": t.lease.connection_id,
                            "in_progress": True, "state": t.state.value, "requires_human": False})
        for l in self.routes.leases():
            if l.id not in task_leases:
                ops.append({"type": "lease", "id": l.id, "label": f"{l.owner}: {l.purpose}",
                            "connection_id": l.connection_id, "in_progress": False, "requires_human": False})
        return ops

    def update_recovery(self) -> str:
        snap = self.health.snapshot()
        conns = self.connections()
        measured = any(snap.get(c.id, {}).get("state", Health.UNKNOWN.value) != Health.UNKNOWN.value for c in conns)
        in_use = {o["connection_id"] for o in self._operations() if o.get("connection_id")}
        egress = ((self.system_egress or {}).get("connection") or {}).get("id")
        if egress and egress in {c.id for c in conns}:
            in_use.add(egress)               # la salida de Windows la usan el navegador y todo lo que no pide ruta
        in_use &= {c.id for c in conns} | in_use      # una conexión desaparecida sigue contando como perdida
        # E18c: una conexión recién aparecida y aún SIN MEDIR no está «perdida». Visto en la MSI al enchufar el teléfono:
        # Windows pasó a salir por él antes del primer sondeo y se abrió un incidente falso de 21 s.
        present = {c.id for c in conns}
        in_use = {cid for cid in in_use if cid not in present
                  or snap.get(cid, {}).get("state", Health.UNKNOWN.value) != Health.UNKNOWN.value}
        names = {c.id: c.name for c in self._all_found or conns}
        return self.recovery.update(measured, self._healthy(), in_use, names, self._operations)

    def _on_audit(self, ev: dict) -> None:
        k = ev.get("kind", "")
        if k.startswith("task.") and k not in ("task.interrupted_by_restart", "task.interrupted_reviewed",
                                               "task.journal_write_failed") or k == "route.verified":
            try:
                self.journal.snapshot(self.executor.all())
            except Exception:  # noqa: BLE001
                pass

    def signal_change(self, origin: str) -> None:
        """Aviso del sistema (vigilante): se vuelve a detectar en el ciclo de fondo, agrupando ráfagas."""
        self._change_signal_at = time.time()
        self._change_signal.set()

    def _apply_egress_check(self, conns: list[Connection]) -> None:
        """Si se configuró un endpoint PROPIO que devuelve la IP pública, se consulta por
        cada conexión (enlazando a su IP). Sin él, la IP pública queda sin verificar."""
        url = self.cfg.get("egress_check_url")
        if not url or self.mode != "real":
            return
        from .net import ConnectFailed, LabRequest, ResponseLost
        for c in conns:
            if not c.usable or c.public_ip:
                continue
            key = (c.id, c.primary_ip)
            cached = self._egress_cache.get(key)
            if cached and time.time() - cached[1] < 600:
                c.public_ip = cached[0]
                continue
            try:
                r = self.network.request(c, LabRequest("GET", url, timeout=5))
                ip = r.body.decode("utf-8", "replace").strip()[:45]
                if r.status == 200 and r.local_ip == c.primary_ip and ip.count(".") == 3:
                    c.public_ip = ip
                    self._egress_cache[key] = (ip, time.time())
            except (ConnectFailed, ResponseLost) as e:
                self.audit.record("inventory.egress_check_failed", f"No se pudo verificar IP pública de {c.name}: {e}", connection_id=c.id)

    def connections(self) -> list[Connection]:
        with self._conn_lock:
            return list(self._conns.values())

    def connection(self, conn_id: str) -> Optional[Connection]:
        with self._conn_lock:
            return self._conns.get(conn_id)

    def connection_view(self, c: Connection) -> dict[str, Any]:
        d = c.to_dict()
        d["health"] = self.health.snapshot().get(c.id, {"state": Health.UNKNOWN.value})
        d["available"] = self.routes.is_available(c.id)
        d["operator_selected"] = self.routes.operator_choice == c.id
        d["active_leases"] = sum(1 for l in self.routes.leases() if l.connection_id == c.id)
        return d

    def _session_network_state(self, conn_id: Optional[str]) -> str:
        """Estado de red atribuible a una sesión: "ok" | "degraded" | "down" | "unknown".
        Solo lee el estado en memoria (no lanza sondeos)."""
        if conn_id is None:
            from .status import connectivity_view
            st = connectivity_view(self, time.time())["state"]
            return {"usable": "ok", "degraded": "degraded", "unknown": "unknown"}.get(st, "down")
        c = self.connection(conn_id)
        if c is None or not c.usable:
            return "down"
        h = self.health.state_of(conn_id)
        return {Health.HEALTHY: "ok", Health.DEGRADED: "degraded", Health.DOWN: "down"}.get(h, "unknown")

    # --- reacción a cambios de salud -------------------------------------
    def _on_health_change(self, conn_id: str, old: Health, new: Health) -> None:
        try:
            self._react_health(conn_id, old, new)
        finally:
            self.sessions.evaluate()
            try:
                self._measure_egress()
                self.update_recovery()
            except Exception as e:  # noqa: BLE001
                self.audit.record("error", f"Fallo al evaluar la recuperación: {e!r}")

    def _react_health(self, conn_id: str, old: Health, new: Health) -> None:
        if new == Health.DOWN:
            for lease in self.routes.leases():
                if lease.connection_id == conn_id:
                    self.routes.failover(lease, f"pérdida de conectividad confirmada en {conn_id}")
        elif new in (Health.HEALTHY, Health.DEGRADED) and old == Health.DOWN:
            self.audit.record("health.recovered", f"{conn_id} recuperada", connection_id=conn_id)
            for lease in self.routes.leases():
                if lease.preferred_connection_id == conn_id:
                    self.routes.failback_if_possible(lease)

    # --- tareas ---------------------------------------------------------
    def _check_lab_url(self, url: str) -> None:
        u = urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise EngineError("invalid_url", f"URL inválida: {url}")
        if u.hostname not in self.cfg["lab"]["allowed_hosts"]:
            raise EngineError("target_not_allowed",
                              f"{u.hostname} no está en lab.allowed_hosts; solo se permiten destinos de laboratorio propios", 403)

    def start_task(self, spec: dict[str, Any], run_async: bool = True):
        owner = str(spec.get("owner") or "").strip()
        if not owner:
            raise EngineError("invalid_request", "owner es obligatorio")
        raw_steps = spec.get("steps") or []
        if not raw_steps or len(raw_steps) > 1000:
            raise EngineError("invalid_request", "steps debe tener entre 1 y 1000 pasos")
        steps = []
        for s in raw_steps:
            if not isinstance(s, dict):
                raise EngineError("invalid_request", "cada paso necesita url")
            if not isinstance(s, dict) or "url" not in s:
                raise EngineError("invalid_request", "cada paso necesita url")
            self._check_lab_url(s["url"])
            steps.append(Step(method=s.get("method", "GET"), url=s["url"], body=s.get("body"),
                              idempotent=s.get("idempotent"), idempotency_key=s.get("idempotency_key")))
        # E17: con la red sin estabilizar no empieza nada que no se pueda repetir sin riesgo (no se duplica un envío)
        unsafe = [i + 1 for i, st in enumerate(steps) if not st.safe_to_retry]
        if unsafe and not self.recovery.allows_unsafe():
            v = self.recovery.view()
            raise EngineError("network_recovering",
                              f"La red está en «{v['phase']}»: no se inicia una tarea con pasos no idempotentes "
                              f"(pasos {unsafe[:5]}) hasta que esté estable"
                              + (f" (faltan {v['stable_in_s']:g} s)" if v.get("stable_in_s") is not None else ""), 409)
        policy = spec.get("rotation_policy")
        if policy:
            try:
                self.rotation.get(policy)
            except Exception as e:
                raise EngineError("unknown_policy", str(e))
        try:
            lease = self.routes.acquire(owner, spec.get("name", "tarea"), spec.get("connection_id"),
                                        allow_failover=bool(spec.get("allow_failover", True)),
                                        allow_failback=bool(spec.get("allow_failback", True)))
        except RouteError as e:
            raise EngineError(e.code, e.message, 409)
        task = self.executor.create(
            spec.get("name", "tarea"), owner, steps, lease,
            max_attempts=int(spec.get("max_attempts", 3)),
            step_timeout_s=float(spec.get("step_timeout_s", 10)),
            max_duration_s=float(spec.get("max_duration_s", 300)),
            step_delay_s=float(spec.get("step_delay_s", 0)),
            rotation_policy=policy,
        )
        if policy:
            try:
                self.rotation.attach(policy, lease)
            except Exception as e:
                self.executor.stop(task.id, str(e))
                raise EngineError("policy_error", str(e))
        if run_async:
            self.executor.start(task)
        else:
            self.executor.run(task)
        return task

    def stop_all(self, reason: str = "parada general solicitada") -> dict:
        n = self.executor.stop_all(reason)
        self.rotation.stop_all(reason)
        self.audit.record("engine.stop_all", f"Parada general: {n} tareas detenidas", reason=reason)
        return {"tasks_stopped": n}

    # --- diagnóstico ----------------------------------------------------
    def diagnostics(self) -> dict[str, Any]:
        tasks = self.executor.all()
        return {
            "version": __version__, "mode": self.mode, "uptime_s": round(time.time() - self.started_at, 1),
            "discovery_provider": getattr(self.discovery, "name", "?"),
            "last_discovery_error": self.last_discovery_error,
            "health_targets": self.health.cfg.targets,
            "lab_allowed_hosts": self.cfg["lab"]["allowed_hosts"],
            "connections": len(self._conns),
            "active_leases": len(self.routes.leases()),
            "tasks_running": sum(1 for t in tasks if t.state not in TERMINAL_TASK_STATES),
            "tasks_total": len(tasks),
            "audit_last_seq": self.audit.last_seq,
            "rotation_enabled": self.rotation_enabled,
            "routers": len(self.routers),
            "browser_sessions": len(self.sessions.all()),
            "recovery_phase": self.recovery.phase,
            "change_watcher": self.watcher.view() if self.watcher else {"available": False, "error": "no iniciado"},
            "global_routes_modified": False,  # el motor nunca modifica la tabla de rutas
            "note": "Simulación: no prueba hardware real" if self.mode == "simulated" else None,
        }

    # --- ciclo de vida --------------------------------------------------
    def resume_gap_s(self) -> float:
        """Un ciclo de fondo que tarda más que esto indica que el equipo estuvo suspendido (o congelado)."""
        return max(30.0, 3 * float(self.cfg["discovery"]["refresh_s"]) + 10.0)

    def check_resume(self, now: float, last_tick: float) -> bool:
        """Tras suspender y reanudar Windows las mediciones anteriores ya no valen: se anota, se vuelve a
        detectar y se sondea todo de inmediato. Hasta entonces la vista las marca como «sin verificar»."""
        gap = now - last_tick
        if last_tick <= 0 or gap < self.resume_gap_s():
            return False
        self.audit.record("system.resume_detected", f"Pausa de {gap:.0f} s (¿suspensión?): se vuelve a medir todo",
                          gap_s=round(gap, 1))
        self.refresh()
        self.health.check_all(force=True)
        return True

    def _background(self) -> None:
        last_refresh = 0.0
        last_tick = 0.0
        while not self._stop.is_set():
            now = time.time()
            if self.check_resume(now, last_tick):
                last_refresh = now
            last_tick = now
            if self._change_signal.is_set() and now - self._change_signal_at >= 1.5:
                self._change_signal.clear()          # ráfaga de avisos agrupada: una sola detección
                self.refresh("aviso_del_sistema")
                last_refresh = now
            elif now - last_refresh >= self.cfg["discovery"]["refresh_s"]:
                self.refresh()
                last_refresh = now
            try:
                self.update_recovery()
            except Exception as e:  # noqa: BLE001
                self.audit.record("error", f"Fallo al evaluar la recuperación: {e!r}")
            try:
                self.continuity.tick(time.time())
            except Exception as e:  # noqa: BLE001
                self.audit.record("error", f"Fallo en las consultas de continuidad: {e!r}")
            for rw in self.routers:
                try:
                    rw.poll()
                except Exception as e:  # noqa: BLE001
                    self.audit.record("error", f"Fallo en observación de router: {e!r}")
            try:
                self.sessions.evaluate()
            except Exception as e:
                self.audit.record("error", f"Fallo al evaluar sesiones: {e!r}")
            try:
                self.rotation.tick()
            except Exception as e:
                self.audit.record("error", f"Fallo en rotación: {e!r}")
            self._stop.wait(1.0)

    def start(self) -> None:
        self.audit.record("engine.start", f"Motor iniciado (modo {self.mode})", version=__version__)
        self.refresh("arranque")
        self.health.check_all(force=True)
        self.update_recovery()
        if self.mode == "real" and self.cfg["discovery"].get("watch", True):
            from .discovery.watch import SystemChangeWatcher
            self.watcher = SystemChangeWatcher(self.signal_change)
            if self.watcher.start():
                self.audit.record("inventory.watch_started", "Avisos de Windows activos: se detecta al enchufar o desenchufar")
            else:
                self.audit.record("inventory.watch_unavailable",
                                  f"Sin avisos del sistema ({self.watcher.error}): solo detección periódica")
        for rw in self.routers:
            rw.poll(force=True)
        self.health.start()
        th = threading.Thread(target=self._background, name="cauce-engine", daemon=True)
        th.start()
        self._threads.append(th)

    def shutdown(self, reason: str = "cierre solicitado") -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        self.executor.stop_all(reason)
        self.executor.join_all(timeout=10)
        self.health.stop()
        for th in self._threads:
            th.join(timeout=5)
        self.audit.record("engine.stop", f"Motor detenido limpiamente ({reason})")
