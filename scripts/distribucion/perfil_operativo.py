"""E30 · T6 · Perfil OPERATIVO de Cauce: configuración, puertos y datos propios, separados de E14 (que sigue siendo
laboratorio con datos ficticios). Decisión D-3 de Diego (06-12-2026).

NO instala ni arranca nada. Prepara y COMPRUEBA la carpeta de un perfil operativo:

    python scripts/distribucion/perfil_operativo.py preparar DIR [--manifiesto RUTA]
    python scripts/distribucion/perfil_operativo.py comprobar DIR [--json RUTA]
    python scripts/distribucion/perfil_operativo.py entorno-monitor DIR      (solo para el lanzador: imprime el entorno
                                                                               SIN secretos; ver más abajo)

Qué garantiza «preparar»:
- Carpeta, puertos (+700: Monitor 8800, Forms 9565, Network Engine 9580) y datos PROPIOS. Se niega dentro de una
  instalación conocida (E14, E13, laboratorios, C:\\cauce-msi) o en una carpeta con otras cosas.
- Identidad verificable: perfil.json con el manifiesto (nombre y SHA-256), los commits y la fecha.
- Secretos (clave de sesión de Monitor y contraseña del administrador) con secrets_store de Network Engine: DPAPI en
  Windows (solo esta cuenta en este equipo), archivo 0600 en Linux. NUNCA en perfil.json, estado.json ni .env. La
  contraseña se muestra UNA vez al prepararla.
- Monitor en «produccion»: sin laboratorio, sin /api/docs, sin rutas de prueba y sin datos de demostración.
- Network Engine en modo real (no «sim»), rotación y arrendamientos apagados (fuera del flujo operativo).
- Publicador de nodos remotos APAGADO y sin autorización; sin portal propio ni de citas de laboratorio.
- Network Engine informa y autoriza o bloquea (D-1): no dirige el tráfico del navegador. Una pérdida de conexión
  durante una operación nunca provoca un reenvío automático (lo garantizan Forms y Monitor; aquí no se cambia).

Qué comprueba «comprobar» (solo lee): todo lo anterior, que ningún secreto aparece en claro en otro archivo de la
carpeta, cómo están protegidos y la integridad de la clave de huellas de Forms (huella.key frente al clave_id de
operaciones.json).

LÍMITES CONOCIDOS (no se resuelven aquí; ver docs/E30_PERFIL_OPERATIVO.md):
- En «produccion», Monitor NO monta el autorrelleno con Forms ni «Estado de Cauce» (son SOLO_LABORATORIO en
  monitoreo/modulos.py). Habilitarlos en producción es una decisión de alcance (D-5) y un cambio de Monitor aparte.
- El flujo administrativo en producción exige MONITOREO_PRODUCCION_FLUJO_ADMIN=1, consentimiento verificable y copia
  externa del diario en otra unidad (MONITOREO_DIARIO_COPIA): se deja APAGADO hasta que Diego lo decida.
- El puesto Forms aislado depende de reglas de cortafuegos creadas como administrador para los puertos de E14
  (9370/9380/9399). En otros puertos hacen falta reglas nuevas: requiere autorización expresa (no se crean aquí).
- huella.key de Forms está en claro (0600 / carpeta protegida), no cifrada con DPAPI.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

AQUI = Path(__file__).resolve().parent
NE_RAIZ = AQUI.parents[1]
sys.path.insert(0, str(NE_RAIZ))
from cauce.secrets_store import read_secret, storage_method, write_secret  # noqa: E402

ESQUEMA = "cauce.perfil_operativo/1"
DESPLAZAMIENTO = 700
BASE = {"monitor": 8100, "forms": 8865, "network_engine": 8880}
PUERTOS = {k: v + DESPLAZAMIENTO for k, v in BASE.items()}
SECRETOS = {"monitor_secret_key": "MONITOREO_SECRET_KEY", "monitor_admin": "MONITOREO_ADMIN_PASSWORD"}
HOME = Path(os.environ.get("USERPROFILE") or Path.home())
PROTEGIDAS = [HOME / n for n in ("cauce-lab-e14", "cauce-lab-e14-respaldos", "cauce-lab-e13", "cauce-lab-e12",
                                  "cauce-lab-e11", "cauce-lab-e10", "cauce-lab-rc3", "cauce-lab-integrado",
                                  "Cauce-AI-Center")] + [Path("C:/cauce-msi"), Path("C:/CauceConector")]
TEXTO = {".json", ".jsonl", ".env", ".txt", ".md", ".log", ".cfg", ".ini", ".toml", ".yaml", ".yml", ".py", ".cmd",
         ".ps1", ".bat", ""}


class PerfilError(Exception):
    pass


def _ahora() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _dentro(a: Path, b: Path) -> bool:
    try:
        a.resolve().relative_to(b.resolve())
        return True
    except ValueError:
        return False


def _sha(ruta: Path) -> str:
    return hashlib.sha256(ruta.read_bytes()).hexdigest()


def preparar(d: Path, manifiesto: Path, mostrar=print) -> dict:
    d = d.resolve()
    for p in PROTEGIDAS:
        if _dentro(d, p) or _dentro(p, d):
            raise PerfilError(f"{d} coincide con o contiene una instalación conocida ({p}): elija otra carpeta")
    if d.exists() and any(d.iterdir()) and not (d / "perfil.json").exists():
        raise PerfilError(f"{d} no está vacía y no es un perfil operativo")
    if (d / "perfil.json").exists():
        raise PerfilError(f"{d} ya tiene un perfil operativo: «comprobar» lo revisa; no se rehace encima")
    m = json.loads(manifiesto.read_text("utf-8"))
    for sub in ("config", "secretos", "datos/monitor", "datos/network-engine", "datos/forms", "registros"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    metodo = None
    valores = {"monitor_secret_key": secrets.token_urlsafe(48), "monitor_admin": secrets.token_urlsafe(18)}
    for nombre, valor in valores.items():
        metodo = write_secret(str(d / "secretos" / f"{nombre}.dat"), valor)
    ne_cfg = {"data_dir": str(d / "datos" / "network-engine"), "api": {"port": PUERTOS["network_engine"]},
              "lab": {"rotation_enabled": False}, "sessions": {"persist": True},
              "_perfil": "operativo: modo real (cauce run), sin simulación ni rotación"}
    (d / "config" / "network-engine.json").write_text(json.dumps(ne_cfg, indent=1, ensure_ascii=False), "utf-8")
    perfil = {
        "esquema": ESQUEMA, "creado": _ahora(), "carpeta": str(d),
        "manifiesto": {"nombre": m.get("nombre"), "sha256": _sha(manifiesto), "ruta": str(manifiesto)},
        "commits": {"monitor": m["monitor"]["commit"], "forms": m["forms"]["commit"],
                    "network_engine_base": m["network_engine"]["base"]},
        "puertos": PUERTOS,
        "monitor": {"MONITOREO_ENTORNO": "produccion", "MONITOREO_HOST": "127.0.0.1",
                    "MONITOREO_PUERTO": str(PUERTOS["monitor"]), "MONITOREO_DATA_DIR": str(d / "datos" / "monitor"),
                    "MONITOREO_DATOS_DEMO": "0", "MONITOREO_EXIGIR_CONSENTIMIENTO": "1",
                    "MONITOREO_PRODUCCION_FLUJO_ADMIN": "0",
                    "MONITOREO_NETWORK_PUERTO": str(PUERTOS["network_engine"])},
        "network_engine": {"modo": "real", "rotacion": False, "config": str(d / "config" / "network-engine.json")},
        "forms": {"puerto": PUERTOS["forms"], "datos": str(d / "datos" / "forms"), "aislado_exigido": True},
        "publicador_nodos": {"activo": False, "motivo": "D4: multinodo en pausa; nunca en el perfil operativo"},
        "portal_laboratorio": False,
        "secretos": {"metodo": metodo, "archivos": sorted(f"secretos/{n}.dat" for n in valores)},
    }
    (d / "perfil.json").write_text(json.dumps(perfil, indent=1, ensure_ascii=False), "utf-8")
    mostrar(f"Perfil operativo preparado en {d} (puertos {PUERTOS}).")
    mostrar(f"Contraseña inicial del administrador de Monitor (se muestra SOLO ahora; guárdela en un gestor de "
            f"contraseñas): {valores['monitor_admin']}")
    return perfil


def entorno_monitor(d: Path) -> dict:
    """Entorno con el que el LANZADOR arranca Monitor: lee los secretos en el momento (nunca se escriben en claro)."""
    p = json.loads((d / "perfil.json").read_text("utf-8"))
    env = dict(p["monitor"])
    for nombre, var in SECRETOS.items():
        env[var] = read_secret(str(d / "secretos" / f"{nombre}.dat"))
    return env


def _ok(filas, nombre, bien, detalle=""):
    filas.append({"estado": "OK" if bien else "FALLA", "nombre": nombre, "detalle": detalle})


def comprobar(d: Path) -> list[dict]:
    d = d.resolve()
    f: list[dict] = []
    try:
        p = json.loads((d / "perfil.json").read_text("utf-8"))
    except (OSError, ValueError) as e:
        _ok(f, "perfil.json", False, str(e))
        return f
    _ok(f, "perfil.json", p.get("esquema") == ESQUEMA, p.get("esquema", ""))
    man = Path(p["manifiesto"]["ruta"])
    _ok(f, "identidad (manifiesto)", man.exists() and _sha(man) == p["manifiesto"]["sha256"],
        f"{p['manifiesto']['nombre']} sha256 {p['manifiesto']['sha256'][:12]}"
        + ("" if man.exists() and _sha(man) == p["manifiesto"]["sha256"] else " — el manifiesto cambió o no está"))
    _ok(f, "puertos propios", p.get("puertos") == PUERTOS, str(p.get("puertos")))
    mon = p.get("monitor") or {}
    _ok(f, "Monitor en producción", mon.get("MONITOREO_ENTORNO") == "produccion" and mon.get("MONITOREO_DATOS_DEMO") == "0",
        "sin laboratorio, sin /api/docs, sin datos de demostración")
    _ok(f, "secretos fuera de la configuración", not (set(SECRETOS.values()) & set(mon)),
        "MONITOREO_SECRET_KEY y MONITOREO_ADMIN_PASSWORD no están en perfil.json")
    ne = p.get("network_engine") or {}
    try:
        cfg = json.loads(Path(ne["config"]).read_text("utf-8"))
        rot = bool((cfg.get("lab") or {}).get("rotation_enabled"))
    except (OSError, ValueError, KeyError):
        rot = True
    _ok(f, "Network Engine real y sin rotación", ne.get("modo") == "real" and not ne.get("rotacion") and not rot)
    aut = d / "datos" / "network-engine" / "publicador_nodos.json"
    try:
        activo = bool(json.loads(aut.read_text("utf-8")).get("activo")) if aut.exists() else False
    except (OSError, ValueError):
        activo = True                                     # ilegible: no se da por apagado
    _ok(f, "publicador de nodos apagado", not activo and not (p.get("publicador_nodos") or {}).get("activo"))
    _ok(f, "sin portal de laboratorio", p.get("portal_laboratorio") is False)
    # secretos: legibles por esta cuenta, protegidos y sin copia en claro en ningún otro archivo de la carpeta
    valores = {}
    for nombre in SECRETOS:
        ruta = d / "secretos" / f"{nombre}.dat"
        try:
            valores[nombre] = read_secret(str(ruta))
            prot = storage_method() == "dpapi" or (os.stat(ruta).st_mode & 0o077) == 0
            _ok(f, f"secreto {nombre}", prot, f"{storage_method()}" + ("" if prot else " — permisos demasiado abiertos"))
        except OSError as e:
            _ok(f, f"secreto {nombre}", False, str(e))
    en_claro = []
    for ruta in d.rglob("*"):
        if not ruta.is_file() or _dentro(ruta, d / "secretos") or ruta.suffix.lower() not in TEXTO:
            continue
        try:
            texto = ruta.read_text("utf-8", errors="ignore")
        except OSError:
            continue
        en_claro += [f"{ruta.relative_to(d)} ({n})" for n, v in valores.items() if v and v in texto]
    _ok(f, "ningún secreto en claro fuera de secretos/", not en_claro, "; ".join(en_claro[:5]))
    # integridad de la clave de huellas de Forms
    fd = Path((p.get("forms") or {}).get("datos", d / "datos" / "forms"))
    key, ops = fd / "huella.key", fd / "operaciones.json"
    if not key.exists() and not ops.exists():
        _ok(f, "huella.key de Forms", True, "aún no creada (Forms la crea al primer uso)")
    else:
        try:
            k = key.read_bytes()
            cid = (json.loads(ops.read_text("utf-8")).get("clave_id") if ops.exists() else None)
            bien = len(k) == 32 and (cid is None or hashlib.sha256(k).hexdigest()[:16] == cid)
            _ok(f, "huella.key de Forms", bien, "32 bytes y casa con operaciones.json" if bien else
                "no casa con operaciones.json: Forms bloqueará los envíos hasta una revisión humana")
        except (OSError, ValueError) as e:
            _ok(f, "huella.key de Forms", False, f"{type(e).__name__}: falta o ilegible con registro existente")
    return f


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Perfil operativo de Cauce (E30 · T6). No instala ni arranca nada.")
    sub = ap.add_subparsers(dest="orden", required=True)
    pr = sub.add_parser("preparar")
    pr.add_argument("dir")
    pr.add_argument("--manifiesto", default=str(AQUI / "manifiesto.json"))
    co = sub.add_parser("comprobar")
    co.add_argument("dir")
    co.add_argument("--json")
    en = sub.add_parser("entorno-monitor")
    en.add_argument("dir")
    a = ap.parse_args(argv)
    try:
        if a.orden == "preparar":
            preparar(Path(a.dir), Path(a.manifiesto))
            return 0
        if a.orden == "entorno-monitor":
            env = entorno_monitor(Path(a.dir))
            print(json.dumps({k: ("***" if k in SECRETOS.values() else v) for k, v in env.items()}, indent=1))
            return 0
        filas = comprobar(Path(a.dir))
        for x in filas:
            print(f"  [{x['estado']}] {x['nombre']}" + (f" — {x['detalle']}" if x["detalle"] else ""))
        if a.json:
            Path(a.json).write_text(json.dumps(filas, indent=1, ensure_ascii=False), "utf-8")
        mal = [x for x in filas if x["estado"] != "OK"]
        print("RESULTADO:", "FALLA" if mal else "OK")
        return 1 if mal else 0
    except PerfilError as e:
        print("ERROR:", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
