"""Caché de adaptadores del nodo remoto: renovación en segundo plano, edad visible y nada viejo presentado como actual.

SIMULACIÓN por 127.0.0.1: la «detección» es una función de prueba (lenta, que falla o con reloj falso).
"""
import os
import shutil
import tempfile
import threading
import time
import unittest

import json
from unittest import mock

import helpers  # noqa: F401  (ajusta sys.path)
from cauce.remote import NODE_PREFIX, nodeconfig, probes
from cauce.remote import agent as agent_mod
from cauce.remote.agent import NodeAgent
from cauce.remote.ifcache import EXPIRED, FRESH, PENDING, STALE, InterfaceCache
from cauce.tokens import TokenStore
from test_remote_node import OwnService, raw

LO = [{"name": "lo", "description": "bucle local", "kind": "loopback", "ips": ["127.0.0.1"], "gateway": None}]


class FakeClock:
    def __init__(self):
        self.mono, self.wall = 1000.0, 1_800_000_000.0

    def advance(self, s):
        self.mono += s
        self.wall += s


class InterfaceCacheTest(unittest.TestCase):
    def setUp(self):
        self.clk = FakeClock()
        self.data, self.fail = list(LO), False

        def fetch():
            if self.fail:
                raise RuntimeError("PowerShell no respondió")
            return self.data

        self.c = InterfaceCache(fetch, ttl_s=60, max_age_s=300, grace_s=30,
                                clock=lambda: self.clk.wall, monotonic=lambda: self.clk.mono)

    def test_pendiente_antes_de_la_primera_medicion(self):
        s = self.c.snapshot()
        self.assertEqual(s["state"], PENDING)
        self.assertEqual(s["interfaces"], [])
        self.assertIsNone(s["measured_at"])
        self.assertIsNone(s["age_s"])

    def test_fresca_antigua_y_caducada_segun_la_edad(self):
        self.c.refresh_now()
        s = self.c.snapshot()
        self.assertEqual((s["state"], s["age_s"], s["measured_at"]), (FRESH, 0.0, self.clk.wall))
        self.assertEqual(s["interfaces"], LO)
        self.clk.advance(89)
        self.assertEqual(self.c.snapshot()["state"], FRESH)
        self.clk.advance(2)                          # 91 s > ttl + gracia
        s = self.c.snapshot()
        self.assertEqual((s["state"], s["age_s"]), (STALE, 91.0))
        self.assertEqual(s["interfaces"], LO)        # se entrega, pero marcada como antigua
        self.clk.advance(210)                        # 301 s > máximo
        s = self.c.snapshot()
        self.assertEqual(s["state"], EXPIRED)
        self.assertEqual(s["interfaces"], [])        # demasiado vieja: no se entrega
        self.assertEqual(self.c.interfaces(), [])

    def test_fallo_conserva_la_ultima_buena_con_su_edad_real(self):
        self.c.refresh_now()
        measured = self.c.snapshot()["measured_at"]
        self.clk.advance(120)
        self.fail = True
        self.c.refresh_now()
        s = self.c.snapshot()
        self.assertEqual(s["state"], STALE)
        self.assertEqual(s["measured_at"], measured)       # no se finge una medición nueva
        self.assertEqual(s["age_s"], 120.0)
        self.assertEqual(s["last_error"], "RuntimeError")        # solo el tipo: el texto no sale del nodo
        self.assertEqual(s["consecutive_failures"], 1)
        self.fail = False
        self.c.refresh_now()
        s = self.c.snapshot()
        self.assertEqual((s["state"], s["age_s"], s["last_error"], s["consecutive_failures"]), (FRESH, 0.0, None, 0))

    def test_on_error_recibe_el_detalle_y_cuenta_la_racha(self):
        seen = []
        c = InterfaceCache(lambda: (_ for _ in ()).throw(RuntimeError("C:\\Users\\ronaldo secreto")),
                           on_error=lambda k, d, n: seen.append((k, d, n)))
        c.refresh_now()
        c.refresh_now()
        self.assertEqual([(k, n) for k, _, n in seen], [("RuntimeError", 1), ("RuntimeError", 2)])
        self.assertIn("ronaldo", seen[0][1])                      # el detalle existe, pero solo para la auditoría local
        self.assertNotIn("ronaldo", repr(c.snapshot()))

    def test_stop_termina_el_hilo_y_lo_dice(self):
        c = InterfaceCache(lambda: LO, ttl_s=60, max_age_s=300).start()
        self.assertTrue(c._first.wait(2))
        t0 = time.perf_counter()
        self.assertTrue(c.stop())                                   # esperaba los 60 s del TTL: sale al momento
        self.assertLess(time.perf_counter() - t0, 1.0)
        self.assertFalse(c._thread.is_alive())

    def test_stop_con_deteccion_colgada_no_espera_ni_publica_el_resultado_tardio(self):
        release = threading.Event()

        def hung():
            release.wait(10)
            return LO
        c = InterfaceCache(hung, ttl_s=60, max_age_s=300).start()
        time.sleep(0.05)
        t0 = time.perf_counter()
        self.assertFalse(c.stop(timeout_s=0.2))                     # dice la verdad: el hilo sigue en PowerShell
        self.assertLess(time.perf_counter() - t0, 1.0)
        release.set()
        c._thread.join(2)
        self.assertFalse(c._thread.is_alive())                      # al volver, termina
        self.assertEqual(c.snapshot()["state"], PENDING)            # y su medición tardía no se publica

    def test_max_age_no_puede_ser_menor_que_ttl(self):
        with self.assertRaises(ValueError):
            InterfaceCache(lambda: [], ttl_s=60, max_age_s=30)


