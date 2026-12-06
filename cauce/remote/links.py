"""E27 · Conexiones físicas de un nodo remoto: medición, estado y continuidad principal/respaldo.

Un nodo puede declarar en SU configuración local varias conexiones (``links``): Ethernet, Wi-Fi, teléfono USB...
Cada una se identifica por el adaptador que la sostiene (nombre exacto, MAC o tipo) y se mide en SEGUNDO PLANO
enlazando el socket a la IP local de ese adaptador (``bind``) y abriendo una consulta a un destino de la lista
blanca del propio nodo (``probe``). Nada de esto toca rutas, adaptadores ni el cortafuegos del equipo.

Qué se distingue (y nunca se mezcla):
- ``sin_enlace``: el adaptador no está o no tiene IP (disponibilidad del ADAPTADOR).
- ``sin_internet``: el adaptador tiene IP, pero la consulta enlazada a ella falló ``fail_after`` veces seguidas
  (CONECTIVIDAD efectiva hasta el servicio propio).
- ``degradado``: algún fallo reciente sin llegar a confirmar la pérdida.
- ``recuperando``: tras una pérdida, aún no lleva ``recover_after`` mediciones correctas seguidas.
- ``disponible``: mediciones correctas.
- ``restringido``: el servicio de medición respondió 403/429. NO es un fallo de la conexión y no provoca
  conmutación: se deja de medir contra ese servicio durante la pausa.
- ``desconocido``: todavía sin medición. ``caducada``: la última medición es más vieja que ``max_age_s``.

Continuidad (opcional, ``continuity.enabled``): la conexión ACTIVA es la principal; pasa al respaldo solo cuando la
principal está CONFIRMADA sin internet o sin enlace y el respaldo está disponible; vuelve a la principal cuando
lleva ``hold_s`` segundos disponible. Cada cambio queda en ``links-events.jsonl`` y en la auditoría del nodo.

Que la consulta haya salido de verdad por un adaptador se comprueba en cada resultado (IP local del socket =
IP del adaptador pedido). La salida PÚBLICA solo se da por verificada si un servidor propio informa la IP que vio.
"""
from __future__ import annotations

import collections
import json
import os
import threading
import time
from typing import Any, Callable, Optional

ROLES = ("principal", "respaldo", "observacion")
LINK_STATES = ("disponible", "degradado", "recuperando", "sin_internet", "sin_enlace", "restringido",
               "desconocido", "caducada")
USABLE = ("disponible", "degradado", "recuperando")   # se puede intentar una consulta por ella
DOWN = ("sin_internet", "sin_enlace")
WINDOW = 20
EVENTS_KEEP = 2000

ProbeFn = Callable[[str, str], dict[str, Any]]            # (destino de la lista blanca, ip local) -> resultado
SnapFn = Callable[[], dict[str, Any]]                     # snapshot de la caché de adaptadores


# E29: resultados que NO demuestran pérdida de internet: el servicio limitó o rechazó la firma, o falta la credencial local.
NO_ES_CAIDA = ("blocked_by_target", "rejected_by_service", "credential_missing", "credential_unreadable")
CREDENCIAL_LOCAL = ("credential_missing", "credential_unreadable")


