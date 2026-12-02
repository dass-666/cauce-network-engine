"""E20 · PUBLICADOR de nodos remotos para «Conexiones» de E14. Reutiliza el coordinador de la rama de nodos remotos.

Cada ~2 s: late (estado + pid), atiende las órdenes que dejó la pantalla (registrar, retirar, nombrar, activar o pausar
consultas) y, según toca, comprueba cada nodo (cada CHECK_S) y lanza las consultas autorizadas de los nodos con consultas
activas. Publica nodos_remotos.json en la carpeta de datos de Network Engine de E14 (sin credenciales).

Reglas (las del coordinador y del nodo; aquí no se relajan):
- Solo se ejecutan los destinos de la lista blanca del PROPIO nodo, con el coordinador (``run``). Sin proxy ni destino libre.
- Un rechazo del servicio (``blocked_by_target``), un límite del nodo o un cortafuegos de destino PAUSA las consultas de
  ESE nodo con el motivo; nunca se pasa a otro nodo ni se reintenta para superarlo. Se reanudan solo a mano.
- Un nodo que se desconecta: se anota el evento, no se consulta; al volver se anota la recuperación y las consultas
  siguen con su ritmo normal (sin ponerse al día: nada se repite). Cada consulta lleva un identificador por hueco de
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
VERSION = "1"
CHECK_S = 30.0
TICK_S = 2.0
QUERY_MIN_S, QUERY_DEFAULT_S = 60.0, 120.0
CONFIG_FILE = "nodos_remotos_config.json"
RESTRICTION_CODES = {"target_cooling_down", "rate_limited", "too_many_requests", "node_busy"}


# Constantes COMUNES con cauce/nodos_remotos.py (la prueba tests/test_e20_nodos_remotos.py comprueba que coinciden). No se
# importa ese módulo: este proceso usa el paquete «cauce» del coordinador (otra copia de Network Engine) y los dos
# paquetes no pueden convivir en el mismo intérprete.
STATUS_FILE = "nodos_remotos.json"
ORDERS_DIR = "nodos_ordenes"
PID_FILE = "nodos_remotos_publicador.pid"
ORDER_TTL_S = 600.0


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
        self._next_check = 0.0
        self.tick_at = clock()

    # ------------------------------------------------------------------------------------------ persistencia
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
        os.replace(tmp, path)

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
        else:
            self._done(oid, op, nid, False, "invalid_op", "Orden desconocida")

    def _secret(self, path: str) -> str:
        if self._read_secret:
            return self._read_secret(path)
        from cauce.secrets_store import read_secret
        return read_secret(path).strip()

    # ------------------------------------------------------------------------------------------ comprobación y consultas
    def _absorb(self, nid: str, chk: dict) -> None:
        old = (self.nodes.get(nid) or {}).get("state")
        new = chk["state"]
        node = {"state": new, "rtt_ms": chk.get("rtt_ms"), "detail": chk.get("detail") or "", "checked_at": chk.get("ts"),
                "version": chk.get("version"), "hostname": chk.get("hostname"), "targets": chk.get("targets") or [],
                "cooling_down": chk.get("cooling_down") or {}, "interfaces": chk.get("interfaces") or [],
                "egress_configured": chk.get("egress_check_configured"),
                "since": (self.nodes.get(nid) or {}).get("since") if old == new else self.clock()}
        if old is not None and old != new:
            if new == "online":
                self._event(nid, "recuperado", f"El nodo volvió ({old} → online, {chk.get('rtt_ms')} ms)")
            elif old == "online":
                self._event(nid, "desconexion", f"El nodo dejó de estar disponible ({new}): {str(chk.get('detail'))[:100]}")
            else:
                self._event(nid, "cambio", f"{old} → {new}")
        elif old is None and new != "online":
            self._event(nid, "desconexion", f"Sin respuesta al comprobar ({new})")
        self.nodes[nid] = node

    def check_all(self) -> None:
        for n in self.co.registry.list():
            nid = n["id"]
            try:
                self._absorb(nid, self.co.check(nid))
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
            if not c.get("queries") or node.get("state") != "online":
                continue                                          # pausadas, o el nodo no está: no se consulta
            if now < float(c.get("next_run") or 0):
                continue
            iv = max(QUERY_MIN_S, float(c.get("interval_s") or QUERY_DEFAULT_S))
            slot = int(now // iv)
            c["next_run"] = (slot + 1) * iv
            for target in node.get("targets") or []:
                try:
                    rec = self.co.run(nid, target, request_id=f"auto-{nid}-{target}-{slot}")
                    c["runs"] = int(c.get("runs") or 0) + 1
                    c["last_run_at"] = round(self.clock(), 3)
                except Exception as e:  # noqa: BLE001
                    code = getattr(e, "code", type(e).__name__)
                    if code in RESTRICTION_CODES:
                        self._pause_restriction(nid, c, f"{target}: {code}")
                        break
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
                "targets": d.get("targets") or [], "cooling_down": d.get("cooling_down") or {},
                "interfaces": d.get("interfaces") or [], "recent": self.recent.get(nid, []),
                "egress_verified": any(r.get("egress_verified") for r in self.recent.get(nid, [])),
                "egress_note": "" if any(r.get("egress_verified") for r in self.recent.get(nid, [])) else
                ("Sin servidor propio que informe la IP de salida." if not d.get("egress_configured") else
                 "Aún sin una consulta que informe la IP de salida."),
                "queries": {"active": bool(c.get("queries")), "interval_s": c.get("interval_s"),
                            "paused_reason": c.get("paused_reason"), "paused_by_restriction": bool(c.get("paused_by_restriction")),
                            "last_run_at": c.get("last_run_at"), "runs": c.get("runs") or 0}})
        doc = {"updated_at": round(self.clock(), 3), "nodes": nodes, "orders": self.orders[:10], "events": self.events[:30],
               "publisher": {"pid": self.pid, "started_at": round(self.started, 3), "tick_at": round(self.clock(), 3),
                             "version": VERSION, "errors": self.errors, "last_error": self.last_error}}
        self._write(self.status_path, doc)
        return doc

    # ------------------------------------------------------------------------------------------ bucle
    def tick(self) -> None:
        now = self.clock()
        self.tick_at = now
        try:
            self.process_orders()
            if now >= self._next_check:
                self.check_all()
                self._next_check = now + CHECK_S
            self.run_queries()
            self._save()
        except Exception as e:  # noqa: BLE001 - nunca se cae por un nodo
            self._error(e)
        self.publish()


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    def opt(n, d=None):
        return argv[argv.index(n) + 1] if n in argv else d
    home = os.path.expanduser("~")
    coord_dir = opt("--coordinador", os.path.join(home, "cauce-nodo-remoto"))
    datos = opt("--datos", os.path.join(home, "cauce-lab-e14", "datos", "network-engine"))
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
        pub.tick()
        time.sleep(TICK_S)


if __name__ == "__main__":
    raise SystemExit(main())
