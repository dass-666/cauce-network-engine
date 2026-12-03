"""Nodos remotos: agente, coordinador y reglas de direcciones.

TODO lo de este archivo es SIMULACIÓN por 127.0.0.1 (agente y servicios de prueba en la misma máquina).
No prueba Tailscale ni la salida a internet de otro domicilio.
"""
import http.client
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import helpers  # noqa: F401  (ajusta sys.path)
from cauce.audit import verify_file
from cauce.remote import NODE_PREFIX, nodeconfig, probes
from cauce.remote.__main__ import main as remote_main
from cauce.remote import agent as agent_mod
from cauce.remote.agent import NodeAgent
from cauce.remote.coordinator import Coordinator, CoordinatorError, NodeClient, NodeRegistry, check_node_url
from cauce.remote.netcheck import AddressError, resolve_listen_host
from cauce.tokens import TokenStore


class OwnService:
    """Servicio propio de prueba. Cuenta lo que recibe para demostrar qué llegó de verdad."""

    def __init__(self, tls_dir=None):
        self.seen = []
        svc = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self):
                svc.seen.append({"method": self.command, "path": self.path, "headers": dict(self.headers)})
                status, extra, body = 200, {}, b'{"estado":"bien"}'
                if self.path == "/redirige":
                    status, extra, body = 302, {"Location": f"http://127.0.0.1:{svc.port}/otro"}, b""
                elif self.path == "/prohibido":
                    status, body = 403, b"no"
                elif self.path == "/limite":
                    status, extra, body = 429, {"Retry-After": "7"}, b"alto"
                elif self.path == "/visto":
                    extra = {"X-Cauce-Observed-Ip": self.client_address[0]}
                elif self.path == "/ip-json":
                    body = json.dumps({"ip": "1.2.3.4"}).encode()
                elif self.path == "/grande":
                    body = b"x" * 5000
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in extra.items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_GET = do_HEAD = do_POST = _go

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        if tls_dir:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(os.path.join(tls_dir, "c.pem"), os.path.join(tls_dir, "k.pem"))
            self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def count(self, path):
        return sum(1 for s in self.seen if s["path"] == path)


def raw(port, method, path, token=None, body=None, headers=None):
    """Petición directa al agente, sin pasar por el cliente del coordinador."""
    hc = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"Host": f"127.0.0.1:{port}"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    h.update(headers or {})
    hc.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
    r = hc.getresponse()
    data = r.read()
    hc.close()
    try:
        return r.status, json.loads(data)
    except ValueError:
        return r.status, data


class Base(unittest.TestCase):
    limits = {"min_interval_per_target_s": 0.0}
    egress = None

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cauce-remote-")
        self.svc = OwnService()
        b = f"http://127.0.0.1:{self.svc.port}"
        self.cfg = nodeconfig.load(overrides={
            "node_id": "casa2", "data_dir": os.path.join(self.tmp, "nodo"),
            "limits": dict(self.limits),
            "egress_check": {"url": b + self.egress} if self.egress else None,
            "targets": {
                "salud": {"kind": "http_get", "url": b + "/salud"},
                "cuerpo": {"kind": "http_get", "url": b + "/grande", "return_body_bytes": 10},
                "cabeza": {"kind": "http_head", "url": b + "/salud"},
                "redirige": {"kind": "http_get", "url": b + "/redirige"},
                "prohibido": {"kind": "http_get", "url": b + "/prohibido"},
                "limite": {"kind": "http_get", "url": b + "/limite"},
                "visto": {"kind": "http_get", "url": b + "/visto"},
                "tcp": {"kind": "tcp_connect", "address": f"127.0.0.1:{self.svc.port}"},
                "nombre": {"kind": "dns_resolve", "host": "localhost"},
                "caido": {"kind": "tcp_connect", "address": "127.0.0.1:1"},
            }})
        self.cfg["listen"]["port"] = 0     # puerto libre elegido por el sistema (solo en pruebas)
        os.makedirs(self.cfg["data_dir"], exist_ok=True)
        self.store_path = os.path.join(self.cfg["data_dir"], "tokens.dat")
        self.token_rec, self.token = TokenStore(self.store_path).create("msi")
        self.agent = NodeAgent(self.cfg, interfaces=lambda: [
            {"name": "lo", "description": "bucle local", "kind": "loopback", "ips": ["127.0.0.1"], "gateway": None}]).start()
        self.port = self.agent.port
        self.co = Coordinator(os.path.join(self.tmp, "msi"))
        self.co.registry.add("casa2", f"http://127.0.0.1:{self.port}", self.token)

    def tearDown(self):
        self.agent.stop()
        self.svc.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def job(self, target, **extra):
        return raw(self.port, "POST", NODE_PREFIX + "/jobs", self.token, dict({"target": target}, **extra))


