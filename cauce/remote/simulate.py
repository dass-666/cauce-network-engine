"""SIMULACIÓN local de coordinador + agente: dos procesos en la misma máquina, por 127.0.0.1.

Qué demuestra: que el protocolo, la autorización, la lista blanca, los límites y el archivo de
resultados funcionan de extremo a extremo entre dos procesos separados.

Qué NO demuestra: nada sobre Tailscale, sobre otro domicilio ni sobre la IP de salida real a internet.
El «servidor propio» es el servidor de laboratorio en 127.0.0.1, así que la IP «de salida» que informa
es 127.0.0.1 por construcción.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable

from ..labserver import LabServer
from ..tokens import TokenStore
from .coordinator import Coordinator, CoordinatorError, NodeClient, render_report


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(out_dir: str) -> int:
    tmp = tempfile.mkdtemp(prefix="cauce-remote-sim-")
    node_dir, coord_dir = os.path.join(tmp, "nodo"), os.path.join(tmp, "msi")
    os.makedirs(node_dir)
    lab = LabServer(port=0).start()
    port = _free_port()
    base = f"http://127.0.0.1:{lab.port}"
    cfg = {
        "node_id": "sim-nodo", "listen": {"host": "127.0.0.1", "port": port}, "data_dir": node_dir,
        "targets": {
            "lab-ok": {"kind": "http_get", "url": base + "/ok", "return_body_bytes": 200},
            # E27: servicio propio declarado; un 429 bloquea ESE servicio en toda la flota, no los demás destinos
            "lab-limite": {"kind": "http_get", "url": f"http://localhost:{lab.port}/limit", "service": "lab-limitado"},  # otro equipo (clave) que 127.0.0.1
            "lab-tcp": {"kind": "tcp_connect", "address": f"127.0.0.1:{lab.port}"},
            "lab-dns": {"kind": "dns_resolve", "host": "localhost"},
        },
        "egress_check": {"url": base + "/ip"},
        "limits": {"min_interval_per_target_s": 0.0, "block_cooldown_s": 30.0},
    }
    cfg_path = os.path.join(tmp, "nodo.json")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    store = TokenStore(os.path.join(node_dir, "tokens.dat"))
    rec, token = store.create("msi")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        [os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))] +
        ([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else [])))
    proc = subprocess.Popen([sys.executable, "-m", "cauce.remote", "agent", "--config", cfg_path], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    checks: list[dict[str, Any]] = []

    def check(name: str, fn: Callable[[], Any]) -> None:
        try:
            detail = fn()
            checks.append({"check": name, "ok": True, "detail": str(detail or "")})
        except Exception as e:   # una comprobación fallida no detiene las demás
            checks.append({"check": name, "ok": False, "detail": f"{e.__class__.__name__}: {e}"})

    def expect_error(code: str, fn: Callable[[], Any]) -> str:
        try:
            fn()
        except CoordinatorError as e:
            if e.code != code:
                raise AssertionError(f"se esperaba {code}, llegó {e.code}")
            return f"rechazado con {e.status} {e.code}"
        raise AssertionError(f"se esperaba {code}, pero se aceptó")

    try:
        url = f"http://127.0.0.1:{port}"
        probe = NodeClient(url, token, timeout=2.0)
        deadline = time.time() + 30
        while True:
            try:
                probe.call("GET", "/ping", auth=False)
                break
            except CoordinatorError:
                if proc.poll() is not None or time.time() > deadline:
                    print("El agente no arrancó:\n" + (proc.stdout.read() if proc.stdout else ""), file=sys.stderr)
                    return 1
                time.sleep(0.2)
        co = Coordinator(coord_dir)
        # E27.1: solo ejecutan los nodos con domicilio autorizado, y solo a servicios con límites declarados
        co.locations.add("sim-casa", "Domicilio simulado", "Titular ficticio", "simulación local", ["*"])
        for svc in ("127.0.0.1", "lab-limitado"):
            co.guard.set_limits(svc, {"per_minute": 600, "min_interval_s": 0.0, "max_concurrent": 16,
                                      "block_pause_s": 900.0}, "simulación local", "simulación")
        co.registry.add("sim-nodo", url, token, location_id="sim-casa")
        sweep = co.sweep()
        jobs = {j["result"]["target"]: j["result"] for j in sweep["nodes"][0]["jobs"] if "result" in j}
        client = NodeClient(url, token)

        def c_separate():
            assert proc.pid != os.getpid()
            return f"agente pid {proc.pid}, coordinador pid {os.getpid()}"

        def c_online():
            c = sweep["nodes"][0]["check"]
            assert c["state"] == "online", c
            return f"online, {c['rtt_ms']} ms"

        def c_get():
            r = jobs["lab-ok"]
            assert r["ok"] and r["http"]["status"] == 200 and r["link"]["local_ip"] == "127.0.0.1", r
            return f"HTTP 200, {r['latency_ms']['total']} ms, IP local {r['link']['local_ip']}"

        def c_egress():
            r = jobs["lab-tcp"]["link"]
            assert r["egress_source"] == "egress_check" and r["egress_ip"] == "127.0.0.1", r
            assert not r["egress_verified"], "una IP no pública nunca cuenta como salida a internet verificada"
            return "el servidor de laboratorio vio 127.0.0.1; por no ser pública queda como NO verificada"

        def c_block():
            r = jobs["lab-limite"]
            assert r["outcome"] == "blocked_by_target" and r["http"]["status"] == 429, r
            hits = sum(1 for q in lab.requests if q["path"].startswith("/limit"))
            # E27: el coordinador ya lo bloquea para TODA la flota antes de llegar al nodo
            msg = expect_error("service_restricted", lambda: co.run("sim-nodo", "lab-limite"))
            assert sum(1 for q in lab.requests if q["path"].startswith("/limit")) == hits, "se volvió a llamar al destino"
            return f"429 registrado; segunda petición {msg} sin tocar el destino"

        def c_no_proxy():
            a = expect_error("unsupported_field", lambda: client.call("POST", "/jobs", {"target": "lab-ok", "url": "http://example.com/"}))
            b = expect_error("unknown_target", lambda: client.call("POST", "/jobs", {"target": "http://example.com/"}))
            c = expect_error("unsupported_field", lambda: client.call("POST", "/jobs", {"target": "lab-ok", "headers": {"X": "1"}}))
            return f"url: {a}; destino libre: {b}; cabeceras: {c}"

        def c_only_get():
            methods = {q["method"] for q in lab.requests}
            assert methods == {"GET"}, methods
            return f"métodos recibidos por el servicio: {sorted(methods)}"

        def c_auth():
            a = expect_error("unauthorized", lambda: NodeClient(url, "cr1.00000000." + "x" * 43).call("GET", "/info"))
            b = expect_error("unauthorized", lambda: client.call("GET", "/info", auth=False))
            return f"credencial falsa: {a}; sin credencial: {b}"

        def c_replay():
            n = len(lab.requests)
            r1 = co.run("sim-nodo", "lab-ok", request_id="repeticion-0001")
            r2 = co.run("sim-nodo", "lab-ok", request_id="repeticion-0001")
            assert r2["result"]["replayed"] and r2["result"]["seq"] == r1["result"]["seq"], r2
            assert len(lab.requests) == n + 1, "el destino recibió la consulta dos veces"
            return "misma respuesta, una sola consulta al destino"

        def c_results():
            got = co.fetch_results("sim-nodo")
            assert got["last_seq"] >= 4 and len(got["results"]) == got["last_seq"], got
            with open(os.path.join(coord_dir, "results.jsonl"), encoding="utf-8") as fh:
                stored = [json.loads(x) for x in fh]
            assert len(stored) >= 4
            return f"{got['last_seq']} resultados en el nodo, {len(stored)} archivados en el coordinador"

        def c_audit():
            from ..audit import verify_file
            ok1, _ = verify_file(os.path.join(node_dir, "node-audit.jsonl"))
            ok2, _ = verify_file(os.path.join(coord_dir, "coordinator-audit.jsonl"))
            assert ok1 and ok2
            return "cadenas de hashes íntegras en nodo y coordinador"

        def c_revoke():
            TokenStore(os.path.join(node_dir, "tokens.dat")).revoke(rec["id"])
            msg = expect_error("token_revoked", lambda: client.call("GET", "/info"))
            st = co.check("sim-nodo")["state"]
            assert st == "unauthorized", st
            return f"revocada desde otro proceso con el agente en marcha: {msg}; estado en el coordinador: {st}"

        for name, fn in [
            ("Agente y coordinador son procesos distintos", c_separate),
            ("El coordinador ve el nodo disponible y mide la latencia", c_online),
            ("Consulta GET de solo lectura con evidencia de IP local", c_get),
            ("Se consulta el servidor propio, y una IP no pública no se da por verificada", c_egress),
            ("Un 429 del destino detiene las consultas (sin reintentos)", c_block),
            ("No es un proxy: rechaza direcciones, destinos libres y cabeceras", c_no_proxy),
            ("El servicio solo recibió peticiones GET", c_only_get),
            ("Sin credencial válida no hay acceso", c_auth),
            ("Una petición repetida no se ejecuta dos veces", c_replay),
            ("Los resultados quedan en el nodo y en el coordinador", c_results),
            ("Registros de auditoría íntegros", c_audit),
            ("La revocación de la credencial se aplica sin reiniciar el agente", c_revoke),
        ]:
            check(name, fn)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        lab.stop()
    ok = all(c["ok"] for c in checks)
    os.makedirs(out_dir, exist_ok=True)
    lines = [render_report(sweep, simulated=True), "## Comprobaciones de la simulación", "",
             "| Comprobación | Resultado | Detalle |", "|---|---|---|"]
    lines += [f"| {c['check']} | {'correcto' if c['ok'] else 'FALLO'} | {c['detail']} |" for c in checks]
    lines += ["", f"Plataforma: {sys.platform}, Python {sys.version.split()[0]}. "
              "Todo lo anterior es SIMULACIÓN local; ver docs/NODO_REMOTO.md para lo pendiente de prueba física.", ""]
    path = os.path.join(out_dir, "nodo-remoto-simulacion.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    with open(os.path.join(out_dir, "nodo-remoto-simulacion.json"), "w", encoding="utf-8") as fh:
        json.dump({"simulated": True, "ok": ok, "checks": checks, "sweep": sweep}, fh, indent=2, ensure_ascii=False, default=str)
    for c in checks:
        print(f"[{'OK' if c['ok'] else 'FALLO'}] {c['check']}: {c['detail']}")
    print(f"\nSIMULACIÓN {'superada' if ok else 'CON FALLOS'}. Informe: {os.path.abspath(path)}")
    return 0 if ok else 1
