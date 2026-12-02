"""Cauce E14 · Recorrido de un formulario de VARIAS ETAPAS desde la interfaz, contra el portal propio (127.0.0.1).

Con E14 en marcha (Forms aislado). Solo pantallas, como una persona: el perfil del asistente de 3 etapas del portal
propio se importa y aprueba en Forms; en Monitor se abre la ficha de un expediente ficticio, se marca «varias etapas» y
se pulsa «Preparar en Forms»; en Forms se envía (supervisada, ENVIAR); en Monitor «Comprobar resultado»; y se intenta
repetir: el envío queda bloqueado. Capturas y resultado en SALIDA. Uso: python recorrido_etapas_e14.py SALIDA
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comun_e14 as K  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SAL = Path(sys.argv[1])
SAL.mkdir(parents=True, exist_ok=True)
URL = K.P + "/lab/14_asistente_etapas.html"
PERFIL = {"version": 1, "formulario_id": "frm_asistente_lab", "perfil": "asistente_lab",
          "nombre": "Asistente de 3 etapas (portal propio E14)", "url": URL,
          "campos_formulario": {"expediente": "asistente::expediente", "nombre": "asistente::nombre",
                                "correo": "asistente::correo", "telefono": "asistente::telefono", "tipo": "asistente::tipo",
                                "observaciones": "asistente::observaciones"},
          "campos_expediente": {"expediente": "id_registro_previo", "nombre": "nombre", "correo": "correo",
                                "telefono": "telefono", "tipo": "tipo_tramite", "observaciones": "@vacio"},
          "equivalencias": {"tipo": {"campo_monitor": "tipo_tramite", "valores": {"alta": "alta", "renovacion": "cambio"}}},
          "_borrador": {"estado": "pendiente_revision"}}
pasos: list[dict] = []


def paso(nombre, ok, **det):
    pasos.append({"paso": nombre, "ok": bool(ok), **det})
    print(f"[{'OK' if ok else 'FALLA'}] {nombre} {json.dumps(det, ensure_ascii=False)[:220]}", flush=True)


S = K.Sesion()
if not S.entrar() or S.puesto().get("estado") != "ACTIVO":
    print("E14 no está en marcha con el puesto aislado: panel → Iniciar Cauce.")
    sys.exit(2)
e = S.crear_expediente(int(time.strftime("%H%M%S")) * 10 + 3)
posts0 = S.posts_al_portal()

with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(viewport={"width": 1280, "height": 1000})
    mon, fo = ctx.new_page(), ctx.new_page()
    err: list[str] = []
    for pg in (mon, fo):
        pg.on("pageerror", lambda x: err.append(str(x)))

    def foto(pg, n):
        pg.wait_for_timeout(500)
        pg.screenshot(path=str(SAL / n), full_page=True)

    # 1. Forms: importar y aprobar el perfil desde su interfaz (la dirección con testigo la da Monitor)
    fo.goto(K.F + "/#sesion=" + S.forms)
    f = SAL / "perfil_asistente_lab.json"
    f.write_text(json.dumps(PERFIL, ensure_ascii=False, indent=1), "utf-8")
    fo.set_input_files("#perfil-archivo", str(f))
    fo.check("#perfil-reemplazar")
    fo.click("#btn-perfil-importar")
    fo.wait_for_selector("#perfil-detalle:not([hidden])", timeout=30000)
    fo.wait_for_function("() => !/^aprobado/i.test((document.querySelector('#perfil-estado')||{}).textContent||'')", timeout=30000)
    fo.fill("#perfil-revisor", "rev_recorrido_e14")
    fo.fill("#perfil-confirmar", "asistente_lab")
    fo.click("#btn-perfil-aprobar")
    for _ in range(40):
        est = [p for p in S.http("GET", K.F + "/api/perfiles-formulario")[1] if p.get("archivo") == "asistente_lab"]
        if est and est[0]["estado"] == "aprobado":
            break
        fo.wait_for_timeout(500)
    paso("1 Forms: perfil del asistente de 3 etapas aprobado desde la interfaz", est and est[0]["estado"] == "aprobado",
         estado=est[0]["estado"] if est else None)
    fo.select_option("#modalidad-sel", "supervisada")

    # 2. Monitor: ficha → perfil → «varias etapas» → Preparar
    mon.goto(K.M + "/")
    mon.fill("input[name=username]", "admin")
    mon.fill("input[name=password]", S.clave())
    mon.press("input[name=password]", "Enter")
    mon.wait_for_timeout(2500)
    mon.evaluate("(id) => showExpediente(id)", e["id"])
    mon.wait_for_selector("#btn-forms-preparar", timeout=30000)
    mon.select_option("#forms-perfil", "asistente_lab")
    mon.check("#forms-etapas")
    s_antes = S.portal().get("peticiones_post")
    mon.click("#btn-forms-preparar")
    mon.wait_for_function("() => { const x = document.querySelector('#forms-veredicto');"
                          " return x && !x.textContent.includes('abriendo'); }", timeout=180000)
    v = mon.inner_text("#forms-resultado")
    foto(mon, "1_monitor_ficha_varias_etapas_preparado.png")
    paso("2 Monitor: «varias etapas» → Forms recorre las 3 etapas, rellena y verifica sin enviar",
         "3 etapa(s) rellenado y verificado" in v and S.portal().get("peticiones_post") == s_antes, veredicto=v.splitlines()[0])

    # 3. Forms: envío supervisado (ENVIAR) desde su interfaz
    fo.bring_to_front()
    fo.goto(K.F + "/#sesion=" + S.forms)
    fo.wait_for_timeout(1500)
    fo.fill("#frase", "ENVIAR")
    fo.click("#btn-enviar")
    t0 = time.time()
    env = ""
    while time.time() - t0 < 90:
        env = fo.inner_text("#envio-msg")
        if env.strip() and not env.startswith("Enviando"):
            break
        fo.wait_for_timeout(400)
    foto(fo, "2_forms_envio_supervisado.png")
    paso("3 Forms: ENVIAR en la última etapa → confirmada con folio", "confirmada" in env.lower() and "LAB-" in env, envio=env[:160])

    # 4. Monitor: comprobar resultado
    mon.bring_to_front()
    mon.evaluate("(id) => showExpediente(id)", e["id"])
    mon.wait_for_selector("#btn-forms-conciliar", timeout=30000)
    mon.click("#btn-forms-conciliar")
    mon.wait_for_selector("#forms-conciliado", timeout=60000)
    c = mon.inner_text("#forms-conciliacion")
    foto(mon, "3_monitor_resultado_recibido.png")
    paso("4 Monitor: «Comprobar resultado en Forms» → recibido con folio", "Recibido" in c, conciliacion=c.splitlines()[0] if c else "")

    # 5. Repetir el mismo expediente: se rellena, pero el envío queda bloqueado
    mon.evaluate("(id) => showExpediente(id)", e["id"])
    mon.wait_for_selector("#btn-forms-preparar", timeout=30000)
    mon.select_option("#forms-perfil", "asistente_lab")
    mon.check("#forms-etapas")
    mon.click("#btn-forms-preparar")
    mon.wait_for_function("() => { const x = document.querySelector('#forms-veredicto');"
                          " return x && !x.textContent.includes('abriendo'); }", timeout=180000)
    st, r = S.enviar(30)
    paso("5 Repetir el mismo expediente: el envío queda bloqueado y el portal no recibe nada más",
         st in (403, 409) and S.veces_en_el_portal(e) == 1 and S.posts_al_portal() == posts0 + 1,
         enviar=st, en_el_portal=S.veces_en_el_portal(e))
    paso("Sin errores de JavaScript en Monitor ni en Forms", not err, errores=err[:3])
    b.close()

res = {"cuando": time.strftime("%Y-%m-%dT%H:%M:%S"), "tipo": "Recorrido por la INTERFAZ en este equipo (Forms aislado, "
       "portal propio, expediente ficticio)", "pasos": pasos, "veredicto": "PASA" if all(p["ok"] for p in pasos) else "FALLA"}
(SAL / "recorrido_etapas_e14.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), "utf-8")
print(res["veredicto"])
sys.exit(0 if res["veredicto"] == "PASA" else 1)
