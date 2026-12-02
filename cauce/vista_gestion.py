"""E17 · Documento único de la pantalla «Conexiones» (solo administrador; solo lee el estado que el motor ya tiene).

Reúne: interfaces (también las que el motor no usa, diciendo por qué), uso decidido por el operador, salida
predeterminada de Windows, cada operación con el enlace que usa, la fase de recuperación con sus incidentes, la
continuidad de cada sesión y el inventario de capacidades reales/simuladas.
"""
from __future__ import annotations

import time
from typing import Any

from .capacidades import capabilities
from .models import Health, Kind, TERMINAL_TASK_STATES

_KIND_LABEL = {"wifi": "Wi‑Fi", "ethernet": "Ethernet", "tether": "Teléfono (anclaje)", "mobile": "Datos móviles",
               "vpn": "VPN", "virtual": "Virtual", "loopback": "Local", "simulated": "Simulada", "unknown": "Desconocida"}


def _verdict(c, h: dict) -> tuple[str, str]:
    state = h.get("state", Health.UNKNOWN.value)
    if c.link.value == "disabled":
        return "desactivada", "Desactivada en Windows"
    if c.link.value != "up":
        if c.kind == Kind.ETHERNET and c.media_connected is False:
            return "sin_enlace", "Sin cable o sin red al otro lado"
        if c.kind == Kind.WIFI:
            return "sin_enlace", "Wi‑Fi sin red conectada"
        return "sin_enlace", "Sin enlace"
    if not c.ipv4:
        return "sin_ip", "Enlace activo pero sin dirección IP (¿DHCP?)"
    if state == Health.UNKNOWN.value:
        return "midiendo", "Aún sin mediciones"
    if state == Health.DOWN.value:
        return "sin_internet", h.get("last_error") or "No alcanza el destino de diagnóstico"
    if state == Health.DEGRADED.value:
        return "degradada", "Responde con fallos o latencia alta"
    return "ok", "Funciona"


