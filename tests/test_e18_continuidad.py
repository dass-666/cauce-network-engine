"""E18 · Continuidad efectiva con el SIMULADOR: principal y respaldo, consultas seguras (GET) a un servicio propio,
conmutación solo ante pérdida real, vuelta a la principal estable, y nunca cambiar de conexión ante un límite."""
import json
import os
import unittest

from helpers import sim_engine

from cauce.continuidad import ContinuidadError, ContinuityService
from cauce.models import Health

OBJ = "http://127.0.0.1:9370/ok"


def _caer(eng, cid):
    for _ in range(eng.health.cfg.fail_threshold):
        eng.health.check(eng.connection(cid))


class ContinuidadTest(unittest.TestCase):
    def setUp(self):
        self.eng, self.net = sim_engine()
        self.c = self.eng.continuity
        self.eng.set_policy("sim-b", "solo_explicita", "prueba")   # el respaldo designado se usa igual
        self.c.configure({"principal": "sim-a", "respaldo": "sim-b", "objetivo": OBJ, "intervalo_s": 5,
                          "retorno_s": 10}, "prueba")

    def test_rutas_empiezan_por_la_principal_y_caen_al_respaldo(self):
        lease = self.eng.routes.acquire("app", "envio")
        self.assertEqual((lease.connection_id, lease.preferred_connection_id), ("sim-a", "sim-a"))
        self.net.set_state("sim-a", "down")
        _caer(self.eng, "sim-a")
        self.assertEqual(lease.connection_id, "sim-b")              # respaldo aunque sea «solo si se pide»

    def test_consulta_usa_la_principal_y_lo_verifica(self):
        r = self.c.consulta(manual=True)
        self.assertEqual((r["resultado"], r["seleccionada"], r["usada"], r["ip_origen"]), ("ok", "sim-a", "sim-a", "10.10.1.20"))
        self.assertEqual(self.net.traffic[-1].method, "GET")

    def test_fallo_suelto_no_conmuta_y_perdida_real_si(self):
        self.c.consulta(manual=True)
        self.net.set_state("sim-a", "down")
        r = self.c.consulta(manual=True)                            # 1 fallo: la conexión aún no está caída
        self.assertEqual(r["resultado"], "fallo_puntual")
        self.assertEqual(self.c.lease.connection_id, "sim-a")
        for _ in range(self.eng.health.cfg.fail_threshold - 2):
            self.eng.health.check(self.eng.connection("sim-a"))
        r = self.c.consulta(manual=True)                            # este fallo confirma la caída: pasa al respaldo
        self.assertEqual((r["resultado"], r["usada"], r["conmutada"]["a"]), ("ok", "sim-b", "sim-b"))
        self.assertEqual(self.c.view()["conmutaciones"], 1)
        hist = [x["resultado"] for x in self.c.view()["historial"]]
        self.assertIn("fallo_y_conmutacion", hist)
        gets = [t for t in self.net.traffic if t.connection_id == "sim-b"]
        self.assertTrue(gets and all(t.method == "GET" for t in self.net.traffic))

    def test_vuelve_a_la_principal_solo_tras_estar_estable(self):
        self.c.start("prueba")
        self.c.consulta(manual=True)
        self.net.set_state("sim-a", "down")
        _caer(self.eng, "sim-a")
        self.assertEqual(self.c.lease.connection_id, "sim-b")
        self.net.set_state("sim-a", "up")
        for _ in range(3):
            self.eng.health.check(self.eng.connection("sim-a"))
        self.assertEqual(self.eng.health.state_of("sim-a"), Health.HEALTHY)
        import time
        t = time.time()
        self.c._vuelta_a_principal(t)
        self.assertEqual(self.c.lease.connection_id, "sim-b")      # recién recuperada: aún no
        self.c._vuelta_a_principal(t + 11)
        self.assertEqual(self.c.lease.connection_id, "sim-a")
        self.assertEqual(self.c.view()["historial"][0]["tipo"], "vuelta")

    def test_limite_del_servicio_detiene_sin_cambiar_de_conexion(self):
        self.c.configure({"objetivo": "http://127.0.0.1:9370/limit"}, "prueba")   # conserva principal y respaldo
        self.assertEqual(self.c.ids(), ("sim-a", "sim-b"))
        self.c.start("prueba")
        r = self.c.consulta()
        self.assertEqual(r["resultado"], "detenida_por_limite")
        v = self.c.view()
        self.assertEqual((v["estado"], v["activa"], v["conmutaciones"]), ("detenida_por_limite", False, 0))
        self.assertEqual(self.c.lease.connection_id, "sim-a")
        with self.assertRaises(ContinuidadError):
            self.c.consulta()                                       # no sigue sola
        n = len(self.net.traffic)
        self.c.tick(10 ** 10)
        self.assertEqual(len(self.net.traffic), n)

    def test_solo_servicios_propios(self):
        with self.assertRaises(ContinuidadError) as cm:
            self.c.configure({"objetivo": "http://lab.sim/ok"}, "prueba")    # permitido para tareas, no propio
        self.assertEqual(cm.exception.code, "target_not_allowed")
        with self.assertRaises(ContinuidadError):
            self.c.configure({"principal": "sim-a", "respaldo": "sim-a"}, "prueba")

    def test_tras_reinicio_no_se_reanuda_sola_y_conserva_la_eleccion(self):
        self.c.start("prueba")
        c2 = ContinuityService(self.eng, self.c.path)
        self.assertEqual((c2.ids(), c2.cfg["activa"], c2.estado), (("sim-a", "sim-b"), False, "detenida"))

    def test_las_tareas_no_idempotentes_siguen_igual(self):
        for cid in ("sim-a", "sim-b"):
            self.net.set_state(cid, "down")
            _caer(self.eng, cid)
        self.eng.update_recovery()
        self.assertEqual(self.eng.recovery.phase, "sin_conexion")
        self.assertEqual(self.c.consulta(manual=True)["resultado"], "sin_ruta")   # ni la consulta GET inventa ruta
        from cauce.engine import EngineError
        with self.assertRaises(EngineError) as cm:
            self.eng.start_task({"owner": "o", "steps": [{"url": "http://lab.sim/ok", "method": "POST"}]}, run_async=False)
        self.assertEqual(cm.exception.code, "network_recovering")


