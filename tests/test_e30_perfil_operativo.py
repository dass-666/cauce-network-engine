"""E30 · T6: perfil operativo (scripts/distribucion/perfil_operativo.py). Carpetas temporales; no arranca nada."""
import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts" / "distribucion"))
import perfil_operativo as P  # noqa: E402


def _fallos(filas):
    return {x["nombre"]: x["detalle"] for x in filas if x["estado"] != "OK"}


class PerfilOperativoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.man = self.tmp / "manifiesto.json"
        shutil.copy(RAIZ / "scripts" / "distribucion" / "manifiesto.json", self.man)
        self.d = self.tmp / "operativo"
        self.dichos = []
        self.perfil = P.preparar(self.d, self.man, mostrar=self.dichos.append)

    def test_recien_preparado_pasa_y_no_guarda_secretos_en_claro(self):
        self.assertEqual(_fallos(P.comprobar(self.d)), {})
        texto = (self.d / "perfil.json").read_text("utf-8")
        env = P.entorno_monitor(self.d)
        for var in P.SECRETOS.values():
            self.assertNotIn(var, json.loads(texto)["monitor"])
            self.assertNotIn(env[var], texto)
        self.assertEqual(env["MONITOREO_ENTORNO"], "produccion")
        self.assertGreaterEqual(len(env["MONITOREO_SECRET_KEY"]), 32)
        self.assertEqual(self.perfil["puertos"], {"monitor": 8800, "forms": 9565, "network_engine": 9580})
        # la contraseña se muestra una vez al prepararla (para que el administrador pueda entrar), y nada más
        self.assertTrue(any(env["MONITOREO_ADMIN_PASSWORD"] in t for t in self.dichos))

    def test_un_secreto_copiado_en_claro_se_detecta(self):
        env = P.entorno_monitor(self.d)
        (self.d / "config" / "notas.env").write_text("MONITOREO_ADMIN_PASSWORD=" + env["MONITOREO_ADMIN_PASSWORD"])
        f = _fallos(P.comprobar(self.d))
        self.assertIn("ningún secreto en claro fuera de secretos/", f)
        self.assertIn("notas.env", f["ningún secreto en claro fuera de secretos/"])

    def test_publicador_activo_rotacion_o_manifiesto_cambiado_fallan(self):
        aut = self.d / "datos" / "network-engine" / "publicador_nodos.json"
        aut.write_text(json.dumps({"activo": True}), "utf-8")
        cfg = self.d / "config" / "network-engine.json"
        c = json.loads(cfg.read_text("utf-8"))
        c["lab"]["rotation_enabled"] = True
        cfg.write_text(json.dumps(c), "utf-8")
        self.man.write_text(self.man.read_text("utf-8").replace("E30-rc1", "E30-otro"), "utf-8")
        f = _fallos(P.comprobar(self.d))
        self.assertIn("publicador de nodos apagado", f)
        self.assertIn("Network Engine real y sin rotación", f)
        self.assertIn("identidad (manifiesto)", f)

    def test_huella_key_que_no_casa_con_el_registro_de_forms_falla(self):
        fd = self.d / "datos" / "forms"
        k = bytes(range(32))
        (fd / "huella.key").write_bytes(k)
        (fd / "operaciones.json").write_text(json.dumps({"clave_id": hashlib.sha256(k).hexdigest()[:16]}), "utf-8")
        self.assertEqual(_fallos(P.comprobar(self.d)), {})
        (fd / "huella.key").write_bytes(bytes(32))                       # otra clave: las huellas ya no casan
        self.assertIn("huella.key de Forms", _fallos(P.comprobar(self.d)))
        (fd / "huella.key").unlink()                                      # perdida con registro existente
        self.assertIn("huella.key de Forms", _fallos(P.comprobar(self.d)))

    def test_no_se_rehace_ni_se_prepara_en_una_carpeta_ocupada_o_protegida(self):
        with self.assertRaises(P.PerfilError):
            P.preparar(self.d, self.man, mostrar=lambda *_: None)
        otra = self.tmp / "otra"
        otra.mkdir()
        (otra / "algo.txt").write_text("x")
        with self.assertRaises(P.PerfilError):
            P.preparar(otra, self.man, mostrar=lambda *_: None)
        with self.assertRaises(P.PerfilError):
            P.preparar(P.PROTEGIDAS[0] / "operativo", self.man, mostrar=lambda *_: None)


if __name__ == "__main__":
    unittest.main()
