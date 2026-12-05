"""E14 · Comprobación de COMPATIBILIDAD de la combinación instalada (solo lee; no cambia nada, no ejecuta consultas).

Uso (con E14 iniciada):  python compatibilidad_e14.py [--json ruta]
Comprueba, sin repetir pruebas funcionales:
  1. Los commits instalados coinciden con versiones_e14.json y con lo publicado en GitHub (sin cambios locales).
  2. Cada motor responde y las versiones son las esperadas.
  3. Los contratos que se usan entre sí existen en la versión instalada: Monitor ↔ Network Engine (estado de lectura,
     recuperación, continuidad, nodos remotos, credencial emisora) y Forms ↔ Network Engine (sesión registrada con
     «network_gate», credencial temporal del puesto).
  4. El coordinador de nodos remotos está en el commit fijado y el publicador late.
  5. Valores por omisión seguros: consultas de continuidad y de nodos PAUSADAS, rotación apagada, simulación declarada.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

AQUI = Path(__file__).resolve().parent
HOME = Path(os.environ.get("USERPROFILE") or Path.home())
LAB = Path(os.environ.get("CAUCE_E14_LAB") or HOME / "cauce-lab-e14")
COORD = Path(os.environ.get("CAUCE_NODOS_COORDINADOR") or LAB / "nodos-coordinador")   # componente instalado por E14
RES: list[tuple[str, str, str]] = []
NE = "http://127.0.0.1:9380"


def ver(estado: str, nombre: str, detalle: str = "") -> None:
    RES.append((estado, nombre, detalle))
    print(f"  [{estado}] {nombre}" + (f" — {detalle}" if detalle else ""), flush=True)


def git(args: list[str], cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=60).stdout.strip()


def http(url: str, token: str | None = None, metodo: str = "GET", cuerpo=None, timeout: float = 15):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    r = urllib.request.Request(url, method=metodo, headers=h, data=None if cuerpo is None else json.dumps(cuerpo).encode())
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=timeout) as x:
            raw = x.read() or b"null"
            try:
                return x.status, json.loads(raw)
            except ValueError:
                return x.status, None             # no es JSON (p. ej. la página de Forms): basta el estado
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None
    except OSError as e:
        return 0, str(e)


def main() -> int:
    sys.path.insert(0, str(LAB / "network-engine"))
    estado = json.loads((LAB / "estado.json").read_text("utf-8"))
    vers = json.loads((AQUI / "versiones_e14.json").read_text("utf-8"))
    inst = estado["resultados"]["instalacion"]["commits"]
    print("1. Commits instalados")
    ne_head = git(["rev-parse", "HEAD"], AQUI.parents[1])
    ver("OK" if inst["network_engine"] == ne_head else "FALLA", "Network Engine instalado = rama local",
        f"{inst['network_engine'][:7]} / {ne_head[:7]}")
    ver("OK" if not git(["status", "--short"], AQUI.parents[1]) else "AVISO", "Network Engine sin cambios locales sin guardar")
    for k, nombre in (("monitor", "Monitor"), ("forms", "Forms")):
        ver("OK" if inst[k] == vers[k]["commit"] else "FALLA", f"{nombre} instalado = versiones_e14.json", inst[k][:7])
    for repo, k in (("cauce-network-engine", "network_engine"), ("Cauce-monitor-engine", "monitor"), ("CAUCE-UNIVERSAL-CONEXION", "forms")):
        # E24: cada componente se comprueba contra la rama que declara versiones_e14.json (antes se buscaba siempre
        # claude/project-thread-ftl439, que ya no es la de Monitor ni la de Network Engine). Basta con que el commit
        # instalado esté publicado DENTRO de esa rama (idéntico o anterior a su punta): la rama puede avanzar después.
        rama = (vers.get(k) or {}).get("rama") or "?"
        st, cmp_ = http(f"https://api.github.com/repos/dass-666/{repo}/compare/{urllib.parse.quote(rama, safe='')}...{inst[k]}")
        if st == 200 and isinstance(cmp_, dict):
            ver("OK" if cmp_.get("status") in ("identical", "behind") else "FALLA",
                f"{repo}: el commit instalado está publicado en {rama}", f"{inst[k][:7]} ({cmp_.get('status')})")
        else:
            ver("AVISO", f"{repo}: no se pudo consultar GitHub para {rama}", str(st))

    print("2. Motores y versiones")
    # E24: puertos de ESTA instalación (base de versiones_e14.json + desplazamiento), no los de E14 fijos: así la
    # comprobación sirve también para una instalación nueva aislada (+400).
    desp = int(os.environ.get("CAUCE_E10_DESPLAZAMIENTO") or 500)
    pb = vers.get("puertos") or {}
    global NE
    NE = f"http://127.0.0.1:{int(pb.get('network_engine', 8880)) + desp}"
    MON = f"http://127.0.0.1:{int(pb.get('monitor', 8100)) + desp}"
    FRM = f"http://127.0.0.1:{int(pb.get('forms', 8865)) + desp}"
    tok = None
    try:
        from cauce.secrets_store import read_secret
        tok = read_secret(str(LAB / "datos" / "network-engine" / "api.token"))
        rd = read_secret(str(LAB / "datos" / "monitor.token"))
    except Exception as e:  # noqa: BLE001
        ver("FALLA", "credenciales locales de Network Engine", type(e).__name__)
        return 1
    st, ping = http(f"{NE}/api/v1/ping")
    ver("OK" if st == 200 and ping["version"] == vers["network_engine"]["version"] else "FALLA", "Network Engine responde con la versión esperada",
        f"{ping.get('version') if isinstance(ping, dict) else ping} (esperada {vers['network_engine']['version']})")
    st, d = http(f"{NE}/api/v1/diagnostics", tok)
    modo = d.get("mode") if st == 200 else "?"
    ver("OK", f"modo de red: {modo}", "«simulated» = enlaces ficticios; «real» = mide este equipo")
    clave = estado["monitor_admin"]
    st, lg = http(f"{MON}/api/auth/login", None, "POST", {"username": "admin", "password": clave})
    mt = lg.get("token") if st == 200 else None
    if mt:
        st, r = http(f"{MON}/api/cauce/resumen", mt)
        mv = (r.get("monitor") or {}).get("version") if st == 200 else None
        ver("OK" if mv == vers["monitor"]["version"] else "FALLA", "Monitor responde con la versión esperada", f"{mv} (esperada {vers['monitor']['version']})")
    else:
        ver("FALLA", "Monitor responde (inicio de sesión)", str(st))
    fv = ""
    try:
        txt = (LAB / "forms" / "cauce_form_connector" / "__init__.py").read_text("utf-8")
        fv = txt.split("__version__ =")[1].split()[0].strip("\"'")
    except OSError:
        pass
    ver("OK" if fv == vers["forms"]["version"] else "FALLA", "Forms instalado con la versión esperada", f"{fv} (esperada {vers['forms']['version']})")
    st, _ = http(f"{FRM}/")
    ver("OK" if st in (200, 401, 403) else "FALLA", "Forms (puesto) escucha en su puerto", str(st))

    print("3. Contratos entre motores")
    st, c = http(f"{NE}/api/v1/status/connectivity", rd)
    ver("OK" if st == 200 and "recovery" in c and "phase" in c["recovery"] else "FALLA", "Monitor→NE: /status/connectivity con «recovery» (permiso read)")
    st, c = http(f"{NE}/api/v1/status/continuity", rd)
    ver("OK" if st == 200 and c.get("schema") == "cauce.continuity/1" else "FALLA", "Monitor→NE: /status/continuity (read)")
    st, nodos = http(f"{NE}/api/v1/status/remote-nodes", rd)
    ver("OK" if st == 200 and nodos.get("schema") == "cauce.remote-nodes/1" else "FALLA", "Monitor→NE: /status/remote-nodes (read)")
    st, c = http(f"{NE}/api/v1/management", rd)
    ver("OK" if st == 403 else "FALLA", "la credencial read NO llega a la pantalla de administración (403)", str(st))
    if mt:
        for ruta, nombre in (("/api/red/continuidad", "Monitor: /api/red/continuidad"), ("/api/red/nodos", "Monitor: /api/red/nodos")):
            st, r = http(MON + ruta, mt)
            ver("OK" if st == 200 and r.get("motor_responde") else "FALLA", nombre + " (lee de Network Engine)", str(st))
        st, p = http(f"{MON}/api/forms-puesto/seguro", mt)
        red = (p or {}).get("red") if st == 200 else None
        ver("OK" if red and red.get("credencial") == "entregada" else "AVISO", "Monitor→Forms: credencial temporal del motor entregada al puesto aislado",
            str(red.get("credencial") if red else st))
    st, m = http(f"{NE}/api/v1/management", tok)
    ses = (m.get("operations") or {}).get("sessions", []) if st == 200 else []
    ver("OK" if ses else "AVISO", "Forms→NE: sesión del puesto registrada", ", ".join(f"{x['label']} ({x['owner']})" for x in ses) or "sin sesión (¿puesto aislado cerrado?)")
    if ses:
        st, sv = http(f"{NE}/api/v1/sessions/{ses[0]['id']}", tok)
        g = (sv or {}).get("network_gate") if st == 200 else None
        ver("OK" if isinstance(g, dict) and "external_sends_allowed" in g else "FALLA", "Forms↔NE: la vista de la sesión lleva «network_gate»",
            f"permite envíos externos: {g.get('external_sends_allowed')} ({g.get('code')})" if g else str(st))

    print("4. Coordinador de nodos remotos (componente opcional instalado por E14)")
    fijado = (vers.get("coordinador_nodos") or {}).get("commit", "")
    try:
        inst_c = (COORD / ".commit").read_text("utf-8").strip()
    except OSError:
        inst_c = ""
    ver("OK" if inst_c and inst_c == fijado else "AVISO", f"coordinador instalado en el commit fijado ({fijado[:7]})",
        inst_c[:7] or "no instalado: Cauce funciona igual y la sección de nodos queda vacía")
    dc = LAB / "datos" / "nodos-coordinador"
    ver("OK" if (dc / "nodes.json").exists() or not inst_c else "AVISO", "datos del coordinador dentro de datos/ (entran en el respaldo)",
        "con registro de nodos" if (dc / "nodes.json").exists() else "sin nodos registrados")
    toks = list(dc.glob("node-*.token")) if dc.exists() else []
    claro = [t.name for t in toks if not t.read_bytes().startswith((b"CAUCE-DPAPI1", b"CAUCE-PLAIN1")) or t.read_bytes().startswith(b"CAUCE-PLAIN1")]
    ver("OK" if not claro else "FALLA", "credenciales de los nodos cifradas (no en claro)", f"{len(toks)} archivo(s)" if not claro else ", ".join(claro))
    pub = (nodos or {}).get("publisher") if isinstance(nodos, dict) else None
    ver("OK" if pub == "activo" else "AVISO", "publicador de nodos activo", str(pub))

    print("5. Valores por omisión seguros")
    st, cont = http(f"{NE}/api/v1/continuity", tok)
    ver("OK" if st == 200 and not cont.get("activa") else "FALLA", "consultas de continuidad pausadas", str(cont.get("estado")) if st == 200 else str(st))
    activos = [n["id"] for n in (nodos or {}).get("nodes", []) if n["queries"]["active"]] if isinstance(nodos, dict) else []
    ver("OK" if not activos else "FALLA", "consultas automáticas de los nodos pausadas", ", ".join(activos) or "todas pausadas")
    st, dg = http(f"{NE}/api/v1/diagnostics", tok)
    dg = dg if st == 200 and isinstance(dg, dict) else {}
    rot = dg.get("rotation_enabled")
    if dg.get("mode") == "simulated":
        # E24: con red SIMULADA el motor activa la rotación a propósito (engine.py: mode != "real"); solo mueve enlaces
        # ficticios del simulador. Fuera del laboratorio simulado (modo real) tiene que estar apagada.
        ver("OK", "rotación de conexiones: red simulada de laboratorio", f"rotation_enabled={rot} (solo enlaces ficticios)")
    else:
        ver("OK" if dg and rot is False else "FALLA", "rotación de conexiones apagada (modo real)", str(rot))
    ver("OK" if dg.get("global_routes_modified") is False else "FALLA", "el motor no modifica las rutas globales de Windows")

    malos = [r for r in RES if r[0] == "FALLA"]
    avisos = [r for r in RES if r[0] == "AVISO"]
    print(f"\nResultado: {len(RES) - len(malos) - len(avisos)} OK · {len(avisos)} aviso(s) · {len(malos)} fallo(s)")
    if "--json" in sys.argv:
        Path(sys.argv[sys.argv.index("--json") + 1]).write_text(json.dumps({"cuando": time.strftime("%Y-%m-%dT%H:%M:%S"), "resultados": RES}, ensure_ascii=False, indent=1), "utf-8")
    return 1 if malos else 0


if __name__ == "__main__":
    raise SystemExit(main())
