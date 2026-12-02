"""E17 · Gestión de conexiones: detección física, uso por conexión, salida del sistema, recuperación segura y
continuidad de sesión. Todo con el simulador o con datos fijados (sin tocar la red del equipo)."""
import http.client
import json
import os
import tempfile
import time
import unittest

from helpers import sim_engine

from cauce.api import CauceAPI
from cauce.audit import AuditLog
from cauce.client import CauceClient
from cauce.discovery.watch import SystemChangeWatcher
from cauce.discovery.windows import bus_of, classify, parse
from cauce.gestion import ConnectionPolicyStore, route_for
from cauce.models import Connection, Health, Kind, LinkState
from cauce.recovery import RecoveryCoordinator, TaskJournal
from cauce.sessions import SessionRegistry


def _ad(**kw):
    base = {"Name": "x", "InterfaceDescription": "", "ifIndex": 1, "Status": "Up", "MacAddress": "AA-BB-CC-DD-EE-01",
            "NdisPhysicalMedium": 14, "Virtual": False, "HardwareInterface": True}
    base.update(kw)
    return base


class DeteccionFisicaTest(unittest.TestCase):
    def test_bus_por_identificador_pnp(self):
        self.assertEqual(bus_of({"PnPDeviceID": r"USB\VID_04E8&PID_6863\R58M"}), "usb")
        self.assertEqual(bus_of({"PnPDeviceID": r"PCI\VEN_8086&DEV_43F0"}), "pci")
        self.assertEqual(bus_of({"PnPDeviceID": r"BTH\MS_BTHPAN\6&ac872f1"}), "bluetooth")
        self.assertEqual(bus_of({"PnPDeviceID": r"SWD\Wintun\{3721}"}), "software")
        self.assertIsNone(bus_of({}))

    def test_telefono_usb_es_fisico_aunque_windows_diga_no_hardware(self):
        k, virtual = classify(_ad(InterfaceDescription="Remote NDIS based Internet Sharing Device",
                                  PnPDeviceID=r"USB\VID_18D1&PID_4EE4\X", HardwareInterface=False))
        self.assertEqual((k, virtual), (Kind.TETHER, False))
        k, virtual = classify(_ad(InterfaceDescription="UsbNcm Host Device #2", PnPDeviceID=r"USB\VID_04E8\Y",
                                  NdisPhysicalMedium=0))
        self.assertEqual((k, virtual), (Kind.TETHER, False))

    def test_adaptador_ethernet_usb(self):
        k, virtual = classify(_ad(InterfaceDescription="Realtek USB GbE Family Controller", PnPDeviceID=r"USB\VID_0BDA\Z"))
        self.assertEqual((k, virtual), (Kind.ETHERNET, False))

    def test_bluetooth_pan_ya_no_queda_excluido_como_virtual(self):
        # Captura real de la MSI (01-12): HardwareInterface False, Virtual True, NdisPhysicalMedium 10
        k, virtual = classify(_ad(Name="Conexión de red Bluetooth", InterfaceDescription="Bluetooth Device (Personal Area Network)",
                                  PnPDeviceID=r"BTH\MS_BTHPAN\6&ac872f1&0&2", NdisPhysicalMedium=10,
                                  HardwareInterface=False, Virtual=True))
        self.assertEqual((k, virtual), (Kind.TETHER, False))

    def test_vpn_sigue_siendo_virtual(self):
        k, virtual = classify(_ad(Name="Tailscale", InterfaceDescription="Tailscale Tunnel", PnPDeviceID=r"SWD\Wintun\{x}",
                                  NdisPhysicalMedium=0, HardwareInterface=False, Virtual=True))
        self.assertEqual((k, virtual), (Kind.VPN, True))

    def test_parse_anota_bus_fisico_y_cable(self):
        payload = {"adapters": [
            _ad(Name="Ethernet", ifIndex=10, Status="Disconnected", PnPDeviceID=r"PCI\VEN_10EC", MediaConnectionState=2),
            _ad(Name="Wi-Fi", ifIndex=16, NdisPhysicalMedium=9, PnPDeviceID=r"PCI\VEN_8086", MediaConnectionState="Connected"),
        ], "addresses": [{"InterfaceIndex": 16, "IPAddress": "192.168.1.66", "AddressState": "Preferred"}],
            "routes": [{"ifIndex": 16, "NextHop": "192.168.1.254", "RouteMetric": 0}], "ipinterfaces": []}
        c = {x.name: x for x in parse(payload)}
        self.assertEqual((c["Ethernet"].bus, c["Ethernet"].physical, c["Ethernet"].media_connected), ("pci", True, False))
        self.assertEqual((c["Wi-Fi"].kind, c["Wi-Fi"].media_connected), (Kind.WIFI, True))
        self.assertIn("bus", c["Wi-Fi"].to_dict())


