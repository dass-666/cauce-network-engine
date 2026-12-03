"""E22 · Disponibilidad de los nodos remotos: una comprobación fallida NO es una desconexión.

Distingue (1) comprobación fallida, (2) disponibilidad degradada, (3) nodo desconectado, (4) restricción del servicio y
(5) recuperación confirmada; conserva cada fallo individual y no repite eventos. Determinista: reloj falso y coordinador
de mentira (el de test_e20); las pruebas del coordinador real usan 127.0.0.1.
"""
import json
import os
import shutil
import socket
import tempfile
import threading
import unittest

import helpers  # noqa: F401  (ajusta sys.path)
from cauce import nodos_remotos as NR
from cauce.remote import nodeconfig
from cauce.remote.agent import NodeAgent
from cauce.remote.coordinator import Coordinator, CoordinatorError, NodeClient
from cauce.tokens import TokenStore
from test_e20_nodos_remotos import NP, TOKEN, _caida, _orden, _pub, _vuelta

OK = {"state": "online", "rtt_ms": 15.0, "node_id": "n"}


def FALLO(call="/ping", phase="read"):
    return {"state": "offline", "node_id": "n", "detail": "node_timeout: El nodo no respondió a tiempo",
            "error_code": "node_timeout", "failed_call": call, "failed_phase": phase, "failed_after_ms": 10001.0}


def secuencia(checks, t0=1000.0, paso=30.0, prev=None):
    a, eventos, filas, t = prev, [], [], t0
    for c in checks:
        a, ev, fila = NP.clasificar(a, dict(c, ts=t), t)
        eventos += [(t, k) for k, _ in ev]
        filas.append(fila)
        t += paso
    return a, eventos, filas


class ClasificacionTest(unittest.TestCase):
    def test_un_fallo_puntual_es_degradado_no_desconexion(self):
        a, ev, filas = secuencia([OK, FALLO()])
        self.assertEqual(a["state"], "degradado")
        self.assertEqual([k for _, k in ev], ["fallo_puntual"])
        self.assertEqual((filas[-1]["call"], filas[-1]["phase"], filas[-1]["code"]), ("/ping", "read", "node_timeout"))
        a, ev, _ = secuencia([OK], prev=a)
        self.assertEqual((a["state"], ev), ("disponible", []))      # un fallo en la ventana no basta para «degradado»

    def test_tres_fallos_seguidos_es_desconexion_una_sola_vez(self):
        a, ev, _ = secuencia([OK, FALLO(), FALLO(), FALLO(), FALLO(), FALLO()])
        self.assertEqual(a["state"], "desconectado")
        self.assertEqual([k for _, k in ev], ["fallo_puntual", "desconexion"])
        self.assertEqual(a["fails"], 5)
        self.assertEqual(a["down_since"], 1030.0)                    # desde el PRIMER fallo, no desde el tercero

    def test_recuperacion_solo_con_evidencia_suficiente(self):
        a, _, _ = secuencia([OK, FALLO(), FALLO(), FALLO()])
        a, ev, _ = secuencia([OK], t0=2000.0, prev=a)
        self.assertEqual((a["state"], ev), ("recuperando", []))     # una respuesta sola no es una recuperación
        a, ev, _ = secuencia([FALLO()], t0=2010.0, prev=a)
        self.assertEqual((a["state"], ev), ("desconectado", []))    # recae: sin evento nuevo de desconexión
        a, ev, _ = secuencia([OK, OK], t0=2100.0, paso=10.0, prev=a)
        self.assertEqual(a["state"], "recuperado")
        self.assertEqual([k for _, k in ev], ["recuperado"])
        a, ev, _ = secuencia([OK], t0=2110.0 + NP.RECOVERED_SHOW_S - 20, prev=a)
        self.assertEqual((a["state"], ev), ("recuperado", []))
        a, ev, _ = secuencia([OK], t0=2110.0 + NP.RECOVERED_SHOW_S + 1, prev=a)
        self.assertEqual((a["state"], ev), ("degradado", []))       # los fallos de la caída siguen en la ventana
        a, ev, _ = secuencia([OK] * NP.WINDOW, t0=2200.0 + NP.RECOVERED_SHOW_S, prev=a)
        self.assertEqual((a["state"], ev), ("disponible", []))      # sin evento: ya constaba la recuperación

    def test_fallos_aislados_repetidos_mantienen_degradado(self):
        a, ev, _ = secuencia([OK, FALLO(), OK, OK, FALLO(), OK, OK])
        self.assertEqual(a["state"], "degradado")                   # 2 fallos entre las últimas comprobaciones
        self.assertEqual([k for _, k in ev], ["fallo_puntual", "fallo_puntual"])
        a, _, _ = secuencia([OK] * NP.WINDOW, prev=a)
        self.assertEqual(a["state"], "disponible")                  # salen de la ventana: vuelve a disponible

    def test_credencial_rechazada_no_es_conectividad(self):
        a, ev, _ = secuencia([OK, {"state": "unauthorized", "detail": "unauthorized: x"}])
        self.assertEqual((a["state"], a["fails"]), ("rechazado", 0))
        self.assertEqual([k for _, k in ev], ["cambio"])
        a, ev, _ = secuencia([OK], prev=a)
        self.assertEqual((a["state"], [k for _, k in ev]), ("disponible", ["cambio"]))

    def test_las_diez_caidas_del_3_de_diciembre_no_son_desconexiones(self):
        """Reproduce el patrón medido: 10 cortes de Wi-Fi de la MSI de 1,6-6,1 s, cada uno tumba UNA comprobación y la
        siguiente ya responde. Antes: 10 «Desconexión». Ahora: 10 fallos puntuales, cada uno registrado, y ninguna
        desconexión. El arranque del agente de las 08:40 (3 fallos seguidos, 70 s) SÍ es una desconexión."""
        checks = [FALLO(), FALLO(), FALLO(), OK, OK]                  # 08:38:44-08:39:44 agente arrancando
        for _ in range(10):
            checks += [OK] * 12 + [FALLO(), OK]
        a, ev, filas = secuencia(checks)
        kinds = [k for _, k in ev]
        self.assertEqual(kinds.count("desconexion"), 1)
        self.assertEqual(kinds.count("recuperado"), 1)
        self.assertEqual(kinds.count("fallo_puntual"), 1 + 10)
        self.assertEqual(sum(1 for f in filas if f["check"] == "offline"), 13)   # ningún fallo individual se pierde


