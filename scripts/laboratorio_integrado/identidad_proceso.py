"""E31.3 · Identidad segura de procesos: NADA se termina sin demostrar que es el proceso que Cauce arrancó.

Por qué existe (revisión de E31.3): cinco rutas (motores, portal propio, portal de citas, vigía y publicador) terminaban
el PID de un archivo con `taskkill /PID /T /F`; cuatro sin comprobar nada o solo que «estuviera vivo». Si un proceso
muere sin limpiar su archivo y Windows reutiliza el número, el siguiente `detener` terminaba OTRO programa y sus hijos.

Qué hace este módulo (solo biblioteca estándar):
  · `identidad(pid)`: hora de creación (precisa), ruta del ejecutable y línea de órdenes.
  · `registrar(archivo_pid, pid)`: guarda esa identidad en `<archivo_pid>.id` JUNTO al archivo de PID (el archivo de PID
    sigue siendo un número: nada que ya lo lea se rompe).
  · `terminar(pid, ...)`: ANTE CUALQUIER DUDA NO TERMINA. Comprueba, con el proceso ya «fijado»:
      1. que exista y que su hora de creación coincida con la registrada (si no hay registro: que sea anterior al
         archivo de PID, es decir, que no haya nacido después);
      2. que su ejecutable y su línea de órdenes sean los registrados (sin registro: que contengan la marca del
         componente Y la carpeta de ESTA instalación);
      3. que cada hijo (árbol) haya nacido después de su padre ya verificado.
    En Windows el proceso se abre UNA vez (identificador con derecho de terminar): mientras esté abierto su número no
    puede reutilizarse, así que lo comprobado es lo que se termina (sin ventana entre comprobar y terminar). En Linux
    se usa pidfd cuando existe.
  · Nunca devuelve «terminado» si no lo terminó, y nunca lanza excepciones por un proceso ajeno o desaparecido.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path

WINDOWS = os.name == "nt"
TOLERANCIA_S = 2.0          # diferencia admitida entre la hora de creación registrada y la leída
HOLGURA_ARCHIVO_S = 5.0     # el archivo de PID se escribe justo después de crear el proceso


# ------------------------------------------------------------------------------------------------ Windows (ctypes)
if WINDOWS:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _k32.GetProcessTimes.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
                                     ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME))
    _k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    _k32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _TERMINAR, _CONSULTA, _ESPERAR = 0x0001, 0x1000, 0x00100000

    class _Entrada(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    def _abrir(pid: int, terminar: bool):
        h = _k32.OpenProcess(_CONSULTA | _ESPERAR | (_TERMINAR if terminar else 0), False, int(pid))
        return h or None

    def _creacion_h(h) -> float | None:
        c, a, b, d = (wintypes.FILETIME() for _ in range(4))
        if not _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(a), ctypes.byref(b), ctypes.byref(d)):
            return None
        t = (c.dwHighDateTime << 32) | c.dwLowDateTime
        return (t - 116444736000000000) / 1e7 if t else None

    def _exe_h(h) -> str | None:
        buf = ctypes.create_unicode_buffer(32768)
        n = wintypes.DWORD(len(buf))
        return buf.value if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else None

    def _hijos_de(pid: int) -> list[int]:
        snap = _k32.CreateToolhelp32Snapshot(0x2, 0)
        if snap in (None, 0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
            return []
        out = []
        try:
            e = _Entrada()
            e.dwSize = ctypes.sizeof(_Entrada)
            ok = ctypes.windll.kernel32.Process32FirstW(wintypes.HANDLE(snap), ctypes.byref(e))
            while ok:
                if e.th32ParentProcessID == pid and e.th32ProcessID != pid:
                    out.append(int(e.th32ProcessID))
                ok = ctypes.windll.kernel32.Process32NextW(wintypes.HANDLE(snap), ctypes.byref(e))
        finally:
            _k32.CloseHandle(snap)
        return out


def _cmd_windows(pid: int) -> str | None:
    """Línea de órdenes por CIM (PowerShell); wmic de respaldo. None si no se puede saber."""
    for orden in (["powershell", "-NoProfile", "-NonInteractive", "-Command",
                   f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
                  ["wmic", "process", "where", f"ProcessId={int(pid)}", "get", "CommandLine", "/value"]):
        try:
            r = subprocess.run(orden, capture_output=True, text=True, timeout=30)
        except Exception:  # noqa: BLE001 - sin poder leerlo, la identidad queda incompleta y NO se termina nada por ella
            continue
        txt = (r.stdout or "").strip()
        if r.returncode == 0 and txt:
            return txt.split("CommandLine=", 1)[-1].strip() if "CommandLine=" in txt else txt
    return None


# ------------------------------------------------------------------------------------------------ Linux (/proc)
def _creacion_proc(pid: int) -> float | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        campos = stat.rsplit(")", 1)[1].split()
        if campos[0] in ("Z", "X", "x"):                   # zombi: ya terminó, solo falta que su padre lo recoja
            return None
        ticks = int(campos[19])
        btime = next(int(x.split()[1]) for x in Path("/proc/stat").read_text().splitlines() if x.startswith("btime "))
        return btime + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def _hijos_proc(pid: int) -> list[int]:
    out = []
    try:
        for d in Path("/proc").iterdir():
            if not d.name.isdigit():
                continue
            try:
                ppid = int(Path(d, "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                continue
            if ppid == pid:
                out.append(int(d.name))
    except OSError:
        pass
    return out


# ------------------------------------------------------------------------------------------------ identidad
def _norm(ruta: str | None) -> str:
    return os.path.normcase(os.path.normpath(ruta)) if ruta else ""


def identidad(pid: int, con_cmd: bool = True) -> dict | None:
    """{'pid','creacion','exe','cmd'} del proceso vivo, o None si no existe o no se puede leer con seguridad."""
    pid = int(pid)
    if WINDOWS:
        h = _abrir(pid, False)
        if not h:
            return None
        try:
            c, e = _creacion_h(h), _exe_h(h)
            cmd = _cmd_windows(pid) if con_cmd else None      # el número sigue fijado mientras `h` está abierto
        finally:
            _k32.CloseHandle(h)
    else:
        c = _creacion_proc(pid)
        try:
            e = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            e = None
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip() if con_cmd else None
        except OSError:
            cmd = None
    if c is None:
        return None
    return {"pid": pid, "creacion": round(c, 3), "exe": e, "cmd": cmd}


def _archivo_id(archivo_pid: Path) -> Path:
    return archivo_pid.with_name(archivo_pid.name + ".id")


def registrar(archivo_pid: Path, pid: int) -> bool:
    """Guarda la identidad del proceso recién lanzado junto a su archivo de PID. False si no se pudo (queda el modo
    sin registro, que es más estricto al terminar)."""
    try:
        ident = identidad(pid)
        if not ident:
            return False
        _archivo_id(Path(archivo_pid)).write_text(json.dumps(ident, ensure_ascii=False), "utf-8")
        return True
    except Exception:  # noqa: BLE001 - registrar nunca debe impedir arrancar; sin registro, terminar exige MÁS pruebas
        return False


def olvidar(archivo_pid: Path) -> None:
    for f in (Path(archivo_pid), _archivo_id(Path(archivo_pid))):
        try:
            f.unlink()
        except OSError:
            pass


def _registro_valido(d) -> bool:
    return isinstance(d, dict) and isinstance(d.get("creacion"), (int, float)) and bool(d.get("pid"))


def leer_registro(archivo_pid: Path) -> dict | None:
    try:
        d = json.loads(_archivo_id(Path(archivo_pid)).read_text("utf-8-sig"))
        return d if _registro_valido(d) else None
    except (OSError, ValueError):
        return None


def registro_ilegible(archivo_pid: Path) -> bool:
    """E31.4: hay un registro de identidad (.id) pero no se puede leer o no tiene la forma esperada. Es una DUDA: quien
    termina no debe caer al modo «sin registro» (que se conforma con marca + carpeta + antigüedad)."""
    f = _archivo_id(Path(archivo_pid))
    try:
        existe = f.exists()
    except OSError:
        return True
    return existe and leer_registro(archivo_pid) is None


# ------------------------------------------------------------------------------------------------ comprobación
def _contiene(texto: str | None, ruta) -> bool:
    if not texto or not ruta:
        return False
    return str(ruta).lower().replace("\\", "/").rstrip("/") in texto.lower().replace("\\", "/")


def comprobar(pid: int, *, registro: dict | None = None, raices=(), marcas=(), referencia: float | None = None,
              actual: dict | None = None) -> tuple[bool, str]:
    """(True, motivo) solo si hay evidencia suficiente de que `pid` es el proceso de Cauce. Ante la duda, (False, por qué)."""
    ahora = actual or identidad(pid)
    if not ahora:
        return False, "no existe o no se puede leer (no se toca)"
    if registro is not None and not _registro_valido(registro):   # E31.4: registro presente pero mal formado = duda
        return False, "el registro de identidad no es válido: no se puede demostrar"
    if registro:
        if int(registro.get("pid", -1)) != int(pid):
            return False, "el registro es de otro PID"
        if abs(ahora["creacion"] - float(registro["creacion"])) > TOLERANCIA_S:
            return False, "PID reutilizado: la hora de creación no coincide con la registrada"
        if registro.get("exe") and _norm(ahora.get("exe")) != _norm(registro["exe"]):
            return False, "el ejecutable no es el registrado"
        if registro.get("exe") and not ahora.get("exe"):
            return False, "no se pudo leer el ejecutable"
        if registro.get("cmd") is not None:
            if ahora.get("cmd") is None:
                return False, "no se pudo leer la línea de órdenes"
            if ahora["cmd"].strip() != str(registro["cmd"]).strip():
                return False, "la línea de órdenes no es la registrada"
        return True, "identidad registrada coincide (hora de creación, ejecutable y órdenes)"
    # Sin registro (arrancado por una versión anterior): se exige MÁS, no menos.
    if referencia is None:
        return False, "sin registro de identidad ni archivo de referencia: no se puede demostrar"
    if ahora["creacion"] > referencia + HOLGURA_ARCHIVO_S:
        return False, "el proceso nació DESPUÉS del archivo de PID: PID reutilizado"
    cmd, exe = ahora.get("cmd"), ahora.get("exe")
    if not cmd:
        return False, "sin registro y no se pudo leer la línea de órdenes"
    if marcas and not any(m in cmd for m in marcas):
        return False, "la línea de órdenes no lleva la marca del componente"
    if raices and not any(_contiene(cmd, r) or _contiene(exe, r) for r in raices):
        return False, "ni el ejecutable ni las órdenes pertenecen a la carpeta de esta instalación"
    return True, "sin registro: marca y carpeta de la instalación coinciden y nació antes del archivo de PID"


# ------------------------------------------------------------------------------------------------ terminar
def _esperar_fin(pid: int, creacion: float, espera_s: float) -> bool:
    t0 = time.time()
    while time.time() - t0 < espera_s:
        a = identidad(pid, con_cmd=False)
        if not a or abs(a["creacion"] - creacion) > TOLERANCIA_S:
            return True
        time.sleep(0.1)
    return False


def _terminar_windows(pid: int, ident: dict, raiz_creacion: float | None, arbol: bool, espera_s: float,
                      detalle: list[str]) -> bool:
    h = _abrir(pid, True)
    if not h:
        detalle.append(f"PID {pid}: no se pudo abrir con derecho de terminar")
        return False
    try:
        c = _creacion_h(h)
        if c is None or abs(c - ident["creacion"]) > TOLERANCIA_S:
            detalle.append(f"PID {pid}: cambió entre la comprobación y la terminación; no se toca")
            return False
        if arbol:
            for hijo in _hijos_de(pid):
                hh = _abrir(hijo, True)
                if not hh:
                    continue
                try:
                    ch = _creacion_h(hh)
                finally:
                    _k32.CloseHandle(hh)
                if ch is None or ch + TOLERANCIA_S < c:        # nació antes que el padre: no es suyo (PID de padre reutilizado)
                    detalle.append(f"hijo {hijo}: nació antes que su padre; no se toca")
                    continue
                _terminar_windows(hijo, {"creacion": ch}, c, True, espera_s, detalle)
        if not _k32.TerminateProcess(h, 1):
            detalle.append(f"PID {pid}: TerminateProcess falló")
            return False
        _k32.WaitForSingleObject(h, int(espera_s * 1000))
        return True
    finally:
        _k32.CloseHandle(h)


def _terminar_posix(pid: int, ident: dict, arbol: bool, espera_s: float, detalle: list[str]) -> bool:
    fd = None
    if hasattr(os, "pidfd_open"):
        try:
            fd = os.pidfd_open(pid)
        except OSError:
            return True                                    # ya no existe
    try:
        c = _creacion_proc(pid)
        if c is None or abs(c - ident["creacion"]) > TOLERANCIA_S:
            detalle.append(f"PID {pid}: cambió entre la comprobación y la terminación; no se toca")
            return False
        hijos = _hijos_proc(pid) if arbol else []
        for hijo in hijos:
            ch = _creacion_proc(hijo)
            if ch is None or ch + TOLERANCIA_S < c:
                detalle.append(f"hijo {hijo}: nació antes que su padre; no se toca")
                continue
            _terminar_posix(hijo, {"creacion": ch}, True, espera_s, detalle)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                if fd is not None:
                    signal.pidfd_send_signal(fd, sig)
                else:
                    os.kill(pid, sig)
            except ProcessLookupError:
                return True
            except OSError as e:
                detalle.append(f"PID {pid}: {type(e).__name__}")
                return False
            if _esperar_fin(pid, ident["creacion"], espera_s / 2):
                return True
        return _esperar_fin(pid, ident["creacion"], 1.0)
    finally:
        if fd is not None:
            os.close(fd)


def terminar(pid: int, *, archivo_pid: Path | None = None, registro: dict | None = None, raices=(), marcas=(),
             referencia: float | None = None, arbol: bool = True, espera_s: float = 10.0) -> dict:
    """Termina `pid` SOLO si `comprobar` lo demuestra. Devuelve {'terminado','motivo','pid'}.

    `archivo_pid`: si se da, se lee su registro (`.id`) y su fecha sirve de referencia cuando no hay registro."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return {"terminado": False, "motivo": "PID ilegible", "pid": None}
    if pid <= 0:
        return {"terminado": False, "motivo": "PID no válido", "pid": pid}
    if pid == os.getpid():                              # quien llama no es el proceso que se quería detener
        return {"terminado": False, "motivo": "es el propio proceso que ejecuta esta orden: no se toca", "pid": pid, "ausente": True}
    if archivo_pid is not None:
        if registro is None and registro_ilegible(archivo_pid):     # E31.4: ante la duda, no se toca
            return {"terminado": False, "pid": pid,
                    "motivo": "hay un registro de identidad pero no se puede leer: no se puede demostrar; no se toca"}
        registro = registro if registro is not None else leer_registro(archivo_pid)
        if referencia is None:
            try:
                referencia = Path(archivo_pid).stat().st_mtime
            except OSError:
                referencia = None
    ahora = identidad(pid)
    if not ahora:
        return {"terminado": False, "motivo": "ya no estaba en marcha (o no se puede leer): no se toca", "pid": pid, "ausente": True}
    ok, motivo = comprobar(pid, registro=registro, raices=raices, marcas=marcas, referencia=referencia, actual=ahora)
    if not ok:
        # «PID reutilizado»: el proceso de Cauce ya no existe; el número es de otro programa y NO se toca
        reutilizado = motivo.startswith(("PID reutilizado", "el proceso nació DESPUÉS"))
        return {"terminado": False, "motivo": motivo, "pid": pid, "ausente": reutilizado}
    detalle: list[str] = []
    hecho = (_terminar_windows(pid, ahora, None, arbol, espera_s, detalle) if WINDOWS
             else _terminar_posix(pid, ahora, arbol, espera_s, detalle))
    return {"terminado": bool(hecho), "motivo": motivo + (" · " + "; ".join(detalle) if detalle else ""), "pid": pid}