class _FakeNotify:
    """Imita NotifyAddrChange/NotifyRouteChange: devuelve 0 (cambio) unas veces y luego se queda bloqueada."""

    def __init__(self, n):
        import threading
        self.n, self.block = n, threading.Event()

    def _call(self, a, b):
        if self.n > 0:
            self.n -= 1
            return 0
        self.block.wait()
        return 0

    NotifyAddrChange = _call
    NotifyRouteChange = _call


class VigilanteTest(unittest.TestCase):
    def test_avisos_del_sistema_llegan_al_motor(self):
        got = []
        w = SystemChangeWatcher(got.append, api=_FakeNotify(2))
        self.assertTrue(w.start())
        for _ in range(50):
            if len(got) >= 2:
                break
            time.sleep(0.02)
        self.assertGreaterEqual(len(got), 2)
        self.assertTrue(w.view()["available"])
        w.stop()

    def test_el_motor_vuelve_a_detectar_al_recibir_un_aviso(self):
        eng, net = sim_engine()
        from cauce.simulator import SimLink
        net.plug(SimLink("sim-usb", "SIM Teléfono USB", Kind.TETHER, "192.168.42.129", "192.168.42.1", "203.0.113.7", 60))
        self.assertIsNone(eng.connection("sim-usb"))
        eng.signal_change("direcciones")
        eng._change_signal_at -= 5          # sin esperar la agrupación de ráfagas
        eng._stop.set()                     # una sola vuelta del ciclo de fondo
        eng._stop.clear()
        # ciclo manual equivalente al de fondo
        if eng._change_signal.is_set():
            eng._change_signal.clear()
            eng.refresh("aviso_del_sistema")
        self.assertIsNotNone(eng.connection("sim-usb"))
        self.assertEqual(eng.last_refresh["reason"], "aviso_del_sistema")


class UsoPorConexionTest(unittest.TestCase):
    def test_excluida_nunca_se_elige_y_sus_rutas_se_mueven(self):
        eng, _ = sim_engine()
        lease = eng.routes.acquire("app", "envio")
        self.assertEqual(lease.connection_id, "sim-a")
        r = eng.set_policy("sim-a", "excluida", "prueba")
        self.assertEqual(r["leases_moved"], 1)
        self.assertEqual(lease.connection_id, "sim-b")
        self.assertFalse(eng.routes.is_available("sim-a"))
        from cauce.routing import RouteError
        with self.assertRaises(RouteError) as cm:
            eng.routes.acquire("app", "pedida", "sim-a")
        self.assertEqual(cm.exception.code, "connection_excluded")

    def test_solo_explicita_no_se_usa_como_alternativa_pero_si_pedida(self):
        eng, net = sim_engine()
        eng.set_policy("sim-b", "solo_explicita", "prueba")
        lease = eng.routes.acquire("app", "envio")
        net.set_state("sim-a", "down")
        for _ in range(3):
            eng.health.check(eng.connection("sim-a"))
        self.assertEqual(eng.health.state_of("sim-a"), Health.DOWN)
        self.assertEqual(lease.connection_id, "sim-a")          # sin alternativa automática permitida
        pedida = eng.routes.acquire("app", "pedida", "sim-b")
        self.assertEqual(pedida.connection_id, "sim-b")

    def test_el_uso_se_guarda_por_mac_y_sobrevive(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "g.json")
        c = Connection("win-5", "Teléfono", "", Kind.TETHER, LinkState.UP, mac="02-00-00-00-42-01")
        ConnectionPolicyStore(p).set(c, "solo_explicita", "prueba")
        otro_id = Connection("win-9", "Teléfono", "", Kind.TETHER, LinkState.UP, mac="02:00:00:00:42:01")
        self.assertEqual(ConnectionPolicyStore(p).use_of(otro_id), "solo_explicita")
        with open(p, "w") as fh:
            fh.write("{roto")
        self.assertEqual(ConnectionPolicyStore(p).use_of(otro_id), "automatica")

    def test_uso_invalido(self):
        eng, _ = sim_engine()
        from cauce.engine import EngineError
        with self.assertRaises(EngineError):
            eng.set_policy("sim-a", "rotar", "x")


