"""E14 · Paquete instalable de la versión candidata.

  python crear_paquete_e14.py                 crea %USERPROFILE%\\cauce-e14-paquetes\\cauce-e14-candidata-<commit>.zip
  python crear_paquete_e14.py --verificar ZIP comprueba un paquete (huella, bundle, commit, versiones y que los componentes existen)

El paquete lleva Network Engine COMPLETO como `git bundle` (commit exacto, sin red) más el manifiesto con los commits de los
demás componentes. Monitor, Forms y el coordinador de nodos los descarga el instalador de GitHub en su commit exacto
(con límite de tiempo); el paquete no los duplica. Hace falta Python 3.10+, git y acceso a GitHub al instalar.
Solo laboratorio, datos ficticios. No cambia nada de la instalación actual.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
HOME = Path(os.environ.get("USERPROFILE") or Path.home())
SALIDA = Path(os.environ.get("CAUCE_E14_PAQUETES") or HOME / "cauce-e14-paquetes")
BUNDLE = "cauce-network-engine.bundle"

INSTALAR_CMD = r'''@echo off
rem Cauce E14 · versión candidata {corto} · instala o ACTUALIZA (laboratorio, datos ficticios).
rem Uso: INSTALAR_CANDIDATA.cmd [carpeta]   (por omisión %USERPROFILE%\cauce-e14-candidata)
setlocal
set "DEST=%~1"
if "%DEST%"=="" set "DEST=%USERPROFILE%\cauce-e14-candidata"
set "COMMIT={commit}"
set "RAMA={rama}"
where git >nul 2>nul || (echo ERROR: hace falta git & exit /b 2)
where python >nul 2>nul || (echo ERROR: hace falta Python 3.10 o superior & exit /b 2)
if not exist "%DEST%\ne-src\.git" git clone -q "%~dp0{bundle}" "%DEST%\ne-src" || (echo ERROR: no se pudo clonar el paquete & exit /b 2)
git -C "%DEST%\ne-src" bundle verify "%~dp0{bundle}" >nul 2>nul || (echo ERROR: el paquete esta danado & exit /b 2)
git -C "%DEST%\ne-src" status --short | findstr /r "." >nul && (echo ERROR: la carpeta %DEST%\ne-src tiene cambios sin guardar & exit /b 2)
if exist "%USERPROFILE%\cauce-lab-e14\estado.json" (
  echo Deteniendo E14 y respaldando los datos antes de actualizar...
  python "%DEST%\ne-src\scripts\e14\e14.py" detener
  python "%DEST%\ne-src\scripts\e14\e14.py" respaldar || exit /b 2
)
git -C "%DEST%\ne-src" fetch -q "%~dp0{bundle}" "refs/heads/%RAMA%" || exit /b 2
git -C "%DEST%\ne-src" checkout -q --detach %COMMIT% || exit /b 2
for /f %%h in ('git -C "%DEST%\ne-src" rev-parse HEAD') do set "HEAD=%%h"
if /i not "%HEAD%"=="%COMMIT%" (echo ERROR: el commit no coincide & exit /b 2)
python "%DEST%\ne-src\scripts\e14\e14.py" instalar --esperado %COMMIT% || exit /b 2
echo.
echo Listo. Inicie con: python "%DEST%\ne-src\scripts\e14\e14.py" iniciar --real
echo y compruebe con:   python "%DEST%\ne-src\scripts\e14\compatibilidad_e14.py"
'''


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def git(*a: str, cwd: Path = RAIZ) -> str:
    r = subprocess.run(["git", *a], cwd=str(cwd), capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise SystemExit(f"ERROR git {' '.join(a)}: {r.stderr.strip()[:200]}")
    return r.stdout.strip()


def crear() -> int:
    if git("status", "--short"):
        print("ERROR: el clon tiene cambios sin guardar: el paquete debe salir de un commit exacto")
        return 2
    commit, rama = git("rev-parse", "HEAD"), git("rev-parse", "--abbrev-ref", "HEAD")
    if rama == "HEAD":
        print("ERROR: el clon está desacoplado (sin rama): ponga la rama de la candidata")
        return 2
    v = json.loads((AQUI / "versiones_e14.json").read_text("utf-8"))
    SALIDA.mkdir(parents=True, exist_ok=True)
    zpath = SALIDA / f"cauce-e14-candidata-{commit[:7]}.zip"
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        b = td / BUNDLE
        git("bundle", "create", str(b), "HEAD", f"refs/heads/{rama}")
        man = {
            "nombre": "Cauce E14 · versión candidata", "creado": time.strftime("%Y-%m-%dT%H:%M:%S"), "solo_laboratorio": True,
            "network_engine": {"repo": "dass-666/cauce-network-engine", "rama": rama, "commit": commit, "version": v["network_engine"]["version"],
                               "incluido_como": BUNDLE, "sha256": sha256(b)},
            "monitor": {k: v["monitor"][k] for k in ("repo", "rama", "commit", "version")},
            "forms": {k: v["forms"][k] for k in ("repo", "rama", "commit", "version")},
            "coordinador_nodos": {k: v["coordinador_nodos"][k] for k in ("repo", "rama", "commit", "version")},
            "descarga": "Monitor, Forms y el coordinador de nodos los descarga el instalador de GitHub en su commit exacto",
            "requisitos": ["Windows 11", "Python 3.10+", "git", "acceso a GitHub durante la instalación"],
            "consultas_automaticas": "pausadas por defecto",
        }
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(b, BUNDLE)
            z.writestr("manifiesto.json", json.dumps(man, ensure_ascii=False, indent=2))
            z.writestr("INSTALAR_CANDIDATA.cmd", INSTALAR_CMD.format(corto=commit[:7], commit=commit, rama=rama, bundle=BUNDLE).replace("\n", "\r\n"))
            for doc in ("CANDIDATA_E14.md", "ACTUALIZACION_E14.md"):
                if (RAIZ / "docs" / doc).exists():
                    z.write(RAIZ / "docs" / doc, doc)
    zpath.with_suffix(".zip.sha256").write_text(f"{sha256(zpath)}  {zpath.name}\n", "utf-8")
    print(f"Paquete: {zpath}\n  sha256: {sha256(zpath)}\n  Network Engine {commit[:7]} · Monitor {v['monitor']['commit'][:7]} · "
          f"Forms {v['forms']['commit'][:7]} · coordinador {v['coordinador_nodos']['commit'][:7]}")
    return 0


def verificar(zpath: str) -> int:
    z = Path(zpath)
    malos = 0

    def ver(ok: bool, nombre: str, det: str = "") -> None:
        nonlocal malos
        malos += 0 if ok else 1
        print(f"  [{'OK' if ok else 'FALLA'}] {nombre}" + (f" — {det}" if det else ""), flush=True)
    hp = z.with_suffix(".zip.sha256")
    ver(hp.exists() and hp.read_text("utf-8").split()[0] == sha256(z), "huella del paquete (.sha256)")
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        with zipfile.ZipFile(z) as zf:
            for n in zf.namelist():
                if n.startswith("/") or ".." in Path(n).parts:
                    ver(False, "rutas del paquete", n)
                    return 2
            zf.extractall(td)
        man = json.loads((td / "manifiesto.json").read_text("utf-8"))
        ne = man["network_engine"]
        ver(sha256(td / BUNDLE) == ne["sha256"], "huella del bundle de Network Engine (manifiesto)")
        r = subprocess.run(["git", "bundle", "verify", str(td / BUNDLE)], capture_output=True, text=True)
        ver(r.returncode == 0, "git bundle verify")
        clon = td / "ne-src"
        subprocess.run(["git", "clone", "-q", str(td / BUNDLE), str(clon)], capture_output=True, text=True)
        subprocess.run(["git", "-C", str(clon), "fetch", "-q", str(td / BUNDLE), f"refs/heads/{ne['rama']}"], capture_output=True)
        subprocess.run(["git", "-C", str(clon), "checkout", "-q", "--detach", ne["commit"]], capture_output=True)
        head = subprocess.run(["git", "-C", str(clon), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        ver(head == ne["commit"], "el clon del bundle está en el commit del manifiesto", head[:7])
        vj = json.loads((clon / "scripts" / "e14" / "versiones_e14.json").read_text("utf-8"))
        for k in ("monitor", "forms", "coordinador_nodos"):
            ver(vj[k]["commit"] == man[k]["commit"] and len(man[k]["commit"]) == 40, f"{k}: commit del manifiesto = versiones_e14.json", man[k]["commit"][:7])
        for k in ("monitor", "forms", "coordinador_nodos"):
            url = f"https://codeload.github.com/{man[k]['repo']}/zip/{man[k]['commit']}"
            try:
                rq = urllib.request.Request(url, method="HEAD")
                with urllib.request.urlopen(rq, timeout=30) as resp:
                    ver(resp.status == 200, f"{k}: el commit se puede descargar de GitHub", str(resp.status))
            except OSError as e:
                ver(False, f"{k}: el commit se puede descargar de GitHub", type(e).__name__)
        ver((clon / "scripts" / "e14" / "e14.py").exists() and (clon / "scripts" / "e14" / "compatibilidad_e14.py").exists(), "instalador y comprobación presentes")
        cmd = (td / "INSTALAR_CANDIDATA.cmd").read_text("utf-8")
        ver(ne["commit"] in cmd and "e14.py\" instalar --esperado" in cmd, "INSTALAR_CANDIDATA.cmd lleva el commit exacto")
        ver("consultas" in json.dumps(man) and man["consultas_automaticas"].startswith("pausadas"), "consultas automáticas pausadas por defecto (manifiesto)")
    print("Resultado:", "paquete válido" if not malos else f"{malos} fallo(s)")
    return 1 if malos else 0


if __name__ == "__main__":
    if "--verificar" in sys.argv:
        raise SystemExit(verificar(sys.argv[sys.argv.index("--verificar") + 1]))
    raise SystemExit(crear())
