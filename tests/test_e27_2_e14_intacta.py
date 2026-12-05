"""E27.2 · Los cambios de E27.1/E27.2 en el instalador y el portal de citas no alteran E14 (desplazamiento +500)."""
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parents[1]


def _cargar(desplazamiento):
    with mock.patch.dict(os.environ, {"CAUCE_E10_DESPLAZAMIENTO": desplazamiento}):
        sp = importlib.util.spec_from_file_location("e14_h4_" + desplazamiento, RAIZ / "scripts" / "e14" / "e14.py")
        m = importlib.util.module_from_spec(sp)
        sys.path.insert(0, str(RAIZ / "scripts" / "e10"))
        sp.loader.exec_module(m)
        return m


class E14IntactaTest(unittest.TestCase):
    def test_puerto_de_citas_de_e14_sigue_siendo_8200_y_la_paralela_usa_otro(self):
        self.assertEqual(_cargar("500").PUERTO_CITAS, 8200)
        self.assertEqual(_cargar("400").PUERTO_CITAS, 8100)

    def test_los_puertos_de_e14_no_cambian(self):
        v = __import__("json").loads((RAIZ / "scripts" / "e14" / "versiones_e14.json").read_text("utf-8"))
        self.assertEqual({k: p + 500 for k, p in v["puertos"].items() if k != "servidor_laboratorio"},
                         {"monitor": 8600, "forms": 9365, "network_engine": 9380})


if __name__ == "__main__":
    unittest.main()
