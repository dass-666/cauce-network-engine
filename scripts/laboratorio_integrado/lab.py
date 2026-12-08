"""Laboratorio integrado: Monitor + Forms + Network Engine en una carpeta propia, con pruebas y un informe.

Solo biblioteca estándar. Lo llaman los lanzadores .cmd de esta carpeta (ver docs/LABORATORIO_INTEGRADO_WINDOWS.md).

Garantías (y cómo se cumplen):
- **No toca instalaciones existentes.** Todo vive en la carpeta del laboratorio (por defecto %USERPROFILE%\\cauce-lab-integrado),
  marcada con `.cauce-lab`. Se niega a usar C:\\cauce-msi, la carpeta de Network Engine instalado (%LOCALAPPDATA%\\CauceNetworkEngine),
  una carpeta con `.env` de Monitor o cualquier carpeta no vacía que no haya creado él.
- **Puertos propios** (8100, 8865, 8880, 8870): no choca con Monitor 8000, Forms 8765 ni Network Engine 8780/8765. Si un puerto
  está ocupado no arranca nada y dice quién lo usa; nunca cierra procesos ajenos.
- **Procesos hijos con entorno limpio:** se quitan las variables MONITOREO_*, CAUCE_* y PLAYWRIGHT_* heredadas.
- **Detener** solo termina los procesos que este laboratorio arrancó (PID guardado + comprobación de su línea de órdenes).
- **Red:** en modo `simulado` (por defecto) no sale nada a internet. En modo `real` Network Engine solo observa las interfaces y sondea
  **tu** servidor de laboratorio; no cambia rutas ni adaptadores; la rotación sigue apagada.
- Datos ficticios. Monitor arranca en entorno de desarrollo con su propia base en la carpeta del laboratorio.
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import identidad_proceso as IP  # noqa: E402  (E31.3: identidad segura antes de terminar procesos)

AQUI = Path(__file__).resolve().parent
NE_REPO = AQUI.parent.parent


def _archivo_versiones() -> Path:
    """E10: CAUCE_LAB_VERSIONES elige OTRA combinación (p. ej. scripts/e10/versiones_e10.json) sin tocar versiones.json,
    que sigue fijando la combinación RC3. Solo se admiten archivos de este mismo paquete de Network Engine."""
    alt = os.environ.get("CAUCE_LAB_VERSIONES")
    if not alt:
        return AQUI / "versiones.json"
    f = Path(alt).resolve()
    try:
        f.relative_to((AQUI.parent).resolve())
    except ValueError:
        raise SystemExit(f"CAUCE_LAB_VERSIONES debe estar dentro de {AQUI.parent}: {f}")
    return f


VERSIONES = json.loads(_archivo_versiones().read_text("utf-8"))
MARCA = ".cauce-lab"
WINDOWS = os.name == "nt"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # 127.0.0.1 nunca por un proxy


# ------------------------------------------------------------------------------------------------ utilidades
def ahora() -> str:
    return dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


_REGISTRO: list = [None]        # archivo de registro detallado (E5); None = solo pantalla


def registrar_en(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _REGISTRO[0] = path


def decir(msg: str) -> None:
    print(msg, flush=True)
    if _REGISTRO[0] is not None:
        try:
            with open(_REGISTRO[0], "a", encoding="utf-8") as fh:
                fh.write(f"{dt.datetime.now().strftime('%H:%M:%S')} {msg}\n")
        except OSError:
            pass


def pid_vivo(pid: int) -> bool:
    """Sin señales: en Windows os.kill(pid, 0) TERMINA el proceso. Se consulta la lista de procesos."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if WINDOWS:
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                                 text=True, timeout=15).stdout
        except (OSError, subprocess.SubprocessError):
            return True                # ante la duda, se considera vivo (no se roba el bloqueo)
        return f'"{pid}"' in out
    return _proc_vivo(pid)


def _proc_vivo(pid: int) -> bool:
    """Linux/macOS. E8 (L2): un proceso zombi (terminado, a la espera de que su padre lo recoja) NO está vivo."""
    st = Path(f"/proc/{pid}/stat")
    if not st.parent.exists():
        if Path("/proc").is_dir():
            return False
        try:                           # sin /proc (macOS): señal 0, que en POSIX no hace nada al proceso
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
    try:
        estado = st.read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return estado not in ("Z", "X", "x")


def ocupante(d: Path) -> dict | None:
    """E8 (L1): quién tiene el laboratorio en uso, si es OTRO proceso vivo. None si nadie (o soy yo)."""
    try:
        otro = json.loads((d / ".en_uso").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    pid = otro.get("pid", 0)
    if pid == os.getpid() or not pid_vivo(pid):
        return None
    return otro


class Ocupado(SystemExit):
    pass


class Bloqueo:
    """Un solo lanzador a la vez por carpeta de laboratorio. Un bloqueo de un proceso que ya no existe se sustituye."""

    def __init__(self, d: Path, quien: str):
        self.f = d / ".en_uso"
        self.quien = quien

    def __enter__(self):
        for _ in range(2):
            try:
                fd = os.open(self.f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                try:
                    otro = json.loads(self.f.read_text("utf-8"))
                except (OSError, ValueError):
                    otro = {}
                if pid_vivo(otro.get("pid", 0)):
                    raise Ocupado(f"Ya hay otro lanzador del laboratorio en marcha ({otro.get('quien')}, PID "
                                  f"{otro.get('pid')}, desde {otro.get('desde')}). Espera a que termine o ciérralo.")
                self.f.unlink(missing_ok=True)       # bloqueo huérfano de una ejecución cortada
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"pid": os.getpid(), "quien": self.quien, "desde": ahora()}, fh)
            return self
        raise Ocupado("No se pudo tomar el bloqueo del laboratorio")

    def __exit__(self, *exc):
        try:
            if json.loads(self.f.read_text("utf-8")).get("pid") == os.getpid():
                self.f.unlink()
        except (OSError, ValueError):
            pass
        return False


def carpeta_por_omision() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home()) / "cauce-lab-integrado"


def prohibidas() -> list[Path]:
    out = [Path("C:/cauce-msi")]
    if os.environ.get("LOCALAPPDATA"):
        out.append(Path(os.environ["LOCALAPPDATA"]) / "CauceNetworkEngine")
    return out


def _dentro(a: Path, b: Path) -> bool:
    try:
        a.resolve().relative_to(b.resolve())
        return True
    except (ValueError, OSError):
        return False


def validar_carpeta(d: Path, crear: bool) -> None:
    for p in prohibidas():
        if _dentro(d, p) or _dentro(p, d):
            raise SystemExit(f"No se usa {d}: contiene o está dentro de una instalación existente ({p}).")
    if (d / ".env").exists() or (d / "monitor" / ".env").exists():
        raise SystemExit(f"{d} tiene un .env de Monitor: parece una instalación real. Elige otra carpeta.")
    if d.exists() and any(d.iterdir()) and not (d / MARCA).exists():
        raise SystemExit(f"{d} no está vacía y no la creó este laboratorio. Elige otra carpeta.")
    if not d.exists():
        if not crear:
            raise SystemExit(f"No existe {d}. Ejecuta primero la instalación (1_INSTALAR.cmd).")
        d.mkdir(parents=True)
    (d / MARCA).write_text("Carpeta del laboratorio integrado de Cauce. Se puede borrar entera.\n", "utf-8")


def puerto_libre(p: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", p)) != 0


def quien_usa(p: int) -> str:
    if not WINDOWS:
        return ""
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=15).stdout
        pids = {ln.split()[-1] for ln in out.splitlines() if f"127.0.0.1:{p} " in ln or f"0.0.0.0:{p} " in ln}
        nombres = []
        for pid in pids:
            t = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                               text=True, timeout=15).stdout.strip()
            nombres.append(f"PID {pid} {t.split(',')[0].strip(chr(34)) if t else ''}".strip())
        return ", ".join(nombres)
    except (OSError, subprocess.SubprocessError):
        return ""


def http(url: str, metodo: str = "GET", cuerpo=None, token: str | None = None, timeout: float = 5.0):
    req = urllib.request.Request(url, method=metodo, data=json.dumps(cuerpo).encode() if cuerpo is not None else None)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None
    except (OSError, ValueError):
        return None, None


DESPLAZAMIENTO_MAX = 500   # debe coincidir con scripts/distribucion/puertos.py (lo comprueba una prueba)


class DesplazamientoInvalido(SystemExit):
    """E31.1: un desplazamiento fuera de rango ya NO se convierte en 0 en silencio (con +600 los motores se habrían
    ido a los puertos base sin avisar). Impide el arranque con un mensaje claro."""


def desplazamiento_puertos() -> int:
    """CAUCE_LAB_DESPLAZAMIENTO_PUERTOS (0–500): segundo laboratorio en el mismo equipo, p. ej. una prueba larga mientras
    se trabaja en otro. Por omisión 0 (puertos de versiones.json). Un valor que no sea un entero de 0 a 500 detiene
    el arranque."""
    crudo = os.environ.get("CAUCE_LAB_DESPLAZAMIENTO_PUERTOS", "0") or "0"
    try:
        v = int(crudo)
    except ValueError:
        raise DesplazamientoInvalido(f"ERROR: CAUCE_LAB_DESPLAZAMIENTO_PUERTOS={crudo!r} no es un entero. No se arranca.")
    if not 0 <= v <= DESPLAZAMIENTO_MAX:
        raise DesplazamientoInvalido(f"ERROR: CAUCE_LAB_DESPLAZAMIENTO_PUERTOS={v} fuera de 0–{DESPLAZAMIENTO_MAX}. "
                                     "No se arranca (antes se usaba 0 en silencio).")
    return v


