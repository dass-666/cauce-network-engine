"""E27 · Agente remoto para el LABORATORIO multinodo (solo simulación).

Arranca el agente REAL (cauce.remote.agent.NodeAgent, el mismo código que se instala en un domicilio) con una única
diferencia: la lista de adaptadores no sale de Windows/Linux sino de un archivo JSON que escribe el laboratorio
(``--interfaces``). Así se simulan varias conexiones físicas por nodo con direcciones 127.0.x.y de este mismo equipo:
los sockets se enlazan de verdad a esas direcciones, pero NO hay ninguna red física detrás. Nada de esto es una
prueba de conectividad real entre domicilios.

Uso (lo lanza scripts/e27/laboratorio_multinodo.py): python agente_lab.py --config nodo.json --interfaces ifaces.json
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(AQUI)))

from cauce.remote import agent as agent_mod  # noqa: E402
from cauce.remote.nodeconfig import load  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--interfaces", required=True)
    a = ap.parse_args(argv)
    cfg = load(a.config)
    if cfg["listen"]["host"] != "127.0.0.1":
        print("El agente de laboratorio solo escucha en 127.0.0.1", file=sys.stderr)
        return 2

    def ifaces():
        with open(a.interfaces, encoding="utf-8") as fh:
            return json.load(fh)

    # el laboratorio cambia adaptadores cada pocos segundos: medición de adaptadores cada 2 s (en un equipo real, 60 s)
    agent_mod.INTERFACES_TTL_S = 2.0
    agent_mod.INTERFACES_MAX_AGE_S = 30.0
    ag = agent_mod.NodeAgent(cfg, interfaces=ifaces)
    stop = threading.Event()
    for sig in (signal.SIGINT, getattr(signal, "SIGTERM", signal.SIGINT)):
        try:
            signal.signal(sig, lambda *_: stop.set())
        except (ValueError, OSError):
            pass
    ag.start()
    print(f"LISTO {ag.node_id} {ag.port}", flush=True)
    try:
        while not stop.wait(0.3):
            pass
    finally:
        ag.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
