"""Caché de adaptadores del nodo remoto: renovación en segundo plano, edad visible y nada viejo presentado como actual.

SIMULACIÓN por 127.0.0.1: la «detección» es una función de prueba (lenta, que falla o con reloj falso).
"""
import os
import shutil
import tempfile
import threading
import time
import unittest

import helpers  # noqa: F401  (ajusta sys.path)
from cauce.remote import NODE_PREFIX, nodeconfig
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
        self.assertIn("PowerShell no respondió", s["last_error"])
        self.fail = False
        self.c.refresh_now()
        s = self.c.snapshot()
        self.assertEqual((s["state"], s["age_s"], s["last_error"]), (FRESH, 0.0, None))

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
        self._saved = (agent_mod.INTERFACES_TTL_S, agent_mod.INTERFACES_FIRST_WAIT_S)
        self.agent = None

    def tearDown(self):
        self.release.set()
        if self.agent:
            self.agent.stop()
        agent_mod.INTERFACES_TTL_S, agent_mod.INTERFACES_FIRST_WAIT_S = self._saved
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

    def test_pendiente_si_la_primera_medicion_no_llega(self):
        agent_mod.INTERFACES_FIRST_WAIT_S = 0.1
        blocked = threading.Event()

        def never():
            blocked.wait(10)
            return LO

        self.agent = NodeAgent(self.cfg, interfaces=never).start()
        st, info = raw(self.agent.port, "GET", NODE_PREFIX + "/info", self.token)
        self.assertEqual(st, 200)
        self.assertEqual(info["interfaces"], [])
        self.assertEqual(info["interfaces_meta"]["state"], PENDING)
        st, r = raw(self.agent.port, "POST", NODE_PREFIX + "/jobs", self.token, {"target": "tcp"})
        self.assertIsNone(r["link"]["interface"])
        self.assertIn("Aún no hay medición", r["link"]["interfaces_note"])
        blocked.set()


if __name__ == "__main__":
    unittest.main()
