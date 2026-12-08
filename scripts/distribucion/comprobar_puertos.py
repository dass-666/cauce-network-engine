"""E31.1 · P0 permanente: ¿puede esta candidata abrir de verdad SUS puertos, sin tocar a E14?

Qué comprueba (solo lectura salvo sockets temporales que se abren y se cierran en 127.0.0.1):
  1. el desplazamiento es un entero válido (0–500; nada se convierte en 0 en silencio);
  2. los puertos DECLARADOS (manifiesto) y los que usará cada motor (lab.py y e14.py, si se da --raiz) son los mismos;
  3. ningún puerto cae en el rango reservado 9400–9499 de los filtros de E13/E14;
  4. ningún puerto coincide con otra instalación conocida (E14, RC3, E10, ...), salvo coincidencias declaradas;
  5. CAPACIDAD REAL de escucha: se abre un socket temporal en cada puerto y se cierra. Se distingue «ocupado»
     (alguien escucha), «denegado» (Windows lo prohíbe a este usuario: filtros WFP, rangos excluidos) y «libre».
     Que nadie escuche NO significa que el puerto se pueda usar (E31: WinError 10013 en 9400–9499);
  6. con --destino: ninguna URL local de los archivos de la candidata apunta a otra instalación.

NO envía ninguna solicitud HTTP ni se conecta a los servicios de E14: solo bind/close y lectura de archivos.

    python comprobar_puertos.py [--manifiesto M.json] [--raiz CLON] [--destino CARPETA] [--json]
Código de salida 0 si todo PASA; 1 si algo FALLA (cualquier discrepancia se rechaza).
"""
from __future__ import annotations

import argparse
import errno
import json
import os
import re
import socket
import sys
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))
import puertos as P  # noqa: E402

DENEGADO = {errno.EACCES, errno.EPERM, 10013}       # 10013 = WSAEACCES
OCUPADO = {errno.EADDRINUSE, 10048, 98}              # 10048 = WSAEADDRINUSE; 98 = EADDRINUSE de Linux (en Windows errno.EADDRINUSE es 10048)
OMITIR = {".git", "node_modules", ".venv", "venv", "ms-playwright", "__pycache__", "site-packages"}
# E31.1 (MSI): el CÓDIGO clonado (los repositorios traen CI, documentación y .bat con puertos de otras instalaciones)
# no es configuración de la candidata: se revisa solo lo que la instalación genera (ejecutar.cmd, estado.json, datos/…).
CODIGO_RAIZ = {"ne-src", "perfil"}                                                   # hijos directos del destino
CODIGO_LAB = {"network-engine", "monitor", "forms", "nodos-coordinador", "informes"}  # hijos directos del laboratorio
EXT = {".json", ".cmd", ".bat", ".ps1", ".env", ".toml", ".ini", ".cfg", ".yaml", ".yml", ".conf", ".txt"}
URL_LOCAL = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\]):(\d{2,5})")


