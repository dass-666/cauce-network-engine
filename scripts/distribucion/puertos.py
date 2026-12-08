"""E30 · T9 · Tabla ÚNICA de puertos de todas las instalaciones Cauce conocidas, y quién ocupa un puerto.

Solo lee: no abre puertos, no detiene procesos y no cambia nada del equipo.

    python scripts/distribucion/puertos.py                 tabla y coincidencias declaradas
    python scripts/distribucion/puertos.py --ocupacion     además, qué proceso escucha en cada puerto (si alguno)
    python scripts/distribucion/puertos.py --json

La tabla se DERIVA del código (desplazamientos de scripts/eNN/eNN.py, base de laboratorio_integrado/versiones.json,
puertos de RC2/RC3 de candidatas.py y la fórmula del portal de citas de e14.py). tests/test_e30_distribucion.py
comprueba que lo declarado aquí coincide con el código y que no aparece ninguna coincidencia nueva sin declarar.

Dos instalaciones que comparten un puerto NO pueden correr a la vez. Eso es aceptable si está DECLARADO (por ejemplo,
E13 y E14 comparten todo a propósito, por las reglas del cortafuegos del puesto aislado); lo que no es aceptable es una
coincidencia que nadie conoce.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]

# Base del laboratorio integrado (scripts/laboratorio_integrado/versiones.json; servidor_laboratorio = portal propio)
BASE = {"monitor": 8100, "forms": 8865, "network_engine": 8880, "portal_propio": 8870}
RESERVADO_WFP = (9400, 9499)  # E13 wfp_conector.RESERVADO: solo la cuenta aislada puede escuchar aquí; nadie más abre sockets
DESPLAZAMIENTO_MAX = 500      # tope de laboratorio_integrado/lab.py (lo comprueba una prueba)
PROXY_SALIDA = 9399          # Monitor (puesto_seguro.py, MONITOREO_PROXY_PUERTO) solo con el puesto Forms AISLADO


def citas(desplazamiento: int) -> int:
    """Portal propio de citas de E14 y sus paralelas (e14.py: PUERTO_CITAS = 8200 + (desplazamiento - 500))."""
    return 8200 + (desplazamiento - 500)


def lab(desplazamiento: int, con_citas: bool = False, proxy: bool = False, puerto_citas: int | None = None) -> dict[str, int]:
    d = {k: v + desplazamiento for k, v in BASE.items()}
    if con_citas:
        d["portal_citas"] = puerto_citas or citas(desplazamiento)
    if proxy:
        d["proxy_salida"] = PROXY_SALIDA
    return d


def perfil_candidata() -> dict:
    """ÚNICA fuente del desplazamiento y del portal de citas de la candidata: el manifiesto. Sirve el del repositorio
    (perfiles.candidata_paralela) y el del paquete (instalacion). Sin manifiesto o con datos que no sean enteros, falla."""
    for ruta, clave in ((Path(__file__).resolve().with_name("manifiesto.json"), None),):
        if not ruta.exists():
            continue
        m = json.loads(ruta.read_text("utf-8"))
        par = m.get("instalacion") or (m.get("perfiles") or {}).get("candidata_paralela") or {}
        if isinstance(par.get("desplazamiento"), int) and isinstance(par.get("puerto_citas"), int):
            return {"desplazamiento": par["desplazamiento"], "puerto_citas": par["puerto_citas"]}
    raise SystemExit("ERROR: el manifiesto no declara un desplazamiento y un portal de citas enteros para la candidata")


_CAND = perfil_candidata()
PUERTO_CITAS_E30 = _CAND["puerto_citas"]

# Desplazamiento de cada instalación de laboratorio (debe coincidir con el código: lo comprueba la prueba)
DESPLAZAMIENTOS = {"lab-integrado E3": 0, "RC3": 100, "E10": 200, "E11": 300, "E12": 400, "E13": 500, "E14": 500,
                   "paralela E27": 400, "candidata E30": _CAND["desplazamiento"]}

INSTALACIONES: dict[str, dict[str, int]] = {
    "instalación normal (C:\\cauce-msi)": {"monitor": 8000, "forms": 8765, "network_engine": 8780,
                                            "portal_reservas": 8200},
    "lab-integrado E3": lab(0),
    "RC3": lab(100),
    "E10": lab(200),
    "E11": lab(300),
    "E12": lab(400),
    "E13": lab(500, proxy=True),
    "E14": lab(500, con_citas=True, proxy=True),
    "paralela E27": lab(400, con_citas=True),
    # E30/E31.1: candidata paralela con puertos que NO coinciden con ninguna otra instalación conocida NI caen en el
    # rango reservado 9400-9499 (portal de citas fijado con CAUCE_E14_PUERTO_CITAS)
    "candidata E30": lab(_CAND["desplazamiento"], con_citas=True, puerto_citas=PUERTO_CITAS_E30),
    # E30 · T6: perfil operativo, sin portal propio ni de citas (no hay laboratorio) y sin proxy de laboratorio
    "perfil operativo E30": {"monitor": 8100 + 700, "forms": 8865 + 700, "network_engine": 8880 + 700},
}

# Coincidencias CONOCIDAS y aceptadas (no corren a la vez), con el motivo. Cualquier otra es un error.
DECLARADAS = {
    frozenset({"E13", "E14"}): "E14 sustituye a E13 con los mismos puertos (reglas del cortafuegos del puesto aislado)",
    frozenset({"E12", "paralela E27"}): "la paralela E27 reutilizó +400; E12 es histórica y no se arranca",
    frozenset({"lab-integrado E3", "paralela E27"}): "8100: Monitor de RC2/E3 y portal de citas de la paralela E27",
    frozenset({"RC3", "E14"}): "8200: Monitor de RC3 y portal de citas de E14 (H4 de E27.2: solo si RC3 está en uso)",
    frozenset({"RC3", "instalación normal (C:\\cauce-msi)"}): "8200: Monitor de RC3 y portal de reservas normal",
    frozenset({"E14", "instalación normal (C:\\cauce-msi)"}): "8200: portal de citas de E14 y portal de reservas normal",
}


def colisiones(instalaciones: dict[str, dict[str, int]] = INSTALACIONES) -> list[dict]:
    out = []
    for (a, pa), (b, pb) in itertools.combinations(instalaciones.items(), 2):
        inv: dict[int, list[str]] = {}
        for k, v in pa.items():
            inv.setdefault(v, []).append(k)
        for k, v in pb.items():
            if v in inv:
                par = frozenset({a, b})
                out.append({"puerto": v, "a": f"{a}:{'/'.join(inv[v])}", "b": f"{b}:{k}",
                            "declarada": par in DECLARADAS, "motivo": DECLARADAS.get(par)})
    return out


def no_declaradas(instalaciones: dict[str, dict[str, int]] = INSTALACIONES) -> list[dict]:
    return [c for c in colisiones(instalaciones) if not c["declarada"]]


def de_quien(puerto: int, instalaciones: dict[str, dict[str, int]] = INSTALACIONES) -> list[str]:
    return [f"{n}:{k}" for n, ps in instalaciones.items() for k, v in ps.items() if v == puerto]


# --- quién ocupa un puerto (solo lectura) -----------------------------------------------------------------------
def escucha(puerto: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, puerto)) == 0


def _pids_windows(puerto: int) -> list[int]:
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=20).stdout
    pids = set()
    for linea in out.splitlines():
        c = linea.split()
        if len(c) >= 5 and c[0].upper() == "TCP" and c[1].rsplit(":", 1)[-1] == str(puerto) and \
                c[3].upper() in ("LISTENING", "ESCUCHANDO"):
            pids.add(int(c[4]))
    return sorted(pids)


def _nombre_windows(pid: int) -> str:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                         timeout=20).stdout.strip()
    m = re.match(r'"([^"]+)"', out)
    return m.group(1) if m else "?"


def _ocupantes_posix(puerto: int) -> list[dict]:
    try:
        import psutil  # opcional
    except ImportError:
        psutil = None
    if psutil is not None:
        res = []
        try:
            for c in psutil.net_connections(kind="tcp"):
                if c.laddr and c.laddr.port == puerto and c.status == psutil.CONN_LISTEN and c.pid:
                    try:
                        p = psutil.Process(c.pid)
                        res.append({"pid": c.pid, "nombre": p.name(), "orden": " ".join(p.cmdline())[:300]})
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        res.append({"pid": c.pid, "nombre": "?", "orden": None})
            return res
        except (psutil.AccessDenied, OSError):
            pass
    # /proc sin psutil (Linux): inodo del socket → proceso
    try:
        hexp = f"{puerto:04X}"
        inodos = set()
        for f in ("/proc/net/tcp", "/proc/net/tcp6"):
            for linea in Path(f).read_text().splitlines()[1:]:
                c = linea.split()
                if c[1].rsplit(":", 1)[-1] == hexp and c[3] == "0A":
                    inodos.add(c[9])
        res = []
        for d in Path("/proc").iterdir():
            if not d.name.isdigit():
                continue
            try:
                for fd in (d / "fd").iterdir():
                    m = re.match(r"socket:\[(\d+)\]", os.readlink(fd))
                    if m and m.group(1) in inodos:
                        orden = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
                        res.append({"pid": int(d.name), "nombre": (d / "comm").read_text().strip(), "orden": orden[:300]})
                        break
            except OSError:
                continue
        return res
    except OSError:
        return []


def ocupante(puerto: int) -> dict:
    """Qué proceso escucha en ``puerto`` y a qué instalación DECLARADA corresponde ese puerto. Nunca adivina: si no
    se puede saber el proceso (permisos), lo dice. «instalacion_por_orden» solo se rellena si la orden del proceso
    contiene la carpeta de una instalación conocida."""
    info = {"puerto": puerto, "escucha": escucha(puerto), "procesos": [], "declarado_para": de_quien(puerto)}
    if not info["escucha"]:
        return info
    if os.name == "nt":
        info["procesos"] = [{"pid": p, "nombre": _nombre_windows(p), "orden": None} for p in _pids_windows(puerto)]
    else:
        info["procesos"] = _ocupantes_posix(puerto)
    if not info["procesos"]:
        info["nota"] = "algo escucha, pero no se pudo saber qué proceso (permisos del sistema)"
    return info


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ocupacion", action="store_true", help="mirar qué proceso escucha en cada puerto (solo lectura)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = {"instalaciones": INSTALACIONES, "colisiones": colisiones(), "no_declaradas": no_declaradas()}
    if a.ocupacion:
        todos = sorted({v for ps in INSTALACIONES.values() for v in ps.values()})
        res["ocupacion"] = [o for o in (ocupante(p) for p in todos) if o["escucha"]]
    if a.json:
        print(json.dumps(res, indent=1, ensure_ascii=False))
    else:
        for n, ps in INSTALACIONES.items():
            print(f"{n:40} " + "  ".join(f"{k}={v}" for k, v in ps.items()))
        print("\nCoincidencias (no pueden correr a la vez):")
        for c in res["colisiones"]:
            print(f"  {c['puerto']}: {c['a']} <-> {c['b']}  " + (f"[declarada: {c['motivo']}]" if c["declarada"]
                                                                   else "[NO DECLARADA]"))
        for o in res.get("ocupacion", []):
            quien = ", ".join(f"PID {p['pid']} {p['nombre']}" for p in o["procesos"]) or o.get("nota", "")
            print(f"  en uso {o['puerto']} ({', '.join(o['declarado_para'])}): {quien}")
    return 1 if res["no_declaradas"] else 0


if __name__ == "__main__":
    sys.exit(main())
