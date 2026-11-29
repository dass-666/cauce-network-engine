"""Cauce E14 · Relé TCP con fallos programables (laboratorio PROPIO, solo 127.0.0.1). SIMULACIÓN, no prueba física.

Se coloca entre un cliente (Forms, el motor, un navegador) y un servidor propio de laboratorio (portal propio,
`cauce labserver`, Network Engine) para reproducir, de forma repetible, lo que hace una red real cuando falla:

  normal          reenvía sin tocar nada
  latencia        retrasa cada tramo N ms (en los dos sentidos)
  perdida         corta una fracción de las conexiones nuevas (p entre 0 y 1) antes de entregar nada: equivale, para
                  una aplicación, a la pérdida de paquetes que agota el intento de conexión
  caida           no acepta nada: cada conexión se cierra al instante (enlace caído / servicio caído)
  agujero         acepta y no reenvía ni responde (el cliente espera hasta su plazo: enlace que «se traga» el tráfico)
  cortar_respuesta entrega la petición ENTERA al servidor y corta al cliente tras B bytes de respuesta (0 = sin
                  respuesta): el servidor recibió, el cliente no sabe → operación incierta
  cortar_peticion corta tras B bytes de la petición del cliente (el servidor recibe una petición incompleta)

Los modos se cambian en caliente por su API de control (otro puerto, solo loopback): POST /modo {"modo": ..., ...},
GET /estado, POST /cortar_ahora (cierra las conexiones abiertas: interrupción a mitad de operación).
Reglas: solo reenvía a 127.0.0.1 (destino fijo al arrancar); no guarda contenido, solo cuentas y tamaños.

Uso: python rele_caos.py --escucha 9370 --destino 9371 --control 9372
"""
from __future__ import annotations

import argparse
import json
import os
import random
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODOS = ("normal", "latencia", "perdida", "caida", "agujero", "cortar_respuesta", "cortar_peticion")


