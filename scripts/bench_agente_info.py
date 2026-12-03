"""Mide la latencia de GET /node/v1/info del agente remoto con una detección de interfaces LENTA.

SIMULACIÓN: usa una función de interfaces que tarda `--delay` segundos (en la MSI y en el nodo real,
`Get-NetAdapter` tardó entre 2 y 7 s). No mide PowerShell ni Tailscale.

Uso:  python scripts/bench_agente_info.py --delay 3 --refresh 4 --polls 40 --every 1
Salida: JSON con p50/p95/máximo y cuántas respuestas superaron 1 s. Solo 127.0.0.1.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import shutil
import statistics
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from cauce.remote import NODE_PREFIX, agent as agent_mod, nodeconfig  # noqa: E402
from cauce.tokens import TokenStore  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--delay", type=float, default=3.0, help="segundos que tarda la detección simulada")
    ap.add_argument("--refresh", type=float, default=4.0, help="intervalo de refresco/TTL (s) para acortar la prueba")
    ap.add_argument("--polls", type=int, default=40)
    ap.add_argument("--every", type=float, default=1.0)
    a = ap.parse_args()

    # El nombre de la constante cambió con la corrección; se ajusta la que exista.
    for name in ("INTERFACES_REFRESH_S", "INTERFACES_TTL_S"):
        if hasattr(agent_mod, name):
            setattr(agent_mod, name, a.refresh)

    tmp = tempfile.mkdtemp(prefix="cauce-bench-")
    try:
        cfg = nodeconfig.load(overrides={
            "node_id": "bench", "data_dir": os.path.join(tmp, "nodo"),
            "targets": {"tcp-local": {"kind": "tcp_connect", "address": "127.0.0.1:1"}}})
        cfg["listen"]["port"] = 0
        os.makedirs(cfg["data_dir"], exist_ok=True)
        _, token = TokenStore(os.path.join(cfg["data_dir"], "tokens.dat")).create("bench")

        def slow():
            time.sleep(a.delay)
            return [{"name": "lo", "description": "simulada", "kind": "loopback", "ips": ["127.0.0.1"], "gateway": None}]

        ag = agent_mod.NodeAgent(cfg, interfaces=slow).start()
        lat, states = [], {}
        try:
            for _ in range(a.polls):
                t0 = time.perf_counter()
                hc = http.client.HTTPConnection("127.0.0.1", ag.port, timeout=30)
                hc.request("GET", NODE_PREFIX + "/info", headers={"Host": f"127.0.0.1:{ag.port}",
                                                                 "Authorization": f"Bearer {token}"})
                r = hc.getresponse()
                body = json.loads(r.read())
                hc.close()
                lat.append(time.perf_counter() - t0)
                st = body.get("interfaces_state", "(sin campo)")
                states[st] = states.get(st, 0) + 1
                time.sleep(a.every)
        finally:
            ag.stop()
        s = sorted(lat)
        out = {"delay_s": a.delay, "refresh_s": a.refresh, "polls": len(lat),
               "p50_ms": round(statistics.median(s) * 1000, 1), "p95_ms": round(s[int(len(s) * 0.95) - 1] * 1000, 1),
               "max_ms": round(s[-1] * 1000, 1), "over_1s": sum(1 for x in lat if x > 1.0),
               "interfaces_state": states}
        print(json.dumps(out, indent=2))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
