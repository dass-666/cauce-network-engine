"""E20 · Gestión de nodos remotos desde «Conexiones»: órdenes validadas, publicador (con un coordinador de mentira),
pausa ante restricciones sin cambiar de nodo, desconexión/recuperación, información vigente o antigua y credenciales."""
import http.client
import json
import os
import sys
import tempfile
import time
import unittest

from helpers import sim_engine

from cauce import nodos_remotos as NR
from cauce.api import CauceAPI
from cauce.client import CauceClient

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "e14"))
import nodos_remotos_publicador as NP  # noqa: E402

TOKEN = "cr1.2a57da61." + "A" * 43


class CoordError(Exception):
    def __init__(self, code, message="x"):
        super().__init__(message)
        self.code, self.message = code, message


class FakeRegistry:
    def __init__(self):
        self.nodes = {}

    def add(self, nid, url, token, note=""):
        if not token.startswith("cr1."):
            raise CoordError("invalid_token")
        self.nodes[nid] = {"id": nid, "url": url, "note": note, "token": token}

    def remove(self, nid):
        if nid not in self.nodes:
            raise CoordError("unknown_node", "Nodo no registrado")
        del self.nodes[nid]

    def list(self):
        return [{k: v for k, v in n.items() if k != "token"} for n in self.nodes.values()]

    def get(self, nid):
        if nid not in self.nodes:
            raise CoordError("unknown_node", "Nodo no registrado")
        return self.nodes[nid]


class FakeCoordinator:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.registry = FakeRegistry()
        self.online = {}
        self.outcome = {}            # nid -> outcome de las consultas
        self.runs = []

    def check(self, nid):
        on = self.online.get(nid, True)
        return {"ts": self.clock(), "node_id": nid, "url": "x", "state": "online" if on else "offline",
                "rtt_ms": 12.5 if on else None, "detail": "" if on else "node_unreachable: sin respuesta",
                "version": "0.1.0", "targets": ["servicio-salud"], "cooling_down": {}, "hostname": "REMOTO",
                "interfaces": [{"name": "Ethernet", "kind": "ethernet", "gateway": "192.168.9.1", "ips": ["192.168.9.5"]}],
                "egress_check_configured": False}

    def run(self, nid, target, request_id=None):
        self.runs.append((nid, target, request_id))
        return {"result": {"outcome": self.outcome.get(nid, "ok"), "seq": len(self.runs)}}

    def fetch_results(self, nid, since=0, limit=100):
        return {"results": [{"target": "servicio-salud", "kind": "http_get", "outcome": self.outcome.get(nid, "ok"),
                             "http": {"status": 200}, "latency_ms": {"total": 1.5}, "seq": 1, "ts": self.clock(),
                             "link": {"local_ip": "127.0.0.1"}}]}