# Etiquetas y credenciales que crea el propio laboratorio (pasos 09b y 14). Nunca se toca nada que no empiece así.
PREFIJOS_DEL_LABORATORIO = ("lab-forms", "lab-supervision", "lab-sesion")


def limpiar_sobrantes_del_laboratorio(ne) -> dict:
    """E6 (demostrado): una validación cortada (Ctrl+C, apagón) deja en el motor su credencial y su sesión de prueba, y
    como las sesiones ahora se conservan tras reiniciar, la siguiente ejecución recibía 409 (etiqueta en uso o límite
    de sesiones) y los pasos 09b y 14 fallaban durante una hora.

    ``ne(ruta, metodo="GET", cuerpo=None) -> (estado, json)`` llama a la API con la credencial admin.
    - Se revocan las credenciales sobrantes del laboratorio (no tienen nada pendiente).
    - Se cierran las sesiones sobrantes del laboratorio que NO piden revisión: no hay nada que revisar.
    - Las que SÍ piden revisión NO se tocan ni se dan por revisadas: siguen hasta que una persona las resuelva o
      caduquen, y se informan. Las ejecuciones nuevas usan etiquetas únicas, así que no heredan esa marca.
    """
    out = {"credenciales_revocadas": 0, "sesiones_cerradas": 0, "sesiones_que_piden_revision": []}
    st, r = ne("/status/sessions")
    for x in ((r or {}).get("sessions") or []) if st == 200 and isinstance(r, dict) else []:
        if not str(x.get("label", "")).startswith(PREFIJOS_DEL_LABORATORIO):
            continue
        if x.get("requires_human"):
            out["sesiones_que_piden_revision"].append(x.get("label"))
        elif ne(f"/sessions/{x['id']}", "DELETE")[0] == 200:
            out["sesiones_cerradas"] += 1
    st, r = ne("/tokens")
    for t in ((r or {}).get("tokens") or []) if st == 200 and isinstance(r, dict) else []:
        if str(t.get("name", "")).startswith(PREFIJOS_DEL_LABORATORIO) and not t.get("revoked_at"):
            if ne(f"/tokens/{t['id']}", "DELETE")[0] in (200, 204):
                out["credenciales_revocadas"] += 1
    return out


# E8b: nombre de la credencial «review» del laboratorio. NO empieza por PREFIJOS_DEL_LABORATORIO: la limpieza de
# sobrantes no debe revocarla en cada validación (Monitor la usa mientras el laboratorio esté en marcha).
NOMBRE_CREDENCIAL_REVIEW = "monitor-lab-revisiones"
# E10: credencial «session» del puesto Forms NATIVO del laboratorio (no empieza por los prefijos que se limpian solos)
NOMBRE_CREDENCIAL_FORMS = "forms-lab-puesto"
# E17b: credencial EMISORA de Monitor: solo emite y revoca credenciales «session» de corta vida del puesto aislado
NOMBRE_CREDENCIAL_EMISOR = "monitor-lab-emisor"


def _validar_dentro_del_laboratorio(d: Path, archivo: Path) -> None:
    if not _dentro(Path(archivo).resolve(), Path(d).resolve()) or not (Path(d) / MARCA).exists():
        raise ValueError(f"la credencial solo se guarda dentro de un laboratorio marcado con {MARCA}: {archivo}")


def etiqueta_unica(prefijo: str) -> str:
    """E10: el instante en base 36 (6 caracteres). Antes eran 10 dígitos seguidos y Forms nativo rechaza, con razón,
    etiquetas con «números largos» (podrían ser datos personales): el paso 09b nativo no arrancaba."""
    n, b36 = int(time.time()), ""
    while n:
        n, r = divmod(n, 36)
        b36 = "0123456789abcdefghijklmnopqrstuvwxyz"[r] + b36
    return f"{prefijo}-{b36}"


def entorno_limpio(extra: dict[str, str]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("MONITOREO_", "CAUCE_", "PLAYWRIGHT_"))}
    env.update(extra)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


# E30 · T2: comprobar que Chromium ARRANCA (no basta con que exista un archivo). Se ejecuta con el Python de Forms y
# el mismo PLAYWRIGHT_BROWSERS_PATH que usará Forms al trabajar; abre una página local sin red y lee su título.
_SONDA_CHROMIUM = r"""
import os, sys
from playwright.sync_api import sync_playwright
exe = os.environ.get("CAUCE_BROWSER_PATH") or None
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, executable_path=exe)
    try:
        pg = b.new_page()
        pg.set_content("<title>cauce-sonda-chromium</title><p>ok</p>")
        t = pg.title()
        print("VERSION=" + b.version)
    finally:
        b.close()
sys.exit(0 if t == "cauce-sonda-chromium" else 3)
"""


class FuenteIncompatible(RuntimeError):
    """E30 · T12: una fuente de instalación (carpeta local o descarga) no corresponde al commit fijado."""


# E30 · T12: archivos sin los que un componente está incompleto (una descarga cortada o una carpeta equivocada)
ESENCIALES = {"monitor": ("requirements.txt", "monitoreo/__init__.py", "monitoreo/version.py", "monitoreo/app.py"),
              "forms": ("requirements.txt", "cauce_form_connector/__init__.py", "cauce_form_connector/web/app.py")}


def _exigir_completo(nombre: str, carpeta: Path) -> None:
    falta = [f for f in ESENCIALES.get(nombre, ()) if not (carpeta / f).is_file()]
    if falta:
        raise FuenteIncompatible(f"{nombre} está incompleto (faltan {', '.join(falta)}): no se instala")


class NavegadorNoFunciona(RuntimeError):
    """Chromium de Forms requerido y ausente o incapaz de arrancar: la instalación NO puede darse por buena."""


def verificar_chromium(py: str, env: dict[str, str], limite_s: float = 120.0) -> dict:
    """Arranca Chromium sin ventana con el Python de Forms y su entorno real. Devuelve {"ok", "version"|"error"}.
    Nunca toca la red: la página se crea en memoria."""
    try:
        r = subprocess.run([py, "-c", _SONDA_CHROMIUM], env=env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=limite_s)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    ver = next((ln.split("=", 1)[1].strip() for ln in r.stdout.splitlines() if ln.startswith("VERSION=")), None)
    if r.returncode == 0 and ver:
        return {"ok": True, "version": ver}
    err = (r.stderr or r.stdout).strip().splitlines()
    return {"ok": False, "error": (err[-1] if err else f"código {r.returncode}")[:300]}


