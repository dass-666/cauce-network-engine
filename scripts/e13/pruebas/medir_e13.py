"""E13 · Mediciones REALES de rendimiento en la MSI (laboratorio, portal propio, expedientes ficticios).

Con E13 abierta (supervisada), N expedientes seguidos: alta en Monitor → «Preparar en Forms» desde Monitor (Forms abre
el portal, rellena y verifica) → ENVIAR (supervisada) → conciliación en Monitor. Además: tiempo de análisis de solo
lectura del portal propio. Mientras tanto se muestrean RAM y CPU de los procesos de los tres motores (Forms incluye
su Chromium) cada segundo. Escribe medicion.json y medicion.md. Uso: python medir_e13.py SALIDA [N]
"""
from __future__ import annotations

import hashlib
import json
import random
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import psutil

M, F, P = "http://127.0.0.1:8600", "http://127.0.0.1:9365", "http://127.0.0.1:9370"
LAB = Path.home() / "cauce-lab-e13"
SAL = Path(sys.argv[1]); SAL.mkdir(parents=True, exist_ok=True)
N = int(sys.argv[2]) if len(sys.argv) > 2 else 20


def _sesion_forms():
    try:
        u = (LAB / "datos" / "forms" / "estado" / "interfaz_sesion.url").read_text("utf-8").strip()
        return u, u.split("#sesion=", 1)[1] if "#sesion=" in u else ""
    except OSError:
        return None, ""


FORMS_URL, SESION = _sesion_forms()


def http(m, url, body=None, tok=None, t=180):
    h = {"Content-Type": "application/json", **({"X-Cauce-Sesion": SESION} if SESION and url.startswith(F) else {}), **({"Authorization": "Bearer " + tok} if tok else {})}
    req = urllib.request.Request(url, method=m, headers=h, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=t) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


clave = json.loads((LAB / "estado.json").read_text("utf-8"))["monitor_admin"]
TOK = http("POST", M + "/api/auth/login", {"username": "admin", "password": clave})[1]["token"]


def motores() -> dict[str, list[psutil.Process]]:
    """Procesos de cada motor por su línea de órdenes (y los hijos de Forms: Chromium)."""
    out = {"network_engine": [], "monitor": [], "forms": []}
    for p in psutil.process_iter(["cmdline"]):
        c = " ".join(p.info["cmdline"] or [])
        if "cauce-lab-e13" not in c and "9380" not in c:
            continue
        if "-m cauce " in c and "9380" in c:
            out["network_engine"].append(p)
        elif "-m monitoreo" in c and "cauce-lab-e13" in c:
            out["monitor"].append(p)
        elif "cauce_form_connector.web.app" in c and "9365" in c:
            out["forms"].append(p)
            try:
                out["forms"] += p.children(recursive=True)
            except psutil.Error:
                pass
    return out


muestras: list[dict] = []
parar = threading.Event()


def muestrear():
    cache: dict[int, psutil.Process] = {}
    while not parar.is_set():
        m = {"t": round(time.time(), 1)}
        for k, procs in motores().items():
            rss, cpu = 0, 0.0
            for p in procs:
                q = cache.setdefault(p.pid, p)          # el mismo objeto entre muestras: cpu_percent mide el intervalo
                try:
                    rss += q.memory_info().rss
                    cpu += q.cpu_percent(None)
                except psutil.Error:
                    pass
            m[k] = {"rss_mb": round(rss / 2**20, 1), "cpu_pct": round(cpu / psutil.cpu_count(), 1), "procesos": len(procs)}
        muestras.append(m)
        parar.wait(1.0)


th = threading.Thread(target=muestrear, daemon=True)
th.start()
time.sleep(3)
tiempos = {"alta_monitor_s": [], "preparar_s": [], "enviar_s": [], "conciliar_s": [], "total_expediente_s": []}
fallos = []
st, perf = http("GET", F + "/api/perfiles-formulario")
if not any(p["archivo"] == "tramite_lab" and p["estado"] == "aprobado" for p in perf or []):
    print("Falta el perfil «tramite_lab» aprobado en E13 (lo deja el recorrido): no se mide.")
    sys.exit(2)