def capacidad(puerto: int, host: str = "127.0.0.1") -> tuple[str, str]:
    """('libre'|'ocupado'|'denegado'|'error', detalle) abriendo un socket de escucha temporal."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind((host, puerto))
        s.listen(1)
        return "libre", "se pudo abrir y cerrar un socket de escucha"
    except OSError as e:
        n = e.winerror if getattr(e, "winerror", None) else e.errno
        if n in DENEGADO or e.errno in DENEGADO:
            return "denegado", f"el sistema prohíbe a este usuario abrirlo ({n}): no es un problema de procesos"
        if n in OCUPADO or e.errno in OCUPADO:
            return "ocupado", f"ya hay algo escuchando o reservado ({n})"
        return "error", f"{type(e).__name__} {n}: {e}"
    finally:
        s.close()


def puertos_declarados(desp: int, citas: int) -> dict[str, int]:
    return P.lab(desp, con_citas=True, puerto_citas=citas)


def puertos_de_los_motores(raiz: Path, desp: int, citas: int) -> dict[str, int]:
    """Lo que realmente usarían lab.py y e14.py con ESTAS variables (se importan del clon; sin arrancar nada)."""
    sys.path.insert(0, str(raiz / "scripts" / "laboratorio_integrado"))
    viejo = {k: os.environ.get(k) for k in ("CAUCE_LAB_DESPLAZAMIENTO_PUERTOS", "CAUCE_E14_PUERTO_CITAS")}
    os.environ["CAUCE_LAB_DESPLAZAMIENTO_PUERTOS"] = str(desp)
    os.environ["CAUCE_E14_PUERTO_CITAS"] = str(citas)
    try:
        import lab as L
        import importlib
        importlib.reload(L)
        base = json.loads((raiz / "scripts" / "laboratorio_integrado" / "versiones.json").read_text("utf-8"))["puertos"]
        d = L.desplazamiento_puertos()
        return {"monitor": base["monitor"] + d, "forms": base["forms"] + d, "network_engine": base["network_engine"] + d,
                "portal_propio": base["servidor_laboratorio"] + d, "portal_citas": int(os.environ["CAUCE_E14_PUERTO_CITAS"])}
    finally:
        for k, v in viejo.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def urls_cruzadas(destino: Path, propios: set[int], ajenos: dict[int, list[str]]) -> tuple[list[str], int]:
    """URLs locales dentro de la carpeta de la candidata que apuntan a puertos de OTRA instalación o al rango reservado."""
    malas, vistos = [], 0
    for dp, dn, fn in os.walk(destino):
        dn[:] = [d for d in dn if d.lower() not in OMITIR]
        nivel = len(Path(dp).relative_to(destino).parts)
        if nivel == 0:
            dn[:] = [d for d in dn if d.lower() not in CODIGO_RAIZ]
        elif nivel == 1 and (Path(dp) / "estado.json").exists():                  # carpeta del laboratorio
            dn[:] = [d for d in dn if d.lower() not in CODIGO_LAB]
        for f in fn:
            ruta = Path(dp) / f
            if ruta.suffix.lower() not in EXT and f.lower() != ".env":
                continue
            try:
                if ruta.stat().st_size > 1_000_000:
                    continue
                txt = ruta.read_text("utf-8", errors="replace")
            except OSError:
                continue
            vistos += 1
            for m in URL_LOCAL.finditer(txt):
                pto = int(m.group(1))
                if pto in propios:
                    continue
                if pto in ajenos or P.RESERVADO_WFP[0] <= pto <= P.RESERVADO_WFP[1]:
                    malas.append(f"{ruta}: {m.group(0)} ({', '.join(ajenos.get(pto, ['rango reservado']))})")
    return malas, vistos


def comprobar(desp, citas, raiz: Path | None = None, destino: Path | None = None,
              probar_sockets: bool = True) -> list[dict]:
    res: list[dict] = []

    def r(nombre, ok, detalle, nivel=None):
        res.append({"nombre": nombre, "estado": nivel or ("PASA" if ok else "FALLA"), "detalle": detalle})

    # 1 · desplazamiento
    if isinstance(desp, bool) or not isinstance(desp, int) or not 0 <= desp <= P.DESPLAZAMIENTO_MAX:
        r("1 desplazamiento válido", False, f"{desp!r}: debe ser un entero de 0 a {P.DESPLAZAMIENTO_MAX}")
        return res
    r("1 desplazamiento válido", True, f"+{desp}")
    if isinstance(citas, bool) or not isinstance(citas, int) or not 1024 <= citas <= 65535:
        r("1b puerto de citas válido", False, f"{citas!r}")
        return res
    decl = puertos_declarados(desp, citas)
    r("2 puertos declarados", True, json.dumps(decl))

    # 2 · declarados vs motores
    if raiz is None:
        r("2b declarados = los que usará cada motor", False,
          "no comprobable sin --raiz (clon del código de la candidata). Se rechaza: P0 debe pasar con --raiz", "PENDIENTE")
    else:
        try:
            reales = puertos_de_los_motores(raiz, desp, citas)
        except SystemExit as e:
            r("2b declarados = los que usará cada motor", False, f"los motores se niegan a arrancar: {e}")
            reales = None
        if reales is not None:
            dif = {k: (decl.get(k), reales.get(k)) for k in reales if decl.get(k) != reales.get(k)}
            r("2b declarados = los que usará cada motor", not dif,
              "idénticos" if not dif else f"discrepancias (declarado, real): {dif}")

    # 3 · rango reservado
    lo, hi = P.RESERVADO_WFP
    dentro = {k: v for k, v in decl.items() if lo <= v <= hi}
    r("3 fuera del rango reservado 9400–9499", not dentro, "ninguno" if not dentro else f"dentro del rango: {dentro}")

    # 4 · coincidencias con otras instalaciones
    otros = {n: ps for n, ps in P.INSTALACIONES.items() if n != "candidata E30"}
    ajenos: dict[int, list[str]] = {}
    for n, ps in otros.items():
        for k, v in ps.items():
            ajenos.setdefault(v, []).append(f"{n}:{k}")
    choques = {k: ajenos[v] for k, v in decl.items() if v in ajenos}
    r("4 sin coincidencias con otras instalaciones", not choques, "ninguna" if not choques else f"{choques}")

    # 5 · capacidad real de escucha
    if probar_sockets:
        mal = {}
        for k, v in decl.items():
            est, det = capacidad(v)
            res.append({"nombre": f"5 escucha {k} {v}", "estado": "PASA" if est == "libre" else "FALLA",
                        "detalle": f"{est}: {det}"})
            if est != "libre":
                mal[k] = est
    # 6 · URLs cruzadas
    if destino is not None:
        if destino.exists():
            malas, n = urls_cruzadas(destino, set(decl.values()), ajenos)
            r("6 ninguna URL local apunta a otra instalación", not malas,
              f"{n} archivos revisados; " + ("sin cruces" if not malas else "; ".join(malas[:10])))
        else:
            r("6 ninguna URL local apunta a otra instalación", True, f"{destino} aún no existe (nada que revisar)", "OMITIDA")
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--manifiesto", help="manifiesto.json con el perfil de la candidata (por omisión el de esta carpeta)")
    ap.add_argument("--desplazamiento", type=int, help="solo para pruebas")
    ap.add_argument("--citas", type=int, help="solo para pruebas")
    ap.add_argument("--raiz", help="clon del código de la candidata (para comparar con lo que usarán los motores)")
    ap.add_argument("--destino", help="carpeta de la candidata instalada (revisa sus URLs locales)")
    ap.add_argument("--sin-sockets", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.manifiesto:
        m = json.loads(Path(a.manifiesto).read_text("utf-8"))
        par = m.get("instalacion") or (m.get("perfiles") or {}).get("candidata_paralela") or {}
        desp, citas = par.get("desplazamiento"), par.get("puerto_citas")
    else:
        desp, citas = P.DESPLAZAMIENTOS["candidata E30"], P.PUERTO_CITAS_E30
    if a.desplazamiento is not None:
        desp = a.desplazamiento
    if a.citas is not None:
        citas = a.citas
    res = comprobar(desp, citas, Path(a.raiz) if a.raiz else None, Path(a.destino) if a.destino else None,
                    probar_sockets=not a.sin_sockets)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        for x in res:
            print(f"[{x['estado']}] {x['nombre']}: {x['detalle']}")
    malos = [x for x in res if x["estado"] in ("FALLA", "PENDIENTE")]
    print(("\nRECHAZADA: " + ", ".join(x["nombre"] for x in malos)) if malos else "\nPUERTOS: TODO PASA")
    return 1 if malos else 0


if __name__ == "__main__":
    sys.exit(main())