if __name__ == "__main__":
    unittest.main()


class ConmutacionPorElSondeoTest(unittest.TestCase):
    def test_la_caida_vista_por_el_sondeo_cuenta_y_se_anota(self):
        eng, net = sim_engine()
        c = eng.continuity
        c.configure({"principal": "sim-a", "respaldo": "sim-b", "objetivo": OBJ}, "prueba")
        c.consulta(manual=True)
        net.set_state("sim-a", "down")
        _caer(eng, "sim-a")                                  # el sondeo de fondo confirma la caída y mueve la ruta
        r = c.consulta(manual=True)
        self.assertEqual((r["usada"], c.view()["conmutaciones"]), ("sim-b", 1))
        self.assertEqual(c.view()["historial"][1]["resultado"], "conmutada_por_el_motor")


class ConsumidoresTest(unittest.TestCase):
    """E18b: Monitor ve la continuidad (read, sin IP) y su credencial emisora obtiene la IP de origen de la ruta."""

    def test_vistas_para_monitor(self):
        import http.client
        from cauce.api import CauceAPI
        from cauce.client import CauceClient, CauceIssuerClient, CauceReadClient
        eng, net = sim_engine()
        api = CauceAPI(eng, "127.0.0.1", 0)
        api.start()
        try:
            admin = CauceClient(api.token, port=api.port)
            rd = CauceReadClient(admin.create_token("monitor", "read")["token"], port=api.port)
            iss = CauceIssuerClient(admin.create_token("monitor-emisor", "issuer")["token"], port=api.port)
            self.assertFalse(iss.continuity_source()["activa"])                  # sin consultas activas: ruta de Windows
            eng.continuity.configure({"principal": "sim-a", "respaldo": "sim-b", "objetivo": OBJ}, "prueba")
            eng.continuity.start("prueba")
            eng.continuity.consulta(manual=True)
            src = iss.continuity_source()
            self.assertEqual((src["activa"], src["source_ip"], src["connection"]["id"]), (True, "10.10.1.20", "sim-a"))
            v = rd.continuity()
            self.assertEqual((v["seleccionada"]["name"], v["usada_ultima"]["name"], v["coincide"]),
                             ("SIM Fibra (principal)", "SIM Fibra (principal)", True))
            self.assertNotIn("10.10.1.20", json.dumps(v))                         # la vista read no lleva IP
            h = http.client.HTTPConnection("127.0.0.1", api.port, timeout=5)
            h.request("GET", "/api/v1/continuity/source", headers={"Authorization": "Bearer " + rd._c.token})
            self.assertEqual(h.getresponse().status, 403)                         # read no obtiene la IP
        finally:
            api.stop()


class ConexionNuevaSinMedirTest(unittest.TestCase):
    def test_enchufar_una_conexion_que_windows_usa_antes_de_medirla_no_abre_incidente(self):
        eng, net = sim_engine()
        eng.update_recovery()
        from cauce.simulator import SimLink
        from cauce.models import Kind
        net.plug(SimLink("sim-usb", "SIM Teléfono USB", Kind.TETHER, "10.17.189.107", "10.17.189.110", "203.0.113.9", 1))
        eng.refresh("aviso_del_sistema")
        eng.system_egress = {"connection": {"id": "sim-usb", "name": "SIM Teléfono USB"}}   # Windows ya sale por él
        self.assertEqual(eng.update_recovery(), "estable")
        self.assertIsNone(eng.recovery.view()["current"])