def management_view(e) -> dict[str, Any]:
    now = time.time()
    snap = e.health.snapshot()
    managed = {c.id for c in e.connections()}
    egress = e.system_egress or {}
    egress_id = (egress.get("connection") or {}).get("id")
    leases = e.routes.leases()
    d = e.cfg["discovery"]
    found = e._all_found or e.connections()
    cont_ids = e.continuity.ids()
    conns = []
    for c in sorted(found, key=lambda x: (x.is_virtual, x.kind.value, x.name)):
        h = snap.get(c.id, {})
        verdict, text = _verdict(c, h) if c.id in managed else ("no_gestionada", "")
        why_not = None
        if c.id not in managed:
            if c.id in (d.get("exclude") or []) or c.name in (d.get("exclude") or []):
                why_not = "Excluida en la configuración del motor"
            elif c.is_virtual and not d.get("include_virtual"):
                why_not = "Virtual o VPN: el motor no la usa para salir (no es un enlace físico propio)"
            else:
                why_not = "Fuera de la lista «only» de la configuración"
        conns.append({
            "id": c.id, "name": c.name, "description": c.description, "kind": c.kind.value,
            "kind_label": _KIND_LABEL.get(c.kind.value, c.kind.value), "link": c.link.value,
            "bus": c.bus, "physical": c.physical, "media_connected": c.media_connected, "is_virtual": c.is_virtual,
            "ipv4": list(c.ipv4), "gateway": c.gateway, "route_metric": c.route_metric,
            "managed": c.id in managed, "not_managed_reason": why_not,
            "use": e.policies.use_of(c), "operator_preferred": e.routes.operator_choice == c.id,
            "available": e.routes.is_available(c.id) if c.id in managed else False,
            "health": {k: h.get(k) for k in ("state", "avg_latency_ms", "availability_pct", "last_error",
                                              "consecutive_fail", "consecutive_ok")},
            "verdict": verdict, "verdict_text": text,
            "system_egress": c.id == egress_id,
            "role": ("principal" if c.id == cont_ids[0] else "respaldo" if c.id == cont_ids[1] else None),
            "operations": sum(1 for l in leases if l.connection_id == c.id),
        })

    # --- operaciones y su enlace
    names = {c.id: c.name for c in found}
    stale_after = e.health.stale_after_s()

    def verified(cid):
        """E17b: enlace COMPROBADO = el motor sondeó con éxito esa interfaz (TCP por su IP) hace poco. Distinto de la
        ruta ESTIMADA (lo que diría la tabla de rutas de Windows), que no demuestra que el tráfico salga."""
        if not cid:
            return {"ok": False, "why": "sin interfaz a la que atribuirla"}
        h = snap.get(cid, {})
        last = h.get("last_probe")
        age = round(now - last, 1) if isinstance(last, (int, float)) else None
        if h.get("state") in (Health.HEALTHY.value, Health.DEGRADED.value) and h.get("consecutive_ok", 0) > 0                 and age is not None and age <= stale_after:
            return {"ok": True, "connection_id": cid, "name": names.get(cid), "age_s": age,
                    "how": f"sondeo TCP por su IP correcto hace {age:g} s"}
        if age is None:
            return {"ok": False, "why": "aún sin sondeos de esa interfaz"}
        if age > stale_after:
            return {"ok": False, "why": f"último sondeo hace {age:g} s: medición vieja"}
        return {"ok": False, "why": h.get("last_error") or "los sondeos por esa interfaz fallan"}

    sessions = []
    for s in e.sessions.all():
        v = e.sessions.view(s)
        declared = s.connection_id
        eff = declared or egress_id
        cont = v.get("continuity") or {}
        note = None
        if s.break_at is not None and s.back_at is not None:
            before = e.egress_at(s.break_at - 0.001)
            if not declared and before and egress_id and before != egress_id:
                note = (f"La red volvió por OTRA interfaz ({names.get(before, before)} → {names.get(egress_id, egress_id)}):"
                        " otra IP de salida; el servidor puede no reconocer la sesión anterior")
        sessions.append({
            "id": s.id, "label": s.label, "owner": s.owner_name, "state": s.state, "phase": v["phase"],
            "operation": s.operation, "requires_human": s.requires_human, "human_reason": s.human_reason,
            "declared_connection": declared,
            "link": {"connection_id": eff, "name": names.get(eff) if eff else None,
                     "how": "declarada por la sesión" if declared else "ruta predeterminada de Windows (medida)",
                     "chosen_by": "Windows (el motor no encamina el navegador)",
                     "estimated": {"connection_id": egress_id, "name": names.get(egress_id) if egress_id else None,
                                   "how": "tabla de rutas de Windows (estimación: no demuestra que el tráfico salga)"},
                     "verified": verified(eff),
                     "via": ("proxy de salida de Monitor (127.0.0.1) y, desde él, la ruta de Windows; el portal propio "
                             "es local" if s.owner_name.startswith("puesto-") else None)},
            "continuity": cont, "egress_note": note,
            "heartbeat_age_s": v["heartbeat"]["last_age_s"],
        })
    tasks = []
    for t in e.executor.all()[-30:]:
        tasks.append({"id": t.id, "name": t.name, "owner": t.owner, "state": t.state.value, "reason": t.reason,
                      "step": t.current_step, "total": len(t.steps), "connection_id": t.lease.connection_id,
                      "connection_name": names.get(t.lease.connection_id), "local_ip": t.lease.local_ip,
                      "switches": [x for x in t.lease.history if x.get("from")],
                      "active": t.state not in TERMINAL_TASK_STATES})
    task_leases = {t.lease.id for t in e.executor.all()}
    lease_rows = [{"id": l.id, "owner": l.owner, "purpose": l.purpose, "connection_id": l.connection_id,
                   "connection_name": names.get(l.connection_id), "local_ip": l.local_ip, "explicit": l.explicit,
                   "switches": [x for x in l.history if x.get("from")], "chosen_by": "Cauce (IP de origen enlazada)"}
                  for l in leases if l.id not in task_leases]

    return {
        "generated_at": now,
        "mode": e.mode,
        "simulated": e.mode != "real",
        "detection": {"provider": getattr(e.discovery, "name", "?"), "error": e.last_discovery_error,
                      "last": e.last_refresh, "last_age_s": (round(now - e.last_refresh["at"], 1)
                                                             if e.last_refresh.get("at") else None),
                      "periodic_s": d.get("refresh_s"),
                      "watcher": e.watcher.view() if e.watcher else {"available": False,
                                                                     "error": "solo en modo real" if e.mode != "real" else "no iniciado"}},
        "system_egress": egress,
        "connections": conns,
        "operations": {"sessions": sessions, "tasks": tasks, "leases": lease_rows,
                       "interrupted_tasks": e.journal.view()},
        "recovery": e.recovery.view(),
        "continuity": e.continuity.view(),
        "pending_reviews": e.sessions.pending() if hasattr(e.sessions, "pending") else [],
        "capabilities": capabilities(e.mode, e.rotation_enabled, e.watcher.view() if e.watcher else {})["capabilities"],
        "guarantees": [
            "No cambia la tabla de rutas, los adaptadores ni el cortafuegos de Windows.",
            "Nada se reenvía solo tras un corte: lo que quedó a medias pide revisión humana.",
            "Rotación apagada en modo real; un 429/403 detiene la operación sin cambiar de conexión.",
            "Las tareas del motor solo van a destinos de laboratorio permitidos (lab.allowed_hosts).",
        ],
    }


