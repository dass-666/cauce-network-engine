"""E29 · Medición AUTENTICADA de cada conexión (links → _link_probe → _http), contra un servicio que verifica la firma como el real.

Se usan sockets reales (127.0.0.1 y 127.0.0.2 como dos conexiones) y el http_query real; solo el TLS se sustituye por un adaptador
nulo, porque la firma exige https. El servidor de la prueba replica la verificación del Worker (salud_auth.verificar)."""
from __future__ import annotations

import http.server
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import LIMITES_LAB  # noqa: E402

from cauce import salud_auth as sa
from cauce.remote import nodeconfig
from cauce.remote.agent import NodeAgent
from cauce.remote.coordinator import Coordinator
from cauce.tokens import TokenStore

M = "m" * 40


class _SinTLS:
    """Sustituye al contexto TLS: la conexión ya es un socket local."""
    def wrap_socket(self, sock, server_hostname=None):
        return sock


class _Servicio:
    def __init__(self):
        self.visto: list[tuple] = []        # (ip de origen, id verificado o None, ¿tenía Authorization?)
        self.revocados: frozenset = frozenset()
        svc = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                cab = self.headers.get("Authorization")
                quien = sa.verificar(M, cab or "", "GET", revocados=svc.revocados)
                svc.visto.append((self.client_address[0], quien, cab is not None))
                self.send_response(200 if quien else 401)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *a):
                pass
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class EnlacesFirmados(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="e29-enl-")
        self.svc = _Servicio()
        self.ifaces = [{"name": "Lo A", "kind": "ethernet", "ips": ["127.0.0.1"], "gateway": "g1"},
                       {"name": "Lo B", "kind": "tether", "ips": ["127.0.0.2"], "gateway": "g2"}]
        url = f"https://127.0.0.1:{self.svc.port}/v1/salud"
        self.cfg = nodeconfig.load(overrides={
            "node_id": "na", "data_dir": os.path.join(self.tmp, "na"), "location": {"id": "casa-a", "name": "Casa A"},
            "limits": {"min_interval_per_target_s": 0.0, "timeout_s": 5.0},
            "targets": {"salud-propia": {"kind": "http_get", "url": url, "service": "salud-propia", "firma": {"id": "casa-a-g1"}}},
            "links": [{"id": "la", "role": "principal", "match": {"name": "Lo A"}, "probe": "salud-propia"},
                      {"id": "lb", "role": "respaldo", "match": {"name": "Lo B"}, "probe": "salud-propia"}],
            "continuity": {"enabled": True, "probe_interval_s": 600, "max_age_s": 600, "fail_after": 2, "recover_after": 1}})
        self.cfg["listen"]["port"] = 0
        os.makedirs(self.cfg["data_dir"], exist_ok=True)
        _, self.tok = TokenStore(os.path.join(self.cfg["data_dir"], "tokens.dat")).create("msi")
        self.ag = None

    def _arrancar(self, con_credencial=True):
        """El hilo de mediciones del agente arranca con él: la credencial (si la hay) debe estar ANTES."""
        if con_credencial:
            self._instalar()
        self.ag = NodeAgent(self.cfg, interfaces=lambda: self.ifaces, ssl_context=_SinTLS()).start()
        t0 = time.time()
        while self.ag._iface_snapshot()["state"] == "pending" and time.time() - t0 < 10:
            time.sleep(0.05)
        t0 = time.time()
        while self.ag.links.measurements < 1 and time.time() - t0 < 10:   # deja terminar la medición inicial del hilo
            time.sleep(0.05)
        with self.ag.links._lock:                                          # estado limpio para medir a mano
            for ls in self.ag.links.links.values():
                ls.restricted_until = 0
        self.svc.visto.clear()

    def tearDown(self):
        if self.ag:
            self.ag.stop()
        self.svc.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _instalar(self):
        sa.guardar_credencial(self.cfg["data_dir"], "casa-a-g1", sa.derivar(M, "casa-a-g1"))

    def _estados(self):
        return {x["id"]: (x["state"], x.get("last_outcome")) for x in self.ag.links.snapshot()["links"]}

    def _eventos(self, tipo):
        return [e for e in self.ag.links.snapshot()["events"] if e["kind"] == tipo]

    def test_cada_enlace_se_mide_firmado_y_por_su_propia_ip(self):
        self._arrancar()
        self.ag.links.measure_once()
        self.assertEqual(sorted((o, q) for o, q, _ in self.svc.visto), [("127.0.0.1", "casa-a-g1"), ("127.0.0.2", "casa-a-g1")])
        self.assertEqual(self._estados(), {"la": ("disponible", "ok"), "lb": ("disponible", "ok")})

    def test_sin_credencial_no_se_envia_ninguna_peticion_y_no_se_conmuta(self):
        self._arrancar(con_credencial=False)
        for _ in range(4):
            self.ag.links.measure_once()
        self.assertEqual(self.svc.visto, [], "sin credencial no debe salir NINGUNA petición")
        self.assertEqual(self._estados(), {"la": ("restringido", "credential_missing"), "lb": ("restringido", "credential_missing")})
        self.assertEqual(self._eventos("perdida"), [])
        self.assertEqual(self.ag.links.snapshot()["continuity"]["switches"], 0)

    def test_firma_rechazada_no_es_perdida_de_internet_ni_conmuta(self):
        self._arrancar()
        self.svc.revocados = frozenset({"casa-a-g1"})        # el servicio revoca la credencial
        for _ in range(4):
            self.ag.links.measure_once()
        self.assertEqual(self._estados(), {"la": ("restringido", "rejected_by_service"), "lb": ("restringido", "rejected_by_service")})
        self.assertEqual(self._eventos("perdida"), [])
        self.assertEqual(self.ag.links.snapshot()["continuity"]["switches"], 0)
        self.assertEqual(self.ag.links.snapshot()["continuity"]["active"], "la")
        self.assertTrue(all(q is None and tenia for _, q, tenia in self.svc.visto))   # sí se firmó; el servicio dijo 401
        n = len(self.svc.visto)
        self.ag.links.measure_once()
        self.assertEqual(len(self.svc.visto), n, "durante la pausa no se insiste con una firma rechazada")

    def test_una_perdida_fisica_real_con_la_misma_sonda_firmada_si_cuenta(self):
        self._arrancar()
        self.ag.links.measure_once()
        self.svc.stop()                                      # el servicio deja de responder: pérdida de conexión
        for _ in range(3):
            self.ag.links.measure_once()
        st = self._estados()
        self.assertEqual(st["la"][0], "sin_internet")
        self.assertTrue(self._eventos("perdida"))

    def test_consulta_firmada_con_rechazo_no_cambia_de_conexion_y_pausa_el_destino(self):
        self._arrancar()
        self.ag.links.measure_once()
        self.svc.revocados = frozenset({"casa-a-g1"})
        from cauce.tokens import Principal
        r = self.ag.run_job({"target": "salud-propia", "request_id": "firmada-0001"}, Principal("msi", "read", "x"))
        self.assertEqual(r["outcome"], "rejected_by_service")
        self.assertNotIn("continuity", r)
        self.assertGreater(r.get("cooldown_s", 0), 0)

    def test_coordinador_aplica_limites_y_firma_a_la_vez(self):
        self._arrancar()
        co = Coordinator(os.path.join(self.tmp, "coord"))
        co.locations.add("casa-a", "Casa A", "Titular", "doc", ["127.0.0.1"])
        co.guard.set_limits("127.0.0.1", dict(LIMITES_LAB), "límites de laboratorio (pruebas)", "pruebas")
        co.guard.set_limits("salud-propia", dict(LIMITES_LAB), "límites de laboratorio (pruebas)", "pruebas")
        co.registry.add("na", f"http://127.0.0.1:{self.ag.port}", self.tok, location_id="casa-a")
        self.ag.links.measure_once()
        r = co.run("na", "salud-propia")["result"]
        self.assertEqual((r["outcome"], r["link_used"]["link_id"]), ("ok", "la"))
        self.assertTrue(r["link_used"]["socket_matches_link"])
        self.assertEqual(self.svc.visto[-1][1], "casa-a-g1")


if __name__ == "__main__":
    unittest.main()
