"""E29 · Firma del servicio de salud con credencial individual: seguridad y compatibilidad."""
from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from cauce import salud_auth as sa
from cauce.remote import agent as agent_mod, nodeconfig
from cauce.remote.agent import NodeAgent
from cauce.remote.nodeconfig import NodeConfigError
from cauce.tokens import TokenStore

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
M = "m" * 40
URL = "https://cauce-salud.ejemplo.workers.dev/v1/salud"


class Criptografia(unittest.TestCase):
    def test_vector_igual_al_del_servicio(self):   # el mismo vector está fijo en scripts/e27/servicio_salud/prueba_worker.mjs
        sec = sa.derivar(M, "casa-ronaldo-g1")
        self.assertEqual(sec, "985ce45f2e28dff70b2840e302299385d131ba83e18fd1fe9ab6af7f7ea95549")
        self.assertEqual(sa.firma(sec, "casa-ronaldo-g1", "GET", 1800000000),
                         "CauceSalud id=casa-ronaldo-g1,t=1800000000,f=94e2cba113ac686ec2f6558a9e9ebff90898c8fb1003b9e42078c943f26ddcb6")

    def test_secretos_distintos_por_domicilio_y_no_se_deduce_el_maestro(self):
        a, b = sa.derivar(M, "casa-a-g1"), sa.derivar(M, "casa-b-g1")
        self.assertNotEqual(a, b)
        self.assertNotIn(M, a)
        self.assertEqual(len(a), 64)

    def test_verificacion_acepta_y_rechaza(self):
        h = sa.firma(sa.derivar(M, "casa-a-g1"), "casa-a-g1", "GET", 1_800_000_000)
        self.assertEqual(sa.verificar(M, h, "GET", 1_800_000_000), "casa-a-g1")
        self.assertIsNone(sa.verificar(M, h, "HEAD", 1_800_000_000))            # otro método
        self.assertIsNone(sa.verificar(M, h, "GET", 1_800_000_121))             # caducada
        self.assertIsNone(sa.verificar("x" * 40, h, "GET", 1_800_000_000))      # otro maestro
        self.assertIsNone(sa.verificar(M, h, "GET", 1_800_000_000, frozenset({"casa-a-g1"})))   # revocada
        # el secreto de A firmando como B no sirve
        falsa = sa.firma(sa.derivar(M, "casa-a-g1"), "casa-b-g1", "GET", 1_800_000_000)
        self.assertIsNone(sa.verificar(M, falsa, "GET", 1_800_000_000))

    def test_ids_y_maestro_invalidos(self):
        for mal in ("", "A", "ab", "casa x", "../x", "x" * 41, None):
            with self.assertRaises(sa.SaludAuthError):
                sa.comprobar_id(mal)
        with self.assertRaises(sa.SaludAuthError):
            sa.derivar("corto", "casa-a-g1")


class Configuracion(unittest.TestCase):
    def _cfg(self, **t):
        base = {"kind": "http_get", "url": URL, "service": "salud-propia", "firma": {"id": "casa-a-g1"}}
        base.update(t)
        return nodeconfig.load(overrides={"node_id": "na", "data_dir": tempfile.mkdtemp(), "targets": {"salud": base}})

    def test_valida(self):
        self.assertEqual(self._cfg()["targets"]["salud"]["firma"], {"id": "casa-a-g1"})

    def test_rechazos(self):
        for kw in ({"url": "http://x.example/v1/salud"},                       # sin TLS
                   {"url": "https://x.example/otra"},                          # otra ruta
                   {"url": URL + "?destino=x"},                                # parámetros
                   {"service": None},                                          # sin servicio declarado: sin límites
                   {"firma": {"id": "casa-a-g1", "secreto": "x" * 64}},        # secreto en la configuración
                   {"firma": {"id": "MAL"}},
                   {"kind": "tcp_connect", "address": "x.example:443"}):
            with self.subTest(kw=kw), self.assertRaises(NodeConfigError):
                t = {"kind": "http_get", "url": URL, "service": "salud-propia", "firma": {"id": "casa-a-g1"}}
                t.update(kw)
                if kw.get("service", 1) is None:
                    t.pop("service")
                nodeconfig.load(overrides={"node_id": "na", "data_dir": tempfile.mkdtemp(), "targets": {"salud": t}})

    def test_egress_check_firmado(self):
        c = nodeconfig.load(overrides={"node_id": "na", "data_dir": tempfile.mkdtemp(),
                                       "targets": {"ab": {"kind": "dns_resolve", "host": "x.example"}},
                                       "egress_check": {"url": URL, "firma": {"id": "casa-a-g1"}}})
        self.assertEqual(c["egress_check"]["firma"], {"id": "casa-a-g1"})
        with self.assertRaises(NodeConfigError):
            nodeconfig.load(overrides={"node_id": "na", "data_dir": tempfile.mkdtemp(),
                                       "targets": {"ab": {"kind": "dns_resolve", "host": "x.example"}},
                                       "egress_check": {"url": "https://x.example/ip", "firma": {"id": "casa-a-g1"}}})

    def test_configuracion_anterior_sigue_valida(self):   # compatibilidad: sin «firma» nada cambia
        c = nodeconfig.load(overrides={"node_id": "na", "data_dir": tempfile.mkdtemp(),
                                       "targets": {"ab": {"kind": "http_get", "url": "http://127.0.0.1:9/x"}}})
        self.assertNotIn("firma", c["targets"]["ab"])


