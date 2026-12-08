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

PAQUETE_DIR = AQUI / "paquete"
# E30: el archivo de versiones de la candidata (por defecto versiones_e14.json; la candidata E30 usa el manifiesto
# único scripts/distribucion/manifiesto.json). Debe estar dentro del clon: se guarda su ruta relativa en el paquete.
VERSIONES = Path(os.environ.get("CAUCE_E10_VERSIONES") or AQUI / "versiones_e14.json").resolve()
ARCHIVOS_INSTALADOR = ("candidata.ps1", "INSTALAR_CANDIDATA.cmd", "ACTUALIZAR_CANDIDATA.cmd", "COMPROBAR_PUERTOS.cmd")
# E31.1: comprobación de puertos autónoma (P0): viaja en el paquete, junto a la tabla de puertos que usa
ARCHIVOS_PUERTOS = ("comprobar_puertos.py", "puertos.py")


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
    try:
        rel_v = VERSIONES.relative_to(RAIZ.resolve()).as_posix()
    except ValueError:
        print(f"ERROR: el archivo de versiones {VERSIONES} no está dentro de este clon")
        return 2
    v = json.loads(VERSIONES.read_text("utf-8"))
    par = (v.get("perfiles") or {}).get("candidata_paralela") or {}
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
            "versiones": rel_v,
        }
        if v.get("esquema") == "cauce.distribucion/1":      # E30: manifiesto único con perfil de instalación paralela
            man["nombre"] = f"{v.get('nombre')} · candidata paralela (laboratorio)"
            man["instalacion"] = {"desplazamiento": par.get("desplazamiento", 400), "puerto_citas": par.get("puerto_citas"),
                                  "versiones": rel_v, "carpeta_propuesta": par.get("carpeta_propuesta")}
            man["chromium"] = v.get("chromium")
            man["publicador_nodos"] = "apagado: solo con autorización guardada (e14.py nodos activar --por --motivo)"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(b, BUNDLE)
            z.writestr("manifiesto.json", json.dumps(man, ensure_ascii=False, indent=2))
            for f in ARCHIVOS_INSTALADOR:
                if f.endswith(".cmd"):           # E27.1 (MSI): cmd.exe con finales LF falla; se empaquetan en CRLF
                    raw = (PAQUETE_DIR / f).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                    z.writestr(f, raw)
                else:
                    z.write(PAQUETE_DIR / f, f)
            if v.get("esquema") == "cauce.distribucion/1":
                for f in ARCHIVOS_PUERTOS:
                    z.write(RAIZ / "scripts" / "distribucion" / f, f)
            for doc in documentos(v.get("esquema")):
                if (RAIZ / "docs" / doc).exists():
                    z.write(RAIZ / "docs" / doc, doc)
    zpath.with_suffix(".zip.sha256").write_text(f"{sha256(zpath)}  {zpath.name}\n", "utf-8")
    print(f"Paquete: {zpath}\n  sha256: {sha256(zpath)}\n  Network Engine {commit[:7]} · Monitor {v['monitor']['commit'][:7]} · "
          f"Forms {v['forms']['commit'][:7]} · coordinador {v['coordinador_nodos']['commit'][:7]}")
    return 0


