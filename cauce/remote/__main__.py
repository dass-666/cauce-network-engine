"""Línea de órdenes de los nodos remotos: ``python -m cauce.remote <orden>``.

En el EQUIPO REMOTO (nodo):
  agent --config nodo.json          Arranca el agente (127.0.0.1 o IP de Tailscale; nunca 0.0.0.0).
  token create --name msi           Crea la credencial read para el coordinador (se muestra una sola vez).
  token list | token revoke <id>    Consulta o revoca credenciales (el agente en marcha lo aplica solo).

En la MSI (coordinador):
  node add --id casa2 --url http://100.x.y.z:8790    Registra un nodo (pide la credencial sin mostrarla).
  node list | node remove <id>
  check [id ...]                    Disponibilidad, latencia y estado de los nodos.
  run <id> <destino>                Pide una consulta de la lista blanca del nodo.
  sweep [--out DIR]                 Comprueba todos los nodos y ejecuta una vez cada destino; informe opcional.
  results <id> [--since N]          Recupera resultados guardados en el nodo.

En cualquiera de los dos:
  simulate [--out DIR]              SIMULACIÓN local con dos procesos por 127.0.0.1 (no prueba Tailscale).
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import signal
import sys
import threading
import time

from ..salud_auth import SaludAuthError as _SaludError
from ..tokens import TokenError, TokenStore
from . import DEFAULT_NODE_PORT
from .coordinator import Coordinator, CoordinatorError, render_report
from .netcheck import AddressError
from .nodeconfig import NodeConfigError, default_node_data_dir, load


def _print_json(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def _node_dir(a) -> str:
    if getattr(a, "config", None):
        return load(a.config)["data_dir"]
    return a.data_dir or default_node_data_dir()


def _cmd_agent(a) -> int:
    from .agent import NodeAgent
    cfg = load(a.config, {"data_dir": a.data_dir} if a.data_dir else None)
    agent = NodeAgent(cfg)
    if not agent.tokens.list():
        print("AVISO: no hay ninguna credencial creada; el agente rechazará todas las consultas. "
              "Cree una con: python -m cauce.remote token create --name msi --config <archivo>", file=sys.stderr)
    stop = threading.Event()
    for sig in (signal.SIGINT, getattr(signal, "SIGTERM", signal.SIGINT)):
        try:
            signal.signal(sig, lambda *_: stop.set())
        except (ValueError, OSError):
            pass
    agent.start()
    print(f"Agente '{agent.node_id}' escuchando en http://{agent.host}:{agent.port} "
          f"(equipos autorizados: {', '.join(sorted(agent.peers))}; destinos: {', '.join(sorted(agent.targets))}). "
          "Ctrl+C para cerrar.", flush=True)
    try:
        while not stop.wait(0.5):
            pass
    finally:
        agent.stop()
    return 0


def _cmd_token(a) -> int:
    d = _node_dir(a)
    os.makedirs(d, exist_ok=True)
    store = TokenStore(os.path.join(d, "tokens.dat"))
    if a.tcmd == "create":
        rec, token = store.create(a.name)
        if a.out:
            from ..secrets_store import write_secret
            write_secret(a.out, token)
            print(f"Credencial {rec['id']} ({rec['name']}) guardada en {a.out} (protegida para este usuario; no se muestra).")
        else:
            print(f"Credencial {rec['id']} ({rec['name']}, read). Cópiela ahora; no se volverá a mostrar:\n{token}")
    elif a.tcmd == "list":
        st = store.status()
        if st["locked"]:
            print(f"*** ALMACÉN BLOQUEADO ({st['locked']}): el agente rechaza todas las credenciales ***")
        for t in store.list():
            print(f"{t['id']}  {t['name']:<20} {t['scope']:<6} {'REVOCADA' if t['revoked_at'] else 'activa'}")
    else:
        rec = store.revoke(a.token_id)
        print(f"Credencial {rec['id']} ({rec['name']}) revocada y verificada en disco. El agente la rechaza desde la próxima petición.")
    return 0


def _cmd_salud(a) -> int:
    """E29 · Credenciales INDIVIDUALES de salud en ESTE equipo (cifradas; el secreto nunca se muestra)."""
    from .. import salud_auth
    d = _node_dir(a)
    if a.scmd == "importar":
        with open(a.archivo, encoding="utf-8") as fh:
            ent = json.load(fh)
        if ent.get("schema") != "cauce.salud.entrega/1" or set(ent) - {"schema", "id", "secreto", "domicilio", "url_servicio"}:
            raise salud_auth.SaludAuthError("entrega_invalida", "El archivo no es una entrega de credencial de salud")
        if ent.get("url_servicio"):
            salud_auth.comprobar_url_servicio(ent["url_servicio"])
        p = salud_auth.guardar_credencial(d, ent["id"], ent["secreto"])
        if ent.get("url_servicio"):
            salud_auth.guardar_servicio(d, ent["id"], ent["url_servicio"])
        print(f"Credencial {ent['id']} instalada cifrada en {p} (no se muestra).")
        if not a.conservar:
            try:
                n = os.path.getsize(a.archivo)
                with open(a.archivo, "r+b") as fh:       # sobrescribe antes de borrar (mejor esfuerzo; ver el procedimiento)
                    fh.write(b"\0" * n)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.remove(a.archivo)
                print("Archivo de entrega sobrescrito y borrado.")
            except OSError as e:
                print(f"AVISO: no se pudo borrar el archivo de entrega ({e.__class__.__name__}); bórrelo a mano.", file=sys.stderr)
    elif a.scmd == "estado":
        ids = salud_auth.credenciales_instaladas(d)
        print("Credenciales de salud instaladas: " + (", ".join(ids) if ids else "ninguna"))
    else:
        print("Credencial borrada de este equipo." if salud_auth.borrar_credencial(d, a.id) else "Esa credencial no estaba instalada.")
    return 0


def _read_token(a) -> str:
    if a.token_file:
        with open(a.token_file, "rb") as fh:
            raw = fh.read()
        if raw.startswith(b"CAUCE-"):
            from ..secrets_store import read_secret
            return read_secret(a.token_file).strip()
        return raw.decode("utf-8").strip()
    return getpass.getpass("Credencial del nodo (cr1....; no se muestra al escribir): ").strip()


def _show_check(c: dict) -> None:
    print(f"{c['node_id']:<16} {c['state']:<13} rtt={c['rtt_ms']} ms  destinos={','.join(c['targets']) or '-'}"
          + (f"  [{c['detail']}]" if c["detail"] else ""))


def _show_job(rec: dict) -> None:
    r = rec["result"]
    link = r.get("link") or {}
    iface = (link.get("interface") or {}).get("name")
    print(f"{r['node_id']}/{r['target']} ({r['kind']}): {r['outcome']} — {r['detail']}")
    print(f"  latencia en el nodo: {r['latency_ms']}  ida y vuelta MSI↔nodo: {rec['round_trip_ms']} ms  seq={r.get('seq')}")
    if r.get("http"):
        h = r["http"]
        print(f"  HTTP {h['status']} {h.get('content_type')}  bytes={h['bytes_read']}  sha256={h.get('sha256')}")
    if link:
        print(f"  enlace: IP local {link.get('local_ip')} → {link.get('remote_ip')}:{link.get('remote_port')}  "
              f"interfaz: {iface or 'no identificada'}")
        print(f"  salida a internet: {link.get('egress_ip') or 'desconocida'}  verificada: "
              f"{'sí' if link.get('egress_verified') else 'NO'} — {link.get('egress_note')}")
        if link.get("via_tailscale"):
            print("  AVISO: la consulta salió por la IP de Tailscale del nodo, no por su conexión de internet.")


def _cmd_coordinator(a) -> int:
    co = Coordinator(a.data_dir)
    if a.cmd == "node":
        if a.ncmd == "add":
            rec = co.registry.add(a.id, a.url, _read_token(a), a.note or "")
            print(f"Nodo {rec['id']} registrado en {rec['url']} (credencial {rec['token_id']}, guardada con {rec['token_storage']}).")
            _show_check(co.check(a.id))
        elif a.ncmd == "list":
            for n in co.registry.list():
                print(f"{n['id']:<16} {n['url']:<28} credencial={n['token_id']}  {n.get('note', '')}")
        else:
            co.registry.remove(a.id)
            print(f"Nodo {a.id} eliminado del registro. Revoque también su credencial en el nodo (token revoke).")
        return 0
    if a.cmd == "check":
        ids = a.ids or [n["id"] for n in co.registry.list()]
        states = [co.check(i) for i in ids]
        for c in states:
            _show_check(c)
        return 0 if states and all(c["state"] == "online" for c in states) else 1
    if a.cmd == "run":
        rec = co.run(a.id, a.target)
        _print_json(rec) if a.json else _show_job(rec)
        return 0 if rec["result"]["ok"] else 1
    if a.cmd == "results":
        _print_json(co.fetch_results(a.id, a.since))
        return 0
    if a.cmd == "sweep":
        sw = co.sweep(a.ids or None)
        for e in sw["nodes"]:
            _show_check(e["check"])
            for j in e["jobs"]:
                if "error" in j:
                    print(f"  {j['error']['target']}: NO EJECUTADO ({j['error']['code']}: {j['error']['message']})")
                else:
                    _show_job(j)
        if a.out:
            os.makedirs(a.out, exist_ok=True)
            with open(os.path.join(a.out, "nodos-remotos.json"), "w", encoding="utf-8") as fh:
                json.dump(sw, fh, indent=2, ensure_ascii=False, default=str)
            with open(os.path.join(a.out, "nodos-remotos.md"), "w", encoding="utf-8") as fh:
                fh.write(render_report(sw, simulated=False))
            print(f"Informe: {os.path.abspath(a.out)}/nodos-remotos.md")
        return 0
    return 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cauce.remote", description="Nodos remotos de Cauce Network Engine")
    ap.add_argument("--data-dir", help="Carpeta de datos (del nodo o del coordinador, según la orden)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("agent")
    p.add_argument("--config", required=True)
    p = sub.add_parser("token")
    ts = p.add_subparsers(dest="tcmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="Configuración del nodo (para localizar su carpeta de datos)")
    tp = ts.add_parser("create", parents=[common])
    tp.add_argument("--name", required=True, help="Quién la usará, p. ej. msi")
    tp.add_argument("--out", help="Guardarla protegida en un archivo en vez de mostrarla")
    ts.add_parser("list", parents=[common])
    tp = ts.add_parser("revoke", parents=[common])
    tp.add_argument("token_id")
    p = sub.add_parser("salud")
    ss = p.add_subparsers(dest="scmd", required=True)
    sc = argparse.ArgumentParser(add_help=False)
    sc.add_argument("--config", help="Configuración del nodo (para localizar su carpeta de datos)")
    sp = ss.add_parser("importar", parents=[sc])
    sp.add_argument("archivo", help="Entrega generada en la MSI (cauce.salud.entrega/1)")
    sp.add_argument("--conservar", action="store_true", help="No borrar el archivo de entrega")
    ss.add_parser("estado", parents=[sc])
    sp = ss.add_parser("borrar", parents=[sc])
    sp.add_argument("id")
    p = sub.add_parser("node")
    ns = p.add_subparsers(dest="ncmd", required=True)
    np_ = ns.add_parser("add")
    np_.add_argument("--id", required=True)
    np_.add_argument("--url", required=True, help=f"http://<IP de Tailscale del nodo>:{DEFAULT_NODE_PORT}")
    np_.add_argument("--token-file", help="Archivo con la credencial (si se omite, se pide sin mostrarla)")
    np_.add_argument("--note")
    ns.add_parser("list")
    np_ = ns.add_parser("remove")
    np_.add_argument("id")
    p = sub.add_parser("check")
    p.add_argument("ids", nargs="*")
    p = sub.add_parser("run")
    p.add_argument("id")
    p.add_argument("target")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("results")
    p.add_argument("id")
    p.add_argument("--since", type=int, default=0)
    p = sub.add_parser("sweep")
    p.add_argument("ids", nargs="*")
    p.add_argument("--out")
    p = sub.add_parser("simulate")
    p.add_argument("--out", default="reports")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "agent":
            return _cmd_agent(a)
        if a.cmd == "token":
            return _cmd_token(a)
        if a.cmd == "salud":
            return _cmd_salud(a)
        if a.cmd == "simulate":
            from .simulate import run
            return run(a.out)
        return _cmd_coordinator(a)
    except (NodeConfigError, AddressError) as e:
        print(f"Configuración del nodo no válida: {e}", file=sys.stderr)
        return 2
    except _SaludError as e:
        print(f"Credencial de salud: {e.code}: {e.message}", file=sys.stderr)
        return 4
    except TokenError as e:
        print(f"Credenciales: {e.code}: {e.message}", file=sys.stderr)
        return 4
    except CoordinatorError as e:
        extra = f" {e.extra}" if e.extra else ""
        print(f"Error ({e.code}): {e.message}{extra}", file=sys.stderr)
        return 3
    except OSError as e:
        print(f"Error de sistema: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
