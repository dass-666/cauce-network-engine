"""E14 · Candidato instalable de Cauce (Network Engine + Monitor + Forms), separado de E11, E12 y E13.

Mismo guion que E13 (scripts/e13/e13.py, que a su vez reutiliza E10) con OTRA combinación y OTRA carpeta:

- Combinación: scripts/e14/versiones_e14.json.
- Carpeta: %USERPROFILE%\\cauce-lab-e14 (CAUCE_E14_LAB para otra); respaldos en %USERPROFILE%\\cauce-lab-e14-respaldos.
- Puertos: LOS MISMOS que E13 (Monitor 8600, Forms 9365, Network Engine 9380, portal propio 9370, proxy 9399). No es
  un descuido: el aislamiento firmado (cortafuegos + filtros WFP de la cuenta restringida) solo deja a esa cuenta
  llegar a 9370, 9380 y 9399. Cambiarlos exigiría administrador y otra firma. Por eso E14 y E13 no corren a la vez;
  cada orden lo comprueba y no toca nada de E13 (ni su carpeta ni sus datos).
- Forms AISLADO: si el equipo tiene el aislamiento preparado y firmado (C:\\CauceConector y la firma de E13), Forms lo
  arranca Monitor como la cuenta restringida, por la puerta de seguridad. Si no, se dice claramente y Forms corre sin
  aislar como en E13 (solo datos ficticios). `CAUCE_E14_SIN_AISLAR=1` fuerza el modo sin aislar (pruebas automáticas).

Órdenes propias (las demás son las de E13/E10: comprobar | validar | jornadas | huellas | analizar | clave | resumen):

  instalar --esperado COMMIT   instala o ACTUALIZA: respalda los datos, aparta la instalación anterior y la restaura si
                               la nueva falla; después prepara el Forms de la cuenta restringida. Conserva datos.
  iniciar [--automatica]       arranca los tres motores y el portal propio (sin abrir el navegador con --no-abrir)
  detener                      cierre ordenado (puesto aislado, motores, portal)
  situacion                    estado en JSON para el panel (solo lee)
  diagnostico                  diagnóstico del equipo y de la instalación (solo lee)
  respaldar | restaurar ZIP    como E13, incluyendo los datos del puesto aislado
  desinstalar [--borrar-datos] quita los programas; conserva datos y respaldos salvo orden expresa
  panel                        ventana «Cauce»: iniciar, detener, abrir, diagnóstico; sin terminal
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent.parent
_home = Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or Path.home())

os.environ.setdefault("CAUCE_E10_VERSIONES", str(AQUI / "versiones_e14.json"))
os.environ.setdefault("CAUCE_E10_DESPLAZAMIENTO", "500")
os.environ.setdefault("CAUCE_E10_LAB", str(Path(os.environ.get("CAUCE_E14_LAB") or _home / "cauce-lab-e14")))
os.environ.setdefault("CAUCE_E10_RESPALDOS", str(_home / "cauce-lab-e14-respaldos"))

sys.path.insert(0, str(RAIZ / "scripts" / "e13"))
sys.path.insert(0, str(RAIZ / "scripts" / "laboratorio_integrado"))
import e13 as T  # noqa: E402  (fija E10 con las variables de arriba; aquí solo se añade lo de E14)
import puesto_aislado as PA  # noqa: E402
sys.path.insert(0, str(AQUI))
import identidad_proceso as IP  # noqa: E402  (E31.3: identidad segura antes de terminar procesos)
import operacion_e14 as OP  # noqa: E402  (E30: autorización del publicador y registro de paradas)

E, C = T.E, T.C
NOMBRE = "E14"


def e13_lab() -> Path:
    return _home / "cauce-lab-e13"


def _pid_vivo(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))     # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    codigo = ctypes.c_ulong()
    ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(codigo))
    ctypes.windll.kernel32.CloseHandle(h)
    return codigo.value == 259                                          # STILL_ACTIVE


def e13_en_marcha() -> str | None:
    """E13 usa los mismos puertos: se reconoce por los procesos que anotó en SU estado.json (solo lectura)."""
    o = C.en_uso(e13_lab())
    if o:
        return f"E13 está en uso ({o.get('quien')}, PID {o.get('pid')})"
    try:
        pids = (json.loads((e13_lab() / "estado.json").read_text("utf-8")).get("pids") or {})
    except (OSError, ValueError):
        pids = {}
    vivos = [n for n, p in pids.items() if isinstance(p, int) and _pid_vivo(p)]
    try:
        portal = int((e13_lab() / "portal_demo.pid").read_text().strip())
        if _pid_vivo(portal):
            vivos.append("portal")
    except (OSError, ValueError):
        pass
    return f"E13 está en marcha ({', '.join(vivos)}): ciérrala con su acceso «Cauce E13», opción 2" if vivos else None


def e14_en_marcha() -> bool:
    """Procesos de ESTA instalación vivos (no basta mirar los puertos: son los mismos que los de E13)."""
    lab = E.e10_lab()
    if C.en_uso(lab):
        return True
    try:
        pids = list((json.loads((lab / "estado.json").read_text("utf-8")).get("pids") or {}).values())
    except (OSError, ValueError):
        pids = []
    try:
        pids.append(int((lab / "portal_demo.pid").read_text().strip()))
    except (OSError, ValueError):
        pass
    return any(isinstance(p, int) and _pid_vivo(p) for p in pids)


_otras13 = T.otras_paradas


def otras_paradas() -> list[str]:
    err = _otras13()
    e = e13_en_marcha()
    if e:
        err.append(e)
    return err


E.otras_paradas = otras_paradas
T.otras_paradas = otras_paradas


def modo_aislado() -> bool:
    """Decide (y deja en el entorno) si esta sesión usa el puesto aislado. Nunca degrada en silencio."""
    if os.environ.get("CAUCE_E14_SIN_AISLAR") == "1" or os.name != "nt":
        os.environ.pop(PA.VARIABLE, None)
        return False
    if PA.raiz().is_dir() and (PA.claves() / "aislamiento_firmado.json").is_file():
        os.environ[PA.VARIABLE] = "1"
        return True
    os.environ.pop(PA.VARIABLE, None)
    return False


def _aviso_modo() -> None:
    if modo_aislado():
        E.decir("  Forms AISLADO: lo arranca Monitor como la cuenta restringida, por la puerta de seguridad firmada.")
    else:
        E.decir("  AVISO: Forms SIN AISLAR en este equipo (falta C:\\CauceConector o la firma del aislamiento). "
                "Solo datos ficticios.")


def url_forms(espera_s: float = 20.0) -> str:
    lab = E.e10_lab()
    f = (PA.raiz() / "trabajo" / "e14" / "estado" / "interfaz_sesion.url") if modo_aislado() else \
        (lab / "datos" / "forms" / "estado" / "interfaz_sesion.url")
    fin = time.time() + espera_s
    while time.time() < fin:
        try:
            u = f.read_text("utf-8").strip()
            if u.startswith("http://127.0.0.1:"):
                return u
        except OSError:
            pass
        time.sleep(0.5)
    return f"http://127.0.0.1:{8865 + E.DESPLAZAMIENTO}/"


T.url_forms = url_forms


def urls() -> dict:
    return {"Cauce · Jornada (Monitor)": f"http://127.0.0.1:{8100 + E.DESPLAZAMIENTO}/#jornada",
            "Forms (puesto)": url_forms(), "Portal propio (trámite ficticio)": f"http://127.0.0.1:{T.PUERTO_PORTAL}/tramite",
            "Portal propio de citas": f"http://127.0.0.1:{PUERTO_CITAS}/cita"}


def instalar(esperado: str | None, fuente_forms: str | None = None) -> int:
    """Instala o actualiza de forma controlada. E10 ya respalda los datos, aparta la instalación anterior y la
    restaura si la nueva falla; aquí se añade el Forms de la cuenta restringida."""
    aislado = modo_aislado()
    rc = E.instalar(esperado, fuente_forms)
    if rc != 0:
        return rc
    # E15: el observador de páginas (y su asistente) usa Node + Playwright desde la carpeta de Monitor
    mon = E.e10_lab() / "monitor"
    if not (mon / "node_modules" / "playwright").exists():
        E.decir("E14 · navegador del observador de páginas (Node + Playwright, en la carpeta de Monitor) …")
        py_m = mon / ".venv" / ("Scripts" if E.WINDOWS else "bin") / ("python.exe" if E.WINDOWS else "python")
        if subprocess.call([str(py_m), str(mon / "scripts" / "preparar_navegador.py")], cwd=str(mon)) != 0:
            E.decir("AVISO: no se pudo preparar el navegador del observador; «Páginas observadas» no podrá analizar ni observar.")
    if aislado:
        E.decir("E14 · Forms de la cuenta restringida (sin administrador; no cambia la cuenta, las ACL ni los filtros):")
        if E.lab_py("preparar-conector") != 0:
            E.decir("ERROR: no se pudo preparar el Forms de la cuenta restringida. La instalación queda hecha, pero el "
                    "puesto aislado no arrancará hasta resolverlo (vuelve a ejecutar INSTALAR_E14.cmd).")
            return 1
    else:
        _aviso_modo()
    E.decir(instalar_coordinador_nodos())        # componente OPCIONAL: si falla, la instalación sigue y Cauce funciona sin él
    E.decir("Instalación E14: OK. E11, E12 y E13 no se han tocado.")
    return 0


def _puertos_de_la_candidata() -> str | None:
    """E31.1: una instalación PARALELA no arranca si sus puertos no se pueden abrir de verdad (rango reservado, rangos
    excluidos de Windows, desplazamiento inválido). Solo abre y cierra sockets temporales; no consulta a E14."""
    if os.environ.get("CAUCE_E14_SIN_AISLAR") != "1":
        return None
    sys.path.insert(0, str(RAIZ / "scripts" / "distribucion"))
    try:
        import comprobar_puertos as CP
        desp = int(os.environ.get("CAUCE_E10_DESPLAZAMIENTO") or -1)
        malos = [x for x in CP.comprobar(desp, PUERTO_CITAS, RAIZ, None, probar_sockets=True) if x["estado"] == "FALLA"]
    except (ValueError, SystemExit) as e:
        return f"configuración de puertos inválida: {e}"
    finally:
        sys.path.pop(0)
    if malos:
        return "los puertos de esta instalación no se pueden usar: " + "; ".join(f"{x['nombre']} ({x['detalle']})" for x in malos[:4])
    return None


def iniciar(abrir: bool = True, real: bool = False) -> int:
    err = E.comprobar() + otras_paradas()
    if err:
        for e in err:
            E.decir("ERROR: " + e)
        return 2
    if E.lab_py("al-dia") != 0:
        E.decir("ERROR: E14 no está instalada o no corresponde a este commit: ejecuta INSTALAR_E14.cmd")
        return 2
    if C.puerto_ocupado(T.PUERTO_PORTAL):
        E.decir(f"ERROR: el puerto {T.PUERTO_PORTAL} del portal propio está ocupado: detén E14 (o E13) antes")
        return 2
    r = _puertos_de_la_candidata()
    if r:
        E.decir("ERROR: " + r)
        return 2
    lab = E.e10_lab()
    E.decir(f"E14 · laboratorio: red {'REAL (mediciones de este equipo)' if real else 'SIMULADA'}, portal PROPIO en 127.0.0.1, expedientes FICTICIOS.")
    _aviso_modo()
    # E15: con «real», Network Engine mide las interfaces de este equipo (solo abre y cierra conexiones TCP al destino
    # autorizado github.com:443, como la prueba física de E13); sin él, enlaces simulados de laboratorio.
    modo = ["--modo", "real", "--objetivo", "github.com:443"] if real else ["--modo", "simulado"]
    # E15: portal propio de CITAS (portal de reservaciones de laboratorio de Monitor, 127.0.0.1:8200, datos ficticios).
    # Va antes de los motores: Monitor lee al arrancar el testigo de control que habilita su «Calendario lab».
    r = iniciar_portal_citas()
    if r:
        E.decir("ERROR: " + r)
        return 2
    if E.lab_py("iniciar", *modo, "--no-abrir") != 0:
        E.decir("ERROR: no arrancaron los tres motores (ver arriba). Usa «Detener» y vuelve a intentarlo.")
        return 1
    # portal propio (de la cuenta de Monitor): después de los motores, porque el laboratorio comprueba ANTES que
    # sus puertos —incluido este— están libres
    (lab / "informes").mkdir(parents=True, exist_ok=True)
    bin_ = "Scripts" if E.WINDOWS else "bin"
    py_f = lab / "forms" / ".venv" / bin_ / ("python.exe" if E.WINDOWS else "python")
    log = open(lab / "informes" / "portal_demo.log", "ab")
    # E15: software externo de laboratorio (p. ej. Easy!Appointments local) servido desde el puerto del portal propio,
    # el único que el aislamiento firmado deja alcanzar al Forms aislado. Se declara en demo/externo_local.json.
    extra_ext: list[str] = []
    try:
        ext = json.loads((lab / "demo" / "externo_local.json").read_text("utf-8"))
        if str(ext.get("url", "")).startswith(("http://127.0.0.1:", "http://localhost:")):
            extra_ext = ["--externo", ext["url"]] + (["--externo-rutas", ",".join(ext["rutas"])] if ext.get("rutas") else [])
    except (OSError, ValueError, TypeError, KeyError):
        pass
    p = subprocess.Popen([str(py_f), str(RAIZ / "scripts" / "e10" / "portal_e10.py"), "--forms", str(lab / "forms"),
                          "--port", str(T.PUERTO_PORTAL), "--registro", str(lab / "informes" / "portal_recepciones.jsonl"),
                          "--citas", f"http://127.0.0.1:{PUERTO_CITAS}", *extra_ext],
                         cwd=str(lab / "forms"), stdout=log, stderr=log, creationflags=0x00000200 | 0x08000000 if E.WINDOWS else 0,
                         start_new_session=not E.WINDOWS)
    T._pid_portal().write_text(str(p.pid))
    IP.registrar(T._pid_portal(), p.pid)            # E31.3: identidad al nacer
    for _ in range(40):
        if C.puerto_ocupado(T.PUERTO_PORTAL):
            break
        time.sleep(0.5)
    else:
        E.decir(f"ERROR: el portal propio no respondió en {T.PUERTO_PORTAL}")
        detener()
        return 1
    E.decir(iniciar_publicador_nodos())
    _registrar_arranque("real" if real else "simulado")
    E.decir("")
    for k, u in urls().items():
        E.decir(f"  {k}: {u.split('#sesion=')[0]}")
    E.decir("  Usuario de Monitor: admin (el panel copia la contraseña al portapapeles).")
    if abrir:
        import webbrowser
        webbrowser.open(next(iter(urls().values())))     # E15: solo Cauce (Jornada); Forms se abre desde Monitor
    return 0


def abrir_conexiones() -> int:
    """E17: abre la pantalla «Conexiones» de Network Engine con su credencial de sesión, sin imprimirla."""
    d = E.e10_lab() / "datos" / "network-engine"
    try:
        port = int(json.loads((d / "api.json").read_text("utf-8"))["port"])
        sys.path.insert(0, str(E.e10_lab() / "network-engine"))
        from cauce.secrets_store import read_secret
        token = read_secret(str(d / "api.token"))
    except (OSError, ValueError, KeyError, RuntimeError):
        E.decir("Network Engine no está en marcha: inicia E14 primero.")
        return 2
    import webbrowser
    webbrowser.open(f"http://127.0.0.1:{port}/conexiones?t={token}")
    E.decir("Pantalla «Conexiones» abierta en el navegador (interfaces, uso por Cauce, enlace de cada operación, incidentes).")
    return 0


def detener(forzar: bool = False) -> int:
    modo_aislado()
    reg = _registros()
    vivos = {n: OP.pid_vivo(p) for n, p in _procesos().items()}
    OP.marcar_deteniendo(reg, "detener" + (" --forzar" if forzar else ""))
    rc = E.lab_py("detener", *(["--forzar"] if forzar else []))
    E.decir(T.detener_portal())
    E.decir(detener_portal_citas())
    E.decir(detener_publicador_nodos())
    OP.detener_vigia(reg)
    OP.registrar_parada(reg, "detener" + (" --forzar" if forzar else ""), rc, vivos)
    return rc


# ------------------------------------------------------------------ E30 · T7a · registro de arranques y paradas
def _registros() -> Path:
    return E.e10_lab() / "registros"


def _procesos() -> dict:
    """PID de todo lo que arranca esta instalación (motores, portales y publicador). Solo lee archivos de PID."""
    lab = E.e10_lab()
    try:
        pids = dict((json.loads((lab / "estado.json").read_text("utf-8")).get("pids") or {}))
    except (OSError, ValueError):
        pids = {}
    for nombre, f in (("portal_propio", T._pid_portal()), ("portal_citas", lab / "portal_citas.pid"),
                      ("publicador_nodos", _datos_ne() / "nodos_remotos_publicador.pid")):
        try:
            pids[nombre] = int(f.read_text().strip())
        except (OSError, ValueError):
            pass
    return {k: v for k, v in pids.items() if isinstance(v, int)}


def _registrar_arranque(modo: str) -> None:
    reg = _registros()
    procs = _procesos()
    try:
        aid = OP.registrar_arranque(reg, procs, modo=modo, instalacion=NOMBRE,
                                    commit_ne=C.git(RAIZ, "rev-parse", "HEAD")[:12], aislado=modo_aislado())
        OP.lanzar_vigia(reg, aid, procs, log=E.e10_lab() / "informes" / "vigia.log")
        E.decir(f"  Registro de arranques y paradas: {reg / OP.ARCHIVO_PARADAS} (vigía de procesos en marcha)")
    except OSError as e:            # el registro nunca impide trabajar, pero se avisa
        E.decir(f"  AVISO: no se pudo anotar el arranque ({type(e).__name__}: {e})")


def nodos(argv: list[str]) -> int:
    """E30 · T1: «nodos estado | activar --por NOMBRE --motivo TEXTO | desactivar [--motivo TEXTO]»."""
    sub = argv[0] if argv else "estado"
    opt = lambda n: argv[argv.index(n) + 1] if n in argv and argv.index(n) + 1 < len(argv) else ""  # noqa: E731
    if sub == "activar":
        try:
            a = OP.fijar_publicador(_datos_ne(), True, opt("--por"), opt("--motivo"), _registros())
        except ValueError as e:
            E.decir("ERROR: " + str(e))
            return 2
        E.decir(f"Publicador de nodos remotos AUTORIZADO por {a['por']} ({a['motivo']}). Contactará los nodos registrados "
                "cada 30 s mientras Cauce esté en marcha; las CONSULTAS siguen pausadas hasta que se activen aparte.")
        if a["forzado_apagado"]:
            E.decir("AVISO: CAUCE_E14_SIN_NODOS=1 está puesto: el apagado forzado gana y no arrancará.")
        elif e14_en_marcha():
            E.decir(iniciar_publicador_nodos())
        return 0
    if sub == "desactivar":
        OP.fijar_publicador(_datos_ne(), False, opt("--por") or "operador", opt("--motivo") or "desactivado", _registros())
        E.decir(detener_publicador_nodos())
        E.decir("Publicador de nodos remotos DESACTIVADO. «Iniciar» ya no contacta ningún nodo.")
        return 0
    print(json.dumps(OP.autorizacion_publicador(_datos_ne()), ensure_ascii=False))
    return 0


# ------------------------------------------------------------------ E20 · publicador de nodos remotos
def _datos_ne() -> Path:
    return E.e10_lab() / "datos" / "network-engine"


def _coordinador_nodos() -> Path:
    """Coordinador de nodos remotos INSTALADO por E14 (commit fijado en versiones_e14.json). CAUCE_NODOS_COORDINADOR lo
    sustituye solo para pruebas."""
    return Path(os.environ.get("CAUCE_NODOS_COORDINADOR") or (E.e10_lab() / "nodos-coordinador"))


def _datos_coordinador() -> Path:
    """Sus datos (registro de nodos y credenciales cifradas con DPAPI, resultados, auditoría) viven DENTRO de datos/ de E14:
    así entran en `respaldar` y vuelven con `restaurar`. Las credenciales no se exportan en claro: el respaldo lleva los
    archivos tal como los guarda el coordinador (cifrados para el usuario de Windows)."""
    return E.e10_lab() / "datos" / "nodos-coordinador"


def _download_zip(url: str, limite_s: float = 240.0, max_bytes: int = 60 * 1024 * 1024) -> bytes:
    """Descarga con límite TOTAL de tiempo y de tamaño (una conexión colgada ya dejó una instalación parada 20 min)."""
    fin = time.monotonic() + limite_s
    out = bytearray()
    with urllib.request.urlopen(url, timeout=30) as r:
        while True:
            if time.monotonic() > fin:
                raise TimeoutError("la descarga superó el tiempo máximo")
            b = r.read(65536)
            if not b:
                return bytes(out)
            out += b
            if len(out) > max_bytes:
                raise OSError("la descarga supera el tamaño máximo")


def instalar_coordinador_nodos() -> str:
    """Instala el coordinador de nodos remotos en el commit EXACTO de versiones_e14.json (carpeta nodos-coordinador) y migra
    el registro de nodos anterior si lo hay. Es un componente opcional: un fallo aquí solo se avisa."""
    try:   # E30 · T3: el MISMO archivo de versiones que el resto de la instalación (p. ej. el manifiesto de distribución)
        v = json.loads(Path(E.VERSIONES).read_text("utf-8")).get("coordinador_nodos")
    except (OSError, ValueError):
        v = None
    if not v:
        return f"nodos remotos: coordinador no definido en {Path(E.VERSIONES).name} (no se instala)"
    destino, marca = _coordinador_nodos(), _coordinador_nodos() / ".commit"
    try:
        if marca.read_text("utf-8").strip() == v["commit"] and (destino / "cauce" / "remote" / "coordinator.py").exists():
            return f"nodos remotos: coordinador {v['commit'][:7]} ya instalado"
    except OSError:
        pass
    try:
        fuente = os.environ.get("CAUCE_E14_FUENTE_COORDINADOR")
        tmp = destino.with_name(destino.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        if fuente:                                                # instalación sin red desde un clon local
            head = subprocess.run(["git", "-C", fuente, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
            if head != v["commit"]:
                raise ValueError(f"la fuente local está en {head[:7]}, no en {v['commit'][:7]}")
            shutil.copytree(fuente, tmp, ignore=shutil.ignore_patterns(".git", "__pycache__", "reports"))
        else:
            E.decir(f"  Descargando coordinador de nodos remotos {v['commit'][:7]} …")
            z = zipfile.ZipFile(io.BytesIO(_download_zip(f"https://codeload.github.com/{v['repo']}/zip/{v['commit']}")))
            raiz = z.namelist()[0].split("/")[0]
            if not raiz.endswith(v["commit"]):
                raise ValueError("el archivo descargado no corresponde al commit fijado")
            z.extractall(tmp.parent / (tmp.name + "-x"))
            shutil.move(str(tmp.parent / (tmp.name + "-x") / raiz), str(tmp))
            shutil.rmtree(tmp.parent / (tmp.name + "-x"), ignore_errors=True)
        if not (tmp / "cauce" / "remote" / "coordinator.py").exists():
            raise ValueError("el archivo no trae el coordinador (cauce/remote/coordinator.py)")
        (tmp / ".commit").write_text(v["commit"] + "\n", "utf-8")
        anterior = destino.with_name(destino.name + ".anterior")
        shutil.rmtree(anterior, ignore_errors=True)
        if destino.exists():
            destino.rename(anterior)
        tmp.rename(destino)
        shutil.rmtree(anterior, ignore_errors=True)
    except Exception as e:  # noqa: BLE001
        return (f"AVISO nodos remotos: no se pudo instalar el coordinador ({type(e).__name__}: {e}). Cauce funciona igual; la "
                "sección de nodos quedará vacía. Se reintenta al volver a instalar.")
    migrados = _migrar_datos_coordinador()
    return f"nodos remotos: coordinador {v['commit'][:7]} instalado" + (f"; {migrados} archivo(s) del registro anterior migrados" if migrados else "")


def _migrar_datos_coordinador() -> int:
    """Una sola vez: si el coordinador se usaba ya con sus datos en %LOCALAPPDATA%\\CauceNetworkEngine\\remote, se COPIAN a
    datos/nodos-coordinador (los originales no se tocan). Las credenciales se copian tal cual, ya cifradas."""
    nuevo = _datos_coordinador()
    if (nuevo / "nodes.json").exists() or os.environ.get("CAUCE_E14_SIN_MIGRAR") == "1":
        return 0
    base = os.environ.get("LOCALAPPDATA") or str(_home / "AppData" / "Local")
    viejo = Path(base) / "CauceNetworkEngine" / "remote"
    if not (viejo / "nodes.json").exists():
        return 0
    nuevo.mkdir(parents=True, exist_ok=True)
    n = 0
    for f in viejo.iterdir():
        if f.is_file():
            shutil.copy2(f, nuevo / f.name)
            n += 1
    return n


def iniciar_publicador_nodos() -> str:
    """Arranca (una sola vez) el publicador que alimenta «Conexiones → Nodos remotos». Sin coordinador instalado o si no
    arranca, Cauce sigue igual: solo falta esa sección. No abre puertos ni toca Windows.
    E30 · T1: SOLO con autorización guardada (``e14.py nodos activar``); apagado por defecto."""
    coord = _coordinador_nodos()
    if os.environ.get("CAUCE_E14_SIN_NODOS") == "1":
        return "nodos remotos: apagado forzado (CAUCE_E14_SIN_NODOS=1): no se contacta ningún nodo"
    if not (coord / "cauce" / "remote" / "coordinator.py").exists():
        return "nodos remotos: sin coordinador instalado (no se inicia el publicador; Cauce funciona igual)"
    aut = OP.autorizacion_publicador(_datos_ne())
    if not aut["efectivo"]:
        return ("nodos remotos: publicador APAGADO (" + str(aut["motivo"]) + "). No se contacta ningún nodo. "
                "Para autorizarlo: e14.py nodos activar --por NOMBRE --motivo TEXTO")
    pidf = _datos_ne() / "nodos_remotos_publicador.pid"
    try:
        if _pid_vivo(int(pidf.read_text().strip())):
            return "nodos remotos: el publicador ya estaba en marcha"
    except (OSError, ValueError):
        pass
    # El hijo hereda su propia copia del registro: este proceso cierra la suya (en Windows, un identificador abierto
    # impide mover o borrar el registro mientras dure este proceso).
    with open(E.e10_lab() / "informes" / "nodos_remotos_publicador.log", "ab") as log:
        p = subprocess.Popen([sys.executable, str(AQUI / "nodos_remotos_publicador.py"), "--coordinador", str(coord),
                              "--datos", str(_datos_ne()), "--datos-coordinador", str(_datos_coordinador()),
                              "--exigir-autorizacion"], cwd=str(RAIZ),
                             stdout=log, stderr=log, creationflags=0x00000200 | 0x08000000 if E.WINDOWS else 0,
                             start_new_session=not E.WINDOWS)
    IP.registrar(pidf, p.pid)                       # E31.3: identidad al nacer
    time.sleep(3.0)
    if p.poll() is not None:
        return (f"AVISO nodos remotos: el publicador terminó al arrancar (código {p.returncode}; ver informes/"
                "nodos_remotos_publicador.log). Cauce funciona igual; la sección de nodos queda sin datos.")
    return f"nodos remotos: publicador iniciado (PID {p.pid})"


def detener_publicador_nodos() -> str:
    pidf = _datos_ne() / "nodos_remotos_publicador.pid"
    try:
        pid = int(pidf.read_text().strip())
    except (OSError, ValueError):
        return "nodos remotos: sin publicador"
    # E31.3: solo se termina si se demuestra que ES el publicador de esta instalación
    r = IP.terminar(pid, archivo_pid=pidf, raices=(E.e10_lab(), RAIZ), marcas=("nodos_remotos_publicador",))
    if not r["terminado"] and not r.get("ausente"):
        return f"nodos remotos: publicador NO detenido (PID {pid}): {r['motivo']}"
    IP.olvidar(pidf)
    return f"nodos remotos: publicador detenido (PID {pid})" if r["terminado"] else \
        f"nodos remotos: el PID {pid} ya no era el publicador ({r['motivo']}); no se tocó"


# ------------------------------------------------------------------ E15 · portal propio de citas
# E27.1 (MSI): con E14 (desplazamiento 500) sigue en 8200; una instalación NUEVA en paralelo (+400) usa 8100 y no choca
# E30 · T9: la fórmula hace coincidir el portal de citas con el Monitor de la instalación con 400 menos (con +600, 8300 =
# Monitor de E10; E31.1: 9400–9499 está reservado y la candidata usa +150). CAUCE_E14_PUERTO_CITAS lo fija aparte (la candidata E31.1 usa 9025); sin ella, igual que antes.
PUERTO_CITAS = int(os.environ.get("CAUCE_E14_PUERTO_CITAS") or
                   8200 + (int(os.environ.get("CAUCE_E10_DESPLAZAMIENTO") or 500) - 500))
TOKEN_CONSULTA_LAB = "token-prueba-portal-local"     # el de monitoreo/captura/portal.py: solo 127.0.0.1, datos ficticios


def _citas() -> Path:
    return E.e10_lab() / "datos" / "portal-citas"


def iniciar_portal_citas() -> str | None:
    """Arranca el portal de reservaciones de laboratorio (el de Monitor, `python -m portal_reservas`) en 127.0.0.1:8200,
    con sus datos en datos/portal-citas. El testigo de control (rutas /control del laboratorio) se genera una vez y solo
    lo leen el laboratorio y Monitor. Nunca un portal externo."""
    import secrets
    lab = E.e10_lab()
    d = _citas()
    d.mkdir(parents=True, exist_ok=True)
    tok = d / "control.token"
    if not tok.exists():
        tok.write_text(secrets.token_urlsafe(24), "utf-8")
    if C.puerto_ocupado(PUERTO_CITAS):
        return f"el puerto {PUERTO_CITAS} del portal de citas está ocupado: detén lo que lo use antes"
    bin_ = "Scripts" if E.WINDOWS else "bin"
    py_m = lab / "monitor" / ".venv" / bin_ / ("python.exe" if E.WINDOWS else "python")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("MONITOREO_", "CAUCE_", "PORTAL_"))}
    env.update(PORTAL_TOKEN=TOKEN_CONSULTA_LAB, PORTAL_TOKEN_CONTROL=tok.read_text("utf-8").strip())
    (lab / "informes").mkdir(parents=True, exist_ok=True)
    log = open(lab / "informes" / "portal_citas.log", "ab")
    p = subprocess.Popen([str(py_m), "-m", "portal_reservas", "--puerto", str(PUERTO_CITAS), "--host", "127.0.0.1",
                          "--datos", str(d / "estado.json")], cwd=str(lab / "monitor"), env=env, stdout=log, stderr=log,
                         creationflags=0x00000200 | 0x08000000 if E.WINDOWS else 0, start_new_session=not E.WINDOWS)
    (lab / "portal_citas.pid").write_text(str(p.pid))
    IP.registrar(lab / "portal_citas.pid", p.pid)   # E31.3
    for _ in range(40):
        if C.puerto_ocupado(PUERTO_CITAS):
            return None
        time.sleep(0.5)
    return f"el portal de citas no respondió en {PUERTO_CITAS} (ver informes/portal_citas.log)"


def detener_portal_citas() -> str:
    f = E.e10_lab() / "portal_citas.pid"
    if not f.exists():
        return "sin portal de citas"
    try:
        pid = int(f.read_text().strip())
    except ValueError:
        IP.olvidar(f)
        return "pid del portal de citas ilegible: borrado"
    # E31.3: solo se termina si se demuestra que ES el portal de citas de esta instalación
    r = IP.terminar(pid, archivo_pid=f, raices=(E.e10_lab(), RAIZ), marcas=("portal_reservas",))
    if not r["terminado"] and not r.get("ausente"):
        return f"portal de citas NO detenido (PID {pid}): {r['motivo']}"
    IP.olvidar(f)
    return f"portal de citas detenido (PID {pid})" if r["terminado"] else f"portal de citas: el PID {pid} ya no era suyo ({r['motivo']}); no se tocó"


def situacion() -> dict:
    """Todo lo que el panel necesita, en un JSON. Solo lee."""
    aislado = modo_aislado()
    lab = E.e10_lab()
    out = {"nombre": NOMBRE, "carpeta": str(lab), "aislado": aislado, "instalado": (lab / "estado.json").exists(),
           "portal": {"puerto": T.PUERTO_PORTAL, "en_marcha": C.puerto_ocupado(T.PUERTO_PORTAL)},
           "otras": otras_paradas(), "clon": C.git(RAIZ, "rev-parse", "HEAD")[:12],
           "publicador_nodos": OP.autorizacion_publicador(_datos_ne()), "paradas": OP.resumen(_registros())}
    try:
        out["publicador_nodos"]["en_marcha"] = OP.pid_vivo(int((_datos_ne() / "nodos_remotos_publicador.pid").read_text().strip()))
    except (OSError, ValueError):
        out["publicador_nodos"]["en_marcha"] = False
    if out["instalado"]:
        r = subprocess.run([sys.executable, str(E.LAB_PKG / "lab.py"), "--dir", str(lab), "situacion"], cwd=str(E.LAB_PKG),
                           env=E.entorno(), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        try:
            out["lab"] = json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            out["lab_error"] = (r.stderr or r.stdout)[-300:]
    return out


def _acl_abierta(ruta: Path) -> bool:
    """¿«Todos» o «Usuarios autentificados» pueden escribir ahí? (solo lee con icacls)."""
    if os.name != "nt" or not ruta.exists():
        return False
    r = subprocess.run(["icacls", str(ruta)], capture_output=True, text=True, errors="replace")
    for linea in r.stdout.splitlines():
        l = linea.lower()
        if any(g in l for g in ("todos:", "everyone:", "usuarios autentificados:", "authenticated users:")) and \
                any(p in linea for p in ("(F)", "(M)", "(W)")):
            return True
    return False


def diagnostico() -> int:
    """Diagnóstico del equipo y de la instalación. Solo lee; no arranca ni cambia nada."""
    aislado = modo_aislado()
    lab = E.e10_lab()
    puntos: list[tuple[str, str, str]] = []

    def p(nivel, nombre, detalle):
        puntos.append((nivel, nombre, detalle))
    p("OK" if sys.version_info >= (3, 10) else "ERROR", "Python de este panel", sys.version.split()[0])
    libre = shutil.disk_usage(lab if lab.exists() else lab.parent).free / 2 ** 30
    p("OK" if libre >= 3 else "ERROR", "Espacio en disco", f"{libre:.1f} GB libres (hacen falta 3)")
    p("OK" if shutil.which("git") else "ERROR", "git", shutil.which("git") or "no encontrado")
    err = E.comprobar()
    p("OK" if not err else "ERROR", "Clon de Network Engine", "; ".join(err) or f"{RAIZ} en {C.git(RAIZ, 'rev-parse', 'HEAD')[:12]}")
    otras = otras_paradas()
    p("OK" if not otras else "AVISO", "Otras combinaciones", "; ".join(otras) or "ninguna en marcha")
    s = situacion()
    labs = s.get("lab") or {}
    if not s["instalado"]:
        p("AVISO", "Instalación E14", "sin instalar: INSTALAR_E14.cmd")
    else:
        des = labs.get("desactualizado") or []
        p("OK" if not des else "AVISO", "Instalación E14", "; ".join(des) or "al día: " + ", ".join(
            f"{k} {v[:7]}" for k, v in (labs.get("commits") or {}).items()))
        for n, m in (labs.get("motores") or {}).items():
            p("OK", f"Motor {n}", f"puerto {m['puerto']}: {'en marcha' if m['en_marcha'] else 'detenido'}")
    if os.name == "nt":
        if aislado:
            f = (labs.get("aislado") or {}).get("faltantes") if labs else None
            con = (labs.get("aislado") or {}).get("conector") if labs else None
            p("OK" if not f else "ERROR", "Aislamiento del equipo", "; ".join(f or []) or
              f"cuenta {PA.CUENTA}, {PA.raiz()} y resultado firmado presentes")
            if con is not None:
                p("OK" if not con else "AVISO", "Forms de la cuenta restringida", "; ".join(con) or "preparado y al día")
            puesto = (labs.get("aislado") or {}).get("puesto") or {}
            fir = puesto.get("firma") or {}
            if fir:
                p("OK" if fir.get("valida") and (fir.get("dias_restantes") or 0) > 5 else ("AVISO" if fir.get("valida") else "ERROR"),
                  "Firma del aislamiento", f"firmó {fir.get('firmado_por')}; vence en {fir.get('dias_restantes')} día(s)"
                  if fir.get("valida") else "no válida: " + ", ".join(fir.get("fallos") or []))
            else:
                p("AVISO", "Firma del aislamiento", "se comprueba con Monitor en marcha (y en cada apertura del puesto)")
        else:
            p("AVISO", "Aislamiento del equipo", "no preparado: Forms correría sin aislar (solo datos ficticios)")
        tmp = Path(os.environ.get("TEMP") or "")
        if tmp and _acl_abierta(tmp):
            p("AVISO", "Carpeta temporal del usuario", f"{tmp} admite escritura de otras cuentas («Todos»). Cauce no "
              "instala código ahí y la prueba de aislamiento lo detecta. Propuesta sin aplicar: PERMISOS_PROPUESTA.ps1 -Temp")
        coin = Path(r"C:\cauce-coincidencia")
        if _acl_abierta(coin) or _acl_abierta(coin / "monitor" / "data"):
            p("AVISO", r"Permisos de C:\cauce-coincidencia","«Usuarios autentificados» pueden modificarla (instalación operativa, "
              "fuera de E14). Propuesta sin aplicar: PERMISOS_PROPUESTA.ps1 -Coincidencia (administrador, con tu autorización)")
        if _acl_abierta(lab) or _acl_abierta(lab / "datos"):
            p("ERROR", "Permisos de la instalación", f"{lab} admite escritura de otras cuentas")
        elif lab.exists():
            p("OK", "Permisos de la instalación", "solo el dueño, SYSTEM y Administradores")
    # E30 · T1 y T7a: publicador de nodos y paradas (solo lee; los eventos de Windows con wevtutil, sin administrador)
    aut = s.get("publicador_nodos") or {}
    p("OK" if not aut.get("efectivo") else "AVISO", "Publicador de nodos remotos",
      ("AUTORIZADO por " + str(aut.get("por")) + f" ({aut.get('motivo')}); en marcha: {aut.get('en_marcha')}") if aut.get("efectivo")
      else "apagado: " + ("apagado forzado (CAUCE_E14_SIN_NODOS=1)" if aut.get("forzado_apagado") else str(aut.get("motivo"))))
    reg = _registros()
    nueva = OP.revisar_parada_anterior(reg) if s["instalado"] and not e14_en_marcha() else None
    res = OP.resumen(reg)
    if nueva:
        p("AVISO", "Parada inesperada", f"el arranque {nueva.get('id_arranque')} terminó sin «Detener»; último latido "
          f"{nueva.get('ultimo_latido') or 'desconocido'}; causa NO demostrada (ver registros/paradas.jsonl)")
    p("OK" if not res["paradas_inesperadas"] else "AVISO", "Registro de paradas",
      f"{res['paradas_inesperadas']} parada(s) inesperada(s) registradas; último arranque "
      f"{(res.get('ultimo_arranque') or {}).get('ts') or 'ninguno'}")
    if os.name == "nt":
        w = OP.eventos_windows(time.time() - 72 * 3600, time.time())
        if not w["disponible"]:
            p("AVISO", "Eventos de Windows (72 h)", "no se pudieron leer: " + str(w.get("motivo")))
        else:
            ev = w["eventos"]
            p("OK", "Eventos de Windows (72 h)", (f"{len(ev)} de apagado/suspensión/sesión; últimos: " + "; ".join(
                f"{e['hora'][:16]} {e['id']}" for e in ev[-4:])) if ev else "ninguno de apagado, suspensión ni cierre de sesión")
    ancho = max(len(n) for _, n, _ in puntos)
    for nivel, nombre, detalle in puntos:
        E.decir(f"  [{nivel:5}] {nombre.ljust(ancho)}  {detalle}")
    errores = [x for x in puntos if x[0] == "ERROR"]
    E.decir(f"\nRESULTADO: {'HAY ERRORES' if errores else 'sin errores'} · {sum(1 for x in puntos if x[0] == 'AVISO')} aviso(s)")
    try:
        (lab / "informes").mkdir(parents=True, exist_ok=True)
        (lab / "informes" / "diagnostico_equipo.json").write_text(json.dumps(
            {"cuando": time.strftime("%Y-%m-%d %H:%M:%S"), "puntos": [{"nivel": a, "punto": b, "detalle": c} for a, b, c in puntos]},
            ensure_ascii=False, indent=1), "utf-8")
    except OSError:
        pass
    return 1 if errores else 0


# ------------------------------------------------------------------------------------------- respaldos con el puesto
DATOS_PUESTO = "puesto-aislado"
NO_RETROCEDEN = ("estado/operaciones.json", "estado/operaciones.json.bak", "estado/huella.key", "estado/puesto.json")


def _datos_puesto() -> Path:
    return PA.raiz() / "trabajo" / "e14"


def _puesto_datos(orden: str, archivo: Path) -> dict:
    """Exporta o importa los datos del puesto aislado COMO la cuenta restringida (ver puesto_datos.py)."""
    py = E.e10_lab() / "monitor" / ".venv" / ("Scripts" if E.WINDOWS else "bin") / ("python.exe" if E.WINDOWS else "python")
    r = subprocess.run([str(py), str(AQUI / "puesto_datos.py"), orden, str(archivo)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=300)
    try:
        d = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        d = {"error": (r.stderr or r.stdout)[-300:]}
    if r.returncode != 0 or "error" in d:
        raise SystemExit(f"ERROR: datos del puesto aislado ({orden}): {d.get('error')}")
    return d


def _limpiar_volatiles_nodos() -> None:
    """Lo que NO debe viajar en un respaldo ni volver al restaurar: el PID del publicador (un PID viejo podría coincidir
    con otro proceso vivo y el publicador «ya estaría en marcha») y las órdenes sin atender (llevan credenciales de
    nodos, caducan a los 10 min). Solo se llama con el publicador detenido."""
    d = _datos_ne()
    pidf = d / "nodos_remotos_publicador.pid"
    try:
        if not _pid_vivo(int(pidf.read_text().strip())):
            pidf.unlink()
    except (OSError, ValueError):
        pidf.unlink(missing_ok=True)
    for f in (d / "nodos_ordenes").glob("*") if (d / "nodos_ordenes").is_dir() else []:
        try:
            n = f.stat().st_size
            with open(f, "r+b") as fh:
                fh.write(bytes(n))
            f.unlink()
        except OSError:
            pass


def respaldar(silencioso: bool = False) -> str:
    """Respaldo de E14. Con el puesto aislado, sus datos (registro de operaciones de Forms incluido) los empaqueta la
    propia cuenta restringida: si eso falla, el respaldo falla y lo dice (antes se omitían en silencio)."""
    aislado = modo_aislado() and _datos_puesto().is_dir()
    _limpiar_volatiles_nodos()
    z = Path(E.respaldar(silencioso=True))
    det = None
    if aislado:
        tmp = z.with_name(z.stem + "-puesto.zip")
        try:
            det = _puesto_datos("exportar", tmp)
            with zipfile.ZipFile(z, "a", zipfile.ZIP_DEFLATED) as zf, zipfile.ZipFile(tmp) as zp:
                for n in zp.namelist():
                    zf.writestr(f"{DATOS_PUESTO}/{n}", zp.read(n))
        except BaseException:
            for x in (z, z.with_suffix(".zip.sha256")):
                x.unlink(missing_ok=True)          # sin respaldos a medias que parezcan completos
            raise
        finally:
            tmp.unlink(missing_ok=True)
        z.with_suffix(".zip.sha256").write_text(f"{E._sha(z)}  {z.name}\n", "utf-8")
    if not silencioso:
        extra = f" Incluye {det['archivos']} archivo(s) del puesto aislado, empaquetados por la cuenta restringida." if det else ""
        E.decir(f"Respaldo: {z} (+ .sha256).{extra} Credenciales solo de laboratorio.")
    return str(z)


def restaurar(zpath: str) -> int:
    rc = E.restaurar(zpath)
    if rc != 0:
        return rc
    _limpiar_volatiles_nodos()                    # un respaldo antiguo puede traer un PID o órdenes que ya no valen
    OP.apagar_por_restauracion(_datos_ne(), _registros())      # E30 · T1: un respaldo nunca reactiva el publicador
    E.decir("Publicador de nodos remotos: APAGADO tras restaurar (hay que volver a autorizarlo si se quiere).")
    origen = E.e10_lab() / "datos" / DATOS_PUESTO
    if origen.is_dir():
        tmp = E.e10_lab() / "datos" / "puesto-restaurar.zip"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(origen.rglob("*")):
                if f.is_file():
                    zf.write(f, f.relative_to(origen).as_posix())
        try:
            d = _puesto_datos("importar", tmp)      # como la cuenta: su carpeta solo la escribe ella
        finally:
            tmp.unlink(missing_ok=True)
        shutil.rmtree(origen, ignore_errors=True)
        E.decir(f"Datos del puesto aislado restaurados como la cuenta restringida ({d.get('restaurados')} archivo(s); "
                f"{d.get('conservados')} conservado(s): el registro de operaciones actual no retrocede).")
    return 0


def desinstalar(borrar_datos: bool) -> int:
    """Quita los PROGRAMAS de E14. Conserva datos, informes y respaldos salvo --borrar-datos + frase. Nunca toca la
    cuenta restringida, sus permisos, el cortafuegos, los filtros ni E11/E12/E13."""
    aislado = modo_aislado()
    lab = E.e10_lab()
    if not lab.exists():
        E.decir("E14 no está instalada.")
        return 0
    if e14_en_marcha():
        E.decir("ERROR: E14 está en marcha: deténla antes de desinstalar.")
        return 2
    z = None
    if (lab / "datos").exists():
        z = respaldar(silencioso=True)
        E.decir(f"  Respaldo previo de los datos: {z}")
    if borrar_datos:
        if input("Escribe BORRAR DATOS E14 para borrar también datos e informes (el respaldo se conserva): ").strip() != "BORRAR DATOS E14":
            E.decir("No se borró nada.")
            return 2
    quitados = []
    for nombre in ("network-engine", "monitor", "forms", ".anterior", "estado.json", "instalacion_e10.json", "portal_demo.pid"):
        x = lab / nombre
        if x.is_dir():
            shutil.rmtree(x, ignore_errors=True)
        elif x.exists():
            x.unlink()
        else:
            continue
        quitados.append(nombre)
    # E31: lo compartido con E14 (C:\CauceConector y su acceso directo) solo se toca si ESTA instalación usa el puesto
    # aislado. Una instalación paralela (sin aislar) NUNCA lo borra: pertenece a la E14 del equipo.
    for x in ((PA.raiz() / "forms-e14", PA.raiz() / "ms-playwright-e14", PA.raiz() / "config-e14",
               PA.raiz() / "forms-e14.anterior") if aislado else ()):
        if x.is_dir():
            shutil.rmtree(x, ignore_errors=True)
            quitados.append(str(x))
    nav = lab / "datos" / "ms-playwright"
    if nav.is_dir():
        shutil.rmtree(nav, ignore_errors=True)          # el navegador no es un dato: se reinstala
    if borrar_datos:
        for x in (lab / "datos", lab / "informes", lab / "registros", *((_datos_puesto(),) if aislado else ())):
            shutil.rmtree(x, ignore_errors=True)
        try:
            lab.rmdir()
        except OSError:
            pass
    for nombre in (("Cauce E14.lnk",) if aislado else ()):
        acceso = _home / "Desktop" / nombre
        if acceso.exists():
            acceso.unlink()
            quitados.append(nombre)
    E.decir(f"Desinstalado: {', '.join(quitados) or 'nada que quitar'}.")
    E.decir(("Datos borrados. " if borrar_datos else f"Datos conservados en {lab / 'datos'}. ") + f"Respaldo: {z or 'no había datos'}")
    E.decir("La cuenta restringida, sus permisos, los filtros de red y E11/E12/E13 no se han tocado.")
    return 0


def acceso_directo() -> int:
    """Acceso «Cauce E14» en el escritorio: abre el panel sin terminal (pythonw)."""
    if os.name != "nt":
        return 0
    if os.environ.get("CAUCE_E14_SIN_AISLAR") == "1":
        # E31: una instalación paralela (la candidata) usaría el MISMO nombre que el acceso de E14 y lo pisaría
        E.decir("Acceso directo NO creado: esta es una instalación paralela y «Cauce E14.lnk» es el de la E14 del equipo.")
        return 0
    pyw = Path(sys.executable).with_name("pythonw.exe")
    destino = _home / "Desktop" / "Cauce E14.lnk"
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{destino}');"
          f"$s.TargetPath='{pyw if pyw.exists() else sys.executable}';$s.Arguments='\"{AQUI / 'cauce_panel.pyw'}\"';"
          f"$s.WorkingDirectory='{AQUI}';$s.Description='Cauce E14 (candidato): panel de inicio y cierre';$s.Save()")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
    E.decir(f"Acceso directo: {destino}" if r.returncode == 0 else f"No se pudo crear el acceso directo: {r.stderr[-200:]}")
    return r.returncode


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else ""
    if cmd == "instalar":
        esperado = argv[argv.index("--esperado") + 1] if "--esperado" in argv else None
        fuente = argv[argv.index("--fuente-forms") + 1] if "--fuente-forms" in argv else None
        rc = instalar(esperado, fuente)
        if rc == 0 and "--sin-acceso" not in argv:
            acceso_directo()
        return rc
    if cmd in ("iniciar", "demo"):
        if "--automatica" in argv:
            os.environ["CAUCE_LAB_FORMS_AUTOMATICA"] = "1"
            E.decir("AVISO: modalidad AUTOMÁTICA de Forms DISPONIBLE (no activa); solo portal propio y con frase por lote."
                    + (" En el puesto aislado NO se habilita: sigue apagada." if modo_aislado() else ""))
        return iniciar("--no-abrir" not in argv, real="--real" in argv)
    if cmd == "detener":
        return detener("--forzar" in argv)
    if cmd == "nodos":
        return nodos(argv[1:])
    if cmd == "arranque":           # E30 · T7b: estado | activar | desactivar [--crear-tarea-real]
        acc = argv[1] if len(argv) > 1 else "estado"
        if acc not in ("estado", "activar", "desactivar"):
            E.decir("uso: e14.py arranque estado | activar | desactivar [--crear-tarea-real]")
            return 2
        r = OP.arranque_al_iniciar_sesion(acc, sys.executable, str(Path(__file__).resolve()), argv)
        if acc != "estado" and r.get("ejecutada") and r.get("codigo") == 0:
            OP.anotar(_registros(), "arranque_al_iniciar_sesion", accion=acc)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0 if not r.get("ejecutada") or r.get("codigo") == 0 or acc == "estado" else 1
    if cmd == "paradas":
        reg = _registros()
        nueva = OP.revisar_parada_anterior(reg) if not e14_en_marcha() else None
        print(json.dumps({"nueva_parada_inesperada": nueva, **OP.resumen(reg, 20)}, ensure_ascii=False, indent=1))
        return 0
    if cmd == "situacion":
        print(json.dumps(situacion(), ensure_ascii=False))
        return 0
    if cmd == "diagnostico":
        return diagnostico()
    if cmd == "respaldar":
        respaldar()
        return 0
    if cmd == "restaurar" and len(argv) > 1:
        return restaurar(argv[1])
    if cmd == "desinstalar":
        return desinstalar("--borrar-datos" in argv)
    if cmd == "urls":
        modo_aislado()
        print(json.dumps(urls(), ensure_ascii=False))
        return 0
    if cmd == "conexiones":
        return abrir_conexiones()
    if cmd == "acceso":
        return acceso_directo()
    if cmd == "panel":
        import runpy
        runpy.run_path(str(AQUI / "cauce_panel.pyw"), run_name="__main__")
        return 0
    modo_aislado()
    return T.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