class Agente(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="e29-")
        self.cfg = nodeconfig.load(overrides={
            "node_id": "na", "data_dir": os.path.join(self.tmp, "na"),
            "limits": {"min_interval_per_target_s": 0.0},
            "targets": {"salud": {"kind": "http_get", "url": URL, "service": "salud-propia", "firma": {"id": "casa-a-g1"}},
                        "cabeza": {"kind": "http_head", "url": URL, "service": "salud-propia", "firma": {"id": "casa-a-g1"}}}})
        self.cfg["listen"]["port"] = 0
        os.makedirs(self.cfg["data_dir"], exist_ok=True)
        self.ag = NodeAgent(self.cfg, interfaces=None)

    def tearDown(self):
        self.ag.httpd.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _captura(self):
        vistos = []

        def falso(url, method, timeout, *a, **k):
            vistos.append((url, method, k.get("authorization")))
            return {"ok": True, "outcome": "ok", "detail": "x", "latency_ms": {"total": 1.0}, "link": None}
        return vistos, mock.patch.object(agent_mod.probes, "http_query", falso)

    def test_firma_cada_peticion_con_su_metodo_y_sin_secreto_en_el_resultado(self):
        sec = sa.derivar(M, "casa-a-g1")
        sa.guardar_credencial(self.cfg["data_dir"], "casa-a-g1", sec)
        vistos, p = self._captura()
        with p:
            r1 = self.ag._exec(self.ag.targets["salud"], None)
            r2 = self.ag._exec(self.ag.targets["cabeza"], None)
        self.assertEqual([v[1] for v in vistos], ["GET", "HEAD"])
        self.assertEqual(sa.verificar(M, vistos[0][2], "GET"), "casa-a-g1")
        self.assertEqual(sa.verificar(M, vistos[1][2], "HEAD"), "casa-a-g1")
        self.assertNotIn(sec, json.dumps([r1, r2]))
        self.assertNotIn(sec, json.dumps(self.ag.info()))
        a = self.ag.info()["targets"]["salud"]["auth"]
        self.assertEqual(a, {"scheme": "cauce.salud/2", "id": "casa-a-g1", "installed": True})

    def test_sin_credencial_no_abre_ninguna_conexion(self):
        vistos, p = self._captura()
        with p:
            r = self.ag._exec(self.ag.targets["salud"], None)
        self.assertEqual(vistos, [])
        self.assertEqual((r["ok"], r["outcome"]), (False, "credential_missing"))
        self.assertFalse(self.ag.info()["targets"]["salud"]["auth"]["installed"])

    def test_revocacion_local_borra_y_deja_de_consultar(self):
        sa.guardar_credencial(self.cfg["data_dir"], "casa-a-g1", sa.derivar(M, "casa-a-g1"))
        self.assertTrue(sa.borrar_credencial(self.cfg["data_dir"], "casa-a-g1"))
        self.assertFalse(sa.borrar_credencial(self.cfg["data_dir"], "casa-a-g1"))
        vistos, p = self._captura()
        with p:
            self.assertEqual(self.ag._exec(self.ag.targets["salud"], None)["outcome"], "credential_missing")
        self.assertEqual(vistos, [])

    def test_almacen_ilegible_falla_cerrado(self):
        p0 = sa.ruta_credencial(self.cfg["data_dir"], "casa-a-g1")
        os.makedirs(os.path.dirname(p0))
        open(p0, "wb").write(b"basura")
        vistos, p = self._captura()
        with p:
            self.assertEqual(self.ag._exec(self.ag.targets["salud"], None)["outcome"], "credential_unreadable")
        self.assertEqual(vistos, [])

    def test_destinos_sin_firma_no_envian_authorization(self):   # compatibilidad con la configuración anterior
        cfg = nodeconfig.load(overrides={"node_id": "nb", "data_dir": os.path.join(self.tmp, "nb"),
                                         "targets": {"ab": {"kind": "http_get", "url": "http://127.0.0.1:9/x"}}})
        cfg["listen"]["port"] = 0
        ag = NodeAgent(cfg, interfaces=None)
        try:
            vistos, p = self._captura()
            with p:
                ag._exec(ag.targets["ab"], None)
            self.assertIsNone(vistos[0][2])
        finally:
            ag.httpd.server_close()

    def test_el_agente_anuncia_la_capacidad_sin_romper_las_anteriores(self):
        f = self.ag.info()["features"]
        for anterior in ("links", "ops_journal", "location", "request_lookup"):
            self.assertIn(anterior, f)
        self.assertIn("health_auth", f)


