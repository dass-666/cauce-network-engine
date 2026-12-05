"""E27 · multinodo y multiconexión: conexiones por nodo, coordinación global y vistas. Todo SIMULADO (127.0.0.1)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cauce import nodos_remotos as NR
from helpers import LIMITES_LAB, autorizar_lab  # noqa: F401
from cauce.remote import nodeconfig
from cauce.remote.agent import NodeAgent
from cauce.remote.coordinator import Coordinator, CoordinatorError, NodeClient
from cauce.remote.fleet import FleetError, LocationRegistry, OperationLedger, ServiceGuard, independence, link_view
from cauce.remote.links import LinkError, LinkManager, resolve
from cauce.tokens import TokenStore

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def _specs():
    return [{"id": "eth", "name": "eth", "role": "principal", "provider": "isp-a", "match": {"kind": "ethernet"}, "probe": "pp"},
            {"id": "tel", "name": "tel", "role": "respaldo", "provider": "movil", "match": {"kind": "tether"}, "probe": "pp"}]


IFACES = [{"name": "Ethernet", "kind": "ethernet", "ips": ["10.0.0.2"], "gateway": "10.0.0.1"},
          {"name": "Ethernet 2", "kind": "tether", "ips": ["10.9.0.2"], "gateway": "10.9.0.1"}]


class LinkManagerTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="e27-links-")
        self.clock = Clock()
        self.down: set = set()
        self.ifaces = list(IFACES)
        self.calls: list = []

        def probe(target, ip):
            self.calls.append(ip)
            if ip in self.down:
                return {"ok": False, "outcome": "connect_failed", "latency_ms": {"total": 5}, "link": {"local_ip": None}}
            return {"ok": True, "outcome": "ok", "latency_ms": {"total": 20}, "link": {"local_ip": ip}}
        self.lm = LinkManager(_specs(), {"enabled": True, "fail_after": 2, "recover_after": 2, "hold_s": 30, "max_age_s": 120,
                                         "probe_interval_s": 30},
                              lambda: {"state": "fresh", "interfaces": self.ifaces}, probe, self.d, clock=self.clock)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def states(self):
        return {x["id"]: x["state"] for x in self.lm.snapshot()["links"]}

    def test_desconocido_antes_de_medir_y_disponible_despues(self):
        self.assertEqual(self.states(), {"eth": "desconocido", "tel": "desconocido"})
        self.lm.measure_once()
        self.assertEqual(self.states(), {"eth": "disponible", "tel": "disponible"})
        self.assertEqual(self.lm.snapshot()["continuity"]["active"], "eth")

    def test_recien_arrancado_mide_en_cuanto_hay_adaptadores_sin_esperar_el_intervalo(self):
        """Regresión del intermitente del escenario 11: tras reiniciar, la 1.ª medición caía con la detección de
        adaptadores aún «pending» y la siguiente llegaba un intervalo entero después (30 s en un equipo real); mientras,
        toda consulta fallaba con link_unavailable."""
        snap = {"state": "pending", "interfaces": []}
        lm = LinkManager(_specs(), {"enabled": True, "probe_interval_s": 30}, lambda: snap,
                         lambda t, ip: {"ok": True, "outcome": "ok", "latency_ms": {"total": 1}, "link": {"local_ip": ip}},
                         self.d)
        self.assertFalse(lm.measure_once())
        lm.start()
        try:
            time.sleep(0.2)
            snap.update(state="fresh", interfaces=self.ifaces)
            deadline = time.time() + 3
            while lm.measurements == 0 and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(lm.measurements, 1)
            self.assertEqual(lm.select(None, None)[0], "eth")
        finally:
            lm.stop()

    def test_un_fallo_suelto_no_conmuta_y_la_perdida_confirmada_si(self):
        self.lm.measure_once()
        self.down.add("10.0.0.2")
        self.clock.t += 30
        self.lm.measure_once()
        self.assertEqual(self.states()["eth"], "degradado")
        self.assertEqual(self.lm.active, "eth")
        self.clock.t += 30
        self.lm.measure_once()
        self.assertEqual(self.states()["eth"], "sin_internet")
        self.assertEqual(self.lm.active, "tel")
        self.assertEqual(self.lm.select(None, None), ("tel", "10.9.0.2"))

    def test_vuelta_a_la_principal_solo_tras_hold(self):
        self.lm.measure_once()
        self.down.add("10.0.0.2")
        for _ in range(2):
            self.clock.t += 30
            self.lm.measure_once()
        self.down.clear()
        self.clock.t += 30
        self.lm.measure_once()
        self.assertEqual(self.states()["eth"], "recuperando")
        self.clock.t += 30
        self.lm.measure_once()
        self.assertEqual(self.states()["eth"], "disponible")
        self.assertEqual(self.lm.active, "tel", "no vuelve en cuanto responde: espera hold_s")
        self.clock.t += 31
        self.lm.measure_once()
        self.assertEqual(self.lm.active, "eth")
        kinds = [e["kind"] for e in self.lm.snapshot()["events"]]
        self.assertIn("conmutacion", kinds)
        self.assertIn("vuelta", kinds)

    def test_adaptador_desaparecido_es_sin_enlace_no_sin_internet(self):
        self.lm.measure_once()
        self.ifaces = [IFACES[1]]
        self.clock.t += 30
        self.lm.measure_once()
        self.assertEqual(self.states()["eth"], "sin_enlace")
        self.assertEqual(self.lm.active, "tel")

    def test_restriccion_no_es_fallo_ni_conmuta(self):
        def blocked(target, ip):
            return {"ok": False, "outcome": "blocked_by_target", "latency_ms": {}, "link": {"local_ip": ip}}
        self.lm._probe = blocked
        self.lm.measure_once()
        self.assertEqual(self.states(), {"eth": "restringido", "tel": "restringido"})
        self.assertEqual(self.lm.active, "eth")
        self.assertEqual(self.lm.switches, 0)

    def test_respuesta_por_otra_ip_no_cuenta_como_correcta(self):
        self.lm._probe = lambda t, ip: {"ok": True, "outcome": "ok", "latency_ms": {"total": 1}, "link": {"local_ip": "1.2.3.4"}}
        for _ in range(2):
            self.clock.t += 30
            self.lm.measure_once()
        snap = {x["id"]: x for x in self.lm.snapshot()["links"]}
        self.assertEqual(snap["eth"]["state"], "sin_internet")
        self.assertEqual(snap["eth"]["last_outcome"], "ruta_distinta")

    def test_estado_sobrevive_a_un_reinicio_sin_dar_por_buena_la_medicion(self):
        self.lm.measure_once()
        self.down.add("10.0.0.2")
        for _ in range(2):
            self.clock.t += 30
            self.lm.measure_once()
        lm2 = LinkManager(_specs(), self.lm.cont, self.lm._snapshot, self.lm._probe, self.d, clock=self.clock)
        self.assertEqual(lm2.active, "tel")
        self.assertEqual({x["id"]: x["state"] for x in lm2.snapshot()["links"]}["eth"], "desconocido")
        self.assertIn("reinicio", [e["kind"] for e in lm2.snapshot()["events"]])

    def test_medicion_caducada(self):
        self.lm.measure_once()
        self.clock.t += 500
        self.assertEqual(set(self.states().values()), {"caducada"})

    def test_conexion_pedida_no_autorizada_para_el_destino(self):
        self.lm.measure_once()
        with self.assertRaises(LinkError) as cm:
            self.lm.select("tel", ["eth"])
        self.assertEqual(cm.exception.code, "link_not_allowed")
        self.assertIsNone(self.lm.backup_for("eth", ["eth"]))

    def test_resolve_no_adivina_entre_dos_del_mismo_tipo(self):
        two = [{"name": "Wi-Fi", "kind": "wifi", "ips": ["1.1.1.1"]}, {"name": "Wi-Fi 2", "kind": "wifi", "ips": ["2.2.2.2"]}]
        self.assertIsNone(resolve({"match": {"kind": "wifi"}}, two))
        self.assertEqual(resolve({"match": {"name": "Wi-Fi 2"}}, two)["ips"], ["2.2.2.2"])


class NodeConfigE27Test(unittest.TestCase):
    def _cfg(self, **over):
        base = {"node_id": "n1", "targets": {"pp": {"kind": "http_get", "url": "http://127.0.0.1:9/x"},
                                             "dd": {"kind": "dns_resolve", "host": "localhost"}},
                "links": _specs(), "continuity": {"enabled": True}}
        base.update(over)
        return base

    def test_configuracion_valida(self):
        c = nodeconfig.validate(nodeconfig._merge(nodeconfig.DEFAULTS, self._cfg(location={"id": "casa-x", "name": "Casa"})))
        self.assertEqual([x["id"] for x in c["links"]], ["eth", "tel"])
        self.assertEqual(c["links"][0]["provider"], "isp-a")

    def test_rechazos(self):
        bad = [
            self._cfg(links=[dict(_specs()[0], probe="dd")]),                     # medición por DNS: no enlazable
            self._cfg(links=[dict(_specs()[0]), dict(_specs()[1], role="principal")]),
            self._cfg(links=[dict(_specs()[0], match={})]),
            self._cfg(links=[dict(_specs()[0], extra=1)]),
            self._cfg(links=[_specs()[0]]),                                        # continuidad sin respaldo
            self._cfg(links=None),
            self._cfg(targets={"pp": {"kind": "http_get", "url": "http://x.mx/", "links": ["nope"]}}),
            self._cfg(location={"id": "Casa X"}),
        ]
        for b in bad:
            with self.assertRaises(nodeconfig.NodeConfigError, msg=str(b)[:120]):
                nodeconfig.validate(nodeconfig._merge(nodeconfig.DEFAULTS, b))

    def test_sin_links_es_el_comportamiento_anterior(self):
        c = nodeconfig.validate(nodeconfig._merge(nodeconfig.DEFAULTS, {"node_id": "n1", "targets": {
            "pp": {"kind": "http_get", "url": "http://127.0.0.1:9/x"}}}))
        self.assertIsNone(c["links"])
        self.assertFalse(c["continuity"]["enabled"])


class FleetTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="e27-fleet-")
        self.clock = Clock()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_domicilio_exige_autorizacion_y_respeta_servicios_y_caducidad(self):
        loc = LocationRegistry(self.d, self.clock)
        with self.assertRaises(FleetError):
            loc.add("casa-x", "Casa X", "", "", ["svc"])
        loc.add("casa-x", "Casa X", "Titular", "doc firmado", ["svc", "a.b.example"], expires_at=2000.0)
        self.assertEqual(loc.permits("casa-x", "svc"), (True, "ok"))
        self.assertFalse(loc.permits("casa-x", "otro")[0])
        self.clock.t = 2001
        self.assertIn("caducada", loc.permits("casa-x", "svc")[1])
        self.clock.t = 1000
        loc.retire("casa-x", "fin")
        self.assertFalse(loc.permits("casa-x", "svc")[0])
        ok, why = loc.permits(None, "svc")              # E27.1: sin domicilio, solo supervisión (nunca ejecución)
        self.assertFalse(ok)
        self.assertIn("solo supervisión", why)

    def test_bloqueo_global_persistente_y_limites(self):
        g = ServiceGuard(self.d, self.clock)
        g.set_limits("svc", {"per_minute": 2, "min_interval_s": 0, "max_concurrent": 1, "block_pause_s": 900},
                     "autorización del servicio (prueba)", "op")          # declarados y guardados: sobreviven al reinicio
        g.admit("svc")
        with self.assertRaises(FleetError) as cm:
            g.admit("svc")
        self.assertEqual(cm.exception.code, "service_busy")
        g.release("svc")
        g.admit("svc")
        g.release("svc")
        with self.assertRaises(FleetError) as cm:
            g.admit("svc")
        self.assertEqual(cm.exception.code, "service_rate_limited")
        self.clock.t += 61
        self.assertIsNone(g.note("svc", "ok", "n1"))
        b = g.note("svc", "blocked_by_target", "n1", "eth", retry_after=1800, http_status=429)
        self.assertEqual(b["until"], self.clock.t + 1800)
        g2 = ServiceGuard(self.d, self.clock)              # reinicio del coordinador
        with self.assertRaises(FleetError) as cm:
            g2.admit("svc")
        self.assertEqual(cm.exception.code, "service_restricted")
        g2.lift("svc", "op")
        g2.admit("svc")
        g2.pause_all("op", "revisión")
        with self.assertRaises(FleetError) as cm:
            ServiceGuard(self.d, self.clock).admit("otro")
        self.assertEqual(cm.exception.code, "paused")

    def test_registro_de_operaciones(self):
        led = OperationLedger(self.d, self.clock)
        self.assertIsNone(led.begin("op-00000001", "n1", "t", "svc", None))
        self.assertEqual(led.begin("op-00000001", "n1", "t", "svc", None)["state"], "sent")   # en curso: no se reenvía
        led.finish("op-00000001", "ok")
        self.assertIsNone(led.begin("op-00000001", "n1", "t", "svc", None), "terminada: recuperar la respuesta es inocuo")
        self.assertIsNotNone(led.begin("op-00000001", "n2", "t", "svc", None), "mismo id en otro nodo: no")
        led.begin("op-00000002", "n1", "t", "svc", None)
        led2 = OperationLedger(self.d, self.clock)        # reinicio con una en curso
        self.assertEqual(led2.ops["op-00000002"]["state"], "uncertain")
        self.assertEqual(led2.begin("op-00000002", "n1", "t", "svc", None)["state"], "uncertain")
        with self.assertRaises(FleetError):
            led2.resolve("op-00000001", "ejecutada", "op")
        self.assertEqual(led2.resolve("op-00000002", "no_ejecutada", "Diego")["state"], "resolved")

    def test_independencia_nunca_se_infiere(self):
        links = [{"id": "eth", "gateway": "192.168.1.1", "provider": "isp"}, {"id": "wifi", "gateway": "192.168.1.1", "provider": "isp"},
                 {"id": "tel", "gateway": "10.0.0.1", "provider": "otro"}]
        v = {(i["a"], i["b"]): i["verdict"] for i in independence(links)}
        self.assertEqual(v[("eth", "wifi")], "misma_red")
        self.assertEqual(v[("eth", "tel")], "sin_verificar", "proveedor declarado distinto NO basta")
        v = {(i["a"], i["b"]): i["verdict"] for i in independence(links, {"eth": "1.1.1.1", "tel": "2.2.2.2"})}
        self.assertEqual(v[("eth", "tel")], "salidas_distintas_verificadas")

    def test_link_view_marca_caducada_y_agente_anterior(self):
        self.assertEqual(link_view(None, 0, 0, False)["state"], "no_informado")
        snap = {"links": [{"id": "eth", "state": "disponible", "age_s": 5}], "continuity": {"max_age_s": 60}, "probe_interval_s": 30}
        self.assertEqual(link_view(snap, 100.0, 110.0, False)["links"][0]["state"], "disponible")
        self.assertEqual(link_view(snap, 100.0, 200.0, False)["links"][0]["state"], "caducada")
        self.assertEqual(link_view(snap, 100.0, 110.0, True)["links"][0]["state"], "caducada")


class _Svc:
    def __init__(self):
        self.hits = []
        self.slow = 0.0
        svc = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                svc.hits.append((self.path, self.client_address[0]))
                if self.path == "/limite":
                    self.send_response(429)
                    self.send_header("Retry-After", "60")
                else:
                    time.sleep(svc.slow if self.path == "/lento" else 0)
                    self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class AgentCoordinatorE27Test(unittest.TestCase):
    """Agente E27 en proceso + coordinador: diario de operaciones, conexiones, ubicación y bloqueo global."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="e27-agent-")
        self.svc = _Svc()
        b = f"http://127.0.0.1:{self.svc.port}"
        self.ifaces = [{"name": "Lo A", "kind": "ethernet", "ips": ["127.0.0.1"], "gateway": "g1"},
                       {"name": "Lo B", "kind": "tether", "ips": ["127.0.0.2"], "gateway": "g2"}]
        self.agents = []
        self.co = Coordinator(os.path.join(self.tmp, "coord"))
        self.co.locations.add("casa-a", "Casa A", "Titular", "doc", ["127.0.0.1"])
        self.co.guard.set_limits("127.0.0.1", dict(LIMITES_LAB), "límites de laboratorio (pruebas)", "pruebas")
        for nid in ("na", "nb"):
            cfg = nodeconfig.load(overrides={
                "node_id": nid, "data_dir": os.path.join(self.tmp, nid), "location": {"id": "casa-a", "name": "Casa A"},
                "limits": {"min_interval_per_target_s": 0.0, "timeout_s": 5.0},
                "targets": {"salud": {"kind": "http_get", "url": b + "/salud"}, "limite": {"kind": "http_get", "url": b + "/limite"},
                            "lento": {"kind": "http_get", "url": b + "/lento"}},
                "links": [{"id": "la", "role": "principal", "match": {"name": "Lo A"}, "probe": "salud"},
                          {"id": "lb", "role": "respaldo", "match": {"name": "Lo B"}, "probe": "salud"}],
                "continuity": {"enabled": True, "probe_interval_s": 600, "max_age_s": 600}})
            cfg["listen"]["port"] = 0
            os.makedirs(cfg["data_dir"], exist_ok=True)
            _, tok = TokenStore(os.path.join(cfg["data_dir"], "tokens.dat")).create("msi")
            ag = NodeAgent(cfg, interfaces=lambda: self.ifaces).start()
            self.agents.append((ag, tok, cfg))
            self.co.registry.add(nid, f"http://127.0.0.1:{ag.port}", tok, location_id="casa-a")
        for ag, _, _ in self.agents:
            deadline = time.time() + 10
            while ag._iface_snapshot()["state"] == "pending" and time.time() < deadline:
                time.sleep(0.05)
            ag.links.measure_once()

    def tearDown(self):
        for ag, _, _ in self.agents:
            ag.stop()
        self.svc.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_pausa_de_nodo_y_pausa_general_no_envian_nada(self):
        self.co.registry.update("na", status="pausado")
        with self.assertRaises(CoordinatorError) as cm:
            self.co.run("na", "salud")
        self.assertEqual(cm.exception.code, "node_paused")
        self.co.registry.update("na", status="activo")
        self.co.guard.pause_all("admin", "revisión")
        with self.assertRaises(CoordinatorError) as cm:
            self.co.run("nb", "salud")
        self.assertEqual(cm.exception.code, "paused")
        self.co.guard.resume_all("admin")
        self.assertEqual(self.co.run("na", "salud")["result"]["outcome"], "ok")

    def test_conexion_pedida_y_socket_verificado(self):
        r = self.co.run("na", "salud", link="lb")["result"]
        self.assertTrue(r["ok"])
        self.assertEqual(r["link"]["local_ip"], "127.0.0.2")
        self.assertEqual(r["link_used"]["link_id"], "lb")
        self.assertTrue(r["link_used"]["socket_matches_link"])
        self.assertEqual(self.svc.hits[-1], ("/salud", "127.0.0.2"))
        chk = self.co.check("na")
        self.assertIn("links", chk["features"])
        self.assertEqual(chk["node_location"], "casa-a")

    def test_bloqueo_global_entre_nodos(self):
        r = self.co.run("na", "limite")
        self.assertEqual(r["result"]["outcome"], "blocked_by_target")
        n = len(self.svc.hits)
        with self.assertRaises(CoordinatorError) as cm:
            self.co.run("nb", "salud")
        self.assertEqual(cm.exception.code, "service_restricted")
        self.assertEqual(len(self.svc.hits), n, "el otro nodo no llegó a tocar el servicio")

    def test_ubicacion_sin_ese_servicio(self):
        self.co.locations.retire("casa-a", "fin")
        with self.assertRaises(CoordinatorError) as cm:
            self.co.run("na", "salud")
        self.assertEqual(cm.exception.code, "location_not_permitted")

    def test_identificador_repetido_tras_reiniciar_el_agente_no_se_ejecuta(self):
        ag, tok, cfg = self.agents[0]
        c = NodeClient(f"http://127.0.0.1:{ag.port}", tok)
        r1 = c.call("POST", "/jobs", {"target": "lento", "request_id": "fijo-000001"})[0]
        ag.stop()
        cfg2 = dict(cfg, listen={"host": "127.0.0.1", "port": 0})
        ag2 = NodeAgent(cfg2, interfaces=lambda: self.ifaces).start()
        self.agents[0] = (ag2, tok, cfg2)
        lento = lambda: sum(1 for p, _ in self.svc.hits if p == "/lento")   # noqa: E731 (las mediciones van a /salud)
        n = lento()
        r2 = NodeClient(f"http://127.0.0.1:{ag2.port}", tok).call("POST", "/jobs",
                                                                     {"target": "lento", "request_id": "fijo-000001"})[0]
        self.assertTrue(r2["replayed"])
        self.assertEqual(r2["seq"], r1["seq"])
        self.assertEqual(lento(), n)

    def test_consulta_empezada_y_no_terminada_queda_incierta(self):
        ag, tok, cfg = self.agents[0]
        with open(os.path.join(cfg["data_dir"], "ops.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"request_id": "cortada-0001", "phase": "started", "target": "lento", "ts": 1}) + "\n")
        ag.stop()
        cfg2 = dict(cfg, listen={"host": "127.0.0.1", "port": 0})
        ag2 = NodeAgent(cfg2, interfaces=lambda: self.ifaces).start()
        self.agents[0] = (ag2, tok, cfg2)
        n = sum(1 for p, _ in self.svc.hits if p == "/lento")
        r = NodeClient(f"http://127.0.0.1:{ag2.port}", tok).call("POST", "/jobs",
                                                                   {"target": "lento", "request_id": "cortada-0001"})[0]
        self.assertEqual(r["outcome"], "uncertain")
        self.assertEqual(sum(1 for p, _ in self.svc.hits if p == "/lento"), n, "una consulta incierta no se repite")

    def test_agente_rechaza_conexion_si_no_hay_links(self):
        ag, tok, cfg = self.agents[0]
        with self.assertRaises(CoordinatorError) as cm:
            NodeClient(f"http://127.0.0.1:{ag.port}", tok).call("POST", "/jobs", {"target": "salud", "link": "zzz"})
        self.assertEqual(cm.exception.code, "unknown_link")
        with self.assertRaises(CoordinatorError) as cm:
            NodeClient(f"http://127.0.0.1:{ag.port}", tok).call("POST", "/jobs", {"target": "salud", "url": "http://x/"})
        self.assertEqual(cm.exception.code, "unsupported_field")


class VistasE27Test(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="e27-vista-")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _doc(self, **node):
        now = time.time()
        n = {"id": "n1", "state": "online", "checked_at": now, "location_id": "casa-a", "status": "activo",
             "availability": {"state": "disponible"}, "queries": {},
             "links": {"reported": True, "continuity": {"enabled": True, "active": "eth", "switches": 1},
                       "links": [{"id": "eth", "role": "principal", "state": "disponible", "local_ip": "192.168.1.9",
                                  "adapter": "Ethernet", "age_s": 3}],
                       "independence": [{"a": "eth", "b": "wifi", "verdict": "misma_red"}]}}
        n.update(node)
        doc = {"updated_at": now, "nodes": [n], "publisher": {"pid": os.getpid(), "tick_at": now},
               "locations": [{"id": "casa-a", "name": "Casa A", "status": "activa", "services": ["svc"],
                              "authorization": {"by": "Titular", "ref": "doc", "at": now}}],
               "fleet": {"guard": {"blocks": {"svc": {"reason": "blocked_by_target", "node_id": "n1", "remaining_s": 100}}},
                         "operations": {"summary": {"ok": 3, "uncertain": 1},
                                        "uncertain": [{"op_id": "abcdefgh", "node_id": "n1", "target": "t"}]}}}
        with open(os.path.join(self.d, NR.STATUS_FILE), "w", encoding="utf-8") as fh:
            json.dump(doc, fh)

    def test_vista_jerarquica_y_lectura_sin_ip(self):
        self._doc()
        v = NR.view(self.d, time.time())
        self.assertEqual(v["locations"][0]["nodes"], ["n1"])
        self.assertEqual(v["nodes"][0]["links"]["links"][0]["local_ip"], "192.168.1.9")
        self.assertEqual(v["fleet"]["blocked_services"][0]["service"], "svc")
        s = NR.status_view(self.d, time.time())
        txt = json.dumps(s)
        self.assertNotIn("192.168.1.9", txt)
        self.assertNotIn("Ethernet", txt)
        self.assertEqual(s["fleet"]["uncertain_operations"], 1)
        self.assertEqual(s["nodes"][0]["links"]["links"][0]["state"], "disponible")

    def test_revocado_se_muestra_revocado_y_sin_ubicacion_agrupado(self):
        self._doc(status="revocado", location_id=None)
        v = NR.view(self.d, time.time())
        self.assertEqual(v["nodes"][0]["availability"]["display"], "revocado")
        self.assertEqual(v["locations"][-1]["id"], "sin_ubicacion")

    def test_ordenes_nuevas_validan(self):
        with self.assertRaises(NR.OrderError):
            NR.submit_order(self.d, "location_add", "casa-b", "op", name="B", extra={"services": ["s"]})
        with self.assertRaises(NR.OrderError):
            NR.submit_order(self.d, "revoke", "n1", "op", extra={})
        with self.assertRaises(NR.OrderError):
            NR.submit_order(self.d, "op_resolve", "operacion", "op", extra={"op_id": "x", "decision": "ejecutada"})
        o = NR.submit_order(self.d, "location_add", "casa-b", "op", name="B",
                            extra={"authorized_by": "T", "authorization_ref": "doc", "services": ["svc.example"]})
        self.assertEqual(o["op"], "location_add")


@unittest.skipUnless(sys.platform.startswith("linux"), "el laboratorio enlaza sockets a 127.0.x.y (Linux en CI)")
class LaboratorioMultinodoTest(unittest.TestCase):
    def test_los_16_escenarios(self):
        out = tempfile.mkdtemp(prefix="e27-lab-out-")
        try:
            r = subprocess.run([sys.executable, os.path.join(RAIZ, "scripts", "e27", "laboratorio_multinodo.py"), "--out", out],
                               capture_output=True, text=True, timeout=600, cwd=RAIZ)
            with open(os.path.join(out, "laboratorio_multinodo.json"), encoding="utf-8") as fh:
                doc = json.load(fh)
            fallos = [(e["n"], e["error"]) for e in doc["escenarios"] if not e["ok"]]
            # el agente anterior se saca del historial de git: un clon superficial puede no tenerlo
            if len(fallos) == 1 and fallos[0][0] == 13 and "no se pudo obtener" in str(fallos[0][1]):
                self.skipTest("clon sin el commit 5c44077 para el agente anterior")
            self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-2000:])
            self.assertEqual(doc["pasan"], 16)
            self.assertTrue(doc["simulado"])
        finally:
            shutil.rmtree(out, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()


class SalidasPublicasTest(unittest.TestCase):
    """E27 · B/C: solo una IP PÚBLICA vista por un servidor propio externo demuestra la salida; 127.x/192.168.x no."""

    def setUp(self):
        from helpers import sim_engine
        self.eng, _ = sim_engine()
        self.c = self.eng.continuity

    def _consulta(self, usada, ip):
        import time as _t
        self.c.historial.appendleft({"tipo": "consulta", "usada": usada, "ip_vista": ip, "ts": _t.time()})

    def test_clase_de_salida(self):
        from cauce.continuidad import _salida
        self.assertEqual([_salida("8.8.8.8"), _salida("127.0.0.1"), _salida("192.168.1.9"), _salida(None)],
                         ["publica", "privada", "privada", "no_informada"])

    def test_sin_servidor_externo_no_hay_evidencia(self):
        self._consulta("sim-a", "127.0.0.1")
        self._consulta("sim-b", "10.0.0.5")
        v = self.c.view()
        self.assertEqual(v["salidas_publicas"]["veredicto"], "sin_evidencia")
        self.assertEqual(v["usada_ultima"]["salida_observada"], "privada")

    def test_dos_salidas_publicas_distintas_o_iguales(self):
        self._consulta("sim-a", "203.0.113.10")       # rango de documentación: no es global → no cuenta
        self.assertEqual(self.c.view()["salidas_publicas"]["veredicto"], "sin_evidencia")
        self._consulta("sim-a", "8.8.8.8")
        self._consulta("sim-b", "1.1.1.1")
        self.assertEqual(self.c.view()["salidas_publicas"]["veredicto"], "distintas")
        self._consulta("sim-b", "8.8.8.8")            # la más reciente de sim-b es la misma IP que sim-a
        self.assertEqual(self.c.view()["salidas_publicas"]["veredicto"], "alguna_igual")
        sv = self.c.status_view()
        self.assertNotIn("8.8.8.8", json.dumps(sv))   # la vista de lectura no da IP