class PublicadorDisponibilidadTest(unittest.TestCase):
    def setUp(self):
        self.pub, self.co, self.clk, self.d = _pub()
        _orden(self.d, "register", "casa2", url="http://100.100.2.3:8790", token=TOKEN, name="Casa")
        self.pub.tick()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def nodo(self):
        return NR.view(self.d, self.clk())["nodes"][0]

    def _log(self):
        with open(os.path.join(self.d, NP.AVAIL_FILE), encoding="utf-8") as fh:
            return [json.loads(x) for x in fh]

    def test_tras_un_fallo_se_confirma_antes_y_se_registra(self):
        checks = []
        orig = self.co.check
        self.co.check = lambda nid: checks.append(self.clk()) or orig(nid)
        _caida(self.pub, self.co, self.clk, fallos=1)
        self.assertEqual(self.nodo()["availability"]["display"], "degradado")
        self.clk.t += NP.RECHECK_S
        self.pub.tick()
        self.assertEqual(checks[-1] - checks[-2], NP.RECHECK_S)      # no espera los 30 s normales
        self.assertEqual([r["check"] for r in self._log() if r["check"] != "online"], ["offline", "offline"])
        self.co.online["casa2"] = True
        self.clk.t += NP.RECHECK_S
        self.pub.tick()
        kinds = [e["kind"] for e in NR.view(self.d, self.clk())["events"]]
        self.assertNotIn("desconexion", kinds)
        self.assertEqual(kinds.count("fallo_puntual"), 1)

    def test_sin_consultas_hasta_confirmar_la_recuperacion(self):
        _orden(self.d, "queries", "casa2", queries="start", interval_s=60)
        self.pub.tick()
        _caida(self.pub, self.co, self.clk)
        n = len(self.co.runs)
        self.co.online["casa2"] = True
        self.clk.t += NP.CHECK_S
        self.pub.tick()
        self.assertEqual(self.nodo()["availability"]["display"], "recuperando")
        self.assertEqual(len(self.co.runs), n)                       # una sola respuesta: no se consulta todavía
        self.clk.t += NP.RECHECK_S
        self.pub.tick()
        self.assertEqual(self.nodo()["availability"]["display"], "recuperado")
        self.assertGreater(len(self.co.runs), n)

    def test_restriccion_no_toca_la_disponibilidad_ni_cambia_de_nodo(self):
        _orden(self.d, "register", "casa3", url="http://100.100.2.4:8790", token=TOKEN)
        self.co.outcome["casa2"] = "blocked_by_target"
        _orden(self.d, "queries", "casa2", queries="start", interval_s=60)
        self.clk.t += 1
        self.pub.tick()
        v = {n["id"]: n for n in NR.view(self.d, self.clk())["nodes"]}
        self.assertEqual(v["casa2"]["availability"]["display"], "disponible")
        self.assertTrue(v["casa2"]["queries"]["paused_by_restriction"])
        self.assertEqual({r[0] for r in self.co.runs}, {"casa2"})

    def test_reinicio_del_publicador_no_duplica_ni_olvida_la_desconexion(self):
        _caida(self.pub, self.co, self.clk)
        pub2 = NP.Publicador(self.co, self.d, clock=self.clk, read_secret=self.pub._read_secret)
        self.clk.t += NP.CHECK_S
        pub2.tick()
        self.assertEqual(self.nodo()["availability"]["display"], "desconectado")
        _vuelta(pub2, self.co, self.clk)
        kinds = [e["kind"] for e in NR.view(self.d, self.clk())["events"]]
        self.assertEqual((kinds.count("desconexion"), kinds.count("recuperado")), (1, 1))

    def test_configuracion_anterior_sin_clasificacion(self):
        """Publicador viejo dejó solo last_state=offline: se parte de «desconectado» y la vuelta se confirma."""
        cfg = self.pub.cfg["nodes"]["casa2"]
        cfg.pop("availability")
        cfg["last_state"] = "offline"
        self.pub._save()
        pub2 = NP.Publicador(self.co, self.d, clock=self.clk, read_secret=self.pub._read_secret)
        self.clk.t += NP.CHECK_S
        pub2.tick()
        self.assertEqual(self.nodo()["availability"]["display"], "recuperando")


