"""Cauce E14 · Laboratorio de resiliencia de red. SIMULACIÓN en 127.0.0.1 (no es prueba física ni continuidad por túnel).

Qué simula: un cliente que escribe con la regla de Cauce («una escritura cuyo resultado no se conoce queda INCIERTA y no
se repite; primero se pregunta al servidor qué recibió») contra el servidor de validación PROPIO (`cauce labserver`),
con un relé de fallos en medio (`rele_caos.py`). Corresponde a los puntos F4, F5, F8 y F9 del validador físico, pero
SIMULADOS: se anotan como F4s, F5s, F8s y F9s y NUNCA cuentan como F4, F5, F8 o F9 aprobados (esos exigen dos enlaces
reales con salidas distintas y un servidor en otro equipo).

Escenarios (cada uno termina preguntando al servidor: ninguna clave puede constar más de una vez, ninguna puede faltar):
  N1 normal                       N2 latencia elevada (cada tramo +700 ms)
  N3 pérdida (40 % de las conexiones se cortan antes de entregar nada)
  N4 caída y recuperación del enlace      N5 enlace que se traga el tráfico (agujero) y vuelve
  N6 el servidor recibe y la respuesta no llega (incierta de verdad)
  N7 respuesta incompleta (cortada a los 20 bytes)       N8 petición incompleta
  N9 interrupción a mitad de una serie (cortes de las conexiones abiertas mientras se escribe)
  N10 escrituras SIN clave de idempotencia con respuesta perdida: quedan inciertas y NO se repiten
  F4s/F9s sesión de navegador (Chromium sin ventana) que late cada segundo mientras el enlace cae y vuelve
Uso: python resiliencia_red_e14.py --salida CARPETA [--sin-navegador]
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(AQUI.parents[2]))
from rele_caos import Rele  # noqa: E402
from cauce.labserver import LabServer  # noqa: E402

ABRIDOR = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Cliente:
    """Escritor con la regla de Cauce. Estados de cada operación: confirmada | incierta | no_recibida (lista para un
    único reintento) | sin_clave_incierta (no se repite nunca sola)."""

    def __init__(self, base: str, plazo: float = 2.5):
        self.base, self.plazo = base, plazo
        self.ops: dict[str, dict] = {}

    def _post(self, clave: str | None) -> bool:
        h = {"Idempotency-Key": clave} if clave else {}
        req = urllib.request.Request(self.base + "/write", method="POST", headers=h, data=b"{}")
        with ABRIDOR.open(req, timeout=self.plazo) as r:
            return r.status == 200 and json.loads(r.read() or b"null").get("ok") is True

    def recibidas(self) -> dict | None:
        try:
            with ABRIDOR.open(self.base + "/stats", timeout=self.plazo) as r:
                return json.loads(r.read() or b"null").get("writes")
        except (OSError, ValueError):
            return None

    def escribir(self, clave: str) -> str:
        op = self.ops.setdefault(clave, {"intentos": 0, "estado": "nueva"})
        op["intentos"] += 1
        try:
            op["estado"] = "confirmada" if self._post(clave) else "incierta"
        except (OSError, ValueError):
            op["estado"] = "incierta"            # no se sabe si llegó: NO se repite a ciegas
        return op["estado"]

    def conciliar(self) -> dict:
        """Pregunta al servidor qué recibió. Solo lo que consta como NO recibido se vuelve a enviar, una vez."""
        vistos = self.recibidas()
        if vistos is None:
            return {"consulta": "sin_respuesta"}
        reenviadas = 0
        for clave, op in self.ops.items():
            if op["estado"] != "incierta":
                continue
            if vistos.get(clave, 0) >= 1:
                op["estado"] = "confirmada"      # llegó: no se toca
            else:
                reenviadas += 1
                self.escribir(clave)
        return {"consulta": "ok", "reenviadas": reenviadas}

    def cerrar(self, intentos: int = 6) -> None:
        for _ in range(intentos):
            if not any(o["estado"] == "incierta" for o in self.ops.values()):
                return
            self.conciliar()
            time.sleep(0.2)


def escenario(nombre: str, titulo: str, n: int, preparar, durante=None, restaurar=True, plazo: float = 2.5) -> dict:
    srv = LabServer(port=0).start()
    srv.httpd.handle_error = lambda *a: None      # los cortes provocados no son errores del servidor
    rele = Rele(0, srv.port)
    cli = Cliente(f"http://127.0.0.1:{rele.puerto}", plazo)
    claves = [f"{nombre}-{i:03d}-{secrets.token_hex(3)}" for i in range(n)]
    t0 = time.monotonic()
    try:
        preparar(rele)
        hilo = None
        if durante:
            hilo = threading.Thread(target=durante, args=(rele,), daemon=True)
            hilo.start()
        inciertas_en_vivo = 0
        for c in claves:
            if cli.escribir(c) == "incierta":
                inciertas_en_vivo += 1
            time.sleep(0.02)
        if hilo:
            hilo.join(30)
        if restaurar:
            rele.modo("normal")
        cli.cerrar()
        vistos = dict(srv.writes)
    finally:
        est = rele.estado()
        rele.cerrar()
        srv.httpd.shutdown()
        srv.httpd.server_close()
    duplicadas = sorted(k for k in claves if vistos.get(k, 0) > 1)
    perdidas = sorted(k for k in claves if vistos.get(k, 0) == 0)
    sin_cerrar = sorted(k for k, o in cli.ops.items() if o["estado"] != "confirmada")
    r = {"id": nombre, "titulo": titulo, "operaciones": n, "inciertas_durante_el_fallo": inciertas_en_vivo,
         "duplicadas": len(duplicadas), "perdidas": len(perdidas), "sin_cerrar": len(sin_cerrar),
         "intentos_totales": sum(o["intentos"] for o in cli.ops.values()), "duracion_s": round(time.monotonic() - t0, 2),
         "rele": {k: est[k] for k in ("conexiones", "cortadas_al_entrar", "en_agujero", "respuestas_cortadas",
                                      "peticiones_cortadas", "cortes_manuales")}}
    r["ok"] = not duplicadas and not perdidas and not sin_cerrar
    return r


def sin_clave() -> dict:
    """N10: sin clave de idempotencia y con la respuesta perdida, el cliente no puede preguntar por «su» escritura:
    queda incierta para una persona y NO se repite. El servidor muestra que llegó exactamente una vez cada una."""
    srv = LabServer(port=0).start()
    srv.httpd.handle_error = lambda *a: None      # los cortes provocados no son errores del servidor
    rele = Rele(0, srv.port)
    base = f"http://127.0.0.1:{rele.puerto}"
    rele.modo("cortar_respuesta", bytes_=0)
    inciertas = 0
    try:
        for _ in range(6):
            try:
                with ABRIDOR.open(urllib.request.Request(base + "/write", method="POST", data=b"{}"), timeout=2.5):
                    pass
            except (OSError, ValueError):
                inciertas += 1                    # no se repite
            time.sleep(0.02)
        time.sleep(0.3)
        anon = {k: v for k, v in srv.writes.items() if k.startswith("anon-")}
    finally:
        rele.cerrar()
        srv.httpd.shutdown()
        srv.httpd.server_close()
    return {"id": "N10", "titulo": "sin clave de idempotencia y con la respuesta perdida: inciertas, no se repiten",
            "operaciones": 6, "inciertas_para_una_persona": inciertas, "recibidas_por_el_servidor": len(anon),
            "duplicadas": sum(1 for v in anon.values() if v > 1), "ok": inciertas == 6 and len(anon) == 6 and all(v == 1 for v in anon.values())}


def sesion_navegador(caida_s: float = 6.0) -> dict:
    """F4s/F9s: una pestaña que late cada segundo; el enlace cae `caida_s` segundos y vuelve. ¿Sigue viva sin recargar?"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"id": "F4s-F9s", "titulo": "sesión de navegador durante una caída", "omitido": "sin Playwright en este Python", "ok": None}
    srv = LabServer(port=0).start()
    srv.httpd.handle_error = lambda *a: None      # los cortes provocados no son errores del servidor
    rele = Rele(0, srv.port)
    sid = "sim-" + secrets.token_hex(4)
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch(headless=True)
            pg = b.new_page()
            pg.goto(f"http://127.0.0.1:{rele.puerto}/session?sid={sid}")
            time.sleep(4)
            antes = srv.session_report(sid)["beats"]
            rele.modo("caida")
            rele.cortar_ahora()
            time.sleep(caida_s)
            rele.modo("normal")
            time.sleep(6)
            viva = pg.evaluate("() => document.readyState") == "complete"
            b.close()
        rep = srv.session_report(sid)
    finally:
        rele.cerrar()
        srv.httpd.shutdown()
        srv.httpd.server_close()
    return {"id": "F4s-F9s", "titulo": f"sesión de navegador: el enlace cae {caida_s:.0f} s y vuelve",
            "latidos_antes": antes, "latidos_total": rep["beats"], "huecos": len(rep["gaps"]), "hueco_max_s": rep["max_gap_s"],
            "recargas_de_pagina": rep["page_reloads"], "pagina_viva": viva,
            "ok": antes >= 2 and rep["beats"] > antes and rep["page_reloads"] == 0 and viva and len(rep["gaps"]) >= 1}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--salida", required=True)
    ap.add_argument("--sin-navegador", action="store_true")
    ap.add_argument("--n", type=int, default=24)
    a = ap.parse_args()
    out = Path(a.salida)
    out.mkdir(parents=True, exist_ok=True)
    n = a.n

    def caer_y_volver(modo, espera=1.2, **kw):
        def f(rele):
            time.sleep(0.25)
            rele.modo(modo, **kw)
            rele.cortar_ahora()
            time.sleep(espera)
            rele.modo("normal")
        return f

    def cortes(rele):
        for _ in range(8):
            time.sleep(0.12)
            rele.cortar_ahora()

    res = [
        escenario("N1", "normal", n, lambda r: r.modo("normal")),
        escenario("N2", "latencia elevada (+700 ms por tramo)", 8, lambda r: r.modo("latencia", ms=700), plazo=6),
        escenario("N3", "pérdida: 40 % de las conexiones cortadas antes de entregar nada", n, lambda r: r.modo("perdida", p=0.4)),
        escenario("N4", "caída del enlace y recuperación", n, lambda r: None, durante=caer_y_volver("caida")),
        escenario("N5", "el enlace se traga el tráfico (agujero) y vuelve", 10, lambda r: None,
                  durante=caer_y_volver("agujero", espera=3.0), plazo=1.0),
        escenario("N6", "el servidor recibe y la respuesta NO llega", n, lambda r: r.modo("cortar_respuesta", bytes_=0, veces=n // 2)),
        escenario("N7", "respuesta incompleta (cortada a los 20 bytes)", n, lambda r: r.modo("cortar_respuesta", bytes_=20, veces=n // 2)),
        escenario("N8", "petición incompleta (cortada a los 30 bytes)", n, lambda r: r.modo("cortar_peticion", bytes_=30, veces=n // 2)),
        escenario("N9", "interrupción a mitad de la serie (cortes de las conexiones abiertas)", 40, lambda r: r.modo("latencia", ms=60),
                  durante=cortes),
        sin_clave(),
    ]
    res.append({"id": "F4s-F9s", "titulo": "sesión de navegador", "omitido": "--sin-navegador", "ok": None}
               if a.sin_navegador else sesion_navegador())
    for r in res:
        marca = "OMITIDO" if r["ok"] is None else ("OK" if r["ok"] else "FALLA")
        print(f"[{marca:7}] {r['id']} {r['titulo']} " + json.dumps({k: v for k, v in r.items() if k not in ('id', 'titulo', 'ok', 'rele')},
                                                                  ensure_ascii=False), flush=True)
    medidos = [r for r in res if r["ok"] is not None]
    informe = {"formato": "cauce.resiliencia_red.v1", "cuando": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "tipo_de_evidencia": "SIMULACIÓN en 127.0.0.1 (relé de fallos + servidor propio). NO es prueba física, NO es "
                                    "continuidad por Tailscale y NO aprueba F4, F5, F8 ni F9.",
               "equivalencias_simuladas": {"F4s": "F4s-F9s", "F5s": ["N1", "N2", "N9", "N10"], "F8s": "todas: duplicadas = 0 y perdidas = 0",
                                           "F9s": "F4s-F9s"},
               "escenarios": res, "veredicto": "PASA (SIMULADO)" if medidos and all(r["ok"] for r in medidos) else "FALLA",
               "equipo": os.environ.get("COMPUTERNAME")}
    (out / "resiliencia_red_e14.json").write_text(json.dumps(informe, ensure_ascii=False, indent=1), "utf-8")
    lineas = [f"# Resiliencia de red · {informe['cuando']} · {informe['veredicto']}", "", informe["tipo_de_evidencia"], ""] + [
        f"- {r['id']} {r['titulo']}: " + ("omitido" if r["ok"] is None else ("OK" if r["ok"] else "FALLA")) +
        (f" · duplicadas {r.get('duplicadas')} · perdidas {r.get('perdidas')}" if "perdidas" in r else "") for r in res]
    (out / "resiliencia_red_e14.md").write_text("\n".join(lineas) + "\n", "utf-8")
    print(informe["veredicto"])
    return 0 if informe["veredicto"].startswith("PASA") else 1


if __name__ == "__main__":
    raise SystemExit(main())
