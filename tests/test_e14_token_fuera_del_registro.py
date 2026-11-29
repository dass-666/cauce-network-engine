"""E14 · revisión de seguridad: el arranque del motor no imprime el token de administrador (su salida va a un registro)."""
import unittest
from pathlib import Path

FUENTE = (Path(__file__).resolve().parent.parent / "cauce" / "__main__.py").read_text("utf-8")


class TokenFueraDelRegistro(unittest.TestCase):
    def test_el_arranque_no_imprime_la_direccion_con_token(self):
        lineas = [x for x in FUENTE.splitlines() if "print(" in x and "Panel:" in x]
        self.assertTrue(lineas, "falta la línea «Panel:» del arranque")
        for linea in lineas:
            self.assertNotIn("{url}", linea)
            self.assertNotIn("api.token", linea)
            self.assertNotIn("?t=", linea)


if __name__ == "__main__":
    unittest.main()
