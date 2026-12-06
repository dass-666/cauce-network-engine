"""E29 · Empaqueta el agente remoto actual para actualizar un nodo existente (cauce-agente-<commit>.zip + .sha256).

Contiene SOLO el código (``cauce/``, sin __pycache__) y la herramienta de actualización, con un MANIFEST de huellas SHA-256.
No contiene credenciales, configuraciones ni datos de nadie. Uso:
  python scripts/e29/crear_paquete_agente.py --salida <carpeta>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import zipfile

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def crear(salida: str) -> str:
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=RAIZ, capture_output=True, text=True).stdout.strip() or "desconocido"
    sucio = bool(subprocess.run(["git", "status", "--porcelain", "--", "cauce", "scripts/e29"], cwd=RAIZ,
                                capture_output=True, text=True).stdout.strip())
    archivos: dict[str, bytes] = {}
    for raiz, dirs, fs in os.walk(os.path.join(RAIZ, "cauce")):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for f in sorted(fs):
            if f.endswith((".pyc", ".pyo")):
                continue
            p = os.path.join(raiz, f)
            archivos[os.path.relpath(p, RAIZ).replace(os.sep, "/")] = open(p, "rb").read()
    archivos["actualizar_agente.py"] = open(os.path.join(RAIZ, "scripts", "e29", "actualizar_agente.py"), "rb").read()
    sys.path.insert(0, RAIZ)
    from cauce import __version__
    man = {"schema": "cauce.agente.paquete/1", "commit": commit, "version": __version__, "arbol_con_cambios": sucio,
           "archivos": {n: hashlib.sha256(b).hexdigest() for n, b in sorted(archivos.items())}}
    os.makedirs(salida, exist_ok=True)
    dest = os.path.join(salida, f"cauce-agente-{commit[:7]}.zip")
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("MANIFEST.json", json.dumps(man, indent=2))
        for n, b in sorted(archivos.items()):
            z.writestr(n, b)
    h = hashlib.sha256(open(dest, "rb").read()).hexdigest()
    with open(dest + ".sha256", "w") as fh:
        fh.write(f"{h}  {os.path.basename(dest)}\n")
    return dest


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--salida", required=True)
    print(crear(ap.parse_args().salida))
