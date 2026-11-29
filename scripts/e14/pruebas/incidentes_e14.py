"""Cauce E14 · Recuperación ante incidentes: fallos DIRIGIDOS en distintos puntos del flujo, sobre la instalación E14.

Laboratorio: portal PROPIO en 127.0.0.1, expedientes FICTICIOS, red simulada. Requiere E14 en marcha (panel → Iniciar).
Cada incidente es un fallo provocado de verdad (procesos terminados en seco, respuestas cortadas por el portal); lo que
NO es real es la causa: no se apaga Windows ni se corta la corriente (I6 termina de golpe todos los procesos, que es lo
más parecido que se puede provocar sin tocar el equipo; un corte eléctrico real puede además perder escrituras en caché).

  I1  Forms se cierra ANTES de enviar            I2  Forms se cierra DURANTE el envío
  I3  el portal recibe y la respuesta no llega   I3b la petición no llega al portal (corte antes de registrar)
  I4  Monitor muere durante la conciliación      I5  el proxy de salida deja de responder (puesto cerrado)
  I6  todos los procesos mueren de golpe a mitad de un envío (lo más parecido a un apagón)

Reglas que se comprueban en TODOS: una operación incierta nunca se convierte sola en una operación nueva (el portal no
recibe más peticiones de las que una persona ordenó); ningún expediente consta dos veces en el portal; el historial se
conserva (Monitor y Forms siguen sabiendo qué pasó) y en él no hay datos personales (aquí, los ficticios).
Uso: python incidentes_e14.py --salida CARPETA [--solo I1,I3]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comun_e14 as K  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--salida", required=True)
ap.add_argument("--solo", default="")
a = ap.parse_args()
SAL = Path(a.salida)
SAL.mkdir(parents=True, exist_ok=True)
SOLO = {x.strip().upper() for x in a.solo.split(",") if x.strip()}
S = K.Sesion()
res: dict = {"formato": "cauce.incidentes.v1", "cuando": time.strftime("%Y-%m-%dT%H:%M:%S"), "equipo": os.environ.get("COMPUTERNAME"),
             "tipo_de_evidencia": "Incidentes PROVOCADOS sobre la instalación E14 real de este equipo (laboratorio, portal propio, "
                                  "datos ficticios). No incluye un apagado real de Windows.", "incidentes": []}
BASE = int(time.strftime("%d%H%M")) * 100
ficticios: list[dict] = []


def anotar(iid: str, titulo: str, comprobaciones: list[tuple[str, bool, object]], **det) -> None:
    ok = all(c[1] for c in comprobaciones)
    res["incidentes"].append({"id": iid, "titulo": titulo, "ok": ok, **det,
                              "comprobaciones": [{"que": q, "ok": bool(o), "visto": v} for q, o, v in comprobaciones]})
    print(f"[{'OK' if ok else 'FALLA'}] {iid} {titulo}", flush=True)
    for q, o, v in comprobaciones:
        print(f"      [{'ok' if o else 'NO'}] {q} · {json.dumps(v, ensure_ascii=False)[:200]}", flush=True)


def quiere(iid: str) -> bool:
    return not SOLO or iid.upper() in SOLO


def nuevo(i: int) -> dict:
    e = S.crear_expediente(BASE + i)
    ficticios.append(e["_ficticio"])
    return e


def estados(e: dict) -> list[str]:
    return [str(o.get("estado")) for o in S.operaciones(e)]


def aislado() -> bool:
    return bool(S.puesto().get("exigido"))


def reabrir_forms() -> bool:
    """Cierra Forms en seco y lo vuelve a abrir. Con el puesto aislado lo hace Monitor (termina el Job: para Forms es
    un cierre brusco, sin aviso). Sin aislar, se mata su proceso y se reinicia el laboratorio."""
    if aislado():
        S.cerrar_puesto()
        return S.abrir_puesto()
    K.matar(K.pids_lab().get("forms", 0))
    K.e14("detener")
    rc, _ = K.e14("iniciar", "--no-abrir")
    return rc == 0 and S.entrar()


def reiniciar_todo() -> bool:
    K.e14("detener")
    rc, sal = K.e14("iniciar", "--no-abrir")
    if rc != 0:
        print(sal[-600:])
        return False
    return S.entrar() and S.asegurar_perfil()


def preparar_listo(e: dict) -> tuple[bool, object]:
    st, r = S.preparar(e)
    return st == 200 and bool((r or {}).get("envio_permitido")), (st, (r or {}).get("motivo") or (r or {}).get("detail"))


# ------------------------------------------------------------------------------------------- arranque
if not S.entrar():
    print("E14 no responde: ábrela (panel → Iniciar Cauce) y repite.")
    sys.exit(2)
if not S.asegurar_perfil():
    print("No se pudo dejar aprobado el perfil del portal propio en Forms.")
    sys.exit(2)
res["aislado"] = aislado()
res["puesto"] = {k: S.puesto().get(k) for k in ("estado", "cuenta", "puerta")}

# ------------------------------------------------------------------------------------------- I1
if quiere("I1"):
    e = nuevo(1)
    p0 = S.posts_al_portal()
    listo, det = preparar_listo(e)
    reab = reabrir_forms()                                   # Forms se cierra con el formulario relleno y SIN enviar
    st_env, r_env = S.enviar(20)                             # una orden de envío «huérfana» tras el cierre no envía nada
    ops = estados(e)
    stc, c = S.conciliar(e)
    p1 = S.posts_al_portal()
    listo2, det2 = preparar_listo(e)                         # la persona lo vuelve a preparar y ahora sí envía
    st2, r2 = S.enviar()
    stc2, c2 = S.conciliar(e)
    anotar("I1", "Forms se cierra ANTES de enviar", [
        ("el expediente quedó preparado y verificado antes del cierre", listo, det),
        ("Forms volvió a abrir", reab, S.puesto().get("estado")),
        ("tras el cierre no hay operación de envío registrada y enviar sin relleno se niega", ops == [] and st_env in (400, 403, 409), {"ops": ops, "enviar": st_env}),
        ("Monitor concilia: SIN_ENVIO (no lo da por recibido)", stc == 200 and c.get("veredicto") == "SIN_ENVIO", (stc, (c or {}).get("veredicto"))),
        ("el portal no recibió ninguna petición por este incidente", p1 == p0, {"antes": p0, "despues": p1}),
        ("repetido por la persona: se envía UNA vez y Monitor lo ve RECIBIDO", listo2 and st2 == 200 and stc2 == 200 and c2.get("veredicto") == "RECIBIDO"
         and S.veces_en_el_portal(e) == 1, {"enviar": st2, "veredicto": (c2 or {}).get("veredicto"), "en_el_portal": S.veces_en_el_portal(e)}),
    ])

# ------------------------------------------------------------------------------------------- I2
if quiere("I2"):
    e = nuevo(2)
    listo, det = preparar_listo(e)
    S.fallo_portal("lento", segundos=9)                      # el portal tarda 9 s en registrar y responder
    p0 = S.posts_al_portal()
    r_hilo: dict = {}
    th = threading.Thread(target=lambda: r_hilo.update(r=S.enviar(60)), daemon=True)
    th.start()
    time.sleep(3.0)                                          # el clic ya salió; Forms espera la respuesta
    reab = reabrir_forms()                                   # Forms muere a mitad del envío
    th.join(70)
    time.sleep(8)                                            # el portal termina de registrar lo que recibió
    ops = S.operaciones(e)
    est = [o.get("estado") for o in ops]
    stc, c = S.conciliar(e)
    p1 = S.posts_al_portal()
    listo2, det2 = preparar_listo(e)                         # intento de repetirlo: debe quedar bloqueado
    st2, r2 = S.enviar(30)
    p2 = S.posts_al_portal()
    ver = S.http("POST", K.F + f"/api/operaciones/{ops[0]['id']}/verificar", t=40) if ops else (0, None)
    stc3, c3 = S.conciliar(e)
    veces = S.veces_en_el_portal(e)
    est_ver = ((ver[1] or {}).get("operacion") or {}).get("estado")
    anotar("I2", "Forms se cierra DURANTE el envío", [
        ("había un envío en curso cuando Forms murió", listo and p1 >= p0, {"preparado": det, "posts": [p0, p1]}),
        ("Forms volvió a abrir y RECUERDA la operación (registrada antes del clic)", reab and len(ops) == 1, est),
        ("la operación NO consta como confirmada: queda incierta o interrumpida", bool(est) and est[0] not in ("confirmada",), est),
        ("Monitor concilia: POR_REVISAR (ni recibido ni nuevo)", stc == 200 and c.get("veredicto") == "POR_REVISAR", (stc, (c or {}).get("veredicto"))),
        ("repetir el envío queda BLOQUEADO y el portal no recibe otra petición", st2 in (403, 409) and p2 == p1, {"preparar": det2, "enviar": st2, "posts": [p1, p2]}),
        # Dos finales correctos según lo que el portal llegó a registrar: lo tiene UNA vez → el acuse la confirma;
        # no lo tiene (o perdió sus fichas porque también se reinició) → sigue incierta para una persona.
        ("la persona comprueba el acuse, sin reenviar: confirmada si el portal la tiene; si no consta, sigue incierta",
         ver[0] == 200 and veces <= 1 and S.posts_al_portal() == p2 and
         ((est_ver == "confirmada" and veces == 1) or est_ver in ("incierta", "interrumpida")),
         {"verificar": ver[0], "estado": est_ver, "en_el_portal": veces}),
        ("Monitor concilia de acuerdo: RECIBIDO con folio solo si quedó confirmada; si no, POR_REVISAR",
         stc3 == 200 and ((est_ver == "confirmada" and c3.get("veredicto") == "RECIBIDO" and bool(c3.get("folio")))
                          or (est_ver != "confirmada" and c3.get("veredicto") == "POR_REVISAR")), (stc3, (c3 or {}).get("veredicto"))),
    ])

# ------------------------------------------------------------------------------------------- I3 / I3b
if quiere("I3"):
    e = nuevo(3)
    listo, det = preparar_listo(e)
    S.fallo_portal("cortar_despues")                         # registra y corta sin responder: «¿llegó o no?»
    p0 = S.posts_al_portal()
    st, r = S.enviar()
    time.sleep(1)
    est = estados(e)
    p1 = S.posts_al_portal()
    st2, r2 = S.enviar(30)                                   # segunda orden: no debe salir nada
    time.sleep(12)                                           # ni reintentos por su cuenta
    p2 = S.posts_al_portal()
    stc, c = S.conciliar(e)
    ops = S.operaciones(e)
    ver = S.http("POST", K.F + f"/api/operaciones/{ops[0]['id']}/verificar", t=40) if ops else (0, None)
    stc2, c2 = S.conciliar(e)
    ops2 = S.operaciones(e)
    sola = est == ["confirmada"]          # Forms pudo comprobar el acuse él mismo (portal con acuse verificable)
    anotar("I3", "El portal recibe la operación, pero la respuesta no llega", [
        # Chromium puede retransmitir él solo una petición cuya conexión se cortó (no es un reenvío de Forms): por eso el
        # envío automático solo se admite en portales idempotentes. Aquí la segunda llega con la MISMA ficha y no cuenta.
        ("el envío se ordenó una vez; si Chromium retransmitió, fue con la misma ficha y el portal no la contó de nuevo",
         listo and p1 - p0 in (1, 2) and S.veces_en_el_portal(e) == 1, {"posts": [p0, p1], "registradas": S.veces_en_el_portal(e)}),
        ("Forms no la confirma a ciegas: o queda incierta, o la confirma SOLO tras leer el acuse del portal (con folio)",
         est == ["incierta"] or (sola and bool(ops2[0].get("folio")) and ops2[0].get("verificable") is True),
         {"estados": est, "folio": bool(ops2 and ops2[0].get("folio")), "verificable": ops2 and ops2[0].get("verificable")}),
        ("no hay reenvío: ni al pedirlo otra vez ni solo, pasados 12 s", st2 in (403, 409) and p2 == p1, {"segundo_enviar": st2, "posts": [p1, p2]}),
        ("Monitor concilia de acuerdo con Forms (POR_REVISAR si incierta; RECIBIDO si el acuse la confirmó)",
         stc == 200 and c.get("veredicto") == ("RECIBIDO" if sola else "POR_REVISAR"), (stc, (c or {}).get("veredicto"))),
        ("comprobar el acuse a mano no envía nada (y confirma la que estaba incierta)", ver[0] == 200 and S.posts_al_portal() == p2
         and ((ver[1] or {}).get("cambio") is True or sola), {"verificar": ver[0], "cambio": (ver[1] or {}).get("cambio")}),
        ("Monitor concilia: RECIBIDO; el portal la tiene UNA vez", stc2 == 200 and c2.get("veredicto") == "RECIBIDO" and S.veces_en_el_portal(e) == 1,
         {"veredicto": (c2 or {}).get("veredicto"), "en_el_portal": S.veces_en_el_portal(e)}),
    ])

if quiere("I3B"):
    e = nuevo(4)
    listo, det = preparar_listo(e)
    S.fallo_portal("cortar_antes")                           # corta SIN registrar
    p0 = S.posts_al_portal()
    st, r = S.enviar()
    time.sleep(10)
    p1 = S.posts_al_portal()
    est = estados(e)
    ops = S.operaciones(e)
    ver = S.http("POST", K.F + f"/api/operaciones/{ops[0]['id']}/verificar", t=40) if ops else (0, None)
    est2 = estados(e)
    stc, c = S.conciliar(e)
    listo2, det2 = preparar_listo(e)
    st2, r2 = S.enviar(30)
    veces = S.veces_en_el_portal(e)
    # Dos finales correctos: (a) nada llegó → incierta, «no consta» no desbloquea, repetir bloqueado; (b) Chromium
    # retransmitió por su cuenta y esa segunda petición sí llegó y se respondió → confirmada con folio, UNA recepción.
    final_a = est == ["incierta"] and veces == 0 and est2 == ["incierta"] and (ver[1] or {}).get("cambio") is False         and c.get("veredicto") == "POR_REVISAR"
    final_b = est == ["confirmada"] and veces == 1 and c.get("veredicto") == "RECIBIDO"
    anotar("I3b", "La petición NO llega al portal (corte antes de registrar)", [
        ("la petición se cortó antes de registrarse", listo and p1 - p0 in (1, 2), {"posts": [p0, p1], "estados": est}),
        ("final coherente: incierta sin recepción («no consta» no desbloquea), o confirmada con UNA recepción si Chromium retransmitió",
         stc == 200 and (final_a or final_b), {"estados": est, "tras_verificar": est2, "motivo": (ver[1] or {}).get("motivo"),
                                               "veredicto": (c or {}).get("veredicto"), "en_el_portal": veces}),
        ("repetir el envío sigue BLOQUEADO y el portal nunca la tiene dos veces", st2 in (403, 409) and S.veces_en_el_portal(e) == veces <= 1,
         {"enviar": st2, "en_el_portal": S.veces_en_el_portal(e)}),
    ], nota="Si queda incierta es a propósito: resolverla (darla por no enviada y repetirla) es una decisión de la persona en Forms. "
            "La retransmisión de Chromium es el riesgo ya documentado que impide el envío automático en portales sin idempotencia.")

# ------------------------------------------------------------------------------------------- I4
if quiere("I4"):
    e = nuevo(5)
    listo, det = preparar_listo(e)
    st, r = S.enviar()
    antes = S.historial(e)
    pid_mon = K.pids_lab().get("monitor", 0)
    r_hilo = {}
    th = threading.Thread(target=lambda: r_hilo.update(r=S.conciliar(e)), daemon=True)
    th.start()
    K.matar(pid_mon)                                         # Monitor muere mientras concilia
    th.join(30)
    time.sleep(2)
    puesto_muerto = S.http("GET", K.F + "/api/modalidad", t=5)[0] if res["aislado"] else None
    ok_re = reiniciar_todo()
    rec = S.http("GET", K.M + "/api/recuperacion", t=20)[1] or {}
    despues = S.historial(e)
    stc, c = S.conciliar(e)
    stc2, c2 = S.conciliar(e)                                # conciliar dos veces da lo mismo (no inventa nada)
    anotar("I4", "Monitor muere durante la conciliación", [
        ("el envío estaba confirmado antes del incidente", listo and st == 200, st),
        ("con Monitor muerto, Forms aislado también se cierra (Windows cierra su Job)", puesto_muerto in (None, 0), puesto_muerto),
        ("todo vuelve a arrancar y Monitor NO queda bloqueado por una recuperación falsa", ok_re and rec.get("bloqueado") is False, {"arranque": ok_re, "bloqueado": rec.get("bloqueado"), "motivos": rec.get("motivos")}),
        ("el expediente y su historial siguen ahí", set(antes) <= set(despues) and "FORMULARIO_PREPARADO" in despues, {"antes": len(antes), "despues": len(despues)}),
        ("Forms conserva la operación confirmada y Monitor concilia RECIBIDO, las dos veces igual", stc == 200 and c.get("veredicto") == "RECIBIDO"
         and stc2 == 200 and c2.get("folio") == c.get("folio"), {"veredicto": (c or {}).get("veredicto"), "mismo_folio": (c or {}).get("folio") == (c2 or {}).get("folio")}),
        ("el portal lo tiene UNA vez", S.veces_en_el_portal(e) == 1, S.veces_en_el_portal(e)),
    ])

# ------------------------------------------------------------------------------------------- I6
if quiere("I6"):
    e = nuevo(6)
    listo, det = preparar_listo(e)
    S.fallo_portal("lento", segundos=20)
    p0 = S.posts_al_portal()
    th = threading.Thread(target=lambda: S.enviar(40), daemon=True)
    th.start()
    time.sleep(3.0)
    pids = K.pids_lab()
    for nombre in ("monitor", "network_engine", "forms", "portal"):       # todo a la vez, sin orden ni aviso
        if pids.get(nombre):
            K.matar(pids[nombre])
    th.join(45)
    time.sleep(3)
    ok_re = reiniciar_todo()
    p1 = S.posts_al_portal()
    time.sleep(10)
    p2 = S.posts_al_portal()
    ops = S.operaciones(e)
    est = [o.get("estado") for o in ops]
    stc, c = S.conciliar(e)
    rec = S.http("GET", K.M + "/api/recuperacion", t=20)[1] or {}
    red = S.http("GET", K.M + "/api/red", t=20)[1] or {}
    listo2, det2 = preparar_listo(e)
    st2, r2 = S.enviar(30)
    anotar("I6", "Todos los procesos mueren de golpe a mitad de un envío (simula un apagón; no es un corte eléctrico real)", [
        ("había un envío en curso", listo, det),
        ("los tres motores y el portal vuelven a arrancar", ok_re, ok_re),
        ("tras volver, nadie reenvía nada por su cuenta", p2 == p1, {"posts_tras_arrancar": [p1, p2], "antes_del_corte": p0}),
        ("Forms recuerda la operación y NO la da por confirmada", len(ops) == 1 and est[0] != "confirmada", est),
        ("Monitor concilia: POR_REVISAR; no lo convierte en una operación nueva", stc == 200 and c.get("veredicto") == "POR_REVISAR", (stc, (c or {}).get("veredicto"))),
        ("repetir el envío queda BLOQUEADO", st2 in (403, 409) and S.posts_al_portal() == p2, {"enviar": st2}),
        ("Monitor arranca sin bloqueo falso y vuelve a leer Network Engine", rec.get("bloqueado") is False and red.get("network_engine") in ("disponible", "consultando"),
         {"bloqueado": rec.get("bloqueado"), "red": red.get("network_engine")}),
        ("como máximo consta una vez en el portal", S.veces_en_el_portal(e) <= 1, S.veces_en_el_portal(e)),
    ], nota="El portal propio también murió: perdió sus fichas de acuse en memoria, así que esta operación solo puede resolverla "
            "una persona. Un apagado real añade el riesgo de escrituras en caché no volcadas; no se ha probado.")

# ------------------------------------------------------------------------------------------- I5
if quiere("I5") and res["aislado"]:
    cierre = S.cerrar_puesto()                               # sin puesto no hay proxy: es «el proxy dejó de responder»
    time.sleep(1)
    import socket
    with socket.socket() as s_:
        s_.settimeout(1)
        proxy_abierto = s_.connect_ex(("127.0.0.1", 9399)) == 0
    stp, rp = S.preparar(nuevo(7))                           # Monitor no envía datos sin puesto aislado activo
    abre = S.abrir_puesto()
    e8 = nuevo(8)
    listo, det = preparar_listo(e8)
    st, r = S.enviar()
    anotar("I5", "El proxy de salida deja de responder (el puesto aislado se cierra)", [
        ("al cerrarse el puesto, el proxy deja de escuchar y la credencial queda revocada", not proxy_abierto
         and (cierre.get("ultimo_fin") or {}).get("credencial_revocada") is True, {"proxy_abierto": proxy_abierto, "fin": (cierre.get("ultimo_fin") or {}).get("motivo")}),
        ("sin proxy ni puesto, Monitor NO envía ningún expediente", stp == 409 and ((rp or {}).get("detail") or {}).get("codigo") == "PUESTO_NO_AISLADO", (stp, ((rp or {}).get("detail") or {}).get("codigo"))),
        ("al volver a abrir (firma + sonda + proxy nuevo con otra credencial) el trabajo continúa", abre and listo and st == 200, {"abre": abre, "preparar": det, "enviar": st}),
        ("el portal propio (local) no depende del proxy: recibido una vez", S.veces_en_el_portal(e8) == 1, S.veces_en_el_portal(e8)),
    ], nota="La salida a dominios externos SIN proxy se probó aparte como la cuenta restringida (red del conector R1–R18: sin "
            "proxy no hay salida directa). Aquí no se usa ningún sitio externo.")

# ------------------------------------------------------------------------------------------- reglas generales
est_portal = S.portal()
fugas = []
try:
    rutas = [K.LAB / "datos" / "logs" / "monitor.log", K.LAB / "datos" / "logs" / "network_engine.log",
             K.LAB / "datos" / "logs" / "proxy_salida.jsonl", K.LAB / "datos" / "forms" / "audit.jsonl",
             Path(r"C:\CauceConector\trabajo\e14\audit.jsonl")]
    for f in rutas:
        try:
            txt = f.read_text("utf-8", errors="replace")
        except OSError:
            continue
        for x in ficticios:
            for campo in ("nombre", "telefono", "correo"):
                if x[campo] in txt:
                    fugas.append({"archivo": f.name, "campo": campo})
except Exception as ex:  # noqa: BLE001
    fugas.append({"error": type(ex).__name__})
st_aud, aud = S.http("GET", K.M + "/api/audit?limit=500", t=30)
txt_aud = json.dumps(aud, ensure_ascii=False) if st_aud == 200 else ""
for x in ficticios:
    for campo in ("nombre", "telefono", "correo"):
        if x[campo] in txt_aud:
            fugas.append({"archivo": "auditoría de Monitor", "campo": campo})
todos = [S.veces_en_el_portal({"_ficticio": x}) for x in ficticios]
anotar("G", "Reglas generales tras todos los incidentes", [
    ("ningún expediente consta más de una vez en el portal", all(v <= 1 for v in todos), todos),
    ("los registros y la auditoría no contienen los datos (ficticios) de las personas", not fugas, fugas[:6]),
], portal={k: est_portal.get(k) for k in ("recibidos", "duplicados", "peticiones_post")})

res["veredicto"] = "PASA" if res["incidentes"] and all(i["ok"] for i in res["incidentes"]) else "FALLA"
(SAL / "incidentes_e14.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), "utf-8")
lineas = [f"# Recuperación ante incidentes · {res['cuando']} · {res['veredicto']}", "", res["tipo_de_evidencia"],
          f"Forms aislado: {'sí' if res['aislado'] else 'no'}.", ""]
for i in res["incidentes"]:
    lineas.append(f"## {i['id']} {i['titulo']}: {'OK' if i['ok'] else 'FALLA'}")
    lineas += [f"- [{'x' if c['ok'] else ' '}] {c['que']}" for c in i["comprobaciones"]]
    if i.get("nota"):
        lineas.append(f"- Nota: {i['nota']}")
    lineas.append("")
(SAL / "incidentes_e14.md").write_text("\n".join(lineas), "utf-8")
print(res["veredicto"])
sys.exit(0 if res["veredicto"] == "PASA" else 1)
