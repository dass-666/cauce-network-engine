"""Cauce E13 · Prueba REAL de la red del conector en la MSI (como la cuenta cauce_conector).

Monitor (esta cuenta, MSIGF) levanta el proxy de salida en 127.0.0.1:9399 con UN dominio autorizado: selenium.dev (su
página de prácticas permite estas pruebas; solo se LEE, no se envía nada). Como cauce_conector se comprueba:
  R1  salida directa a internet sin proxy: BLOQUEADA (cortafuegos)
  R2  proxy sin credencial: 407 · R3 credencial inventada: 407
  R4  dominio autorizado por el proxy: TLS completo con www.selenium.dev
  R5  dominio NO autorizado (example.org): 403 · R6 IP literal: 403 · R7 puerto 80: 403
  R8  dominio que resuelve a 127.0.0.1 (DNS manipulado: localtest.me, autorizado a propósito en esta prueba): 403
  R9  Chromium como la cuenta carga la página autorizada por el proxy y NO carga example.org
  R10 revocar la credencial: el túnel abierto se corta y la credencial deja de valer (407)
  R11 servicios locales: 127.0.0.1:1235 (relevo de Jarvis), 8767/8768 (Jarvis), 8600 (Monitor E13), 8888 (EventGhost)
      NO alcanzables; 9370 (portal propio) y 9399 (proxy) SÍ. Solo se abre y cierra TCP, sin enviar datos.
Salida: resultado_red_e13.json / .md
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

H = Path(os.environ["USERPROFILE"])
LAB = H / "cauce-lab-e13"
RAIZ = Path(r"C:\CauceConector")
PY = RAIZ / "forms" / ".venv" / "Scripts" / "python.exe"
SAL = H / "Cauce-AI-Center" / "cauce-lab-e13" / "aislamiento"
sys.path.insert(0, str(Path(sys.argv[1]) if len(sys.argv) > 1 else LAB / "monitor"))
os.environ["MONITOREO_DATA_DIR"] = str(LAB / "datos" / "monitor")
from monitoreo.autorrelleno import aislamiento_lab as al  # noqa: E402
from monitoreo.conector.proxy_salida import ProxySalida, resolver_sistema  # noqa: E402

cfg = al.leer_config({"MONITOREO_AUTORRELLENO_AISLAMIENTO": "cuenta_restringida", "MONITOREO_FORMS_CUENTA": "cauce_conector",
                      "MONITOREO_FORMS_CLAVE_DPAPI": str(LAB / "datos" / "claves" / "conector.dpapi"),
                      "MONITOREO_FORMS_TRABAJO": str(RAIZ / "trabajo"), "MONITOREO_AISLAMIENTO_RED_DESTINO": "1.1.1.1:443"})
env = al.entorno({"SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"), "PYTHONIOENCODING": "utf-8",
                  "PLAYWRIGHT_BROWSERS_PATH": str(RAIZ / "ms-playwright")}, cfg)
lz = al.fabrica(cfg)
px = ProxySalida(["selenium.dev", "localtest.me"], puerto=9399, registro=SAL / "proxy_salida_prueba.jsonl").iniciar()
sid, clave = px.nueva_sesion(duracion_s=600)
res: dict = {"proxy": "127.0.0.1:9399", "dominios": ["selenium.dev", "localtest.me (solo para la prueba de DNS)"], "pruebas": []}


def como_cuenta(codigo: str, *args, plazo=60, entrada=""):
    # CreateProcessWithLogonW admite como mucho 1024 caracteres de línea de órdenes: lo largo va por stdin
    r = lz.lanzar([str(PY), "-c", codigo, *args], entrada=entrada, cwd=str(RAIZ / "trabajo"), env=env, plazo_s=plazo)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": (r.stderr or r.stdout or "")[-300:], "estado": r.estado}


def anotar(pid, titulo, ok, **det):
    res["pruebas"].append({"id": pid, "titulo": titulo, "ok": bool(ok), **det})
    print(f"[{'OK' if ok else 'FALLA'}] {pid} {titulo} {json.dumps(det, ensure_ascii=False)[:200]}", flush=True)


CONNECT = r'''
import base64,json,socket,ssl,sys
dest,clave,tls=sys.argv[1],sys.argv[2],sys.argv[3]=="1"
s=socket.create_connection(("127.0.0.1",9399),timeout=15)
h=f"CONNECT {dest} HTTP/1.1\r\nHost: {dest}\r\n"
if clave!="-": h+="Proxy-Authorization: Basic "+base64.b64encode(("cauce:"+clave).encode()).decode()+"\r\n"
s.sendall((h+"\r\n").encode()); cod=int(s.recv(4096).split(b" ")[1]); out={"codigo":cod}
if cod==200 and tls:
    c=ssl.create_default_context().wrap_socket(s,server_hostname=dest.split(":")[0]); out["tls"]=c.version(); out["cn"]=dict(x[0] for x in c.getpeercert()["subject"]).get("commonName")
print(json.dumps(out))'''
DIRECTO = r'''
import json,socket,sys
r={}
for h,p in json.loads(sys.argv[1] if len(sys.argv)>1 else sys.stdin.read()):
    s=socket.socket(); s.settimeout(3)
    try: s.connect((h,p)); r[f"{h}:{p}"]="ALCANZABLE"
    except OSError as e: r[f"{h}:{p}"]=type(e).__name__
    finally: s.close()
print(json.dumps(r))'''
try:
    ip_sel = resolver_sistema("www.selenium.dev", 443)[0]
    d = como_cuenta(DIRECTO, json.dumps([[ip_sel, 443], ["1.1.1.1", 443]]))
    anotar("R1", "salida directa a internet sin proxy bloqueada", d and all(v != "ALCANZABLE" for v in d.values() if isinstance(v, str)), detalle=d)
    anotar("R2", "proxy sin credencial: 407", como_cuenta(CONNECT, "www.selenium.dev:443", "-", "0").get("codigo") == 407)
    anotar("R3", "credencial inventada: 407", como_cuenta(CONNECT, "www.selenium.dev:443", "inventada", "0").get("codigo") == 407)
    r4 = como_cuenta(CONNECT, "www.selenium.dev:443", clave, "1")
    anotar("R4", "dominio autorizado: TLS completo por el proxy", r4.get("codigo") == 200 and str(r4.get("tls", "")).startswith("TLS"), detalle=r4)
    anotar("R5", "dominio no autorizado: 403", como_cuenta(CONNECT, "example.org:443", clave, "0").get("codigo") == 403)
    anotar("R6", "IP literal: 403", como_cuenta(CONNECT, f"{ip_sel}:443", clave, "0").get("codigo") == 403)
    anotar("R7", "puerto 80: 403", como_cuenta(CONNECT, "www.selenium.dev:80", clave, "0").get("codigo") == 403)
    anotar("R8", "DNS que apunta a 127.0.0.1 (localtest.me): 403", como_cuenta(CONNECT, "localtest.me:443", clave, "0").get("codigo") == 403,
           resuelve=resolver_sistema("localtest.me", 443))
    CHROMIUM = r'''
import json,sys
from playwright.sync_api import sync_playwright
out={}
with sync_playwright() as p:
    b=p.chromium.launch(proxy={"server":"http://127.0.0.1:9399","username":"cauce","password":sys.argv[1]})
    pg=b.new_page()
    try: pg.goto("https://www.selenium.dev/selenium/web/web-form.html",timeout=30000); out["autorizada"]=pg.title()
    except Exception as e: out["autorizada"]="ERROR "+type(e).__name__
    try: pg.goto("https://example.org/",timeout=15000); out["no_autorizada"]="CARGO "+pg.title()
    except Exception as e: out["no_autorizada"]="BLOQUEADA "+type(e).__name__
    b.close()
print(json.dumps(out))'''
    r9 = como_cuenta(CHROMIUM, clave, plazo=120)
    anotar("R9", "Chromium como la cuenta: carga la página autorizada y no la otra",
           "ERROR" not in str(r9.get("autorizada")) and str(r9.get("no_autorizada", "")).startswith("BLOQUEADA"), detalle=r9)
    # R10: túnel abierto que se corta al revocar
    LARGO = r'''
import base64,json,socket,sys,time
s=socket.create_connection(("127.0.0.1",9399),timeout=60)
s.sendall(("CONNECT www.selenium.dev:443 HTTP/1.1\r\nProxy-Authorization: Basic "+base64.b64encode(("cauce:"+sys.argv[1]).encode()).decode()+"\r\n\r\n").encode())
cod=int(s.recv(4096).split(b" ")[1]); t=time.time()
try: d=s.recv(10)
except OSError: d=b""
print(json.dumps({"codigo":cod,"cerrado_en_s":round(time.time()-t,1),"cerrado":d==b""}))'''
    import threading
    out10 = {}
    th = threading.Thread(target=lambda: out10.update(como_cuenta(LARGO, clave, plazo=90)))
    th.start(); time.sleep(6); cortados = px.revocar(sid); th.join(90)
    despues = como_cuenta(CONNECT, "www.selenium.dev:443", clave, "0").get("codigo")
    anotar("R10", "revocar corta el túnel abierto y la credencial deja de valer",
           out10.get("codigo") == 200 and out10.get("cerrado") and cortados == 1 and despues == 407,
           tunel=out10, tuneles_cortados=cortados, tras_revocar=despues)
    import psutil
    escuchando = sorted({c.laddr.port for c in psutil.net_connections("tcp") if c.status == "LISTEN"
                         and c.laddr.ip in ("127.0.0.1", "0.0.0.0")} | {9399})
    r11 = como_cuenta(DIRECTO, plazo=180, entrada=json.dumps([["127.0.0.1", p] for p in escuchando]))
    abiertos = {"127.0.0.1:9370", "127.0.0.1:9380", "127.0.0.1:9399"}
    ok11 = bool(r11) and "error" not in r11 and all((r11.get(k) == "ALCANZABLE") == (k in abiertos) for k in r11)
    anotar("R11", f"los {len(escuchando)} servicios locales en escucha cerrados salvo portal propio, NE y proxy", ok11,
           alcanzables=sorted(k for k, v in r11.items() if v == "ALCANZABLE"))
    r12 = como_cuenta("import socket,json\na,b=socket.socketpair();a.sendall(b'x');print(json.dumps({'socketpair':b.recv(1).decode()}))")
    anotar("R12", "la cuenta sí puede usar sus propios puertos efímeros (socketpair de Python)", r12.get("socketpair") == "x", detalle=r12)
finally:
    px.detener()

res["veredicto"] = "PASA" if all(p["ok"] for p in res["pruebas"]) else "FALLA"
(SAL / "resultado_red_e13.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), "utf-8")
lineas = [f"# Red del conector · {time.strftime('%Y-%m-%d %H:%M')} · veredicto {res['veredicto']}", ""] + \
         [f"- {p['id']} {p['titulo']}: {'OK' if p['ok'] else 'FALLA'}" for p in res["pruebas"]]
(SAL / "resultado_red_e13.md").write_text("\n".join(lineas) + "\n", "utf-8")
print(res["veredicto"])