class Reloj:
    def __init__(self):
        # al principio del minuto en curso (nunca por delante del reloj real): los saltos de 10 s o 70 s caen siempre en el
        # hueco esperado y ninguna orden llega a parecer caducada (la antigüedad de una orden usa el reloj real al crearla)
        self.t = int(time.time() // 60) * 60 + 1.0

    def __call__(self):
        return self.t


def _pub(datos=None):
    d = datos or tempfile.mkdtemp(prefix="nodos-")
    clk = Reloj()
    co = FakeCoordinator(clk)
    pub = NP.Publicador(co, d, clock=clk, read_secret=lambda p: open(p, "rb").read().decode().strip()
                        if not p.endswith(".tok") else _leer_tok(p))
    return pub, co, clk, d


def _leer_tok(p):
    from cauce.secrets_store import read_secret
    return read_secret(p).strip()


def _orden(d, op, nid, **kw):
    return NR.submit_order(d, op, nid, "prueba", **kw)


def _caida(pub, co, clk, nid="casa2", fallos=NP.OFFLINE_AFTER):
    """Desconexión REAL: el nodo deja de responder en ``fallos`` comprobaciones seguidas (la 1.ª al ritmo normal y las
    siguientes a RECHECK_S, que es cuando el publicador vuelve a mirar)."""
    co.online[nid] = False
    clk.t += NP.CHECK_S + 10
    pub.tick()
    for _ in range(fallos - 1):
        clk.t += NP.RECHECK_S
        pub.tick()


def _vuelta(pub, co, clk, nid="casa2", ok=NP.RECOVER_OK):
    co.online[nid] = True
    clk.t += NP.CHECK_S                 # desconectado: se sigue mirando al ritmo normal
    pub.tick()
    for _ in range(ok - 1):             # «recuperando»: se confirma antes
        clk.t += NP.RECHECK_S
        pub.tick()


class ConstantesTest(unittest.TestCase):
    def test_el_publicador_y_el_motor_comparten_nombres(self):
        self.assertEqual((NP.STATUS_FILE, NP.ORDERS_DIR, NP.PID_FILE, NP.ORDER_TTL_S),
                         (NR.STATUS_FILE, NR.ORDERS_DIR, NR.PID_FILE, NR.ORDER_TTL_S))
        self.assertTrue(NP.pid_alive(os.getpid()))
        self.assertFalse(NP.pid_alive(2 ** 22 + 99))


class OrdenesTest(unittest.TestCase):
    def test_validaciones(self):
        d = tempfile.mkdtemp()
        with self.assertRaises(NR.OrderError) as cm:
            _orden(d, "register", "casa2", url="http://192.168.1.9:8790", token=TOKEN)
        self.assertEqual(cm.exception.code, "address_not_allowed")
        with self.assertRaises(NR.OrderError):
            _orden(d, "register", "casa2", url="http://ejemplo.com:8790", token=TOKEN)
        with self.assertRaises(NR.OrderError):
            _orden(d, "register", "casa2", url="http://100.100.2.3:8790/ruta", token=TOKEN)
        with self.assertRaises(NR.OrderError):
            _orden(d, "register", "casa2", url="http://100.100.2.3:8790", token="no-es-credencial")
        with self.assertRaises(NR.OrderError):
            _orden(d, "register", "Casa 2", url="http://100.100.2.3:8790", token=TOKEN)
        with self.assertRaises(NR.OrderError):
            _orden(d, "queries", "casa2", queries="start", interval_s=5)
        self.assertEqual(os.listdir(os.path.join(d, NR.ORDERS_DIR)) if os.path.isdir(os.path.join(d, NR.ORDERS_DIR)) else [], [])

    def test_la_credencial_no_queda_en_la_orden(self):
        d = tempfile.mkdtemp()
        r = _orden(d, "register", "casa2", url="http://100.100.2.3:8790", token=TOKEN, name="Casa")
        self.assertNotIn(TOKEN, json.dumps(r))
        with open(os.path.join(d, NR.ORDERS_DIR, r["order_id"] + ".json"), encoding="utf-8") as fh:
            self.assertNotIn("A" * 20, fh.read())


class PublicadorTest(unittest.TestCase):
    def test_registrar_nombrar_consultar_y_retirar(self):
        pub, co, clk, d = _pub()
        r = _orden(d, "register", "casa2", url="http://100.100.2.3:8790", token=TOKEN, name="Casa de Ronaldo")
        pub.tick()
        self.assertEqual(co.registry.nodes["casa2"]["token"], TOKEN)
        self.assertEqual(os.listdir(os.path.join(d, NR.ORDERS_DIR)), [])           # orden y .tok borrados
        v = NR.view(d, clk())
        n = v["nodes"][0]
        self.assertEqual((n["state"], n["name"], n["queries"]["active"], v["publisher"]["state"]), ("online", "Casa de Ronaldo", False, "activo"))
        self.assertTrue(v["orders"][0]["ok"])
        self.assertNotIn(TOKEN, json.dumps(v))
        self.assertEqual(co.runs, [])                                               # registrar NO activa consultas
        _orden(d, "rename", "casa2", name="Domicilio 2")
        _orden(d, "queries", "casa2", queries="start", interval_s=60)
        pub.tick()
        self.assertEqual(NR.view(d, clk())["nodes"][0]["name"], "Domicilio 2")
        self.assertEqual(len(co.runs), 1)
        self.assertTrue(co.runs[0][2].startswith("auto-casa2-servicio-salud-"))
        clk.t += 10
        pub.tick()
        self.assertEqual(len(co.runs), 1)                                           # mismo hueco: no se repite
        clk.t += 70
        pub.tick()
        self.assertEqual(len(co.runs), 2)
        _orden(d, "queries", "casa2", queries="pause")
        clk.t += 200
        pub.tick()
        self.assertEqual(len(co.runs), 2)
        _orden(d, "remove", "casa2")
        pub.tick()
        self.assertEqual(NR.view(d, clk())["nodes"], [])
        self.assertIn("Revoque", NR.view(d, clk())["orders"][0]["message"])

    def test_restriccion_pausa_el_nodo_y_no_cambia_de_nodo(self):
        pub, co, clk, d = _pub()
        for nid, ip in (("casa2", "100.100.2.3"), ("casa3", "100.100.2.4")):
            _orden(d, "register", nid, url=f"http://{ip}:8790", token=TOKEN)
        pub.tick()
        co.outcome["casa2"] = "blocked_by_target"
        _orden(d, "queries", "casa2", queries="start", interval_s=60)
        pub.tick()
        v = {n["id"]: n for n in NR.view(d, clk())["nodes"]}
        self.assertFalse(v["casa2"]["queries"]["active"])
        self.assertTrue(v["casa2"]["queries"]["paused_by_restriction"])
        self.assertIn("No se cambia de nodo", v["casa2"]["queries"]["paused_reason"])
        self.assertEqual({r[0] for r in co.runs}, {"casa2"})                        # casa3 no recibe nada
        self.assertIn("restriccion", [e["kind"] for e in NR.view(d, clk())["events"]])
        n_runs = len(co.runs)
        clk.t += 600
        pub.tick()
        self.assertEqual(len(co.runs), n_runs)                                      # no se reanuda sola

    def test_desconexion_y_recuperacion(self):
        pub, co, clk, d = _pub()
        _orden(d, "register", "casa2", url="http://100.100.2.3:8790", token=TOKEN)
        _orden(d, "queries", "casa2", queries="start", interval_s=60)
        pub.tick()
        n_runs = len(co.runs)
        _caida(pub, co, clk)
        n0 = NR.view(d, clk())["nodes"][0]
        self.assertEqual((n0["state"], n0["availability"]["display"]), ("offline", "desconectado"))
        clk.t += 120
        pub.tick()
        self.assertEqual(len(co.runs), n_runs)                                      # sin nodo no se consulta
        _vuelta(pub, co, clk)
        kinds = [e["kind"] for e in NR.view(d, clk())["events"]]
        self.assertEqual(kinds[:3], ["recuperado", "desconexion", "fallo_puntual"])
        self.assertTrue(NR.view(d, clk())["nodes"][0]["queries"]["active"])        # las consultas siguen activas
        self.assertLessEqual(len(co.runs), n_runs + 1)                              # sin ponerse al día

    def test_orden_caducada_y_orden_mala_no_paran_al_publicador(self):
        pub, co, clk, d = _pub()
        r = _orden(d, "register", "casa2", url="http://100.100.2.3:8790", token=TOKEN)
        clk.t += NR.ORDER_TTL_S + 120
        pub.tick()
        clk.t = time.time()
        _orden(d, "rename", "inexistente", name="x")
        pub.tick()
        v = NR.view(d, clk())
        self.assertEqual(v["nodes"], [])
        self.assertEqual({o["code"] for o in v["orders"]}, {"expired", "unknown_node"})
        self.assertEqual(os.listdir(os.path.join(d, NR.ORDERS_DIR)), [])

    def test_informacion_vigente_o_antigua_y_supervision_del_proceso(self):
        pub, co, clk, d = _pub()
        _orden(d, "register", "casa2", url="http://100.100.2.3:8790", token=TOKEN)
        pub.tick()
        v = NR.view(d, clk())
        self.assertEqual((v["publisher"]["state"], v["nodes"][0]["info_antigua"], v["stale"]), ("activo", False, False))
        v = NR.view(d, clk() + 60)                    # el publicador dejó de latir
        self.assertEqual((v["publisher"]["state"], v["nodes"][0]["state"], v["nodes"][0]["last_state"]), ("sin_latidos", "sin_actualizar", "online"))
        with open(os.path.join(d, NR.STATUS_FILE), encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["publisher"]["pid"] = 2 ** 22 + 12345      # proceso que ya no existe
        with open(os.path.join(d, NR.STATUS_FILE), "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        v = NR.view(d, clk())
        self.assertEqual((v["publisher"]["state"], v["nodes"][0]["info_antigua"]), ("detenido", True))
        self.assertIn("DETENIDO", v["note"])
        self.assertEqual(NR.view(tempfile.mkdtemp(), clk())["publisher"]["state"], "no_iniciado")


class ApiNodosTest(unittest.TestCase):
    def setUp(self):
        self.eng, _ = sim_engine()
        self.api = CauceAPI(self.eng, "127.0.0.1", 0)
        self.api.start()
        self.admin = CauceClient(self.api.token, port=self.api.port)
        self.read = self.admin.create_token("monitor", "read")["token"]
        self.data = self.eng.cfg["data_dir"]

    def tearDown(self):
        self.api.stop()

    def raw(self, method, path, token, body=None, origin=None):
        h = http.client.HTTPConnection("127.0.0.1", self.api.port, timeout=5)
        hd = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        if origin:
            hd["Origin"] = origin
        h.request(method, path, body=json.dumps(body) if body is not None else None, headers=hd)
        r = h.getresponse()
        return r.status, json.loads(r.read() or b"null")

    def test_ordenes_por_la_api(self):
        st, b = self.raw("POST", "/api/v1/remote-nodes", self.api.token,
                         {"id": "casa2", "url": "http://100.100.2.3:8790", "name": "Casa", "token": TOKEN})
        self.assertEqual(st, 202)
        self.assertNotIn(TOKEN, json.dumps(b))
        self.assertEqual(b["publisher"], "no_iniciado")
        st, b = self.raw("POST", "/api/v1/remote-nodes", self.api.token, {"id": "casa3", "url": "http://8.8.8.8:8790", "token": TOKEN})
        self.assertEqual((st, b["error"]["code"]), (403, "address_not_allowed"))
        st, _ = self.raw("POST", "/api/v1/remote-nodes", self.api.token, {"id": "casa3", "url": "http://100.100.2.3:8790", "token": TOKEN, "x": 1})
        self.assertEqual(st, 400)
        st, b = self.raw("POST", "/api/v1/remote-nodes/casa2/queries", self.api.token, {"action": "start", "interval_s": 120})
        self.assertEqual(st, 202)
        st, b = self.raw("DELETE", "/api/v1/remote-nodes/casa2", self.api.token, {})
        self.assertEqual(st, 202)
        v = self.raw("GET", "/api/v1/remote-nodes", self.api.token)[1]
        self.assertEqual(sorted(o["op"] for o in v["pending_orders"]), ["queries", "register", "remove"])
        # la auditoría nunca lleva la credencial
        ev = json.dumps(self.admin.events(limit=300))
        self.assertNotIn("A" * 20, ev)
        self.assertIn("remote.order", ev)

    def test_solo_administrador_y_origen_local(self):
        for m, p in (("GET", "/api/v1/remote-nodes"), ("POST", "/api/v1/remote-nodes"),
                     ("DELETE", "/api/v1/remote-nodes/casa2"), ("POST", "/api/v1/remote-nodes/casa2/queries"),
                     ("POST", "/api/v1/remote-nodes/casa2/name")):
            st, _ = self.raw(m, p, self.read, {} if m != "GET" else None)
            self.assertEqual(st, 403, p)
        st, _ = self.raw("POST", "/api/v1/remote-nodes/casa2/queries", self.api.token, {"action": "pause"},
                         origin="https://malicioso.example")
        self.assertEqual(st, 403)


if __name__ == "__main__":
    unittest.main()


class OrdenDeLasOrdenesTest(unittest.TestCase):
    def test_se_atienden_en_el_orden_en_que_se_dieron(self):
        d = tempfile.mkdtemp()
        ids = [NR.submit_order(d, "queries", f"nodo{i:02d}", "t", queries="pause")["order_id"] for i in range(200)]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(set(ids)), 200)


class HistorialTest(unittest.TestCase):
    """E21: historial persistente sin duplicados, pausa por defecto al iniciar y enfriamiento del destino."""

    def _consultas(self, pub, d, co, clk):
        _orden(d, "register", "casa2", url="http://100.100.2.3:8790", token=TOKEN, name="Casa")
        _orden(d, "queries", "casa2", queries="start", interval_s=60)
        pub.tick()

    def test_el_historial_no_duplica_ni_con_lecturas_repetidas_ni_tras_reiniciar(self):
        pub, co, clk, d = _pub()
        co.results = [{"target": "servicio-salud", "kind": "http_get", "outcome": "ok", "http": {"status": 200},
                       "latency_ms": {"total": 1.5}, "seq": s, "finished_at": clk.t + s, "request_id": f"auto-casa2-x-{s}",
                       "link": {"local_ip": "127.0.0.1"}} for s in (1, 2, 3)]
        co.fetch_results = lambda nid, since=0, limit=100: {"results": list(co.results)}
        self._consultas(pub, d, co, clk)
        pub.check_all()
        pub.check_all()                                              # lectura repetida del mismo nodo
        with open(os.path.join(d, NP.HISTORY_FILE), encoding="utf-8") as fh:
            rows = [json.loads(x) for x in fh]
        self.assertEqual([r["seq"] for r in rows], [1, 2, 3])
        self.assertTrue(all(r["origin"] == "automatica" and r["node_name"] == "Casa" for r in rows))
        pub2 = NP.Publicador(co, d, clock=clk, read_secret=pub._read_secret)
        pub2.check_all()                                             # otro proceso del publicador, mismos resultados
        co.results.append({**co.results[0], "seq": 4, "finished_at": clk.t + 4, "request_id": "manual-1"})
        pub2.check_all()
        with open(os.path.join(d, NP.HISTORY_FILE), encoding="utf-8") as fh:
            rows = [json.loads(x) for x in fh]
        self.assertEqual([r["seq"] for r in rows], [1, 2, 3, 4])
        self.assertEqual(rows[-1]["origin"], "manual")
        pub2.publish()
        v = NR.view(d, clk())
        self.assertEqual([h["seq"] for h in v["history"]][:2], [4, 3])
        self.assertNotIn("interface", NR.status_view(d, clk())["history"][0])
        self.assertNotIn("100.100.2.3", json.dumps(NR.status_view(d, clk())))     # la vista read no lleva direcciones

    def test_tras_reiniciar_las_consultas_siguen_pausadas_y_no_se_repiten_eventos(self):
        pub, co, clk, d = _pub()
        self._consultas(pub, d, co, clk)
        _caida(pub, co, clk)
        n_ev = len(NR.view(d, clk())["events"])
        pub2 = NP.Publicador(co, d, clock=clk, read_secret=pub._read_secret)
        pub2.tick()
        v = NR.view(d, clk())
        self.assertFalse(v["nodes"][0]["queries"]["active"])
        self.assertIn("por defecto", v["nodes"][0]["queries"]["paused_reason"])
        kinds = [e["kind"] for e in v["events"]]
        self.assertEqual(kinds.count("desconexion"), 1)              # el reinicio no repite la desconexión
        self.assertEqual(len(v["events"]), n_ev + 1)                 # solo el aviso de «pausadas al iniciar»

    def test_un_destino_en_enfriamiento_no_se_consulta(self):
        pub, co, clk, d = _pub()
        orig = co.check
        co.check = lambda nid: {**orig(nid), "cooling_down": {"servicio-salud": 800.0}}
        self._consultas(pub, d, co, clk)
        self.assertEqual(co.runs, [])


class VistaReadTest(unittest.TestCase):
    def test_estado_para_monitor_distingue_desconexion_recuperacion_y_restriccion(self):
        pub, co, clk, d = _pub()
        _orden(d, "register", "casa2", url="http://100.100.2.3:8790", token=TOKEN, name="Casa")
        _orden(d, "queries", "casa2", queries="start", interval_s=60)
        pub.tick()
        _caida(pub, co, clk)
        _vuelta(pub, co, clk)
        co.outcome["casa2"] = "blocked_by_target"
        _orden(d, "queries", "casa2", queries="start", interval_s=60)
        clk.t += 70
        pub.tick()
        v = NR.status_view(d, clk())
        self.assertEqual([e["kind"] for e in v["events"]][:3], ["restriccion", "consultas", "recuperado"])
        self.assertIn("desconexion", [e["kind"] for e in v["events"]])
        self.assertTrue(v["nodes"][0]["queries"]["paused_by_restriction"])
        self.assertEqual((v["publisher"], v["stale"]), ("activo", False))