class VistaCompatibleTest(unittest.TestCase):
    def _doc(self, d, node, now):
        with open(os.path.join(d, NR.STATUS_FILE), "w", encoding="utf-8") as fh:
            json.dump({"updated_at": now, "nodes": [node], "publisher": {"pid": os.getpid(), "tick_at": now}}, fh)

    def test_publicador_y_agente_anteriores(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self._doc(d, {"id": "casa2", "state": "offline", "checked_at": 100.0}, 100.0)
        n = NR.view(d, 100.0)["nodes"][0]
        self.assertEqual(n["availability"], {"display": "sin_confirmar", "state": "sin_confirmar", "classified": False})
        self.assertEqual(n["adapters"]["state"], "no_informado")
        s = NR.status_view(d, 100.0)["nodes"][0]
        self.assertEqual((s["availability"]["display"], s["adapters"]["state"]), ("sin_confirmar", "no_informado"))

    def test_antiguedad_de_los_adaptadores_se_recalcula(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        meta = {"state": "fresh", "age_s": 10.0, "stale_after_s": 90.0, "max_age_s": 300.0}
        self._doc(d, {"id": "casa2", "state": "online", "checked_at": 100.0, "interfaces_meta": meta}, 100.0)
        self.assertEqual(NR.view(d, 100.0)["nodes"][0]["adapters"]["state"], "fresh")
        self._doc(d, {"id": "casa2", "state": "online", "checked_at": 100.0, "interfaces_meta": meta}, 185.0)
        a = NR.view(d, 185.0)["nodes"][0]["adapters"]
        self.assertEqual((a["state"], a["age_s"]), ("stale", 95.0))
        self._doc(d, {"id": "casa2", "state": "online", "checked_at": 100.0, "interfaces_meta": meta}, 400.0)
        n = NR.view(d, 400.0)["nodes"][0]
        self.assertEqual(n["adapters"]["state"], "expired")
        self.assertEqual(n["availability"]["display"], "sin_actualizar")   # además, la información del nodo es antigua

    def test_la_vista_read_no_lleva_direcciones_ni_nombres_de_interfaz(self):
        pub, co, clk, d = _pub()
        self.addCleanup(shutil.rmtree, d, True)
        orig = co.check
        co.check = lambda nid: {**orig(nid), "interfaces_meta": {"state": "fresh", "age_s": 3.0, "max_age_s": 300.0}}
        _orden(d, "register", "casa2", url="http://100.100.2.3:8790", token=TOKEN)
        pub.tick()
        s = json.dumps(NR.status_view(d, clk()))
        for secreto in ("100.100.2.3", "192.168.9", "Ethernet"):
            self.assertNotIn(secreto, s)
        self.assertEqual(NR.status_view(d, clk())["nodes"][0]["adapters"]["state"], "fresh")


class _Mudo:
    """Acepta conexiones y no responde nunca (un nodo colgado o una ruta que pierde la respuesta)."""

    def __init__(self):
        self.s = socket.socket()
        self.s.bind(("127.0.0.1", 0))
        self.s.listen(5)
        self.port = self.s.getsockname()[1]
        self.conns = []
        self.stop = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        self.s.settimeout(0.1)
        while not self.stop.is_set():
            try:
                self.conns.append(self.s.accept()[0])
            except OSError:
                pass

    def close(self):
        self.stop.set()
        for c in self.conns:
            c.close()
        self.s.close()


class CoordinadorDetalleTest(unittest.TestCase):
    def test_dice_que_llamada_y_en_que_fase_fallo(self):
        m = _Mudo()
        self.addCleanup(m.close)
        with self.assertRaises(CoordinatorError) as e:
            NodeClient(f"http://127.0.0.1:{m.port}", "t", timeout=0.3).call("GET", "/ping", auth=False)
        self.assertEqual((e.exception.code, e.exception.extra["phase"]), ("node_timeout", "read"))
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()                                                     # puerto cerrado: falla al conectar
        with self.assertRaises(CoordinatorError) as e:
            NodeClient(f"http://127.0.0.1:{port}", "t", timeout=0.3).call("GET", "/ping", auth=False)
        # Linux rechaza la conexión (node_unreachable); Windows deja que agote el tiempo (node_timeout). En los dos
        # casos lo que importa aquí es que el fallo se atribuye a la fase de conexión, no a la espera de respuesta.
        self.assertIn(e.exception.code, ("node_unreachable", "node_timeout"))
        self.assertEqual(e.exception.extra["phase"], "connect")

    def test_check_real_informa_la_medicion_de_adaptadores_y_la_llamada_fallida(self):
        tmp = tempfile.mkdtemp(prefix="cauce-e22-")
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = nodeconfig.load(overrides={"node_id": "casa2", "data_dir": os.path.join(tmp, "nodo"),
                                         "targets": {"tt": {"kind": "tcp_connect", "address": "127.0.0.1:1"}}})
        cfg["listen"]["port"] = 0
        os.makedirs(cfg["data_dir"], exist_ok=True)
        _, token = TokenStore(os.path.join(cfg["data_dir"], "tokens.dat")).create("msi")
        agent = NodeAgent(cfg, interfaces=lambda: [{"name": "lo", "kind": "loopback", "ips": ["127.0.0.1"]}]).start()
        self.assertTrue(agent._ifaces._first.wait(2))
        co = Coordinator(os.path.join(tmp, "msi"))
        co.registry.add("casa2", f"http://127.0.0.1:{agent.port}", token)
        rec = co.check("casa2")
        self.assertEqual(rec["state"], "online")
        self.assertEqual(rec["interfaces_meta"]["state"], "fresh")
        self.assertIsNotNone(rec["interfaces_meta"]["age_s"])
        agent.stop()
        rec = co.check("casa2")
        self.assertEqual((rec["state"], rec["failed_call"], rec["failed_phase"]), ("offline", "/ping", "connect"))
        with open(os.path.join(tmp, "msi", "health.jsonl"), encoding="utf-8") as fh:
            last = json.loads(fh.readlines()[-1])
        self.assertEqual(last["failed_call"], "/ping")
        self.assertIn(last["error_code"], ("node_unreachable", "node_timeout"))      # Windows: timeout (ver arriba)


if __name__ == "__main__":
    unittest.main()
