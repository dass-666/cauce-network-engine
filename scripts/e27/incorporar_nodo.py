"""E27 · Incorporar un domicilio/nodo a Cauce de forma repetible y reversible.

Se ejecuta EN EL EQUIPO DEL NODO, por su administrador, con su permiso. No instala nada, no abre puertos, no toca el
cortafuegos, ni las rutas, ni los controladores, y no consulta destinos que no estén en su propia lista blanca.

  comprobar     requisitos: Python, Tailscale (solo lee su IP), adaptadores detectados (sin IP pública)
  configurar    genera la configuración del nodo (domicilio, conexiones declaradas, destinos propios) y la valida
  diagnosticar  una medición por conexión declarada con su sonda (solo destinos de la lista blanca)
  version       versión y capacidades del agente de esta copia (para decidir si actualizar)
  retirar       revoca TODAS las credenciales locales y aparta la configuración; conserva resultados y auditoría
  restaurar     vuelve a la configuración anterior guardada (la credencial hay que crearla de nuevo)

Ejemplos:
  python scripts/e27/incorporar_nodo.py comprobar
  python scripts/e27/incorporar_nodo.py configurar --nodo casa-ronaldo-pc --domicilio casa-ronaldo \
      --nombre-domicilio "Casa de Ronaldo" --coordinador 100.64.0.10 --escuchar 100.64.0.20 \
      --destino eco=https://cauce-eco.ejemplo.workers.dev/CLAVE/ip \
      --conexion cable:principal:ethernet:"ISP A" --conexion telefono:respaldo:tether:"ISP B" --continuidad
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import platform
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from cauce.remote import nodeconfig  # noqa: E402
from cauce.remote.nodeconfig import NodeConfigError  # noqa: E402

CONFIG = "nodo.json"
MIN_PY = (3, 11)


def _dir(a) -> str:
    return a.carpeta or nodeconfig.default_node_data_dir()


def _cfg_path(a) -> str:
    return os.path.join(_dir(a), CONFIG)


def _tailscale_ip() -> tuple[str | None, str]:
    exe = shutil.which("tailscale")
    if not exe:
        return None, "no_instalado"
    try:
        out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=8).stdout.strip().splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return None, "no_responde"
    ip = out[0].strip() if out else None
    ok = bool(ip) and ipaddress.ip_address(ip) in ipaddress.ip_network("100.64.0.0/10")
    return (ip, "conectado") if ok else (None, "sin_ip")


def comprobar(a, interfaces=None, ts=None) -> dict:
    from cauce.remote.probes import system_interfaces
    ifs = interfaces if interfaces is not None else system_interfaces()
    ts_ip, ts_st = ts if ts is not None else _tailscale_ip()
    py_ok = sys.version_info[:2] >= MIN_PY
    adapt = [{"nombre": i["name"], "tipo": i["kind"], "con_ipv4": bool(i.get("ips")), "con_puerta": bool(i.get("gateway"))}
             for i in ifs if i.get("kind") not in ("loopback", "virtual")]
    # misma puerta de enlace en dos adaptadores = mismo router: NO son dos proveedores
    puertas: dict[str, list[str]] = {}
    for i in ifs:
        if i.get("gateway"):
            puertas.setdefault(i["gateway"], []).append(i["name"])
    mismo_router = [v for v in puertas.values() if len(v) > 1]
    faltas = ([] if py_ok else [f"Python {MIN_PY[0]}.{MIN_PY[1]} o superior"]) + \
             ([] if ts_st == "conectado" else [f"Tailscale ({ts_st}); instálalo/conéctalo TÚ si procede"]) + \
             ([] if adapt else ["ningún adaptador de red detectado"])
    return {"schema": "cauce.incorporar/1", "equipo": platform.system(), "python": platform.python_version(),
            "python_ok": py_ok, "tailscale": {"estado": ts_st, "ip": ts_ip}, "adaptadores": adapt,
            "mismo_router": mismo_router, "listo": not faltas, "faltas": faltas,
            "nota": "No se ha instalado ni cambiado nada. Ninguna IP pública se deduce ni se publica."}


def _conexion(txt: str, n: int, sonda: str) -> dict:
    p = txt.split(":", 3)
    if len(p) < 3:
        raise NodeConfigError(f"--conexion '{txt}': formato id:rol:tipo[:proveedor declarado]")
    lid, rol, tipo = p[0], p[1], p[2]
    return {"id": lid, "name": lid, "role": rol, "provider": p[3] if len(p) > 3 else "sin_declarar",
            "match": {"kind": tipo}, "probe": sonda}


def configurar(a) -> dict:
    destinos = {}
    for d in a.destino or []:
        nom, _, url = d.partition("=")
        if not url:
            raise NodeConfigError(f"--destino '{d}': formato nombre=https://servicio-propio/...")
        destinos[nom] = {"kind": "http_get", "url": url}
    if not destinos:
        raise NodeConfigError("hace falta al menos un --destino propio (la sonda de las conexiones)")
    sonda = next(iter(destinos))
    links = [_conexion(c, i, sonda) for i, c in enumerate(a.conexion or [])] or None
    for ln in links or []:
        for m in a.mac or []:
            lid, _, mac = m.partition("=")
            if lid == ln["id"]:
                ln["match"] = {"mac": mac}
    cfg = {"node_id": a.nodo, "listen": {"host": a.escuchar, "port": a.puerto}, "allowed_peers": a.coordinador or [],
           "targets": destinos, "location": {"id": a.domicilio, "name": a.nombre_domicilio or a.domicilio},
           "links": links, "continuity": {"enabled": bool(a.continuidad)}, "data_dir": _dir(a)}
    if a.eco:
        cfg["egress_check"] = {"url": a.eco}
    nodeconfig.validate(nodeconfig._merge(nodeconfig.DEFAULTS, cfg))   # falla antes de escribir nada
    os.makedirs(_dir(a), exist_ok=True)
    p = _cfg_path(a)
    copia = None
    if os.path.exists(p):
        copia = p + time.strftime(".%Y%m%d-%H%M%S.anterior")
        shutil.copy2(p, copia)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    return {"configuracion": p, "copia_anterior": copia, "conexiones": [ln["id"] for ln in links or []],
            "siguiente": [f"python -m cauce.remote token create --name coordinador --config {p}",
                          f"python -m cauce.remote agent --config {p}",
                          "En el coordinador: alta del domicilio (con autorización) y del nodo en «Conexiones»."]}


def diagnosticar(a, interfaces=None) -> dict:
    """Una medición por conexión declarada: su sonda (destino PROPIO de la lista blanca) enlazada a la IP del adaptador
    que la sostiene. No cambia rutas: si el adaptador no tiene IP, la conexión consta sin enlace y no se mide."""
    from cauce.remote import probes
    from cauce.remote.links import resolve
    cfg = nodeconfig.load(_cfg_path(a))
    ifs = interfaces if interfaces is not None else probes.system_interfaces()
    out = []
    for spec in cfg.get("links") or []:
        itf = resolve(spec, ifs)
        ip = next(iter((itf or {}).get("ips") or []), None)
        fila = {"conexion": spec["id"], "rol": spec["role"], "proveedor_declarado": spec["provider"],
                "adaptador": (itf or {}).get("name")}
        if not ip:
            out.append({**fila, "estado": "sin_enlace", "motivo": "ningún adaptador con IPv4 coincide con lo declarado"})
            continue
        t = cfg["targets"][spec["probe"]]
        if t["kind"] == "tcp_connect":
            r = probes.tcp_connect(t["address"], 5.0, None, source_ip=ip)
        else:
            r = probes.http_query(t["url"], "GET" if t["kind"] == "http_get" else "HEAD", 5.0, 0, None, None,
                                  source_ip=ip)
        ok = r.get("outcome") == "ok"
        out.append({**fila, "estado": "disponible" if ok else "sin_internet", "resultado": r.get("outcome"),
                    "socket_salio_por_la_conexion": ((r.get("link") or {}).get("local_ip") == ip) if ok else None,
                    "ms": (r.get("latency_ms") or {}).get("total")})
    return {"nodo": cfg["node_id"], "domicilio": cfg.get("location"), "conexiones": out,
            "nota": "Que un adaptador tenga enlace no prueba internet; la salida pública solo la demuestra el eco propio."}


def version(a) -> dict:
    from cauce.remote import agent
    import subprocess as sp
    try:
        commit = sp.run(["git", "-C", ROOT, "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                        timeout=5).stdout.strip() or None
    except OSError:
        commit = None
    return {"commit": commit, "capacidades": list(getattr(agent, "FEATURES", [])),
            "actualizar": "Lo hace el administrador del nodo: detener el agente, `git pull` (o copiar el paquete "
                          "revisado), `comprobar`, arrancar. Nada se actualiza solo."}


def retirar(a) -> dict:
    from cauce.tokens import TokenStore
    d = _dir(a)
    revocadas = []
    tk = os.path.join(d, "tokens.dat")
    if os.path.exists(tk):
        st = TokenStore(tk)
        for t in st.list():
            if not t.get("revoked_at"):
                st.revoke(t["id"])
                revocadas.append(t["id"])
    p = _cfg_path(a)
    apartada = None
    if os.path.exists(p):
        apartada = p + time.strftime(".%Y%m%d-%H%M%S.retirada")
        os.replace(p, apartada)
    return {"credenciales_revocadas": revocadas, "configuracion_apartada": apartada,
            "conservado": "results.jsonl, node-audit.jsonl y access.jsonl (evidencia)",
            "falta_en_el_coordinador": "Revocar el nodo en «Conexiones» (borra su credencial allí)."}


def restaurar(a) -> dict:
    d = _dir(a)
    cands = sorted(f for f in os.listdir(d) if f.startswith(CONFIG + ".") and f.endswith((".anterior", ".retirada")))
    if not cands:
        return {"restaurada": None, "motivo": "no hay ninguna configuración anterior guardada"}
    src = os.path.join(d, cands[-1])
    nodeconfig.load(src)                       # solo se restaura algo válido
    p = _cfg_path(a)
    if os.path.exists(p):
        shutil.copy2(p, p + time.strftime(".%Y%m%d-%H%M%S.anterior"))
    shutil.copy2(src, p)
    return {"restaurada": src, "siguiente": "Crear una credencial nueva (las anteriores se revocaron al retirar)."}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--carpeta", help="carpeta de datos del nodo (por defecto la del agente)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("comprobar")
    c = sub.add_parser("configurar")
    c.add_argument("--nodo", required=True)
    c.add_argument("--domicilio", required=True)
    c.add_argument("--nombre-domicilio")
    c.add_argument("--escuchar", default="127.0.0.1", help="IP de Tailscale del nodo (100.x) o 127.0.0.1")
    c.add_argument("--puerto", type=int, default=nodeconfig.DEFAULT_NODE_PORT)
    c.add_argument("--coordinador", action="append", help="IP de Tailscale del coordinador autorizado")
    c.add_argument("--destino", action="append", help="nombre=https://servicio-PROPIO/... (lista blanca)")
    c.add_argument("--conexion", action="append", help="id:rol:tipo[:proveedor declarado]")
    c.add_argument("--mac", action="append", help="id=AA:BB:..: reconocer la conexión por su MAC")
    c.add_argument("--eco", help="URL del servicio eco PROPIO para observar la salida pública")
    c.add_argument("--continuidad", action="store_true")
    for n in ("diagnosticar", "version", "retirar", "restaurar"):
        sub.add_parser(n)
    a = ap.parse_args(argv)
    fn = {"comprobar": comprobar, "configurar": configurar, "diagnosticar": diagnosticar, "version": version,
          "retirar": retirar, "restaurar": restaurar}[a.cmd]
    try:
        r = fn(a)
    except (NodeConfigError, OSError, ValueError) as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0 if r.get("listo", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
