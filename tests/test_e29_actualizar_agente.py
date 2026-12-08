"""E29 · Actualización del agente remoto del 0.1.0 (commit real b929551, el de Ronaldo) al actual, con reversión.

Se usa el código REAL anterior (git archive), no una simulación: se crea con él la credencial y la auditoría, se actualiza y se
comprueba que el agente nuevo atiende con la MISMA credencial, identidad y auditoría. Se omite si el commit no está en el clon."""
from __future__ import annotations

import hashlib
import http.server
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEJO = "b929551"
ACT = os.path.join(RAIZ, "scripts", "e29", "actualizar_agente.py")


def _hay_commit() -> bool:
    def hay():
        return subprocess.run(["git", "cat-file", "-e", VIEJO + "^{commit}"], cwd=RAIZ, capture_output=True).returncode == 0
    if hay():
        return True
    try:   # clon superficial (CI): se trae solo ese commit del repositorio de origen
        subprocess.run(["git", "fetch", "-q", "--depth=1", "origin", VIEJO], cwd=RAIZ, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    return hay()


def _libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Destino(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


@unittest.skipUnless(_hay_commit(), f"el commit {VIEJO} no está en este clon")
class ActualizacionDelAgente(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="e29a-")
        self.codigo = os.path.join(self.tmp, "cauce-nodo-remoto")
        os.makedirs(self.codigo)
        tar = subprocess.run(["git", "archive", VIEJO, "cauce"], cwd=RAIZ, capture_output=True, check=True).stdout
        tarfile.open(fileobj=io.BytesIO(tar)).extractall(self.codigo)
        self.dest = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Destino)
        threading.Thread(target=self.dest.serve_forever, daemon=True).start()
        self.port = _libre()
        self.datos = os.path.join(self.tmp, "datos")
        self.cfg = os.path.join(self.codigo, "nodo.json")
        json.dump({"node_id": "nodo-prueba", "listen": {"host": "127.0.0.1", "port": self.port}, "allowed_peers": ["127.0.0.1"],
                   "data_dir": self.datos, "limits": {"min_interval_per_target_s": 0},
                   "targets": {"salud": {"kind": "http_get", "url": f"http://127.0.0.1:{self.dest.server_port}/v1/x"}}},
                  open(self.cfg, "w"))
        self.procs: list[subprocess.Popen] = []
        r = self._py(["-m", "cauce.remote", "token", "create", "--name", "msi", "--config", self.cfg])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.token = [x for x in r.stdout.split() if x.startswith("cr1.")][0]

    def tearDown(self):
        for p in self.procs:
            p.terminate()
            p.wait(5)
        self.dest.shutdown(); self.dest.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _py(self, args):
        return subprocess.run([sys.executable, *args], cwd=self.codigo, capture_output=True, text=True, timeout=120)

    def _arrancar(self):
        p = subprocess.Popen([sys.executable, "-m", "cauce.remote", "agent", "--config", self.cfg], cwd=self.codigo,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                return p
            except OSError:
                time.sleep(0.1)
        self.fail("el agente no arrancó")

    def _parar(self, p):
        p.terminate(); p.wait(5)
        self.procs.remove(p)

    def _http(self, metodo, ruta, cuerpo=None):
        rq = urllib.request.Request(f"http://127.0.0.1:{self.port}{ruta}", method=metodo,
                                    data=json.dumps(cuerpo).encode() if cuerpo is not None else None,
                                    headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(rq, timeout=10) as r:
            return json.loads(r.read())

    def _paquete(self, roto=False):
        sal = os.path.join(self.tmp, "paq")
        subprocess.run([sys.executable, os.path.join(RAIZ, "scripts", "e29", "crear_paquete_agente.py"), "--salida", sal],
                       check=True, capture_output=True)
        z = os.path.join(sal, [n for n in os.listdir(sal) if n.endswith(".zip")][0])
        if roto:   # paquete con manifiesto coherente pero código inservible
            man, archivos = None, {}
            with zipfile.ZipFile(z) as zf:
                for n in zf.namelist():
                    archivos[n] = zf.read(n)
            archivos["cauce/__init__.py"] = b"def roto(:\n"
            man = json.loads(archivos["MANIFEST.json"])
            man["archivos"]["cauce/__init__.py"] = hashlib.sha256(archivos["cauce/__init__.py"]).hexdigest()
            archivos["MANIFEST.json"] = json.dumps(man).encode()
            z = os.path.join(sal, "roto.zip")
            with zipfile.ZipFile(z, "w") as zf:
                for n, b in archivos.items():
                    zf.writestr(n, b)
        return z

    def _actualizar(self, paquete):
        return subprocess.run([sys.executable, ACT, "actualizar", "--paquete", paquete, "--codigo", self.codigo, "--config", self.cfg],
                              capture_output=True, text=True, timeout=300)

    def test_el_agente_viejo_es_el_real_0_1_0(self):
        self.assertIn('"0.1.0"', open(os.path.join(self.codigo, "cauce", "__init__.py")).read())

    def test_actualiza_conservando_identidad_credencial_y_auditoria(self):
        p = self._arrancar()
        self.assertEqual(self._http("GET", "/node/v1/info")["node_id"], "nodo-prueba")
        self.assertTrue(self._http("POST", "/node/v1/jobs", {"target": "salud", "request_id": "antes-0001"})["ok"])
        self._parar(p)
        antes = json.loads(subprocess.run([sys.executable, ACT, "inspeccionar", "--codigo", self.codigo, "--config", self.cfg],
                                          capture_output=True, text=True).stdout)
        self.assertEqual(antes["version"], "0.1.0")
        self.assertFalse(antes["agente_en_marcha"])
        self.assertTrue(antes["auditoria"]["cadena_ok"])

        r = self._actualizar(self._paquete())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        inf = json.loads(r.stdout)
        self.assertEqual((inf["problemas"], inf["revertida"], inf["node_id"]), ([], False, "nodo-prueba"))
        self.assertNotEqual(inf["version_despues"], "0.1.0")
        self.assertIn("health_auth", inf["capacidades_despues"])
        self.assertTrue(os.path.exists(os.path.join(inf["respaldo"], "codigo-cauce-anterior.zip")))
        self.assertTrue(os.path.exists(os.path.join(inf["respaldo"], "datos-nodo.zip")))

        p = self._arrancar()    # la misma orden de arranque de siempre, con el código nuevo y la MISMA credencial
        info = self._http("GET", "/node/v1/info")
        self.assertEqual(info["node_id"], "nodo-prueba")
        self.assertIn("health_auth", info["features"])
        self.assertTrue(self._http("POST", "/node/v1/jobs", {"target": "salud", "request_id": "despues-001"})["ok"])
        self._parar(p)
        despues = json.loads(subprocess.run([sys.executable, ACT, "inspeccionar", "--codigo", self.codigo, "--config", self.cfg],
                                            capture_output=True, text=True).stdout)
        self.assertTrue(despues["auditoria"]["cadena_ok"])     # la cadena anterior continúa sin romperse
        self.assertEqual(despues["tokens"], antes["tokens"])

    def test_conserva_el_mecanismo_de_arranque(self):
        """Un script de arranque junto al código y un acceso en la carpeta Inicio quedan idénticos y se registran antes/después."""
        inicio = os.path.join(self.tmp, "Inicio")
        os.makedirs(inicio)
        bat = os.path.join(self.codigo, "iniciar_agente.cmd")
        acc = os.path.join(inicio, "cauce-agente.cmd")
        open(bat, "w").write("python -m cauce.remote agent --config nodo.json\n")
        open(acc, "w").write("@echo off\ncd /d C:\\cauce-nodo-remoto\n")
        h = (hashlib.sha256(open(bat, "rb").read()).hexdigest(), hashlib.sha256(open(acc, "rb").read()).hexdigest())
        env = {**os.environ, "CAUCE_ARRANQUE_DIR": inicio}
        ins = json.loads(subprocess.run([sys.executable, ACT, "inspeccionar", "--codigo", self.codigo, "--config", self.cfg],
                                        capture_output=True, text=True, env=env).stdout)
        self.assertEqual(ins["arranque"]["scripts_en_carpeta"]["iniciar_agente.cmd"], h[0])
        self.assertEqual(ins["arranque"]["inicio"]["cauce-agente.cmd"], h[1])
        r = subprocess.run([sys.executable, ACT, "actualizar", "--paquete", self._paquete(), "--codigo", self.codigo, "--config", self.cfg],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((hashlib.sha256(open(bat, "rb").read()).hexdigest(), hashlib.sha256(open(acc, "rb").read()).hexdigest()), h)
        # y si alguien lo cambiara durante la actualización, se detectaría: la comparación está en el informe
        self.assertEqual(json.loads(r.stdout)["problemas"], [])

    def test_inspeccionar_y_actualizar_no_reescriben_las_credenciales(self):
        """Regresión (hallada en la MSI con DPAPI): abrir TokenStore reescribe tokens.dat y con DPAPI cada reescritura da bytes
        distintos, así que la actualización se revertía siempre y «inspeccionar» no era de solo lectura."""
        tok = os.path.join(self.datos, "tokens.dat")
        st0 = os.stat(tok)
        for _ in range(2):
            subprocess.run([sys.executable, ACT, "inspeccionar", "--codigo", self.codigo, "--config", self.cfg], capture_output=True, check=True)
        st1 = os.stat(tok)
        self.assertEqual((st0.st_mtime_ns, st0.st_ino), (st1.st_mtime_ns, st1.st_ino), "inspeccionar tocó tokens.dat")
        r = self._actualizar(self._paquete())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        st2 = os.stat(tok)
        self.assertEqual((st0.st_mtime_ns, st0.st_ino), (st2.st_mtime_ns, st2.st_ino), "actualizar tocó tokens.dat")

    def test_se_compara_el_contenido_de_las_credenciales_y_no_sus_bytes(self):
        """Con DPAPI los bytes cambian aunque el contenido sea el mismo: se simula reescribiendo el archivo con otro formato."""
        def sonda():
            return json.loads(subprocess.run([sys.executable, ACT, "inspeccionar", "--codigo", self.codigo, "--config", self.cfg],
                                             capture_output=True, text=True, check=True).stdout)
        a = sonda()
        tok = os.path.join(self.datos, "tokens.dat")
        with open(tok, "rb") as fh:
            raw = fh.read()
        self.assertTrue(raw.startswith(b"CAUCE-"))
        # E31.4: se reescribe con el PROPIO almacén (DPAPI en Windows, que cifra de nuevo: otros bytes; PLAIN en Linux,
        # con otro formato JSON: otros bytes). Antes, en Windows esta prueba no cambiaba nada y no comprobaba nada.
        from cauce.secrets_store import read_secret, write_secret
        write_secret(tok, json.dumps(json.loads(read_secret(tok)), indent=2))
        with open(tok, "rb") as fh:
            self.assertNotEqual(fh.read(), raw, "el mismo contenido debía quedar con otros bytes")
        b = sonda()
        self.assertEqual(a["tokens_contenido_sha"], b["tokens_contenido_sha"])
        self.assertEqual(a["tokens"], b["tokens"])

    def test_si_cambia_el_contenido_de_las_credenciales_se_revierte(self):
        """El otro lado: una credencial realmente distinta tras actualizar SÍ es un problema."""
        p = self._paquete()
        tok = os.path.join(self.datos, "tokens.dat")
        # el paquete «malo» incluye un código que revoca la credencial al cargar la configuración
        with zipfile.ZipFile(p) as zf:
            archivos = {n: zf.read(n) for n in zf.namelist()}
        # E31.4: la revocación se escribe con el propio almacén del agente (DPAPI en Windows, PLAIN en Linux). Antes leía
        # tokens.dat como JSON en claro y en Windows fallaba por «no pudo leer», no por el cambio de credenciales.
        extra = (b"\nimport json as _j, os as _o\n_t = _o.path.join(_o.environ.get('CAUCE_TEST_TOK',''), 'tokens.dat')\n"
                 b"if _o.environ.get('CAUCE_TEST_TOK') and _o.path.exists(_t):\n"
                 b"    from cauce.secrets_store import read_secret as _r, write_secret as _w\n"
                 b"    _d = _j.loads(_r(_t))\n"
                 b"    for _x in _d['tokens']: _x['revoked_at'] = 1.0\n"
                 b"    _w(_t, _j.dumps(_d))\n")
        archivos["cauce/remote/nodeconfig.py"] += extra
        man = json.loads(archivos["MANIFEST.json"])
        man["archivos"]["cauce/remote/nodeconfig.py"] = hashlib.sha256(archivos["cauce/remote/nodeconfig.py"]).hexdigest()
        archivos["MANIFEST.json"] = json.dumps(man).encode()
        mal = os.path.join(self.tmp, "mal2.zip")
        with zipfile.ZipFile(mal, "w") as zf:
            for n, b in archivos.items():
                zf.writestr(n, b)
        r = subprocess.run([sys.executable, ACT, "actualizar", "--paquete", mal, "--codigo", self.codigo, "--config", self.cfg],
                           capture_output=True, text=True, env={**os.environ, "CAUCE_TEST_TOK": self.datos})
        inf = json.loads(r.stdout)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(inf["revertida"])
        self.assertIn("cambiaron las credenciales del nodo", inf["problemas"])          # revertida POR ESA razón
        self.assertFalse(any("no pudo leer" in x for x in inf["problemas"]), inf["problemas"])
        self.assertEqual(inf["version_tras_revertir"], "0.1.0")

    def test_no_actualiza_con_el_agente_en_marcha(self):
        self._arrancar()
        r = self._actualizar(self._paquete())
        self.assertEqual(r.returncode, 2)
        self.assertIn("en marcha", r.stderr)
        self.assertIn('"0.1.0"', open(os.path.join(self.codigo, "cauce", "__init__.py")).read())

    def test_paquete_manipulado_se_rechaza_sin_tocar_nada(self):
        z = self._paquete()
        with zipfile.ZipFile(z) as zf:
            archivos = {n: zf.read(n) for n in zf.namelist()}
        archivos["cauce/remote/agent.py"] += b"\n# manipulado\n"
        mal = os.path.join(self.tmp, "mal.zip")
        with zipfile.ZipFile(mal, "w") as zf:
            for n, b in archivos.items():
                zf.writestr(n, b)
        r = self._actualizar(mal)
        self.assertEqual(r.returncode, 2)
        self.assertFalse([d for d in os.listdir(self.tmp) if d.startswith("cauce-agente-respaldo")])
        self.assertIn('"0.1.0"', open(os.path.join(self.codigo, "cauce", "__init__.py")).read())

    def test_si_el_codigo_nuevo_falla_vuelve_al_anterior(self):
        antes = _arbol(os.path.join(self.codigo, "cauce"))
        r = self._actualizar(self._paquete(roto=True))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        inf = json.loads(r.stdout)
        self.assertTrue(inf["revertida"])
        self.assertEqual(inf["version_tras_revertir"], "0.1.0")
        self.assertEqual(_arbol(os.path.join(self.codigo, "cauce")), antes)
        p = self._arrancar()      # y el agente anterior sigue sirviendo con su credencial
        self.assertEqual(self._http("GET", "/node/v1/info")["node_id"], "nodo-prueba")
        self._parar(p)

    def test_el_coordinador_actual_supervisa_al_agente_anterior(self):
        """Compatibilidad de supervisión: el 0.1.0 real, sin actualizar, sigue siendo visible para el coordinador nuevo."""
        p = self._arrancar()
        tf = os.path.join(self.tmp, "tok.txt")
        open(tf, "w").write(self.token)
        coord = os.path.join(self.tmp, "coord")
        env = {**os.environ, "PYTHONPATH": RAIZ}
        r = subprocess.run([sys.executable, "-m", "cauce.remote", "--data-dir", coord, "node", "add", "--id", "nodo-prueba",
                            "--url", f"http://127.0.0.1:{self.port}", "--token-file", tf], cwd=RAIZ, capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = subprocess.run([sys.executable, "-m", "cauce.remote", "--data-dir", coord, "check", "nodo-prueba"], cwd=RAIZ,
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("nodo-prueba", r.stdout)
        self.assertRegex(r.stdout, r"nodo-prueba\s+(online|available|disponible|ok)")
        self.assertIn("salud", r.stdout)       # ve sus destinos
        self._parar(p)

    def _cli_salud(self, *args):
        return subprocess.run([sys.executable, "-m", "cauce.remote", "--data-dir", self.datos, "salud", *args], cwd=self.codigo,
                              capture_output=True, text=True, env={**os.environ, "PYTHONPATH": self.codigo})

    def test_configurar_salud_tras_actualizar_y_no_antes(self):
        ent = os.path.join(self.tmp, "ent.json")
        url = "https://salud.ejemplo.invalid/v1/salud"
        msi = os.path.join(self.tmp, "msi")
        r = subprocess.run([sys.executable, os.path.join(RAIZ, "scripts", "e29", "credenciales_salud.py"), "--data-dir", msi, "emitir",
                            "--id", "casa-ronaldo-g1", "--domicilio", "Casa de Ronaldo", "--autorizacion", "ref-prueba",
                            "--url-servicio", url, "--salida", ent], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        secreto = json.load(open(ent))["secreto"]
        # con el código 0.1.0 NO se puede configurar (no entiende «firma»)
        antes = subprocess.run([sys.executable, ACT, "configurar-salud", "--codigo", self.codigo, "--config", self.cfg, "--id", "casa-ronaldo-g1"],
                               capture_output=True, text=True)
        self.assertEqual(antes.returncode, 2)
        self.assertEqual(self._actualizar(self._paquete()).returncode, 0)
        sin_import = subprocess.run([sys.executable, ACT, "configurar-salud", "--codigo", self.codigo, "--config", self.cfg, "--id", "casa-ronaldo-g1"],
                                    capture_output=True, text=True)
        self.assertEqual(sin_import.returncode, 2)       # sin credencial importada no se configura nada
        self.assertEqual(self._cli_salud("importar", ent).returncode, 0)
        cfg_antes = open(self.cfg, encoding="utf-8").read()
        r = subprocess.run([sys.executable, ACT, "configurar-salud", "--codigo", self.codigo, "--config", self.cfg, "--id", "casa-ronaldo-g1"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(secreto, r.stdout + r.stderr + open(self.cfg, encoding="utf-8").read())
        cfg = json.load(open(self.cfg, encoding="utf-8"))
        self.assertEqual(cfg["targets"]["salud-propia"]["firma"], {"id": "casa-ronaldo-g1"})
        self.assertEqual(cfg["targets"]["salud"], json.loads(cfg_antes)["targets"]["salud"])     # lo existente no cambia
        self.assertEqual(cfg["node_id"], "nodo-prueba")
        repetido = subprocess.run([sys.executable, ACT, "configurar-salud", "--codigo", self.codigo, "--config", self.cfg, "--id", "casa-ronaldo-g1"],
                                  capture_output=True, text=True)
        self.assertEqual(repetido.returncode, 2)         # no sobrescribe
        p = self._arrancar()
        info = self._http("GET", "/node/v1/info")
        self.assertEqual(info["targets"]["salud-propia"]["auth"], {"scheme": "cauce.salud/2", "id": "casa-ronaldo-g1", "installed": True})
        self.assertNotIn(secreto, json.dumps(info))
        self._parar(p)

    def test_restaurar_desde_el_respaldo(self):
        inf = json.loads(self._actualizar(self._paquete()).stdout)
        r = subprocess.run([sys.executable, ACT, "restaurar", "--respaldo", inf["respaldo"], "--codigo", self.codigo],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["version"], "0.1.0")
        p = self._arrancar()
        self.assertEqual(self._http("GET", "/node/v1/info")["node_id"], "nodo-prueba")
        self._parar(p)


def _arbol(d):
    out = {}
    for raiz, dirs, fs in os.walk(d):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        for f in fs:
            p = os.path.join(raiz, f)
            out[os.path.relpath(p, d)] = hashlib.sha256(open(p, "rb").read()).hexdigest()
    return out


if __name__ == "__main__":
    unittest.main()
