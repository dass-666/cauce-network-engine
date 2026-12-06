"""E31.1 (MSI) · La comprobación de puertos forma parte del INSTALADOR y de las pruebas de aceptación.

- candidata.ps1 ejecuta comprobar_puertos.py antes de nada (también con -Simular) y falla cerrado;
- tras instalar revisa ejecutar.cmd y la configuración generada, sin confundir el código clonado (CI, documentación,
  .bat de los repositorios) con la configuración de la candidata;
- las pruebas contra una instalación (comun_e14 / medir_e14) usan SUS puertos y nunca los de E14.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts" / "distribucion"))
import comprobar_puertos as CP  # noqa: E402
import puertos as P  # noqa: E402


class InstaladorTest(unittest.TestCase):
    def setUp(self):
        self.t = (RAIZ / "scripts" / "e14" / "paquete" / "candidata.ps1").read_bytes().decode("utf-8-sig").replace("\r\n", "\n")

    def test_comprueba_los_puertos_antes_de_simular_y_de_instalar(self):
        self.assertLess(self.t.index("    ComprobarPuertosAntes\n"), self.t.index("SIMULACIÓN: no se ha creado"))
        self.assertLess(self.t.index("SIMULACIÓN: no se ha creado"), self.t.index("    PrepararClon $clon2"))

    def test_falla_cerrado(self):
        self.assertIn("falta $f en el paquete: no se pueden comprobar los puertos", self.t)
        self.assertIn("puertos de la candidata RECHAZADOS", self.t)
        self.assertIn("'--raiz', $raiz", self.t)

    def test_revisa_lo_instalado_y_la_simulacion_no_deja_nada(self):
        self.assertIn("ComprobarPuertos $clon2 $dest", self.t)
        self.assertIn("finally { if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp", self.t)


class UrlsCruzadasTest(unittest.TestCase):
    def _ajenos(self):
        aj = {}
        for n, ps in P.INSTALACIONES.items():
            if n != "candidata E30":
                for k, v in ps.items():
                    aj.setdefault(v, []).append(n)
        return aj

    def test_el_codigo_clonado_no_cuenta_y_la_configuracion_si(self):
        propios = set(P.INSTALACIONES["candidata E30"].values())
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            lab = d / "cauce-lab-e14"
            (lab / "monitor").mkdir(parents=True)
            (lab / "datos" / "monitor").mkdir(parents=True)
            (d / "ne-src" / ".github").mkdir(parents=True)
            (lab / "estado.json").write_text(json.dumps({"ne": f"http://127.0.0.1:{P.INSTALACIONES['candidata E30']['network_engine']}"}), "utf-8")
            (lab / "monitor" / "iniciar.bat").write_text("start http://127.0.0.1:8200/", "utf-8")       # código de Monitor
            (d / "ne-src" / ".github" / "ci.yml").write_text("url: http://127.0.0.1:8400", "utf-8")      # CI del repo
            malas, _ = CP.urls_cruzadas(d, propios, self._ajenos())
            self.assertEqual(malas, [])
            (lab / "datos" / "monitor" / "config.json").write_text(json.dumps({"ne": "http://127.0.0.1:9380"}), "utf-8")
            (d / "ejecutar.cmd").write_text('start http://127.0.0.1:8600/\r\n', "utf-8")
            malas, _ = CP.urls_cruzadas(d, propios, self._ajenos())
            self.assertEqual(len(malas), 2, malas)
            self.assertTrue(any("9380" in m for m in malas) and any("8600" in m for m in malas), malas)


class PruebasSobreLaInstalacionTest(unittest.TestCase):
    COD = ("import sys; sys.path.insert(0, sys.argv[1]); import comun_e14 as K; "
           "print(K.M, K.F, K.P, K.PUERTOS['portal_citas'])")

    def _correr(self, lab, **env):
        base = {k: v for k, v in os.environ.items() if k not in ("CAUCE_E10_DESPLAZAMIENTO", "CAUCE_E14_PUERTO_CITAS")}
        return subprocess.run([sys.executable, "-c", self.COD, str(RAIZ / "scripts" / "e14" / "pruebas")],
                              capture_output=True, text=True, env=dict(base, CAUCE_E14_LAB=lab, **env))

    def test_usan_los_puertos_de_la_candidata(self):
        c = P.INSTALACIONES["candidata E30"]
        with tempfile.TemporaryDirectory() as d:
            r = self._correr(d, CAUCE_E10_DESPLAZAMIENTO=str(P.DESPLAZAMIENTOS["candidata E30"]),
                             CAUCE_E14_PUERTO_CITAS=str(P.PUERTO_CITAS_E30))
            self.assertEqual(r.stdout.split(), [f"http://127.0.0.1:{c['monitor']}", f"http://127.0.0.1:{c['forms']}",
                                                f"http://127.0.0.1:{c['portal_propio']}", str(c["portal_citas"])], r.stderr)

    def test_una_carpeta_que_no_es_e14_nunca_habla_con_e14(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertNotEqual(self._correr(d).returncode, 0)
            self.assertNotEqual(self._correr(d, CAUCE_E10_DESPLAZAMIENTO="600").returncode, 0)


if __name__ == "__main__":
    unittest.main()
