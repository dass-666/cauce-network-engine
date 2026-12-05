"""E27 · LABORATORIO MULTINODO (SIMULACIÓN en un solo equipo).

Qué monta
- Cauce Central: el coordinador REAL (cauce/remote/coordinator.py), el publicador REAL de E14
  (scripts/e14/nodos_remotos_publicador.py) y las vistas REALES de Network Engine (cauce/nodos_remotos.py), con sus
  propias carpetas temporales. Las órdenes se dan con ``submit_order``, igual que la pantalla «Conexiones».
- 4 ubicaciones: «central» (MSI simulada) y 3 domicilios remotos simulados, cada uno con dos conexiones.
- 6 nodos, cada uno un PROCESO aparte con el agente real (scripts/e27/agente_lab.py), salvo uno que ejecuta el agente
  ANTERIOR tal cual se instaló en el nodo de Ronaldo (commit 5c44077), sacado del historial de git.
- Servicios propios de laboratorio en 127.0.0.1 (propio) y 127.0.0.50 (simula un servicio con cuotas).

Las conexiones físicas son direcciones 127.0.x.y de este equipo: los sockets se enlazan de verdad a ellas y el servicio
ve esa dirección de origen, pero NO hay hardware, ni Tailscale, ni internet detrás. Un «corte» es el servicio
cortando (RST) las conexiones que llegan desde la dirección de esa conexión. NADA de esto demuestra conectividad real
entre domicilios ni la salida por un adaptador físico: eso es la validación física (docs/E27_VALIDACION_FISICA.md).

Uso:  python scripts/e27/laboratorio_multinodo.py --out <carpeta>  [--agente-anterior <carpeta con cauce/ de 5c44077>]
Salida: laboratorio_multinodo.json y LABORATORIO_MULTINODO.md (todo marcado SIMULACIÓN). Código de salida 0 si los
16 escenarios pasan, 1 si alguno falla.
"""
from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(AQUI))
sys.path.insert(0, RAIZ)

from cauce import nodos_remotos as NR  # noqa: E402
from cauce.remote.coordinator import Coordinator, CoordinatorError, NodeClient  # noqa: E402

LEGACY_COMMIT = "5c44077"
PROBE_S = 5.0                 # medición de conexiones cada 5 s (mínimo admitido)
FAIL_AFTER, RECOVER_AFTER, HOLD_S = 2, 2, 10.0