class Lab:
    def __init__(self, d: Path):
        self.d = d
        self.p = {k: v + desplazamiento_puertos() for k, v in VERSIONES["puertos"].items()}
        self.estado_f = d / "estado.json"
        self.estado = self._leer_estado()

    def _leer_estado(self) -> dict:
        """estado.json ilegible (apagado a mitad de escritura, editado a mano...) no debe reventar con una traza
        (E6, demostrado). Se aparta como .corrupt-<fecha> para que nadie lo pierda y se sigue con un estado vacío:
        al-dia pedirá reinstalar (salida 3) y previo lo avisará."""
        if not self.estado_f.exists():
            return {}
        try:
            r = json.loads(self.estado_f.read_text("utf-8"))
            if isinstance(r, dict):
                return r
        except (OSError, UnicodeDecodeError, ValueError):
            pass
        base = f"{self.estado_f.name}.corrupt-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"
        destino, n = self.estado_f.with_name(base), 1
        while destino.exists():                     # en Windows rename no sobrescribe
            destino, n = self.estado_f.with_name(f"{base}-{n}"), n + 1
        try:
            self.estado_f.rename(destino)
            decir(f"  AVISO: {self.estado_f.name} estaba dañado; se apartó como {destino.name}. Hay que reinstalar.")
        except OSError:
            decir(f"  AVISO: {self.estado_f.name} está dañado y no se pudo apartar. Hay que reinstalar.")
        return {}

    # -------------------------------------------------------------------- rutas
    @property
    def ne(self) -> Path:
        return self.d / "network-engine"

    @property
    def monitor(self) -> Path:
        return self.d / "monitor"

    @property
    def forms(self) -> Path:
        return self.d / "forms"

    @property
    def navegadores(self) -> Path:
        return self.d / "datos" / "ms-playwright"

    def datos(self, *p) -> Path:
        r = self.d / "datos" / Path(*p)
        r.parent.mkdir(parents=True, exist_ok=True)
        return r

    def guardar(self) -> None:
        self.estado_f.write_text(json.dumps(self.estado, indent=2, ensure_ascii=False), "utf-8")

    def resultado(self, clave: str, datos: dict) -> dict:
        datos = {"cuando": ahora(), **datos}
        self.estado.setdefault("resultados", {})[clave] = datos
        self.guardar()
        return datos

    def py(self, cual: str) -> str:
        """Intérprete de Monitor o Forms (su entorno virtual) o, si se instaló con --sin-venv, el actual."""
        venv = (self.d / cual / ".venv" / ("Scripts" if WINDOWS else "bin") / ("python.exe" if WINDOWS else "python"))
        return str(venv) if venv.exists() else sys.executable

    # -------------------------------------------------------------------- instalación
    def _descargar(self, nombre: str, destino: Path, fuente_local: str | None) -> str:
        v = VERSIONES[nombre]
        if destino.exists():
            shutil.rmtree(destino)
        if fuente_local:
            src = Path(fuente_local)
            commit = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
            # E30 · T12: una fuente local debe estar EXACTAMENTE en el commit fijado y sin cambios sin confirmar
            if commit != v["commit"] and os.environ.get("CAUCE_LAB_ACEPTAR_COMMIT_DISTINTO") != "1":
                raise FuenteIncompatible(f"la fuente local de {nombre} está en {commit[:12] or 'una carpeta sin git'} y la "
                                         f"combinación fija {v['commit'][:12]}: no se instala")
            sucio = subprocess.run(["git", "-C", str(src), "status", "--porcelain", "--untracked-files=no"],
                                   capture_output=True, text=True).stdout.strip()
            if sucio and os.environ.get("CAUCE_LAB_ACEPTAR_COMMIT_DISTINTO") != "1":
                raise FuenteIncompatible(f"la fuente local de {nombre} tiene cambios sin confirmar: no se instala")
            shutil.copytree(src, destino, ignore=shutil.ignore_patterns(".git", ".venv", "node_modules", "data", "logs",
                                                                         "__pycache__", "reports", ".browsers"))
            _exigir_completo(nombre, destino)
            return commit or "copia local"
        url = f"https://codeload.github.com/{v['repo']}/zip/{v['commit']}"
        decir(f"  Descargando {nombre} {v['commit'][:7]} …")
        with urllib.request.urlopen(url, timeout=120) as r:            # repositorio público, commit exacto
            z = zipfile.ZipFile(io.BytesIO(r.read()))
        raiz = z.namelist()[0].split("/")[0]
        # E30 · T12: codeload nombra la carpeta «<repo>-<commit completo>»; si no casa, no es el commit pedido
        if not raiz.endswith(v["commit"]):
            raise FuenteIncompatible(f"la descarga de {nombre} no corresponde al commit fijado {v['commit'][:12]} ({raiz})")
        if any(n.startswith("/") or ".." in Path(n).parts for n in z.namelist()):
            raise FuenteIncompatible(f"la descarga de {nombre} trae rutas no admitidas")
        tmp = destino.with_name(destino.name + ".tmp")
        if tmp.exists():
            shutil.rmtree(tmp)
        z.extractall(tmp)
        (tmp / raiz).rename(destino)
        shutil.rmtree(tmp, ignore_errors=True)
        _exigir_completo(nombre, destino)
        return v["commit"]

    def _venv(self, cual: str, requisitos: str) -> None:
        """E30 · T5: si el componente trae ``requirements.lock`` (versiones exactas, las mismas que prueba su CI), se
        instala ese; si no, ``requisitos``. Se anota cuál se usó y su huella, para saber qué versiones hay instaladas."""
        carpeta = self.d / cual
        archivo = carpeta / "requirements.lock"
        if not archivo.exists():
            archivo = carpeta / requisitos
        decir(f"  Entorno de Python para {cual} con {archivo.name} (puede tardar unos minutos) …")
        subprocess.run([sys.executable, "-m", "venv", str(carpeta / ".venv")], check=True)
        subprocess.run([self.py(cual), "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r",
                        str(archivo)], check=True)
        self.estado.setdefault("requisitos", {})[cual] = {
            "archivo": archivo.name, "sha256": hashlib.sha256(archivo.read_bytes()).hexdigest(),
            "exactas": archivo.name == "requirements.lock"}

    def instalar(self, sin_venv: bool, sin_forms: bool, navegador_forms: bool, fuentes: dict[str, str]) -> dict:
        """E5: si ya había una instalación, se aparta en .anterior y se restaura si la nueva falla a medias."""
        anterior = self.d / ".anterior"
        if anterior.exists() and any(anterior.iterdir()):
            # E6: .anterior solo existe mientras se instala. Si está aquí, una instalación se cortó de golpe
            # (apagado, proceso matado, restauración a medias) y dejó la buena: se devuelve a su sitio ANTES de
            # empezar, para no perderla si esta también falla.
            self._restaurar_anterior(anterior)
            decir("  Se encontró una instalación cortada: se recuperó la anterior antes de reinstalar.")
        elif anterior.exists():
            shutil.rmtree(anterior, ignore_errors=True)
        partes = [x for x in (self.ne, self.monitor, self.forms, self.estado_f) if x.exists()]
        estado_previo = dict(self.estado)
        if partes and estado_previo.get("instalado") and not estado_previo.get("instalacion_en_curso"):
            anterior.mkdir()
            for x in partes:
                x.rename(anterior / x.name)
            decir(f"  Instalación anterior apartada en {anterior} (se restaura si esta falla)")
        self.estado = {k: v for k, v in estado_previo.items() if k in ("monitor_admin", "resultados")}
        self.estado["instalacion_en_curso"] = ahora()
        self.estado["sin_venv"] = bool(sin_venv)
        self.guardar()
        try:
            r = self._instalar(sin_venv, sin_forms, navegador_forms, fuentes)
        except BaseException as e:
            decir(f"La instalación falló: {type(e).__name__}: {e}")
            if anterior.exists():
                self._restaurar_anterior(anterior)
                decir("  Se restauró la instalación anterior: el laboratorio queda como estaba.")
            raise
        if anterior.exists():
            shutil.rmtree(anterior, ignore_errors=True)
        return r

    @staticmethod
    def _quitar(x: Path) -> None:
        """Quita lo instalado a medias. Tras un Ctrl+C, pip (o su hijo) puede seguir escribiendo un instante y
        rmtree deja la carpeta a medio borrar (E6, demostrado): se reintenta y, si no se puede, se aparta."""
        for _ in range(20):
            if x.is_dir():
                shutil.rmtree(x, ignore_errors=True)
            elif x.exists():
                try:
                    x.unlink()
                except OSError:
                    pass
            if not x.exists():
                return
            time.sleep(0.25)
        x.rename(x.with_name(f"{x.name}.a-medias-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"))

    def _restaurar_anterior(self, anterior: Path) -> None:
        for x in (self.ne, self.monitor, self.forms, self.estado_f):   # lo instalado a medias se quita entero
            if (anterior / x.name).exists() or x != self.estado_f:
                self._quitar(x)
        for x in list(anterior.iterdir()):
            x.rename(self.d / x.name)
        shutil.rmtree(anterior, ignore_errors=True)
        self.estado = self._leer_estado()

    def _instalar(self, sin_venv: bool, sin_forms: bool, navegador_forms: bool, fuentes: dict[str, str]) -> dict:
        decir(f"Instalando el laboratorio en {self.d}")
        ign = shutil.ignore_patterns(".git", "reports", "__pycache__", "*.pyc")
        if self.ne.exists():
            shutil.rmtree(self.ne)
        shutil.copytree(NE_REPO, self.ne, ignore=ign)
        commits = {"network_engine": subprocess.run(["git", "-C", str(NE_REPO), "rev-parse", "HEAD"], capture_output=True,
                                                    text=True).stdout.strip() or "sin git"}
        commits["monitor"] = self._descargar("monitor", self.monitor, fuentes.get("monitor"))
        if not sin_venv:
            self._venv("monitor", "requirements.txt")
        if not sin_forms:
            commits["forms"] = self._descargar("forms", self.forms, fuentes.get("forms"))
            if not sin_venv:
                self._venv("forms", "requirements.txt")
                if navegador_forms:
                    self.estado["navegador_forms"] = self._navegador_forms()
        self.estado.update({"instalado": ahora(), "commits": commits, "forms": not sin_forms})
        self.estado.pop("instalacion_en_curso", None)
        self.estado.setdefault("monitor_admin", secrets.token_urlsafe(14))      # solo laboratorio, datos ficticios
        self.guardar()
        return self.resultado("instalacion", {"ok": True, "commits": commits})

    def _navegador_forms(self) -> dict:
        """E30 · T2: instala Chromium para Forms y comprueba que ARRANCA en el contexto en que Forms lo usará. Si no,
        lanza NavegadorNoFunciona: `instalar` restaura la instalación anterior y devuelve error (antes se anotaba
        `navegador_forms: false` y la instalación decía PASA)."""
        env = entorno_limpio({"PLAYWRIGHT_BROWSERS_PATH": str(self.navegadores)})
        if os.environ.get("CAUCE_LAB_BROWSER_PATH"):           # solo pruebas automáticas: un Chromium ya instalado
            env["CAUCE_BROWSER_PATH"] = os.environ["CAUCE_LAB_BROWSER_PATH"]
            decir(f"  Chromium de Forms: se usa el indicado por CAUCE_LAB_BROWSER_PATH (pruebas automáticas)")
        else:
            # Chromium dentro de la carpeta del laboratorio, no en la caché global de Playwright del usuario.
            r = subprocess.run([self.py("forms"), "-m", "playwright", "install", "chromium"], check=False, env=env)
            if r.returncode != 0:
                raise NavegadorNoFunciona(f"Forms quedó sin navegador: «playwright install chromium» terminó con código "
                                          f"{r.returncode} (¿sin conexión o descarga bloqueada?)")
        v = verificar_chromium(self.py("forms"), env)
        if not v["ok"]:
            raise NavegadorNoFunciona(f"Forms quedó sin navegador: Chromium no arranca ({v.get('error')})")
        decir(f"  Chromium de Forms comprobado: arranca y abre una página (versión {v['version']})")
        return {"ok": True, "version": v["version"], "comprobado": ahora()}

    def desactualizado(self) -> list[str]:
        """Motivos por los que la copia instalada no corresponde a este paquete (vacío = al día). Sin estado.json:
        «sin instalar». Así el lanzador integral nunca prueba código viejo sin decirlo."""
        if not (self.d / "estado.json").exists():
            return ["sin instalar"]
        c = self.estado.get("commits") or {}
        motivos = []
        if self.estado.get("instalacion_en_curso") or not self.estado.get("instalado"):
            motivos.append("una instalación anterior no terminó")
        for nombre, carpeta in (("monitor", self.monitor), ("forms", self.forms)):
            if nombre == "forms" and not self.estado.get("forms", True):
                continue
            if not carpeta.exists():
                motivos.append(f"falta la carpeta de {nombre}")
            elif self.estado.get("sin_venv") is False and self.py(nombre) == sys.executable:
                motivos.append(f"falta el entorno de Python de {nombre}")
        head = subprocess.run(["git", "-C", str(NE_REPO), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        if head and c.get("network_engine") not in (head, "sin git"):
            motivos.append(f"Network Engine instalado {str(c.get('network_engine'))[:7]} y esta carpeta está en {head[:7]}")
        for nombre in ("monitor", "forms"):
            if nombre == "forms" and not self.estado.get("forms", True):
                continue
            fijado = VERSIONES[nombre]["commit"]
            if c.get(nombre) and c[nombre] != fijado:
                motivos.append(f"{nombre} instalado {c[nombre][:7]} y el fijado es {fijado[:7]}")
        if not (self.ne / "cauce").exists():
            motivos.append("falta la copia de Network Engine")
        # E30 · T2: Chromium de Forms se considera instalado solo si se COMPROBÓ que arranca (las instalaciones
        # anteriores anotaban solo el código de la descarga)
        nf = self.estado.get("navegador_forms")
        if self.estado.get("forms", True) and nf is not None and not (isinstance(nf, dict) and nf.get("ok")):
            motivos.append("Chromium de Forms sin comprobar o que no arranca")
        return motivos

    # -------------------------------------------------------------------- comprobaciones
    def comprobar_versiones(self) -> dict:
        def leer(p: Path, clave: str) -> str | None:
            try:
                for ln in p.read_text("utf-8").splitlines():
                    if ln.strip().startswith(clave):
                        return ln.split("=", 1)[1].strip().strip("\"'")
            except OSError:
                return None
            return None
        filas = [("network_engine", leer(self.ne / "cauce" / "__init__.py", "__version__")),
                 ("monitor", leer(self.monitor / "monitoreo" / "version.py", "VERSION"))]
        if self.estado.get("forms", True):
            filas.append(("forms", leer(self.forms / "pyproject.toml", "version")))
        det, ok = [], True
        for nombre, encontrada in filas:
            esperada = VERSIONES[nombre]["version"]
            bien = encontrada == esperada
            ok &= bien
            det.append({"componente": nombre, "esperada": esperada, "encontrada": encontrada, "ok": bien,
                        "commit": (self.estado.get("commits") or {}).get(nombre)})
        py_ok = sys.version_info >= (3, 10)
        return self.resultado("versiones", {"ok": ok and py_ok, "python": sys.version.split()[0], "detalle": det})

    def comprobar_puertos(self) -> dict:
        nuestros = set((self.estado.get("pids") or {}).keys())
        det, ok = [], True
        for nombre, p in self.p.items():
            libre = puerto_libre(p)
            mio = nombre in nuestros and not libre
            det.append({"servicio": nombre, "puerto": p, "libre": libre, "del_laboratorio": mio,
                        "usado_por": "" if libre or mio else quien_usa(p)})
            ok &= libre or mio
        otros = {"Monitor normal": 8000, "Forms normal": 8765, "Network Engine 0.2": 8780}
        info = [{"servicio": k, "puerto": v, "en_uso": not puerto_libre(v)} for k, v in otros.items()]
        return self.resultado("puertos", {"ok": ok, "detalle": det, "instalaciones_normales": info})

    # -------------------------------------------------------------------- servicios
    def _cfg_ne(self, modo: str, lab_url: str | None, objetivo: str | None = None) -> Path:
        cfg = {"data_dir": str(self.datos("network-engine", "x").parent), "api": {"port": self.p["network_engine"]},
               "lab": {"rotation_enabled": False},
               # 8 es el máximo del motor: una sesión sobrante que pide revisión no debe bloquear las pruebas (E6)
               "sessions": {"max": 8}}
        if modo == "real" and objetivo:
            host = objetivo.rpartition(":")[0]
            cfg["health"] = {"targets": [objetivo]}                          # solo abrir y cerrar TCP a ese destino
            cfg["lab"]["allowed_hosts"] = [host, "127.0.0.1", "localhost"]
        elif modo == "real":
            if not lab_url:
                raise SystemExit("El modo real necesita la URL de TU servidor de laboratorio (--lab-url).")
            from urllib.parse import urlsplit
            u = urlsplit(lab_url)
            cfg["health"] = {"targets": [f"{u.hostname}:{u.port or 80}"]}     # solo tu servidor, nunca terceros
            cfg["lab"]["allowed_hosts"] = [u.hostname, "127.0.0.1", "localhost"]
        f = self.datos("network-engine", "config.json")
        f.write_text(json.dumps(cfg, indent=2), "utf-8")
        return f

    def _lanzar(self, nombre: str, args: list[str], cwd: Path, env: dict[str, str]) -> int:
        log = open(self.datos("logs", f"{nombre}.log"), "a", encoding="utf-8")
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000} if WINDOWS else {"start_new_session": True}
        pr = subprocess.Popen(args, cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kw)
        self.estado.setdefault("pids", {})[nombre] = pr.pid
        ident = IP.identidad(pr.pid)                 # E31.3: identidad al nacer; `detener` solo termina lo que la repite
        if ident:
            self.estado.setdefault("identidades", {})[nombre] = ident
        else:
            self.estado.setdefault("identidades", {}).pop(nombre, None)
        self.guardar()
        return pr.pid

    def _esperar_puerto(self, p: int, limite: float) -> bool:
        t0 = time.time()
        while time.time() - t0 < limite:
            if not puerto_libre(p):
                return True
            time.sleep(0.5)
        return False

    def admin_ne(self) -> str | None:
        f = self.d / "datos" / "network-engine" / "api.token"
        if not f.exists():
            return None
        sys.path.insert(0, str(self.ne))
        from cauce.secrets_store import read_secret
        return read_secret(str(f))

    def crear_credencial(self, archivo: Path, nombre: str, ambito: str) -> bool:
        """Credencial de Network Engine para Monitor, creada con la orden oficial y guardada protegida (DPAPI en
        Windows) dentro de la carpeta del laboratorio. Nunca admin: la API no crea credenciales admin."""
        # E10: «session» SOLO para el puesto Forms nativo del laboratorio; nunca admin (la API no crea credenciales admin)
        permitido = (ambito in ("read", "review") or (ambito == "session" and nombre == NOMBRE_CREDENCIAL_FORMS)
                     or (ambito == "issuer" and nombre == NOMBRE_CREDENCIAL_EMISOR))
        if not permitido:
            raise ValueError(f"ámbito no permitido: {ambito} para {nombre}")
        _validar_dentro_del_laboratorio(self.d, archivo)
        # E17b: recién arrancado, el motor abre su puerto ANTES de dejar api.token; la orden falla («el motor no está en
        # marcha») si llega en ese hueco. Visto en la CI (credencial_read: False) y en la MSI. Se reintenta unos segundos.
        for intento in range(6):
            r = subprocess.run([sys.executable, "-m", "cauce", "--config", str(self.datos("network-engine", "config.json")),
                                "token", "create", "--name", nombre, "--scope", ambito, "--out", str(archivo)],
                               cwd=str(self.ne), capture_output=True, text=True, env=entorno_limpio({}))
            if r.returncode == 0 and archivo.exists():
                return True
            time.sleep(1.5)
        return False

    def iniciar_ne(self) -> bool:
        modo = self.estado.get("modo", "simulado")
        cfg = self.datos("network-engine", "config.json")
        args = [sys.executable, "-m", "cauce", "--config", str(cfg), "sim" if modo == "simulado" else "run",
                "--port", str(self.p["network_engine"])]
        self._lanzar("network_engine", args, self.ne, entorno_limpio({}))
        return self._esperar_puerto(self.p["network_engine"], 40)

    def iniciar_monitor(self) -> bool:
        token = self.datos("monitor.token")
        env_m = entorno_limpio({"MONITOREO_ENTORNO": "desarrollo", "MONITOREO_PUERTO": str(self.p["monitor"]),
                                "MONITOREO_DATA_DIR": str(self.datos("monitor", "x").parent),
                                "MONITOREO_ADMIN_PASSWORD": self.estado["monitor_admin"],
                                "MONITOREO_NETWORK_TOKEN_FILE": str(token), "MONITOREO_NETWORK_DIR": str(self.ne),
                                "MONITOREO_NETWORK_PUERTO": str(self.p["network_engine"]),
                                # la pantalla Red de Monitor resume la última validación integral (solo cifras)
                                "MONITOREO_RESULTADOS_VALIDACION": str(self.d / "informes"),
                                # E12: la ficha del expediente puede preparar el formulario en el puesto Forms LOCAL
                                "MONITOREO_FORMS_PUESTO_URL": f"http://127.0.0.1:{self.p['forms']}"})
        citas = self.datos("portal-citas", "control.token")
        if citas.exists():                    # E15: portal propio de citas (127.0.0.1:8200) → «Calendario lab» de Monitor
            env_m["MONITOREO_PORTAL_TOKEN_CONTROL"] = citas.read_text("utf-8").strip()
        revisiones = self.datos("monitor-revisiones.token")
        if revisiones.exists():               # E8b: solo laboratorio; sin el archivo, el centro de revisiones solo muestra
            env_m["MONITOREO_NETWORK_REVISIONES_TOKEN_FILE"] = str(revisiones)
        if self.puesto_aislado():
            # E14: Forms lo arrancará Monitor por la puerta de seguridad (firma + sonda + proxy), como la cuenta restringida
            import puesto_aislado as PA
            env_m.update(PA.env_monitor(self))
        else:
            # E14 (revisión de seguridad): Monitor y el puesto Forms comparten un secreto de esta instalación; Monitor
            # solo envía datos a quien demuestra tenerlo. Un Forms anterior a E14 no lo conoce: se omite para él.
            sec = self.secreto_puesto()
            if sec is not None:
                env_m["MONITOREO_FORMS_PUESTO_SECRETO_FILE"] = str(sec)
        self._lanzar("monitor", [self.py("monitor"), "-m", "monitoreo"], self.monitor, env_m)
        return self._esperar_puerto(self.p["monitor"], 90)

    def forms_nativo(self) -> bool:
        """E10: el Forms instalado trae la integración nativa con Network Engine (0.2.0rc1 o posterior)."""
        return (self.forms / "cauce_form_connector" / "red" / "diagnostico.py").exists()

    def puesto_aislado(self) -> bool:
        """E14: ¿este laboratorio arranca Forms aislado? Solo si se pidió (CAUCE_LAB_PUESTO_SEGURO=1) y el equipo lo
        tiene todo. Si se pidió y falta algo, NO se cae al modo sin aislar: iniciar_forms lo dice y no arranca Forms."""
        import puesto_aislado as PA
        return PA.pedido()

    def secreto_puesto(self) -> Path | None:
        """Secreto Monitor↔Forms del laboratorio sin aislar (archivo en datos/, solo del dueño). None si el Forms
        instalado es anterior a E14 (no sabría responder al reto y Monitor no le enviaría nada)."""
        try:
            conoce = any("CAUCE_MONITOR_SECRETO" in f.read_text("utf-8", errors="replace")
                         for f in (self.forms / "cauce_form_connector").rglob("*.py"))
        except OSError:
            conoce = False
        if not conoce:
            return None
        f = self.datos("forms-monitor.secreto")
        if not f.exists():
            f.write_text(secrets.token_urlsafe(32), "utf-8")
        return f

    def iniciar_forms(self) -> bool:
        if self.puesto_aislado():
            import puesto_aislado as PA
            falta = PA.faltantes(self) + PA.conector_al_dia(self)
            if falta:
                for x in falta:
                    decir(f"  Puesto aislado NO disponible: {x}")
                decir("  Forms no se arranca sin aislamiento en esta instalación.")
                self.estado["puesto_aislado"] = {"ok": False, "motivo": "; ".join(falta)}
                self.guardar()
                return False
            ok, motivo = PA.arrancar(self, decir=decir)
            decir(f"  Puesto Forms aislado: {'ACTIVO' if ok else 'NO ARRANCÓ'} · {motivo}")
            self.estado["puesto_aislado"] = {"ok": ok, "motivo": motivo}
            self.estado["forms_nativo"] = ok
            self.guardar()
            return ok
        env_f = entorno_limpio({"CAUCE_AUDIT_PATH": str(self.datos("forms", "audit.jsonl")),
                                "CAUCE_PROFILES_DIR": str(self.datos("forms", "profiles", "x").parent)})
        # E11: el puesto usa el Chromium que instaló el laboratorio (datos/ms-playwright); sin esto, la ventana de Forms
        # de la demostración buscaba el navegador en la carpeta global del usuario y no podía rellenar.
        if self.navegadores.exists():
            env_f["PLAYWRIGHT_BROWSERS_PATH"] = str(self.navegadores)
        # E12: los perfiles de formulario aprobados viven con los DATOS del laboratorio (sobreviven a reinstalar).
        env_f["CAUCE_FORMULARIOS_DIR"] = str(self.datos("forms", "formularios", "x").parent)
        # E12: la modalidad automática de Forms sigue APAGADA salvo que quien arranca lo pida expresamente; aun así
        # Forms solo la admite en el portal propio idempotente y tras escribir la frase de cada lote.
        if os.environ.get("CAUCE_LAB_FORMS_AUTOMATICA") == "1":
            env_f["CAUCE_FORMS_AUTOMATICA"] = "1"
        # Solo pruebas automáticas (nube o CI sin pantalla): navegador fijo y sin ventana.
        if os.environ.get("CAUCE_LAB_BROWSER_PATH"):
            env_f["CAUCE_BROWSER_PATH"] = os.environ["CAUCE_LAB_BROWSER_PATH"]
        if os.environ.get("CAUCE_LAB_HEADLESS") == "1":
            env_f["CAUCE_HEADLESS"] = "1"
        if self.forms_nativo():
            # E10: Forms NATIVO latiendo a Network Engine con su PROPIA credencial «session» (nunca admin ni review),
            # registro de operaciones y puesto dentro de la carpeta del laboratorio.
            cred = self.datos("forms-session.token")
            if not cred.exists():
                self.crear_credencial(cred, NOMBRE_CREDENCIAL_FORMS, "session")
            if cred.exists():
                env_f.update({"CAUCE_NE_SESSION_TOKEN_FILE": str(cred), "CAUCE_NE_PORT": str(self.p["network_engine"]),
                              "CAUCE_FORMS_DATA_DIR": str(self.datos("forms", "estado", "x").parent),
                              "CAUCE_FORMS_PUESTO": NOMBRE_CREDENCIAL_FORMS})
                if self.estado.get("modo", "simulado") == "simulado":
                    env_f["CAUCE_NE_CONNECTION_ID"] = "sim-a"
            self.estado["forms_nativo"] = cred.exists()
            self.guardar()
        sec = self.secreto_puesto()
        if sec is not None:
            env_f["CAUCE_MONITOR_SECRETO_FILE"] = str(sec)
        self._lanzar("forms", [self.py("forms"), "-m", "cauce_form_connector.web.app", "--port", str(self.p["forms"]),
                               "--no-open"], self.forms, env_f)
        return self._esperar_puerto(self.p["forms"], 60)

    def iniciar(self, modo: str, lab_url: str | None, abrir: bool, objetivo: str | None = None) -> dict:
        self.estado["modo"], self.estado["lab_url"], self.estado["objetivo"] = modo, lab_url, objetivo
        self.guardar()
        if modo == "real" and objetivo:
            host, _, puerto = objetivo.rpartition(":")
            try:
                with socket.create_connection((host, int(puerto)), timeout=8):
                    pass
            except (OSError, ValueError):
                return self.resultado("inicio", {"ok": False, "motivo": f"no se pudo abrir una conexión TCP a {objetivo}"})
        elif modo == "real":
            st, _ = http((lab_url or "").rstrip("/") + "/ok", timeout=8)
            if st != 200:
                return self.resultado("inicio", {"ok": False, "motivo": (
                    f"tu servidor de laboratorio no responde en {lab_url}/ok. Arranca SERVIDOR_LABORATORIO.cmd en el otro "
                    "equipo y comprueba desde el teléfono (solo datos móviles) que esa dirección abre.")})
        pu = self.comprobar_puertos()
        if not pu["ok"]:
            for x in pu["detalle"]:
                if not x["libre"] and not x["del_laboratorio"]:
                    decir(f"  Puerto {x['puerto']} ({x['servicio']}) ocupado {x['usado_por']}")
            return self.resultado("inicio", {"ok": False, "motivo": "puertos ocupados: no se arrancó nada"})
        self._cfg_ne(modo, lab_url, objetivo)
        det = {}
        decir("  Network Engine …")
        det["network_engine"] = self.iniciar_ne()
        token = self.datos("monitor.token")
        if det["network_engine"] and not token.exists():
            det["credencial_read"] = self.crear_credencial(token, "monitor-lab", "read")
        # E8b · SOLO laboratorio: credencial de mínimo privilegio («review»: ver y resolver revisiones pendientes;
        # no lee el estado ni crea sesiones), en un archivo DISTINTO del de lectura, para el centro de revisiones.
        revisiones = self.datos("monitor-revisiones.token")
        if det["network_engine"] and not revisiones.exists():
            det["credencial_review"] = self.crear_credencial(revisiones, NOMBRE_CREDENCIAL_REVIEW, "review")
        # E17b · con el puesto aislado: Monitor entrega a CADA sesión del puesto su propia credencial «session» de corta
        # vida y la revoca al cerrar; para eso recibe una credencial «issuer» (no puede hacer nada más).
        emisor = self.datos("monitor-emisor.token")
        if det["network_engine"] and self.puesto_aislado() and not emisor.exists():
            det["credencial_emisor"] = self.crear_credencial(emisor, NOMBRE_CREDENCIAL_EMISOR, "issuer")
        decir("  Monitor …")
        det["monitor"] = self.iniciar_monitor()
        if self.estado.get("forms", True) and self.forms.exists():
            decir("  Forms …")
            det["forms"] = self.iniciar_forms()
        ok = all(det.values())
        if ok and abrir:
            self.abrir()
        return self.resultado("inicio", {"ok": ok, "modo": modo, "servicios": det})

    def situacion(self) -> dict:
        """E14: lo que necesita un panel para pintar el estado sin terminal. Solo lee; sin credenciales."""
        import puesto_aislado as PA
        instalado = (self.d / "estado.json").exists()
        out = {"carpeta": str(self.d), "instalado": instalado and bool(self.estado.get("instalado")),
               "commits": {k: str(v)[:12] for k, v in (self.estado.get("commits") or {}).items()},
               "desactualizado": self.desactualizado() if instalado else ["sin instalar"],
               "motores": {}, "aislado": {"pedido": PA.pedido()}}
        for nombre in ("network_engine", "monitor", "forms"):
            puerto = self.p[nombre]
            out["motores"][nombre] = {"puerto": puerto, "en_marcha": not puerto_libre(puerto)}
        if PA.pedido():
            out["aislado"]["faltantes"] = PA.faltantes(self)
            out["aislado"]["conector"] = PA.conector_al_dia(self) if instalado else ["sin instalar"]
            if out["motores"]["monitor"]["en_marcha"]:
                e = PA.estado(self)
                out["aislado"]["puesto"] = {k: e.get(k) for k in ("estado", "desde", "puerta", "ultimo_fin", "firma", "motivo")}
        otro = ocupante(self.d)
        out["ocupado_por"] = {"quien": otro.get("quien"), "desde": otro.get("desde")} if otro else None
        return out

    def abrir(self) -> None:
        import webbrowser
        url = f"http://127.0.0.1:{self.p['monitor']}/#red"
        decir(f"  Monitor: {url}  (usuario admin, contraseña en {self.estado_f})")
        webbrowser.open(url)

    def _cmdline(self, pid: int) -> str:
        if WINDOWS:
            # wmic ya no viene en Windows 11 24H2 ni en Windows Server 2025: primero PowerShell (CIM), wmic solo de respaldo
            for orden in (["powershell", "-NoProfile", "-Command",
                           f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
                          ["wmic", "process", "where", f"ProcessId={int(pid)}", "get", "CommandLine"]):
                try:
                    r = subprocess.run(orden, capture_output=True, text=True, timeout=30)
                except (OSError, subprocess.SubprocessError):
                    continue
                if r.returncode == 0 and r.stdout.strip():
                    return r.stdout
            return ""
        try:
            return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            return ""

    def detener(self, solo: str | None = None, forzar: bool = False) -> dict:
        # E8 (L1): 4_DETENER mataba sin aviso los motores de una validación en curso (la dejaba contaminada).
        otro = ocupante(self.d)
        if otro and not forzar:
            raise Ocupado(f"Hay una validación en curso ({otro.get('quien')}, PID {otro.get('pid')}, desde "
                          f"{otro.get('desde')}). No se detiene nada. Para cancelarla de forma segura pulsa Ctrl+C en su "
                          f"ventana (guarda el informe parcial). Solo si esa ventana ya no responde: 4_DETENER.cmd --forzar")
        if otro:
            linea = {"cuando": ahora(), "validacion": otro, "aviso": "detención forzada: esa validación NO cuenta"}
            try:
                (self.d / "informes").mkdir(parents=True, exist_ok=True)
                with open(self.d / "informes" / "detenciones_forzadas.jsonl", "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(linea, ensure_ascii=False) + "\n")
            except OSError:
                pass
            decir(f"AVISO: se detiene a la fuerza una validación en curso ({otro.get('quien')}). Esa validación no "
                  f"cuenta como aprobada; queda anotado en informes/detenciones_forzadas.jsonl")
        hechos = {}
        if self.puesto_aislado() and solo in (None, "forms", "monitor") and not puerto_libre(self.p["monitor"]):
            import puesto_aislado as PA             # cierre ordenado: Monitor revoca la credencial y limpia la cuenta
            try:
                hechos["puesto_aislado"] = PA.detener(self)
            except Exception as e:  # noqa: BLE001 - al parar Monitor, Windows cierra el Job de Forms igualmente
                hechos["puesto_aislado"] = f"no se pudo pedir el cierre ({type(e).__name__})"
        for nombre, pid in list((self.estado.get("pids") or {}).items()):
            if solo and nombre != solo:
                continue
            marcas = {"network_engine": "cauce", "monitor": "monitoreo", "forms": "cauce_form_connector"}
            # E31.3: nada se termina sin demostrar su identidad (hora de creación, ejecutable y órdenes registrados al
            # arrancar; sin registro, marca + carpeta de esta instalación + que no haya nacido después del estado).
            try:
                ref = (self.d / "estado.json").stat().st_mtime
            except OSError:
                ref = None
            r = IP.terminar(pid, registro=(self.estado.get("identidades") or {}).get(nombre), raices=(self.d,),
                            marcas=(marcas[nombre],), referencia=ref)
            if not r["terminado"] and not r.get("ausente"):
                hechos[nombre] = "NO se terminó: " + r["motivo"]
                continue                       # se conserva su PID en el estado: lo decide una persona
            if r.get("ausente"):
                hechos[nombre] = "ya no estaba en marcha"
            else:
                puerto = self.p[nombre]
                t0 = time.time()
                while not puerto_libre(puerto) and time.time() - t0 < 15:       # espera a que suelte el puerto
                    time.sleep(0.3)
                hechos[nombre] = "detenido" if puerto_libre(puerto) else "no soltó el puerto"
            self.estado["pids"].pop(nombre, None)
            (self.estado.get("identidades") or {}).pop(nombre, None)
        self.guardar()
        return hechos

    # -------------------------------------------------------------------- comprobación previa (E5)
    def previo(self) -> dict:
        """Lo que puede impedir una validación, ANTES de empezar. bloqueante=True detiene el lanzador."""
        det = []

        def item(nombre, ok, detalle, bloqueante=True):
            det.append({"nombre": nombre, "ok": bool(ok), "bloqueante": bloqueante and not ok, "detalle": detalle})

        v = sys.version_info
        item("python", v >= (3, 11), f"{v.major}.{v.minor}.{v.micro} ({sys.executable})"
             + ("" if v >= (3, 11) else ": hace falta 3.11 o superior (recomendado 3.13 de python.org)"))
        if WINDOWS and not shutil.which("py"):
            item("lanzador py", False, "no está; se usa «python» (aviso: el lanzador funciona igual)", bloqueante=False)
        item("git", shutil.which("git") is not None,
             "presente" if shutil.which("git") else "no está: hace falta para «git pull»; la instalación no lo necesita",
             bloqueante=False)
        base = self.d
        while not base.exists() and base != base.parent:     # E30: carpeta nueva y anidada → el primer antecesor que exista
            base = base.parent
        try:
            libre_gb = shutil.disk_usage(base).free / 1e9
        except OSError:
            libre_gb = -1
        hace_falta = 3.0 if self.desactualizado() else 0.5
        item("espacio en disco", libre_gb >= hace_falta, f"{libre_gb:.1f} GB libres; hacen falta {hace_falta:.1f} GB")
        try:
            base.mkdir(parents=True, exist_ok=True)
            t = base / f".prueba-escritura-{os.getpid()}"
            t.write_text("x", "utf-8")
            t.unlink()
            item("permiso de escritura", True, str(base))
        except OSError as e:
            item("permiso de escritura", False, f"{base}: {e}")
        p = self.comprobar_puertos() if self.estado_f.exists() else {"detalle": [
            {"servicio": k, "puerto": x, "libre": puerto_libre(x), "del_laboratorio": False, "usado_por": quien_usa(x)}
            for k, x in self.p.items()]}
        ajenos = [f"{x['puerto']} ({x.get('usado_por') or 'otro programa'})" for x in p["detalle"]
                  if not x["libre"] and not x["del_laboratorio"]]
        propios = [x["servicio"] for x in p["detalle"] if x["del_laboratorio"]]
        item("puertos del laboratorio", not ajenos, "libres" if not ajenos and not propios else
             ("ocupados por otro programa: " + ", ".join(ajenos) + ". No se cierra nada ajeno: ciérralo tú o usa "
              "CAUCE_LAB_DESPLAZAMIENTO_PUERTOS") if ajenos else "en uso por el propio laboratorio: " + ", ".join(propios))
        item("procesos sobrantes del laboratorio", not propios,
             "ninguno" if not propios else "de una ejecución anterior: se detendrán (solo los del laboratorio)",
             bloqueante=False)
        f = self.d / ".en_uso"
        otro = {}
        if f.exists():
            try:
                otro = json.loads(f.read_text("utf-8"))
            except (OSError, ValueError):
                otro = {}
        en_uso = bool(otro) and pid_vivo(otro.get("pid", 0)) and otro.get("pid") != os.getpid()
        item("otra ejecución en marcha", not en_uso, f"PID {otro.get('pid')} desde {otro.get('desde')}" if en_uso else "no")
        motivos = self.desactualizado() if self.d.exists() else ["sin instalar"]
        item("instalación", True, "al día" if not motivos else "se reinstalará: " + "; ".join(motivos), bloqueante=False)
        return {"ok": not any(x["bloqueante"] for x in det), "detalle": det, "reinstalar": bool(motivos),
                "sobrantes": propios}

    # -------------------------------------------------------------------- consultas
    def monitor_token(self) -> str | None:
        st, r = http(f"http://127.0.0.1:{self.p['monitor']}/api/auth/login", "POST",
                     {"username": "admin", "password": self.estado.get("monitor_admin", "")})
        return r.get("token") if st == 200 and isinstance(r, dict) else None

    def red(self, tok: str) -> dict:
        st, r = http(f"http://127.0.0.1:{self.p['monitor']}/api/red", token=tok)
        return r if st == 200 and isinstance(r, dict) else {}

    def esperar_red(self, tok: str, cond, limite: float) -> tuple[bool, float, dict]:
        t0, r = time.time(), {}
        while time.time() - t0 < limite:
            r = self.red(tok)
            if r and cond(r):
                return True, round(time.time() - t0, 1), r
            time.sleep(1.0)
        return False, round(time.time() - t0, 1), r

    def diagnostico(self) -> dict:
        out = {"modo": self.estado.get("modo")}
        adm = self.admin_ne()
        st, d = http(f"http://127.0.0.1:{self.p['network_engine']}/api/v1/diagnostics", token=adm) if adm else (None, None)
        out["network_engine"] = {"responde": st == 200,
                                 **({k: d.get(k) for k in ("version", "mode", "rotation_enabled", "global_routes_modified",
                                                           "connections", "routers")} if isinstance(d, dict) else {})}
        st, c = http(f"http://127.0.0.1:{self.p['network_engine']}/api/v1/status/connectivity", token=adm) if adm else (None, None)
        if isinstance(c, dict):
            out["conectividad"] = {"state": c.get("state"), "reason": c.get("reason"),
                                   "enlaces": [{"tipo": x.get("kind"), "salud": x.get("health"), "latencia_ms": x.get("avg_latency_ms"),
                                                "medida_hace_s": x.get("last_probe_age_s"), "vieja": x.get("stale")}
                                               for x in c.get("connections") or []]}
        tok = self.monitor_token()
        out["monitor"] = {"responde": tok is not None}
        if tok:
            r = self.red(tok)
            out["monitor"].update({"pantalla_red": r.get("network_engine"), "internet": r.get("internet"),
                                   "interfaces": len(r.get("interfaces") or [])})
        if self.estado.get("forms", True):
            out["forms"] = {"responde": not puerto_libre(self.p["forms"])}
        ok = out["network_engine"]["responde"] and out["monitor"].get("pantalla_red") == "disponible"
        return self.resultado("diagnostico", {"ok": bool(ok), **out})

    # -------------------------------------------------------------------- pruebas
    def prueba_ne_apagado(self) -> dict:
        tok = self.monitor_token()
        if not tok:
            return self.resultado("ne_apagado", {"ok": False, "motivo": "Monitor no responde: inicia el laboratorio"})
        pasos = []
        ok0, t, _ = self.esperar_red(tok, lambda r: r.get("network_engine") == "disponible", 60)
        pasos.append({"paso": "Monitor ve Network Engine disponible", "ok": ok0, "s": t})
        self.detener("network_engine")
        ok1, t, r = self.esperar_red(tok, lambda r: r.get("network_engine") in ("no_disponible", "desactualizado"), 90)
        pasos.append({"paso": "Network Engine apagado: Monitor lo indica", "ok": ok1, "s": t, "estado": r.get("network_engine")})
        sanas = [i for i in r.get("interfaces") or [] if i.get("salud") == "SANA"]
        pasos.append({"paso": "Ninguna interfaz se muestra sana sin Network Engine", "ok": not sanas})
        st, _ = http(f"http://127.0.0.1:{self.p['monitor']}/api/info", token=tok)
        pasos.append({"paso": "Monitor sigue respondiendo", "ok": st == 200})
        if self.estado.get("forms", True):
            pasos.append({"paso": "Forms sigue respondiendo", "ok": not puerto_libre(self.p["forms"])})
        self.iniciar_ne()
        ok2, t, r = self.esperar_red(tok, lambda r: r.get("network_engine") == "disponible" and r.get("interfaces"), 150)
        pasos.append({"paso": "Network Engine vuelve: Monitor se reengancha solo", "ok": ok2, "s": t})
        return self.resultado("ne_apagado", {"ok": all(p["ok"] for p in pasos), "evidencia": "LOCAL (sin cortar la red)",
                                             "pasos": pasos})

    def prueba_interrupcion(self, steps: int) -> dict:
        modo = self.estado.get("modo", "simulado")
        if modo == "real":
            out = self.d / "informes" / f"fieldcheck-{dt.datetime.now():%Y%m%d-%H%M%S}"
            decir("  Prueba física guiada (te pedirá desconectar y reconectar un enlace).")
            destino = (["--objetivo", self.estado["objetivo"]] if self.estado.get("objetivo")
                       else ["--lab-url", self.estado["lab_url"], "--steps", str(steps)])
            r = subprocess.run([sys.executable, "-m", "cauce", "fieldcheck", *destino, "--out", str(out), "--engines", "lab",
                                "--lab-port-offset", str(desplazamiento_puertos())],
                               cwd=str(self.ne), env=entorno_limpio({}))
            js = out / "fieldcheck.json"
            res = json.loads(js.read_text("utf-8")) if js.exists() else {}
            return self.resultado("interrupcion", {"ok": r.returncode == 0, "evidencia": res.get("evidence_type", "FÍSICA"),
                                                   "informe": str(out / "fieldcheck.md"), "fallos": res.get("failed")})
        tok, adm = self.monitor_token(), self.admin_ne()
        if not tok or not adm:
            return self.resultado("interrupcion", {"ok": False, "motivo": "inicia el laboratorio primero"})
        base = f"http://127.0.0.1:{self.p['network_engine']}/api/v1"
        pasos = []
        clave = lambda e: (e.get("ts"), e.get("evento"), e.get("interfaz"))          # noqa: E731
        vistos = {clave(e) for e in self.red(tok).get("eventos") or []}               # solo cuentan los eventos NUEVOS

        def nuevo(tipo):
            return lambda r: any(e.get("tipo") == tipo and clave(e) not in vistos for e in r.get("eventos") or [])
        st, _ = http(base + "/sim/connections/sim-a/state", "POST", {"state": "down"}, adm)
        pasos.append({"paso": "Se corta el enlace simulado principal", "ok": st == 200})
        ok, t, r = self.esperar_red(tok, nuevo("perdida"), 90)
        pasos.append({"paso": "Monitor muestra la pérdida", "ok": ok, "s": t})
        vistos |= {clave(e) for e in r.get("eventos") or []}
        st, _ = http(base + "/sim/connections/sim-a/state", "POST", {"state": "up"}, adm)
        pasos.append({"paso": "Se reconecta el enlace simulado", "ok": st == 200})
        ok, t, r = self.esperar_red(tok, nuevo("recuperada"), 150)
        pasos.append({"paso": "Monitor muestra la recuperación", "ok": ok, "s": t})
        return self.resultado("interrupcion", {"ok": all(p["ok"] for p in pasos),
                                               "evidencia": "SIMULADA (no vale como validación física)", "pasos": pasos})

    def entorno_forms(self) -> dict[str, str]:
        hosts = self.datos("forms", "allowed_hosts.json")
        hosts.write_text(json.dumps({"allowed_hosts": []}), "utf-8")      # solo 127.0.0.1/localhost: nada de terceros
        extra = {"CAUCE_AUDIT_PATH": str(self.datos("forms", "audit.jsonl")),
                 "CAUCE_PROFILES_DIR": str(self.datos("forms", "profiles", "x").parent),
                 "CAUCE_ALLOWED_HOSTS_FILE": str(hosts), "CAUCE_HEADLESS": "1",
                 "PLAYWRIGHT_BROWSERS_PATH": str(self.navegadores)}
        if os.environ.get("CAUCE_LAB_BROWSER_PATH"):                    # solo pruebas automáticas: un Chromium ya instalado
            extra["CAUCE_BROWSER_PATH"] = os.environ["CAUCE_LAB_BROWSER_PATH"]
        return entorno_limpio(extra)

    def _forms_cli(self, *args: str, timeout: float = 180) -> tuple[int, object, str]:
        r = subprocess.run([self.py("forms"), "-m", "cauce_form_connector", *args], cwd=str(self.forms),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=self.entorno_forms(),
                           timeout=timeout)
        try:
            datos = json.loads(r.stdout) if r.stdout.strip() else None
        except ValueError:
            datos = None
        return r.returncode, datos, (r.stderr or "")[-400:]

    def prueba_forms(self) -> dict:
        """Forms con navegador real SOLO sobre el portal de laboratorio que sirve su propia interfaz (127.0.0.1),
        con datos ficticios. `fill` nunca envía el formulario."""
        if not (self.estado.get("forms", True) and self.forms.exists()):
            return self.resultado("forms_navegador", {"ok": False, "motivo": "Forms no está instalado en el laboratorio"})
        if not (self.estado.get("navegador_forms") or os.environ.get("CAUCE_LAB_BROWSER_PATH")):
            return self.resultado("forms_navegador", {"ok": False, "omitida": True, "motivo":
                                  "sin Chromium para Forms: ejecuta 1_INSTALAR.cmd --navegador-forms"})
        if puerto_libre(self.p["forms"]):
            return self.resultado("forms_navegador", {"ok": False, "motivo": "inicia el laboratorio primero"})
        url = f"http://127.0.0.1:{self.p['forms']}/lab/01_tradicional.html"
        pasos = []
        rc, _, err = self._forms_cli("analyze", "--url", "https://example.com/formulario", "--authorized")
        pasos.append({"paso": "Forms rechaza un sitio de terceros no autorizado (no navega)", "ok": rc == 3, "rc": rc})
        rc, an, err = self._forms_cli("analyze", "--url", url)
        campos = len((an or {}).get("all_fields") or [c for f in (an or {}).get("forms") or [] for c in f.get("fields") or []])
        pasos.append({"paso": "Forms abre el portal de laboratorio con Chromium y detecta campos", "ok": rc == 0 and campos > 0,
                      "rc": rc, "campos": campos, **({"error": err} if rc else {})})
        captura = self.d / "informes" / "forms_relleno_laboratorio.png"
        captura.parent.mkdir(parents=True, exist_ok=True)
        datos = str(self.forms / "sample_data" / "personas_ficticias.json")
        rc, rel, err = self._forms_cli("fill", "--url", url, "--data", datos, "--row", "0", "--screenshot", str(captura))
        rel = rel if isinstance(rel, dict) else {}
        pasos.append({"paso": "Forms rellena el formulario de laboratorio con datos ficticios y lo verifica (sin enviar)",
                      "ok": rc == 0, "rc": rc, "codigo": rel.get("codigo"), "verificado": rel.get("ok"),
                      "captura": str(captura) if captura.exists() else None, **({"error": err} if rc not in (0, 2, 4) else {})})
        return self.resultado("forms_navegador", {"ok": all(p["ok"] for p in pasos),
                                                  "evidencia": "LOCAL (portal propio de laboratorio, datos ficticios, sin envío)",
                                                  "pasos": pasos})

    # -------------------------------------------------------------------- informe
    def informe(self) -> Path:
        r = self.estado.get("resultados") or {}
        lin = ["# Laboratorio integrado de Cauce: informe", "",
               f"- Generado: {ahora()} · carpeta: `{self.d}` · modo: **{self.estado.get('modo', '—')}**",
               f"- Commits: {json.dumps(self.estado.get('commits') or {}, ensure_ascii=False)}",
               "- Las pruebas en modo **simulado** no valen como validación física. Solo el modo **real** con dos enlaces lo es.",
               "", "| Prueba | Resultado | Cuándo | Evidencia |", "|---|---|---|---|"]
        nombres = {"instalacion": "Instalación", "versiones": "Versiones compatibles", "puertos": "Puertos",
                   "inicio": "Inicio de servicios", "diagnostico": "Diagnóstico de conectividad",
                   "ne_apagado": "Monitor con Network Engine apagado", "interrupcion": "Interrupción y recuperación",
                   "forms_navegador": "Forms con navegador en el portal de laboratorio"}
        for k, n in nombres.items():
            x = r.get(k)
            if x:
                res = "OMITIDA" if x.get("omitida") else ("PASA" if x.get("ok") else "FALLA")
                lin.append(f"| {n} | {res} | {x.get('cuando')} | {x.get('evidencia', '—')} |")
            else:
                lin.append(f"| {n} | no ejecutada | — | — |")
        lin += ["", "## Detalle", "", "```json", json.dumps(r, indent=2, ensure_ascii=False), "```", ""]
        f = self.d / "informes" / "INFORME_LABORATORIO.md"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("\n".join(lin), "utf-8")
        (f.with_suffix(".json")).write_text(json.dumps({"estado": {k: v for k, v in self.estado.items() if k != "monitor_admin"}},
                                                       indent=2, ensure_ascii=False), "utf-8")
        return f


def imprimir(titulo: str, r: dict) -> None:
    decir(f"\n{titulo}: {'PASA' if r.get('ok') else 'FALLA'}")
    for p in r.get("pasos") or r.get("detalle") or []:
        if isinstance(p, dict):
            ok = p.get("ok", p.get("libre"))
            texto = p.get("paso") or p.get("componente") or p.get("servicio")
            extra = {k: v for k, v in p.items() if k not in ("ok", "paso", "componente", "servicio")}
            decir(f"  [{'OK' if ok else 'XX'}] {texto} {extra}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Laboratorio integrado de Cauce (Monitor + Forms + Network Engine)")
    ap.add_argument("--dir", default=str(carpeta_por_omision()), help="Carpeta del laboratorio")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("instalar")
    pi.add_argument("--sin-venv", action="store_true", help="usar el Python actual (pruebas automáticas)")
    pi.add_argument("--sin-forms", action="store_true")
    pi.add_argument("--navegador-forms", action="store_true", help="instalar Chromium para Forms (~150 MB)")
    pi.add_argument("--fuente-monitor", help="copiar Monitor de esta carpeta en vez de descargarlo")
    pi.add_argument("--fuente-forms", help="copiar Forms de esta carpeta en vez de descargarlo")
    sub.add_parser("comprobar")
    sub.add_parser("previo", help="comprobación previa: Python, espacio, permisos, puertos, otra ejecución (1 = no seguir)")
    sub.add_parser("al-dia", help="0 si la instalación corresponde a este paquete; 3 si hay que reinstalar")
    pn = sub.add_parser("iniciar")
    pn.add_argument("--modo", choices=["simulado", "real"], default="simulado")
    pn.add_argument("--lab-url", help="modo real: URL de TU servidor de laboratorio, p. ej. http://mi-servidor:8770")
    pn.add_argument("--objetivo", help="modo real sin servidor propio: host:puerto autorizado (solo sondeos TCP)")
    pn.add_argument("--no-abrir", action="store_true")
    sub.add_parser("abrir")
    sub.add_parser("diagnostico")
    sub.add_parser("prueba-ne-apagado")
    pr = sub.add_parser("prueba-interrupcion")
    pr.add_argument("--steps", type=int, default=240)
    sub.add_parser("prueba-forms", help="Forms con Chromium en el portal de laboratorio (127.0.0.1), datos ficticios")
    sub.add_parser("informe")
    pd = sub.add_parser("detener")
    pd.add_argument("--forzar", action="store_true", help="detener aunque haya una validación en curso (no cuenta)")
    sub.add_parser("preparar-conector", help="E14: copia Forms para la cuenta restringida (sin administrador)")
    sub.add_parser("situacion", help="E14: situación en JSON (instalación, motores, puertos, puesto aislado); solo lee")
    pt = sub.add_parser("todo", help="comprobar, iniciar, diagnóstico, pruebas e informe (deja los servicios en marcha)")
    pt.add_argument("--modo", choices=["simulado", "real"], default="simulado")
    pt.add_argument("--lab-url")
    pt.add_argument("--objetivo", help="modo real sin servidor propio: host:puerto autorizado (solo sondeos TCP)")
    pt.add_argument("--no-abrir", action="store_true")
    a = ap.parse_args(argv)

    lab = Lab(Path(a.dir))
    if a.cmd == "previo":
        r = lab.previo()
        for x in r["detalle"]:
            marca = "OK " if x["ok"] else ("ERROR" if x["bloqueante"] else "AVISO")
            decir(f"  [{marca}] {x['nombre']}: {x['detalle']}")
        if r["ok"] and r["sobrantes"]:
            decir(f"  Deteniendo procesos sobrantes del laboratorio: {lab.detener()}")
        return 0 if r["ok"] else 1
    if a.cmd == "al-dia":
        if not lab.d.exists():
            decir("El laboratorio no está instalado.")
            return 3
        validar_carpeta(lab.d, crear=False)
        m = lab.desactualizado()
        for x in m:
            decir(f"  Desactualizado: {x}")
        return 3 if m else 0
    if a.cmd == "situacion":
        decir(json.dumps(lab.situacion(), ensure_ascii=False))
        return 0
    validar_carpeta(lab.d, crear=a.cmd == "instalar")
    if a.cmd == "preparar-conector":
        import puesto_aislado as PA
        with Bloqueo(lab.d, "preparar-conector"):
            r = PA.preparar_conector(lab, decir=decir)
        decir(json.dumps(r, ensure_ascii=False))
        return 0 if r.get("ok") else 1
    if a.cmd == "instalar":
        registrar_en(lab.d / "registros" / f"instalacion-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.log")
        with Bloqueo(lab.d, "instalar"):
            res = lab.instalar(a.sin_venv, a.sin_forms, a.navegador_forms,
                              {"monitor": a.fuente_monitor, "forms": a.fuente_forms})
        imprimir("Instalación", res)
        v = lab.comprobar_versiones()
        imprimir("Versiones", v)
        return 0 if v["ok"] else 1
    if a.cmd == "comprobar":
        v, p = lab.comprobar_versiones(), lab.comprobar_puertos()
        imprimir("Versiones", v)
        imprimir("Puertos del laboratorio", p)
        return 0 if v["ok"] and p["ok"] else 1
    if a.cmd in ("iniciar", "todo"):
        if a.lab_url and a.objetivo:
            ap.error("usa --lab-url o --objetivo, no los dos")
        r = lab.iniciar(a.modo, a.lab_url, not a.no_abrir, a.objetivo)
        imprimir("Inicio", {**r, "detalle": [{"servicio": k, "ok": v} for k, v in (r.get("servicios") or {}).items()]})
        if a.cmd == "iniciar" or not r["ok"]:
            return 0 if r["ok"] else 1
        imprimir("Versiones", lab.comprobar_versiones())
        time.sleep(3)
        imprimir("Diagnóstico", lab.diagnostico())
        imprimir("Monitor con Network Engine apagado", lab.prueba_ne_apagado())
        imprimir("Interrupción y recuperación", lab.prueba_interrupcion(240))
        rf = lab.prueba_forms()
        imprimir("Forms con navegador (portal de laboratorio)", rf if not rf.get("omitida") else {**rf, "ok": False})
        if rf.get("omitida"):
            decir(f"  (omitida: {rf['motivo']})")
        decir(f"\nInforme: {lab.informe()}")
        return 0 if all(x.get("ok") or x.get("omitida") for x in lab.estado["resultados"].values()) else 1
    if a.cmd == "abrir":
        lab.abrir()
        return 0
    if a.cmd == "diagnostico":
        r = lab.diagnostico()
        decir(json.dumps(r, indent=2, ensure_ascii=False))
        return 0 if r["ok"] else 1
    if a.cmd == "prueba-ne-apagado":
        r = lab.prueba_ne_apagado()
        imprimir("Monitor con Network Engine apagado", r)
        return 0 if r["ok"] else 1
    if a.cmd == "prueba-interrupcion":
        r = lab.prueba_interrupcion(a.steps)
        imprimir("Interrupción y recuperación", r)
        return 0 if r["ok"] else 1
    if a.cmd == "prueba-forms":
        r = lab.prueba_forms()
        imprimir("Forms con navegador (portal de laboratorio)", r)
        if r.get("motivo"):
            decir(f"  {r['motivo']}")
        return 0 if r["ok"] else 1
    if a.cmd == "informe":
        decir(f"Informe: {lab.informe()}")
        return 0
    if a.cmd == "detener":
        decir(json.dumps(lab.detener(forzar=a.forzar), ensure_ascii=False))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