class SalidaDelSistemaTest(unittest.TestCase):
    CONNS = [Connection("win-16", "Wi-Fi", "", Kind.WIFI, LinkState.UP, ipv4=["192.168.1.66"]),
             Connection("win-33", "Tailscale", "", Kind.VPN, LinkState.UP, ipv4=["100.98.48.105"], is_virtual=True)]

    def test_destinos(self):
        f = lambda ip, port: {"1.1.1.1": "192.168.1.66", "100.100.100.100": "100.98.48.105"}.get(ip)
        r = route_for("1.1.1.1", 443, self.CONNS, local_ip_towards=f)
        self.assertEqual((r["kind"], r["connection"]["name"], r["managed_by_cauce"]), ("connection", "Wi-Fi", False))
        self.assertEqual(route_for("100.100.100.100", 443, self.CONNS, local_ip_towards=f)["kind"], "vpn_or_virtual")
        self.assertEqual(route_for("127.0.0.1", 9370, self.CONNS, local_ip_towards=f)["kind"], "loopback")
        self.assertEqual(route_for("10.9.9.9", 443, self.CONNS, local_ip_towards=f)["kind"], "no_route")
        r = route_for("portal.example", 443, self.CONNS, local_ip_towards=f, resolve=lambda h: "1.1.1.1")
        self.assertTrue(r["resolved_by_dns"])
        with self.assertRaises(ValueError):
            route_for("a b", 443, self.CONNS, local_ip_towards=f)


class RecuperacionTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.now = [1000.0]
        self.audit = AuditLog(os.path.join(self.d, "a.jsonl"))
        self.rc = RecoveryCoordinator(self.audit, os.path.join(self.d, "inc.json"), stabilize_s=10, clock=lambda: self.now[0])
        self.ops = []

    def up(self, available, in_use=()):
        return self.rc.update(True, set(available), set(in_use), {"a": "Fibra", "b": "LTE"}, lambda: self.ops)

    def test_ciclo_completo_con_estabilizacion_y_recaida(self):
        self.assertEqual(self.up({"a"}, {"a"}), "estable")
        self.ops = [{"type": "session", "id": "bs_1", "label": "forms", "connection_id": "a", "in_progress": True,
                     "requires_human": True}]
        self.assertEqual(self.up(set(), {"a"}), "sin_conexion")
        self.assertFalse(self.rc.allows_unsafe())
        self.now[0] += 3
        self.assertEqual(self.up({"a"}, {"a"}), "estabilizando")
        self.now[0] += 4
        self.assertEqual(self.up(set(), {"a"}), "sin_conexion")       # vuelve a caer: recaída
        self.now[0] += 2
        self.up({"a"}, {"a"})
        self.now[0] += 9
        self.assertEqual(self.up({"a"}, {"a"}), "estabilizando")
        self.now[0] += 2
        self.assertEqual(self.up({"a"}, {"a"}), "estable")
        self.assertTrue(self.rc.allows_unsafe())
        inc = self.rc.view()["recent"][0]
        self.assertEqual((inc["flaps"], inc["outcome"]), (1, "recuperada_con_revision"))
        self.assertEqual(inc["lost"][0]["name"], "Fibra")
        self.assertIn("NO lo reenvía", inc["operations"][0]["action"])

    def test_conexion_en_uso_cae_con_alternativa(self):
        self.up({"a", "b"}, {"a"})
        self.assertEqual(self.up({"b"}, {"a"}), "conmutada")
        self.assertEqual(self.up({"b"}, {"b"}), "estabilizando")       # la operación ya va por b

    def test_sin_mediciones_no_abre_incidentes(self):
        self.assertEqual(self.rc.update(False, set(), {"a"}, {}, lambda: []), "sin_mediciones")
        self.assertIsNone(self.rc.view()["current"])

    def test_incidente_abierto_sobrevive_al_reinicio_y_se_cierra_con_motivo(self):
        self.up({"a"}, {"a"})
        self.up(set(), {"a"})
        rc2 = RecoveryCoordinator(self.audit, os.path.join(self.d, "inc.json"), stabilize_s=10, clock=lambda: self.now[0])
        inc = rc2.view()["recent"][0]
        self.assertEqual(inc["outcome"], "motor_reiniciado")
        self.assertIsNotNone(inc["closed_at"])

    def test_registro_danado_no_bloquea(self):
        p = os.path.join(self.d, "malo.json")
        with open(p, "w") as fh:
            fh.write("{no json")
        rc = RecoveryCoordinator(self.audit, p)
        self.assertIsNotNone(rc.load_problem)
        self.assertTrue(any(n.startswith("malo.json.danado-") for n in os.listdir(self.d)))