class ListenAddressTest(unittest.TestCase):
    def test_nunca_todas_las_interfaces_ni_red_local(self):
        for bad in ("0.0.0.0", "::", "", "*", "192.168.1.20", "10.0.0.5", "8.8.8.8", "mi-equipo"):
            with self.assertRaises(AddressError, msg=bad):
                resolve_listen_host(bad, lambda: "100.101.102.103")

    def test_tailscale_exige_confirmacion_del_cliente(self):
        self.assertEqual(resolve_listen_host("tailscale", lambda: "100.101.102.103"), "100.101.102.103")
        self.assertEqual(resolve_listen_host("100.101.102.103", lambda: "100.101.102.103"), "100.101.102.103")
        with self.assertRaises(AddressError):   # sin cliente de Tailscale no se arranca
            resolve_listen_host("tailscale", lambda: None)
        with self.assertRaises(AddressError):   # IP 100.x que no es la de Tailscale (p. ej. CGNAT del operador)
            resolve_listen_host("100.70.1.1", lambda: "100.101.102.103")

    def test_configuracion_rechaza_lo_peligroso(self):
        ok = {"node_id": "n1", "targets": {"a1": {"kind": "http_get", "url": "https://ejemplo.mx/salud"}}}
        nodeconfig.load(overrides=dict(ok, data_dir="x"))
        cases = [
            {"listen": {"host": "0.0.0.0", "port": 8790}},
            {"listen": {"host": "192.168.1.5", "port": 8790}},
            {"listen": {"host": "tailscale", "port": 8790}},                                   # sin allowed_peers
            {"listen": {"host": "tailscale", "port": 8790}, "allowed_peers": ["192.168.1.9"]},
            {"listen": {"host": "127.0.0.1", "port": 80}},
            {"targets": {}},
            {"targets": {"a1": {"kind": "http_post", "url": "https://ejemplo.mx/"}}},
            {"targets": {"a1": {"kind": "http_get", "url": "https://usuario:clave@ejemplo.mx/"}}},
            {"targets": {"a1": {"kind": "http_get", "url": "ftp://ejemplo.mx/"}}},
            {"targets": {"a1": {"kind": "http_get", "url": "https://ejemplo.mx/", "headers": {"Cookie": "x"}}}},
            {"targets": {"a1": {"kind": "http_get", "url": "https://ejemplo.mx/", "method": "POST"}}},
            {"targets": {"a1": {"kind": "http_get", "url": "https://ejemplo.mx/", "return_body_bytes": 10**7}}},
            {"api_token": "abc"},
            {"proxy": True},
        ]
        for over in cases:
            with self.assertRaises(nodeconfig.NodeConfigError, msg=str(over)):
                nodeconfig.load(overrides=dict(ok, data_dir="x", **over))

    def test_tailscale_valido(self):
        cfg = nodeconfig.load(overrides={"node_id": "n1", "data_dir": "x", "listen": {"host": "tailscale", "port": 8790},
                                         "allowed_peers": ["100.64.0.7"],
                                         "targets": {"a1": {"kind": "tcp_connect", "address": "ejemplo.mx:443"}}})
        self.assertEqual(cfg["allowed_peers"], ["100.64.0.7"])