rnd = random.Random(int(time.time()))
nombres = ["Alba", "Bruno", "Carmen", "Dario", "Elena", "Fausto", "Gilda", "Hector", "Irene", "Julian", "Karla", "Leon"]
apellidos = ["Montes", "Quiroga", "Salinas", "Trevino", "Urbina", "Valdes", "Zamora", "Ibarra", "Lozano", "Nava", "Ochoa"]
base = int(time.strftime("%d%H%M")) * 100
for i in range(1, N + 1):
    t0 = time.time()
    n = base + i
    tel = f"555{rnd.randrange(10**7):07d}"
    d = {"nombre": f"{rnd.choice(nombres)} {rnd.choice(apellidos)} {rnd.choice(apellidos)}",
         "fecha_nacimiento": f"19{rnd.randrange(60, 99)}-0{rnd.randrange(1, 9)}-1{rnd.randrange(0, 9)}",
         "telefono": tel, "telefono_confirmacion": tel, "correo": f"medida{n}@example.test", "correo_confirmacion": f"medida{n}@example.test",
         "region": "NORTE", "tipo_tramite": "alta", "operacion": "nueva", "id_registro_previo": f"EXP-{n}", "modo": "POR_DIA",
         "consentimiento": {"medio": "FIRMA_PAPEL", "aviso_privacidad": "AP-2026-01",
                            "evidencia_sha256": hashlib.sha256(f"medida {n}".encode()).hexdigest()}}
    st, e = http("POST", M + "/api/expedientes", d, TOK); t1 = time.time()
    if st != 201:
        fallos.append({"i": i, "paso": "alta", "status": st}); continue
    st, r = http("POST", M + f"/api/expedientes/{e['id']}/forms-puesto/preparar", {"perfil": "tramite_lab"}, TOK); t2 = time.time()
    if st != 200 or not r.get("envio_permitido"):
        fallos.append({"i": i, "paso": "preparar", "status": st, "motivo": (r or {}).get("motivo") or (r or {}).get("detail")}); continue
    st, s = http("POST", F + "/api/submit", {"phrase": "ENVIAR"}); t3 = time.time()
    if st != 200 or not (s or {}).get("confirmado_recepcion"):
        fallos.append({"i": i, "paso": "enviar", "status": st}); continue
    st, c = http("POST", M + f"/api/expedientes/{e['id']}/forms-puesto/conciliar", tok=TOK); t4 = time.time()
    if st != 200 or c.get("veredicto") != "RECIBIDO":
        fallos.append({"i": i, "paso": "conciliar", "status": st, "veredicto": (c or {}).get("veredicto")})
    for k, v in (("alta_monitor_s", t1 - t0), ("preparar_s", t2 - t1), ("enviar_s", t3 - t2), ("conciliar_s", t4 - t3),
                 ("total_expediente_s", t4 - t0)):
        tiempos[k].append(round(v, 3))
    print(f"{i}/{N} total {t4 - t0:.2f} s", flush=True)

# análisis de solo lectura del portal propio (3 veces)
py_f = LAB / "forms" / ".venv" / "Scripts" / "python.exe"
analisis = []
for k in range(3):
    t0 = time.time()
    r = subprocess.run([sys.executable, str(Path.home() / "Cauce-AI-Center" / "cauce-lab-e13" / "ne-src" / "scripts" / "e13" / "e13.py"),
                        "analizar", "1", "--no-abrir"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    analisis.append(round(time.time() - t0, 2) if r.returncode == 0 else None)
time.sleep(2)
parar.set(); th.join(3)
stats = http("GET", P + "/_lab/estadisticas")[1]


def resumen(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return None
    xs2 = sorted(xs)
    return {"n": len(xs), "media": round(statistics.mean(xs), 3), "mediana": round(statistics.median(xs), 3),
            "p95": xs2[max(0, int(round(0.95 * len(xs2))) - 1)], "max": max(xs), "min": min(xs)}


rec = {}
for k in ("network_engine", "monitor", "forms"):
    rss = [m[k]["rss_mb"] for m in muestras if m.get(k)]
    cpu = [m[k]["cpu_pct"] for m in muestras if m.get(k)]
    tercio = max(1, len(rss) // 3)
    rec[k] = {"rss_mb_media": round(statistics.mean(rss), 1) if rss else None, "rss_mb_max": max(rss) if rss else None,
              "rss_mb_primer_tercio": round(statistics.mean(rss[:tercio]), 1) if rss else None,
              "rss_mb_ultimo_tercio": round(statistics.mean(rss[-tercio:]), 1) if rss else None,
              "cpu_pct_media": round(statistics.mean(cpu), 1) if cpu else None, "cpu_pct_max": max(cpu) if cpu else None}
out = {"tipo": "MEDICIÓN REAL en la MSI (laboratorio: portal propio, expedientes ficticios)", "expedientes": N,
       "fallos": fallos, "tiempos": {k: resumen(v) for k, v in tiempos.items()}, "analisis_solo_lectura_s": resumen(analisis),
       "recursos": rec, "muestras": len(muestras), "portal": {k: stats.get(k) for k in ("recibidos", "duplicados", "peticiones_post")},
       "equipo": {"cpus": psutil.cpu_count(), "ram_gb": round(psutil.virtual_memory().total / 2**30, 1)}}
(SAL / "medicion.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), "utf-8")
print(json.dumps({k: out[k] for k in ("expedientes", "fallos", "tiempos", "analisis_solo_lectura_s", "recursos", "portal")}, ensure_ascii=False, indent=1))