class GateDeTareasTest(unittest.TestCase):
    def test_sin_red_estable_no_empieza_un_envio_no_idempotente(self):
        eng, net = sim_engine(recovery={"stabilize_s": 5})
        for cid in ("sim-a", "sim-b"):
            net.set_state(cid, "disconnected")
        eng.refresh()
        self.assertEqual(eng.update_recovery(), "sin_conexion")
        from cauce.engine import EngineError
        with self.assertRaises(EngineError) as cm:
            eng.start_task({"owner": "o", "steps": [{"url": "http://lab.sim/ok", "method": "POST"}]}, run_async=False)
        self.assertEqual((cm.exception.code, cm.exception.status), ("network_recovering", 409))
        # con clave de idempotencia sí puede intentarse (el destino deduplica); aquí falla por falta de ruta, no por la red
        with self.assertRaises(EngineError) as cm2:
            eng.start_task({"owner": "o", "steps": [{"url": "http://lab.sim/ok", "method": "POST",
                                                     "idempotency_key": "k1"}]}, run_async=False)
        self.assertEqual(cm2.exception.code, "no_route")


class DiarioDeTareasTest(unittest.TestCase):
    def test_tarea_a_medias_aparece_tras_reinicio_y_no_se_relanza(self):
        eng, net = sim_engine()
        from cauce.executor import Step
        lease = eng.routes.acquire("o", "envio")
        t = eng.executor.create("envio", "o", [Step("GET", "http://lab.sim/ok"), Step("POST", "http://lab.sim/ok")], lease)
        t.current_step = 1
        eng.journal.snapshot(eng.executor.all())
        j2 = TaskJournal(eng.journal.path, eng.audit)
        it = j2.view()
        self.assertEqual(len(it), 1)
        self.assertTrue(it[0]["requires_review"])
        self.assertIn("NO se repite", it[0]["advice"])
        self.assertTrue(j2.resolve(t.id, "persona")["resolved"])
        self.assertTrue(TaskJournal(eng.journal.path, eng.audit).view()[0]["resolved"])

    def test_tarea_terminada_no_aparece(self):
        eng, _ = sim_engine()
        eng.start_task({"owner": "o", "steps": [{"url": "http://lab.sim/ok"}]}, run_async=False)
        self.assertEqual(TaskJournal(eng.journal.path, eng.audit).view(), [])


