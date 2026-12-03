"""Mide cuánto tardan las respuestas del agente del nodo remoto mientras se renueva la lista de adaptadores.

Uso (desde la raíz del repositorio):  python scripts/bench_nodo_info.py [segundos] [ttl_s]

Arranca un agente de PRUEBA en 127.0.0.1 (puerto libre, carpeta temporal, credencial de prueba que se borra al
terminar), con la detección REAL de adaptadores del equipo (PowerShell en Windows). Mientras tanto, imita a la MSI
(ping + info + results cada 2 s) y lanza un ping extra cada 0,5 s. No toca el agente instalado ni su carpeta.
"""
import json
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
import urllib.request

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from cauce.remote import NODE_PREFIX, nodeconfig, probes  # noqa: E402
from cauce.remote import agent as agent_mod  # noqa: E402
from cauce.tokens import TokenStore  # noqa: E402

DUR = float(sys.argv[1]) if len(sys.argv) > 1 else 45.0
TTL = float(sys.argv[2]) if len(sys.argv) > 2 else 10.0


def main():
    t0 = time.perf_counter()
    probes.system_interfaces()
    print(f"detección de adaptadores aislada: {time.perf_counter() - t0:.2f} s")
    agent_mod.INTERFACES_TTL_S = TTL
    tmp = tempfile.mkdtemp(prefix="cauce-bench-")
    try:
        cfg = nodeconfig.load(overrides={"node_id": "bench", "data_dir": os.path.join(tmp, "nodo"),
                                         "targets": {"tcp": {"kind": "tcp_connect", "address": "127.0.0.1:9"}}})
        cfg["listen"]["port"] = 0
        os.makedirs(cfg["data_dir"], exist_ok=True)
        _, token = TokenStore(os.path.join(cfg["data_dir"], "tokens.dat")).create("bench")
        ag = agent_mod.NodeAgent(cfg).start()
        base = f"http://127.0.0.1:{ag.port}{NODE_PREFIX}"
        lat: dict[str, list[float]] = {"ping": [], "info": [], "results": [], "ping_extra": []}
        stale_flags = []
        stop = threading.Event()

        def get(path, auth=True):
            req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"} if auth else {})
            s = time.perf_counter()
            with urllib.request.urlopen(req, timeout=30) as r:
                body = json.loads(r.read())
            return time.perf_counter() - s, body

        def extra():
            while not stop.is_set():
                lat["ping_extra"].append(get("/ping", False)[0])
                stop.wait(0.5)

        th = threading.Thread(target=extra, daemon=True)
        th.start()
        end = time.monotonic() + DUR
        while time.monotonic() < end:
            lat["ping"].append(get("/ping", False)[0])
            d, body = get("/info")
            lat["info"].append(d)
            meta = body.get("interfaces_meta")
            if meta:
                stale_flags.append((meta.get("state"), meta.get("age_s")))
            lat["results"].append(get("/results?since=0&limit=5")[0])
            time.sleep(2)
        stop.set()
        th.join(5)
        ag.stop()
        print(f"duración {DUR:.0f} s, TTL de adaptadores {TTL:.0f} s")
        for k, v in lat.items():
            v = sorted(v)
            p95 = v[max(0, int(len(v) * 0.95) - 1)]
            slow = sum(1 for x in v if x > 1.0)
            print(f"{k:<11} n={len(v):<4} mediana={statistics.median(v)*1000:7.1f} ms  p95={p95*1000:7.1f} ms  "
                  f"máx={v[-1]*1000:7.1f} ms  >1 s: {slow}")
        if stale_flags:
            states = {}
            for s, _ in stale_flags:
                states[s] = states.get(s, 0) + 1
            print("estado de la medición en /info:", states, " edad máx:", max(a or 0 for _, a in stale_flags), "s")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
