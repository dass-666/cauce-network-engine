"""E11 · Laboratorio integral INDEPENDIENTE para la congelación y validación final de Cauce (sin prueba física).

Es el mismo guion de E10 (scripts/e10/e10.py) con OTRA combinación, OTRA carpeta y OTROS puertos, para que E11 no
toque RC2, RC3 ni E10:

- Combinación: scripts/e11/versiones_e11.json (Monitor 1ffbb47, Forms 4b1bf7e = Forms definitivo con A8, identidad y foco).
- Carpeta: %USERPROFILE%\\cauce-lab-e11 (CAUCE_E11_LAB para otra); respaldos en %USERPROFILE%\\cauce-lab-e11-respaldos.
- Clon recomendado de Network Engine: %USERPROFILE%\\Cauce-AI-Center\\cauce-lab-e11\\ne-src, en el commit del informe.
- Puertos +300: Monitor 8400, Forms 9165, Network Engine 9180, portal propio 9170 (RC2 +0, RC3 +100, E10 +200).
- Nunca a la vez que RC2, RC3 o E10: cada orden comprueba que estén paradas.

Órdenes nuevas (las demás son las de e10.py: comprobar | instalar --esperado COMMIT | validar [perfil] |
jornadas [N...] | detener [--forzar] | respaldar | restaurar ZIP | huellas):

  demo     arranca los tres motores (red SIMULADA) y el portal PROPIO de laboratorio y abre Monitor, Forms y el portal
           en el navegador para una demostración con expedientes FICTICIOS. Los deja en marcha hasta «detener».
  detener  además de los tres motores, detiene el portal de la demostración.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent.parent

os.environ.setdefault("CAUCE_E10_VERSIONES", str(AQUI / "versiones_e11.json"))
os.environ.setdefault("CAUCE_E10_DESPLAZAMIENTO", "300")
_home = Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or Path.home())
os.environ.setdefault("CAUCE_E10_LAB", str(Path(os.environ.get("CAUCE_E11_LAB") or _home / "cauce-lab-e11")))
os.environ.setdefault("CAUCE_E10_RESPALDOS", str(_home / "cauce-lab-e11-respaldos"))

sys.path.insert(0, str(RAIZ / "scripts" / "e10"))
import e10 as E  # noqa: E402
C = E.C

PUERTO_PORTAL = 8870 + E.DESPLAZAMIENTO


def e10_lab_real() -> Path:
    return Path(os.environ.get("CAUCE_E10_LAB_ORIGINAL") or _home / "cauce-lab-e10")


_otras0 = E.otras_paradas


def otras_paradas() -> list[str]:
    """RC2 y RC3 (como E10) y, además, la propia E10: E11 no corre nunca a la vez que otra combinación."""
    err = _otras0()
    o = C.en_uso(e10_lab_real())
    if o:
        err.append(f"E10 está en uso ({e10_lab_real()}: {o.get('quien')}, PID {o.get('pid')}): espera a que termine")
    # Si E10 no está instalada en este equipo, sus puertos no pueden ser de E10: en la MSI el 9080 es de
    # NahimicService (audio de MSI) y bloqueaba la instalación de E11 por un falso positivo.
    ocupados = ([p + 200 for p in C.PUERTOS_RC2 if C.puerto_ocupado(p + 200)]
                if e10_lab_real().exists() else [])
    if ocupados:
        err.append(f"puertos de E10 en uso {ocupados}: detenla antes (DETENER_E10.cmd)")
    return err


E.otras_paradas = otras_paradas
_huellas0 = E.huellas


def huellas() -> dict:
    h = _huellas0()
    h["e10"] = E.huella(Path(os.environ.get("CAUCE_E10_NE") or _home / "Cauce-AI-Center" / "cauce-lab-e10" / "ne-src"),
                        e10_lab_real())
    return h


E.huellas = huellas


def _pid_portal() -> Path:
    return E.e10_lab() / "portal_demo.pid"


def detener_portal() -> str:
    f = _pid_portal()
    if not f.exists():
        return "sin portal de demostración"
    try:
        pid = int(f.read_text().strip())
    except ValueError:
        f.unlink(missing_ok=True)
        return "pid ilegible: borrado"
    if E.WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    f.unlink(missing_ok=True)
    return f"portal de demostración detenido (PID {pid})"


def demo(abrir: bool = True) -> int:
    err = E.comprobar() + otras_paradas()
    if err:
        for e in err:
            E.decir("ERROR: " + e)
        return 2
    if E.lab_py("al-dia") != 0:
        E.decir("ERROR: el laboratorio E11 no está instalado o no corresponde a este commit: ejecuta INSTALAR_E11.cmd")
        return 2
    if C.puerto_ocupado(PUERTO_PORTAL):
        E.decir(f"ERROR: el puerto {PUERTO_PORTAL} del portal propio está ocupado: DETENER_E11.cmd antes")
        return 2
    lab = E.e10_lab()
    bin_ = "Scripts" if E.WINDOWS else "bin"
    py_f = lab / "forms" / ".venv" / bin_ / ("python.exe" if E.WINDOWS else "python")
    E.decir("E11 · DEMOSTRACIÓN de laboratorio: red SIMULADA, portal PROPIO en 127.0.0.1, expedientes FICTICIOS.")
    rc = E.lab_py("iniciar", "--modo", "simulado", "--no-abrir")
    if rc != 0:
        E.decir("ERROR: no arrancaron los tres motores (ver arriba). Ejecuta DETENER_E11.cmd y vuelve a intentarlo.")
        return 1
    # portal propio de Forms (solo lectura de su código), en su puerto E11; registro dentro de la carpeta E11
    (lab / "informes").mkdir(parents=True, exist_ok=True)
    log = open(lab / "informes" / "portal_demo.log", "ab")
    flags = 0x00000200 if E.WINDOWS else 0          # CREATE_NEW_PROCESS_GROUP: Ctrl+C de esta ventana no lo mata
    p = subprocess.Popen([str(py_f), str(RAIZ / "scripts" / "e10" / "portal_e10.py"), "--forms", str(lab / "forms"),
                          "--port", str(PUERTO_PORTAL),
                          "--registro", str(lab / "informes" / "portal_recepciones.jsonl")], cwd=str(lab / "forms"), stdout=log, stderr=log,
                         creationflags=flags, start_new_session=not E.WINDOWS)
    _pid_portal().write_text(str(p.pid))
    for _ in range(40):
        if C.puerto_ocupado(PUERTO_PORTAL):
            break
        time.sleep(0.5)
    else:
        E.decir(f"ERROR: el portal propio no respondió en {PUERTO_PORTAL}")
        return 1
    urls = {"Monitor (pantalla Red)": f"http://127.0.0.1:{8100 + E.DESPLAZAMIENTO}/#red",
            "Forms (puesto)": f"http://127.0.0.1:{8865 + E.DESPLAZAMIENTO}/",
            "Portal propio (trámite ficticio)": f"http://127.0.0.1:{PUERTO_PORTAL}/tramite"}
    E.decir("")
    for k, u in urls.items():
        E.decir(f"  {k}: {u}")
    E.decir(f"  Usuario de Monitor: admin · contraseña: la de «monitor_admin» en {lab / 'estado.json'}")
    E.decir(f"  Expedientes ficticios para cargar en Forms: {AQUI / 'expedientes_ficticios_demo.csv'}")
    E.decir("  En Forms escriba como formulario la dirección del portal propio de arriba. No use portales externos.")
    E.decir("  Para terminar: DETENER_E11.cmd")
    if abrir:
        import webbrowser
        for u in urls.values():
            webbrowser.open(u)
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "demo":
        return demo("--no-abrir" not in argv)
    if argv and argv[0] == "detener":
        E.decir(detener_portal())
    return E.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
