"""E27.1 · B/C separado en tres preguntas y servicio de salud propio con firma en cabecera (sin secretos en la URL).

a) disponibilidad de cada conexión, b) continuidad efectiva de las consultas autorizadas (NO exige IP públicas
distintas), c) independencia de proveedor (aparte, solo indicio). Todo con el SIMULADOR: no prueba nada físico.
"""
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from helpers import sim_engine

from cauce.continuidad import SECRETO_SALUD, ContinuidadError, firma_salud
from cauce.models import Kind
from cauce.secrets_store import write_secret
from cauce.simulator import SimLink

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECRETO = "S3cr3t0-de-prueba-" + "x" * 30
OBJ = "http://127.0.0.1:9370/v1/salud"


def _servicio_salud(secreto):
    """Mismo contrato que scripts/e27/servicio_salud/worker.js (firma HMAC del instante, ±120 s)."""
    def svc(link, req):
        a = req.headers.get("Authorization") or ""
        ok = False
        if a.startswith("CauceSalud t=") and ",f=" in a:
            t, f = a[len("CauceSalud t="):].split(",f=", 1)
            esperado = hmac.new(secreto.encode(), f"cauce.salud/1\n{req.method}\n/v1/salud\n{t}".encode(),
                                hashlib.sha256).hexdigest()
            ok = abs(time.time() - int(t)) <= 120 and hmac.compare_digest(esperado, f)
        if not ok:
            return 401, {}, b'{"error":"no_autorizado"}'
        return 200, {}, json.dumps({"schema": "cauce.salud/1", "ok": True, "ip": link.public_ip}).encode()
    return svc


def _enlaces(ip_b="45.20.2.30"):
    return [SimLink("sim-a", "Wi-Fi casa", Kind.WIFI, "10.10.1.20", "10.10.1.1", "45.10.1.10", 10, "up", 12.0),
            SimLink("sim-b", "Teléfono USB", Kind.TETHER, "10.20.2.30", "10.20.2.1", ip_b, 50, "up", 45.0)]


class SaludYEvidenciasTest(unittest.TestCase):
    def _motor(self, ip_b="45.20.2.30", con_secreto=True):
        eng, net = sim_engine(service=_servicio_salud(SECRETO), links=_enlaces(ip_b))
        self.addCleanup(shutil.rmtree, eng.cfg["data_dir"], True)
        if con_secreto:
            write_secret(os.path.join(eng.cfg["data_dir"], SECRETO_SALUD), SECRETO)
        c = eng.continuity
        c.configure({"principal": "sim-a", "respaldo": "sim-b", "objetivo": OBJ, "intervalo_s": 5, "retorno_s": 10}, "p")
        return eng, net, c

    def _caer(self, eng, cid):
        for _ in range(eng.health.cfg.fail_threshold):
            eng.health.check(eng.connection(cid))

    def test_firma_valida_y_disponibilidad_por_conexion(self):
        eng, net, c = self._motor()
        r = c.consulta(manual=True)
        self.assertEqual((r["resultado"], r["salud"]), ("ok", True))
        ev = c.view()["evidencias"]
        self.assertEqual(ev["disponibilidad"], {"wifi": "responde"})
        self.assertEqual((ev["continuidad"], ev["independencia"]), ("sin_evidencia", "sin_evidencia"))
        self.assertEqual(c.view()["credencial_salud"], "configurada")

    def test_sin_secreto_el_servicio_rechaza_y_no_cuenta(self):
        eng, net, c = self._motor(con_secreto=False)
        r = c.consulta(manual=True)
        self.assertEqual((r["resultado"], r["salud"]), ("http_401", False))
        self.assertEqual(c.view()["evidencias"]["disponibilidad"], {"wifi": "falla"})
        self.assertEqual(c.view()["credencial_salud"], "no_configurada")

    def test_continuidad_demostrada_con_la_misma_ip_publica(self):
        """La continuidad NO depende de IP públicas distintas: misma salida -> continuidad sí, independencia no."""
        eng, net, c = self._motor(ip_b="45.10.1.10")
        c.consulta(manual=True)
        net.set_state("sim-a", "down")
        self._caer(eng, "sim-a")
        r = c.consulta(manual=True)
        self.assertEqual((r["resultado"], r["usada"]), ("ok", "sim-b"))
        ev = c.view()["evidencias"]
        self.assertEqual(ev["continuidad"], "demostrada")
        self.assertEqual(ev["independencia"], "misma_salida")
        sv = c.status_view()["evidencias"]
        self.assertEqual((sv["continuidad"], sv["independencia"]), ("demostrada", "misma_salida"))

    def test_independencia_es_aparte(self):
        eng, net, c = self._motor()
        c.consulta(manual=True)
        net.set_state("sim-a", "down")
        self._caer(eng, "sim-a")
        c.consulta(manual=True)
        ev = c.view()["evidencias"]
        self.assertEqual((ev["continuidad"], ev["independencia"]), ("demostrada", "salidas_distintas"))

    def test_sin_respaldo_la_continuidad_queda_interrumpida(self):
        eng, net, c = self._motor()
        c.consulta(manual=True)
        net.set_state("sim-a", "down")
        net.set_state("sim-b", "down")
        self._caer(eng, "sim-a")
        self._caer(eng, "sim-b")
        c.consulta(manual=True)
        self.assertIn(c.view()["evidencias"]["continuidad"], ("interrumpida", "sin_evidencia"))
        self.assertNotEqual(c.view()["evidencias"]["continuidad"], "demostrada")

    def test_servicio_que_no_es_el_de_salud_no_demuestra_nada(self):
        eng, net = sim_engine(links=_enlaces())                  # responde 200 {"ok":true} sin firma ni esquema
        self.addCleanup(shutil.rmtree, eng.cfg["data_dir"], True)
        c = eng.continuity
        c.configure({"principal": "sim-a", "respaldo": "sim-b", "objetivo": OBJ}, "p")
        c.consulta(manual=True)
        net.set_state("sim-a", "down")
        self._caer(eng, "sim-a")
        c.consulta(manual=True)
        ev = c.view()["evidencias"]
        self.assertEqual(ev["continuidad"], "sin_evidencia")
        self.assertEqual(ev["disponibilidad"]["tether"], "responde_sin_servicio_externo")

    def test_ningun_secreto_en_la_url(self):
        eng, net, c = self._motor()
        for url in ("http://127.0.0.1:9370/v1/salud?clave=abc", "http://u:p@127.0.0.1:9370/v1/salud",
                    "http://127.0.0.1:9370/v1/salud#k"):
            with self.assertRaises(ContinuidadError) as cm:
                c.configure({"objetivo": url}, "p")
            self.assertEqual(cm.exception.code, "secret_in_url")

    def test_el_secreto_no_aparece_en_vistas_historial_ni_auditoria_ni_trafico(self):
        eng, net, c = self._motor()
        c.consulta(manual=True)
        volcado = json.dumps([c.view(), c.status_view(), c.source_for_consumer()], default=str)
        with open(os.path.join(eng.cfg["data_dir"], "audit.jsonl"), encoding="utf-8") as fh:
            volcado += fh.read()
        volcado += json.dumps([t.__dict__ for t in net.traffic], default=str)
        for nombre in os.listdir(eng.cfg["data_dir"]):
            if nombre != SECRETO_SALUD and os.path.isfile(os.path.join(eng.cfg["data_dir"], nombre)):
                with open(os.path.join(eng.cfg["data_dir"], nombre), "rb") as fh:
                    volcado += fh.read().decode("utf-8", "replace")
        self.assertNotIn(SECRETO, volcado)
        self.assertNotIn("CauceSalud t=", volcado)               # ni siquiera la firma (caduca, pero no se guarda)


class FirmaCompatibleConElWorkerTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "sin Node.js")
    def test_la_firma_de_python_la_acepta_worker_js(self):
        t = int(time.time())
        cab = firma_salud(SECRETO, "GET", t)
        js = ("import { atender } from './scripts/e27/servicio_salud/worker.js';"
              "const r = await atender(new Request('https://x/v1/salud', {headers: {authorization: process.argv[1],"
              " 'cf-connecting-ip': '45.1.2.3'}}), {SALUD_SECRETO: process.argv[2]}, Number(process.argv[3]));"
              "console.log(r.status);")
        p = subprocess.run(["node", "--input-type=module", "-e", js, cab, SECRETO, str(t)], cwd=RAIZ,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.stdout.strip(), "200", p.stderr)
        p = subprocess.run(["node", "--input-type=module", "-e", js, cab, "otro" + SECRETO, str(t)], cwd=RAIZ,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.stdout.strip(), "401", p.stderr)

    @unittest.skipUnless(shutil.which("node"), "sin Node.js")
    def test_pruebas_propias_del_worker(self):
        p = subprocess.run(["node", "scripts/e27/servicio_salud/prueba_worker.mjs"], cwd=RAIZ, capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)


class GuardarSecretoTest(unittest.TestCase):
    def test_generar_emitir_por_tuberia_y_no_sobrescribir(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        s = os.path.join(RAIZ, "scripts", "e27", "guardar_secreto_salud.py")
        p = subprocess.run([sys.executable, s, "--data-dir", d, "--generar"], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        p2 = subprocess.run([sys.executable, s, "--data-dir", d, "--generar"], capture_output=True, text=True, timeout=60)
        self.assertEqual(p2.returncode, 2)
        e = subprocess.run([sys.executable, s, "--data-dir", d, "--emitir"], capture_output=True, text=True, timeout=60)
        self.assertEqual(e.returncode, 0)
        self.assertGreaterEqual(len(e.stdout), 40)
        self.assertNotIn(e.stdout, p.stdout + p.stderr)            # al generar no se mostró
        c = subprocess.run([sys.executable, s, "--data-dir", d, "--comprobar", "http://x/v1/salud?k=1"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(c.returncode, 2)


if __name__ == "__main__":
    unittest.main()
