"""E30 · Operación de una instalación Cauce (E14 o perfil operativo): autorización del publicador de nodos remotos (T1),
registro de arranques y paradas con vigía de procesos (T7a) y lectura de eventos de Windows (solo lectura).

Solo biblioteca estándar. No toca Windows, ni el cortafuegos, ni crea tareas programadas.

T1 · Publicador de nodos remotos
- Apagado por defecto. Solo arranca si ``datos/network-engine/publicador_nodos.json`` dice ``"activo": true``.
- La decisión es explícita (``activar`` / ``desactivar``, con quién y motivo), sobrevive a reinicios (vive en datos/) y
  queda en ``registros/paradas.jsonl``.
- Al RESTAURAR un respaldo se vuelve a apagar: un respaldo antiguo nunca reactiva el contacto con un nodo.
- ``CAUCE_E14_SIN_NODOS=1`` sigue siendo un apagado forzado que gana a la autorización.

T7a · Registro de paradas (``registros/paradas.jsonl``, una línea JSON por evento)
- ``arranque``: id de arranque, procesos (nombre → PID) y commit.
- ``proceso_terminado``: lo anota el VIGÍA (proceso aparte que late cada 15 s en ``registros/latido.json``). En Windows
  el vigía abre un descriptor de cada proceso al empezar y por eso puede leer su código de salida; en Linux no es su
  padre y el código queda ``null`` (se dice, no se inventa).
- ``parada_ordenada``: la anota ``detener`` (antes de cerrar escribe ``registros/deteniendo.json`` para que el vigía no
  confunda ese cierre con una caída).
- ``parada_inesperada``: se detecta al volver a arrancar (o en el diagnóstico) cuando el último arranque no tiene parada
  ordenada. Incluye el último latido y los eventos de Windows de ese intervalo, pero la causa queda «no demostrada»:
  coincidir en el tiempo no prueba nada.
- ``recuperacion``: el arranque que sigue a una parada inesperada.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "laboratorio_integrado"))
import identidad_proceso as IP  # noqa: E402  (E31.3: identidad segura antes de terminar procesos)

ESQUEMA_AUT = "cauce.e30.publicador/1"
ARCHIVO_AUT = "publicador_nodos.json"
ARCHIVO_PARADAS = "paradas.jsonl"
ARCHIVO_LATIDO = "latido.json"
ARCHIVO_DETENIENDO = "deteniendo.json"
LATIDO_S = 15.0
WINDOWS = os.name == "nt"
# Eventos del registro «System» relacionados con apagados, reinicios, suspensiones y cierres de sesión (solo lectura).
EVENTOS_WINDOWS = {41: "Kernel-Power 41: el sistema se reinició sin apagarse limpiamente",
                   42: "Kernel-Power 42: el equipo entra en suspensión",
                   107: "Kernel-Power 107: el equipo vuelve de la suspensión",
                   1074: "User32 1074: un usuario o programa pidió apagar o reiniciar",
                   6005: "EventLog 6005: arranque del registro de eventos (inicio de Windows)",
                   6006: "EventLog 6006: parada limpia del registro de eventos (apagado ordenado)",
                   6008: "EventLog 6008: el apagado anterior fue inesperado",
                   7002: "Winlogon 7002: cierre de sesión de usuario"}


def _ahora() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _escribir_atomico(ruta: Path, doc: Any) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_name(f"{ruta.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    for i in range(10):                      # Windows: el destino puede estar abierto un instante por otro proceso
        try:
            os.replace(tmp, ruta)
            return
        except PermissionError:
            time.sleep(0.1 * (i + 1))
    os.replace(tmp, ruta)


def _leer_json(ruta: Path) -> Optional[dict]:
    try:
        d = json.loads(ruta.read_text("utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


# ================================================================================================ T1 · publicador
def autorizacion_publicador(datos_ne: Path) -> dict:
    """Estado de la autorización. Sin archivo, ilegible o con otro esquema: APAGADO (falla cerrado)."""
    d = _leer_json(datos_ne / ARCHIVO_AUT)
    forzado = os.environ.get("CAUCE_E14_SIN_NODOS") == "1"
    if not d or d.get("esquema") != ESQUEMA_AUT or not isinstance(d.get("activo"), bool):
        base = {"activo": False, "motivo": "sin autorización (apagado por defecto)", "cuando": None, "por": None}
        if d is not None and (datos_ne / ARCHIVO_AUT).exists():
            base["motivo"] = "archivo de autorización ilegible o de otro formato: se trata como apagado"
    else:
        base = {"activo": d["activo"], "motivo": d.get("motivo"), "cuando": d.get("cuando"), "por": d.get("por")}
    base["forzado_apagado"] = forzado
    base["efectivo"] = bool(base["activo"]) and not forzado
    return base


def fijar_publicador(datos_ne: Path, activo: bool, por: str, motivo: str, registros: Optional[Path] = None) -> dict:
    por, motivo = (por or "").strip()[:80], (motivo or "").strip()[:300]
    if activo and (not por or not motivo):
        raise ValueError("para activar el publicador hay que indicar quién lo autoriza y el motivo")
    doc = {"esquema": ESQUEMA_AUT, "activo": bool(activo), "cuando": _ahora(), "por": por or "operador",
           "motivo": motivo or ("desactivado" if not activo else "")}
    _escribir_atomico(datos_ne / ARCHIVO_AUT, doc)
    if registros is not None:
        anotar(registros, "publicador_" + ("activado" if activo else "desactivado"), por=doc["por"], motivo=doc["motivo"])
    return autorizacion_publicador(datos_ne)


def apagar_por_restauracion(datos_ne: Path, registros: Optional[Path] = None) -> None:
    """Tras restaurar un respaldo el publicador queda SIEMPRE apagado, aunque el respaldo lo tuviera activo."""
    previo = autorizacion_publicador(datos_ne)
    _escribir_atomico(datos_ne / ARCHIVO_AUT, {"esquema": ESQUEMA_AUT, "activo": False, "cuando": _ahora(),
                                               "por": "restauracion", "motivo": "apagado al restaurar un respaldo"})
    if registros is not None:
        anotar(registros, "publicador_desactivado", por="restauracion",
               motivo=f"restauración de respaldo (antes: {'activo' if previo['activo'] else 'apagado'})")


# ================================================================================================ T7a · registro
def anotar(registros: Path, evento: str, **campos: Any) -> dict:
    fila = {"ts": _ahora(), "epoch": round(time.time(), 1), "evento": evento, **campos}
    registros.mkdir(parents=True, exist_ok=True)
    with open(registros / ARCHIVO_PARADAS, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(fila, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return fila


def eventos(registros: Path, ultimos: int = 200) -> list[dict]:
    try:
        lineas = (registros / ARCHIVO_PARADAS).read_text("utf-8").splitlines()[-ultimos:]
    except OSError:
        return []
    out = []
    for ln in lineas:
        try:
            out.append(json.loads(ln))
        except ValueError:
            out.append({"evento": "linea_ilegible"})        # una línea cortada por un apagado no rompe el resto
    return out


def _ultimo_arranque(evs: list[dict]) -> Optional[dict]:
    return next((e for e in reversed(evs) if e.get("evento") == "arranque"), None)


def pid_vivo(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if not WINDOWS:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
    if not h:
        return False
    c = ctypes.c_ulong()
    ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(c))
    ctypes.windll.kernel32.CloseHandle(h)
    return c.value == 259


def revisar_parada_anterior(registros: Path, vivo: Callable[[int], bool] = pid_vivo,
                            leer_eventos_windows: Optional[Callable[[float, float], dict]] = None) -> Optional[dict]:
    """Si el último arranque no terminó con una parada ordenada y ya no queda ningún proceso suyo vivo, anota
    ``parada_inesperada`` (una sola vez por arranque). Devuelve la fila anotada o None. Nunca afirma una causa."""
    evs = eventos(registros, 2000)
    arr = _ultimo_arranque(evs)
    if not arr:
        return None
    aid = arr.get("id_arranque")
    posteriores = [e for e in evs if e.get("id_arranque") == aid and e is not arr]
    if any(e.get("evento") in ("parada_ordenada", "parada_inesperada") for e in posteriores):
        return None
    pids = {k: v for k, v in (arr.get("procesos") or {}).items() if isinstance(v, int)}
    if any(vivo(p) for p in pids.values()):
        return None                                           # sigue en marcha: no es una parada
    lat = _leer_json(registros / ARCHIVO_LATIDO)
    lat = lat if lat and lat.get("id_arranque") == aid else None
    desde = float((lat or {}).get("epoch") or arr.get("epoch") or 0)
    terminados = [{k: e.get(k) for k in ("ts", "proceso", "pid", "codigo_salida")} for e in posteriores
                  if e.get("evento") == "proceso_terminado"]
    win = (leer_eventos_windows or eventos_windows)(desde, time.time())
    return anotar(registros, "parada_inesperada", id_arranque=aid,
                  ultimo_latido=(lat or {}).get("ts"), ultimo_latido_vivos=(lat or {}).get("vivos"),
                  procesos=pids, procesos_terminados_vistos_por_vigia=terminados,
                  eventos_windows_en_el_intervalo=win,
                  causa="no demostrada",
                  nota=("Ningún proceso de este arranque sigue vivo y no consta una parada ordenada. Los eventos de "
                        "Windows del intervalo se muestran como contexto: coincidir en el tiempo no demuestra la causa."))


def registrar_arranque(registros: Path, procesos: dict[str, int], **extra: Any) -> str:
    """Anota el arranque (y, si el anterior acabó de forma inesperada, una fila de recuperación). Devuelve su id."""
    previa = revisar_parada_anterior(registros)
    evs = eventos(registros, 50)
    ultima_inesperada = next((e for e in reversed(evs) if e.get("evento") == "parada_inesperada"), None)
    aid = time.strftime("%Y%m%dT%H%M%S") + "-" + secrets.token_hex(3)
    (registros / ARCHIVO_DETENIENDO).unlink(missing_ok=True)
    if previa or (ultima_inesperada and not any(e.get("evento") == "recuperacion" and
                                                e.get("tras") == ultima_inesperada.get("id_arranque") for e in evs)):
        ref = (previa or ultima_inesperada).get("id_arranque")
        anotar(registros, "recuperacion", id_arranque=aid, tras=ref,
               nota="arranque tras una parada no ordenada: las operaciones abiertas siguen inciertas hasta revisión "
                    "humana (Forms, Network Engine y Monitor no reenvían nada por sí solos)")
    anotar(registros, "arranque", id_arranque=aid, procesos={k: v for k, v in procesos.items() if isinstance(v, int)},
           pid_lanzador=os.getpid(), **extra)
    return aid


def marcar_deteniendo(registros: Path, orden: str) -> None:
    _escribir_atomico(registros / ARCHIVO_DETENIENDO, {"ts": _ahora(), "epoch": time.time(), "orden": orden})


def registrar_parada(registros: Path, orden: str, codigo: int, vivos_antes: dict[str, bool], **extra: Any) -> Optional[dict]:
    evs = eventos(registros, 2000)
    arr = _ultimo_arranque(evs)
    aid = (arr or {}).get("id_arranque")
    if aid and any(e.get("id_arranque") == aid and e.get("evento") in ("parada_ordenada", "parada_inesperada") for e in evs):
        aid = None                    # ese arranque ya estaba cerrado: esta parada no corresponde a ningún arranque anotado
    fila = anotar(registros, "parada_ordenada", id_arranque=aid, orden=orden,
                  codigo=codigo, vivos_antes=vivos_antes, **extra)
    (registros / ARCHIVO_DETENIENDO).unlink(missing_ok=True)
    return fila


def resumen(registros: Path, n: int = 8) -> dict:
    evs = eventos(registros, 500)
    arr = _ultimo_arranque(evs)
    lat = _leer_json(registros / ARCHIVO_LATIDO)
    return {"ultimo_arranque": arr and {k: arr.get(k) for k in ("ts", "id_arranque", "procesos")},
            "ultimo_latido": lat and {k: lat.get(k) for k in ("ts", "id_arranque", "vivos")},
            "paradas_inesperadas": sum(1 for e in evs if e.get("evento") == "parada_inesperada"),
            "ultimos": [{k: e.get(k) for k in ("ts", "evento", "id_arranque", "orden", "proceso", "codigo_salida", "causa")
                         if e.get(k) is not None} for e in evs[-n:]]}


# ================================================================================================ vigía
class _Descriptor:
    """Windows: un descriptor abierto al empezar permite leer el código de salida aunque el proceso no sea hijo."""

    def __init__(self, pid: int):
        self.pid, self.h = pid, None
        if WINDOWS:
            import ctypes
            self.h = ctypes.windll.kernel32.OpenProcess(0x1000 | 0x00100000, False, int(pid)) or None

    def terminado(self) -> tuple[bool, Optional[int]]:
        if WINDOWS and self.h:
            import ctypes
            c = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(self.h, ctypes.byref(c)) and c.value != 259:
                return True, int(c.value)
            return False, None
        return (not pid_vivo(self.pid)), None


def vigia(registros: Path, id_arranque: str, procesos: dict[str, int], latido_s: float = LATIDO_S,
          max_vueltas: Optional[int] = None) -> int:
    """Bucle del vigía: late, detecta procesos terminados y anota su código de salida si se puede. NO reinicia nada:
    reiniciar a ciegas podría repetir una operación; eso lo decide una persona."""
    desc = {n: _Descriptor(p) for n, p in procesos.items() if isinstance(p, int)}
    vistos: set[str] = set()
    vueltas = 0
    while True:
        deteniendo = (registros / ARCHIVO_DETENIENDO).exists()
        vivos = {}
        for n, d in desc.items():
            fin, codigo = d.terminado()
            vivos[n] = not fin
            if fin and n not in vistos:
                vistos.add(n)
                anotar(registros, "proceso_terminado", id_arranque=id_arranque, proceso=n, pid=d.pid,
                       codigo_salida=codigo, durante_parada_ordenada=deteniendo,
                       detectado_por="vigia", nota=None if codigo is not None or WINDOWS else
                       "código de salida no disponible en este sistema (el vigía no es el proceso padre)")
        _escribir_atomico(registros / ARCHIVO_LATIDO, {"ts": _ahora(), "epoch": time.time(), "id_arranque": id_arranque,
                                                       "vivos": vivos, "pid_vigia": os.getpid()})
        vueltas += 1
        if not any(vivos.values()) or (max_vueltas is not None and vueltas >= max_vueltas):
            return 0
        time.sleep(latido_s)


def lanzar_vigia(registros: Path, id_arranque: str, procesos: dict[str, int], log: Optional[Path] = None) -> Optional[int]:
    args = [sys.executable, str(Path(__file__).resolve()), "vigia", str(registros), id_arranque, json.dumps(procesos)]
    out = open(log, "ab") if log else subprocess.DEVNULL
    p = subprocess.Popen(args, stdout=out, stderr=out, creationflags=0x00000200 | 0x08000000 if WINDOWS else 0,
                         start_new_session=not WINDOWS)
    (registros / "vigia.pid").write_text(str(p.pid))
    IP.registrar(registros / "vigia.pid", p.pid)            # E31.3: identidad al nacer
    return p.pid


def detener_vigia(registros: Path) -> None:
    """E31.3: el vigía solo se termina si se demuestra que ES el vigía de esta instalación; ante la duda no se toca."""
    f = registros / "vigia.pid"
    try:
        pid = int(f.read_text().strip())
    except (OSError, ValueError):
        return
    r = IP.terminar(pid, archivo_pid=f, raices=(registros.parent, Path(__file__).resolve().parents[2]),
                    marcas=("operacion_e14",))
    if not r["terminado"] and not r.get("ausente"):
        anotar(registros, "vigia_no_terminado", pid=pid, motivo=r["motivo"])      # queda constancia; el archivo se conserva
        return
    IP.olvidar(f)


# ================================================================================================ eventos de Windows
def eventos_windows(desde_epoch: float, hasta_epoch: float, limite: int = 40) -> dict:
    """Lee (SOLO LECTURA, ``wevtutil qe``) los eventos de apagado/suspensión/sesión del registro System en el intervalo.
    Fuera de Windows o si falla, lo dice; nunca lo deduce."""
    if not WINDOWS:
        return {"disponible": False, "motivo": "no es Windows", "eventos": []}
    ms = max(0, int((time.time() - desde_epoch) * 1000)) + 60_000
    ids = " or ".join(f"EventID={i}" for i in EVENTOS_WINDOWS)
    q = f"*[System[({ids}) and TimeCreated[timediff(@SystemTime) <= {ms}]]]"
    try:
        r = subprocess.run(["wevtutil", "qe", "System", f"/q:{q}", "/f:xml", f"/c:{limite}", "/rd:true"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"disponible": False, "motivo": f"wevtutil: {type(e).__name__}", "eventos": []}
    if r.returncode != 0:
        return {"disponible": False, "motivo": f"wevtutil código {r.returncode}: {(r.stderr or '').strip()[:200]}",
                "eventos": []}
    return {"disponible": True, "eventos": _parsear_eventos(r.stdout, desde_epoch, hasta_epoch)}


def _parsear_eventos(xml: str, desde: float, hasta: float) -> list[dict]:
    import re
    out = []
    for bloque in re.findall(r"<Event .*?</Event>", xml, re.S):
        mid = re.search(r"<EventID[^>]*>(\d+)</EventID>", bloque)
        mts = re.search(r"SystemTime=['\"]([^'\"]+)['\"]", bloque)
        prov = re.search(r"<Provider Name=['\"]([^'\"]+)['\"]", bloque)
        if not (mid and mts):
            continue
        try:            # wevtutil da SystemTime en UTC («2026-12-05T20:58:26.1234567Z»): se toman los segundos
            t = datetime.strptime(mts.group(1)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
        if not (desde - 60 <= t <= hasta + 60):
            continue
        i = int(mid.group(1))
        out.append({"id": i, "proveedor": prov.group(1) if prov else None,
                    "hora": datetime.fromtimestamp(t, timezone.utc).astimezone().isoformat(timespec="seconds"),
                    "significado": EVENTOS_WINDOWS.get(i, "")})
    return sorted(out, key=lambda e: e["hora"])


# ------------------------------------------------------------------ E30 · T7b · arranque al iniciar sesión (opcional)
TAREA_INICIO = "Cauce E14 - iniciar al entrar"
PERMISO_TAREA_REAL = "--crear-tarea-real"


def orden_tarea_inicio(accion: str, python: str, e14: str, nombre: str = TAREA_INICIO) -> list[str]:
    """Orden schtasks EXACTA (sin ejecutarla). Tarea de la cuenta actual, al iniciar SU sesión, sin privilegios
    elevados y sin contraseña guardada: «e14.py iniciar --no-abrir». Apagada por defecto: nada la crea solo."""
    if accion == "activar":
        return ["schtasks", "/Create", "/TN", nombre, "/SC", "ONLOGON", "/RL", "LIMITED", "/IT", "/F",
                "/TR", f'"{python}" "{e14}" iniciar --no-abrir']
    if accion == "desactivar":
        return ["schtasks", "/Delete", "/TN", nombre, "/F"]
    if accion == "estado":
        return ["schtasks", "/Query", "/TN", nombre, "/FO", "LIST"]
    raise ValueError(accion)


def arranque_al_iniciar_sesion(accion: str, python: str, e14: str, argv: list[str], ejecutar=None) -> dict:
    """«estado» solo consulta. «activar»/«desactivar» SOLO ejecutan schtasks con --crear-tarea-real (autorización
    expresa de Diego); sin esa marca devuelven la orden que se ejecutaría, sin tocar Windows."""
    import subprocess
    ejecutar = ejecutar or (lambda o: subprocess.run(o, capture_output=True, text=True, timeout=60))
    orden = orden_tarea_inicio(accion, python, e14)
    if sys.platform != "win32":
        return {"accion": accion, "ejecutada": False, "orden": orden, "motivo": "solo Windows"}
    if accion != "estado" and PERMISO_TAREA_REAL not in argv:
        return {"accion": accion, "ejecutada": False, "orden": orden,
                "motivo": f"simulación: sin {PERMISO_TAREA_REAL} no se crea ni se borra ninguna tarea programada"}
    r = ejecutar(orden)
    existe = r.returncode == 0 if accion == "estado" else None
    return {"accion": accion, "ejecutada": True, "orden": orden, "codigo": r.returncode, "existe": existe,
            "salida": (r.stdout or r.stderr or "")[-400:]}


def main(argv: list[str]) -> int:
    if len(argv) >= 4 and argv[0] == "vigia":
        return vigia(Path(argv[1]), argv[2], json.loads(argv[3]))
    if len(argv) >= 2 and argv[0] == "eventos-windows":
        horas = float(argv[1])
        print(json.dumps(eventos_windows(time.time() - horas * 3600, time.time()), ensure_ascii=False, indent=1))
        return 0
    print("uso: operacion_e14.py vigia REGISTROS ID PROCESOS_JSON | eventos-windows HORAS")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
