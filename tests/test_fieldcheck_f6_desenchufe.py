"""Incidencia F6 de la primera prueba física (MSI, 28-11-2026).

Al quitar el cable USB del Samsung, el motor marcó «Ethernet 2» DOWN y 0,3 s después lo retiró del inventario.
El validador solo buscaba DOWN cada 0,5 s, vio UNKNOWN y declaró «no se detectó la caída». Estas pruebas fijan la
corrección sin relajar el criterio: cuenta DOWN o la retirada del adaptador; UNKNOWN con el adaptador presente NO.
"""
import tempfile
import unittest

from helpers import sim_engine  # noqa: F401  (añade la raíz al path)

from cauce.fieldcheck import _caida, run_sin_servidor
from cauce.models import Health


class _Salud:
    def __init__(self, estado):
        self.estado = estado

    def state_of(self, _cid):
        return self.estado


class _Motor:
    def __init__(self, estado, presente):
        self.health = _Salud(estado)
        self._presente = presente

    def connection(self, _cid):
        return object() if self._presente else None


class CaidaTest(unittest.TestCase):
    def test_down_cuenta(self):
        self.assertEqual(_caida(_Motor(Health.DOWN, True), "x", Health), "caída")

    def test_adaptador_retirado_cuenta(self):
        # lo que pasó en la MSI: tras DOWN, el adaptador desaparece y la salud queda UNKNOWN
        self.assertEqual(_caida(_Motor(Health.UNKNOWN, False), "x", Health), "adaptador retirado")

    def test_unknown_con_adaptador_presente_no_cuenta(self):
        self.assertIsNone(_caida(_Motor(Health.UNKNOWN, True), "x", Health))

    def test_sano_o_degradado_no_cuenta(self):
        for h in (Health.HEALTHY, Health.DEGRADED):
            self.assertIsNone(_caida(_Motor(h, True), "x", Health))


class GuionDesenchufeTest(unittest.TestCase):
    def test_desenchufar_el_principal_aprueba_f6_y_f7(self):
        with tempfile.TemporaryDirectory() as d:
            res = run_sin_servidor("destino.example:443", d, simulate=True, ask=lambda _m: None, desenchufar=True)
        c = {x["id"]: x for x in res["checks"]}
        self.assertEqual(c["F6"]["status"], "ok", c["F6"])
        self.assertIn(c["F6"]["evidence"]["como"], ("caída", "adaptador retirado"))
        self.assertTrue(c["F6"]["evidence"]["still_healthy"])
        self.assertEqual(c["F7"]["status"], "ok", c["F7"])
        self.assertIn("SIMULADA", res["evidence_type"])


if __name__ == "__main__":
    unittest.main()