class AgentNoBloqueaTest(unittest.TestCase):
    """La detección lenta ya no retrasa /info ni las consultas."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cauce-ifc-")
        self.svc = OwnService()
        self.cfg = nodeconfig.load(overrides={
            "node_id": "casa2", "data_dir": os.path.join(self.tmp, "nodo"),
            "limits": {"min_interval_per_target_s": 0.0},
            "targets": {"tcp": {"kind": "tcp_connect", "address": f"127.0.0.1:{self.svc.port}"}}})
        self.cfg["listen"]["port"] = 0
        os.makedirs(self.cfg["data_dir"], exist_ok=True)
        _, self.token = TokenStore(os.path.join(self.cfg["data_dir"], "tokens.dat")).create("msi")
        self.calls = 0
        self.release = threading.Event()
        self._saved = agent_mod.INTERFACES_TTL_S
        self.agent = None

    def tearDown(self):
        self.release.set()
        if self.agent:
            self.agent.stop()
        agent_mod.INTERFACES_TTL_S = self._saved
        self.svc.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def slow(self):
        self.calls += 1
        if self.calls > 1:
            self.release.wait(10)    # la segunda medición «se cuelga» como un PowerShell lento
        return LO

    def test_info_y_consultas_responden_mientras_se_renueva(self):
        agent_mod.INTERFACES_TTL_S = 0.2
        self.agent = NodeAgent(self.cfg, interfaces=self.slow).start()
        deadline = time.monotonic() + 5
        while self.calls < 2 and time.monotonic() < deadline:    # ya está renovando (y colgado)
            time.sleep(0.05)
        self.assertGreaterEqual(self.calls, 2)
        t0 = time.perf_counter()
        st, info = raw(self.agent.port, "GET", NODE_PREFIX + "/info", self.token)
        self.assertLess(time.perf_counter() - t0, 1.0)
        self.assertEqual(st, 200)
        meta = info["interfaces_meta"]
        self.assertTrue(meta["refreshing"])
        self.assertIsNotNone(meta["measured_at"])
        self.assertIn(meta["state"], (FRESH, STALE))
        t0 = time.perf_counter()
        st, r = raw(self.agent.port, "POST", NODE_PREFIX + "/jobs", self.token, {"target": "tcp"})
        self.assertLess(time.perf_counter() - t0, 1.0)
        self.assertEqual(st, 200, r)
        link = r["link"]
        self.assertEqual(link["interface"]["name"], "lo")
        self.assertEqual(link["interfaces_measured_at"], meta["measured_at"])
        self.assertIsNotNone(link["interfaces_age_s"])

    def test_medicion_caducada_no_se_atribuye(self):
        self.agent = NodeAgent(self.cfg, interfaces=lambda: LO).start()
        cache = self.agent._ifaces
        cache.stop()
        with cache._lock:
            cache._measured_mono -= agent_mod.INTERFACES_MAX_AGE_S + 1
        st, info = raw(self.agent.port, "GET", NODE_PREFIX + "/info", self.token)
        self.assertEqual(info["interfaces"], [])
        self.assertEqual(info["interfaces_meta"]["state"], EXPIRED)
        st, r = raw(self.agent.port, "POST", NODE_PREFIX + "/jobs", self.token, {"target": "tcp"})
        self.assertEqual(st, 200, r)
        self.assertIsNone(r["link"]["interface"])
        self.assertEqual(r["link"]["interfaces_state"], EXPIRED)
        self.assertIn("no se usa", r["link"]["interfaces_note"])

    def test_al_arrancar_no_espera_a_la_primera_medicion(self):
        blocked = threading.Event()

        def never():
            blocked.wait(10)
            return LO

        t0 = time.perf_counter()
        self.agent = NodeAgent(self.cfg, interfaces=never).start()
        st, info = raw(self.agent.port, "GET", NODE_PREFIX + "/info", self.token)
        self.assertLess(time.perf_counter() - t0, 1.0)              # ni start() ni /info esperan a PowerShell
        self.assertEqual(st, 200)
        self.assertEqual(info["interfaces"], [])
        self.assertEqual(info["interfaces_meta"]["state"], PENDING)
        st, r = raw(self.agent.port, "POST", NODE_PREFIX + "/jobs", self.token, {"target": "tcp"})
        self.assertIsNone(r["link"]["interface"])
        self.assertIn("Aún no hay medición", r["link"]["interfaces_note"])
        blocked.set()

    def test_error_de_deteccion_no_sale_por_info_y_queda_en_la_auditoria_local(self):
        def broken():
            raise RuntimeError("PowerShell falló (1): C:\\Users\\ronaldo\\perfil acceso denegado")
        self.agent = NodeAgent(self.cfg, interfaces=broken).start()
        deadline = time.monotonic() + 5
        while self.agent._ifaces.snapshot()["last_error"] is None and time.monotonic() < deadline:
            time.sleep(0.02)
        st, info = raw(self.agent.port, "GET", NODE_PREFIX + "/info", self.token)
        self.assertEqual(info["interfaces_meta"]["last_error"], "RuntimeError")
        self.assertNotIn("ronaldo", json.dumps(info))
        self.agent._ifaces.refresh_now()                           # segundo fallo seguido: no se repite en la auditoría
        with open(os.path.join(self.cfg["data_dir"], "node-audit.jsonl"), encoding="utf-8") as fh:
            rows = [json.loads(x) for x in fh if "node.interfaces_failed" in x]
        self.assertEqual(len(rows), 1)
        self.assertIn("ronaldo", json.dumps(rows[0], ensure_ascii=False))   # el detalle sí, pero solo en el nodo

    def test_la_interfaz_y_su_edad_salen_de_la_misma_medicion(self):
        """Si la caché se renueva DURANTE la consulta, la evidencia sigue citando la medición con la que se atribuyó."""
        gen = {"n": 0}

        def fetch():
            gen["n"] += 1
            return LO if gen["n"] == 1 else [dict(LO[0], name="otra")]
        self.agent = NodeAgent(self.cfg, interfaces=fetch).start()
        self.assertTrue(self.agent._ifaces._first.wait(2))
        before = self.agent._ifaces.snapshot()["measured_at"]
        real = probes.tcp_connect

        def during(addr, timeout, ifaces):
            self.agent._ifaces.refresh_now()                       # llega una medición nueva en mitad de la consulta
            return real(addr, timeout, ifaces)
        with mock.patch.object(probes, "tcp_connect", during):
            st, r = raw(self.agent.port, "POST", NODE_PREFIX + "/jobs", self.token, {"target": "tcp"})
        self.assertEqual(st, 200, r)
        self.assertEqual(r["link"]["interface"]["name"], "lo")
        self.assertEqual(r["link"]["interfaces_measured_at"], before)
        self.assertEqual(self.agent._ifaces.snapshot()["interfaces"][0]["name"], "otra")

    def test_parar_el_agente_detiene_el_hilo_de_adaptadores(self):
        self.agent = NodeAgent(self.cfg, interfaces=lambda: LO).start()
        self.assertTrue(self.agent._ifaces._first.wait(2))
        self.agent.stop()
        th = self.agent._ifaces._thread
        self.agent = None
        self.assertFalse(th.is_alive())


if __name__ == "__main__":
    unittest.main()
