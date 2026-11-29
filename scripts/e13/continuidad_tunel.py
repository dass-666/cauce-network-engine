"""E13 · Continuidad de una sesión de navegador y de las escrituras A TRAVÉS DEL TÚNEL TAILSCALE durante un corte físico.

QUÉ MIDE Y QUÉ NO
- Mide: con el servidor de validación propio (`cauce labserver`) en OTRO equipo del tailnet (IP 100.x), qué le pasa a
  una pestaña de navegador que late cada segundo y a una serie de escrituras cuando la persona corta el enlace físico
  principal de la MSI. El tráfico viaja por el túnel Tailscale, que se reengancha solo por el enlace que quede.
- NO mide: la continuidad de una conexión ORDINARIA de internet contra un portal (ahí la IP de salida cambia y la
  sesión puede perderse), ni la conmutación del motor por enlace (el motor enlaza cada conexión a la IP de un enlace
  físico y así no alcanza una IP 100.x: este guion lo comprueba y lo anota). Por eso los puntos se llaman F4t, F5t,
  F8t y F9t («t» de túnel) y NUNCA cuentan como F4, F5, F8 y F9 aprobados.

REGLAS
- Solo habla con el servidor de validación indicado (IP privada o 100.x; se rechaza cualquier IP pública). Datos ficticios.
- No toca rutas, adaptadores ni el firewall. El corte lo hace la persona.
- Una escritura cuyo resultado no se conoce queda INCIERTA y NO se repite (la misma regla que Forms). Al final se
  pregunta al servidor qué recibió: ninguna clave puede constar más de una vez.

Uso: python continuidad_tunel.py --lab-url http://100.x.y.z:8770/<clave> [--out CARPETA] [--pasos 90] [--sin-navegador]
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

OK, FALLO, INFO, OMITIDO = "ok", "fallo", "info", "omitido"


def enmascarar(ip: str | None) -> str | None:
    if not ip:
        return ip
    p = ip.split(".")
    return ".".join(p[:3] + ["x"]) if len(p) == 4 else ip


def pedir(url: str, metodo: str = "GET", clave_idem: str | None = None, espera: float = 5.0):
    h = {"Idempotency-Key": clave_idem} if clave_idem else {}
    req = urllib.request.Request(url, method=metodo, headers=h, data=b"{}" if metodo == "POST" else None)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=espera) as r:
        return r.status, json.loads(r.read() or b"null")


def ips_fisicas() -> list[str]:
    """IPv4 locales que no son loopback ni CGNAT/Tailscale (100.64.0.0/10): las de los enlaces físicos."""
    vistas = set()
    for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
        ip = info[4][0]
        a = ipaddress.ip_address(ip)
        if not a.is_loopback and a not in ipaddress.ip_network("100.64.0.0/10") and not a.is_link_local:
            vistas.add(ip)
    return sorted(vistas)


def ejecutar(lab_url: str, out: Path, pasos: int = 90, pausa: float = 1.5, navegador: bool = True, preguntar=input,
             espera_corte: float = 20.0) -> dict:
    u = urlsplit(lab_url)
    if u.scheme != "http" or not u.hostname or not u.port:
        raise SystemExit("--lab-url debe ser http://IP:puerto/<clave>")
    try:
        ip = ipaddress.ip_address(u.hostname)
    except ValueError:
        raise SystemExit("--lab-url debe llevar una dirección IP (privada o 100.x de Tailscale), no un nombre") from None
    if ip.is_global:
        raise SystemExit("IP pública rechazada: este guion solo habla con un servidor privado o del tailnet")
    por_tunel = ip in ipaddress.ip_network("100.64.0.0/10")
    base = lab_url.rstrip("/")
    sid = "tun-" + secrets.token_hex(4)
    out.mkdir(parents=True, exist_ok=True)
    puntos: list[dict] = []
    rep = {"formato": "cauce.continuidad_tunel.v1", "inicio": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "tipo_de_evidencia": ("FÍSICA · CONTINUIDAD POR TÚNEL TAILSCALE (NO equivale a internet ordinaria ni a F4/F5/F8/F9)"
                                 if por_tunel else "FÍSICA · red privada local (un solo enlace; no vale para conmutación)"),
           "servidor": f"http://{enmascarar(u.hostname)}:{u.port}/<clave>", "puntos": puntos}

    def punto(pid: str, titulo: str, estado: str, detalle: str, evidencia=None):
        puntos.append({"id": pid, "titulo": titulo, "estado": estado, "detalle": detalle, "evidencia": evidencia})
        print(f"[{estado.upper():7}] {pid} {titulo}: {detalle}", flush=True)

    # T0: el servidor responde por la ruta normal de Windows (el túnel)
    try:
        st, r = pedir(base + "/ok")
        visto = (r or {}).get("observed_ip")
        punto("T0", "El servidor de validación responde", OK if st == 200 else FALLO,
              f"responde; ve a la MSI como {enmascarar(visto)}", {"ip_vista": enmascarar(visto)})
    except (OSError, ValueError) as e:
        punto("T0", "El servidor de validación responde", FALLO,
              f"no responde ({type(e).__name__}): ¿está arrancado y Tailscale conectado en los dos equipos?")
        return _cerrar(rep, out)

    # T1: ¿llega el motor, que enlaza cada conexión a la IP de un enlace físico? (se espera que NO por una IP 100.x)
    directo = {}
    for ip_local in ips_fisicas():
        try:
            with socket.create_connection((u.hostname, u.port), timeout=4, source_address=(ip_local, 0)):
                directo[enmascarar(ip_local)] = True
        except OSError:
            directo[enmascarar(ip_local)] = False
    alguno = any(directo.values())
    punto("T1", "Alcance con la conexión enlazada a cada enlace físico (como hace el motor)", INFO,
          ("llega por: " + ", ".join(k for k, v in directo.items() if v)) if alguno else
          "no llega por ningún enlace físico: el servidor solo es alcanzable por el túnel; F5 y F8 del motor no son medibles así",
          directo)

    # F4t: sesión de navegador
    if navegador:
        import webbrowser
        webbrowser.open(f"{base}/session?sid={sid}")
        preguntar("\n>>> Se abrió una página de prueba en el navegador. Déjala abierta y visible y pulsa Enter… ")
        time.sleep(3)
        try:
            lat = (pedir(f"{base}/session-report?sid={sid}")[1] or {}).get("beats", 0)
        except (OSError, ValueError):
            lat = 0
        punto("F4t", "Sesión de navegador abierta (por el túnel)", OK if lat else FALLO, f"{lat} latidos recibidos por el servidor")
    else:
        punto("F4t", "Sesión de navegador abierta (por el túnel)", OMITIDO, "--sin-navegador")

    # F5t: serie de escrituras por la ruta normal; una escritura de resultado desconocido queda incierta y NO se repite
    ops: list[dict] = []
    parar = threading.Event()

    def escribir():
        for i in range(pasos):
            if parar.is_set():
                break
            clave = f"{sid}-k{i}"
            o = {"i": i, "clave": clave, "t": round(time.time(), 2)}
            try:
                st, _ = pedir(f"{base}/write", "POST", clave_idem=clave, espera=4.0)
                o["estado"] = "confirmada" if st == 200 else f"rechazada_{st}"
            except urllib.error.HTTPError as e:
                o["estado"] = f"rechazada_{e.code}"
            except (OSError, ValueError) as e:
                o["estado"], o["error"] = "incierta", type(e).__name__
            ops.append(o)
            parar.wait(pausa)

    hilo = threading.Thread(target=escribir, daemon=True)
    hilo.start()
    time.sleep(min(15.0, pasos * pausa / 5))
    t_corte = time.time()
    preguntar("\n>>> CORTA AHORA el enlace principal de la MSI (si el Samsung está conectado, quita su cable USB; "
              "si no, apaga el Wi‑Fi) y pulsa Enter… ")
    time.sleep(espera_corte)
    preguntar("\n>>> VUELVE A CONECTARLO (cable y «Módem USB», o Wi‑Fi) y pulsa Enter… ")
    t_vuelta = time.time()
    hilo.join(pasos * (pausa + 5))
    parar.set()
    conf = [o for o in ops if o["estado"] == "confirmada"]
    inc = [o for o in ops if o["estado"] == "incierta"]
    punto("F5t", "Serie de escrituras durante el corte (por el túnel)", OK if conf else FALLO,
          f"{len(ops)} escrituras: {len(conf)} confirmadas, {len(inc)} de resultado desconocido (no se repitieron), "
          f"{len(ops) - len(conf) - len(inc)} rechazadas",
          {"corte_s": round(t_vuelta - t_corte, 1), "inciertas": [o["i"] for o in inc]})

    # F8t: lo que consta en el servidor
    recibidas = None
    for _ in range(12):
        try:
            recibidas = (pedir(f"{base}/stats")[1] or {}).get("writes", {})
            break
        except (OSError, ValueError):
            time.sleep(5)
    if recibidas is None:
        punto("F8t", "Ninguna escritura repetida ni perdida (por el túnel)", FALLO, "no se pudo leer lo que recibió el servidor")
    else:
        cuenta = {o["clave"]: recibidas.get(o["clave"], 0) for o in ops}
        duplicadas = {k: n for k, n in cuenta.items() if n > 1}
        perdidas = [o["clave"] for o in conf if cuenta[o["clave"]] == 0]
        inc_llegaron = sum(1 for o in inc if cuenta[o["clave"]] == 1)
        punto("F8t", "Ninguna escritura repetida ni perdida (por el túnel)", OK if not duplicadas and not perdidas else FALLO,
              f"duplicadas: {len(duplicadas)}, confirmadas que no constan: {len(perdidas)}; de las {len(inc)} inciertas, "
              f"{inc_llegaron} sí habían llegado y {len(inc) - inc_llegaron} no (ninguna se repitió)",
              {"duplicadas": duplicadas, "perdidas": perdidas, "inciertas_que_llegaron": inc_llegaron})

    # F9t: qué le pasó a la pestaña
    if navegador:
        time.sleep(5)
        try:
            r = pedir(f"{base}/session-report?sid={sid}")[1] or {}
            tramos = [dict(s, ip=enmascarar(s["ip"])) for s in r.get("source_ips", [])]
            vive = (r.get("last_beat_age_s") or 999) < 6
            punto("F9t", "Comportamiento de la sesión del navegador (por el túnel)", OK if vive else FALLO,
                  f"hueco máximo {r.get('max_gap_s')} s, recargas de página {r.get('page_reloads')}, {len(tramos)} tramo(s) de IP "
                  f"vista por el servidor; {'sigue latiendo' if vive else 'dejó de latir'}",
                  {"huecos": r.get("gaps"), "tramos_ip": tramos, "recargas": r.get("page_reloads"), "latidos": r.get("beats")})
        except (OSError, ValueError) as e:
            punto("F9t", "Comportamiento de la sesión del navegador (por el túnel)", FALLO, f"sin informe ({type(e).__name__})")
    else:
        punto("F9t", "Comportamiento de la sesión del navegador (por el túnel)", OMITIDO, "--sin-navegador")
    return _cerrar(rep, out)


def _cerrar(rep: dict, out: Path) -> dict:
    fallos = [p["id"] for p in rep["puntos"] if p["estado"] == FALLO]
    rep["resultado"] = "CON FALLOS: " + ", ".join(fallos) if fallos else "SIN FALLOS"
    rep["aviso"] = ("Resultado válido SOLO para tráfico que viaja por el túnel Tailscale. No demuestra la continuidad de una "
                    "sesión contra un portal de internet ordinario ni aprueba F4, F5, F8 o F9.")
    (out / "continuidad_tunel.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), "utf-8")
    lineas = [f"# Continuidad por túnel · {rep['inicio']}", "", f"- Tipo de evidencia: **{rep['tipo_de_evidencia']}**",
              f"- Resultado: **{rep['resultado']}**", f"- {rep['aviso']}", "", "| Punto | Comprobación | Estado | Detalle |",
              "|---|---|---|---|"]
    lineas += [f"| {p['id']} | {p['titulo']} | {p['estado']} | {p['detalle']} |" for p in rep["puntos"]]
    (out / "continuidad_tunel.md").write_text("\n".join(lineas) + "\n", "utf-8")
    print(f"\nResultado: {rep['resultado']}\n{rep['aviso']}\nInforme: {out / 'continuidad_tunel.md'}", flush=True)
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lab-url")
    ap.add_argument("--out")
    ap.add_argument("--pasos", type=int, default=90)
    ap.add_argument("--sin-navegador", action="store_true")
    a = ap.parse_args(argv)
    url = a.lab_url
    if not url:
        print("Escribe la dirección del servidor de validación tal como la muestra el otro equipo:")
        print("  http://100.x.y.z:8770/<clave>   (la clave está en clave.txt de ese equipo; no la pegues en chats)")
        url = input("Dirección: ").strip()
    out = Path(a.out or Path.home() / "cauce-lab-e13" / "informes" / ("tunel-" + time.strftime("%Y%m%d-%H%M%S")))
    rep = ejecutar(url, out, pasos=a.pasos, navegador=not a.sin_navegador)
    return 0 if rep["resultado"] == "SIN FALLOS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