class LinkError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def resolve(spec: dict[str, Any], interfaces: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Adaptador que sostiene la conexión declarada. Prioridad: MAC, nombre exacto, tipo (solo si hay UNO de ese tipo:
    con dos adaptadores Wi-Fi no se adivina cuál es)."""
    m = spec.get("match") or {}
    cands = [i for i in interfaces if i.get("ips")]
    if m.get("mac"):
        mac = str(m["mac"]).lower().replace("-", ":")
        for i in interfaces:
            if str(i.get("mac") or "").lower().replace("-", ":") == mac:
                return i
        return None
    if m.get("name"):
        for i in interfaces:
            if i.get("name") == m["name"]:
                return i
        return None
    if m.get("kind"):
        same = [i for i in cands if i.get("kind") == m["kind"]]
        return same[0] if len(same) == 1 else None
    return None


class _LinkState:
    def __init__(self, spec: dict[str, Any]):
        self.spec = spec
        self.state = "desconocido"
        self.fails = 0
        self.oks = 0
        self.window: collections.deque = collections.deque(maxlen=WINDOW)    # (ts, ok, ms)
        self.measured_at: Optional[float] = None
        self.since: Optional[float] = None
        self.down_since: Optional[float] = None
        self.ok_since: Optional[float] = None
        self.last_ms: Optional[float] = None
        self.last_outcome: Optional[str] = None
        self.adapter: Optional[dict[str, Any]] = None
        self.local_ip: Optional[str] = None
        self.verified: Optional[bool] = None       # la medición salió por la IP pedida
        self.restricted_until = 0.0
        self.egress: Optional[dict[str, Any]] = None

    def dump(self) -> dict[str, Any]:
        return {"state": self.state, "fails": self.fails, "oks": self.oks, "since": self.since,
                "down_since": self.down_since, "measured_at": self.measured_at,
                "window": list(self.window), "restricted_until": self.restricted_until}

    def load(self, d: dict[str, Any]) -> None:
        # Tras un reinicio NO se da por buena la medición anterior: el estado vuelve a «desconocido» hasta medir,
        # pero se conservan la ventana (para pérdidas y disponibilidad) y si estaba caída (down_since).
        self.window.extend(tuple(x) for x in (d.get("window") or [])[-WINDOW:] if isinstance(x, list) and len(x) == 3)
        self.down_since = d.get("down_since") if isinstance(d.get("down_since"), (int, float)) else None
        self.restricted_until = float(d.get("restricted_until") or 0.0)
        if d.get("state") in DOWN:
            self.fails = int(d.get("fails") or 0)


class LinkManager:
    def __init__(self, specs: list[dict[str, Any]], continuity: dict[str, Any], snapshot: SnapFn, probe: ProbeFn,
                 data_dir: str, audit=None, clock: Callable[[], float] = time.time, node_id: str = ""):
        self.specs = {s["id"]: s for s in specs}
        self.order = [s["id"] for s in specs]
        self.cont = dict(continuity)
        self._snapshot, self._probe, self.audit, self.clock, self.node_id = snapshot, probe, audit, clock, node_id
        self._lock = threading.RLock()
        self.links = {i: _LinkState(s) for i, s in self.specs.items()}
        self.principal = next((i for i, s in self.specs.items() if s["role"] == "principal"), None)
        self.respaldo = next((i for i, s in self.specs.items() if s["role"] == "respaldo"), None)
        self.active: Optional[str] = self.principal
        self.switches = 0
        self._state_path = os.path.join(data_dir, "links-state.json")
        self._events_path = os.path.join(data_dir, "links-events.jsonl")
        self.events: collections.deque = collections.deque(maxlen=50)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.measurements = 0
        self.measure_errors = 0
        self.last_measure_error: Optional[str] = None
        self._restore()

    # ------------------------------------------------------------------ persistencia
    def _restore(self) -> None:
        try:
            with open(self._state_path, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return
        if not isinstance(d, dict):
            return
        for lid, ld in (d.get("links") or {}).items():
            if lid in self.links and isinstance(ld, dict):
                self.links[lid].load(ld)
        if d.get("active") in self.links:
            self.active = d["active"]
        self.switches = int(d.get("switches") or 0)
        self._event("reinicio", f"Agente reiniciado: conexión activa recuperada = {self.active}", link=self.active)

    def _save(self) -> None:
        doc = {"active": self.active, "switches": self.switches, "saved_at": round(self.clock(), 3),
               "links": {i: s.dump() for i, s in self.links.items()}}
        tmp = self._state_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
            os.replace(tmp, self._state_path)
        except OSError:
            pass

    def _event(self, kind: str, text: str, **extra: Any) -> None:
        ev = {"ts": round(self.clock(), 3), "kind": kind, "text": text[:200], **extra}
        self.events.appendleft(ev)
        try:
            with open(self._events_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
            if os.path.getsize(self._events_path) > 1_000_000:
                with open(self._events_path, encoding="utf-8") as fh:
                    lines = fh.readlines()[-EVENTS_KEEP:]
                with open(self._events_path + ".tmp", "w", encoding="utf-8") as fh:
                    fh.writelines(lines)
                os.replace(self._events_path + ".tmp", self._events_path)
        except OSError:
            pass
        if self.audit is not None:
            self.audit.record(f"node.link.{kind}", text[:200], node_id=self.node_id, **extra)

    # ------------------------------------------------------------------ medición
    def _interfaces(self) -> tuple[list[dict[str, Any]], str]:
        snap = self._snapshot() or {}
        return list(snap.get("interfaces") or []), str(snap.get("state") or "pending")

    def measure_once(self) -> bool:
        """Mide TODAS las conexiones una vez (lo llama el hilo; las pruebas pueden llamarlo directamente). Devuelve False
        si no se pudo medir porque la detección de adaptadores aún no tiene resultado (agente recién arrancado)."""
        ifaces, ifstate = self._interfaces()
        if ifstate == "pending":
            return False
        for lid in self.order:
            ls = self.links[lid]
            now = self.clock()
            ad = resolve(ls.spec, ifaces)
            if ad is None or not ad.get("ips"):
                self._apply(lid, ok=False, ms=None, outcome="sin_enlace", adapter=None, local_ip=None, verified=None, now=now)
                continue
            ip = ad["ips"][0]
            if ls.restricted_until > now:
                with self._lock:
                    ls.adapter, ls.local_ip, ls.state = ad, ip, "restringido"
                continue
            try:
                r = self._probe(ls.spec["probe"], ip)
            except Exception as e:   # noqa: BLE001 - una medición nunca tumba el hilo
                r = {"ok": False, "outcome": type(e).__name__, "latency_ms": {}, "link": {}}
            got = (r.get("link") or {}).get("local_ip")
            if r.get("outcome") in NO_ES_CAIDA:
                local = r.get("outcome") in CREDENCIAL_LOCAL
                with self._lock:
                    ls.restricted_until = now + (60.0 if local else float(self.cont.get("restriction_pause_s", 900.0)))
                    ls.adapter, ls.local_ip, ls.state, ls.measured_at = ad, ip, "restringido", now
                    ls.last_outcome = r.get("outcome")
                self._event("restriccion", f"{lid}: " + (
                    "la credencial de salud no está disponible en este equipo; no se midió. " if local else
                    "el servicio de medición rechazó o limitó la petición (401/403/429); se deja de medir contra él durante "
                    "la pausa. ") + "No es un fallo de la conexión ni provoca conmutación.", link=lid, outcome=r.get("outcome"))
                continue
            ok = bool(r.get("ok")) and got == ip
            self._apply(lid, ok=ok, ms=(r.get("latency_ms") or {}).get("total"),
                        outcome=("ruta_distinta" if r.get("ok") and got != ip else r.get("outcome")),
                        adapter=ad, local_ip=ip, verified=(got == ip) if got else None, now=now)
        self.measurements += 1
        self._decide()
        with self._lock:
            self._save()
        return True

    def _apply(self, lid: str, ok: bool, ms: Optional[float], outcome: Optional[str], adapter, local_ip, verified,
               now: float) -> None:
        fail_after = int(self.cont.get("fail_after", 3))
        recover_after = int(self.cont.get("recover_after", 3))
        with self._lock:
            ls = self.links[lid]
            old = ls.state
            ls.measured_at, ls.adapter, ls.local_ip, ls.verified, ls.last_outcome = now, adapter, local_ip, verified, outcome
            ls.window.append((round(now, 3), 1 if ok else 0, ms))
            if ok:
                ls.oks, ls.fails, ls.last_ms = ls.oks + 1, 0, ms
                if old in DOWN or old == "recuperando" or (old == "desconocido" and ls.down_since):
                    new = "disponible" if ls.oks >= recover_after else "recuperando"
                else:
                    new = "degradado" if [x[1] for x in ls.window].count(0) >= 2 and ls.oks < recover_after else "disponible"
                if new == "disponible" and ls.ok_since is None:
                    ls.ok_since = now
            else:
                ls.fails, ls.oks, ls.ok_since = ls.fails + 1, 0, None
                if outcome == "sin_enlace":
                    new = "sin_enlace"
                elif ls.fails >= fail_after or old in DOWN:
                    new = "sin_internet"
                else:
                    new = "degradado"
            if new != old:
                ls.since = now
                if new in DOWN and old not in DOWN:
                    ls.down_since = now
                    self._event("perdida", f"{lid}: {new} ({outcome}) tras {ls.fails} medición(es) fallida(s)",
                                link=lid, state=new, outcome=outcome)
                elif new == "disponible" and (old in DOWN or old == "recuperando"):
                    fuera = round(now - ls.down_since, 1) if ls.down_since else None
                    ls.down_since = None
                    self._event("recuperacion", f"{lid}: recuperada tras {ls.oks} mediciones correctas"
                                + (f" ({fuera:g} s fuera)" if fuera is not None else ""), link=lid, down_s=fuera)
            ls.state = new

    def _usable(self, lid: Optional[str]) -> bool:
        return bool(lid) and self.links[lid].state in USABLE and bool(self.links[lid].local_ip)

    def _decide(self) -> None:
        """Conmutación principal ↔ respaldo, solo con la continuidad activada y SOLO ante pérdida confirmada."""
        if not self.cont.get("enabled") or not self.principal:
            return
        now = self.clock()
        with self._lock:
            p, r = self.principal, self.respaldo
            if self.active == p and self.links[p].state in DOWN and r and self._usable(r):
                self.active, self.switches = r, self.switches + 1
                self._event("conmutacion", f"Conexión activa {p} → {r}: la principal está {self.links[p].state}",
                            de=p, a=r)
            elif self.active != p and self.links[p].state == "disponible" and self.links[p].ok_since and \
                    now - self.links[p].ok_since >= float(self.cont.get("hold_s", 30.0)):
                prev = self.active
                self.active, self.switches = p, self.switches + 1
                self._event("vuelta", f"Conexión activa {prev} → {p}: la principal lleva "
                                      f"{now - self.links[p].ok_since:.0f} s disponible", de=prev, a=p)
            elif self.active and self.active != p and not self._usable(self.active) and self._usable(p):
                prev = self.active
                self.active = p
                self._event("vuelta", f"El respaldo {prev} cayó y la principal está disponible: se vuelve a {p}",
                            de=prev, a=p)

    def confirm_down(self, lid: str) -> bool:
        """Mide AHORA una conexión (tras el fallo de una consulta). True si queda confirmada sin internet o sin enlace.
        Un fallo suelto no basta: se fuerza el umbral solo si la medición inmediata también falla."""
        ifaces, _ = self._interfaces()
        ls = self.links[lid]
        ad = resolve(ls.spec, ifaces)
        now = self.clock()
        if ad is None or not ad.get("ips"):
            with self._lock:
                ls.fails = max(ls.fails, int(self.cont.get("fail_after", 3)) - 1)
            self._apply(lid, ok=False, ms=None, outcome="sin_enlace", adapter=None, local_ip=None, verified=None, now=now)
        else:
            try:
                r = self._probe(ls.spec["probe"], ad["ips"][0])
            except Exception as e:   # noqa: BLE001
                r = {"ok": False, "outcome": type(e).__name__}
            if r.get("ok"):
                self._apply(lid, ok=True, ms=(r.get("latency_ms") or {}).get("total"), outcome="ok", adapter=ad,
                            local_ip=ad["ips"][0], verified=True, now=now)
                return False
            if r.get("outcome") in NO_ES_CAIDA:
                return False                           # restricción o credencial: nunca se trata como caída
            with self._lock:
                ls.fails = max(ls.fails, int(self.cont.get("fail_after", 3)) - 1)
            self._apply(lid, ok=False, ms=None, outcome=r.get("outcome"), adapter=ad, local_ip=ad["ips"][0],
                        verified=None, now=now)
        self._decide()
        with self._lock:
            self._save()
            return self.links[lid].state in DOWN

    # ------------------------------------------------------------------ elección para una consulta
    def select(self, requested: Optional[str], allowed: Optional[list[str]]) -> tuple[str, str]:
        """(id de conexión, IP local) para una consulta. ``requested``: None/«auto» = la activa; o un id concreto."""
        with self._lock:
            if requested in (None, "auto"):
                lid = self.active or self.principal or self.order[0]
            else:
                if requested not in self.links:
                    raise LinkError(404, "unknown_link", "Conexión no declarada en este nodo")
                lid = requested
            if allowed is not None and lid not in allowed:
                raise LinkError(403, "link_not_allowed", f"El destino no está autorizado por la conexión {lid}")
            ls = self.links[lid]
            if not ls.local_ip or ls.state == "sin_enlace":
                raise LinkError(503, "link_unavailable", f"La conexión {lid} no tiene adaptador ni IP en la última medición")
            return lid, ls.local_ip

    def backup_for(self, lid: str, allowed: Optional[list[str]]) -> Optional[tuple[str, str]]:
        with self._lock:
            cand = self.respaldo if lid == self.principal else (self.principal if lid == self.respaldo else None)
            if not cand or not self.cont.get("enabled") or not self._usable(cand):
                return None
            if allowed is not None and cand not in allowed:
                return None
            return cand, self.links[cand].local_ip

    def note_job_link(self, lid: str, local_ip: Optional[str]) -> dict[str, Any]:
        """Evidencia de la conexión de una consulta: pedida, IP enlazada, adaptador y si salió de verdad por ella."""
        with self._lock:
            ls = self.links[lid]
            ad = ls.adapter or {}
            return {"link_id": lid, "role": ls.spec["role"], "provider": ls.spec.get("provider"),
                    "bound_ip": ls.local_ip, "adapter": ad.get("name"), "adapter_kind": ad.get("kind"),
                    "socket_matches_link": bool(local_ip) and local_ip == ls.local_ip}

    # ------------------------------------------------------------------ vista
    def snapshot(self) -> dict[str, Any]:
        now = self.clock()
        max_age = float(self.cont.get("max_age_s", 120.0))
        out = []
        with self._lock:
            gws: dict[str, list[str]] = {}
            for lid, ls in self.links.items():
                gw = (ls.adapter or {}).get("gateway")
                if gw:
                    gws.setdefault(gw, []).append(lid)
            for lid in self.order:
                ls = self.links[lid]
                age = round(now - ls.measured_at, 1) if ls.measured_at else None
                st = ls.state
                if age is not None and age > max_age and st != "restringido":
                    st = "caducada"
                w = [x for x in ls.window]
                lats = [x[2] for x in w if x[1] and isinstance(x[2], (int, float))]
                ad = ls.adapter or {}
                gw = ad.get("gateway")
                out.append({
                    "id": lid, "name": ls.spec.get("name") or lid, "role": ls.spec["role"],
                    "provider": ls.spec.get("provider") or "sin_declarar",
                    "adapter": ad.get("name"), "kind": ad.get("kind") or (ls.spec.get("match") or {}).get("kind"),
                    "local_ip": ls.local_ip, "gateway": gw,
                    "shares_gateway_with": sorted(x for x in gws.get(gw, []) if x != lid) if gw else [],
                    "state": st, "since": ls.since, "measured_at": ls.measured_at, "age_s": age,
                    "latency_ms": ls.last_ms,
                    "latency_avg_ms": round(sum(lats) / len(lats), 1) if lats else None,
                    "samples": len(w), "loss_pct": round(100.0 * [x[1] for x in w].count(0) / len(w), 1) if w else None,
                    "availability_pct": round(100.0 * sum(x[1] for x in w) / len(w), 1) if w else None,
                    "consecutive_failures": ls.fails, "down_since": ls.down_since,
                    "last_outcome": ls.last_outcome, "socket_verified": ls.verified,
                    "active": lid == self.active,
                    "restricted_for_s": round(ls.restricted_until - now, 1) if ls.restricted_until > now else None,
                })
        return {"continuity": {"enabled": bool(self.cont.get("enabled")), "active": self.active,
                               "principal": self.principal, "respaldo": self.respaldo, "switches": self.switches,
                               "fail_after": int(self.cont.get("fail_after", 3)),
                               "recover_after": int(self.cont.get("recover_after", 3)),
                               "hold_s": float(self.cont.get("hold_s", 30.0))},
                "links": out, "events": list(self.events)[:10], "measurements": self.measurements, "measure_errors": self.measure_errors, "thread_alive": bool(self._thread and self._thread.is_alive()), "last_measure_error": self.last_measure_error,
                "probe_interval_s": float(self.cont.get("probe_interval_s", 30.0))}

    # ------------------------------------------------------------------ hilo
    def start(self) -> None:
        def loop() -> None:
            iv = float(self.cont.get("probe_interval_s", 30.0))
            while not self._stop.is_set():
                measured = True
                try:
                    measured = self.measure_once()
                except Exception as e:   # noqa: BLE001 - el hilo de medición no se cae nunca, pero el fallo se anota
                    self.measure_errors += 1
                    self.last_measure_error = f"{type(e).__name__}: {str(e)[:160]}"
                    if self.measure_errors in (1, 10, 100):
                        self._event("error_medicion", "La medición de conexiones falló: " + self.last_measure_error)
                # Recién arrancado, sin adaptadores detectados aún: se reintenta enseguida en vez de esperar todo el
                # intervalo. Si no, tras cada reinicio el nodo rechazaría consultas («link_unavailable») hasta 30 s.
                self._stop.wait(iv if measured else min(0.5, iv))
        self._thread = threading.Thread(target=loop, name="cauce-node-links", daemon=True)
        self._thread.start()

    def stop(self) -> bool:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
            return not self._thread.is_alive()
        return True