# ================================================================================================ servicio de laboratorio
class LabService:
    """Servicio PROPIO de laboratorio. Corta (RST) lo que llega desde direcciones «caídas», cuenta todo por origen."""

    def __init__(self, host: str):
        self.cut: set[str] = set()
        self.restricted = False
        self.slow_s = 0.0
        self.counts: collections.Counter = collections.Counter()
        self.log: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        svc = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def handle(self):
                src = self.client_address[0]
                if src in svc.cut:                      # conexión «sin internet»: se corta en seco
                    try:
                        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                        self.connection.close()
                    except OSError:
                        pass
                    with svc._lock:
                        svc.counts[("CORTADA", src)] += 1
                    return
                super().handle()

            def _reply(self, status: int, obj: dict, extra: Optional[dict] = None):
                data = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Cauce-Observed-Ip", self.client_address[0])
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                src, path = self.client_address[0], self.path.split("?")[0]
                with svc._lock:
                    svc.counts[(path, src)] += 1
                    svc.log.append({"ts": round(time.time(), 3), "path": path, "src": src})
                if path == "/externo" and svc.restricted:
                    return self._reply(429, {"error": "cuota"}, {"Retry-After": "120"})
                if path == "/lento":
                    time.sleep(svc.slow_s)
                if path == "/ip":
                    return self._reply(200, {"ip": src})
                self._reply(200, {"ok": True, "path": path})

        class S(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass                                    # un cliente que corta (corte simulado) no es un error del servicio
        self.httpd = S((host, 0), H)
        self.host, self.port = host, self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def count(self, path: str, srcs: Optional[set] = None) -> int:
        with self._lock:
            return sum(v for (p, s), v in self.counts.items() if p == path and (srcs is None or s in srcs))

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


# ================================================================================================ topología simulada
LOCATIONS = [
    ("central", "Casa principal (MSI simulada)", "Diego (propietario)", "lab E27: equipo propio"),
    ("casa-ronaldo", "Casa de Ronaldo (simulada)", "Ronaldo (simulado)", "lab E27: autorización ficticia"),
    ("casa-tercera", "Tercer domicilio (simulado)", "Titular ficticio 3", "lab E27: autorización ficticia"),
    ("casa-cuarta", "Cuarto domicilio (simulado)", "Titular ficticio 4", "lab E27: autorización ficticia"),
]
# (id, ubicación, continuidad, [(conexión, tipo, papel, proveedor declarado, ip, puerta de enlace)])
NODES: list[tuple[str, str, bool, list[tuple]]] = [
    ("msi-central", "central", True, [
        ("ethernet", "ethernet", "principal", "isp-casa", "127.0.10.1", "192.168.1.254"),
        ("wifi", "wifi", "respaldo", "isp-casa", "127.0.10.2", "192.168.1.254"),
        ("telefono", "tether", "observacion", "operador-movil", "127.0.10.3", "10.17.189.1")]),
    ("ronaldo-pc", "casa-ronaldo", True, [
        ("ethernet", "ethernet", "principal", "isp-ronaldo", "127.0.20.1", "192.168.0.1"),
        ("telefono", "tether", "respaldo", "movil-ronaldo", "127.0.20.2", "192.168.42.129")]),
    ("tercera-pc", "casa-tercera", True, [
        ("wifi", "wifi", "principal", "isp-tercera", "127.0.30.1", "192.168.100.1"),
        ("modem4g", "mobile", "respaldo", "operador-4g", "127.0.30.2", "10.64.0.1")]),
    # misma red: Ethernet y Wi-Fi del MISMO router -> no son proveedores independientes
    ("cuarta-pc", "casa-cuarta", False, [
        ("ethernet", "ethernet", "principal", "isp-cuarta", "127.0.40.1", "192.168.8.1"),
        ("wifi", "wifi", "observacion", "isp-cuarta", "127.0.40.2", "192.168.8.1")]),
    ("cuarta-mini", "casa-cuarta", False, [
        ("wifi", "wifi", "principal", "isp-cuarta", "127.0.40.3", "192.168.8.1")]),
]
LEGACY_NODE = ("ronaldo-portatil", "casa-ronaldo")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _load_publisher():
    spec = importlib.util.spec_from_file_location("e27_publicador", os.path.join(RAIZ, "scripts", "e14",
                                                                                 "nodos_remotos_publicador.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _legacy_tree(dest: str, given: Optional[str]) -> Optional[str]:
    if given:
        return given if os.path.isdir(os.path.join(given, "cauce", "remote")) else None
    try:
        os.makedirs(dest, exist_ok=True)
        arch = subprocess.run(["git", "-C", RAIZ, "archive", LEGACY_COMMIT, "cauce"], capture_output=True, timeout=60)
        if arch.returncode != 0:
            return None
        subprocess.run(["tar", "-x", "-C", dest], input=arch.stdout, check=True, timeout=60)
        return dest
    except (OSError, subprocess.SubprocessError):
        return None


# ================================================================================================ laboratorio
class Lab:
    def __init__(self, out: str, legacy_dir: Optional[str]):
        self.out = out
        self.tmp = tempfile.mkdtemp(prefix="cauce-e27-lab-")
        self.svc = LabService("127.0.0.1")
        self.ext = LabService("127.0.0.50")          # «servicio con cuotas» simulado (otro equipo de destino)
        self.datos = os.path.join(self.tmp, "central", "network-engine")
        self.coord_dir = os.path.join(self.tmp, "central", "coordinador")
        os.makedirs(self.datos)
        self.NP = _load_publisher()
        self.co = Coordinator(self.coord_dir)
        self.pub = self.NP.Publicador(self.co, self.datos)
        self.procs: dict[str, subprocess.Popen] = {}
        self.ports: dict[str, int] = {}
        self.cfgs: dict[str, str] = {}
        self.ifaces: dict[str, str] = {}
        self.tokens: dict[str, str] = {}
        self.node_dirs: dict[str, str] = {}
        self.legacy = _legacy_tree(os.path.join(self.tmp, "legacy"), legacy_dir)
        self.results: list[dict[str, Any]] = []
        self.started = time.time()

    # ---------------------------------------------------------------- nodos
    def _targets(self, legacy: bool) -> dict[str, Any]:
        b, e = f"http://127.0.0.1:{self.svc.port}", f"http://127.0.0.50:{self.ext.port}"
        return {"salud": {"kind": "http_get", "url": b + "/salud"},
                "externo": {"kind": "http_get", "url": e + "/externo"},
                "lento": {"kind": "http_get", "url": b + "/lento"},
                "tcp": {"kind": "tcp_connect", "address": f"127.0.0.1:{self.svc.port}"}}

    def write_ifaces(self, nid: str, down: tuple = ()) -> None:
        spec = next(n for n in NODES if n[0] == nid)
        lst = [{"name": f"{lid.capitalize()} ({nid})", "description": f"adaptador simulado {kind}", "kind": kind,
                "ips": [ip], "gateway": gw, "mac": None}
               for lid, kind, _r, _p, ip, gw in spec[3] if lid not in down]
        tmp = self.ifaces[nid] + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(lst, fh)
        os.replace(tmp, self.ifaces[nid])

    def prepare_node(self, nid: str, loc: str, cont: bool, links: list[tuple]) -> None:
        d = os.path.join(self.tmp, "nodos", nid)
        os.makedirs(d, exist_ok=True)
        self.node_dirs[nid] = d
        self.ports[nid] = _free_port()
        cfg = {"node_id": nid, "listen": {"host": "127.0.0.1", "port": self.ports[nid]}, "data_dir": os.path.join(d, "datos"),
               "targets": self._targets(False), "egress_check": {"url": f"http://127.0.0.1:{self.svc.port}/ip"},
               "limits": {"min_interval_per_target_s": 0.0, "jobs_per_minute": 120, "timeout_s": 5.0, "block_cooldown_s": 60.0},
               "location": {"id": loc, "name": loc},
               "links": [{"id": lid, "name": lid, "role": role, "provider": prov, "match": {"kind": kind} if lid != "wifi" or
                          sum(1 for x in links if x[1] == "wifi") == 1 else {"name": f"Wifi ({nid})"}, "probe": "salud"}
                         for lid, kind, role, prov, _ip, _gw in links],
               "continuity": {"enabled": cont, "probe_interval_s": PROBE_S, "fail_after": FAIL_AFTER,
                              "recover_after": RECOVER_AFTER, "hold_s": HOLD_S, "max_age_s": 30.0}}
        # dos conexiones del mismo tipo en un nodo: se reconocen por nombre exacto del adaptador
        for ln in cfg["links"]:
            kinds = [x[1] for x in links]
            if kinds.count(ln["match"].get("kind", "")) > 1 or "name" in ln["match"]:
                ln["match"] = {"name": f"{ln['id'].capitalize()} ({nid})"}
        self.cfgs[nid] = os.path.join(d, "nodo.json")
        with open(self.cfgs[nid], "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=1)
        self.ifaces[nid] = os.path.join(d, "adaptadores.json")
        self.write_ifaces(nid)
        self.tokens[nid] = self._token(nid, RAIZ)

    def prepare_legacy(self) -> bool:
        if not self.legacy:
            return False
        nid, loc = LEGACY_NODE
        d = os.path.join(self.tmp, "nodos", nid)
        os.makedirs(d, exist_ok=True)
        self.node_dirs[nid] = d
        self.ports[nid] = _free_port()
        cfg = {"node_id": nid, "listen": {"host": "127.0.0.1", "port": self.ports[nid]}, "data_dir": os.path.join(d, "datos"),
               "targets": self._targets(True),
               "limits": {"min_interval_per_target_s": 0.0, "jobs_per_minute": 120, "timeout_s": 5.0, "block_cooldown_s": 60.0}}
        self.cfgs[nid] = os.path.join(d, "nodo.json")
        with open(self.cfgs[nid], "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=1)
        self.tokens[nid] = self._token(nid, self.legacy)
        return True

    def _token(self, nid: str, tree: str, name: str = "msi") -> str:
        env = dict(os.environ, PYTHONPATH=tree)
        r = subprocess.run([sys.executable, "-m", "cauce.remote", "token", "create", "--name", name, "--config", self.cfgs[nid]],
                           capture_output=True, text=True, env=env, cwd=self.tmp, timeout=60)
        if r.returncode != 0:
            raise RuntimeError(f"token {nid}: {r.stderr}")
        return r.stdout.strip().splitlines()[-1]

    def start_node(self, nid: str) -> None:
        if nid == LEGACY_NODE[0]:
            cmd = [sys.executable, "-m", "cauce.remote", "agent", "--config", self.cfgs[nid]]
            env = dict(os.environ, PYTHONPATH=self.legacy)
        else:
            cmd = [sys.executable, os.path.join(AQUI, "agente_lab.py"), "--config", self.cfgs[nid], "--interfaces", self.ifaces[nid]]
            env = dict(os.environ)
        log = open(os.path.join(self.node_dirs[nid], "agente.log"), "a", encoding="utf-8")
        self.procs[nid] = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, cwd=self.tmp)
        url = f"http://127.0.0.1:{self.ports[nid]}"
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                NodeClient(url, self.tokens[nid], timeout=2).call("GET", "/ping", auth=False)
                return
            except CoordinatorError:
                time.sleep(0.2)
        raise RuntimeError(f"el agente {nid} no arrancó")

    def kill_node(self, nid: str, hard: bool = True) -> None:
        p = self.procs.pop(nid, None)
        if p:
            p.kill() if hard else p.terminate()
            p.wait(timeout=10)

    def info(self, nid: str) -> dict:
        return NodeClient(f"http://127.0.0.1:{self.ports[nid]}", self.tokens[nid], timeout=5).call("GET", "/info")[0]

    def link(self, nid: str, lid: str) -> dict:
        return next(x for x in (self.info(nid).get("links") or {}).get("links", []) if x["id"] == lid)

    def wait(self, cond: Callable[[], bool], timeout: float, what: str) -> float:
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if cond():
                    return round(time.time() - t0, 1)
            except Exception:   # noqa: BLE001 - mientras se espera, un fallo de lectura no cuenta
                pass
            time.sleep(0.5)
        raise AssertionError(f"no se cumplió en {timeout:g} s: {what}")

    def tick(self, n: int = 1) -> None:
        for _ in range(n):
            self.pub.process_orders()
            self.pub.check_all()
            self.pub.run_queries()
            self.pub._save()
            self.pub.publish()

    def view(self) -> dict:
        return NR.view(self.datos, time.time())

    def vnode(self, nid: str) -> dict:
        return next(n for n in self.view()["nodes"] if n["id"] == nid)

    def order(self, op: str, nid: str, **kw) -> dict:
        return NR.submit_order(self.datos, op, nid, "laboratorio E27", **kw)

    # ---------------------------------------------------------------- escenarios
    def scenario(self, num: int, title: str, fn: Callable[[], Any]) -> None:
        t0 = time.time()
        try:
            ev = fn()
            ok, err = True, None
        except Exception as e:   # noqa: BLE001 - un escenario fallido no detiene el resto
            ok, ev, err = False, None, f"{type(e).__name__}: {e}"
            traceback.print_exc()
        self.results.append({"n": num, "escenario": title, "resultado": "PASA (simulado)" if ok else "FALLA",
                             "ok": ok, "segundos": round(time.time() - t0, 1), "evidencia": ev, "error": err})
        print(f"[{'PASA' if ok else 'FALLA'}] {num:>2}. {title} ({time.time() - t0:.1f} s)" + (f" -> {err}" if err else ""),
              flush=True)

    def run(self) -> int:
        services = ["127.0.0.1", "127.0.0.50"]
        for nid, loc, cont, links in NODES:
            self.prepare_node(nid, loc, cont, links)
        has_legacy = self.prepare_legacy()
        for nid in list(self.cfgs):
            self.start_node(nid)

        def s1():
            for lid, name, by, ref in LOCATIONS:
                self.order("location_add", lid, name=name, extra={"authorized_by": by, "authorization_ref": ref,
                                                                  "services": services})
            # E27.1: sin límites declarados (con la referencia de su autorización) NINGÚN servicio admite consultas
            for sv, lim in (("127.0.0.1", {"per_minute": 600, "min_interval_s": 0, "max_concurrent": 16, "block_pause_s": 60}),
                            ("127.0.0.50", {"per_minute": 60, "min_interval_s": 0, "max_concurrent": 4, "block_pause_s": 300})):
                self.order("service_limits", "servicio", extra={"service": sv, "authorization_ref": "lab E27: servicio propio",
                                                                 **lim})
            errs: list = []
            th = []
            for nid, loc, *_ in NODES + ([(LEGACY_NODE[0], LEGACY_NODE[1])] if has_legacy else []):
                def reg(nid=nid, loc=loc):
                    try:
                        self.order("register", nid, url=f"http://127.0.0.1:{self.ports[nid]}", name=nid,
                                   token=self.tokens[nid], extra={"location_id": loc})
                    except Exception as e:  # noqa: BLE001
                        errs.append(repr(e))
                th.append(threading.Thread(target=reg))
            for t in th:
                t.start()
            for t in th:
                t.join()
            assert not errs, errs
            n = self.pub.process_orders()
            regs = {x["id"]: x for x in self.co.registry.list()}
            assert len(regs) == len(self.cfgs), regs.keys()
            assert all(regs[k].get("location_id") for k in regs)
            res = [o for o in self.pub.orders if o["op"] == "register"]
            assert all(o["ok"] for o in res), res
            self.tick()
            return {"ordenes_atendidas": n, "nodos": sorted(regs), "ubicaciones": [x["id"] for x in self.co.locations.list()],
                    "estado_al_registrar": {o["node_id"]: o["code"] for o in res}}
        self.scenario(1, "Registro simultáneo de varios nodos (con su domicilio autorizado)", s1)

        def s2():
            self.wait(lambda: all(self.link(nid, ln[0])["state"] == "disponible" for nid, _l, _c, lk in NODES for ln in lk),
                      40, "todas las conexiones medidas y disponibles")
            self.tick()
            v = self.view()
            inv = {}
            for n in v["nodes"]:
                inv[n["id"]] = {"ubicacion": n["location_id"], "reportadas": n["links"]["reported"],
                                "conexiones": [(x["id"], x["role"], x["kind"], x["provider"], x["state"], x["local_ip"])
                                               for x in n["links"]["links"]],
                                "independencia": n["links"].get("independence")}
            assert inv["ronaldo-pc"]["conexiones"][0][:3] == ("ethernet", "principal", "ethernet")
            assert len(inv["msi-central"]["conexiones"]) == 3
            cuarta = inv["cuarta-pc"]["independencia"]
            assert cuarta and cuarta[0]["verdict"] == "misma_red", cuarta
            msi = {(i["a"], i["b"]): i["verdict"] for i in inv["msi-central"]["independencia"]}
            assert msi[("ethernet", "wifi")] == "misma_red" and msi[("ethernet", "telefono")] == "sin_verificar", msi
            if has_legacy:
                assert inv["ronaldo-portatil"]["reportadas"] is False
            locs = {x["id"]: x["nodes"] for x in v["locations"]}
            assert sorted(locs["casa-ronaldo"]) == sorted(["ronaldo-pc"] + (["ronaldo-portatil"] if has_legacy else []))
            return {"inventario": inv, "ubicaciones": locs}
        self.scenario(2, "Inventario individual de conexiones (ubicación → nodo → conexión)", s2)

        def s3():
            before = self.svc.count("/salud", {"127.0.20.2"})
            self.svc.cut.add("127.0.20.1")                 # la conexión principal de ronaldo-pc se queda sin internet
            rec = self.co.run("ronaldo-pc", "salud")      # consulta EN PLENO corte, antes de que la medición lo note
            r = rec["result"]
            assert r["ok"], r
            assert r["continuity"]["first_link"] == "ethernet" and r["continuity"]["switched_to"] == "telefono", r.get("continuity")
            assert r["link_used"]["link_id"] == "telefono" and r["link_used"]["socket_matches_link"], r["link_used"]
            assert r["link"]["local_ip"] == "127.0.20.2"
            t = self.wait(lambda: self.link("ronaldo-pc", "ethernet")["state"] == "sin_internet", 30, "principal sin internet")
            act = self.info("ronaldo-pc")["links"]["continuity"]
            assert act["active"] == "telefono", act
            after = self.svc.count("/salud", {"127.0.20.2"})
            rec2 = self.co.run("ronaldo-pc", "tcp")
            assert rec2["result"]["link"]["local_ip"] == "127.0.20.2"
            return {"consulta_durante_el_corte": {"primera_conexion": "ethernet", "resultado_primera": r["continuity"]["first_outcome"],
                                                  "conmutada_a": "telefono", "ip_local_del_socket": r["link"]["local_ip"],
                                                  "ip_vista_por_el_servicio": r["link"]["egress_ip"]},
                    "estado_principal": "sin_internet", "s_hasta_confirmar": t, "conexion_activa": act["active"],
                    "consultas_por_respaldo_vistas_por_el_servicio": after - before}
        self.scenario(3, "Pérdida de una conexión física (principal → respaldo, socket verificado)", s3)

        def s4():
            self.svc.cut.discard("127.0.20.1")
            t1 = self.wait(lambda: self.link("ronaldo-pc", "ethernet")["state"] == "disponible", 40, "principal recuperada")
            t2 = self.wait(lambda: self.info("ronaldo-pc")["links"]["continuity"]["active"] == "ethernet", 40, "vuelta a la principal")
            rec = self.co.run("ronaldo-pc", "salud")
            assert rec["result"]["link_used"]["link_id"] == "ethernet" and rec["result"]["link"]["local_ip"] == "127.0.20.1"
            ev = [e["kind"] for e in self.info("ronaldo-pc")["links"]["events"]]
            assert "recuperacion" in ev and "vuelta" in ev and "conmutacion" in ev, ev
            return {"s_hasta_disponible": t1, "s_hasta_volver": t2, "hold_s": HOLD_S, "eventos": ev[:6]}
        self.scenario(4, "Recuperación de la conexión y vuelta a la principal (tras hold_s)", s4)

        def s5():
            self.kill_node("tercera-pc")
            states = []
            for _ in range(self.NP.OFFLINE_AFTER):
                self.tick()
                states.append(self.vnode("tercera-pc")["availability"]["display"])
            assert states[0] == "degradado" and states[-1] == "desconectado", states
            others = {n["id"]: n["availability"]["display"] for n in self.view()["nodes"] if n["id"] != "tercera-pc"}
            assert all(v in ("disponible", "recuperado") for v in others.values()), others
            return {"secuencia": states, "otros_nodos": others}
        self.scenario(5, "Pérdida completa de un nodo (fallo puntual → desconectado, sin afectar a los demás)", s5)

        def s6():
            self.start_node("tercera-pc")
            first = self.info("tercera-pc")["links"]
            st0 = [x["state"] for x in first["links"]]
            states = []
            for _ in range(self.NP.RECOVER_OK):
                self.tick()
                states.append(self.vnode("tercera-pc")["availability"]["display"])
            assert states == ["recuperando", "recuperado"], states
            evs = [e["kind"] for e in first["events"]]
            assert "reinicio" in evs, evs
            return {"secuencia": states, "conexiones_al_arrancar": st0, "eventos_del_agente": evs[:3]}
        self.scenario(6, "Recuperación del nodo (recuperando → recuperado; estado de conexiones restaurado)", s6)

        def s7():
            fresh = NR.view(self.datos, time.time())
            old = NR.view(self.datos, time.time() + 300)
            n_old = next(n for n in old["nodes"] if n["id"] == "ronaldo-pc")
            assert old["stale"] and n_old["state"] == "sin_actualizar", n_old["state"]
            assert all(x["state"] == "caducada" for x in n_old["links"]["links"]), n_old["links"]
            first = self.info("tercera-pc")
            unknown_seen = None
            # nodo recién arrancado: antes de la primera medición, «desconocido» (nunca «disponible»)
            self.kill_node("cuarta-mini")
            self.start_node("cuarta-mini")
            st = [x["state"] for x in self.info("cuarta-mini")["links"]["links"]]
            unknown_seen = st
            # justo tras arrancar puede no haber medición («desconocido») o haberla ya (la primera se hace al arrancar);
            # nunca vale la medición anterior al reinicio. El estado «desconocido» lo fija la prueba unitaria.
            assert all(s in ("desconocido", "disponible") for s in st)
            return {"con_publicador_al_dia": fresh["nodes"][0]["state"], "dentro_de_300_s_sin_publicar": n_old["state"],
                    "conexiones_marcadas": [x["state"] for x in n_old["links"]["links"]],
                    "nodo_recien_arrancado": unknown_seen, "tercera_medidas": first["links"]["measurements"]}
        self.scenario(7, "Medición antigua o desconocida (sin_actualizar / caducada / desconocido)", s7)

        def s8():
            env = dict(os.environ, PYTHONPATH=RAIZ)
            tid = self.tokens["cuarta-mini"].split(".")[1]
            subprocess.run([sys.executable, "-m", "cauce.remote", "token", "revoke", tid, "--config", self.cfgs["cuarta-mini"]],
                           check=True, capture_output=True, env=env, cwd=self.tmp, timeout=60)
            self.tick()
            st = self.vnode("cuarta-mini")
            assert st["availability"]["display"] == "rechazado", st["availability"]
            self.order("revoke", "cuarta-mini", extra={"reason": "laboratorio: credencial revocada"})
            self.tick()
            reg = self.co.registry.get("cuarta-mini")
            before = self.svc.count("/salud", {"127.0.40.3"})
            try:
                self.co.run("cuarta-mini", "salud")
                raise AssertionError("un nodo revocado no debe recibir consultas")
            except CoordinatorError as e:
                code = e.code
            assert code == "node_revoked" and reg["status"] == "revocado"
            assert not os.path.exists(os.path.join(self.coord_dir, "node-cuarta-mini.token"))
            assert self.svc.count("/salud", {"127.0.40.3"}) - before <= 2   # solo mediciones propias del nodo, no la consulta
            return {"en_el_nodo": "token revocado -> el coordinador ve 'rechazado'", "en_el_coordinador": reg["status"],
                    "consulta": code, "credencial_borrada_del_coordinador": True}
        self.scenario(8, "Credencial revocada (en el nodo y en el coordinador)", s8)

        def s9():
            self.ext.restricted = True
            sw0 = self.info("ronaldo-pc")["links"]["continuity"]["switches"]
            rec = self.co.run("ronaldo-pc", "externo")
            assert rec["result"]["outcome"] == "blocked_by_target" and rec.get("service_blocked"), rec["result"]["outcome"]
            hits = self.ext.count("/externo")
            refused = {}
            for nid in ("tercera-pc", "msi-central", "cuarta-pc") + (("ronaldo-portatil",) if has_legacy else ()):
                try:
                    self.co.run(nid, "externo")
                    refused[nid] = "EJECUTADA"
                except CoordinatorError as e:
                    refused[nid] = e.code
            assert all(v == "service_restricted" for v in refused.values()), refused
            assert self.ext.count("/externo") == hits == 1, self.ext.counts
            for nid in ("tercera-pc",):
                self.order("queries", nid, queries="start", interval_s=60)
            self.tick()
            c = self.pub.cfg["nodes"]["tercera-pc"]
            assert c["queries"] is False and c["paused_by_restriction"], c
            assert self.ext.count("/externo") == 1
            sw1 = self.info("ronaldo-pc")["links"]["continuity"]["switches"]
            assert sw1 == sw0, "una restricción nunca provoca un cambio de conexión"
            g = self.co.guard.view()
            return {"primer_rechazo": "ronaldo-pc HTTP 429", "otros_nodos": refused,
                    "peticiones_que_recibio_el_servicio": self.ext.count("/externo"),
                    "cambios_de_conexion_por_la_restriccion": sw1 - sw0, "bloqueo": list(g["blocks"]),
                    "consultas_automaticas_de_tercera": c["paused_reason"]}
        self.scenario(9, "Restricción del servicio (429 en un nodo → bloqueo GLOBAL, sin cambiar de conexión ni de nodo)", s9)

        def s10():
            self.svc.slow_s = 6.0
            box: dict = {}

            def call():
                try:
                    box["rec"] = self.co.run("msi-central", "lento", request_id="incierta-0001")
                except CoordinatorError as e:
                    box["err"] = e.code
            th = threading.Thread(target=call)
            th.start()
            self.wait(lambda: self.svc.count("/lento") >= 1, 10, "la consulta llegó al servicio")
            self.kill_node("msi-central")                # el agente se cae CON la consulta en curso
            th.join(30)
            self.svc.slow_s = 0.0
            st = self.co.ledger.ops["incierta-0001"]["state"]
            assert st == "uncertain", (st, box)
            self.start_node("msi-central")
            rc = self.co.reconcile("incierta-0001")
            assert rc["found"] and rc["state"] == "uncertain" and rc["outcome"] == "uncertain", rc
            try:
                self.co.run("msi-central", "lento", request_id="incierta-0001")
                raise AssertionError("una incierta no se reenvía")
            except CoordinatorError as e:
                again = e.code
            assert again == "duplicate_operation"
            assert self.svc.count("/lento") == 1, "el servicio recibió la operación más de una vez"
            self.tick()
            unc = [o["op_id"] for o in self.view()["fleet"]["uncertain"]]
            assert "incierta-0001" in unc, unc
            self.order("op_resolve", "operacion", extra={"op_id": "incierta-0001", "decision": "ejecutada"})
            self.tick()
            assert self.co.ledger.ops["incierta-0001"]["state"] == "resolved"
            return {"error_al_coordinador": box.get("err"), "registro": "uncertain", "conciliacion_leyendo_el_nodo": rc,
                    "reintento": again, "veces_que_llego_al_servicio": 1, "resuelta_por_persona": "ejecutada"}
        self.scenario(10, "Operación con resultado incierto (agente caído en plena consulta; sin reenvío)", s10)
        self.capture("e27_conexiones_tras_restriccion_e_incierta.png")

        def s11():
            box: list = []

            def call():
                try:
                    box.append(self.co.run("tercera-pc", "lento", request_id="dup-00000001")["result"]["seq"])
                except CoordinatorError as e:
                    box.append(e.code)
            self.svc.slow_s = 1.0
            n0 = self.svc.count("/lento")
            ts = [threading.Thread(target=call) for _ in range(3)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.svc.slow_s = 0.0
            if "link_unavailable" in box:            # diagnóstico del intermitente: estado de las conexiones del nodo
                inf = self.info("tercera-pc")
                box.append({"links": [{k: x.get(k) for k in ("id", "state", "age_s", "last_outcome", "active")}
                                      for x in inf["links"]["links"]],
                            "interfaces_meta": inf.get("interfaces_meta"), "medidas": inf["links"].get("measurements"),
                            "errores": inf["links"].get("measure_errors"), "hilo": inf["links"].get("thread_alive"), "arranque": inf.get("started_at") or inf.get("agent_started_at"), "ultimo": inf["links"].get("last_measure_error"),
                            "eventos": inf["links"].get("events")})
            assert self.svc.count("/lento") - n0 == 1, (box, self.svc.counts)
            assert box.count("duplicate_operation") == 2, box
            self.kill_node("tercera-pc", hard=False)
            self.start_node("tercera-pc")
            raw = NodeClient(f"http://127.0.0.1:{self.ports['tercera-pc']}", self.tokens["tercera-pc"]).call(
                "POST", "/jobs", {"target": "lento", "request_id": "dup-00000001"})[0]
            assert raw["replayed"] is True
            assert self.svc.count("/lento") - n0 == 1
            return {"tres_envios_simultaneos": box, "llegadas_al_servicio": 1,
                    "tras_reiniciar_el_agente_mismo_id": "devuelve el resultado guardado (replayed), no repite"}
        self.scenario(11, "Protección contra duplicados (simultáneos y tras reiniciar el agente)", s11)

        def s12():
            # operación «en curso» cuando el coordinador se reinicia
            self.co.ledger.begin("reinicio-0001", "ronaldo-pc", "salud", "127.0.0.1", None)
            co2 = Coordinator(self.coord_dir)
            pub2 = self.NP.Publicador(co2, self.datos)
            assert co2.ledger.ops["reinicio-0001"]["state"] == "uncertain"
            assert "127.0.0.50" in co2.guard.view()["blocks"], "el bloqueo global sobrevive al reinicio"
            assert all(not c.get("queries") for c in pub2.cfg["nodes"].values()), "las consultas arrancan pausadas"
            assert len(co2.registry.list()) == len(self.cfgs) and len(co2.locations.list()) == len(LOCATIONS)
            self.co, self.pub = co2, pub2
            self.tick()
            return {"operacion_en_curso": "incierta tras reiniciar", "bloqueo_global": "se conserva",
                    "consultas_automaticas": "pausadas", "nodos": len(co2.registry.list()), "ubicaciones": len(LOCATIONS)}
        self.scenario(12, "Reinicio del coordinador (bloqueos, inciertas, nodos y domicilios conservados)", s12)

        def s13():
            if not has_legacy:
                raise AssertionError(f"no se pudo obtener el agente anterior ({LEGACY_COMMIT}) para probarlo")
            v = self.vnode("ronaldo-portatil")
            assert v["availability"]["display"] in ("disponible", "recuperado") and not v["links"]["reported"]
            rec = self.co.run("ronaldo-portatil", "salud")
            assert rec["result"]["ok"] and "link_used" not in rec["result"]
            # E27.1: la recuperación POR LECTURA también funciona con el agente anterior (sin búsqueda por identificador)
            lk = self.co.lookup("ronaldo-portatil", rec["result"]["request_id"])
            assert lk["state"] == "found" and lk["result"]["request_id"] == rec["result"]["request_id"], lk
            assert self.co.lookup("ronaldo-portatil", "no-existe-0001")["state"] == "unknown"
            # coordinador ANTERIOR (5c44077) hablando con un agente E27
            tok = self._token("ronaldo-pc", RAIZ, name="msi-anterior")
            code = ("import sys, json; from cauce.remote.coordinator import Coordinator; c = Coordinator(sys.argv[1]);"
                    "c.registry.add('ronaldo-pc', sys.argv[2], sys.argv[3]); ch = c.check('ronaldo-pc');"
                    "r = c.run('ronaldo-pc', 'salud'); print(json.dumps({'check': ch['state'], 'ok': r['result']['ok'],"
                    "'ip': r['result']['link']['local_ip']}))")
            p = subprocess.run([sys.executable, "-c", code, os.path.join(self.tmp, "coord-anterior"),
                                f"http://127.0.0.1:{self.ports['ronaldo-pc']}", tok],
                               capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=self.legacy), cwd=self.tmp, timeout=60)
            assert p.returncode == 0, p.stderr[-500:]
            old = json.loads(p.stdout.strip().splitlines()[-1])
            assert old["check"] == "online" and old["ok"], old
            return {"agente_anterior_con_coordinador_E27": {"estado": v["availability"]["display"], "consulta": "ok",
                                                            "conexiones": "no informadas (correcto)",
                                                            "recuperacion_por_lectura": lk["state"]},
                    "coordinador_anterior_con_agente_E27": old, "commit_anterior": LEGACY_COMMIT}
        self.scenario(13, "Compatibilidad con agentes anteriores (5c44077) en los dos sentidos", s13)

        def s14():
            before = self.info("cuarta-pc")["last_seq"]
            self.co.run("cuarta-pc", "salud")
            self.kill_node("cuarta-pc", hard=False)
            with open(self.cfgs["cuarta-pc"], encoding="utf-8") as fh:
                cfg = json.load(fh)
            cfg["continuity"]["probe_interval_s"] = 10.0          # «actualización» de configuración
            with open(self.cfgs["cuarta-pc"], "w", encoding="utf-8") as fh:
                json.dump(cfg, fh)
            self.start_node("cuarta-pc")
            i = self.info("cuarta-pc")
            assert i["node_id"] == "cuarta-pc" and i["last_seq"] == before + 1 and i["links"]["probe_interval_s"] == 10.0
            self.order("location_retire", "casa-cuarta", extra={"reason": "laboratorio: domicilio retirado"})
            self.tick()
            try:
                self.co.run("cuarta-pc", "salud")
                raise AssertionError("un nodo de un domicilio retirado no debe recibir consultas")
            except CoordinatorError as e:
                code = e.code
            assert code == "location_not_permitted", code
            self.order("remove", "cuarta-pc")
            self.tick()
            assert "cuarta-pc" not in {n["id"] for n in self.co.registry.list()}
            assert not os.path.exists(os.path.join(self.coord_dir, "node-cuarta-pc.token"))
            return {"actualizacion": {"misma_identidad": True, "resultados_conservados": i["last_seq"]},
                    "domicilio_retirado": code, "nodo_retirado": True, "credencial_borrada": True}
        self.scenario(14, "Actualización y retirada de un nodo (y de su domicilio)", s14)

        def s15():
            self.svc.cut.update({"127.0.10.1", "127.0.30.1"})     # MSI pierde Ethernet y la tercera casa su Wi-Fi...
            if has_legacy:
                self.kill_node("ronaldo-portatil")                # ...y a la vez cae el portátil de Ronaldo
            t = self.wait(lambda: self.link("msi-central", "ethernet")["state"] == "sin_internet" and
                          self.link("tercera-pc", "wifi")["state"] == "sin_internet", 40, "dos pérdidas simultáneas")
            t0 = time.time()
            self.tick(self.NP.OFFLINE_AFTER)
            dt = round((time.time() - t0) / self.NP.OFFLINE_AFTER, 2)
            act = {n: self.info(n)["links"]["continuity"]["active"] for n in ("msi-central", "tercera-pc", "ronaldo-pc")}
            assert act == {"msi-central": "wifi", "tercera-pc": "modem4g", "ronaldo-pc": "ethernet"}, act
            av = {n["id"]: n["availability"]["display"] for n in self.view()["nodes"]}
            if has_legacy:
                assert av["ronaldo-portatil"] == "desconectado", av
            assert av["ronaldo-pc"] in ("disponible", "recuperado"), av
            assert av["cuarta-mini"] == "revocado", av
            self.svc.cut.clear()
            return {"s_hasta_detectar": t, "conexion_activa": act, "disponibilidad": av,
                    "s_por_pasada_del_publicador_con_un_nodo_caido": dt}
        self.scenario(15, "Fallos simultáneos (dos conexiones de dos domicilios y un nodo entero)", s15)

        def s16():
            self.tick()
            with open(os.path.join(self.datos, NR.STATUS_FILE), encoding="utf-8") as fh:
                published = {n["id"]: n for n in json.load(fh)["nodes"]}
            v = {n["id"]: n for n in self.view()["nodes"]}
            sv = NR.status_view(self.datos, time.time())
            svn = {n["id"]: n for n in sv["nodes"]}
            health: dict = {}
            with open(os.path.join(self.coord_dir, "health.jsonl"), encoding="utf-8") as fh:
                for ln in fh:
                    h = json.loads(ln)
                    health[h["node_id"]] = h["state"]
            incoh = []
            for nid, p in published.items():
                if p["state"] != v[nid]["last_state"] or p["availability"]["state"] != v[nid]["availability"]["state"]:
                    incoh.append((nid, "publicado vs vista"))
                if svn[nid]["availability"]["state"] != v[nid]["availability"]["state"]:
                    incoh.append((nid, "vista de lectura vs vista"))
                if p["state"] not in ("revoked",) and health.get(nid) != p["state"]:
                    incoh.append((nid, "health.jsonl vs publicado", health.get(nid), p["state"]))
                if v[nid]["links"]["reported"]:
                    live = {x["id"]: x["state"] for x in self.info(nid)["links"]["links"]}
                    pub_l = {x["id"]: x["last_state"] for x in v[nid]["links"]["links"]}
                    if set(live) != set(pub_l):
                        incoh.append((nid, "conexiones distintas", live, pub_l))
            assert not incoh, incoh
            txt = json.dumps(sv)
            assert "127.0.1" not in txt and "127.0.2" not in txt and "local_ip" not in txt, "la vista de lectura no lleva IP"
            assert sv["fleet"]["blocked_services"] == ["127.0.0.50"], sv["fleet"]
            return {"nodos_comparados": sorted(published), "incoherencias": 0,
                    "vista_de_lectura_sin_ip": True, "bloqueo_visible_en_monitor": sv["fleet"]["blocked_services"]}
        self.scenario(16, "Coherencia entre interfaces y registros (publicado, vistas, health.jsonl y agentes)", s16)
        self.capture("e27_conexiones_final.png")
        return 0 if all(r["ok"] for r in self.results) else 1

    # ---------------------------------------------------------------- informe
    def report(self) -> None:
        os.makedirs(self.out, exist_ok=True)
        doc = {"simulado": True, "aviso": "SIMULACIÓN en un solo equipo: no demuestra conectividad real entre domicilios, "
                                         "ni Tailscale, ni la salida por adaptadores físicos.",
               "plataforma": f"{sys.platform} · Python {sys.version.split()[0]}", "inicio": round(self.started, 3),
               "duracion_s": round(time.time() - self.started, 1), "nodos": [n[0] for n in NODES] + [LEGACY_NODE[0]],
               "agente_anterior": LEGACY_COMMIT if self.legacy else None, "escenarios": self.results,
               "pasan": sum(r["ok"] for r in self.results), "total": len(self.results)}
        with open(os.path.join(self.out, "laboratorio_multinodo.json"), "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False, default=str)
        L = ["# E27 · Laboratorio multinodo — resultado", "",
             "**SIMULACIÓN en un solo equipo.** Agentes reales en procesos separados, coordinador, publicador y vistas reales; "
             "las conexiones son direcciones 127.0.x.y y los cortes los provoca el servicio de laboratorio. "
             "**No demuestra conectividad real entre domicilios ni la salida por adaptadores físicos.**", "",
             f"- Plataforma: {doc['plataforma']}", f"- Duración: {doc['duracion_s']} s",
             f"- Agente anterior probado: {doc['agente_anterior'] or 'NO disponible'}",
             f"- Resultado: **{doc['pasan']} de {doc['total']} escenarios pasan (simulado)**", "",
             "| # | Escenario | Resultado | s |", "|---|---|---|---|"]
        L += [f"| {r['n']} | {r['escenario']} | {r['resultado']}{(' — ' + r['error']) if r['error'] else ''} | {r['segundos']} |"
              for r in self.results]
        L += ["", "Evidencia detallada de cada escenario: `laboratorio_multinodo.json`.", ""]
        with open(os.path.join(self.out, "LABORATORIO_MULTINODO.md"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(L))

    def capture(self, nombre: str) -> None:
        if not getattr(self, "capturas", None):
            return
        try:
            if getattr(self, "_cap", None) is None:
                from capturas_lab import Capturador
                self._cap = Capturador(self.datos, self.capturas)
            self.tick()
            print("captura:", self._cap.captura(nombre), flush=True)
        except Exception as e:  # noqa: BLE001 - una captura nunca cambia el resultado de los escenarios
            print("captura NO realizada:", type(e).__name__, e, flush=True)

    def close(self) -> None:
        if getattr(self, "_cap", None) is not None:
            self._cap.cerrar()
        for nid in list(self.procs):
            self.kill_node(nid, hard=False)
        self.svc.stop()
        self.ext.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="E27 · laboratorio multinodo (SIMULACIÓN)")
    ap.add_argument("--out", default="laboratorio-e27")
    ap.add_argument("--agente-anterior", help=f"carpeta con cauce/ del agente {LEGACY_COMMIT} (si no, se saca de git)")
    ap.add_argument("--conservar", action="store_true", help="no borrar la carpeta temporal (para inspeccionarla)")
    ap.add_argument("--capturas", help="carpeta para capturas de «Conexiones» (Playwright) tras los escenarios 10 y 16")
    a = ap.parse_args(argv)
    lab = Lab(a.out, a.agente_anterior)
    lab.capturas = a.capturas
    try:
        rc = lab.run()
    finally:
        lab.report()
        if a.conservar:
            print("Carpeta temporal conservada:", lab.tmp)
            for nid in list(lab.procs):
                lab.kill_node(nid, hard=False)
        else:
            lab.close()
    print(f"\n{sum(r['ok'] for r in lab.results)} de {len(lab.results)} escenarios pasan (SIMULACIÓN). Informe: "
          f"{os.path.abspath(os.path.join(a.out, 'LABORATORIO_MULTINODO.md'))}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