class ContinuidadDeSesionTest(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.net = ["ok"]
        self.reg = SessionRegistry(AuditLog(os.path.join(tempfile.mkdtemp(), "a.jsonl")), lambda cid: self.net[0],
                                   lambda cid: True, max_sessions=2, clock=lambda: self.now[0])
        self.s = self.reg.register("t1", "forms", {"label": "forms", "authorized_by_user": True})

    def beat(self, **kw):
        self.now[0] += 1
        self.reg.heartbeat(self.s.id, "t1", {"status": "ok", **kw})

    def cont(self):
        self.reg.evaluate()
        return self.reg.view(self.s)["continuity"]

    def test_volver_la_conexion_no_es_conservar_la_sesion(self):
        self.beat()
        self.assertEqual(self.cont()["session"], "sin_cortes")
        self.net[0] = "down"
        self.now[0] += 1
        c = self.cont()
        self.assertEqual((c["connection"], c["session"]), ("caida", "en_espera"))
        self.net[0] = "ok"
        self.now[0] += 1
        c = self.cont()
        # el último latido «ok» es ANTERIOR a la vuelta: la conexión volvió, la sesión NO está confirmada
        self.assertEqual((c["connection"], c["session"]), ("recuperada", "sin_confirmar"))
        self.assertEqual(self.reg.view(self.s)["phase"], "recuperada")   # la fase antigua no cambia (compatibilidad)
        self.beat()
        self.assertEqual(self.cont()["session"], "conservada")

    def test_sesion_caducada_en_el_servidor_es_perdida_aunque_vuelva_la_red(self):
        self.beat()
        self.net[0] = "down"
        self.now[0] += 1
        self.cont()
        self.net[0] = "ok"
        self.now[0] += 1
        self.reg.heartbeat(self.s.id, "t1", {"status": "error", "error_code": "session_expired"})
        self.assertEqual(self.cont()["session"], "perdida")

    def test_operacion_en_curso_durante_el_corte_requiere_revision(self):
        self.beat(operation="in_progress")
        self.net[0] = "down"
        self.now[0] += 1
        self.cont()
        self.net[0] = "ok"
        self.beat(operation="idle")
        self.assertEqual(self.cont()["session"], "requiere_revision")


class ApiGestionTest(unittest.TestCase):
    def setUp(self):
        self.eng, self.net = sim_engine()
        self.api = CauceAPI(self.eng, "127.0.0.1", 0)
        self.api.enable_sim_control(self.net)
        self.api.start()
        self.admin = CauceClient(self.api.token, port=self.api.port)
        self.read = self.admin.create_token("monitor", "read")["token"]

    def tearDown(self):
        self.api.stop()

    def raw(self, method, path, token, body=None, origin=None):
        h = http.client.HTTPConnection("127.0.0.1", self.api.port, timeout=5)
        hd = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        if origin:
            hd["Origin"] = origin
        h.request(method, path, body=json.dumps(body) if body is not None else None, headers=hd)
        r = h.getresponse()
        return r.status, r.read()

    def test_pantalla_y_rutas_solo_admin(self):
        st, body = self.raw("GET", "/api/v1/management", self.api.token)
        self.assertEqual(st, 200)
        d = json.loads(body)
        self.assertTrue(d["simulated"])
        self.assertEqual({c["id"] for c in d["connections"]}, {"sim-a", "sim-b", "sim-c"})
        self.assertIn("capabilities", d)
        for m, p in (("GET", "/api/v1/management"), ("GET", "/api/v1/capabilities"), ("GET", "/api/v1/route-probe?host=1.1.1.1"),
                     ("POST", "/api/v1/discovery/refresh"), ("POST", "/api/v1/connections/sim-a/policy")):
            st, _ = self.raw(m, p, self.read, {} if m == "POST" else None)
            self.assertEqual(st, 403, p)

    def test_cambiar_uso_exige_origen_local(self):
        st, _ = self.raw("POST", "/api/v1/connections/sim-a/policy", self.api.token, {"use": "excluida"},
                         origin="https://malicioso.example")
        self.assertEqual(st, 403)
        st, body = self.raw("POST", "/api/v1/connections/sim-a/policy", self.api.token, {"use": "excluida", "otro": 1})
        self.assertEqual(st, 400)
        st, body = self.raw("POST", "/api/v1/connections/sim-a/policy", self.api.token, {"use": "excluida"})
        self.assertEqual((st, json.loads(body)["use"]), (200, "excluida"))

    def test_pagina_exige_token(self):
        h = http.client.HTTPConnection("127.0.0.1", self.api.port, timeout=5)
        h.request("GET", "/conexiones?t=malo")
        self.assertEqual(h.getresponse().status, 401)
        h = http.client.HTTPConnection("127.0.0.1", self.api.port, timeout=5)
        h.request("GET", "/conexiones?t=" + self.api.token)
        r = h.getresponse()
        self.assertEqual(r.status, 200)
        self.assertIn(b"Conexiones", r.read())

    def test_telefono_simulado_en_caliente(self):
        st, _ = self.raw("POST", "/api/v1/sim/phone/plug", self.api.token, {})
        self.assertEqual(st, 200)
        d = json.loads(self.raw("GET", "/api/v1/management", self.api.token)[1])
        usb = [c for c in d["connections"] if c["id"] == "sim-usb"][0]
        self.assertEqual((usb["kind"], usb["bus"]), ("tether", "usb"))

    def test_rotacion_sigue_apagada_en_modo_real(self):
        d = tempfile.mkdtemp()
        from cauce.config import load
        from cauce.engine import Engine
        from cauce.simulator import SimulatedNetwork, three_links
        net = SimulatedNetwork(three_links())
        eng = Engine(load(overrides={"data_dir": d}), net, net, mode="real")
        self.assertFalse(eng.rotation_enabled)
        caps = {c["id"]: c for c in __import__("cauce.capacidades", fromlist=["x"]).capabilities("real", False, {})["capabilities"]}
        self.assertEqual(caps["rotacion"]["estado"], "apagada")
        self.assertEqual(caps["trafico_navegador"]["estado"], "no_implementada")


if __name__ == "__main__":
    unittest.main()


class EmisorTest(unittest.TestCase):
    """E17b: credencial «issuer» de Monitor: solo emite y revoca credenciales session «puesto-…» de corta vida."""

    def setUp(self):
        self.eng, self.net = sim_engine()
        self.api = CauceAPI(self.eng, "127.0.0.1", 0)
        self.api.start()
        self.admin = CauceClient(self.api.token, port=self.api.port)
        self.issuer_tok = self.admin.create_token("monitor-emisor", "issuer")["token"]
        from cauce.client import CauceIssuerClient, CauceSessionClient
        self.iss = CauceIssuerClient(self.issuer_tok, port=self.api.port)
        self.Sess = CauceSessionClient

    def tearDown(self):
        self.api.stop()

    def raw(self, method, path, token, body=None):
        h = http.client.HTTPConnection("127.0.0.1", self.api.port, timeout=5)
        h.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        r = h.getresponse()
        return r.status, r.read()

    def test_emite_session_que_registra_y_late_y_se_revoca(self):
        rec = self.iss.issue("puesto-ab12", ttl_s=3600)
        self.assertEqual(rec["scope"], "session")
        self.assertIsNotNone(rec["expires_at"])
        s = self.Sess(rec["token"], port=self.api.port)
        s.register("forms-aislado-e14")
        s.heartbeat(ok=True, operation="in_progress")
        self.assertEqual(len(self.eng.sessions.all()), 1)
        out = self.iss.revoke(rec["id"])
        self.assertEqual(out["sessions_closed"], 1)
        st, body = self.raw("POST", "/api/v1/sessions", rec["token"], {"label": "x1", "authorized_by_user": True})
        self.assertEqual(st, 401)

    def test_el_emisor_no_puede_nada_mas(self):
        for m, p in (("GET", "/api/v1/status/connectivity"), ("GET", "/api/v1/management"), ("POST", "/api/v1/tokens"),
                     ("GET", "/api/v1/connections"), ("POST", "/api/v1/sessions"), ("POST", "/api/v1/stop-all")):
            st, _ = self.raw(m, p, self.issuer_tok, {} if m == "POST" else None)
            self.assertEqual(st, 403, p)
        st, _ = self.raw("POST", "/api/v1/issued-sessions", self.issuer_tok, {"name": "monitor-x", "ttl_s": 600})
        self.assertEqual(st, 400)
        st, _ = self.raw("POST", "/api/v1/issued-sessions", self.issuer_tok, {"name": "puesto-x", "ttl_s": 10 ** 7})
        self.assertEqual(st, 400)
        st, _ = self.raw("POST", "/api/v1/issued-sessions", self.issuer_tok, {"name": "puesto-y", "scope": "admin"})
        self.assertEqual(st, 400)

    def test_solo_revoca_lo_suyo_y_tiene_tope(self):
        otro = self.admin.create_token("forms-otro", "session")
        st, _ = self.raw("DELETE", f"/api/v1/issued-sessions/{otro['id']}", self.issuer_tok)
        self.assertEqual(st, 403)
        self.iss.issue("puesto-1", 600)
        self.iss.issue("puesto-2", 600)
        st, _ = self.raw("POST", "/api/v1/issued-sessions", self.issuer_tok, {"name": "puesto-3", "ttl_s": 600})
        self.assertEqual(st, 409)
        self.assertEqual(len(self.iss.issued()), 2)

    def test_caduca_sola(self):
        rec = self.iss.issue("puesto-c", 600)
        self.api.tokens._tokens[rec["id"]]["expires_at"] = time.time() - 1
        st, body = self.raw("POST", "/api/v1/sessions", rec["token"], {"label": "x2", "authorized_by_user": True})
        self.assertEqual((st, json.loads(body)["error"]["code"]), (401, "token_expired"))

    def test_lectura_publica_la_fase_de_recuperacion(self):
        read = self.admin.create_token("monitor", "read")["token"]
        st, body = self.raw("GET", "/api/v1/status/connectivity", read)
        rec = json.loads(body)["recovery"]
        self.assertEqual(st, 200)
        self.assertIn(rec["phase"], ("estable", "sin_mediciones"))
        self.assertEqual(rec["unsafe_operations_allowed"], rec["phase"] == "estable")


class EnlaceComprobadoTest(unittest.TestCase):
    def test_ruta_estimada_y_enlace_comprobado_son_distintos(self):
        eng, net = sim_engine()
        from cauce.vista_gestion import management_view
        s = eng.sessions.register("t1", "puesto-ab12", {"label": "forms-aislado-e14", "authorized_by_user": True})
        eng.sessions.heartbeat(s.id, "t1", {"status": "ok"})
        eng._measure_egress()
        link = management_view(eng)["operations"]["sessions"][0]["link"]
        self.assertEqual(link["estimated"]["name"], "SIM Fibra (principal)")
        self.assertTrue(link["verified"]["ok"])
        self.assertIn("proxy de salida de Monitor", link["via"])
        eng._measure_egress = lambda: None        # como en Windows: la tabla de rutas sigue apuntando a sim-a
        net.set_state("sim-a", "down")            # Windows seguiría «estimando» esa ruta, pero ya no se comprueba
        eng.health.check(eng.connection("sim-a"))
        link = management_view(eng)["operations"]["sessions"][0]["link"]
        self.assertFalse(link["verified"]["ok"])


class PuertaDeEnvioTest(unittest.TestCase):
    """E17c: la vista de la sesión que recibe su dueño en cada latido lleva la puerta de envíos externos."""

    def test_simulado_nunca_abre_y_real_estable_si(self):
        eng, net = sim_engine()
        g = eng.network_gate()
        self.assertEqual((g["external_sends_allowed"], g["code"]), (False, "simulated_measurements"))
        eng.mode = "real"
        eng.update_recovery()
        self.assertTrue(eng.network_gate()["external_sends_allowed"])
        for cid in ("sim-a", "sim-b"):
            net.set_state(cid, "disconnected")
        eng.refresh()
        eng.update_recovery()
        g = eng.network_gate()
        self.assertEqual((g["external_sends_allowed"], g["code"]), (False, "no_verified_connectivity"))
        net.set_state("sim-a", "up")
        eng.refresh()
        eng.health.check_all(force=True)
        eng.update_recovery()
        g = eng.network_gate()
        self.assertEqual((g["external_sends_allowed"], g["code"], g["phase"]), (False, "network_recovering", "estabilizando"))

    def test_el_latido_devuelve_la_puerta(self):
        eng, _ = sim_engine()
        api = CauceAPI(eng, "127.0.0.1", 0)
        api.start()
        try:
            admin = CauceClient(api.token, port=api.port)
            from cauce.client import CauceSessionClient
            c = CauceSessionClient(admin.create_token("forms-x", "session")["token"], port=api.port)
            self.assertIn("network_gate", c.register("forms-x"))
            v = c.heartbeat(ok=True, operation="idle")
            self.assertFalse(v["network_gate"]["external_sends_allowed"])
        finally:
            api.stop()


class NodosRemotosVistaTest(unittest.TestCase):
    def test_vista_con_lista_blanca_y_frescura(self):
        from cauce.vista_gestion import remote_nodes_view
        d = tempfile.mkdtemp()
        self.assertFalse(remote_nodes_view(d, time.time())["configured"])
        now = time.time()
        doc = {"updated_at": now - 5, "publisher": {"pid": os.getpid(), "tick_at": now - 1},
               "nodes": [{"id": "n1", "state": "online", "rtt_ms": 12.5, "address": "100.1.2.3:8790", "checked_at": now - 5,
               "token": "cr1.secreto", "targets": ["a"], "interfaces": [{"name": "Ethernet", "kind": "ethernet", "ips": ["192.168.1.9"]}],
               "recent": [{"target": "a", "outcome": "ok", "total_ms": 1.2, "secreto": "x"}]}]}
        with open(os.path.join(d, "nodos_remotos.json"), "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        v = remote_nodes_view(d, now)
        self.assertEqual((v["stale"], v["nodes"][0]["state"], v["nodes"][0]["egress_verified"]), (False, "online", False))
        self.assertNotIn("cr1.secreto", json.dumps(v))
        self.assertNotIn("secreto", v["nodes"][0]["recent"][0])
        old = remote_nodes_view(d, now + 3600)                      # el coordinador dejó de publicar
        self.assertEqual((old["stale"], old["nodes"][0]["state"], old["nodes"][0]["last_state"]), (True, "sin_actualizar", "online"))