def _commit_por_git(repo: str, commit: str, td: Path) -> tuple[bool, str]:
    d = td / ("fetch-" + repo.replace("/", "-"))
    try:
        subprocess.run(["git", "init", "-q", str(d)], capture_output=True, timeout=60, check=True)
        r = subprocess.run(["git", "-C", str(d), "-c", "credential.interactive=never", "fetch", "-q", "--depth=1",
                            f"https://github.com/{repo}.git", commit], capture_output=True, text=True, timeout=180,
                           env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
        if r.returncode != 0:
            return False, (r.stderr.strip().splitlines() or ["fallo"])[-1][:120]
        h = subprocess.run(["git", "-C", str(d), "rev-parse", "FETCH_HEAD"], capture_output=True, text=True, timeout=30).stdout.strip()
        return h == commit, "git fetch del commit exacto"
    except (OSError, subprocess.SubprocessError) as e:
        return False, type(e).__name__


DOCS_E14 = ("CANDIDATA_E14.md", "ACTUALIZACION_E14.md", "ORDEN_FUSION_E14.md")
# E31: el paquete E30 lleva SUS documentos. Los de E14 describen otra combinación (commits y PR del 02-12) y confundían.
DOCS_E30 = ("E30_NOTAS_DE_VERSION.md", "E30_PRUEBAS_FISICAS_P0_P7.md", "E30_PERFIL_OPERATIVO.md",
            "E31_ACEPTACION_FISICA.md")


def documentos(esquema: str | None) -> tuple:
    return DOCS_E30 if esquema == "cauce.distribucion/1" else DOCS_E14


def verificar(zpath: str) -> int:
    z = Path(zpath)
    malos = 0

    def ver(ok: bool, nombre: str, det: str = "") -> None:
        nonlocal malos
        malos += 0 if ok else 1
        print(f"  [{'OK' if ok else 'FALLA'}] {nombre}" + (f" — {det}" if det else ""), flush=True)
    hp = z.with_suffix(".zip.sha256")
    # E27.2: el .sha256 es parte OBLIGATORIA de la entrega (junto al zip) y se comprueba también su formato y su nombre
    txt = hp.read_text("utf-8").split() if hp.exists() else []
    ver(bool(txt) and txt[0] == sha256(z) and (len(txt) < 2 or txt[1].lstrip("*") == z.name),
        "huella del paquete (.sha256 junto al zip)", "" if txt else f"falta {hp.name}: copie el .sha256 con el zip")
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
        rel_v = man.get("versiones") or "scripts/e14/versiones_e14.json"
        vj = json.loads((clon / rel_v).read_text("utf-8"))
        for k in ("monitor", "forms", "coordinador_nodos"):
            ver(vj[k]["commit"] == man[k]["commit"] and len(man[k]["commit"]) == 40, f"{k}: commit del manifiesto = {Path(rel_v).name}", man[k]["commit"][:7])
        if man.get("instalacion"):
            sys.path.insert(0, str(clon / "scripts" / "distribucion"))
            try:
                import puertos as _P
                ocupados = [c for c in _P.no_declaradas()]
                ver(not ocupados, "tabla de puertos del clon sin coincidencias no declaradas",
                    f"candidata +{man['instalacion']['desplazamiento']}, citas {man['instalacion'].get('puerto_citas')}")
            finally:
                sys.path.pop(0)
        if man.get("instalacion"):       # E31.1: la comprobación de puertos del paquete debe ser coherente con el clon
            if all((td / f).exists() for f in ARCHIVOS_PUERTOS):
                rp = subprocess.run([sys.executable, "-I", str(td / "comprobar_puertos.py"), "--manifiesto", str(td / "manifiesto.json"),
                                     "--raiz", str(clon), "--sin-sockets"], capture_output=True, text=True, timeout=120)
                ver(rp.returncode == 0, "comprobar_puertos: desplazamiento, rango reservado, coincidencias y motores coherentes",
                    "" if rp.returncode == 0 else rp.stdout[-300:])
            else:
                ver(False, "el paquete lleva comprobar_puertos.py y puertos.py")
        for k in ("monitor", "forms", "coordinador_nodos"):
            url = f"https://codeload.github.com/{man[k]['repo']}/zip/{man[k]['commit']}"
            try:
                rq = urllib.request.Request(url, method="HEAD")
                with urllib.request.urlopen(rq, timeout=30) as resp:
                    ver(resp.status == 200, f"{k}: el commit se puede descargar de GitHub", str(resp.status))
            except OSError as e:
                # E27.2: un repositorio privado no se descarga sin credenciales por codeload; se prueba con las credenciales
                # de git de ESTE equipo (el mismo mecanismo que usa el instalador) pidiendo el commit exacto.
                ok, via = _commit_por_git(man[k]["repo"], man[k]["commit"], td)
                ver(ok, f"{k}: el commit se puede descargar de GitHub", via if ok else f"{type(e).__name__}; git: {via}")
        ver((clon / "scripts" / "e14" / "e14.py").exists() and (clon / "scripts" / "e14" / "compatibilidad_e14.py").exists(), "instalador y comprobación presentes")
        ps = (td / "candidata.ps1").read_text("utf-8-sig") if (td / "candidata.ps1").exists() else ""
        ver(all((td / f).exists() for f in ARCHIVOS_INSTALADOR), "instalador (nueva) y actualizador presentes")
        cmds = [td / f for f in ARCHIVOS_INSTALADOR if f.endswith(".cmd") and (td / f).exists()]
        ver(bool(cmds) and all(b"\n" not in (p.read_bytes().replace(b"\r\n", b"")) for p in cmds),
            "los .cmd usan finales de línea de Windows (CRLF)")
        ver("cauce-lab-e14" in ps and "Mandatory" in ps and "ACTUALIZAR" in ps and "-Modo nueva" in (td / "INSTALAR_CANDIDATA.cmd").read_text("utf-8")
            and "-Modo actualizar" in (td / "ACTUALIZAR_CANDIDATA.cmd").read_text("utf-8"), "instalación nueva y actualización separadas; actualizar pide confirmación")
        ver("commit" in ps and "manifiesto.json" in ps, "el instalador toma el commit del manifiesto")
        ver("consultas" in json.dumps(man) and man["consultas_automaticas"].startswith("pausadas"), "consultas automáticas pausadas por defecto (manifiesto)")
    print("Resultado:", "paquete válido" if not malos else f"{malos} fallo(s)")
    return 1 if malos else 0


if __name__ == "__main__":
    if "--verificar" in sys.argv:
        raise SystemExit(verificar(sys.argv[sys.argv.index("--verificar") + 1]))
    raise SystemExit(crear())
