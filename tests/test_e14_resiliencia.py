"""E14 · Laboratorio de resiliencia de red (SIMULACIÓN): el relé de fallos y la regla «incierta no se repite a ciegas».

Solo 127.0.0.1 y el servidor de validación propio. Lo que demuestran: con respuestas perdidas, peticiones cortadas,
caídas y cortes a mitad de serie, ninguna escritura consta dos veces ni se pierde; sin clave de idempotencia, una
respuesta perdida deja la operación incierta y no se repite. No demuestran nada físico."""
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
sys.path.insert(0, str(RAIZ / "scripts" / "e14" / "resiliencia"))
import resiliencia_red_e14 as R  # noqa: E402
from rele_caos import MODOS, Rele, servir_control  # noqa: E402
from cauce.labserver import LabServer  # noqa: E402

ABRIDOR = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ReleDeFallos(unittest.TestCase):
    def setUp(self):
        self.srv = LabServer(port=0).start()
        self.srv.httpd.handle_error = lambda *a: None
        self.rele = Rele(0, self.srv.port)
        self.base = f"http://127.0.0.1:{self.rele.puerto}"

    def tearDown(self):
        self.rele.cerrar()
        self.srv.httpd.shutdown()
        self.srv.httpd.server_close()

    def _ok(self) -> bool:
        with ABRIDOR.open(self.base + "/ok", timeout=3) as r:
            return r.status == 200

    def test_normal_reenvia_y_caida_corta(self):
        self.assertTrue(self._ok())
        self.rele.modo("caida")
        with self.assertRaises(OSError):
            self._ok()
        self.rele.modo("normal")
        self.assertTrue(self._ok())
        self.assertGreaterEqual(self.rele.estado()["cortadas_al_entrar"], 1)

    def test_cortar_respuesta_entrega_la_peticion_y_el_cliente_no_recibe_nada(self):
        self.rele.modo("cortar_respuesta", bytes_=0, veces=1)
        req = urllib.request.Request(self.base + "/write", method="POST", data=b"{}", headers={"Idempotency-Key": "k1"})
        with self.assertRaises((OSError, ValueError)):
            ABRIDOR.open(req, timeout=3).read()
        time.sleep(0.2)
        self.assertEqual(self.srv.writes.get("k1"), 1)                 # el servidor SÍ la recibió
        self.assertEqual(self.rele.estado()["modo"], "cortar_respuesta")
        self.assertTrue(self._ok())                                    # consumida la vez: vuelve a normal
        self.assertEqual(self.rele.estado()["modo"], "normal")

    def test_cortar_peticion_no_llega_entera_al_servidor(self):
        self.rele.modo("cortar_peticion", bytes_=30, veces=1)
        req = urllib.request.Request(self.base + "/write", method="POST", data=b"{}", headers={"Idempotency-Key": "k2"})
        with self.assertRaises((OSError, ValueError)):
            ABRIDOR.open(req, timeout=3).read()
        time.sleep(0.2)
        self.assertNotIn("k2", self.srv.writes)

    def test_modo_desconocido_se_rechaza_y_el_control_solo_escucha_en_loopback(self):
        with self.assertRaises(ValueError):
            self.rele.modo("inventado")
        ctl = servir_control(self.rele, 0)
        try:
            self.assertEqual(ctl.server_address[0], "127.0.0.1")
            self.assertIn("agujero", MODOS)
        finally:
            ctl.shutdown()
            ctl.server_close()


class ReglaDeLasInciertas(unittest.TestCase):
    def test_respuesta_perdida_peticion_cortada_y_caida_sin_duplicar_ni_perder(self):
        def caer(rele):
            time.sleep(0.15)
            rele.modo("caida")
            rele.cortar_ahora()
            time.sleep(0.6)
            rele.modo("normal")
        for r in (R.escenario("T6", "respuesta perdida", 12, lambda x: x.modo("cortar_respuesta", bytes_=0, veces=6)),
                  R.escenario("T8", "petición cortada", 12, lambda x: x.modo("cortar_peticion", bytes_=30, veces=6)),
                  R.escenario("T4", "caída y vuelta", 16, lambda x: None, durante=caer)):
            self.assertTrue(r["ok"], r)
            self.assertEqual((r["duplicadas"], r["perdidas"], r["sin_cerrar"]), (0, 0, 0), r)
        # con la respuesta perdida NO hubo reenvíos: un intento por operación
        self.assertEqual(R.escenario("T6b", "respuesta perdida", 10, lambda x: x.modo("cortar_respuesta", bytes_=0))["intentos_totales"], 10)

    def test_sin_clave_de_idempotencia_queda_incierta_y_no_se_repite(self):
        r = R.sin_clave()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["recibidas_por_el_servidor"], 6)


if __name__ == "__main__":
    unittest.main()