# ---------------------------------------------------------------------------------------------------- nodos remotos
REMOTE_FILE = "nodos_remotos.json"
REMOTE_STALE_S = 90.0


def remote_nodes_view(data_dir: str, now: float) -> dict[str, Any]:
    """E19 · Nodos remotos (ver el coordinador de la rama de nodos remotos). Este motor NO habla con los nodos ni importa
    su código: solo MUESTRA el estado que el coordinador deja en ``nodos_remotos.json`` de su carpeta de datos.
    Lista blanca de campos y comprobación de frescura: un estado viejo no se presenta como actual."""
    import json
    import os
    path = os.path.join(data_dir, REMOTE_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return {"configured": False, "nodes": [], "note": "Sin coordinador de nodos remotos publicando estado."}
    updated = doc.get("updated_at")
    age = round(now - updated, 1) if isinstance(updated, (int, float)) else None
    stale = age is None or age > REMOTE_STALE_S
    nodes = []
    for n in (doc.get("nodes") or [])[:20]:
        if not isinstance(n, dict):
            continue
        state = str(n.get("state") or "desconocido")[:20]
        nodes.append({
            "id": str(n.get("id") or "")[:40], "hostname": str(n.get("hostname") or "")[:60] or None,
            "address": str(n.get("address") or "")[:60],
            "state": "sin_actualizar" if stale else state, "last_state": state,
            "rtt_ms": n.get("rtt_ms") if isinstance(n.get("rtt_ms"), (int, float)) else None,
            "version": str(n.get("version") or "")[:20] or None, "detail": str(n.get("detail") or "")[:160],
            "checked_at": n.get("checked_at") if isinstance(n.get("checked_at"), (int, float)) else None,
            "targets": [str(t)[:40] for t in (n.get("targets") or [])][:20],
            "cooling_down": {str(k)[:40]: v for k, v in (n.get("cooling_down") or {}).items()
                             if isinstance(v, (int, float))} if isinstance(n.get("cooling_down"), dict) else {},
            "interfaces": [{"name": str(i.get("name"))[:60], "kind": str(i.get("kind"))[:12],
                            "ips": [str(x)[:45] for x in (i.get("ips") or [])][:4], "gateway": i.get("gateway")}
                           for i in (n.get("interfaces") or []) if isinstance(i, dict)][:12],
            "egress_verified": bool(n.get("egress_verified")),
            "egress_note": str(n.get("egress_note") or "")[:200],
            "recent": [{k: r.get(k) for k in ("target", "kind", "outcome", "http_status", "total_ms", "local_ip",
                                               "interface", "seq", "ts") if k in r}
                       for r in (n.get("recent") or []) if isinstance(r, dict)][:8],
        })
    return {"configured": True, "updated_at": updated, "age_s": age, "stale": stale, "nodes": nodes,
            "note": ("Estado publicado por el coordinador; este motor no se conecta a los nodos." if not stale else
                     "El coordinador no ha actualizado el estado: no se da por vigente.")}
