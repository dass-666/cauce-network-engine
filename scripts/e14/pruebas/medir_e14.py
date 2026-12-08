"""Cauce E14 · Medición REAL de rendimiento en este equipo (laboratorio: portal propio, expedientes ficticios).

Con E14 en marcha (supervisada), N expedientes seguidos: alta en Monitor → «Preparar en Forms» (Forms abre el portal,
rellena y verifica) → ENVIAR → conciliación en Monitor. Cada segundo se muestrea la memoria y la CPU de los procesos de
los tres motores; los de Forms se desglosan por tipo (Python de Forms, controlador de Playwright, Chromium: navegador,
GPU, páginas, utilidades) para ver dónde está el consumo. Vale con Forms aislado (procesos de la cuenta restringida) o
sin aislar. Escribe medicion_e14.json y .md. Uso: python medir_e14.py SALIDA [N]
"""
from __future__ import annotations

import json
import random
import statistics
import sys
import threading
import time
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comun_e14 as K  # noqa: E402

SAL = Path(sys.argv[1])
SAL.mkdir(parents=True, exist_ok=True)
N = int(sys.argv[2]) if len(sys.argv) > 2 else 20
CUENTA = "cauce_conector"
S = K.Sesion()
print(f"Instalación: {K.LAB} · Monitor {K.M} · Forms {K.F} · portal propio {K.P}", flush=True)
if not S.entrar() or not S.asegurar_perfil():
    print("E14 no responde o no se pudo dejar el perfil aprobado.")
    sys.exit(2)
AISLADO = bool(S.puesto().get("exigido"))
LABS = str(K.LAB).lower()


def tipo_forms(p: psutil.Process, cmd: str) -> str:
    n = (p.info.get("name") or "").lower()
    if "chrom" in n or "headless_shell" in n:
        for marca, t in (("--type=renderer", "chromium_pagina"), ("--type=gpu-process", "chromium_gpu"),
                         ("--type=utility", "chromium_utilidad"), ("--type=crashpad", "chromium_otros")):
            if marca in cmd:
                return t
        return "chromium_navegador" if "--type=" not in cmd else "chromium_otros"
    if n.startswith("node") or "playwright" in cmd and "driver" in cmd:
        return "playwright_controlador"
    if "python" in n:
        return "forms_python"
    return "otros"


def procesos() -> dict[str, list[tuple[psutil.Process, str]]]:
    out = {"network_engine": [], "monitor": [], "forms": []}
    forms_raiz = []
    for p in psutil.process_iter(["cmdline", "name", "username"]):
        try:
            c = " ".join(p.info["cmdline"] or [])
        except TypeError:
            c = ""
        u = (p.info.get("username") or "").lower().split("\\")[-1]
        cl = c.lower()
        if AISLADO and u == CUENTA:
            out["forms"].append((p, tipo_forms(p, c)))
        # E31.1: la carpeta COMPLETA de esta instalación (una candidata también tiene «cauce-lab-e14» en su ruta) y el
        # puerto de SU Network Engine
        elif "-m cauce " in c and LABS.replace("\\", "/") in cl.replace("\\", "/") or \
                ("-m cauce" in c and str(K.PUERTOS["network_engine"]) in c):
            out["network_engine"].append((p, "python"))
        elif "-m monitoreo" in c and LABS.replace("\\", "/") in cl.replace("\\", "/"):
            out["monitor"].append((p, "python"))
        elif not AISLADO and "cauce_form_connector.web.app" in c and LABS.replace("\\", "/") in cl.replace("\\", "/"):
            forms_raiz.append(p)
    # En Windows el Python de un entorno virtual es un lanzador que arranca el intérprete real: los dos llevan la misma
    # línea de órdenes y uno es hijo del otro. Cada proceso se cuenta UNA vez (E13 lo contaba dos: su cifra de memoria
    # de Forms, ~1,4 GB, era aproximadamente el doble de la real).
    vistos: set[int] = set()
    for r in forms_raiz:
        try:
            for q in [r] + r.children(recursive=True):
                if q.pid in vistos:
                    continue
                vistos.add(q.pid)
                try:
                    q.info = {"name": q.name()}
                    out["forms"].append((q, tipo_forms(q, " ".join(q.cmdline()))))
                except psutil.Error:
                    pass
        except psutil.Error:
            pass
    for k in ("network_engine", "monitor"):
        unicos = {}
        for p, t in out[k]:
            unicos.setdefault(p.pid, (p, t))
        out[k] = list(unicos.values())
    return out


muestras: list[dict] = []
parar = threading.Event()


def muestrear():
    cache: dict[int, psutil.Process] = {}
    while not parar.is_set():
        m: dict = {"t": round(time.time(), 1)}
        for k, lista in procesos().items():
            rss, cpu, por_tipo = 0, 0.0, {}
            for p, t in lista:
                q = cache.setdefault(p.pid, p)
                try:
                    r = q.memory_info().rss
                    rss += r
                    por_tipo[t] = por_tipo.get(t, 0) + r
                    cpu += q.cpu_percent(None)
                except psutil.Error:
                    pass
            m[k] = {"rss_mb": round(rss / 2**20, 1), "cpu_pct": round(cpu / psutil.cpu_count(), 1), "procesos": len(lista),
                    "por_tipo_mb": {t: round(v / 2**20, 1) for t, v in sorted(por_tipo.items())}}
        muestras.append(m)
        parar.wait(1.0)


