"""Cauce E14 · Prueba FÍSICA del puesto Forms aislado en la MSI (puerta de seguridad → lanzamiento operativo).

Se ejecuta con el Python de Monitor, como la cuenta de Monitor (MSIGF), SIN administrador. Usa la cuenta restringida
real, el resultado firmado real y el Forms instalado para la cuenta. No envía ningún formulario ni usa datos.

  S1  puerta abierta: el puesto arranca y queda ACTIVO; quien escucha en el puerto de Forms es la cuenta restringida
  S2  la interfaz de Forms responde y Forms tiene el proxy configurado; el estado que ve la pantalla no lleva la clave
  S3  el proxy exige credencial (407 sin ella) y solo deja los dominios autorizados
  S4  no se puede abrir un segundo puesto (YA_ACTIVO)
  S5  detener: 0 procesos de la cuenta, proxy cerrado, credencial revocada, puerto de Forms libre
  S6  evidencia manipulada (copia del resultado firmado con un dato cambiado): PUERTA_CERRADA, nada arranca
  S7  cuenta distinta de la firmada: PUERTA_CERRADA
  S8  permisos ampliados (una carpeta «privada» que la cuenta SÍ puede leer): la sonda lo ve, PUERTA_CERRADA
  S9  firma vencida (misma evidencia, reloj 31 días después): no válida
  S10 Monitor muere de golpe con el puesto abierto: Windows cierra el Job (0 procesos de la cuenta) y el proxy muere

Uso:  python prueba_puesto_seguro_e14.py --monitor <carpeta con monitoreo/> --lab <carpeta del laboratorio>
                                          [--firma <carpeta con aislamiento_firmado.json>] [--forms C:\\CauceConector\\forms]
                                          [--puerto 9366] [--salida carpeta]
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--monitor", required=True)
ap.add_argument("--lab", required=True)
ap.add_argument("--firma", default="")
ap.add_argument("--forms", default=r"C:\CauceConector\forms")
ap.add_argument("--trabajo", default=r"C:\CauceConector\trabajo")
ap.add_argument("--navegadores", default=r"C:\CauceConector\ms-playwright")
ap.add_argument("--puerto", type=int, default=9366)
ap.add_argument("--proxy", type=int, default=9399)
ap.add_argument("--api", default="http://127.0.0.1:8600/api/expedientes")
ap.add_argument("--salida", default="")
ap.add_argument("--hijo", default="")          # uso interno (S10)
a = ap.parse_args()

H = Path(os.environ["USERPROFILE"])
LAB = Path(a.lab)
FIRMA = Path(a.firma) if a.firma else LAB / "datos" / "claves"
FORMS = Path(a.forms)
TRABAJO = Path(a.trabajo)
PY = FORMS / ".venv" / "Scripts" / "python.exe"
SAL = Path(a.salida) if a.salida else Path(__file__).resolve().parent
CUENTA = "cauce_conector"

sys.path.insert(0, a.monitor)
os.environ["MONITOREO_DATA_DIR"] = str(LAB / "datos" / "monitor")
from monitoreo.autorrelleno import aislamiento_lab as al  # noqa: E402
from monitoreo.autorrelleno import puesto_seguro as ps  # noqa: E402
from monitoreo.conector import aislamiento as ais  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="cauce-e14-puesto-"))
ft = TRABAJO / "forms-e14-prueba"
env_forms = tmp / "forms_env.json"
env_forms.write_text(json.dumps({
    "CAUCE_FORMS_DATA_DIR": str(ft / "estado"), "CAUCE_PROFILES_DIR": str(ft / "perfiles"),
    "CAUCE_FORMULARIOS_DIR": str(ft / "formularios"), "CAUCE_AUDIT_PATH": str(ft / "audit.jsonl"),
    "CAUCE_ALLOWED_HOSTS_FILE": str(ft / "allowed_hosts.json"), "PLAYWRIGHT_BROWSERS_PATH": a.navegadores,
    "CAUCE_HEADLESS": "1"}), "utf-8")
dominios = tmp / "dominios.json"
dominios.write_text(json.dumps(["selenium.dev"]), "utf-8")
privadas = [LAB / "datos", H / "cauce-lab-e13" / "datos", H / "cauce-lab-e12" / "datos", H / "cauce-lab-e11" / "datos",
            H / "Cauce-AI-Center", Path(r"C:\cauce-msi"), Path(r"C:\cauce-coincidencia")]
ENV = {"SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
       ps.VARIABLE: "1", ps.VARIABLE_PUERTO: str(a.puerto), ps.VARIABLE_ENV: str(env_forms),
       ps.VARIABLE_PROXY_PUERTO: str(a.proxy), ps.VARIABLE_PROXY_DOMINIOS: str(dominios),
       ps.VARIABLE_PROXY_REGISTRO: str(tmp / "proxy.jsonl"),
       ais.VARIABLE_RESULTADO: str(FIRMA / "aislamiento_firmado.json"), ais.VARIABLE_FIRMA: str(FIRMA / "firma_aislamiento.dpapi"),
       ais.VARIABLE_PYTHON: str(PY), ais.VARIABLE_FORMS: str(FORMS),
       al.VARIABLE_MODO: al.MODO_CUENTA, al.VARIABLE_CUENTA: CUENTA,
       al.VARIABLE_CLAVE: str(H / "cauce-lab-e13" / "datos" / "claves" / "conector.dpapi"),
       al.VARIABLE_TRABAJO: str(TRABAJO), al.VARIABLE_RED: "1.1.1.1:443", al.VARIABLE_API: a.api,
       al.VARIABLE_EXTRA: os.pathsep.join(str(p) for p in privadas if p.exists())}

if a.hijo:      # S10: este proceso hace de «Monitor»; abre el puesto y se queda esperando a que lo maten
    e = ps.arrancar(None, "prueba-e14", ENV, esperar_s=150)
    Path(a.hijo).write_text(json.dumps({"estado": e["estado"], "proxy": e["proxy"]["puerto"]}), "utf-8")
    time.sleep(600)
    sys.exit(0)

res: dict = {"equipo": os.environ.get("COMPUTERNAME"), "cuenta": CUENTA, "puerto_forms": a.puerto, "proxy": a.proxy,
             "ejecutado_en": datetime.now(timezone.utc).isoformat(timespec="seconds"), "pruebas": []}


def anotar(pid, titulo, ok, **det):
    res["pruebas"].append({"id": pid, "titulo": titulo, "ok": bool(ok), **det})
    print(f"[{'OK' if ok else 'FALLA'}] {pid} {titulo} {json.dumps(det, ensure_ascii=False)[:260]}", flush=True)


def abierto(puerto: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", puerto)) == 0


def pedir(url: str, cab: dict | None = None, prueba: list | None = None):
    try:
        req = urllib.request.Request(url, headers=cab or {})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as r:
            if prueba is not None:
                prueba.append(r.headers.get("X-Cauce-Prueba"))
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None
    except (OSError, ValueError) as e:
        return type(e).__name__, None


def connect(destino: str) -> int | str:
    try:
        with socket.create_connection(("127.0.0.1", a.proxy), timeout=5) as s:
            s.sendall(f"CONNECT {destino} HTTP/1.1\r\nHost: {destino}\r\n\r\n".encode())
            return int(s.recv(4096).split(b" ")[1])
    except OSError as e:
        return type(e).__name__


def vivos() -> int:
    return len(al.vivos_de_la_cuenta(CUENTA))


def esperar_detenido(env, t=200):
    fin = time.monotonic() + t
    while time.monotonic() < fin and ps.estado(env)["estado"] != ps.DETENIDO:
        time.sleep(0.3)
    return ps.estado(env)


try:
    # ---------------------------------------------------------------- S1–S5: camino normal
    t0 = time.monotonic()
    e = ps.arrancar(None, "prueba-e14", ENV, esperar_s=200)
    t_arranque = round(time.monotonic() - t0, 1)
    quien = ps.escucha_de_la_cuenta(a.puerto, CUENTA)
    anotar("S1", "puerta abierta: puesto ACTIVO y quien escucha en el puerto de Forms es la cuenta restringida",
           e["estado"] == ps.ACTIVO and quien is True, estado=e["estado"], puerta=(e.get("puerta") or "")[:160],
           escucha_la_cuenta=quien, procesos_de_la_cuenta=vivos(), arranque_s=t_arranque, fin=e.get("ultimo_fin"))
    import hashlib
    import hmac
    sin_cred, _ = pedir(f"http://127.0.0.1:{a.puerto}/api/perfiles-formulario")
    secreto, reto, prueba = ps.secreto_sesion() or "", "reto-" + os.urandom(12).hex(), []
    cab = {"X-Cauce-Monitor": secreto, "X-Cauce-Reto": reto}
    st, mod = pedir(f"http://127.0.0.1:{a.puerto}/api/modalidad", cab, prueba)
    st2, _ = pedir(f"http://127.0.0.1:{a.puerto}/api/perfiles-formulario", cab)
    demostrado = bool(secreto) and prueba and prueba[0] == hmac.new(secreto.encode(), reto.encode(), hashlib.sha256).hexdigest()
    texto_estado = json.dumps(ps.estado(ENV))
    anotar("S2", "Forms exige credencial (401 sin ella), responde a Monitor con el secreto de la sesión y demuestra tenerlo; "
           "modalidad no automática; el estado no lleva claves",
           sin_cred in (401, 403) and st == 200 and st2 == 200 and demostrado and (mod or {}).get("modalidad") != "automatica"
           and "CAUCE_PROXY_CLAVE" not in texto_estado and (not secreto or secreto not in texto_estado),
           sin_credencial=sin_cred, con_secreto=st, forms_demuestra_el_secreto=bool(demostrado),
           modalidad=(mod or {}).get("modalidad"), firma=ps.estado(ENV)["firma"])
    c1, c2 = connect("www.selenium.dev:443"), connect("example.org:443")
    anotar("S3", "el proxy exige credencial: 407 sin ella, también para un dominio autorizado", c1 == 407 and c2 == 407,
           autorizado_sin_credencial=c1, no_autorizado_sin_credencial=c2, dominios=ps.estado(ENV)["proxy"]["dominios"])
    try:
        ps.arrancar(None, "prueba-e14", ENV)
        dup = "ARRANCO_OTRO"
    except ps.Negado as n:
        dup = n.codigo
    anotar("S4", "no se abre un segundo puesto", dup == "YA_ACTIVO", codigo=dup)
    fin = ps.detener(60)
    time.sleep(1)
    uf = fin.get("ultimo_fin") or {}
    anotar("S5", "detener: 0 procesos de la cuenta, proxy cerrado, credencial revocada, puerto de Forms libre",
           fin["estado"] == ps.DETENIDO and vivos() == 0 and not abierto(a.proxy) and not abierto(a.puerto)
           and uf.get("credencial_revocada") is True and uf.get("procesos_restantes") == 0,
           fin=uf, procesos_de_la_cuenta=vivos(), proxy_abierto=abierto(a.proxy), forms_abierto=abierto(a.puerto))

    # ---------------------------------------------------------------- S6–S9: la puerta se cierra
    firmado = json.loads((FIRMA / "aislamiento_firmado.json").read_text("utf-8"))
    falso = tmp / "manipulado.json"
    falso.write_text(json.dumps(dict(firmado, firmado_por="otra persona")), "utf-8")
    env6 = dict(ENV, **{ais.VARIABLE_RESULTADO: str(falso)})
    ps.arrancar(None, "prueba-e14", env6, esperar_s=30)
    e6 = esperar_detenido(env6)
    anotar("S6", "evidencia manipulada: PUERTA_CERRADA y nada arranca",
           (e6.get("ultimo_fin") or {}).get("motivo") == "PUERTA_CERRADA" and "FIRMA_NO_VALIDA" in (e6.get("puerta") or "")
           and vivos() == 0 and not abierto(a.puerto) and not abierto(a.proxy), puerta=e6.get("puerta"), firma=ps.estado_firma(env6))
    otra = tmp / "otra_cuenta.dpapi"
    otra.write_bytes(al.proteger_clave("no-es-una-clave-real"))
    env7 = dict(ENV, **{al.VARIABLE_CUENTA: "cauce_otra_cuenta", al.VARIABLE_CLAVE: str(otra)})
    ps.arrancar(None, "prueba-e14", env7, esperar_s=30)
    e7 = esperar_detenido(env7)
    anotar("S7", "cuenta distinta de la firmada: PUERTA_CERRADA",
           (e7.get("ultimo_fin") or {}).get("motivo") == "PUERTA_CERRADA" and "cuenta" in (e7.get("puerta") or "")
           and not abierto(a.puerto), puerta=e7.get("puerta"))
    legible = TRABAJO / "prueba-e14-carpeta-legible"          # la cuenta puede leerla: simula un permiso ampliado
    legible.mkdir(exist_ok=True)
    (legible / "dato.txt").write_text("ficticio", "utf-8")
    env8 = dict(ENV, **{al.VARIABLE_EXTRA: ENV[al.VARIABLE_EXTRA] + os.pathsep + str(legible)})
    ps.arrancar(None, "prueba-e14", env8, esperar_s=120)
    e8 = esperar_detenido(env8)
    anotar("S8", "permisos ampliados (carpeta privada legible por la cuenta): la sonda lo ve y PUERTA_CERRADA",
           (e8.get("ultimo_fin") or {}).get("motivo") == "PUERTA_CERRADA" and "comprobación activa" in (e8.get("puerta") or "")
           and vivos() == 0 and not abierto(a.puerto), puerta=e8.get("puerta"))
    for f in (legible / "dato.txt",):
        f.unlink(missing_ok=True)
    legible.rmdir()
    clave = ais.leer_clave_firma(FIRMA / "firma_aislamiento.dpapi")
    hoy = ais.comprobar_resultado(firmado, clave)
    futuro = ais.comprobar_resultado(firmado, clave, datetime.now(timezone.utc) + timedelta(days=ais.VIGENCIA_DIAS + 1))
    del clave
    anotar("S9", "firma real: válida hoy y VENCIDA pasados los días de vigencia", hoy == [] and futuro == ["RESULTADO_VENCIDO"],
           hoy=hoy, tras_vigencia=futuro, estado_firma=ps.estado_firma(ENV))

    # ---------------------------------------------------------------- S10: Monitor muere de golpe
    marca = tmp / "hijo.json"
    args_hijo = [sys.executable, __file__, "--monitor", a.monitor, "--lab", a.lab, "--firma", str(FIRMA), "--forms", a.forms,
                 "--trabajo", a.trabajo, "--navegadores", a.navegadores, "--puerto", str(a.puerto), "--proxy", str(a.proxy),
                 "--api", a.api, "--hijo", str(marca)]
    hijo = subprocess.Popen(args_hijo, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    fin_t = time.monotonic() + 220
    while time.monotonic() < fin_t and not marca.exists():
        time.sleep(0.5)
    antes = {"marca": json.loads(marca.read_text("utf-8")) if marca.exists() else None, "procesos": vivos(),
             "forms": abierto(a.puerto), "proxy": abierto(a.proxy)}
    subprocess.run(["taskkill", "/F", "/PID", str(hijo.pid)], capture_output=True)      # sin árbol: solo «Monitor»
    fin_t = time.monotonic() + 30
    while time.monotonic() < fin_t and (vivos() or abierto(a.puerto) or abierto(a.proxy)):
        time.sleep(0.3)
    despues = {"procesos": vivos(), "forms": abierto(a.puerto), "proxy": abierto(a.proxy)}
    anotar("S10", "Monitor muere de golpe: Windows cierra el Job (0 procesos de la cuenta) y el proxy muere con él",
           (antes["marca"] or {}).get("estado") == ps.ACTIVO and antes["procesos"] > 0 and antes["forms"] and antes["proxy"]
           and despues == {"procesos": 0, "forms": False, "proxy": False}, antes=antes, despues=despues)
finally:
    if ps.ocupado():
        ps.detener(60)
    al.limpiar_huerfanos(CUENTA)

res["veredicto"] = "PASA" if res["pruebas"] and all(p["ok"] for p in res["pruebas"]) and len(res["pruebas"]) == 10 else "FALLA"
(SAL / "resultado_puesto_seguro_e14.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), "utf-8")
lineas = [f"# Puesto Forms aislado · {time.strftime('%Y-%m-%d %H:%M')} · veredicto {res['veredicto']}", "",
          "Prueba física en la MSI con la cuenta restringida y el resultado firmado reales. Sin datos ni envíos.", ""] + \
         [f"- {p['id']} {p['titulo']}: {'OK' if p['ok'] else 'FALLA'}" for p in res["pruebas"]]
(SAL / "resultado_puesto_seguro_e14.md").write_text("\n".join(lineas) + "\n", "utf-8")
print(res["veredicto"])
