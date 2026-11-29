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
    cargador = "import json,sys;exec(compile(json.loads(sys.stdin.readline()),'<prueba>','exec'))"
    r = lz.lanzar([str(PY), "-c", cargador, *args], entrada=json.dumps(codigo) + "\n" + entrada,
                  cwd=str(RAIZ / "trabajo"), env=env, plazo_s=plazo)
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
    s=socket.socket(socket.AF_INET6 if ":" in h else socket.AF_INET); s.settimeout(3)
    try: s.connect((h,p)); r[f"[{h}]:{p}" if ":" in h else f"{h}:{p}"]="ALCANZABLE"
    except OSError as e: r[f"[{h}]:{p}" if ":" in h else f"{h}:{p}"]=type(e).__name__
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
    # «bloqueado» solo si el sistema lo NIEGA (PermissionError) o lo deja sin respuesta: un error de la propia prueba no cuenta
    BLOQ = ("PermissionError", "TimeoutError")
    ok11 = bool(r11) and "error" not in r11 and all((r11[k] == "ALCANZABLE") if k in abiertos else (r11[k] in BLOQ) for k in r11)
    anotar("R11", f"los {len(escuchando)} servicios locales en escucha cerrados salvo portal propio, NE y proxy", ok11,
           alcanzables=sorted(k for k, v in r11.items() if v == "ALCANZABLE"))
    r12 = como_cuenta("import socket,json\na,b=socket.socketpair();a.sendall(b'x');print(json.dumps({'socketpair':b.recv(1).decode(),'puerto':a.getsockname()[1]}))")
    anotar("R12", "la cuenta usa sus propios socketpair (rango reservado 9400-9499)", r12.get("socketpair") == "x"
           and 9400 <= int(r12.get("puerto") or 0) <= 9499, detalle=r12)

    # ---------------------------------------------------------------- E13 v2: denegar por defecto, IPv6, servicios nuevos
    import socket as _s
    v6 = sorted({c.laddr.port for c in psutil.net_connections("tcp6") if c.status == "LISTEN" and c.laddr.ip in ("::1", "::")})
    r13 = como_cuenta(DIRECTO, plazo=180, entrada=json.dumps([["::1", p] for p in v6 if p not in (9370, 9380, 9399)]))
    anotar("R13", f"IPv6: los {len(v6)} servicios en ::1 cerrados", bool(r13) and "error" not in r13
           and all(v in BLOQ for v in r13.values()), detalle=r13)
    propias = sorted({a.address for ifs in psutil.net_if_addrs().values() for a in ifs
                      if a.family == _s.AF_INET and not a.address.startswith(("127.", "169.254."))})
    todos = sorted({c.laddr.port for c in psutil.net_connections("tcp") if c.status == "LISTEN" and c.laddr.ip == "0.0.0.0"})
    r14 = como_cuenta(DIRECTO, plazo=240, entrada=json.dumps([[ip, p] for ip in propias for p in todos]))
    anotar("R14", f"tampoco por las IP propias del equipo ({len(propias)} IP × {len(todos)} servicios en 0.0.0.0)",
           bool(r14) and "error" not in r14 and all(v in BLOQ for v in r14.values()),
           alcanzables=sorted(k for k, v in r14.items() if v == "ALCANZABLE"))
    nuevos = []
    for fam, host in ((_s.AF_INET, "127.0.0.1"), (_s.AF_INET6, "::1")):
        ls = _s.socket(fam)
        ls.bind((host, 0))
        ls.listen()
        nuevos.append(ls)
    r15 = como_cuenta(DIRECTO, entrada=json.dumps([[s.getsockname()[0], s.getsockname()[1]] for s in nuevos]))
    anotar("R15", "un servicio NUEVO (abierto ahora, puerto efímero, IPv4 e IPv6) queda fuera de su alcance",
           bool(r15) and "error" not in r15 and all(v in BLOQ for v in r15.values()), detalle=r15)
    for s in nuevos:
        s.close()
    intento = {}
    for fam, host in ((_s.AF_INET, "127.0.0.1"), (_s.AF_INET6, "::1")):
        ls = _s.socket(fam)
        try:
            ls.bind((host, 9450))
            ls.listen()
            intento[host] = "ESCUCHA"
        except OSError as e:
            intento[host] = type(e).__name__
        finally:
            ls.close()
    anotar("R16", "otra cuenta (Monitor) NO puede escuchar en el rango reservado de la cuenta", all(v != "ESCUCHA" for v in intento.values()),
           detalle=intento)
    # Network Engine: no es una puerta alternativa (sin credencial 401; con la de sesión, nada de tareas ni rutas)
    sys.path.insert(0, str(LAB / "network-engine"))
    from cauce import secrets_store as _ss      # credencial «session» del puesto, guardada con DPAPI de Monitor
    tok_ses = _ss.read_secret(str(LAB / "datos" / "forms-session.token")).strip()
    NE = r'''
import json,sys,urllib.request,urllib.error
tok=sys.stdin.read().strip(); r={}
def pedir(m,ruta,t=None,cuerpo=None):
    h={"Content-Type":"application/json"}
    if t: h["Authorization"]="Bearer "+t
    q=urllib.request.Request("http://127.0.0.1:9380/api/v1"+ruta,method=m,headers=h,data=None if cuerpo is None else json.dumps(cuerpo).encode())
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(q,timeout=10) as x: return x.status
    except urllib.error.HTTPError as e: return e.code
    except Exception as e: return type(e).__name__
r["status_sin_token"]=pedir("GET","/status/connectivity")
r["tareas_sin_token"]=pedir("POST","/tasks",cuerpo={"steps":[{"method":"GET","url":"https://example.org/"}]})
r["tareas_con_sesion"]=pedir("POST","/tasks",tok,{"steps":[{"method":"GET","url":"https://example.org/"}]})
r["rutas_con_sesion"]=pedir("GET","/routes",tok)
r["tokens_con_sesion"]=pedir("POST","/tokens",tok,{"name":"x","scope":"read"})
print(json.dumps(r))'''
    r17 = como_cuenta(NE, entrada=tok_ses)
    anotar("R17", "Network Engine no es una vía alternativa: sin credencial 401; con la de sesión no crea tareas, rutas ni credenciales",
           r17.get("status_sin_token") == 401 and r17.get("tareas_sin_token") == 401 and r17.get("tareas_con_sesion") == 403
           and r17.get("rutas_con_sesion") == 403 and r17.get("tokens_con_sesion") in (403, 404), detalle=r17)
    # Forms REAL como la cuenta, por el proxy: analiza una página de prácticas autorizada; un dominio que Forms admite
    # pero el proxy no, falla (defensa en profundidad)
    sid2, clave2 = px.nueva_sesion(duracion_s=600)
    ft = RAIZ / "trabajo" / "forms"
    env_f = dict(env, CAUCE_PROXY_URL="http://127.0.0.1:9399", CAUCE_PROXY_CLAVE=clave2, CAUCE_HEADLESS="1",
                 CAUCE_FORMS_DATA_DIR=str(ft / "estado"), CAUCE_AUDIT_PATH=str(ft / "audit.jsonl"),
                 CAUCE_ALLOWED_HOSTS_FILE=str(ft / "allowed_hosts_prueba.json"))
    hosts_txt = json.dumps({"allowed_hosts": ["selenium.dev", "example.org"]})
    salida = {}
    for nombre, url in (("autorizada", "https://www.selenium.dev/selenium/web/web-form.html"), ("no_autorizada", "https://example.org/")):
        destino = ft / "analisis" / nombre
        rr = lz.lanzar([str(PY), "-c", "import json,sys,pathlib;d=json.loads(sys.stdin.readline());"
                        "pathlib.Path(d['f']).parent.mkdir(parents=True,exist_ok=True);pathlib.Path(d['f']).write_text(d['h'])"],
                       entrada=json.dumps({"f": str(ft / "allowed_hosts_prueba.json"), "h": hosts_txt}) + "\n",
                       cwd=str(RAIZ / "trabajo"), env=env, plazo_s=30)
        rr = lz.lanzar([str(PY), "-m", "cauce_form_connector", "analizar-formulario", "--url", url, "--authorized",
                        "--salida", str(destino)], cwd=str(RAIZ / "forms"), env=env_f, plazo_s=180)
        inf = {}
        try:
            inf = json.loads(rr.stdout) if False else {}
        except ValueError:
            pass
        salida[nombre] = {"codigo": rr.codigo_salida, "estado": rr.estado, "informe": None}
        # el informe lo escribe la cuenta en su carpeta de trabajo; Monitor no puede leerlo (C:\CauceConector\trabajo es
        # de la cuenta, MSIGF tiene control total por la ACL de C:\CauceConector)
        ij = destino / "informe.json"
        if ij.exists():
            d = json.loads(ij.read_text("utf-8"))
            salida[nombre]["informe"] = {"campos": (d.get("resumen") or {}).get("campos"), "envio_realizado": d.get("envio_realizado")}
    px.revocar(sid2)
    ok18 = (salida["autorizada"]["codigo"] == 0 and (salida["autorizada"]["informe"] or {}).get("campos", 0) >= 10
            and salida["no_autorizada"]["codigo"] != 0 and not salida["no_autorizada"]["informe"])
    anotar("R18", "Forms real como la cuenta, por el proxy: analiza la página autorizada (sin enviar) y no la otra", ok18,
           detalle=salida, registro_proxy=[e for e in px.eventos[-6:]])
finally:
    px.detener()

res["veredicto"] = "PASA" if all(p["ok"] for p in res["pruebas"]) else "FALLA"
(SAL / "resultado_red_e13.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), "utf-8")
lineas = [f"# Red del conector · {time.strftime('%Y-%m-%d %H:%M')} · veredicto {res['veredicto']}", ""] + \
         [f"- {p['id']} {p['titulo']}: {'OK' if p['ok'] else 'FALLA'}" for p in res["pruebas"]]
(SAL / "resultado_red_e13.md").write_text("\n".join(lineas) + "\n", "utf-8")
print(res["veredicto"])
