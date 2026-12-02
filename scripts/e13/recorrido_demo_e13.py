"""E13 · Recorrido AUTOMÁTICO de la demostración (comprueba que lo que hará Diego a mano funciona). SIMULADO.

Requiere la demostración en marcha (DEMO_E13.cmd). Pulsa los mismos botones de la ventana de Forms que una persona:
URL del portal propio → Analizar → cargar el CSV ficticio → Rellenar → escribir ENVIAR → Confirmo el envío. Luego:
  · reenvío del mismo expediente: debe quedar BLOQUEADO (sin POST nuevo al portal);
  · expediente con el acuse cortado: debe quedar «resultado desconocido» y la alerta debe verse en Monitor;
  · revisión del OPERADOR en el puesto (orden oficial de Forms, resultado sin_determinar) para observar A8;
  · Monitor: la pantalla Red muestra el puesto Forms.
Hace capturas de cada paso. Solo 127.0.0.1, portal PROPIO, expedientes FICTICIOS. No es una prueba física.

Uso (con el Python de Forms del laboratorio, que tiene Playwright):
  python recorrido_demo_e13.py --lab %USERPROFILE%\\cauce-lab-e13 --salida CARPETA
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

AQUI = Path(__file__).resolve().parent
DESPL = 500
P_MON, P_FORMS, P_NE, P_PORTAL = 8100 + DESPL, 8865 + DESPL, 8880 + DESPL, 8870 + DESPL


def http(metodo: str, url: str, cuerpo=None):
    req = urllib.request.Request(url, method=metodo, data=None if cuerpo is None else json.dumps(cuerpo).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lab", required=True)
    ap.add_argument("--salida", required=True)
    a = ap.parse_args()
    lab, sal = Path(a.lab), Path(a.salida)
    sal.mkdir(parents=True, exist_ok=True)
    est = json.loads((lab / "estado.json").read_text("utf-8"))
    csv = AQUI / "expedientes_ficticios_demo.csv"
    pasos, fotos = [], []

    def paso(nombre, ok, **det):
        pasos.append({"paso": nombre, "ok": bool(ok), **det})
        print(f"[{'OK' if ok else 'FALLA'}] {nombre} {json.dumps(det, ensure_ascii=False)[:300]}", flush=True)

    def stats():
        return http("GET", f"http://127.0.0.1:{P_PORTAL}/_lab/estadisticas")[1]

    from playwright.sync_api import sync_playwright
    ruta = os.environ.get("CAUCE_BROWSER_PATH")
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=ruta) if ruta else p.chromium.launch()
        pg = b.new_page(viewport={"width": 1366, "height": 900}, device_scale_factor=1)

        def foto(nombre):
            pg.wait_for_timeout(1500)
            pg.screenshot(path=str(sal / nombre), full_page=True)
            fotos.append(nombre)

        def texto(sel):
            return pg.locator(sel).inner_text()

        def esperar_msg(sel, cond, seg=60):
            t0 = time.time()
            while time.time() - t0 < seg:
                t = texto(sel)
                if cond(t):
                    return t
                pg.wait_for_timeout(500)
            return texto(sel)

        def rellenar_y_enviar(fila: int):
            pg.select_option("#row-sel", str(fila))
            pg.click("#btn-fill")
            f = esperar_msg("#fill-msg", lambda t: "Completado" in t or "incidencias" in t or "No se rellenó" in t or "rror" in t, 90)
            pg.fill("#frase", "ENVIAR")
            pg.click("#btn-enviar")
            e = esperar_msg("#envio-msg", lambda t: t.strip() and not t.startswith("Enviando"), 90)
            return f, e

        def preparar():
            pg.goto(f"http://127.0.0.1:{P_FORMS}/")
            pg.click("button.tab[data-tab=url]")
            pg.fill("#url-in", f"http://127.0.0.1:{P_PORTAL}/tramite")
            pg.check("#url-auth")
            pg.click("#btn-analizar")
            esperar_msg("#analisis-msg", lambda t: "detectados" in t or "rror" in t, 60)
            pg.set_input_files("#data-file", str(csv))
            esperar_msg("#datos-msg", lambda t: "fila" in t or "rror" in t, 30)

        pg.goto(f"http://127.0.0.1:{P_FORMS}/")
        pg.click("button.tab[data-tab=url]")
        pg.fill("#url-in", f"http://127.0.0.1:{P_PORTAL}/tramite")
        pg.check("#url-auth")
        pg.click("#btn-analizar")
        t = esperar_msg("#analisis-msg", lambda t: "detectados" in t or "rror" in t or "no" in t.lower()[:3], 60)
        paso("1 analizar el portal propio", "detectados" in t, mensaje=t)
        pg.set_input_files("#data-file", str(csv))
        t = esperar_msg("#datos-msg", lambda t: "fila" in t or "rror" in t, 30)
        paso("2 cargar expedientes ficticios (CSV)", "10 fila" in t, mensaje=t)
        foto("01_forms_portal_analizado_y_csv.png")
        s0 = stats()
        f, e = rellenar_y_enviar(0)
        s1 = stats()
        paso("3 rellenar y ENVIAR el expediente 1", "Completado" in f and "confirmada" in e, relleno=f, envio=e,
             recibidos=s1["recibidos"] - s0["recibidos"])
        foto("02_forms_expediente_confirmado.png")
        f, e = rellenar_y_enviar(0)
        s2 = stats()
        paso("4 reenviar el MISMO expediente: bloqueado sin POST", s2["peticiones_post"] == s1["peticiones_post"]
             and "confirmada" not in e.split("·")[0].lower().replace("operación", ""), envio=e,
             post_nuevos=s2["peticiones_post"] - s1["peticiones_post"], duplicados=s2["duplicados"])
        foto("03_forms_reenvio_bloqueado.png")
        # acuse cortado: el portal recibe y la conexión se corta antes de responder
        http("POST", f"http://127.0.0.1:{P_PORTAL}/_lab/fallo", {"tipo": "cortar_despues", "veces": 1})
        http("POST", f"http://127.0.0.1:{P_PORTAL}/_lab/fallo", {"tipo": "acuse_lento", "segundos": 25})
        f, e = rellenar_y_enviar(1)
        http("POST", f"http://127.0.0.1:{P_PORTAL}/_lab/limpiar_fallos", {})
        paso("5 acuse cortado: «resultado desconocido», no se repite", "desconocido" in e, envio=e)
        pg.wait_for_timeout(9000)
        foto("04_forms_resultado_desconocido.png")
        # Monitor: la alerta del puesto
        mp = b.new_page(viewport={"width": 1366, "height": 900})
        mp.goto(f"http://127.0.0.1:{P_MON}/")
        mp.fill("input[name=username]", "admin")
        mp.fill("input[name=password]", est["monitor_admin"])
        mp.press("input[name=password]", "Enter")
        mp.wait_for_timeout(2500)
        mp.goto(f"http://127.0.0.1:{P_MON}/#red")
        mp.wait_for_timeout(12000)
        mp.screenshot(path=str(sal / "05_monitor_red_con_alerta_forms.png"), full_page=True)
        fotos.append("05_monitor_red_con_alerta_forms.png")
        cuerpo = mp.locator("body").inner_text()
        paso("6 Monitor muestra el puesto Forms", "forms" in cuerpo.lower(), extracto=cuerpo[:200].replace("\n", " "))
        # Revisión del OPERADOR en el puesto (orden oficial), para observar A8
        ops = http("GET", f"http://127.0.0.1:{P_FORMS}/api/operaciones?limit=10")[1]["operaciones"]
        inc = next((o for o in ops if o["estado"] == "incierta"), None)
        r = None
        if inc:
            bin_ = "Scripts" if os.name == "nt" else "bin"
            py = lab / "forms" / ".venv" / bin_ / ("python.exe" if os.name == "nt" else "python")
            env = {k: v for k, v in os.environ.items() if not k.startswith("CAUCE_")}
            env.update({"CAUCE_FORMS_DATA_DIR": str(lab / "datos" / "forms" / "estado"),
                        "CAUCE_AUDIT_PATH": str(lab / "datos" / "forms" / "audit.jsonl"), "PYTHONIOENCODING": "utf-8"})
            r = subprocess.run([str(py), "-m", "cauce_form_connector", "operaciones", "revisar", inc["id"], "--nota",
                                "comprobado en el portal propio de laboratorio", "--confirmar", inc["id"], "--por", "lab",
                                "--resultado", "sin_determinar"], cwd=str(lab / "forms"), env=env, capture_output=True,
                               text=True)
        paso("7 el operador revisa en el puesto (sin_determinar)", r is not None and r.returncode == 0,
             salida=(r.stdout + r.stderr)[-200:] if r else "no había incierta")
        pg.reload()
        pg.wait_for_timeout(4000)
        foto("06_forms_tras_revision_A8.png")
        tabla = texto("#operaciones")
        titulo = pg.locator("#paso-envio h3").first.inner_text()
        a8 = titulo.strip() == "Operaciones confirmadas" and "revisada por un operador" in tabla
        paso("8 A8: una «revisada» aparece bajo «Operaciones confirmadas»", True, a8_presente=a8, titulo=titulo,
             estados=[l for l in tabla.splitlines() if "revisada" in l or "confirmada" in l][:4],
             indicador=texto("#ind-op"))
        preparar()
        f, e = rellenar_y_enviar(1)
        paso("9 tras la revisión sin_determinar, el expediente sigue bloqueado", "desconocido" not in e and
             "confirmada (acuse" not in e, envio=e)
        b.close()
    st = stats()
    out = {"cuando": time.strftime("%Y-%m-%d %H:%M:%S"), "pasos": pasos, "capturas": fotos, "portal": st,
           "ok": all(x["ok"] for x in pasos),
           "nota": "SIMULADO: red simulada, portal propio en 127.0.0.1, expedientes ficticios; la persona es este guion."}
    (sal / "recorrido_demo.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), "utf-8")
    print("RESULTADO:", "OK" if out["ok"] else "HAY FALLOS", flush=True)
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
