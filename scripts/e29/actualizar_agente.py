"""E29 · Actualización REVERSIBLE del agente remoto de un domicilio (p. ej. del 0.1.0 al actual).

Se ejecuta EN EL EQUIPO DEL NODO, por su administrador, con el agente DETENIDO. No instala nada fuera de la carpeta del
código, no toca el cortafuegos, rutas, adaptadores, Tailscale ni el mecanismo de arranque, no abre puertos, no arranca el
agente y no contacta con nadie (ni con la MSI ni con servicios de salud).

  inspeccionar  solo lectura: versión, identidad del nodo, destinos, credenciales (id/nombre/estado, sin secretos) y huellas
  actualizar    verifica el paquete, respalda, reemplaza SOLO la carpeta ``cauce`` del código, comprueba que la identidad, la
                configuración, las credenciales y la auditoría siguen idénticas y, si algo falla, VUELVE al código anterior
  configurar-salud  añade a nodo.json el destino firmado del servicio de salud propio (con copia previa y validación; si el
                    código no lo acepta, deja la configuración como estaba). Exige la credencial ya importada.
  restaurar     devuelve el código de un respaldo (los datos no se tocan salvo --datos)

Conserva: node_id, el archivo de configuración, la carpeta de datos (credenciales ``tokens.dat``, auditoría, resultados,
operaciones), y el modo de arranque del equipo (la misma orden de siempre). El respaldo queda junto a la carpeta del código.

  python actualizar_agente.py inspeccionar --codigo C:\\cauce-nodo-remoto --config C:\\cauce-nodo-remoto\\nodo.json
  python actualizar_agente.py actualizar --paquete cauce-agente-e29.zip --codigo ... --config ...
  python actualizar_agente.py restaurar --respaldo C:\\cauce-agente-respaldo-20261210-1030 --codigo ...
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import zipfile

SONDA = r'''
import json, sys, os, hashlib
from cauce import __version__
from cauce.remote import nodeconfig
from cauce.secrets_store import read_secret
from cauce.audit import verify_file
cfg = nodeconfig.load(sys.argv[1])
d = cfg["data_dir"]
out = {"version": __version__, "node_id": cfg["node_id"], "data_dir": d, "listen": cfg["listen"],
       "targets": sorted(cfg["targets"]), "limits": cfg["limits"]}
try:
    from cauce.remote.agent import FEATURES
    out["features"] = list(FEATURES)
except Exception:
    out["features"] = []
# SOLO LECTURA: NO se abre TokenStore (su arranque reescribe tokens.dat como sonda de escritura y, con DPAPI, cada
# reescritura da bytes distintos). Se descifra y se compara el CONTENIDO, nunca los bytes.
tp = os.path.join(d, "tokens.dat")
if os.path.exists(tp):
    try:
        data = json.loads(read_secret(tp))
        out["tokens"] = [{"id": t["id"], "name": t["name"], "scope": t["scope"], "revocada": bool(t.get("revoked_at"))}
                         for t in data.get("tokens", [])]
        out["tokens_contenido_sha"] = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    except Exception as e:
        out["tokens_bloqueado"] = "store_unreadable:" + type(e).__name__
    if os.path.exists(tp + ".lock"):
        out["tokens_bloqueado"] = "marcador de bloqueo presente"
ap = os.path.join(d, "node-audit.jsonl")
if os.path.exists(ap):
    ok, rota = verify_file(ap)
    out["auditoria"] = {"cadena_ok": bool(ok), "primer_enlace_roto": rota}
print(json.dumps(out))
'''


def _sha(path: str) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for b in iter(lambda: fh.read(1 << 20), b""):
                h.update(b)
        return h.hexdigest()
    except FileNotFoundError:
        return None


def _huellas(data_dir: str) -> dict[str, str | None]:
    """Huellas de bytes de los archivos que la actualización NO debe tocar. tokens.dat va aparte (contenido descifrado, ver SONDA)."""
    return {n: _sha(os.path.join(data_dir, n)) for n in ("node-audit.jsonl", "results.jsonl", "ops.jsonl")}


def _version_texto(codigo: str) -> str | None:
    try:
        txt = open(os.path.join(codigo, "cauce", "__init__.py"), encoding="utf-8").read()
        m = re.search(r'__version__\s*=\s*"([^"]+)"', txt)
        return m.group(1) if m else None
    except OSError:
        return None


def _sondear(codigo: str, config: str) -> dict:
    r = subprocess.run([sys.executable, "-c", SONDA, os.path.abspath(config)], cwd=codigo, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError("No se pudo leer la instalación: " + (r.stderr.strip().splitlines() or ["?"])[-1])
    return json.loads(r.stdout)


def _agente_en_marcha(info: dict) -> bool:
    """Mejor esfuerzo: ¿responde algo en el puerto del agente? (en la IP de Tailscale o en 127.0.0.1)."""
    port = int(info["listen"]["port"])
    hosts = ["127.0.0.1"]
    h = info["listen"].get("host")
    if h and h not in ("tailscale", "127.0.0.1"):
        hosts.append(h)
    for host in hosts:
        try:
            with socket.create_connection((host, port), timeout=1.0):
                return True
        except OSError:
            continue
    return False


def _arranque(codigo: str) -> dict:
    """Solo lectura: huellas de lo que arranca el agente (scripts junto al código, carpeta Inicio de Windows y tareas
    programadas que mencionen cauce.remote). Se compara antes y después: la actualización no debe cambiar NADA de esto."""
    out: dict = {"scripts_en_carpeta": {}, "inicio": {}, "tareas": {}}
    for n in sorted(os.listdir(codigo)):
        p = os.path.join(codigo, n)
        if os.path.isfile(p) and n.lower().endswith((".cmd", ".bat", ".ps1", ".vbs", ".lnk", ".sh")):
            out["scripts_en_carpeta"][n] = _sha(p)
    inicio = os.environ.get("CAUCE_ARRANQUE_DIR") or (
        os.path.join(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs", "Startup") if os.environ.get("APPDATA") else None)
    if inicio and os.path.isdir(inicio):
        for n in sorted(os.listdir(inicio)):
            p = os.path.join(inicio, n)
            if os.path.isfile(p):
                out["inicio"][n] = _sha(p)
    if sys.platform == "win32":
        try:
            r = subprocess.run(["schtasks", "/query", "/fo", "csv", "/v"], capture_output=True, text=True, timeout=60)
            for linea in r.stdout.splitlines():
                if "cauce.remote" in linea.lower() or "cauce-nodo" in linea.lower():
                    out["tareas"][linea.split('","')[1] if '","' in linea else "?"] = hashlib.sha256(linea.encode()).hexdigest()
        except (OSError, subprocess.SubprocessError):
            out["tareas"] = {"?": "no se pudo consultar"}
    else:
        out["tareas"] = {"(no aplica fuera de Windows)": ""}
    return out


def cmd_inspeccionar(a) -> dict:
    info = _sondear(a.codigo, a.config)
    info["codigo"] = os.path.abspath(a.codigo)
    info["huellas"] = _huellas(info["data_dir"])
    info["agente_en_marcha"] = _agente_en_marcha(info)
    info["arranque"] = _arranque(os.path.abspath(a.codigo))
    return info


def _verificar_paquete(zf: zipfile.ZipFile) -> dict:
    man = json.loads(zf.read("MANIFEST.json"))
    if man.get("schema") != "cauce.agente.paquete/1":
        raise RuntimeError("El paquete no es un paquete de agente de Cauce")
    en_zip = {n for n in zf.namelist() if n != "MANIFEST.json" and not n.endswith("/")}
    if en_zip != set(man["archivos"]):
        raise RuntimeError("El contenido del paquete no coincide con su manifiesto")
    for n, h in man["archivos"].items():
        if hashlib.sha256(zf.read(n)).hexdigest() != h:
            raise RuntimeError(f"Huella incorrecta en el paquete: {n}")
    return man


def _comprimir(origen: str, destino: str) -> None:
    with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED) as z:
        for raiz, _, fs in os.walk(origen):
            for f in fs:
                p = os.path.join(raiz, f)
                z.write(p, os.path.relpath(p, os.path.dirname(origen)))


def cmd_actualizar(a) -> dict:
    codigo = os.path.abspath(a.codigo)
    antes = cmd_inspeccionar(a)
    if antes["agente_en_marcha"]:
        raise RuntimeError("El agente parece estar en marcha (responde en su puerto). Deténgalo (Ctrl+C) y vuelva a intentarlo.")
    if antes.get("tokens_bloqueado"):
        raise RuntimeError("El almacén de credenciales está bloqueado: no se actualiza hasta resolverlo.")
    with zipfile.ZipFile(a.paquete) as zf:
        man = _verificar_paquete(zf)
        ts = time.strftime("%Y%m%d-%H%M%S")
        resp = os.path.join(os.path.dirname(codigo), f"cauce-agente-respaldo-{ts}")
        os.makedirs(resp)
        _comprimir(os.path.join(codigo, "cauce"), os.path.join(resp, "codigo-cauce-anterior.zip"))
        if os.path.isdir(antes["data_dir"]):
            _comprimir(antes["data_dir"], os.path.join(resp, "datos-nodo.zip"))
        shutil.copy2(a.config, os.path.join(resp, os.path.basename(a.config)))
        with open(os.path.join(resp, "snapshot-antes.json"), "w", encoding="utf-8") as fh:
            json.dump(antes, fh, indent=2)
        nuevo, viejo = os.path.join(codigo, "cauce.nuevo"), os.path.join(codigo, f"cauce.anterior-{ts}")
        shutil.rmtree(nuevo, ignore_errors=True)
        for n in man["archivos"]:
            if n.startswith("cauce/"):
                dest = os.path.join(nuevo, n[len("cauce/"):])
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as fh:
                    fh.write(zf.read(n))
    os.rename(os.path.join(codigo, "cauce"), viejo)
    os.rename(nuevo, os.path.join(codigo, "cauce"))
    problemas: list[str] = []
    despues: dict = {}
    try:
        despues = _sondear(codigo, a.config)
        if despues["node_id"] != antes["node_id"]:
            problemas.append("cambió la identidad del nodo")
        if despues["data_dir"] != antes["data_dir"]:
            problemas.append("cambió la carpeta de datos")
        if despues["listen"] != antes["listen"] or despues["targets"] != antes["targets"]:
            problemas.append("cambió la configuración efectiva (escucha o destinos)")
        if despues.get("tokens") != antes.get("tokens") or despues.get("tokens_contenido_sha") != antes.get("tokens_contenido_sha"):
            problemas.append("cambiaron las credenciales del nodo")
        if _arranque(codigo) != antes["arranque"]:
            problemas.append("cambió el mecanismo de arranque (scripts, carpeta Inicio o tareas programadas)")
        if _huellas(despues["data_dir"]) != antes["huellas"]:
            problemas.append("cambiaron archivos de datos (credenciales o auditoría)")
        if antes.get("auditoria", {}).get("cadena_ok") and not despues.get("auditoria", {}).get("cadena_ok"):
            problemas.append("la cadena de auditoría ya no se verifica")
    except Exception as e:   # noqa: BLE001 - cualquier fallo de la comprobación vuelve atrás
        problemas.append(f"el código nuevo no pudo leer la instalación: {e}")
    informe = {"schema": "cauce.agente.actualizacion/1", "momento": ts, "paquete": man.get("commit"),
               "version_antes": antes["version"], "version_despues": despues.get("version"),
               "node_id": antes["node_id"], "capacidades_despues": despues.get("features"),
               "respaldo": resp, "problemas": problemas, "revertida": False}
    if problemas:
        shutil.rmtree(os.path.join(codigo, "cauce"), ignore_errors=True)
        os.rename(viejo, os.path.join(codigo, "cauce"))
        informe["revertida"] = True
        informe["version_tras_revertir"] = _version_texto(codigo)
    else:
        informe["codigo_anterior_conservado_en"] = viejo
    with open(os.path.join(resp, "informe-actualizacion.json"), "w", encoding="utf-8") as fh:
        json.dump(informe, fh, indent=2)
    return informe


def cmd_configurar_salud(a) -> dict:
    if not re.match(r"^[a-z0-9][a-z0-9-]{2,39}$", a.id):
        raise RuntimeError("Identificador de credencial no válido")
    antes = _sondear(a.codigo, a.config)
    sondeo = (r"import json,sys;from cauce import salud_auth as s;d=sys.argv[1];i=sys.argv[2];"
              r"print(json.dumps({'instalada': i in s.credenciales_instaladas(d), 'url': s.leer_servicio(d, i)}))")
    r = subprocess.run([sys.executable, "-c", sondeo, antes["data_dir"], a.id], cwd=a.codigo, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("Este código no admite credenciales de salud: actualice primero el agente")
    est = json.loads(r.stdout)
    if not est["instalada"] or not est["url"]:
        raise RuntimeError("La credencial (o la dirección del servicio) no está importada: ejecute «python -m cauce.remote salud importar»")
    cfg = json.load(open(a.config, encoding="utf-8"))
    nombre = a.destino
    if nombre in cfg.get("targets", {}):
        raise RuntimeError(f"Ya existe el destino «{nombre}»: no se sobrescribe")
    copia = a.config + f".antes-salud-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(a.config, copia)
    cfg.setdefault("targets", {})[nombre] = {"kind": "http_get", "url": est["url"], "service": a.servicio,
                                              "firma": {"id": a.id}, "note": "Servicio de salud propio (solo lectura, firmado)"}
    if not cfg.get("egress_check"):
        cfg["egress_check"] = {"url": est["url"], "firma": {"id": a.id}}
    with open(a.config, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2, ensure_ascii=False)
    try:
        despues = _sondear(a.codigo, a.config)
        if despues["node_id"] != antes["node_id"] or nombre not in despues["targets"]:
            raise RuntimeError("la configuración resultante no coincide con lo esperado")
    except Exception as e:   # noqa: BLE001
        shutil.copy2(copia, a.config)
        raise RuntimeError(f"La configuración no se aceptó y se dejó como estaba ({e})")
    return {"configurado": True, "destino": nombre, "servicio": a.servicio, "copia_previa": copia,
            "egress_check": "firmado" if cfg["egress_check"].get("firma") else "ya existía otro; no se cambió"}


def cmd_restaurar(a) -> dict:
    codigo = os.path.abspath(a.codigo)
    zpath = os.path.join(a.respaldo, "codigo-cauce-anterior.zip")
    if not os.path.exists(zpath):
        raise RuntimeError("Ese respaldo no contiene el código anterior")
    ts = time.strftime("%Y%m%d-%H%M%S")
    if os.path.exists(os.path.join(codigo, "cauce")):
        os.rename(os.path.join(codigo, "cauce"), os.path.join(codigo, f"cauce.reemplazada-{ts}"))
    with zipfile.ZipFile(zpath) as z:
        z.extractall(codigo)
    if a.datos:
        d = os.path.join(a.respaldo, "datos-nodo.zip")
        info = json.load(open(os.path.join(a.respaldo, "snapshot-antes.json"), encoding="utf-8"))
        destino = info["data_dir"]
        if os.path.exists(destino):
            os.rename(destino, destino + f".reemplazada-{ts}")
        with zipfile.ZipFile(d) as z:
            z.extractall(os.path.dirname(destino))
    return {"restaurado": True, "version": _version_texto(codigo), "datos_restaurados": bool(a.datos)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="actualizar_agente", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("inspeccionar", "actualizar", "restaurar", "configurar-salud"):
        p = sub.add_parser(n)
        p.add_argument("--codigo", required=True, help="Carpeta del código del agente (la que contiene «cauce»)")
        if n == "configurar-salud":
            p.add_argument("--config", required=True)
            p.add_argument("--id", required=True, help="Id de la credencial importada (p. ej. casa-ronaldo-g1)")
            p.add_argument("--destino", default="salud-propia")
            p.add_argument("--servicio", default="salud-propia", help="Nombre del servicio (sus límites los declara la MSI)")
        elif n != "restaurar":
            p.add_argument("--config", required=True, help="nodo.json del agente")
        if n == "actualizar":
            p.add_argument("--paquete", required=True)
        if n == "restaurar":
            p.add_argument("--respaldo", required=True)
            p.add_argument("--datos", action="store_true", help="Restaurar también la carpeta de datos")
    a = ap.parse_args(argv)
    try:
        res = {"inspeccionar": cmd_inspeccionar, "actualizar": cmd_actualizar, "restaurar": cmd_restaurar,
               "configurar-salud": cmd_configurar_salud}[a.cmd](a)
    except (RuntimeError, OSError, zipfile.BadZipFile, KeyError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 1 if res.get("revertida") else 0


if __name__ == "__main__":
    sys.exit(main())