th = threading.Thread(target=muestrear, daemon=True)
th.start()
time.sleep(3)
reposo = dict(muestras[-1]) if muestras else {}
tiempos = {"alta_monitor_s": [], "preparar_s": [], "enviar_s": [], "conciliar_s": [], "total_expediente_s": []}
fallos = []
rnd = random.Random(int(time.time()))
base = int(time.strftime("%H%M%S")) * 100     # el campo «expediente» del portal propio admite 12 caracteres
for i in range(1, N + 1):
    t0 = time.time()
    try:
        e = S.crear_expediente(base + i, rnd)
    except RuntimeError as ex:
        fallos.append({"i": i, "paso": "alta", "motivo": str(ex)[:120]})
        continue
    t1 = time.time()
    st, r = S.preparar(e)
    t2 = time.time()
    if st != 200 or not (r or {}).get("envio_permitido"):
        fallos.append({"i": i, "paso": "preparar", "status": st, "verificado": (r or {}).get("verificado"), "faltan": (r or {}).get("faltan"),
                       "motivo": str((r or {}).get("motivo") or (r or {}).get("detail"))[:160]})
        continue
    st, s = S.enviar()
    t3 = time.time()
    if st != 200 or not (s or {}).get("confirmado_recepcion"):
        fallos.append({"i": i, "paso": "enviar", "status": st})
        continue
    st, c = S.conciliar(e)
    t4 = time.time()
    if st != 200 or (c or {}).get("veredicto") != "RECIBIDO":
        fallos.append({"i": i, "paso": "conciliar", "status": st, "veredicto": (c or {}).get("veredicto")})
    for k, v in (("alta_monitor_s", t1 - t0), ("preparar_s", t2 - t1), ("enviar_s", t3 - t2), ("conciliar_s", t4 - t3),
                 ("total_expediente_s", t4 - t0)):
        tiempos[k].append(round(v, 3))
    print(f"{i}/{N} total {t4 - t0:.2f} s (preparar {t2 - t1:.2f} · enviar {t3 - t2:.2f})", flush=True)
time.sleep(2)
parar.set()
th.join(3)
stats = S.portal()


def resumen(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return None
    o = sorted(xs)
    return {"n": len(xs), "media": round(statistics.mean(xs), 3), "mediana": round(statistics.median(xs), 3),
            "p95": o[max(0, int(round(0.95 * len(o))) - 1)], "max": max(xs), "min": min(xs)}


rec = {}
for k in ("network_engine", "monitor", "forms"):
    rss = [m[k]["rss_mb"] for m in muestras if m.get(k)]
    cpu = [m[k]["cpu_pct"] for m in muestras if m.get(k)]
    tercio = max(1, len(rss) // 3)
    tipos: dict = {}
    for m in muestras:
        for t, v in (m.get(k) or {}).get("por_tipo_mb", {}).items():
            tipos.setdefault(t, []).append(v)
    rec[k] = {"rss_mb_media": round(statistics.mean(rss), 1) if rss else None, "rss_mb_max": max(rss) if rss else None,
              "rss_mb_primer_tercio": round(statistics.mean(rss[:tercio]), 1) if rss else None,
              "rss_mb_ultimo_tercio": round(statistics.mean(rss[-tercio:]), 1) if rss else None,
              "cpu_pct_media": round(statistics.mean(cpu), 1) if cpu else None, "cpu_pct_max": max(cpu) if cpu else None,
              "procesos_max": max((m[k]["procesos"] for m in muestras if m.get(k)), default=0),
              "por_tipo_mb_media": {t: round(statistics.mean(v), 1) for t, v in sorted(tipos.items())},
              "por_tipo_mb_max": {t: max(v) for t, v in sorted(tipos.items())}}
out = {"tipo": "MEDICIÓN REAL en este equipo (laboratorio: portal propio, expedientes ficticios)", "cuando": time.strftime("%Y-%m-%dT%H:%M:%S"),
       "forms_aislado": AISLADO, "expedientes": N, "completados": len(tiempos["total_expediente_s"]), "fallos": fallos,
       "tiempos": {k: resumen(v) for k, v in tiempos.items()}, "recursos": rec, "muestras": len(muestras), "en_reposo": reposo,
       "portal": {k: stats.get(k) for k in ("recibidos", "duplicados", "peticiones_post")},
       "equipo": {"cpus": psutil.cpu_count(), "ram_gb": round(psutil.virtual_memory().total / 2**30, 1)}}
(SAL / "medicion_e14.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), "utf-8")
t = out["tiempos"]
lineas = [f"# Medición E14 · {out['cuando']} · Forms {'AISLADO' if AISLADO else 'sin aislar'}", "",
          f"{out['completados']} de {N} expedientes completos; {len(fallos)} fallos.", "",
          "| Paso | media (s) | mediana | p95 | máx |", "|---|---|---|---|---|"] + \
         [f"| {k} | {v['media']} | {v['mediana']} | {v['p95']} | {v['max']} |" for k, v in t.items() if v] + ["",
          "| Motor | RAM media (MB) | RAM máx | CPU media % | procesos |", "|---|---|---|---|---|"] + \
         [f"| {k} | {v['rss_mb_media']} | {v['rss_mb_max']} | {v['cpu_pct_media']} | {v['procesos_max']} |" for k, v in rec.items()] + ["",
          "Forms por tipo de proceso (MB, media): " + json.dumps(rec["forms"]["por_tipo_mb_media"], ensure_ascii=False)]
(SAL / "medicion_e14.md").write_text("\n".join(lineas) + "\n", "utf-8")
print(json.dumps({k: out[k] for k in ("forms_aislado", "completados", "fallos", "tiempos", "portal")}, ensure_ascii=False, indent=1))
print(json.dumps({k: {x: v[x] for x in ("rss_mb_media", "rss_mb_max", "cpu_pct_media", "procesos_max", "por_tipo_mb_media")} for k, v in rec.items()}, ensure_ascii=False, indent=1))
