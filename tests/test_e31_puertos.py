"""E31.1 · regresión de los dos defectos hallados en P2 (06-12, MSI):
  D1  +600 dejaba cuatro puertos en 9400–9499, rango que los filtros de E13/E14 reservan a la cuenta aislada
      (WinError 10013 aunque nadie escuchara): la comprobación de P0 solo miraba si había alguien escuchando.
  D2  lab.py convertía en 0, EN SILENCIO, un desplazamiento fuera de 0–500: los motores iban a los puertos base."""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parents[1]
for d in ("distribucion", "laboratorio_integrado", "e14"):
    sys.path.insert(0, str(RAIZ / "scripts" / d))
import comprobar_puertos as CP  # noqa: E402
import lab  # noqa: E402
import puertos as P  # noqa: E402


class D2DesplazamientoInvalidoTest(unittest.TestCase):
    def _con(self, valor):
        return mock.patch.dict(os.environ, {"CAUCE_LAB_DESPLAZAMIENTO_PUERTOS": valor})

    def test_fuera_de_rango_o_no_entero_impide_el_arranque(self):
        for v in ("600", "501", "-1", "abc", "1.5"):
            with self._con(v), self.assertRaises(lab.DesplazamientoInvalido, msg=v):
                lab.desplazamiento_puertos()

    def test_valores_validos(self):
        for v, esperado in (("0", 0), ("", 0), ("150", 150), ("500", 500)):
            with self._con(v):
                self.assertEqual(lab.desplazamiento_puertos(), esperado, v)

    def test_el_tope_es_el_mismo_en_lab_y_en_la_tabla_de_puertos(self):
        self.assertEqual(lab.DESPLAZAMIENTO_MAX, P.DESPLAZAMIENTO_MAX)


class D1RangoReservadoTest(unittest.TestCase):
    def test_la_candidata_del_manifiesto_no_toca_el_rango_reservado_ni_otra_instalacion(self):
        decl = CP.puertos_declarados(P.DESPLAZAMIENTOS["candidata E30"], P.PUERTO_CITAS_E30)
        lo, hi = P.RESERVADO_WFP
        self.assertEqual([k for k, v in decl.items() if lo <= v <= hi], [])
        self.assertEqual(P.no_declaradas(), [])
        res = CP.comprobar(P.DESPLAZAMIENTOS["candidata E30"], P.PUERTO_CITAS_E30, RAIZ, None, probar_sockets=False)
        self.assertEqual([x["nombre"] for x in res if x["estado"] != "PASA"], [])

    def test_el_antiguo_600_se_rechaza(self):
        res = CP.comprobar(600, 9475, RAIZ, None, probar_sockets=False)
        self.assertEqual(res[0]["estado"], "FALLA")                    # 600 > 500: ya no se convierte en 0

    def test_un_puerto_dentro_del_rango_reservado_se_rechaza(self):
        res = CP.comprobar(150, 9475, RAIZ, None, probar_sockets=False)  # citas en 9475
        malo = [x for x in res if x["estado"] == "FALLA"]
        self.assertTrue(any(x["nombre"].startswith("3 ") for x in malo), res)

    def test_coincidencia_con_e14_se_rechaza(self):
        res = CP.comprobar(500, 9025, RAIZ, None, probar_sockets=False)  # +500 = puertos de E14
        self.assertTrue(any(x["nombre"].startswith("4 ") and x["estado"] == "FALLA" for x in res), res)

    def test_discrepancia_entre_declarado_y_motores_se_rechaza(self):
        with mock.patch.object(CP, "puertos_de_los_motores",
                               return_value={"monitor": 8100, "forms": 9015, "network_engine": 9030, "portal_propio": 9020,
                                             "portal_citas": 9025}):
            res = CP.comprobar(150, 9025, RAIZ, None, probar_sockets=False)
        self.assertTrue(any(x["nombre"].startswith("2b") and x["estado"] == "FALLA" for x in res), res)

    def test_sin_raiz_no_se_da_por_aprobado(self):
        res = CP.comprobar(150, 9025, None, None, probar_sockets=False)
        self.assertTrue(any(x["estado"] == "PENDIENTE" for x in res))


class CapacidadRealTest(unittest.TestCase):
    def test_libre_y_ocupado(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        self.addCleanup(s.close)
        self.assertEqual(CP.capacidad(s.getsockname()[1])[0], "ocupado")
        t = socket.socket()
        t.bind(("127.0.0.1", 0))
        libre = t.getsockname()[1]
        t.close()
        self.assertEqual(CP.capacidad(libre)[0], "libre")

    def test_denegado_se_distingue_de_ocupado(self):
        import errno
        for codigo, esperado in ((10013, "denegado"), (errno.EACCES, "denegado"), (10048, "ocupado"),
                                 (errno.EADDRINUSE, "ocupado")):      # errno.EADDRINUSE vale 10048 en Windows y 98 en Linux
            e = OSError(codigo, "x")
            with mock.patch("socket.socket") as S:
                S.return_value.bind.side_effect = e
                self.assertEqual(CP.capacidad(9465)[0], esperado, codigo)

    def test_no_se_hace_ninguna_solicitud_http(self):
        fuente = (RAIZ / "scripts" / "distribucion" / "comprobar_puertos.py").read_text("utf-8")
        for prohibido in ("urllib", "requests", "http.client", "connect(", "connect_ex"):
            self.assertNotIn(prohibido, fuente.split('"""', 2)[2], prohibido)


class UrlsCruzadasTest(unittest.TestCase):
    def test_url_hacia_e14_se_detecta_y_la_propia_no(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "ok.json").write_text(json.dumps({"u": "http://127.0.0.1:9030/x"}), "utf-8")
            (d / "mal.env").write_text("URL=http://127.0.0.1:9380/api", "utf-8")
            (d / ".venv").mkdir()
            (d / ".venv" / "x.json").write_text("127.0.0.1:9380", "utf-8")
            ajenos = {v: [n] for n, ps in P.INSTALACIONES.items() if n != "candidata E30" for v in ps.values()}
            malas, n = CP.urls_cruzadas(d, {9030}, ajenos)
        self.assertEqual(len(malas), 1)
        self.assertIn("mal.env", malas[0])


class GuardiaDeIniciarTest(unittest.TestCase):
    def test_una_instalacion_paralela_con_desplazamiento_invalido_no_arranca(self):
        import e14
        with mock.patch.dict(os.environ, {"CAUCE_E14_SIN_AISLAR": "1", "CAUCE_E10_DESPLAZAMIENTO": "600"}):
            self.assertIn("puertos", e14._puertos_de_la_candidata())
        with mock.patch.dict(os.environ, {"CAUCE_E10_DESPLAZAMIENTO": "600"}):
            os.environ.pop("CAUCE_E14_SIN_AISLAR", None)
            self.assertIsNone(e14._puertos_de_la_candidata())      # E14 no se toca


class PaqueteTest(unittest.TestCase):
    def test_el_paquete_lleva_la_comprobacion_de_puertos(self):
        import crear_paquete_e14 as CPK
        for f in CPK.ARCHIVOS_PUERTOS:
            self.assertTrue((RAIZ / "scripts" / "distribucion" / f).exists(), f)
        cmd = (RAIZ / "scripts" / "e14" / "paquete" / "COMPROBAR_PUERTOS.cmd").read_bytes()
        self.assertIn("COMPROBAR_PUERTOS.cmd", CPK.ARCHIVOS_INSTALADOR)
        self.assertNotIn(b"\n", cmd.replace(b"\r\n", b""), "el .cmd debe usar CRLF")


if __name__ == "__main__":
    unittest.main()
