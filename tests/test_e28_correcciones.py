"""E28 · Correcciones finales: cliente identificable para el servicio de salud y ramas declaradas de la candidata."""
from __future__ import annotations

import http.server
import importlib.util
import json
import os
import re
import threading
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _cargar():
    spec = importlib.util.spec_from_file_location("guardar_secreto_salud", os.path.join(RAIZ, "scripts", "e27", "guardar_secreto_salud.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class _Servidor(http.server.BaseHTTPRequestHandler):
    vistos: list = []

    def do_GET(self):
        ua = self.headers.get("User-Agent", "")
        _Servidor.vistos.append(ua)
        if ua.startswith("Python-urllib"):  # imita la regla de Cloudflare (1010)
            self.send_response(403); self.end_headers(); self.wfile.write(b"error code: 1010"); return
        cuerpo = json.dumps({"schema": "cauce.salud/1", "ok": True}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("X-Cauce-Observed-Ip", "8.8.8.8")
        self.end_headers(); self.wfile.write(cuerpo)

    def log_message(self, *a):
        pass


class UserAgent(unittest.TestCase):
    def test_peticion_lleva_agente_propio_y_no_el_de_python(self):
        m = _cargar()
        r = m.construir_peticion("https://x.workers.dev/v1/salud", "secreto-de-prueba", 1000)
        ua = r.get_header("User-agent")
        self.assertEqual(ua, m.USER_AGENT)
        self.assertNotIn("Python", ua)
        self.assertIn("CauceSalud", ua)
        self.assertTrue(r.get_header("Authorization").startswith("CauceSalud t=1000,f="))
        self.assertNotIn("secreto-de-prueba", r.get_header("Authorization"))

    def test_consulta_contra_servidor_que_rechaza_python_urllib(self):
        m = _cargar()
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Servidor)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_port}/v1/salud"
            _Servidor.vistos.clear()
            st, d, ip, err = m.consultar(url, "secreto-de-prueba")
            self.assertEqual((st, err), (200, None))
            self.assertEqual(d.get("schema"), "cauce.salud/1")
            self.assertEqual(ip, "8.8.8.8")
            self.assertTrue(_Servidor.vistos[0].startswith("CauceSaludCheck/"))
            # sin el arreglo (agente por defecto) el mismo servidor responde 403: la regresión es real
            import urllib.request
            with self.assertRaises(Exception):
                urllib.request.urlopen(url, timeout=5)
        finally:
            srv.shutdown()

    def test_error_de_red_no_filtra_nada(self):
        m = _cargar()
        st, d, ip, err = m.consultar("http://127.0.0.1:1/v1/salud", "secreto-de-prueba", timeout=1)
        self.assertEqual(st, 0)
        self.assertNotIn("secreto-de-prueba", str(err))


class VersionesE14(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(RAIZ, "scripts", "e14", "versiones_e14.json"), encoding="utf-8") as f:
            self.v = json.load(f)

    def test_ramas_declaradas_son_las_de_integracion(self):
        self.assertEqual(self.v["network_engine"]["rama"], "main")
        self.assertEqual(self.v["coordinador_nodos"]["rama"], "main")
        self.assertEqual(self.v["monitor"]["rama"], "master")

    def test_commits_son_sha_completos(self):
        for k in ("monitor", "forms", "coordinador_nodos"):
            self.assertRegex(self.v[k]["commit"], r"^[0-9a-f]{40}$", k)

    def test_ninguna_rama_de_trabajo_efimera_en_ne(self):
        for k in ("network_engine", "coordinador_nodos"):
            self.assertFalse(self.v[k]["rama"].startswith("claude/"), k)


if __name__ == "__main__":
    unittest.main()