class Registro(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="e29r-")
        self.reg = sa.Registro(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_emitir_rotar_revocar(self):
        s1 = self.reg.emitir("casa-a-g1", "Casa A", "carta del titular 2026-12-10")
        self.assertEqual(s1, sa.derivar(self.reg.maestro(), "casa-a-g1"))
        s2 = self.reg.emitir("casa-a-g2", "Casa A", "carta del titular 2026-12-10", reemplaza="casa-a-g1")
        self.assertNotEqual(s1, s2)
        self.reg.marcar("casa-a-g1", "revocada")
        self.assertEqual(self.reg.revocados(), ["casa-a-g1"])
        self.assertEqual(sa.verificar(self.reg.maestro(), sa.firma(s1, "casa-a-g1", "GET", 1_800_000_000), "GET",
                                      1_800_000_000, frozenset(self.reg.revocados())), None)
        self.assertEqual(sa.verificar(self.reg.maestro(), sa.firma(s2, "casa-a-g2", "GET", 1_800_000_000), "GET",
                                      1_800_000_000, frozenset(self.reg.revocados())), "casa-a-g2")

    def test_sin_autorizacion_no_se_emite_y_los_ids_no_se_reutilizan(self):
        with self.assertRaises(sa.SaludAuthError):
            self.reg.emitir("casa-a-g1", "Casa A", "  ")
        self.reg.emitir("casa-a-g1", "Casa A", "ref")
        with self.assertRaises(sa.SaludAuthError):
            self.reg.emitir("casa-a-g1", "Casa A", "ref")

    def test_el_registro_no_contiene_secretos(self):
        s = self.reg.emitir("casa-a-g1", "Casa A", "ref")
        txt = open(self.reg.path, encoding="utf-8").read()
        self.assertNotIn(s, txt)
        self.assertNotIn(self.reg.maestro(), txt)


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="e29c-")
        self.script = os.path.join(RAIZ, "scripts", "e29", "credenciales_salud.py")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _msi(self, *args, **k):
        return subprocess.run([sys.executable, "-I", self.script, "--data-dir", os.path.join(self.tmp, "msi"), *args],
                              capture_output=True, text=True, **k)

    def test_flujo_completo_de_entrega_e_importacion(self):
        ent = os.path.join(self.tmp, "entrega.json")
        r = self._msi("emitir", "--id", "casa-a-g1", "--domicilio", "Casa A", "--autorizacion", "ref-1", "--salida", ent)
        self.assertEqual(r.returncode, 0, r.stderr)
        secreto = json.load(open(ent))["secreto"]
        self.assertNotIn(secreto, r.stdout + r.stderr)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(ent).st_mode), 0o600)
        nodo = os.path.join(self.tmp, "nodo")
        r = subprocess.run([sys.executable, "-m", "cauce.remote", "--data-dir", nodo, "salud", "importar", ent],
                           capture_output=True, text=True, cwd=RAIZ, env={**os.environ, "PYTHONPATH": RAIZ})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(secreto, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(ent), "el archivo de entrega debe borrarse")
        self.assertEqual(sa.leer_credencial(nodo, "casa-a-g1"), secreto)
        if os.name == "posix":
            raw = open(sa.ruta_credencial(nodo, "casa-a-g1"), "rb").read()
            self.assertTrue(raw.startswith(b"CAUCE-"))
        r = subprocess.run([sys.executable, "-m", "cauce.remote", "--data-dir", nodo, "salud", "borrar", "casa-a-g1"],
                           capture_output=True, text=True, cwd=RAIZ, env={**os.environ, "PYTHONPATH": RAIZ})
        self.assertEqual(r.returncode, 0)
        self.assertIsNone(sa.leer_credencial(nodo, "casa-a-g1"))

    def test_sin_salida_o_sin_autorizacion_se_niega(self):
        self.assertEqual(self._msi("emitir", "--id", "casa-a-g1", "--domicilio", "X", "--autorizacion", "r").returncode, 2)
        r = self._msi("emitir", "--id", "casa-a-g1", "--domicilio", "X", "--autorizacion", " ",
                      "--salida", os.path.join(self.tmp, "e.json"))
        self.assertEqual(r.returncode, 3)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "e.json")))

    def test_revocados_por_tuberia_y_no_reutiliza_ids(self):
        ent = os.path.join(self.tmp, "e.json")
        self.assertEqual(self._msi("emitir", "--id", "casa-a-g1", "--domicilio", "X", "--autorizacion", "r", "--salida", ent).returncode, 0)
        self.assertEqual(self._msi("revocar", "--id", "casa-a-g1").returncode, 0)
        self.assertEqual(self._msi("revocados").stdout, "casa-a-g1")     # capture_output = tubería, no terminal
        os.remove(ent)
        r = self._msi("emitir", "--id", "casa-a-g1", "--domicilio", "X", "--autorizacion", "r", "--salida", ent)
        self.assertEqual(r.returncode, 3)

    def test_importar_rechaza_archivos_ajenos(self):
        f = os.path.join(self.tmp, "x.json")
        json.dump({"schema": "otra", "id": "casa-a-g1", "secreto": "0" * 64}, open(f, "w"))
        r = subprocess.run([sys.executable, "-m", "cauce.remote", "--data-dir", os.path.join(self.tmp, "n"), "salud", "importar", f],
                           capture_output=True, text=True, cwd=RAIZ, env={**os.environ, "PYTHONPATH": RAIZ})
        self.assertEqual(r.returncode, 4)


