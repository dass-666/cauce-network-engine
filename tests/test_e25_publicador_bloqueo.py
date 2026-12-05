"""E25 · El publicador de nodos no se cae si Windows niega momentáneamente reemplazar un archivo.

Caso real (E14, 04-12-2026 21:58): os.replace(nodos_remotos.json.tmp -> nodos_remotos.json) dio PermissionError
(WinError 5) mientras otro proceso leía el destino; la excepción no se capturaba y el publicador terminó, dejando los
nodos «sin actualizar» en Conexiones y en Jornada.
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_e20_nodos_remotos import NP, TOKEN, _pub  # noqa: E402

WINDOWS = os.name == "nt"


class EscrituraConDestinoAbiertoTest(unittest.TestCase):
    @unittest.skipUnless(WINDOWS, "el bloqueo por archivo abierto es propio de Windows")
    def test_windows_niega_el_reemplazo_mientras_el_destino_esta_abierto(self):
        """Comprueba el mecanismo que tumbó a E14: con el destino abierto por otro, os.replace falla."""
        d = tempfile.mkdtemp()
        dest, tmp = os.path.join(d, "x.json"), os.path.join(d, "x.json.tmp")
        for p in (dest, tmp):
            with open(p, "w") as fh:
                fh.write("{}")
        with open(dest):
            with self.assertRaises(PermissionError):
                os.replace(tmp, dest)

    @unittest.skipUnless(WINDOWS, "el bloqueo por archivo abierto es propio de Windows")
    def test_escribe_cuando_el_lector_suelta_el_archivo(self):
        d = tempfile.mkdtemp()
        dest = os.path.join(d, "nodos_remotos.json")
        NP.Publicador._write(dest, {"v": 1})
        fh = open(dest)
        threading.Timer(0.3, fh.close).start()       # un lector que tarda 0,3 s en soltarlo
        NP.Publicador._write(dest, {"v": 2})
        with open(dest, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"v": 2})

    def test_bloqueo_persistente_no_para_al_publicador(self):
        pub, co, clk, d = _pub()
        co.registry.add("nodo-a", "http://100.64.0.9:8790", TOKEN)
        pub.tick()
        antes = pub.errors
        with mock.patch.object(NP.os, "replace", side_effect=PermissionError(13, "Acceso denegado")), \
                mock.patch.object(NP.time, "sleep"):
            clk.t += 10
            pub.tick()                               # antes: la excepción salía de tick() y terminaba el proceso
        self.assertGreater(pub.errors, antes)
        self.assertIn("PermissionError", pub.last_error)
        clk.t += 10
        pub.tick()                                   # liberado el archivo, vuelve a publicar
        with open(os.path.join(d, "nodos_remotos.json"), encoding="utf-8") as f:
            self.assertEqual([n["id"] for n in json.load(f)["nodes"]], ["nodo-a"])

    def test_otros_errores_de_escritura_no_se_reintentan(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(NP.os, "replace", side_effect=FileNotFoundError(2, "no existe")) as rep:
            with self.assertRaises(FileNotFoundError):
                NP.Publicador._write(os.path.join(d, "y.json"), {})
        self.assertEqual(rep.call_count, 1)


class ArranqueDelAgenteTest(unittest.TestCase):
    """E25 · Validación G: la hora de arranque del PROCESO agente (no la hora desde la que el nodo cuenta como disponible)."""

    def test_arranque_del_agente_desde_su_tiempo_vivo(self):
        from cauce import nodos_remotos as NR
        pub, co, clk, d = _pub()
        co.registry.add("nodo-a", "http://100.64.0.9:8790", TOKEN)
        base = co.check
        co.check = lambda nid: dict(base(nid), info={"uptime_s": 90.0})
        pub.tick()
        v = NR.status_view(d, clk())
        self.assertEqual(v["nodes"][0]["agent_started_at"], round(clk() - 90.0, 1))
        # el agente se reinicia: su tiempo vivo vuelve a empezar y la hora de arranque cambia
        clk.t += NP.CHECK_S + 1
        co.check = lambda nid: dict(base(nid), info={"uptime_s": 2.0})
        pub.tick()
        self.assertEqual(NR.status_view(d, clk())["nodes"][0]["agent_started_at"], round(clk() - 2.0, 1))

    def test_agente_que_no_lo_informa_queda_sin_hora(self):
        from cauce import nodos_remotos as NR
        pub, co, clk, d = _pub()
        co.registry.add("nodo-a", "http://100.64.0.9:8790", TOKEN)
        pub.tick()
        self.assertIsNone(NR.status_view(d, clk())["nodes"][0]["agent_started_at"])


if __name__ == "__main__":
    unittest.main()
