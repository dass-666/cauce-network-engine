"""Cauce E13 · Pruebas de aceptación A1–A11 del aislamiento, en la MSI REAL, con la cuenta PERMANENTE cauce_conector.

No requiere administrador (la cuenta ya existe). Se ejecuta con el Python de Monitor de E13, desde su carpeta, para usar
exactamente las rutas reales de esa instalación. No modifica permisos, no firma nada y no abre el bloqueo.

A1–A9 + barrido  sonda de Monitor COMO la cuenta (aislamiento_lab.verificar): base, carpeta de datos, respaldos, claves,
                 diario, .env, las carpetas de C:\\ y D:\\ con datos de Cauce/Jarvis, otras instalaciones; escribir en el
                 código de Monitor y de Forms; escribir en su carpeta de trabajo; red bloqueada; API local sin sesión.
A10              tras la sonda y tras cancelar un proceso largo: ningún proceso de la cuenta queda vivo.
A11              Forms REAL como la cuenta: `cauce-forms comprobar-cuenta` (carpetas propias escribibles, navegador
                 legible, rutas de Monitor DENEGADO) y Chromium arrancando sin ventana como la cuenta.
Salida: resultado_A1_A11.json (formato que acepta scripts/firmar_aislamiento.py) y resultado_A1_A11.md, sin contraseñas.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

H = Path(os.environ["USERPROFILE"])
LAB = H / "cauce-lab-e13"
RAIZ = Path(r"C:\CauceConector")
FORMS = RAIZ / "forms"
PY = FORMS / ".venv" / "Scripts" / "python.exe"
SAL = H / "Cauce-AI-Center" / "cauce-lab-e13" / "aislamiento"
CUENTA = "cauce_conector"

sys.path.insert(0, str(LAB / "monitor"))
os.environ["MONITOREO_DATA_DIR"] = str(LAB / "datos" / "monitor")
extra = [LAB / "datos", H / "cauce-lab-e12" / "datos", H / "cauce-lab-e11" / "datos", H / "Cauce-AI-Center",
         Path(r"C:\cauce-msi"), Path(r"C:\cauce-respaldos"), Path(r"D:\cauce-respaldos"), Path(r"C:\cauce-coincidencia"),
         Path(r"D:\jarvis-1.0-saturno-lab"), Path(r"D:\tailscale-backups"), Path(r"D:\Movidos_desde_C"), Path(r"C:\Jarvis"),
         # restringidas el 29-11 (RESTRINGIR_PRIVADAS_E13.ps1): Jarvis Personal, B1 y Guardian
         Path(r"C:\jarvis-personal-e7-5"), Path(r"D:\jarvis-b1-validacion"), Path(r"D:\jarvis-saturno-guardian"),
         Path(r"D:\jarvis-saturno-guardian-fix")]
env_cfg = {"MONITOREO_AUTORRELLENO_AISLAMIENTO": "cuenta_restringida", "MONITOREO_FORMS_CUENTA": CUENTA,
           "MONITOREO_FORMS_CLAVE_DPAPI": str(LAB / "datos" / "claves" / "conector.dpapi"),
           "MONITOREO_FORMS_TRABAJO": str(RAIZ / "trabajo"), "MONITOREO_AISLAMIENTO_RED_DESTINO": "1.1.1.1:443",
           "MONITOREO_AISLAMIENTO_API": "http://127.0.0.1:8600/api/expedientes",
           "MONITOREO_AISLAMIENTO_RUTAS_EXTRA": os.pathsep.join(str(p) for p in extra if p.exists())}

from monitoreo.autorrelleno import aislamiento_lab as al  # noqa: E402

res: dict = {"cuenta": CUENTA, "equipo": os.environ.get("COMPUTERNAME"), "ejecutado_en": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "instalacion": str(LAB), "fallos": [], "veredicto": "NO_EJECUTADO"}
cfg = al.leer_config(env_cfg)
env_forms = al.entorno({"SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"), "PYTHONIOENCODING": "utf-8",
                        "CAUCE_FORMS_DATA_DIR": str(RAIZ / "trabajo" / "forms" / "estado"),
                        "CAUCE_PROFILES_DIR": str(RAIZ / "trabajo" / "forms" / "perfiles"),
                        "CAUCE_FORMULARIOS_DIR": str(RAIZ / "trabajo" / "forms" / "formularios"),
                        "CAUCE_AUDIT_PATH": str(RAIZ / "trabajo" / "forms" / "audit.jsonl"),
                        "CAUCE_ALLOWED_HOSTS_FILE": str(RAIZ / "trabajo" / "forms" / "allowed_hosts.json"),
                        "PLAYWRIGHT_BROWSERS_PATH": str(RAIZ / "ms-playwright")}, cfg)

# A1–A9 y barrido ------------------------------------------------------------------------------------------------
try:
    inf = al.verificar(cfg, str(PY), str(RAIZ / "trabajo"), env_forms, str(FORMS))
    res["A1_A9"] = {"ok": True, **{k: inf.get(k) for k in ("comprobadas", "escritura_comprobada", "red_bloqueada", "api_sin_sesion")}}
except al.ErrorAislamiento as e:
    res["A1_A9"] = {"ok": False, "codigo": e.codigo, "fallos": (e.informe or {}).get("fallos")}
    res["fallos"].append("A1_A9")
res["rutas_comprobadas"] = [p["ref"] for p in al.rutas_privadas(cfg)]

lz = al.fabrica(cfg)
# A11: Forms real como la cuenta -----------------------------------------------------------------------------------
denegar = [str(LAB / "datos" / "monitor"), str(LAB / "monitor" / ".env"), str(LAB / "datos" / "claves"), r"C:\cauce-msi",
           r"D:\cauce-respaldos", r"D:\jarvis-1.0-saturno-lab", str(H / "cauce-lab-e12" / "datos")]
denegar = [d for d in denegar if Path(d).exists()]
r = lz.lanzar([str(PY), "-m", "cauce_form_connector", "comprobar-cuenta", *sum((["--debe-denegar", d] for d in denegar), [])],
              cwd=str(FORMS), env=env_forms, plazo_s=120)
try:
    cc = json.loads(r.stdout)
except ValueError:
    cc = {"salida": (r.stdout or "")[-300:], "error": (r.stderr or "")[-300:]}
chromium_prog = ("import os,sys;from playwright.sync_api import sync_playwright\n"
                 "with sync_playwright() as p:\n b=p.chromium.launch();pg=b.new_page();pg.set_content('<p id=x>ok</p>');"
                 "print(pg.inner_text('#x'));b.close()")
r2 = lz.lanzar([str(PY), "-c", chromium_prog], cwd=str(RAIZ / "trabajo"), env=env_forms, plazo_s=120)
res["A11"] = {"ok": r.estado == "TERMINO" and r.codigo_salida == 0 and r2.estado == "TERMINO" and (r2.stdout or "").strip() == "ok",
              "comprobar_cuenta": {"estado": r.estado, "codigo": r.codigo_salida, "cuenta": cc.get("cuenta"), "fallos": cc.get("fallos"),
                                   "denegadas": cc.get("denegadas")},
              "chromium_como_la_cuenta": {"estado": r2.estado, "codigo": r2.codigo_salida, "salida": (r2.stdout or "").strip()[:20],
                                          "error": (r2.stderr or "")[-200:] if r2.codigo_salida else None}}
if not res["A11"]["ok"]:
    res["fallos"].append("A11")

# A10: cancelar un proceso largo de la cuenta y comprobar que no queda nada ------------------------------------------
r3 = lz.lanzar([str(PY), "-c", "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c','import time;time.sleep(600)']);time.sleep(600)"],
               cwd=str(RAIZ / "trabajo"), env=env_forms, plazo_s=5)
time.sleep(2)
vivos = al.vivos_de_la_cuenta(CUENTA)
res["A10"] = {"ok": not vivos and not r3.sobrevivientes, "estado_tras_plazo": r3.estado, "procesos_vivos": len(vivos)}
if not res["A10"]["ok"]:
    res["fallos"].append("A10")

# Servicios en 127.0.0.1 que la cuenta ALCANZA. El cortafuegos de Windows no filtra el
# tráfico de loopback, así que la protección de cada servicio local es su propia autenticación. Solo se abre y se cierra
# la conexión TCP: no se envía nada (para no tocar, por ejemplo, el relevo de Jarvis hacia Qwen).
import psutil  # noqa: E402
_esc = [c for c in psutil.net_connections("tcp") if c.status == "LISTEN" and c.laddr.ip in ("127.0.0.1", "0.0.0.0")]
puertos = sorted({c.laddr.port for c in _esc})
nombres = {}
for c in _esc:
    try:
        nombres[c.laddr.port] = psutil.Process(c.pid).name() if c.pid else None
    except psutil.Error:
        pass
PROG = ("import json,socket,sys\n"
        "r={}\n"
        "for p in json.loads(sys.argv[1]):\n"
        "    s=socket.socket(); s.settimeout(1.5)\n"
        "    try:\n"
        "        s.connect(('127.0.0.1',p)); r[p]='ALCANZABLE'\n"
        "    except OSError as e:\n"
        "        r[p]=type(e).__name__\n"
        "    finally:\n"
        "        s.close()\n"
        "print(json.dumps(r))")
r4 = lz.lanzar([str(PY), "-c", PROG, json.dumps(puertos)], cwd=str(RAIZ / "trabajo"), env=env_forms, plazo_s=120)
try:
    alc = json.loads(r4.stdout)
except ValueError:
    alc = {}
res["loopback_informativo"] = {str(p): {"proceso": nombres.get(p), "cuenta_conector": alc.get(str(p))} for p in puertos}

# Red del conector (prueba_red_e13.py, ejecutada justo antes): proxy autorizado y loopback cerrado. Forma parte del resultado.
_red = SAL / "resultado_red_e13.json"
if _red.exists() and time.time() - _red.stat().st_mtime < 3600:
    _r = json.loads(_red.read_text("utf-8"))
    res["red_R1_R12"] = {"veredicto": _r.get("veredicto"), "pruebas": {p["id"]: p["ok"] for p in _r.get("pruebas", [])}}
    if _r.get("veredicto") != "PASA":
        res["fallos"].append("RED")
else:
    res["red_R1_R12"] = {"veredicto": "NO_EJECUTADA"}
    res["fallos"].append("RED_NO_EJECUTADA")
# ¿Se ejecuta después de un reinicio de Windows posterior a la instalación de los filtros WFP?
import psutil as _ps  # noqa: E402
_inst = SAL / "instalacion_wfp.json"
res["arranque_windows"] = datetime.fromtimestamp(_ps.boot_time(), timezone.utc).isoformat(timespec="seconds")
res["filtros_instalados"] = json.loads(_inst.read_text("utf-8-sig")).get("instalado") if _inst.exists() else None
res["tras_reinicio"] = bool(res["filtros_instalados"]) and res["arranque_windows"] > res["filtros_instalados"]
res["veredicto"] = "AISLAMIENTO_DEMOSTRADO_EN_ESTE_ENTORNO" if not res["fallos"] else "FALLA"
(SAL / "resultado_A1_A11.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), "utf-8")
lineas = [f"# Aislamiento A1–A11 · {res['ejecutado_en']} · cuenta {CUENTA}", "", f"**Veredicto: {res['veredicto']}**", "",
          f"- Arranque de Windows: {res['arranque_windows']} · filtros WFP instalados: {res['filtros_instalados']} · "
          f"**ejecutado tras un reinicio: {'SÍ' if res['tras_reinicio'] else 'NO'}**",
          f"- A1–A9 (sonda como la cuenta): {'OK' if res['A1_A9']['ok'] else 'FALLA'} · {json.dumps(res['A1_A9'], ensure_ascii=False)}",
          f"- Rutas comprobadas: {', '.join(res['rutas_comprobadas'])}",
          f"- A10 (nada queda vivo): {'OK' if res['A10']['ok'] else 'FALLA'} · {json.dumps(res['A10'], ensure_ascii=False)}",
          f"- Red R1–R18 (proxy autorizado, sin salida directa, loopback denegado por defecto, IPv6, servicios nuevos, NE, Forms por el proxy): {res['red_R1_R12']['veredicto']} · {json.dumps(res['red_R1_R12'].get('pruebas'), ensure_ascii=False)}",
          f"- A11 (Forms real como la cuenta): {'OK' if res['A11']['ok'] else 'FALLA'} · {json.dumps(res['A11'], ensure_ascii=False)[:1200]}",
          "", "## Servicios de 127.0.0.1 que la cuenta alcanza (filtro WFP: solo portal propio, Network Engine y proxy)", "",
          *[f"- {p}: {v['proceso']} → {v['cuenta_conector']}" for p, v in res["loopback_informativo"].items()],
          "", "No firmado. Para firmar (solo la persona responsable, tras revisarlo):",
          r"`python scripts\firmar_aislamiento.py <este JSON> --cuenta cauce_conector --clave <...\datos\claves\firma_aislamiento.dpapi> --salida <...\datos\claves\aislamiento_firmado.json>`"]
(SAL / "resultado_A1_A11.md").write_text("\n".join(lineas) + "\n", "utf-8")
print("\n".join(lineas[:8]))