class ComprobarV2(unittest.TestCase):
    def test_consulta_firmada_v2_contra_un_servidor_que_verifica_como_el_servicio(self):
        import http.server
        import threading
        sys.path.insert(0, os.path.join(RAIZ, "scripts", "e29"))
        import credenciales_salud as cs
        revocados = set()

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                ua = self.headers.get("User-Agent", "")
                quien = sa.verificar(M, self.headers.get("Authorization", ""), "GET", revocados=frozenset(revocados))
                ok = quien and not ua.startswith("Python-urllib")
                self.send_response(200 if ok else 401)
                self.send_header("Content-Length", "40")
                self.end_headers()
                self.wfile.write(json.dumps({"schema": "cauce.salud/1", "ok": True}).ljust(40).encode())

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_port}/v1/salud"
            sec = sa.derivar(M, "msi-prueba-g1")
            st, d, err = cs.consultar_v2(url, sec, "msi-prueba-g1")
            self.assertEqual((st, d.get("ok"), err), (200, True, None))
            revocados.add("msi-prueba-g1")
            self.assertEqual(cs.consultar_v2(url, sec, "msi-prueba-g1")[0], 401)    # revocada
            self.assertEqual(cs.consultar_v2(url, sa.derivar(M, "otra-casa-g1"), "msi-prueba-g1")[0], 401)   # secreto de otro id
        finally:
            srv.shutdown()


class ServicioNode(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node no disponible")
    def test_prueba_del_servicio(self):
        r = subprocess.run(["node", os.path.join(RAIZ, "scripts", "e27", "servicio_salud", "prueba_worker.mjs")],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK", r.stdout)


if __name__ == "__main__":
    unittest.main()
