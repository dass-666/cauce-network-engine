"""E27 · Rendimiento del coordinador con 5, 10, 20 y 50 nodos SIMULADOS (sin tráfico a internet).

Monta en OTRO proceso una «granja» con N agentes reales (cauce.remote.agent.NodeAgent, dos conexiones simuladas
127.0.x.y cada uno) y un servicio propio en 127.0.0.1. Opcionalmente, un 10 % de los nodos «colgados»: aceptan la
conexión pero nunca responden (lo que ve la MSI cuando un nodo se queda sin red a mitad de camino). En ESTE proceso
corren el coordinador y el publicador reales, y se mide:

- duración de una pasada del publicador (comprobar todos + publicar) y CPU de este proceso por pasada;
- memoria residente de este proceso;
- peticiones de supervisión por pasada (contadas en el coordinador);
- volumen de registros escritos por pasada (health.jsonl, auditoría, historial y estado publicado);
- tiempo de las vistas que sirven «Conexiones» y Monitor (nodos_remotos.view / status_view);
- con nodos colgados: pasada SECUENCIAL (como antes de E27) frente a PARALELA (E27).

Uso: python scripts/e27/rendimiento_coordinador.py --out <carpeta> [--tamanos 5,10,20,50] [--pasadas 5]
Todo es SIMULACIÓN local: mide el coste del coordinador, no la red de los domicilios.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(AQUI))
sys.path.insert(0, RAIZ)

from cauce import nodos_remotos as NR  # noqa: E402
from cauce.remote.coordinator import Coordinator  # noqa: E402

GRANJA = r'''
import json, os, socket, sys, threading, time
sys.path.insert(0, sys.argv[1])
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from cauce.remote import agent as A
from cauce.remote.nodeconfig import load
from cauce.tokens import TokenStore
n, hung, base, out = int(sys.argv[2]), int(sys.argv[3]), sys.argv[4], sys.argv[5]
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")
class S(ThreadingHTTPServer):
    daemon_threads = True
svc = S(("127.0.0.1", 0), H); threading.Thread(target=svc.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{svc.server_address[1]}/salud"
A.INTERFACES_TTL_S, A.INTERFACES_MAX_AGE_S = 60.0, 300.0
nodes, keep = [], []
for i in range(n):
    nid = f"nodo-{i:03d}"
    d = os.path.join(base, nid)
    if i < hung:
        s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(64); keep.append(s)   # acepta (cola) y nunca responde
        nodes.append({"id": nid, "port": s.getsockname()[1], "token": "cr1.00000000." + "x" * 43, "hung": True}); continue
    ip1, ip2 = f"127.1.{i // 200}.{(i % 200) + 1}", f"127.2.{i // 200}.{(i % 200) + 1}"
    ifs = [{"name": "Ethernet", "kind": "ethernet", "ips": [ip1], "gateway": "g1"}, {"name": "Ethernet 2", "kind": "tether", "ips": [ip2], "gateway": "g2"}]
    cfg = load(overrides={"node_id": nid, "data_dir": d, "location": {"id": f"casa-{i // 2:03d}", "name": "x"},
        "targets": {"salud": {"kind": "http_get", "url": url}},
        "links": [{"id": "eth", "role": "principal", "match": {"kind": "ethernet"}, "probe": "salud"},
                  {"id": "tel", "role": "respaldo", "match": {"kind": "tether"}, "probe": "salud"}],
        "continuity": {"enabled": True, "probe_interval_s": 30.0}})
    cfg["listen"]["port"] = 0
    os.makedirs(d, exist_ok=True)
    _, tok = TokenStore(os.path.join(d, "tokens.dat")).create("msi")
    ag = A.NodeAgent(cfg, interfaces=(lambda f=ifs: f)).start()
    keep.append(ag)
    nodes.append({"id": nid, "port": ag.port, "token": tok, "hung": False})
with open(out + ".tmp", "w") as fh: json.dump(nodes, fh)
os.replace(out + ".tmp", out)
while True: time.sleep(1)
'''


def _rss_mb() -> float:
    try:
        with open("/proc/self/status") as fh:
            for ln in fh:
                if ln.startswith("VmRSS:"):
                    return round(int(ln.split()[1]) / 1024, 1)
    except OSError:
        pass
    try:
        import ctypes
        import ctypes.wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", ctypes.wintypes.DWORD), ("PageFaultCount", ctypes.wintypes.DWORD)] + \
                       [(k, ctypes.c_size_t) for k in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                                        "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                                        "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
        c = PMC()
        c.cb = ctypes.sizeof(c)
        ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb)
        return round(c.WorkingSetSize / 1048576, 1)
    except Exception:  # noqa: BLE001
        return -1.0


def _cpu() -> float:
    t = os.times()
    return t.user + t.system


def _sizes(paths: list[str]) -> int:
    return sum(os.path.getsize(p) for p in paths if os.path.exists(p))


def _load_publisher():
    spec = importlib.util.spec_from_file_location("e27_pub_bench", os.path.join(RAIZ, "scripts", "e14", "nodos_remotos_publicador.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def medir(n: int, hung: int, pasadas: int, NP) -> dict[str, Any]:
    tmp = tempfile.mkdtemp(prefix=f"cauce-e27-bench-{n}-")
    nodes_file = os.path.join(tmp, "nodos.json")
    farm = subprocess.Popen([sys.executable, "-c", GRANJA, RAIZ, str(n), str(hung), os.path.join(tmp, "granja"), nodes_file],
                            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        t0 = time.time()
        while not os.path.exists(nodes_file):
            if farm.poll() is not None or time.time() - t0 > 300:
                raise RuntimeError("la granja de agentes no arrancó")
            time.sleep(0.2)
        with open(nodes_file) as fh:
            nodes = json.load(fh)
        time.sleep(3)                                   # primera medición de conexiones en cada agente
        coord, datos = os.path.join(tmp, "coord"), os.path.join(tmp, "ne")
        os.makedirs(datos)
        co = Coordinator(coord)
        for x in nodes:
            co.registry.add(x["id"], f"http://127.0.0.1:{x['port']}", x["token"])
        pub = NP.Publicador(co, datos)
        logs = [os.path.join(coord, f) for f in ("health.jsonl", "coordinator-audit.jsonl")] + \
               [os.path.join(datos, f) for f in (NP.STATUS_FILE, NP.AVAIL_FILE, NP.HISTORY_FILE, NP.CONFIG_FILE)]
        rss0 = _rss_mb()
        durs, cpus, calls, bytes_ = [], [], [], []
        for _ in range(pasadas):
            c0, k0, b0, w0 = _cpu(), co.calls, _sizes(logs[:2] + logs[3:5]), time.perf_counter()
            pub.check_all()
            pub.publish()
            durs.append(time.perf_counter() - w0)
            cpus.append(_cpu() - c0)
            calls.append(co.calls - k0)
            bytes_.append(_sizes(logs[:2] + logs[3:5]) - b0)
        estado_kb = round(_sizes([logs[2]]) / 1024, 1)
        vt, st = [], []
        for _ in range(10):
            a = time.perf_counter()
            v = NR.view(datos, time.time())
            vt.append(time.perf_counter() - a)
            a = time.perf_counter()
            NR.status_view(datos, time.time())
            st.append(time.perf_counter() - a)
        shown = len(v["nodes"])
        serial = None
        if hung:
            a = time.perf_counter()
            for x in nodes:
                co.check(x["id"])
            serial = round(time.perf_counter() - a, 2)
        disp = sum(1 for x in v["nodes"] if x["availability"]["display"] in ("disponible", "recuperado"))
        enlaces = sum(len(x["links"]["links"]) for x in v["nodes"])
        p95 = sorted(durs)[max(0, int(round(0.95 * len(durs))) - 1)]
        return {
            "nodos": n, "colgados": hung, "pasadas": pasadas,
            "pasada_s": {"media": round(statistics.mean(durs), 3), "p95": round(p95, 3), "max": round(max(durs), 3)},
            "pasada_secuencial_como_antes_s": serial,
            "cpu_s_por_pasada": round(statistics.mean(cpus), 4),
            "cpu_pct_con_pasada_cada_30s": round(100 * statistics.mean(cpus) / NP.CHECK_S, 2),
            "rss_mb": {"antes": rss0, "despues": _rss_mb()},
            "peticiones_supervision_por_pasada": round(statistics.mean(calls), 1),
            "registros_bytes_por_pasada": round(statistics.mean(bytes_)),
            "registros_mb_por_dia_cada_30s": round(statistics.mean(bytes_) * (86400 / NP.CHECK_S) / 1048576, 1),
            "estado_publicado_kb": estado_kb,
            "vista_conexiones_ms": round(1000 * statistics.median(vt), 2),
            "vista_monitor_ms": round(1000 * statistics.median(st), 2),
            "nodos_en_la_vista": shown, "nodos_disponibles": disp, "conexiones_en_la_vista": enlaces,
        }
    finally:
        farm.kill()
        farm.wait(timeout=10)
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="rendimiento-e27")
    ap.add_argument("--tamanos", default="5,10,20,50")
    ap.add_argument("--pasadas", type=int, default=5)
    ap.add_argument("--colgados-pct", type=float, default=10.0)
    a = ap.parse_args(argv)
    NP = _load_publisher()
    filas = []
    for n in [int(x) for x in a.tamanos.split(",")]:
        for hung in (0, max(1, int(round(n * a.colgados_pct / 100)))):
            r = medir(n, hung, a.pasadas if not hung else 2, NP)
            filas.append(r)
            print(json.dumps(r, ensure_ascii=False), flush=True)
    os.makedirs(a.out, exist_ok=True)
    doc = {"simulado": True, "plataforma": f"{sys.platform} · Python {sys.version.split()[0]} · {os.cpu_count()} CPU",
           "fecha": time.strftime("%Y-%m-%d %H:%M:%S"), "filas": filas,
           "nota": "Coordinador y publicador en este proceso; agentes en otro proceso; servicio propio en 127.0.0.1. "
                   "Sin tráfico a internet. Mide el coste del coordinador, no la red de los domicilios."}
    with open(os.path.join(a.out, "rendimiento_coordinador.json"), "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
    L = ["# E27 · Rendimiento del coordinador (SIMULACIÓN)", "", f"Plataforma: {doc['plataforma']} · {doc['fecha']}", "",
         "| Nodos | Colgados | Pasada media (p95) | Pasada secuencial (antes) | CPU por pasada | CPU con pasada cada 30 s | "
         "Memoria | Peticiones/pasada | Registros/pasada | Registros/día | Vista Conexiones | Vista Monitor |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in filas:
        L.append(f"| {r['nodos']} | {r['colgados']} | {r['pasada_s']['media']} s ({r['pasada_s']['p95']} s) | "
                 f"{str(r['pasada_secuencial_como_antes_s']) + ' s' if r['pasada_secuencial_como_antes_s'] is not None else '—'} | "
                 f"{r['cpu_s_por_pasada']} s | {r['cpu_pct_con_pasada_cada_30s']} % | {r['rss_mb']['despues']} MB | "
                 f"{r['peticiones_supervision_por_pasada']} | {r['registros_bytes_por_pasada']} B | {r['registros_mb_por_dia_cada_30s']} MB | "
                 f"{r['vista_conexiones_ms']} ms | {r['vista_monitor_ms']} ms |")
    L += ["", doc["nota"], ""]
    with open(os.path.join(a.out, "RENDIMIENTO_COORDINADOR.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(L))
    print("\n".join(L))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