class Rele:
    def __init__(self, escucha: int, destino: int, semilla: int = 14):
        self.destino = destino
        self.cfg = {"modo": "normal", "ms": 0, "p": 0.0, "bytes": 0, "veces": None}
        self.lock = threading.Lock()
        self.rnd = random.Random(semilla)
        self.abiertas: set[socket.socket] = set()
        self.cuentas = {"conexiones": 0, "cortadas_al_entrar": 0, "en_agujero": 0, "respuestas_cortadas": 0,
                        "peticiones_cortadas": 0, "bytes_ida": 0, "bytes_vuelta": 0, "cortes_manuales": 0}
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.bind(("127.0.0.1", escucha))
        self.srv.listen(128)
        self.puerto = self.srv.getsockname()[1]
        self.vivo = True
        threading.Thread(target=self._aceptar, daemon=True, name="rele-aceptar").start()

    # ------------------------------------------------------------------ control
    def modo(self, modo: str = "normal", ms: int = 0, p: float = 0.0, bytes_: int = 0, veces: int | None = None) -> dict:
        if modo not in MODOS:
            raise ValueError(f"modo desconocido: {modo}")
        with self.lock:
            self.cfg = {"modo": modo, "ms": max(0, int(ms)), "p": min(1.0, max(0.0, float(p))), "bytes": max(0, int(bytes_)),
                        "veces": None if veces is None else max(0, int(veces))}
        return self.estado()

    def estado(self) -> dict:
        with self.lock:
            return {**self.cfg, "destino": self.destino, "puerto": self.puerto, "abiertas": len(self.abiertas), **self.cuentas}

    def cortar_ahora(self) -> int:
        with self.lock:
            socks = list(self.abiertas)
            self.cuentas["cortes_manuales"] += 1
        for s in socks:
            self._cerrar(s)
        return len(socks)

    def cerrar(self) -> None:
        self.vivo = False
        try:
            self.srv.close()
        except OSError:
            pass
        self.cortar_ahora()

    # ------------------------------------------------------------------ datos
    @staticmethod
    def _cerrar(s: socket.socket) -> None:
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH" if os.name == "nt" else "ii", 1, 0))  # RST
        except OSError:
            pass
        try:
            s.close()
        except OSError:
            pass

    def _tomar(self) -> dict:
        """La configuración que aplica a ESTA conexión; consume una de las `veces` (después vuelve a normal)."""
        with self.lock:
            c = dict(self.cfg)
            if c["modo"] != "normal" and c["veces"] is not None:
                if c["veces"] <= 0:
                    self.cfg = {"modo": "normal", "ms": 0, "p": 0.0, "bytes": 0, "veces": None}
                    return dict(self.cfg)
                self.cfg["veces"] = c["veces"] - 1
            return c

    def _aceptar(self) -> None:
        while self.vivo:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._atender, args=(c,), daemon=True).start()

    def _atender(self, c: socket.socket) -> None:
        cfg = self._tomar()
        with self.lock:
            self.cuentas["conexiones"] += 1
        modo = cfg["modo"]
        if modo == "caida" or (modo == "perdida" and self.rnd.random() < cfg["p"]):
            with self.lock:
                self.cuentas["cortadas_al_entrar"] += 1
            return self._cerrar(c)
        with self.lock:
            self.abiertas.add(c)
        s = None
        try:
            if modo == "agujero":
                with self.lock:
                    self.cuentas["en_agujero"] += 1
                c.settimeout(600)
                while c.recv(65536):
                    pass
                return
            s = socket.create_connection(("127.0.0.1", self.destino), timeout=10)
            with self.lock:
                self.abiertas.add(s)
            t = threading.Thread(target=self._bombear, args=(c, s, "ida", cfg), daemon=True)
            t.start()
            self._bombear(s, c, "vuelta", cfg)
            t.join(5)
        except OSError:
            pass
        finally:
            for x in (c, s):
                if x is not None:
                    with self.lock:
                        self.abiertas.discard(x)
                    self._cerrar(x)

    def _bombear(self, origen: socket.socket, destino: socket.socket, sentido: str, cfg: dict) -> None:
        enviados = 0
        limite = cfg["bytes"] if (cfg["modo"] == "cortar_respuesta" and sentido == "vuelta") or \
            (cfg["modo"] == "cortar_peticion" and sentido == "ida") else None
        try:
            while True:
                datos = origen.recv(65536)
                if not datos:
                    try:
                        destino.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    return
                if cfg["modo"] == "latencia" and cfg["ms"]:
                    time.sleep(cfg["ms"] / 1000.0)
                if limite is not None:
                    resto = limite - enviados
                    if resto > 0:
                        destino.sendall(datos[:resto])
                    enviados += len(datos)
                    if enviados >= limite:
                        with self.lock:
                            self.cuentas["respuestas_cortadas" if sentido == "vuelta" else "peticiones_cortadas"] += 1
                        if sentido == "vuelta":
                            # el servidor ya recibió y procesó; al cliente se le corta en seco
                            self._cerrar(destino)
                        else:
                            self._cerrar(origen)
                            self._cerrar(destino)
                        return
                    continue
                destino.sendall(datos)
                enviados += len(datos)
                with self.lock:
                    self.cuentas["bytes_" + sentido] += len(datos)
        except OSError:
            return


def servir_control(rele: Rele, puerto: int) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, st, obj):
            b = json.dumps(obj).encode()
            self.send_response(st)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            return self._json(200, rele.estado()) if self.path == "/estado" else self._json(404, {})

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._json(400, {"error": "json"})
            if self.path == "/modo":
                try:
                    return self._json(200, rele.modo(body.get("modo", "normal"), body.get("ms", 0), body.get("p", 0.0),
                                                     body.get("bytes", 0), body.get("veces")))
                except (ValueError, TypeError) as e:
                    return self._json(400, {"error": str(e)})
            if self.path == "/cortar_ahora":
                return self._json(200, {"cortadas": rele.cortar_ahora()})
            return self._json(404, {})

    srv = ThreadingHTTPServer(("127.0.0.1", puerto), H)
    threading.Thread(target=srv.serve_forever, daemon=True, name="rele-control").start()
    return srv


def main() -> int:
    ap = argparse.ArgumentParser(description="Relé TCP con fallos programables (laboratorio propio, 127.0.0.1)")
    ap.add_argument("--escucha", type=int, required=True)
    ap.add_argument("--destino", type=int, required=True)
    ap.add_argument("--control", type=int, required=True)
    a = ap.parse_args()
    rele = Rele(a.escucha, a.destino)
    servir_control(rele, a.control)
    print(f"RELE 127.0.0.1:{rele.puerto} -> 127.0.0.1:{a.destino} · control 127.0.0.1:{a.control}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        rele.cerrar()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
