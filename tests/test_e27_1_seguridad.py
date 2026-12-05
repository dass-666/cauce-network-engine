"""E27.1 · Regresiones de los hallazgos de revisión: todo falla CERRADO.

- Restricciones globales (ServiceGuard): archivo dañado, ilegible, borrado o sin poder guardarse -> ninguna consulta.
  Bloqueos y cupos compartidos entre procesos y tras reiniciar; no se esquivan cambiando el nombre del servicio.
- Registro de operaciones y de domicilios: un diario dañado no se toma como vacío.
- Agente: sin poder anotar o guardar, no ejecuta; la protección contra duplicados sobrevive a la rotación y al reinicio;
  la pausa pedida por un destino (429) sobrevive al reinicio.
- Coordinador: una respuesta perdida se recupera LEYENDO el nodo, nunca reenviando el POST; la restricción consta
  antes de liberar el permiso; un nodo sin domicilio solo se supervisa.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock

import helpers  # noqa: F401  (ajusta sys.path)
from helpers import LIMITES_LAB, autorizar_lab
from cauce.remote import agent as agent_mod
from cauce.remote import fleet
from cauce.remote import nodeconfig
from cauce.remote.agent import NodeAgent
from cauce.remote.coordinator import Coordinator, CoordinatorError, _CountingClient
from cauce.remote.fleet import FleetError, LocationRegistry, OperationLedger, ServiceGuard
from cauce.tokens import TokenStore

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIM = {"per_minute": 5, "min_interval_s": 0.0, "max_concurrent": 1, "block_pause_s": 900.0}


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def _code(fn):
    try:
        fn()
    except (FleetError, CoordinatorError) as e:
        return e.code
    return None


class GuardFallaCerradoTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="e271-guard-")
        self.clock = Clock()
        self.g = ServiceGuard(self.d, self.clock)
        self.g.set_limits("svc", LIM, "autorización del servicio (prueba)", "Diego")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_archivo_danado_bloquea_y_solo_una_persona_lo_recupera(self):
        with open(self.g.path, "w", encoding="utf-8") as fh:
            fh.write('{"schema": 2, "blocks": {')                    # cortado a medias
        self.assertEqual(_code(lambda: self.g.admit("svc")), "guard_state_invalid")
        g2 = ServiceGuard(self.d, self.clock)                         # reiniciar no lo arregla
        self.assertEqual(_code(lambda: g2.admit("svc")), "guard_state_invalid")
        self.assertTrue(g2.view()["invalid"])
        r = g2.repair("Diego", "revisado")
        self.assertTrue(os.path.exists(r["aside"]))                   # el dañado se aparta, no se borra
        self.assertEqual(_code(lambda: g2.admit("svc")), "paused")    # recuperado = en pausa general
        g2.resume_all("Diego")
        self.assertEqual(_code(lambda: g2.admit("svc")), "service_limits_undeclared")   # límites ilegibles: no se inventan

    def test_formato_desconocido_o_tipos_invalidos_bloquean(self):
        for doc in ({"schema": 99}, {"schema": 2, "blocks": [], "limits": {}, "recent": {}, "leases": {}}, [1, 2]):
            with open(self.g.path, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
            self.assertEqual(_code(lambda: self.g.admit("svc")), "guard_state_invalid", doc)

    def test_archivo_ilegible_bloquea(self):
        os.remove(self.g.path)
        os.mkdir(self.g.path)                                         # «archivo» que no se puede leer
        self.assertEqual(_code(lambda: ServiceGuard(self.d, self.clock).admit("svc")), "guard_state_invalid")

    def test_archivo_borrado_con_historial_bloquea(self):
        with open(os.path.join(self.d, "operations.jsonl"), "w", encoding="utf-8") as fh:
            fh.write('{"op_id": "x", "state": "ok"}\n')
        os.remove(self.g.path)
        g = ServiceGuard(self.d, self.clock, history_marker=os.path.join(self.d, "operations.jsonl"))
        self.assertEqual(_code(lambda: g.admit("svc")), "guard_state_invalid")

    def test_fallo_al_guardar_deja_este_proceso_bloqueado(self):
        with mock.patch.object(fleet, "_write_json", side_effect=OSError("disco lleno")):
            self.assertEqual(_code(lambda: self.g.note("svc", "blocked_by_target", "n1")), "guard_storage_failed")
        self.assertEqual(_code(lambda: self.g.admit("svc")), "guard_storage_failed")   # aunque el disco ya funcione
        self.g.repair("Diego", "disco revisado")
        self.g.resume_all("Diego")
        self.g.release("svc")
        self.assertIsInstance(self.g.admit("svc"), str)

    def test_bloqueo_y_cupos_compartidos_entre_instancias_y_reinicios(self):
        g2 = ServiceGuard(self.d, self.clock)                         # otro proceso / reinicio
        lease = self.g.admit("svc")
        self.assertEqual(_code(lambda: g2.admit("svc")), "service_busy")             # max_concurrent=1 GLOBAL
        self.g.release("svc", lease)
        self.g.note("svc", "blocked_by_target", "n1", "eth", http_status=429)
        self.assertEqual(_code(lambda: g2.admit("svc")), "service_restricted")
        self.assertEqual(_code(lambda: ServiceGuard(self.d, self.clock).admit("svc")), "service_restricted")

    def test_cambiar_el_nombre_declarado_no_esquiva_el_bloqueo_del_equipo(self):
        self.g.set_limits("svc-otro", LIM, "autorización", "Diego")
        self.g.note(["svc", "portal.ejemplo"], "blocked_by_target", "n1", http_status=403)
        self.assertEqual(_code(lambda: self.g.admit(["svc-otro", "portal.ejemplo"])), "service_restricted")

    def test_permiso_no_liberado_caduca_solo(self):
        self.g.admit("svc")                                           # el proceso «muere» sin liberar
        self.assertEqual(_code(lambda: self.g.admit("svc")), "service_busy")
        self.clock.t += fleet.LEASE_TTL_S + 1
        self.assertIsInstance(self.g.admit("svc"), str)

    def test_limites_obligatorios_con_autorizacion(self):
        self.assertEqual(_code(lambda: self.g.admit("nuevo")), "service_limits_undeclared")
        self.assertEqual(_code(lambda: self.g.set_limits("nuevo", LIM, "", "Diego")), "authorization_required")
        self.assertEqual(_code(lambda: self.g.set_limits("nuevo", {"per_minute": 5}, "ref", "Diego")), "invalid_limits")
        self.assertEqual(_code(lambda: self.g.set_limits("nuevo", dict(LIM, per_minute=100000), "ref", "Diego")),
                         "invalid_limits")

    def test_cupo_global_entre_procesos_reales(self):
        self.g.set_limits("cupo", dict(LIM, per_minute=7, max_concurrent=16), "autorización", "Diego")
        script = textwrap.dedent(f"""
            import sys; sys.path.insert(0, {RAIZ!r})
            from cauce.remote.fleet import ServiceGuard, FleetError
            g = ServiceGuard({self.d!r}); n = 0
            for _ in range(10):
                try:
                    g.release("cupo", g.admit("cupo")); n += 1
                except FleetError:
                    pass
            print(n)
        """)
        ps = [subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True) for _ in range(3)]
        total = sum(int(p.communicate(timeout=60)[0].strip()) for p in ps)
        self.assertEqual(total, 7, "3 procesos x 10 intentos: el cupo GLOBAL es 7 por minuto")


class LedgerYDomiciliosTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="e271-led-")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_diario_danado_en_medio_bloquea_y_ultima_linea_cortada_se_tolera(self):
        p = os.path.join(self.d, "operations.jsonl")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write('{"op_id": "a1234567", "state": "ok"}\n{"op_id": "b12')
        self.assertIsNone(OperationLedger(self.d).begin("c1234567", "n", "t", "s", None))   # corte al final: vale
        with open(p, "w", encoding="utf-8") as fh:
            fh.write('{"op_id": "a1234567", "state": "sent"}\nbasura\n{"op_id": "c1234567", "state": "ok"}\n')
        self.assertEqual(_code(lambda: OperationLedger(self.d).begin("d1234567", "n", "t", "s", None)),
                         "ledger_state_invalid")

    def test_no_poder_anotar_antes_de_enviar_impide_enviar(self):
        led = OperationLedger(self.d)
        os.mkdir(led.path)                                            # ya no se puede escribir
        self.assertEqual(_code(lambda: led.begin("e1234567", "n", "t", "s", None)), "ledger_storage_failed")
        self.assertEqual(_code(lambda: led.begin("f1234567", "n", "t", "s", None)), "ledger_state_invalid")

    def test_registro_de_domicilios_danado_no_se_sobrescribe_ni_permite(self):
        loc = LocationRegistry(self.d)
        loc.add("casa-a", "A", "Titular", "doc", ["*"])
        with open(loc.path, "w", encoding="utf-8") as fh:
            fh.write("{roto")
        self.assertFalse(loc.permits("casa-a", "svc")[0])
        self.assertEqual(_code(lambda: loc.add("casa-b", "B", "Titular", "doc", ["*"])), "locations_state_invalid")
        with open(loc.path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "{roto")


class _Svc:
    def __init__(self):
        self.hits: dict[str, int] = {}
        self.status = {"/limite": 429}
        svc = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                svc.hits[self.path] = svc.hits.get(self.path, 0) + 1
                st = svc.status.get(self.path, 200)
                self.send_response(st)
                if st == 429:
                    self.send_header("Retry-After", "60")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *a):
                pass
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class AgenteYCoordinadorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="e271-ag-")
        self.svc = _Svc()
        b = f"http://127.0.0.1:{self.svc.port}"
        self.cfg = nodeconfig.load(overrides={
            "node_id": "na", "data_dir": os.path.join(self.tmp, "na"),
            "limits": {"min_interval_per_target_s": 0.0, "timeout_s": 5.0, "jobs_per_minute": 120},
            "targets": {"salud": {"kind": "http_get", "url": b + "/salud"},
                        "limite": {"kind": "http_get", "url": f"http://localhost:{self.svc.port}/limite"}}})
        self.cfg["listen"]["port"] = 0
        os.makedirs(self.cfg["data_dir"], exist_ok=True)
        _, self.tok = TokenStore(os.path.join(self.cfg["data_dir"], "tokens.dat")).create("msi")
        self.ag = NodeAgent(self.cfg, interfaces=None).start()
        self.co = Coordinator(os.path.join(self.tmp, "coord"))
        self.loc = autorizar_lab(self.co, ["127.0.0.1", "localhost"])
        self.co.registry.add("na", f"http://127.0.0.1:{self.ag.port}", self.tok, location_id=self.loc)

    def tearDown(self):
        self.ag.stop()
        self.svc.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def restart(self):
        self.ag.stop()
        self.cfg["listen"]["port"] = self.ag.port
        self.ag = NodeAgent(self.cfg, interfaces=None).start()

    # ---------------------------------------------------------------- agente
    def test_sin_poder_anotar_el_inicio_no_ejecuta(self):
        os.mkdir(self.ag._ops_path + ".x")
        with mock.patch.object(self.ag, "_ops_path", self.ag._ops_path + ".x"):
            self.assertEqual(_code(lambda: self.co.run("na", "salud", request_id="sin-diario-01")), "storage_unavailable")
        self.assertEqual(self.svc.hits.get("/salud", 0), 0)
        self.assertTrue(self.ag.storage_error)
        self.assertEqual(_code(lambda: self.co.run("na", "salud", request_id="sin-diario-02")), "storage_unavailable")

    def test_sin_poder_guardar_el_resultado_el_agente_se_detiene(self):
        real = open

        def falla(path, *a, **k):
            if str(path) == self.ag._results_path and "a" in (a[0] if a else k.get("mode", "r")):
                raise OSError("disco lleno")
            return real(path, *a, **k)
        with mock.patch("builtins.open", falla):
            r = self.co.run("na", "salud", request_id="sin-disco-0001")
        self.assertFalse(r["result"]["persisted"])
        self.assertEqual(_code(lambda: self.co.run("na", "salud", request_id="sin-disco-0002")), "storage_unavailable")
        self.assertEqual(self.svc.hits.get("/salud"), 1)

    def test_diario_de_resultados_danado_al_arrancar_no_ejecuta(self):
        self.co.run("na", "salud", request_id="antes-000001")
        self.co.run("na", "salud", request_id="antes-000002")
        with open(self.ag._results_path, encoding="utf-8") as fh:
            lines = fh.readlines()
        with open(self.ag._results_path, "w", encoding="utf-8") as fh:
            fh.write(lines[0][:20] + "\n" + lines[1])                 # línea dañada EN MEDIO
        self.restart()
        self.assertTrue(self.ag.info()["storage_error"])
        self.assertEqual(_code(lambda: self.co.run("na", "salud", request_id="despues-0001")), "storage_unavailable")

    def test_duplicados_protegidos_tras_rotar_y_reiniciar(self):
        with mock.patch.object(agent_mod, "RESULTS_ROTATE_BYTES", 1), mock.patch.object(agent_mod, "RESULTS_KEEP_LINES", 1):
            for i in range(4):
                self.co.run("na", "salud", request_id=f"rotacion-{i:04d}")
        with open(self.ag._results_path, encoding="utf-8") as fh:
            self.assertEqual(len(fh.readlines()), 1)                  # results.jsonl rotado
        self.restart()
        hits = self.svc.hits["/salud"]
        again = self.ag.run_job({"target": "salud", "request_id": "rotacion-0000"}, SimpleNamespace(name="msi"))
        self.assertTrue(again["replayed"] and again["archived"])
        self.assertEqual(self.svc.hits["/salud"], hits, "un identificador antiguo NUNCA se vuelve a ejecutar")

    def test_pausa_del_destino_sobrevive_al_reinicio_del_agente(self):
        self.co.guard.lift("localhost", "prueba")                     # se mira SOLO la pausa del propio agente
        self.ag.run_job({"target": "limite", "request_id": "limite-00001"}, SimpleNamespace(name="msi"))
        self.restart()
        with self.assertRaises(agent_mod.NodeError) as cm:
            self.ag.run_job({"target": "limite", "request_id": "limite-00002"}, SimpleNamespace(name="msi"))
        self.assertEqual(cm.exception.code, "target_cooling_down")
        self.assertEqual(self.svc.hits["/limite"], 1)

    def test_busqueda_por_identificador_sin_ejecutar(self):
        self.co.run("na", "salud", request_id="buscar-00001")
        self.assertEqual(self.co.lookup("na", "buscar-00001")["state"], "found")
        self.assertEqual(self.co.lookup("na", "noexiste-0001")["state"], "unknown")
        self.assertEqual(self.svc.hits["/salud"], 1)

    # ---------------------------------------------------------------- coordinador
    def _perder_respuesta(self, ejecutar: bool):
        posts = []
        real = _CountingClient.call

        def call(cli, method, path, body=None, auth=True):
            if method == "POST":
                posts.append(body)
                if ejecutar:
                    real(cli, method, path, body, auth)            # llega y se ejecuta, pero la respuesta se pierde
                raise CoordinatorError("node_timeout", "sin respuesta", None, {"phase": "read"})
            return real(cli, method, path, body, auth)
        return posts, mock.patch.object(_CountingClient, "call", call)

    def test_respuesta_perdida_se_recupera_leyendo_sin_reenviar(self):
        self.co.check("na")
        self.co.LOOKUP_PAUSE_S = 0.05
        posts, patch = self._perder_respuesta(ejecutar=True)
        with patch:
            rec = self.co.run("na", "salud", request_id="perdida-00001")
        self.assertEqual(len(posts), 1, "el POST no se repite")
        self.assertTrue(rec["result"]["recovered_by_read"])
        self.assertEqual(self.svc.hits["/salud"], 1)
        self.assertEqual(self.co.ledger.ops["perdida-00001"]["state"], "ok")

    def test_respuesta_perdida_y_sin_resultado_queda_incierta_sin_reenviar(self):
        self.co.check("na")
        self.co.LOOKUP_PAUSE_S = 0.05
        posts, patch = self._perder_respuesta(ejecutar=False)
        with patch:
            self.assertEqual(_code(lambda: self.co.run("na", "salud", request_id="perdida-00002")), "operation_uncertain")
        self.assertEqual(len(posts), 1)
        self.assertEqual(self.co.ledger.ops["perdida-00002"]["state"], "uncertain")
        self.assertEqual(self.co.reconcile("perdida-00002")["found"], False)        # conciliar = leer, no enviar
        self.assertEqual(self.svc.hits.get("/salud", 0), 0)

    def test_la_restriccion_consta_antes_de_liberar_el_permiso(self):
        visto = []
        real = self.co.guard.release

        def release(service, lease=None):
            visto.append(bool(self.co.guard.view()["blocks"]))
            return real(service, lease)
        self.co.guard.release = release
        self.co.run("na", "limite", request_id="limite-00003")
        self.assertEqual(visto, [True])
        self.assertEqual(_code(lambda: ServiceGuard(self.co.dir).admit(["localhost"])), "service_restricted")

    def test_nodo_sin_domicilio_se_supervisa_pero_no_ejecuta(self):
        self.co.registry.add("viejo", f"http://127.0.0.1:{self.ag.port}", self.tok)   # p. ej. un agente anterior
        self.assertEqual(self.co.check("viejo")["state"], "mismatch")                   # se comprueba (supervisión)
        self.co.registry.update("na", location_id=None)
        self.assertEqual(self.co.check("na")["state"], "online")
        self.assertEqual(_code(lambda: self.co.run("na", "salud")), "location_not_permitted")
        self.assertEqual(self.svc.hits.get("/salud", 0), 0)


class OrdenesDeLaPantallaTest(unittest.TestCase):
    """Las órdenes nuevas de «Conexiones» (límites declarados y recuperación) llegan al coordinador REAL."""

    def setUp(self):
        from cauce import nodos_remotos as NR
        from test_e20_nodos_remotos import NP
        self.NR = NR
        self.tmp = tempfile.mkdtemp(prefix="e271-ordenes-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.datos = os.path.join(self.tmp, "datos")
        os.makedirs(self.datos)
        self.co = Coordinator(os.path.join(self.tmp, "coord"))
        self.pub = NP.Publicador(self.co, self.datos)

    def _orden(self, op, nid, **extra):
        return self.NR.submit_order(self.datos, op, nid, "prueba", extra=extra)

    def test_limites_validados_y_declarados_por_orden(self):
        for malo in ({"per_minute": 0}, {"per_minute": 601}, {"block_pause_s": 10}, {"max_concurrent": 17}):
            lim = {"per_minute": 10, "min_interval_s": 1, "max_concurrent": 1, "block_pause_s": 600, **malo}
            with self.assertRaises(self.NR.OrderError):
                self._orden("service_limits", "servicio", service="svc-x", authorization_ref="ref", **lim)
        with self.assertRaises(self.NR.OrderError):               # sin referencia de la autorización real
            self._orden("service_limits", "servicio", service="svc-x", per_minute=10, min_interval_s=1,
                        max_concurrent=1, block_pause_s=600)
        self._orden("service_limits", "servicio", service="SVC-X", authorization_ref="contrato 12/2026", per_minute=10,
                    min_interval_s=1, max_concurrent=1, block_pause_s=600)
        self.pub.process_orders()
        lim = self.co.guard.limits_for("svc-x")
        self.assertEqual((lim["per_minute"], lim["authorization_ref"]), (10, "contrato 12/2026"))
        # y sobreviven a reiniciar el coordinador
        self.assertEqual(Coordinator(self.co.dir).guard.limits_for("svc-x")["per_minute"], 10)

    def test_estado_danado_visible_y_recuperacion_con_motivo(self):
        with open(self.co.guard.path, "w") as fh:
            fh.write("{roto")
        self.pub.publish()
        sv = self.NR.status_view(self.datos, time.time()) if hasattr(self.NR, "status_view") else None
        self.assertTrue(self.co.guard.view()["invalid"])
        if sv is not None:
            self.assertTrue(sv["fleet"]["guard_invalid"])
        with self.assertRaises(self.NR.OrderError):
            self._orden("guard_repair", "flota")                  # sin motivo, no
        self._orden("guard_repair", "flota", reason="archivo dañado en prueba")
        self.pub.process_orders()
        v = self.co.guard.view()
        self.assertFalse(v["invalid"])
        self.assertTrue(v["paused_all"], "tras recuperar, todo queda en pausa general hasta que una persona reanude")
        self.assertTrue(any(n.startswith("service_guard.json.danado-") for n in os.listdir(self.co.dir)))


class HealthJsonlConcurrenteTest(unittest.TestCase):
    """E27.1 · hallado en la MSI (Windows): comprobaciones en paralelo mezclaban líneas de health.jsonl (~1,5 %)."""

    def test_hilos_y_procesos_escriben_lineas_completas(self):
        d = tempfile.mkdtemp(prefix="e271-health-")
        self.addCleanup(shutil.rmtree, d, True)
        co = Coordinator(d)
        relleno = "x" * 3000                                   # líneas largas: en Windows se partían
        codigo = textwrap.dedent(f"""
            import sys; sys.path.insert(0, {repr(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))})
            from cauce.remote.coordinator import Coordinator
            co = Coordinator(sys.argv[1])
            for i in range(200):
                co._append(co._health, {{"p": "hijo", "i": i, "r": "{relleno}"}})
        """)
        procs = [subprocess.Popen([sys.executable, "-c", codigo, d]) for _ in range(2)]

        def escribir(n):
            for i in range(200):
                co._append(co._health, {"p": n, "i": i, "r": relleno})
        hilos = [threading.Thread(target=escribir, args=(f"h{k}",)) for k in range(6)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join()
        for p in procs:
            self.assertEqual(p.wait(timeout=120), 0)
        with open(co._health, encoding="utf-8") as fh:
            lineas = fh.read().splitlines()
        self.assertEqual(len(lineas), 8 * 200)
        for ln in lineas:
            self.assertEqual(json.loads(ln)["r"], relleno)


if __name__ == "__main__":
    unittest.main()
