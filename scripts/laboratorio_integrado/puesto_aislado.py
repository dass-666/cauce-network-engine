"""E14 · Puesto Forms AISLADO en el laboratorio integrado: Forms lo arranca Monitor, como la cuenta restringida.

Se activa solo con `CAUCE_LAB_PUESTO_SEGURO=1` (lo pone e14.py cuando el equipo tiene el aislamiento preparado y
firmado). Sin la variable, el laboratorio arranca Forms como siempre (mismo usuario que Monitor) y nada de esto corre.

Qué hace este módulo (todo SIN administrador; la cuenta, las ACL, el cortafuegos y los filtros WFP ya existen y están
firmados desde E13, y aquí NO se tocan):
- `preparar_conector`: copia el Forms de ESTA instalación a una carpeta propia dentro de la raíz del conector
  (`C:\\CauceConector\\forms-<nombre>`: la cuenta restringida la lee pero no la escribe), con su entorno de Python
  hecho con un Python del sistema que la cuenta puede ejecutar, el `socketpair` del rango reservado y Chromium.
- `env_monitor`: variables con las que Monitor sabe abrir el puesto por la puerta de seguridad.
- `arrancar` / `detener`: se lo piden a Monitor por su API (administrador del laboratorio).

Puertos: el aislamiento firmado solo deja a la cuenta llegar a 127.0.0.1:9370 (portal propio), 9380 (Network Engine),
9399 (proxy de salida) y su rango 9400–9499. Por eso una instalación con puesto aislado usa los puertos de E13 y no
puede correr a la vez que E13.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

VARIABLE = "CAUCE_LAB_PUESTO_SEGURO"
PUERTO_PROXY = 9399
PUERTOS_FIRMADOS = {"portal": 9370, "network_engine": 9380}
CUENTA = "cauce_conector"
AQUI = Path(__file__).resolve().parent


def pedido() -> bool:
    return os.environ.get(VARIABLE) == "1"


def raiz() -> Path:
    return Path(os.environ.get("CAUCE_CONECTOR_RAIZ") or r"C:\CauceConector")


def claves() -> Path:
    """Carpeta con el resultado firmado, la clave de firma y la clave de la cuenta (por defecto, las de E13)."""
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    return Path(os.environ.get("CAUCE_AISLAMIENTO_CLAVES") or home / "cauce-lab-e13" / "datos" / "claves")


def nombre(lab) -> str:
    return lab.d.name.replace("cauce-lab-", "") or "lab"


def forms_dir(lab) -> Path:
    return raiz() / f"forms-{nombre(lab)}"


def trabajo(lab) -> Path:
    return raiz() / "trabajo"


def datos_forms(lab) -> Path:
    """Datos de Forms del puesto aislado: dentro de la carpeta de trabajo de la cuenta (la única que puede escribir)."""
    return trabajo(lab) / nombre(lab)


def python_conector(lab) -> Path:
    return forms_dir(lab) / ".venv" / "Scripts" / "python.exe"


def navegadores(lab) -> Path:
    return raiz() / f"ms-playwright-{nombre(lab)}"


def python_del_sistema() -> Path | None:
    """Un Python que la cuenta restringida pueda ejecutar: instalado para todos los usuarios (no el de Microsoft Store
    ni uno dentro del perfil de otra persona)."""
    candidatos = [os.environ.get("CAUCE_PYTHON_SISTEMA") or ""]
    pf = os.environ.get("ProgramFiles") or r"C:\Program Files"
    candidatos += [str(p / "python.exe") for p in sorted(Path(pf).glob("Python3*"), reverse=True)]
    for c in candidatos:
        if c and Path(c).is_file():
            return Path(c)
    return None


def faltantes(lab) -> list[str]:
    """Por qué NO se puede usar el puesto aislado en este equipo (vacío = se puede). Solo lee."""
    f = []
    if sys.platform != "win32":
        return ["el puesto aislado solo existe en Windows (cuenta local + ACL NTFS)"]
    if not raiz().is_dir() or not trabajo(lab).is_dir():
        f.append(f"no existe {raiz()} (lo crea, con administrador, PREPARAR_AISLAMIENTO)")
    for n in ("aislamiento_firmado.json", "firma_aislamiento.dpapi", "conector.dpapi"):
        if not (claves() / n).is_file():
            f.append(f"falta {n} en {claves()} (verificación de aislamiento firmada por una persona)")
    if python_del_sistema() is None:
        f.append("no hay un Python instalado para todos los usuarios (C:\\Program Files\\Python3xx)")
    for k, v in PUERTOS_FIRMADOS.items():
        real = lab.p.get(k) if k in lab.p else None
        if real is not None and real != v:
            f.append(f"el puerto de {k} ({real}) no es el que permite el aislamiento firmado ({v})")
    return f


def conector_al_dia(lab) -> list[str]:
    m = forms_dir(lab) / "cauce_conector.json"
    if not python_conector(lab).is_file() or not m.is_file():
        return ["el Forms de la cuenta restringida no está preparado"]
    try:
        d = json.loads(m.read_text("utf-8"))
    except (OSError, ValueError):
        return ["marca del conector ilegible"]
    c = (lab.estado.get("commits") or {}).get("forms")
    return [] if d.get("forms") == c else [f"el Forms de la cuenta es {str(d.get('forms'))[:7]} y el instalado {str(c)[:7]}"]


def preparar_conector(lab, decir=print) -> dict:
    """Copia Forms para la cuenta y le prepara Python y Chromium. Idempotente; no necesita administrador."""
    f = faltantes(lab)
    if f:
        return {"ok": False, "motivo": "; ".join(f)}
    if not conector_al_dia(lab):
        return {"ok": True, "hecho": "ya estaba al día"}
    destino, py = forms_dir(lab), python_del_sistema()
    tmp = destino.with_name(destino.name + ".nuevo")
    if tmp.exists():
        shutil.rmtree(tmp)
    decir(f"  Forms para la cuenta restringida en {destino} …")
    shutil.copytree(lab.forms, tmp, ignore=shutil.ignore_patterns(".venv", "__pycache__", "*.pyc", ".git", "evidence", ".pw-browsers"))
    if destino.exists():
        viejo = destino.with_name(destino.name + ".anterior")
        if viejo.exists():
            shutil.rmtree(viejo)
        destino.rename(viejo)
    else:
        viejo = None
    tmp.rename(destino)
    try:
        subprocess.run([str(py), "-m", "venv", str(destino / ".venv")], check=True)
        subprocess.run([str(python_conector(lab)), "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r",
                        str(destino / "requirements.txt")], check=True)
        sp = destino / ".venv" / "Lib" / "site-packages"
        shutil.copy(AQUI / "cauce_socketpair.py", sp / "cauce_socketpair.py")
        (sp / "sitecustomize.py").write_text("import cauce_socketpair\ncauce_socketpair.instalar()\n", "utf-8")
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("MONITOREO_", "CAUCE_"))}
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(navegadores(lab))
        origen = getattr(lab, "navegadores", None)
        if origen is not None and Path(origen).is_dir() and not navegadores(lab).exists():
            # el mismo Chromium que ya instaló el laboratorio (misma versión de Playwright): se copia, no se descarga
            decir("  Chromium para la cuenta restringida (copia del que ya está instalado) …")
            shutil.copytree(origen, navegadores(lab))
        else:
            decir("  Chromium para la cuenta restringida …")
        # idempotente: si la copia ya trae la revisión que pide este Playwright, no descarga nada
        r = subprocess.run([str(python_conector(lab)), "-m", "playwright", "install", "chromium"], env=env,
                           stdout=subprocess.DEVNULL)
        if r.returncode != 0:
            raise RuntimeError("no se pudo instalar Chromium para la cuenta")
        # E30 · T2: que arranque con el Python y la carpeta de navegadores de la cuenta. LÍMITE: aquí corre como el
        # usuario que instala, no como la cuenta restringida (eso exige abrir el puesto por la puerta de seguridad);
        # el arranque como esa cuenta es la comprobación física P1 del procedimiento E30.
        verificar = getattr(sys.modules.get(type(lab).__module__), "verificar_chromium", None)
        if verificar is not None:
            v = verificar(str(python_conector(lab)), {**env, "PYTHONIOENCODING": "utf-8"})
            if not v["ok"]:
                raise RuntimeError(f"Chromium de la cuenta restringida no arranca: {v.get('error')}")
            decir(f"  Chromium de la cuenta restringida comprobado (versión {v['version']})")
        (destino / "cauce_conector.json").write_text(json.dumps(
            {"forms": (lab.estado.get("commits") or {}).get("forms"), "python": str(py), "preparado": time.strftime("%Y-%m-%dT%H:%M:%S")}), "utf-8")
    except BaseException:
        shutil.rmtree(destino, ignore_errors=True)
        if viejo is not None and viejo.exists():
            viejo.rename(destino)                  # queda el anterior, como estaba
        raise
    if viejo is not None:
        shutil.rmtree(viejo, ignore_errors=True)
    return {"ok": True, "hecho": "preparado", "carpeta": str(destino)}


def _dominios_file(lab) -> Path:
    """Dominios externos autorizados (los escribe quien abre el laboratorio, con permiso expreso). Vive con los datos
    del laboratorio: la cuenta restringida no puede cambiarlo; el proxy de Monitor es quien lo aplica."""
    f = lab.datos("forms", "dominios_autorizados.json")
    if not f.exists():
        f.write_text(json.dumps({"allowed_hosts": []}), "utf-8")
    return f


def env_monitor(lab) -> dict:
    """Variables de Monitor para el puesto aislado. Deja escrito el entorno propio de Forms (sin secretos)."""
    df = datos_forms(lab)
    cfg = raiz() / f"config-{nombre(lab)}"          # la cuenta lo lee, no lo escribe (hereda la ACL de la raíz)
    cfg.mkdir(exist_ok=True)
    hosts = cfg / "allowed_hosts.json"
    hosts.write_text(_dominios_file(lab).read_text("utf-8"), "utf-8")
    env_f = {"CAUCE_FORMS_DATA_DIR": str(df / "estado"), "CAUCE_PROFILES_DIR": str(df / "perfiles"),
             "CAUCE_FORMULARIOS_DIR": str(df / "formularios"), "CAUCE_AUDIT_PATH": str(df / "audit.jsonl"),
             "CAUCE_ALLOWED_HOSTS_FILE": str(hosts), "PLAYWRIGHT_BROWSERS_PATH": str(navegadores(lab)),
             "CAUCE_FORMS_PUESTO": f"forms-aislado-{nombre(lab)}", "CAUCE_NE_PORT": str(lab.p["network_engine"])}
    if os.environ.get("CAUCE_LAB_HEADLESS") == "1":
        env_f["CAUCE_HEADLESS"] = "1"
    # E17b: la credencial «session» de Forms ya NO la deja el laboratorio (antes: una fija, sin caducidad y en un
    # formato que Forms no leía). La emite Monitor para cada sesión del puesto y la revoca al cerrarlo.
    viejo = df / "ne-session.token"
    if viejo.exists():
        try:
            viejo.unlink()
        except OSError:
            pass
    if lab.estado.get("modo", "simulado") == "simulado":
        env_f["CAUCE_NE_CONNECTION_ID"] = "sim-a"
    f_env = lab.datos("forms", "puesto_aislado_env.json")
    f_env.write_text(json.dumps(env_f, ensure_ascii=False, indent=1), "utf-8")
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    privadas = [lab.d / "datos", lab.d / "monitor", home / "cauce-lab-e13" / "datos", home / "cauce-lab-e12" / "datos",
                home / "cauce-lab-e11" / "datos", home / "Cauce-AI-Center", Path(r"C:\cauce-msi"),
                Path(r"C:\cauce-coincidencia"), Path(r"C:\cauce-respaldos")]
    c = claves()
    return {"MONITOREO_PUESTO_SEGURO": "1", "MONITOREO_PUESTO_SEGURO_PUERTO": str(lab.p["forms"]),
            "MONITOREO_PUESTO_SEGURO_ENV": str(f_env), "MONITOREO_PROXY_PUERTO": str(PUERTO_PROXY),
            "MONITOREO_PROXY_DOMINIOS": str(_dominios_file(lab)),
            "MONITOREO_PROXY_REGISTRO": str(lab.datos("logs", "proxy_salida.jsonl")),
            "MONITOREO_AISLAMIENTO_RESULTADO": str(c / "aislamiento_firmado.json"),
            "MONITOREO_AISLAMIENTO_FIRMA_DPAPI": str(c / "firma_aislamiento.dpapi"),
            "MONITOREO_AISLAMIENTO_PYTHON": str(python_conector(lab)), "MONITOREO_AISLAMIENTO_FORMS_DIR": str(forms_dir(lab)),
            "MONITOREO_AUTORRELLENO_AISLAMIENTO": "cuenta_restringida", "MONITOREO_FORMS_CUENTA": CUENTA,
            "MONITOREO_FORMS_CLAVE_DPAPI": str(c / "conector.dpapi"), "MONITOREO_FORMS_TRABAJO": str(trabajo(lab)),
            "MONITOREO_AISLAMIENTO_RED_DESTINO": "1.1.1.1:443",
            "MONITOREO_AISLAMIENTO_API": f"http://127.0.0.1:{lab.p['monitor']}/api/expedientes",
            **({"MONITOREO_NETWORK_EMISOR_TOKEN_FILE": str(lab.datos("monitor-emisor.token"))}
               if lab.datos("monitor-emisor.token").exists() else {}),
            "MONITOREO_AISLAMIENTO_RUTAS_EXTRA": os.pathsep.join(str(p) for p in privadas if p.exists())}


# ------------------------------------------------------------------------------------------- Monitor por su API
def _api(lab, metodo: str, ruta: str, token: str | None = None, cuerpo=None, tiempo: float = 20.0):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(f"http://127.0.0.1:{lab.p['monitor']}{ruta}", method=metodo, headers=h,
                                 data=None if cuerpo is None else json.dumps(cuerpo).encode("utf-8"))
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=tiempo) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None
    except OSError as e:
        return 0, {"error": type(e).__name__}


def _sesion(lab) -> str | None:
    st, d = _api(lab, "POST", "/api/auth/login", cuerpo={"username": "admin", "password": lab.estado.get("monitor_admin")})
    return d.get("token") if st == 200 and isinstance(d, dict) else None


def estado(lab) -> dict:
    tok = _sesion(lab)
    if not tok:
        return {"estado": "DESCONOCIDO", "motivo": "Monitor no responde o no aceptó la sesión"}
    st, d = _api(lab, "GET", "/api/forms-puesto/seguro", tok)
    return d if st == 200 and isinstance(d, dict) else {"estado": "DESCONOCIDO", "motivo": f"HTTP {st}"}


def arrancar(lab, limite_s: float = 240.0, decir=print) -> tuple[bool, str]:
    tok = _sesion(lab)
    if not tok:
        return False, "Monitor no aceptó la sesión de administrador del laboratorio"
    st, d = _api(lab, "POST", "/api/forms-puesto/seguro/arrancar", tok)
    if st not in (200, 409):
        return False, f"Monitor respondió {st} al abrir el puesto aislado"
    decir("  Monitor comprueba el aislamiento como la cuenta restringida y arranca Forms …")
    fin = time.time() + limite_s
    visto_en_marcha = st == 200
    while time.time() < fin:
        st, d = _api(lab, "GET", "/api/forms-puesto/seguro", tok)
        e = (d or {}).get("estado")
        if e == "ACTIVO":
            return True, str((d or {}).get("puerta") or "puesto aislado activo")
        if e == "DETENIDO" and visto_en_marcha:
            uf = (d or {}).get("ultimo_fin") or {}
            return False, f"{uf.get('motivo')}: {(d or {}).get('puerta') or ''}".strip(": ")
        visto_en_marcha = visto_en_marcha or e in ("COMPROBANDO", "ARRANCANDO")
        time.sleep(0.5)
    return False, "el puesto aislado no llegó a estar activo a tiempo"


def detener(lab) -> str:
    tok = _sesion(lab)
    if not tok:
        return "Monitor no responde (si se detiene, Windows cierra Forms con él)"
    st, d = _api(lab, "POST", "/api/forms-puesto/seguro/detener", tok, tiempo=60)
    uf = (d or {}).get("ultimo_fin") or {} if isinstance(d, dict) else {}
    return f"puesto aislado: {(d or {}).get('estado') if isinstance(d, dict) else st} ({uf.get('motivo') or 'sin sesión abierta'})"


def url_sesion(lab) -> Path:
    return datos_forms(lab) / "estado" / "interfaz_sesion.url"