class AgentAccessTest(Base):
    def test_escucha_solo_en_loopback(self):
        self.assertEqual(self.agent.httpd.server_address[0], "127.0.0.1")

    def test_sin_credencial_o_con_credencial_falsa(self):
        for tok in (None, "cr1.00000000." + "a" * 43, "basura"):
            for method, path in (("GET", "/info"), ("GET", "/results"), ("POST", "/jobs")):
                st, body = raw(self.port, method, NODE_PREFIX + path, tok, {"target": "salud"} if method == "POST" else None)
                self.assertEqual((st, body["error"]["code"]), (401, "unauthorized"), (tok, path))
        self.assertEqual(self.svc.seen, [])

    def test_equipo_no_autorizado(self):
        self.agent.peers = {"100.64.0.9"}     # 127.0.0.1 deja de estar permitido
        st, body = raw(self.port, "GET", NODE_PREFIX + "/ping")
        self.assertEqual((st, body["error"]["code"]), (403, "peer_not_allowed"))
        st, body = self.job("salud")
        self.assertEqual(st, 403)
        self.assertEqual(self.svc.seen, [])

    def test_host_y_origin(self):
        st, body = raw(self.port, "GET", NODE_PREFIX + "/info", self.token, headers={"Host": "nodo.ejemplo.mx"})
        self.assertEqual((st, body["error"]["code"]), (421, "bad_host"))
        st, body = raw(self.port, "POST", NODE_PREFIX + "/jobs", self.token, {"target": "salud"},
                       headers={"Origin": "https://pagina.ejemplo.mx"})
        self.assertEqual((st, body["error"]["code"]), (403, "bad_origin"))
        self.assertEqual(self.svc.seen, [])

    def test_no_es_un_proxy(self):
        for body in ({"target": "salud", "url": "http://example.com/"},
                     {"target": "salud", "headers": {"Cookie": "a=b"}},
                     {"target": "salud", "method": "POST"},
                     {"target": "salud", "body": "x"},
                     {"url": "http://example.com/"}):
            st, out = raw(self.port, "POST", NODE_PREFIX + "/jobs", self.token, body)
            self.assertEqual((st, out["error"]["code"]), (400, "unsupported_field"), body)
        for target in ("http://example.com/", f"127.0.0.1:{self.svc.port}", "../salud", 5, None):
            st, out = self.job(target)
            self.assertEqual((st, out["error"]["code"]), (404, "unknown_target"), target)
        for method in ("CONNECT", "PUT", "DELETE", "PATCH"):
            st, _ = raw(self.port, method, f"127.0.0.1:{self.svc.port}" if method == "CONNECT" else NODE_PREFIX + "/jobs", self.token)
            self.assertEqual(st, 501, method)
        st, out = raw(self.port, "GET", "http://example.com/", self.token)     # petición en forma de proxy
        self.assertEqual(st, 404)
        self.assertEqual(self.svc.seen, [])

    def test_credencial_creada_y_revocada_desde_otro_proceso(self):
        other = TokenStore(self.store_path)                 # como hace 'cauce.remote token create'
        rec, tok2 = other.create("otro")
        self.assertEqual(raw(self.port, "GET", NODE_PREFIX + "/info", tok2)[0], 200)
        TokenStore(self.store_path).revoke(rec["id"])
        st, body = raw(self.port, "GET", NODE_PREFIX + "/info", tok2)
        self.assertEqual((st, body["error"]["code"]), (401, "token_revoked"))
        self.assertEqual(raw(self.port, "GET", NODE_PREFIX + "/info", self.token)[0], 200)

    def test_cuerpo_demasiado_grande_y_json_invalido(self):
        st, out = raw(self.port, "POST", NODE_PREFIX + "/jobs", self.token, {"target": "salud", "request_id": "x" * 5000})
        self.assertEqual(st, 413)
        hc = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hc.request("POST", NODE_PREFIX + "/jobs", body=b"{no", headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(hc.getresponse().status, 400)
        hc.close()


class AgentJobsTest(Base):
    def test_get_solo_lectura_con_evidencia(self):
        st, r = self.job("salud")
        self.assertEqual(st, 200)
        self.assertTrue(r["ok"])
        self.assertEqual((r["http"]["status"], r["http"]["bytes_read"]), (200, 17))
        self.assertNotIn("body_prefix", r["http"])           # el cuerpo no viaja salvo permiso expreso
        self.assertEqual(r["link"]["local_ip"], "127.0.0.1")
        self.assertEqual(r["link"]["interface"]["name"], "lo")
        self.assertFalse(r["link"]["egress_verified"])       # sin servidor propio: NO verificada
        self.assertIsNone(r["link"]["egress_ip"])
        self.assertIn("NO verificada", r["link"]["egress_note"])
        for k in ("dns", "connect", "first_byte", "total"):
            self.assertIn(k, r["latency_ms"])
        sent = self.svc.seen[0]
        self.assertEqual(sent["method"], "GET")
        for forbidden in ("Authorization", "Cookie", "Content-Length"):
            self.assertNotIn(forbidden, sent["headers"])     # la credencial del nodo jamás llega al destino

    def test_cuerpo_acotado_solo_si_el_nodo_lo_permite(self):
        _, r = self.job("cuerpo")
        self.assertEqual(r["http"]["body_prefix"], "x" * 10)
        self.assertEqual(r["http"]["bytes_read"], 5000)

    def test_head_tcp_dns(self):
        _, r = self.job("cabeza")
        self.assertEqual((r["http"]["method"], r["http"]["status"], r["http"]["bytes_read"]), ("HEAD", 200, 0))
        _, r = self.job("tcp")
        self.assertTrue(r["ok"])
        self.assertEqual(r["link"]["remote_port"], self.svc.port)
        _, r = self.job("nombre")
        self.assertTrue(r["ok"])
        self.assertIn("127.0.0.1", r["dns"]["addresses"])
        _, r = self.job("caido")
        self.assertEqual((r["ok"], r["outcome"]), (False, "connect_failed"))
        self.assertEqual([s["method"] for s in self.svc.seen], ["HEAD"])   # tcp y dns no envían datos

    def test_nombre_que_resuelve_antes_a_una_direccion_sin_servicio(self):
        import socket
        from unittest import mock
        port = self.svc.port
        fake = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", port, 0, 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
        with mock.patch("cauce.remote.probes.socket.getaddrinfo", return_value=fake):
            r = probes.tcp_connect(f"servicio.ejemplo.mx:{port}", 3)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["link"]["remote_ip"], "127.0.0.1")

    def test_no_sigue_redirecciones(self):
        _, r = self.job("redirige")
        self.assertEqual(r["http"]["status"], 302)
        self.assertTrue(r["http"]["location"].endswith("/otro"))
        self.assertFalse(r["http"]["redirect_followed"])
        self.assertEqual(self.svc.count("/otro"), 0)

    def test_403_y_429_detienen_el_destino(self):
        for target, path in (("prohibido", "/prohibido"), ("limite", "/limite")):
            _, r = self.job(target)
            self.assertEqual(r["outcome"], "blocked_by_target")
            self.assertGreaterEqual(r["cooldown_s"], 900)
            st, out = self.job(target)
            self.assertEqual((st, out["error"]["code"]), (409, "target_cooling_down"))
            self.assertEqual(self.svc.count(path), 1)        # no se insistió
        self.assertEqual(self.job("salud")[0], 200)          # los demás destinos siguen

    def test_ip_vista_por_el_propio_destino(self):
        _, r = self.job("visto")
        self.assertEqual((r["link"]["egress_ip"], r["link"]["egress_source"]), ("127.0.0.1", "target_header"))
        self.assertFalse(r["link"]["egress_verified"])       # 127.0.0.1 no es pública: no demuestra salida a internet
        self.assertIn("NO demuestra", r["link"]["egress_note"])

    def test_peticion_repetida_no_se_ejecuta_dos_veces(self):
        _, a = self.job("salud", request_id="abcdefgh-1")
        _, b = self.job("salud", request_id="abcdefgh-1")
        self.assertEqual((a["seq"], b["seq"], b["replayed"]), (a["seq"], a["seq"], True))
        self.assertEqual(self.svc.count("/salud"), 1)
        st, out = self.job("tcp", request_id="abcdefgh-1")
        self.assertEqual((st, out["error"]["code"]), (409, "request_id_reused"))
        st, out = self.job("salud", request_id="corto")
        self.assertEqual(st, 400)

    def test_resultados_y_auditoria(self):
        for t in ("salud", "tcp", "nombre"):
            self.job(t)
        st, out = raw(self.port, "GET", NODE_PREFIX + "/results?since=1&limit=1", self.token)
        self.assertEqual((st, [r["seq"] for r in out["results"]], out["more"], out["last_seq"]), (200, [2], True, 3))
        st, out = raw(self.port, "GET", NODE_PREFIX + "/results?refresh=1", self.token)
        self.assertEqual(st, 400)
        d = self.cfg["data_dir"]
        self.assertEqual(verify_file(os.path.join(d, "node-audit.jsonl")), (True, None))
        with open(os.path.join(d, "access.jsonl"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn(self.token.split(".")[2], text)     # el secreto nunca se registra
        with open(os.path.join(d, "node-audit.jsonl"), encoding="utf-8") as fh:
            self.assertNotIn(self.token.split(".")[2], fh.read())

    def test_la_secuencia_sobrevive_al_reinicio(self):
        self.job("salud")
        self.agent.stop()
        self.agent = NodeAgent(self.cfg, interfaces=None).start()
        self.port = self.agent.port
        _, r = self.job("salud")
        self.assertEqual(r["seq"], 2)


class AgentLimitsTest(Base):
    limits = {"min_interval_per_target_s": 30.0, "jobs_per_minute": 2}

    def test_limites_por_destino_y_por_minuto(self):
        self.assertEqual(self.job("salud")[0], 200)
        st, out = self.job("salud")
        self.assertEqual((st, out["error"]["code"]), (429, "rate_limited"))
        self.assertEqual(self.job("tcp")[0], 200)
        st, out = self.job("nombre")
        self.assertEqual((st, out["error"]["code"]), (429, "rate_limited"))
        self.assertGreater(out["error"]["retry_after_s"], 0)
        self.assertEqual(self.svc.count("/salud"), 1)


class EgressCheckTest(Base):
    egress = "/ip-json"

    def test_ip_de_salida_del_servidor_propio(self):
        _, r = self.job("tcp")
        link = r["link"]
        self.assertEqual((link["egress_ip"], link["egress_verified"], link["egress_source"]), ("1.2.3.4", True, "egress_check"))
        self.job("salud")
        self.assertEqual(self.svc.count("/ip-json"), 1)      # se reutiliza 60 s: no se multiplica el tráfico

    def test_ip_local_distinta_no_se_da_por_verificada(self):
        link = probes.link_evidence("10.0.0.5", ("198.51.100.1", 443), None)
        self.agent._egress(link)
        self.assertFalse(link["egress_verified"])
        self.assertIn("otra IP local", link["egress_note"])


class EgressBrokenTest(Base):
    egress = "/salud"      # responde, pero sin IP

    def test_respuesta_sin_ip_no_se_da_por_verificada(self):
        _, r = self.job("tcp")
        self.assertFalse(r["link"]["egress_verified"])
        self.assertIsNone(r["link"]["egress_ip"])


class CoordinatorTest(Base):
    def test_solo_direcciones_de_tailscale_o_loopback(self):
        for bad in ("http://8.8.8.8:8790", "http://192.168.1.4:8790", "https://100.64.0.1:8790", "http://nodo.ejemplo.mx:8790",
                    "http://100.64.0.1", "http://100.64.0.1:8790/ruta", "http://u:p@100.64.0.1:8790", "http://100.128.0.1:8790"):
            with self.assertRaises(CoordinatorError, msg=bad):
                check_node_url(bad)
        self.assertEqual(check_node_url("http://100.101.102.103:8790"), ("100.101.102.103", 8790))
        with self.assertRaises(CoordinatorError):
            self.co.registry.add("fuera", "http://203.0.113.5:8790", self.token)
        self.assertFalse(os.path.exists(os.path.join(self.co.dir, "node-fuera.token")))

    def test_la_credencial_no_queda_en_el_registro(self):
        with open(os.path.join(self.co.dir, "nodes.json"), encoding="utf-8") as fh:
            self.assertNotIn(self.token.split(".")[2], fh.read())
        self.assertEqual(self.co.registry.token("casa2"), self.token)

    def test_coordina_y_recibe_resultados(self):
        chk = self.co.check("casa2")
        self.assertEqual(chk["state"], "online")
        self.assertIsInstance(chk["rtt_ms"], float)
        self.assertIn("salud", chk["targets"])
        rec = self.co.run("casa2", "salud")
        self.assertTrue(rec["result"]["ok"])
        self.assertEqual(rec["result"]["node_id"], "casa2")
        self.assertEqual(self.co.fetch_results("casa2")["results"][0]["seq"], rec["result"]["seq"])
        with open(os.path.join(self.co.dir, "results.jsonl"), encoding="utf-8") as fh:
            self.assertEqual(len(fh.readlines()), 1)
        self.assertEqual(verify_file(os.path.join(self.co.dir, "coordinator-audit.jsonl")), (True, None))
        with self.assertRaises(CoordinatorError) as cm:
            self.co.run("casa2", "no-existe")
        self.assertEqual(cm.exception.code, "unknown_target")

    def test_estados_offline_mismatch_y_sin_permiso(self):
        self.co.registry.add("otro", f"http://127.0.0.1:{self.port}", self.token)
        self.assertEqual(self.co.check("otro")["state"], "mismatch")
        TokenStore(self.store_path).revoke(self.token_rec["id"])
        self.assertEqual(self.co.check("casa2")["state"], "unauthorized")
        self.agent.stop()
        self.assertEqual(self.co.check("casa2")["state"], "offline")
        sw = self.co.sweep()
        self.assertTrue(all(e["jobs"] == [] for e in sw["nodes"]))
        self.agent = NodeAgent(self.cfg, interfaces=None).start()

    def test_no_habla_con_otro_servicio(self):
        self.co.registry.add("falso", f"http://127.0.0.1:{self.svc.port}", self.token)
        chk = self.co.check("falso")
        self.assertEqual(chk["state"], "error")
        self.assertTrue(all("Authorization" not in s["headers"] for s in self.svc.seen))   # ping va sin credencial

    def test_barrido_sin_conmutacion(self):
        sw = self.co.sweep()
        jobs = sw["nodes"][0]["jobs"]
        self.assertEqual(len(jobs), len(self.cfg["targets"]))
        self.assertEqual(self.svc.count("/limite"), 1)
        self.assertEqual(self.svc.count("/prohibido"), 1)


class CliTest(unittest.TestCase):
    def test_agente_rechaza_configuracion_abierta(self):
        d = tempfile.mkdtemp(prefix="cauce-remote-cli-")
        try:
            p = os.path.join(d, "n.json")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump({"node_id": "n1", "listen": {"host": "0.0.0.0", "port": 8790}, "data_dir": d,
                           "targets": {"a1": {"kind": "tcp_connect", "address": "ejemplo.mx:443"}}}, fh)
            self.assertEqual(remote_main(["agent", "--config", p]), 2)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_credenciales_por_linea_de_ordenes(self):
        import contextlib
        import io
        d = tempfile.mkdtemp(prefix="cauce-remote-cli-")
        try:
            p = os.path.join(d, "n.json")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump({"node_id": "n1", "data_dir": os.path.join(d, "datos"),
                           "targets": {"a1": {"kind": "tcp_connect", "address": "ejemplo.mx:443"}}}, fh)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(remote_main(["token", "create", "--name", "msi", "--config", p]), 0)
            token = out.getvalue().strip().splitlines()[-1]
            tid = token.split(".")[1]
            self.assertEqual(TokenStore(os.path.join(d, "datos", "tokens.dat")).verify(token).name, "msi")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(remote_main(["token", "revoke", tid, "--config", p]), 0)
                self.assertEqual(remote_main(["token", "list", "--config", p]), 0)
            self.assertIn("REVOCADA", out.getvalue())
            self.assertNotIn(token.split(".")[2], out.getvalue())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_simulacion_con_dos_procesos(self):
        d = tempfile.mkdtemp(prefix="cauce-remote-sim-out-")
        try:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            r = subprocess.run([sys.executable, "-m", "cauce.remote", "simulate", "--out", d], cwd=root,
                               capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(os.path.join(d, "nodo-remoto-simulacion.json"), encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertTrue(data["simulated"] and data["ok"])
        finally:
            shutil.rmtree(d, ignore_errors=True)


@unittest.skipUnless(shutil.which("openssl"), "requiere openssl para generar un certificado de prueba")
class TlsTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="cauce-remote-tls-")
        r = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
                            "-addext", "subjectAltName=DNS:localhost", "-keyout", os.path.join(self.d, "k.pem"),
                            "-out", os.path.join(self.d, "c.pem")], capture_output=True)
        if r.returncode != 0:
            self.skipTest("openssl no pudo generar el certificado")
        self.svc = OwnService(self.d)

    def tearDown(self):
        self.svc.stop()
        shutil.rmtree(self.d, ignore_errors=True)

    def test_certificado_no_confiable_se_rechaza(self):
        r = probes.http_query(f"https://localhost:{self.svc.port}/salud", "GET", 5)
        self.assertEqual((r["ok"], r["outcome"]), (False, "tls_error"))
        self.assertEqual(self.svc.seen, [])

    def test_https_con_certificado_confiable(self):
        ctx = ssl.create_default_context(cafile=os.path.join(self.d, "c.pem"))
        r = probes.http_query(f"https://localhost:{self.svc.port}/salud", "GET", 5, ssl_context=ctx)
        self.assertTrue(r["ok"], r)
        self.assertIn("tls", r["latency_ms"])


class InterfacesEnCacheTest(unittest.TestCase):
    """GET /info no espera a la detección de interfaces (en Windows tarda 2-7 s) y declara la antigüedad."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cauce-ifaces-")
        self.cfg = nodeconfig.load(overrides={
            "node_id": "casa2", "data_dir": os.path.join(self.tmp, "nodo"),
            "targets": {"local": {"kind": "tcp_connect", "address": "127.0.0.1:1"}}})
        self.cfg["listen"]["port"] = 0
        os.makedirs(self.cfg["data_dir"], exist_ok=True)
        _, self.token = TokenStore(os.path.join(self.cfg["data_dir"], "tokens.dat")).create("msi")
        self.agent = None

    def tearDown(self):
        if self.agent:
            self.agent.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def info(self):
        return raw(self.agent.port, "GET", NODE_PREFIX + "/info", self.token)[1]

    def wait_state(self, state, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            d = self.info()
            if d["interfaces_state"] == state:
                return d
            time.sleep(0.05)
        self.fail(f"el estado nunca llegó a {state}: {self.info()['interfaces_state']}")

    def test_info_no_espera_a_una_deteccion_lenta(self):
        gate = threading.Event()

        def slow():
            gate.wait(10)
            return [{"name": "wifi", "kind": "wifi", "ips": ["192.0.2.5"], "gateway": "192.0.2.1"}]
        self.agent = NodeAgent(self.cfg, interfaces=slow).start()
        t0 = time.perf_counter()
        d = self.info()
        self.assertLess(time.perf_counter() - t0, 1.0)
        self.assertEqual((d["interfaces_state"], d["interfaces"], d["interfaces_age_s"]), ("unknown", [], None))
        gate.set()
        d = self.wait_state("fresh")
        self.assertEqual(d["interfaces"][0]["name"], "wifi")
        self.assertIsNotNone(d["interfaces_checked_at"])
        self.assertLess(d["interfaces_age_s"], 5)

    def test_medicion_vieja_se_marca_stale_y_caducada_se_omite(self):
        self.agent = NodeAgent(self.cfg, interfaces=lambda: [{"name": "lo", "kind": "loopback", "ips": ["127.0.0.1"]}]).start()
        self.wait_state("fresh")
        with mock.patch.object(agent_mod, "INTERFACES_REFRESH_S", 0.01), \
                mock.patch.object(agent_mod, "INTERFACES_EXPIRE_S", 10_000):
            time.sleep(0.1)
            d = self.info()
            self.assertEqual(d["interfaces_state"], "stale")
            self.assertEqual(d["interfaces"][0]["name"], "lo")     # se informa, pero marcada como no actual
        with mock.patch.object(agent_mod, "INTERFACES_EXPIRE_S", 0.01):
            time.sleep(0.1)
            d = self.info()
            self.assertEqual((d["interfaces_state"], d["interfaces"]), ("expired", []))   # no se presenta como actual

    def test_si_la_deteccion_falla_se_conserva_la_ultima_buena_marcada(self):
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] > 1:
                raise RuntimeError("PowerShell agotó el tiempo")
            return [{"name": "wifi", "kind": "wifi", "ips": ["192.0.2.5"]}]
        self.agent = NodeAgent(self.cfg, interfaces=flaky).start()
        self.wait_state("fresh")
        self.agent._refresh_interfaces()
        d = self.info()
        self.assertEqual(d["interfaces_error"], "RuntimeError")     # solo el tipo, nunca la traza ni el texto
        self.assertEqual(d["interfaces"][0]["name"], "wifi")
        self.assertIn(d["interfaces_state"], ("fresh", "stale"))

    def test_sin_funcion_de_interfaces(self):
        self.agent = NodeAgent(self.cfg, interfaces=None).start()
        d = self.info()
        self.assertEqual((d["interfaces_state"], d["interfaces"]), ("disabled", []))


if __name__ == "__main__":
    unittest.main()
