"""E13 · Recorrido AUTOMÁTICO de la demostración completa en la MSI, con el navegador real (ventana visible) y capturas.

Requiere E13 abierta con la automática disponible (menú, opción D). Solo 127.0.0.1, portal PROPIO y expedientes FICTICIOS.
Pasos:
  A. Monitor: crear expedientes ficticios con consentimiento (API, como la captura del laboratorio).
  B. Forms: importar el perfil del portal propio desde la interfaz (archivo), guardar y APROBAR desde la interfaz.
  C. Monitor: abrir la ficha del expediente, elegir el perfil y pulsar «Preparar en Forms» (sin archivos JSON).
  D. Forms: ver el expediente en proceso y el relleno verificado; supervisada: escribir ENVIAR → confirmada con folio.
  E. Mismo expediente otra vez desde Monitor → Forms bloquea el envío (duplicado).
  F. Manual: Forms rellena y verifica, y NO envía (la API de envío responde 409).
  G. Automática: lote de 3 filas del CSV en el portal propio → 3 confirmadas; después un error 500 del portal → se detiene.
  H. Pérdida de foco REAL: clics de ratón del sistema dentro de la ventana de Chromium de Forms mientras escribe.
Uso: python recorrido_e13.py SALIDA
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from ctypes import wintypes
from pathlib import Path

M, F, P = "http://127.0.0.1:8600", "http://127.0.0.1:9365", "http://127.0.0.1:9370"
LAB = Path.home() / "cauce-lab-e13"
DEMO = Path.home() / "Cauce-AI-Center" / "cauce-lab-e13" / "demo"
CSV = Path.home() / "Cauce-AI-Center" / "cauce-lab-e13" / "ne-src" / "scripts" / "e13" / "expedientes_ficticios_demo.csv"
SAL = Path(sys.argv[1]); SAL.mkdir(parents=True, exist_ok=True)
pasos: list[dict] = []
SUF = time.strftime("%H%M")


def paso(nombre, ok, **det):
    pasos.append({"paso": nombre, "ok": bool(ok), **det})
    print(f"[{'OK' if ok else 'FALLA'}] {nombre} {json.dumps(det, ensure_ascii=False)[:260]}", flush=True)


def _sesion_forms():
    try:
        u = (LAB / "datos" / "forms" / "estado" / "interfaz_sesion.url").read_text("utf-8").strip()
        return u, u.split("#sesion=", 1)[1] if "#sesion=" in u else ""
    except OSError:
        return None, ""


FORMS_URL, SESION = _sesion_forms()


def http(m, url, body=None, tok=None, t=180):
    h = {"Content-Type": "application/json", **({"X-Cauce-Sesion": SESION} if SESION and url.startswith(F) else {})}
    if tok:
        h["Authorization"] = "Bearer " + tok
    req = urllib.request.Request(url, method=m, headers=h, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=t) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None


clave = json.loads((LAB / "estado.json").read_text("utf-8"))["monitor_admin"]
TOK = http("POST", M + "/api/auth/login", {"username": "admin", "password": clave})[1]["token"]


def crear_expediente(n: int) -> dict:
    import random
    rnd = random.Random(n)
    nombres = ["Alba", "Bruno", "Carmen", "Dario", "Elena", "Fausto", "Gilda", "Hector", "Irene", "Julian"]
    apellidos = ["Montes", "Quiroga", "Salinas", "Trevino", "Urbina", "Valdes", "Zamora", "Ibarra", "Lozano", "Nava"]
    nombre = f"{rnd.choice(nombres)} {rnd.choice(apellidos)} {rnd.choice(apellidos)}"
    tel = f"555{rnd.randrange(10**7):07d}"
    d = {"nombre": nombre, "fecha_nacimiento": f"19{rnd.randrange(60, 99)}-0{rnd.randrange(1, 9)}-1{rnd.randrange(0, 9)}", "telefono": tel,
         "telefono_confirmacion": tel, "correo": f"recorrido{n}@example.test",
         "correo_confirmacion": f"recorrido{n}@example.test", "region": "NORTE", "tipo_tramite": "alta",
         "operacion": "nueva", "id_registro_previo": f"EXP-{n}", "modo": "POR_DIA",
         "consentimiento": {"medio": "FIRMA_PAPEL", "aviso_privacidad": "AP-2026-01",
                            "evidencia_sha256": hashlib.sha256(f"formato ficticio {n}".encode()).hexdigest()}}
    st, r = http("POST", M + "/api/expedientes", d, TOK)
    assert st == 201, (st, r)
    return r


# ------------------------------------------------------------------ ventana de Chromium de Forms (ratón del sistema)
user32 = ctypes.windll.user32


def ventana_portal():
    """La ventana VISIBLE del Chromium del puesto con el portal (la más grande, por si hay otras con el mismo título)."""
    encontradas = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            b = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, b, n + 1)
            if "Trámite de laboratorio" in b.value:
                encontradas.append(hwnd)
        return True
    user32.EnumWindows(cb, 0)

    def area(h):
        r = wintypes.RECT()
        user32.GetWindowRect(h, ctypes.byref(r))
        return (r.right - r.left) * (r.bottom - r.top)
    return max(encontradas, key=area) if encontradas else None


def clic_en_ventana(hwnd, fx=0.85, fy=0.45):
    """Clic REAL del ratón del sistema en una zona vacía de la página del portal (fuera del formulario). Devuelve si el
    punto pertenecía de verdad a esa ventana (no a otra que la tape)."""
    user32.ShowWindow(hwnd, 9)                # SW_RESTORE
    # Windows solo deja pasar al frente una ventana si el proceso que lo pide acaba de recibir entrada: una pulsación
    # de Alt (sin efecto en la página) desbloquea SetForegroundWindow.
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.05)
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    x, y = int(r.left + (r.right - r.left) * fx), int(r.top + (r.bottom - r.top) * fy)
    raiz = user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(x, y)), 2)    # GA_ROOT
    user32.SetCursorPos(x, y)
    user32.mouse_event(0x0002, 0, 0, 0, 0)   # botón izquierdo abajo
    user32.mouse_event(0x0004, 0, 0, 0, 0)   # arriba
    return raiz == hwnd


from playwright.sync_api import sync_playwright  # noqa: E402

with sync_playwright() as pw:
    b = pw.chromium.launch(headless=False)
    ctx = b.new_context(viewport={"width": 1280, "height": 860}, device_scale_factor=1)
    mon, fo = ctx.new_page(), ctx.new_page()

    def foto(pg, nombre):
        pg.wait_for_timeout(600)
        pg.screenshot(path=str(SAL / nombre), full_page=True)

    def texto(pg, sel, cond, seg=120):
        t0 = time.time()
        while time.time() - t0 < seg:
            t = pg.locator(sel).inner_text()
            if cond(t):
                return t
            pg.wait_for_timeout(400)
        return pg.locator(sel).inner_text()

    # A ------------------------------------------------------------------------------------------------------------
    base = int(time.strftime("%H%M")) * 10 + 13000000
    exps = [crear_expediente(base + i) for i in range(1, 4)]
    paso("A Monitor: 3 expedientes ficticios con consentimiento", all(e["estado"] in ("LISTO", "NUEVO", "EN_VALIDACION") for e in exps),
         codigos=[e["codigo"] for e in exps], estados=[e["estado"] for e in exps])

    # B ------------------------------------------------------------------------------------------------------------
    fo.goto(FORMS_URL or (F + "/"))
    perfil = {"version": 1, "formulario_id": "frm_tramite_lab", "perfil": "tramite_lab",
              "nombre": "Trámite de laboratorio (portal propio E13)", "url": P + "/tramite",
              "campos_formulario": {"expediente": "tramite::expediente", "nombre": "tramite::nombre", "correo": "tramite::correo",
                                    "telefono": "tramite::telefono", "tipo": "tramite::tipo"},
              "campos_expediente": {"expediente": "id_registro_previo", "nombre": "nombre", "correo": "correo",
                                    "telefono": "telefono", "tipo": "tipo_tramite"},
              "equivalencias": {"tipo": {"campo_monitor": "tipo_tramite", "valores": {"alta": "alta", "renovacion": "cambio"}}},
              "_borrador": {"estado": "pendiente_revision"}}
    perfil["campos_expediente"]["correo"] = "nombre"          # error deliberado: debe corregirse antes de aprobar
    modificado = SAL / "perfil_tramite_lab.json"
    modificado.write_text(json.dumps(perfil, ensure_ascii=False, indent=1), "utf-8")
    fo.set_input_files("#perfil-archivo", str(modificado))
    fo.check("#perfil-reemplazar")
    fo.click("#btn-perfil-importar")
    fo.wait_for_selector("#perfil-detalle:not([hidden])", timeout=30000)
    est = texto(fo, "#perfil-estado", lambda t: bool(t.strip()), 20)
    paso("B1 Forms: perfil cambiado importado desde la interfaz: deja de estar aprobado", "aprobado" not in est.lower().replace("aprobado por", ""),
         estado=est[:120], nota="DEFECTO de Forms c3a1acd si falla: estado() no compara campos_expediente (enviado al hilo de Forms)")
    fo.select_option('#perfil-campos tr[data-logico="correo"] select.pf-ruta', "correo")
    fo.click("#btn-perfil-guardar")
    fo.wait_for_timeout(1500)
    rutas = {c["logico"]: c["ruta"] for c in http("GET", F + "/api/perfiles-formulario/tramite_lab")[1]["campos"]}
    paso("B1b Forms: correspondencia corregida desde la interfaz", rutas.get("correo") == "correo", rutas=rutas)
    fo.fill("#perfil-revisor", "rev_recorrido_e13")
    fo.fill("#perfil-confirmar", "tramite_lab")
    fo.click("#btn-perfil-aprobar")
    est = texto(fo, "#perfil-estado", lambda t: "aprobado" in t.lower() and "pendiente" not in t.lower(), 60)
    foto(fo, "B_forms_perfil_aprobado.png")
    lista = http("GET", F + "/api/perfiles-formulario")[1]
    paso("B2 Forms: perfil APROBADO desde la interfaz (sin terminal)",
         any(p["archivo"] == "tramite_lab" and p["estado"] == "aprobado" for p in lista), estado=est[:120])
    fo.select_option("#modalidad-sel", "supervisada")
    fo.wait_for_timeout(800)

    # C ------------------------------------------------------------------------------------------------------------
    mon.goto(M + "/")
    mon.fill("input[name=username]", "admin")
    mon.fill("input[name=password]", clave)
    mon.press("input[name=password]", "Enter")
    mon.wait_for_timeout(2500)

    def preparar_desde_monitor(e, foto_nombre=None):
        for intento in range(3):      # recién instalado, el primer arranque de Monitor puede tardar en aceptar la sesión
            mon.evaluate("(id) => showExpediente(id)", e["id"])
            try:
                mon.wait_for_selector("#btn-forms-preparar", timeout=20000)
                break
            except Exception:
                mon.goto(M + "/")
                mon.wait_for_timeout(1500)
                if mon.locator("input[name=password]").count():
                    mon.fill("input[name=username]", "admin")
                    mon.fill("input[name=password]", clave)
                    mon.press("input[name=password]", "Enter")
                    mon.wait_for_timeout(3000)
        mon.select_option("#forms-perfil", "tramite_lab")
        mon.click("#btn-forms-preparar")
        v = texto(mon, "#forms-resultado", lambda t: "verificado" in t or "No se preparó" in t or "⚠" in t or "diferencias" in t, 150)
        if foto_nombre:
            foto(mon, foto_nombre)
        return v

    v = preparar_desde_monitor(exps[0], "C_monitor_preparar_en_forms.png")
    paso("C Monitor: ficha → perfil → «Preparar en Forms»: rellenado y verificado", "rellenado y verificado" in v, veredicto=v[:200])

    # D ------------------------------------------------------------------------------------------------------------
    fo.bring_to_front()
    fo.goto(FORMS_URL or (F + "/"))
    t = texto(fo, "#trabajo", lambda t: exps[0]["codigo"] in t or f"EXP-{base + 1}" in t, 20)
    paso("D1 Forms muestra el expediente en proceso y la modalidad", f"EXP-{base + 1}" in t and "upervisada" in t, trabajo=t[:240])
    fo.fill("#frase", "ENVIAR")
    fo.click("#btn-enviar")
    env = texto(fo, "#envio-msg", lambda t: t.strip() and not t.startswith("Enviando"), 90)
    foto(fo, "D_forms_supervisada_confirmada.png")
    paso("D2 Supervisada: ENVIAR → confirmada con folio", "confirmada" in env.lower() and "LAB-" in env, envio=env[:200])
    st, c = http("POST", M + f"/api/expedientes/{exps[0]['id']}/forms-puesto/conciliar", tok=TOK)
    folio_forms = env.split("folio ")[1].split(".")[0].strip() if "folio " in env else None
    paso("D3 Monitor concilia: el folio de ESTE expediente queda en su historial",
         st == 200 and c.get("veredicto") == "RECIBIDO" and c.get("folio") == folio_forms, status=st,
         conciliacion=c if st == 200 else (c or {}).get("detail"))

    # E ------------------------------------------------------------------------------------------------------------
    s0 = http("GET", P + "/_lab/estadisticas")[1]
    v = preparar_desde_monitor(exps[0])
    st, r = http("POST", F + "/api/submit", {"phrase": "ENVIAR"})
    s1 = http("GET", P + "/_lab/estadisticas")[1]
    paso("E Repetir el mismo expediente: envío bloqueado, 0 POST nuevos", st == 409 and s1["peticiones_post"] == s0["peticiones_post"],
         status=st, post_nuevos=s1["peticiones_post"] - s0["peticiones_post"])

    # F ------------------------------------------------------------------------------------------------------------
    fo.bring_to_front()
    fo.select_option("#modalidad-sel", "manual")
    fo.wait_for_timeout(800)
    v = preparar_desde_monitor(exps[1])
    st, r = http("POST", F + "/api/submit", {"phrase": "ENVIAR"})
    fo.bring_to_front()
    fo.goto(FORMS_URL or (F + "/"))
    fo.wait_for_timeout(1500)
    foto(fo, "F_forms_manual.png")
    s2 = http("GET", P + "/_lab/estadisticas")[1]
    paso("F Manual: rellena y verifica, Forms no envía (409), 0 POST", "verificado" in v and st == 409 and s2["peticiones_post"] == s1["peticiones_post"],
         status=st, modo=(http("GET", F + "/api/modalidad")[1] or {}).get("modalidad"))

    # H (antes del lote, con la ventana del portal abierta) --------------------------------------------------------
    fo.select_option("#modalidad-sel", "supervisada")
    fo.wait_for_timeout(500)
    hwnd = ventana_portal()
    clics = []
    res = {}

    def preparar_en_hilo():
        res["r"] = http("POST", M + f"/api/expedientes/{exps[2]['id']}/forms-puesto/preparar", {"perfil": "tramite_lab"}, TOK)
    th = threading.Thread(target=preparar_en_hilo)
    th.start()
    t0 = time.time()
    while th.is_alive() and time.time() - t0 < 60:
        time.sleep(0.15)
        # Forms E13 abre un contexto (y una ventana) NUEVO por expediente: se busca la ventana en cada clic
        actual = ventana_portal()
        if time.time() - t0 > 0.8 and actual and len(clics) < 80:
            hwnd = actual
            clics.append(clic_en_ventana(actual))
    th.join(150)
    st, r = res.get("r", (None, None))
    r = r or {}
    det = r.get("detail") if isinstance(r.get("detail"), dict) else None
    campos = {c["campo"]: c["estado"] for c in r.get("campos") or []}
    silencioso = st == 200 and r.get("envio_permitido") and any(v not in ("ok", "ok_normalizado") for v in campos.values())
    paso("H Pérdida de foco REAL (clics del ratón del sistema en la ventana de Chromium mientras escribe): nunca un campo "
         "incompleto en silencio", bool(hwnd) and sum(clics) > 0 and not silencioso and (st == 200 or det is not None),
         ventana=bool(hwnd), clics=len(clics), clics_en_la_ventana=sum(clics), status=st, verificado=r.get("verificado"), envio_permitido=r.get("envio_permitido"),
         motivo=(r.get("motivo") or (det or {}).get("mensaje") or "")[:200], campos=campos)
    if st == 200 and r.get("envio_permitido"):
        st2, _ = http("POST", F + "/api/submit", {"phrase": "ENVIAR"})
        paso("H2 Tras recuperarse del foco, el envío supervisado confirma", st2 == 200, status=st2)

    # G ------------------------------------------------------------------------------------------------------------
    fo.bring_to_front()
    fo.goto(FORMS_URL or (F + "/"))
    fo.click("button.tab[data-tab=url]")
    fo.fill("#url-in", P + "/tramite")
    fo.check("#url-auth")
    fo.click("#btn-analizar")
    texto(fo, "#analisis-msg", lambda t: "detectados" in t or "rror" in t, 60)
    # CSV propio de esta vuelta (expedientes ficticios NUEVOS): los del CSV de la demo ya pueden constar como recibidos
    lote = SAL / "expedientes_lote.csv"
    filas = ["expediente;nombre;correo;telefono;tipo"]
    for i in range(1, 7):
        n = base + 100 + i
        filas.append(f"EXP-{n};Persona Lote {'ABCDEF'[i - 1]}lfa Ficticia;lote{n}@example.test;55 5{n % 1000:03d} {i:04d};alta")
    lote.write_text("\n".join(filas) + "\n", "utf-8")
    fo.set_input_files("#data-file", str(lote))
    texto(fo, "#datos-msg", lambda t: "fila" in t or "rror" in t, 30)
    fo.select_option("#modalidad-sel", "automatica")
    fo.wait_for_timeout(800)
    s3 = http("GET", P + "/_lab/estadisticas")[1]
    fo.fill("#auto-filas", "1-3")
    fo.fill("#auto-frase", "INICIAR AUTOMATICA")
    fo.click("#btn-auto")
    t0 = time.time()
    while time.time() - t0 < 180:
        a = http("GET", F + "/api/auto/estado")[1] or {}
        if not a.get("en_marcha", False) and t0 + 5 < time.time():
            break
        time.sleep(2)
    foto(fo, "G_forms_automatica_lote.png")
    s4 = http("GET", P + "/_lab/estadisticas")[1]
    paso("G1 Automática (solo portal propio): lote de 3 filas confirmado sin duplicados",
         s4["recibidos"] - s3["recibidos"] == 3 and s4["duplicados"] == 0, estado=json.dumps(a, ensure_ascii=False)[:300],
         recibidos=s4["recibidos"] - s3["recibidos"])
    http("POST", P + "/_lab/fallo", {"tipo": "error_500", "veces": 1})
    fo.fill("#auto-filas", "4-5")
    fo.fill("#auto-frase", "INICIAR AUTOMATICA")
    fo.click("#btn-auto")
    t0 = time.time()
    while time.time() - t0 < 120:
        a = http("GET", F + "/api/auto/estado")[1] or {}
        if not a.get("en_marcha", False) and t0 + 5 < time.time():
            break
        time.sleep(2)
    http("POST", P + "/_lab/limpiar_fallos", {})
    s5 = http("GET", P + "/_lab/estadisticas")[1]
    foto(fo, "G_forms_automatica_detenida.png")
    paso("G2 Automática: un error 500 del portal la DETIENE (no sigue con la fila siguiente, no reintenta)",
         s5["recibidos"] == s4["recibidos"] and s5["peticiones_post"] - s4["peticiones_post"] <= 1,
         estado=json.dumps(a, ensure_ascii=False)[:300], post_nuevos=s5["peticiones_post"] - s4["peticiones_post"])
    fo.select_option("#modalidad-sel", "supervisada")

    # Monitor: historial y pantalla Red ----------------------------------------------------------------------------
    mon.bring_to_front()
    mon.evaluate("(id) => showExpediente(id)", exps[0]["id"])
    mon.wait_for_timeout(2000)
    foto(mon, "I_monitor_historial_expediente.png")
    hist = http("GET", M + f"/api/expedientes/{exps[0]['id']}", tok=TOK)[1]
    paso("I Monitor guarda el evento FORMULARIO_PREPARADO sin valores", any(x["tipo"] == "FORMULARIO_PREPARADO" for x in hist["historial"]) and
         "Persona Ficticia" not in json.dumps([x["detalle"] for x in hist["historial"]], ensure_ascii=False))
    mon.goto(M + "/#red")
    mon.wait_for_timeout(3000)
    foto(mon, "J_monitor_red.png")
    b.close()

ok = all(p["ok"] for p in pasos)
(SAL / "recorrido_e13.json").write_text(json.dumps({"resultado": "PASA" if ok else "FALLA", "pasos": pasos}, ensure_ascii=False, indent=1), "utf-8")
print("RESULTADO:", "PASA" if ok else "FALLA", f"{sum(p['ok'] for p in pasos)}/{len(pasos)}")
