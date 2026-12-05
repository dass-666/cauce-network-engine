"""E27 · Incorporación de un domicilio: comprobar, configurar, diagnosticar, retirar y restaurar (sin instalar nada)."""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "e27"))
import incorporar_nodo as inc  # noqa: E402

from cauce.tokens import TokenStore  # noqa: E402


class _H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class IncorporarTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/ok"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def _args(self, *extra):
        return ["--carpeta", self.d, "configurar", "--nodo", "casa-x-pc", "--domicilio", "casa-x",
                "--destino", f"eco={self.url}", "--conexion", "cable:principal:ethernet:ISP A",
                "--conexion", "tel:respaldo:tether:ISP B", "--continuidad", *extra]

    def test_comprobar_detecta_mismo_router_y_no_inventa_salida(self):
        ifs = [{"name": "Ethernet", "kind": "ethernet", "ips": ["192.168.1.10"], "gateway": "192.168.1.1"},
               {"name": "Wi-Fi", "kind": "wifi", "ips": ["192.168.1.11"], "gateway": "192.168.1.1"}]
        r = inc.comprobar(None, ifs, (None, "no_instalado"))
        self.assertEqual(r["mismo_router"], [["Ethernet", "Wi-Fi"]])
        self.assertFalse(r["listo"])
        self.assertTrue(any("Tailscale" in f for f in r["faltas"]))
        self.assertFalse({"ip_publica", "public_ip", "proveedor"} & set(json.dumps(r).split("\"")))

    def test_configurar_valida_antes_de_escribir_y_guarda_copia(self):
        self.assertEqual(inc.main(["--carpeta", self.d, "configurar", "--nodo", "x", "--domicilio", "casa-x",
                                   "--destino", f"eco={self.url}"]), 2)      # id de nodo inválido: no escribe
        self.assertFalse(os.path.exists(os.path.join(self.d, inc.CONFIG)))
        self.assertEqual(inc.main(self._args()), 0)
        self.assertEqual(inc.main(self._args()), 0)
        self.assertTrue(any(f.endswith(".anterior") for f in os.listdir(self.d)))
        cfg = json.load(open(os.path.join(self.d, inc.CONFIG), encoding="utf-8"))
        self.assertEqual([ln["provider"] for ln in cfg["links"]], ["ISP A", "ISP B"])   # declarado, no deducido

    def test_diagnosticar_mide_cada_conexion_por_su_ip(self):
        inc.main(self._args())
        a = inc.argparse.Namespace(carpeta=self.d)
        ifs = [{"name": "lo-a", "kind": "ethernet", "ips": ["127.0.0.1"]},
               {"name": "tel", "kind": "tether", "ips": []}]
        r = inc.diagnosticar(a, ifs)
        c = {x["conexion"]: x for x in r["conexiones"]}
        self.assertEqual((c["cable"]["estado"], c["cable"]["socket_salio_por_la_conexion"]), ("disponible", True))
        self.assertEqual(c["tel"]["estado"], "sin_enlace")

    def test_retirar_revoca_credenciales_y_restaurar_vuelve(self):
        inc.main(self._args())
        st = TokenStore(os.path.join(self.d, "tokens.dat"))
        rec, _ = st.create("coordinador")
        a = inc.argparse.Namespace(carpeta=self.d)
        r = inc.retirar(a)
        self.assertEqual(r["credenciales_revocadas"], [rec["id"]])
        self.assertTrue(TokenStore(os.path.join(self.d, "tokens.dat")).list()[0]["revoked_at"])
        self.assertFalse(os.path.exists(os.path.join(self.d, inc.CONFIG)))
        r = inc.restaurar(a)
        self.assertTrue(r["restaurada"])
        self.assertTrue(os.path.exists(os.path.join(self.d, inc.CONFIG)))


if __name__ == "__main__":
    unittest.main()
