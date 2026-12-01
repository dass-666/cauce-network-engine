"""E17 · Recuperación segura ante pérdida de conectividad.

Dos piezas, las dos guardadas en disco (sobreviven a un reinicio del motor):

1. ``RecoveryCoordinator``: fase de la red para las operaciones y registro de INCIDENTES.

   Fases:
     sin_mediciones  el motor aún no tiene mediciones: no se abre ningún incidente
     estable         hay conexión sana y todas las conexiones en uso están sanas
     conmutada       una conexión EN USO (con operaciones, declarada por una sesión o salida de Windows) cayó y hay otra
     sin_conexion    ninguna conexión sana
     estabilizando   la red volvió, pero se espera ``stabilize_s`` seguidos sin caídas antes de darla por estable
                     (evita reanudar envíos en una red que va y viene)

   Mientras la fase no es ``estable``, el motor NO arranca tareas nuevas con pasos no idempotentes (sin clave de
   idempotencia): 409 ``network_recovering``. Nada se reenvía solo: lo que estaba a medias queda anotado en el
   incidente y, si su resultado es desconocido, pide revisión humana (las sesiones ya lo hacían; aquí queda junto).

   Un incidente guarda: cuándo empezó y terminó, qué conexiones se perdieron, cuántas veces fue y volvió la red y
   cada operación afectada con lo que se hizo con ella. Un incidente abierto cuando el motor se cierra se cierra al
   volver con «motor reiniciado durante el incidente»: nunca desaparece.

2. ``TaskJournal``: diario de las tareas del motor. Antes las tareas solo vivían en memoria (LIMITACIONES §8): un
   reinicio a mitad de una tarea la borraba sin rastro. Ahora, al arrancar, toda tarea que no había terminado aparece
   como «interrumpida por reinicio». NUNCA se relanza sola. Si el paso en curso no era idempotente, queda en revisión
   («resultado desconocido, no se repite»); si lo era, se indica que puede relanzarse a mano.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from typing import Any, Callable, Optional

from .audit import AuditLog

PHASES = ("sin_mediciones", "estable", "conmutada", "sin_conexion", "estabilizando")
DEFAULT_STABILIZE_S = 20.0
MAX_INCIDENTS = 50
MAX_OPS_PER_INCIDENT = 100

ACTION_SESSION_UNKNOWN = "Resultado desconocido: revisión humana. Cauce NO lo reenvía."
ACTION_SESSION_IDLE = "Sin envío en curso en ese momento: no hay nada que reenviar."
ACTION_TASK = ("Tarea del motor: un paso no idempotente sin respuesta queda en revisión y nunca se repite; "
               "los pasos idempotentes se reintentan por otra conexión permitida si la hay.")
ACTION_LEASE = "Ruta de la operación: pasa a otra conexión permitida si existe; si no, espera sin enviar."


def _atomic_write(path: str, doc: Any) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _load(path: Optional[str]) -> Optional[dict]:
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


class RecoveryCoordinator:
    def __init__(self, audit: AuditLog, path: Optional[str], stabilize_s: float = DEFAULT_STABILIZE_S,
                 clock: Callable[[], float] = time.time):
        self.audit = audit
        self.path = path
        self.stabilize_s = max(5.0, float(stabilize_s))
        self.clock = clock
        self._lock = threading.RLock()
        self.phase = "sin_mediciones"
        self.phase_since = clock()
        self._stable_since: Optional[float] = None
        self._prev_available: set[str] = set()
        self._stable_available: set[str] = set()     # conexiones sanas la última vez que la red estaba estable
        self._names: dict[str, str] = {}
        self._recent_drops: dict[str, float] = {}      # conexiones que dejaron de funcionar hace poco (se cuentan
                                                       # en el incidente aunque cayeran justo antes de abrirlo)
        self.incidents: list[dict] = []
        self.current: Optional[dict] = None
        self.load_problem: Optional[str] = None
        doc = _load(path)
        if path and os.path.exists(path) and doc is None:
            self.load_problem = "el registro de incidentes no se pudo leer; se empieza uno nuevo (el dañado se conserva)"
            try:
                os.replace(path, path + f".danado-{int(clock())}")
            except OSError:
                pass
        if doc:
            for inc in doc.get("incidents") or []:
                if isinstance(inc, dict) and inc.get("id"):
                    self.incidents.append(inc)
            now = clock()
            for inc in self.incidents:
                if inc.get("closed_at") is None:
                    inc["closed_at"] = now
                    inc["outcome"] = "motor_reiniciado"
                    inc["outcome_text"] = ("El motor se cerró durante el incidente. Las operaciones que estaban a medias "
                                           "conservan su marca de revisión; nada se reenvió.")
                    self.audit.record("recovery.incident_closed_by_restart",
                                      f"Incidente {inc['id']} cerrado al reiniciar (desenlace de sus operaciones: revisar)",
                                      incident_id=inc["id"])
            self._save()

    # ------------------------------------------------------------------ estado
    def allows_unsafe(self) -> bool:
        """¿Se puede empezar ahora una operación NO idempotente? Solo con la red estable (o aún sin medir)."""
        with self._lock:
            return self.phase in ("estable", "sin_mediciones")

    def update(self, measured: bool, available: set[str], in_use: set[str], names: dict[str, str],
               operations: Callable[[], list[dict]]) -> str:
        now = self.clock()
        with self._lock:
            old = self.phase
            lost_in_use = sorted(in_use - available)
            self._names.update(names)
            names = self._names
            for cid in self._prev_available - available:
                self._recent_drops[cid] = now
            self._recent_drops = {c: t for c, t in self._recent_drops.items() if now - t <= 120 and c not in available}
            dropped = sorted(set(self._recent_drops) | (self._stable_available - available) | set(lost_in_use))
            self._prev_available = set(available)
            if not measured:
                new = "sin_mediciones" if self.current is None else old
            elif not available:
                new = "sin_conexion"
            elif lost_in_use:
                new = "conmutada"
            elif self.current is not None:
                new = "estabilizando"
            else:
                new = "estable"
            if measured and new in ("sin_conexion", "conmutada"):
                self._stable_since = None
                if self.current is None:
                    self._open(now, new, dropped, names)
                else:
                    if old == "estabilizando":
                        self.current["flaps"] = int(self.current.get("flaps", 0)) + 1
                    for cid in dropped:
                        if cid not in [x["id"] for x in self.current["lost"]]:
                            self.current["lost"].append({"id": cid, "name": names.get(cid, cid)})
            if new == "estabilizando":
                if self._stable_since is None:
                    self._stable_since = now
                    if self.current is not None and self.current.get("back_at") is None:
                        self.current["back_at"] = now
                elif now - self._stable_since >= self.stabilize_s:
                    self._close(now)
                    new = "estable"
            if self.current is not None:
                self._merge_ops(operations())
            if new == "estable":
                self._stable_available = set(available)
            if new != old:
                self.phase, self.phase_since = new, now
                self.audit.record("recovery.phase", f"Red para las operaciones: {old} -> {new}", old=old, new=new)
            if self.current is not None or new != old:
                self._save()
            return self.phase

    def _open(self, now: float, cause: str, lost: list[str], names: dict[str, str]) -> None:
        self.current = {"id": "in_" + secrets.token_hex(5), "opened_at": now, "cause": cause,
                        "lost": [{"id": c, "name": names.get(c, c)} for c in lost], "back_at": None,
                        "closed_at": None, "flaps": 0, "operations": [], "outcome": None}
        self.incidents.insert(0, self.current)
        del self.incidents[MAX_INCIDENTS:]
        self.audit.record("recovery.incident_opened",
                          f"Incidente de red: {'sin ninguna conexión' if cause == 'sin_conexion' else 'cayó una conexión en uso'}",
                          incident_id=self.current["id"], cause=cause, lost=lost)

    def _close(self, now: float) -> None:
        inc = self.current
        self.current = None
        self._stable_since = None
        if inc is None:
            return
        inc["closed_at"] = now
        review = [o for o in inc["operations"] if o.get("requires_human")]
        inc["outcome"] = "recuperada_con_revision" if review else "recuperada"
        inc["outcome_text"] = (f"Red estable de nuevo tras {self.stabilize_s:g} s sin caídas. "
                               + (f"{len(review)} operación(es) esperan revisión humana; ninguna se reenvió."
                                  if review else "Ninguna operación quedó con resultado desconocido."))
        self.audit.record("recovery.incident_closed", f"Incidente {inc['id']} cerrado: {inc['outcome']}",
                          incident_id=inc["id"], outcome=inc["outcome"], duration_s=round(now - inc["opened_at"], 1),
                          flaps=inc.get("flaps", 0), operations=len(inc["operations"]), review=len(review))

    def _merge_ops(self, ops: list[dict]) -> None:
        inc = self.current
        by_key = {(o["type"], o["id"]): o for o in inc["operations"]}
        for op in ops:
            k = (op["type"], op["id"])
            prev = by_key.get(k)
            if prev is None:
                if len(inc["operations"]) >= MAX_OPS_PER_INCIDENT:
                    continue
                prev = {"type": op["type"], "id": op["id"], "label": op.get("label"), "first_seen": self.clock(),
                        "in_progress_during_incident": False, "requires_human": False}
                inc["operations"].append(prev)
                by_key[k] = prev
            prev["connection_id"] = prev.get("connection_id") or op.get("connection_id")   # el enlace de ANTES del corte
            prev["in_progress_during_incident"] = prev["in_progress_during_incident"] or bool(op.get("in_progress"))
            prev["requires_human"] = prev["requires_human"] or bool(op.get("requires_human"))
            if op["type"] == "session":
                prev["action"] = (ACTION_SESSION_UNKNOWN if prev["in_progress_during_incident"] or prev["requires_human"]
                                  else ACTION_SESSION_IDLE)
            elif op["type"] == "task":
                prev["action"] = ACTION_TASK
                prev["state"] = op.get("state")
            else:
                prev["action"] = ACTION_LEASE

    def _save(self) -> None:
        if not self.path:
            return
        try:
            _atomic_write(self.path, {"version": 1, "incidents": self.incidents})
        except OSError as e:
            self.audit.record("recovery.save_failed", f"No se pudo guardar el registro de incidentes: {type(e).__name__}")

    def view(self) -> dict[str, Any]:
        now = self.clock()
        with self._lock:
            wait = None
            if self.phase == "estabilizando" and self._stable_since is not None:
                wait = round(max(0.0, self.stabilize_s - (now - self._stable_since)), 1)
            return {"phase": self.phase, "phase_since_s": round(now - self.phase_since, 1),
                    "stabilize_s": self.stabilize_s, "stable_in_s": wait,
                    "unsafe_operations_allowed": self.phase in ("estable", "sin_mediciones"),
                    "current": json.loads(json.dumps(self.current)) if self.current else None,
                    "recent": [json.loads(json.dumps(i)) for i in self.incidents[:10]],
                    "load_problem": self.load_problem}


class TaskJournal:
    """Diario de tareas: lo justo para saber, tras un reinicio, qué quedó a medias. Sin cuerpos ni cabeceras."""

    def __init__(self, path: Optional[str], audit: AuditLog, clock: Callable[[], float] = time.time):
        self.path, self.audit, self.clock = path, audit, clock
        self._lock = threading.RLock()
        self.entries: dict[str, dict] = {}
        self.interrupted: list[dict] = []
        doc = _load(path)
        if doc:
            for e in doc.get("interrupted") or []:
                if isinstance(e, dict) and e.get("id"):
                    self.interrupted.append(e)
            for e in (doc.get("tasks") or {}).values():
                if not isinstance(e, dict) or not e.get("id"):
                    continue
                if e.get("terminal"):
                    continue
                total, cur = int(e.get("total_steps") or 0), int(e.get("current_step") or 0)
                steps = e.get("steps") or []
                pending = steps[cur] if 0 <= cur < len(steps) else None
                unsafe = bool(pending and not pending.get("safe_to_retry"))
                item = {**e, "interrupted_at": clock(), "resolved": False,
                        "requires_review": unsafe,
                        "advice": (f"El paso {cur + 1} de {total} ({pending.get('method')}) no es idempotente y su "
                                   "resultado es desconocido: revísalo en el destino. NO se repite."
                                   if unsafe else
                                   f"Se detuvo en el paso {cur + 1} de {total}; los pasos pendientes son seguros de "
                                   "repetir. No se relanza sola: relánzala a mano si hace falta.")}
                self.interrupted.insert(0, item)
                self.audit.record("task.interrupted_by_restart",
                                  f"Tarea '{e.get('name')}' interrumpida por reinicio del motor"
                                  + (" (requiere revisión)" if unsafe else ""),
                                  task_id=e["id"], requires_review=unsafe, completed_steps=cur)
            del self.interrupted[MAX_INCIDENTS:]
            self._save()

    def snapshot(self, tasks: list) -> None:
        from .models import TERMINAL_TASK_STATES
        with self._lock:
            for t in tasks:
                self.entries[t.id] = {
                    "id": t.id, "name": t.name, "owner": t.owner, "state": t.state.value,
                    "terminal": t.state in TERMINAL_TASK_STATES, "current_step": t.current_step,
                    "total_steps": len(t.steps), "connection_id": t.lease.connection_id, "created": t.created,
                    "steps": [{"method": s.method, "safe_to_retry": s.safe_to_retry} for s in t.steps[:1000]],
                }
            # solo se guardan las no terminadas + las 50 últimas terminadas
            done = sorted((e for e in self.entries.values() if e["terminal"]), key=lambda e: -e["created"])[50:]
            for e in done:
                self.entries.pop(e["id"], None)
            self._save()

    def resolve(self, task_id: str, actor: str) -> dict:
        with self._lock:
            for e in self.interrupted:
                if e["id"] == task_id:
                    if not e.get("resolved"):
                        e["resolved"], e["resolved_by"], e["resolved_at"] = True, actor[:40], self.clock()
                        self._save()
                        self.audit.record("task.interrupted_reviewed", f"Tarea interrumpida '{e.get('name')}' revisada",
                                          task_id=task_id, actor=actor[:40])
                    return dict(e)
        raise KeyError(task_id)

    def _save(self) -> None:
        if not self.path:
            return
        try:
            with self._lock:
                _atomic_write(self.path, {"version": 1, "tasks": self.entries, "interrupted": self.interrupted})
        except OSError as e:
            self.audit.record("task.journal_write_failed", f"No se pudo guardar el diario de tareas: {type(e).__name__}")

    def view(self) -> list[dict]:
        with self._lock:
            return [{k: v for k, v in e.items() if k != "steps"} for e in self.interrupted]
