"""E30 · T3/T9/T10: manifiesto único de distribución, comprobación de la combinación y tabla única de puertos.

Copias git de PRUEBA en carpetas temporales (nada se descarga). Incluye la INCOMPATIBILIDAD DELIBERADA: si Network
Engine cambia un archivo del contrato que Forms copió, o Forms queda fijado a un motor que no es este, la comprobación
falla y dice cuál."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts" / "distribucion"))
import combinacion as C  # noqa: E402
import puertos as P  # noqa: E402

GIT = ["git", "-c", "user.name=prueba", "-c", "user.email=prueba@ejemplo.invalid", "-c", "commit.gpgsign=false"]


def _git(d: Path, *a: str) -> str:
    return subprocess.run([*GIT, "-C", str(d), *a], capture_output=True, text=True, check=True).stdout.strip()


def _repo(d: Path, archivos: dict) -> str:
    d.mkdir(parents=True, exist_ok=True)
    _git(d, "init", "-q")
    for ruta, contenido in archivos.items():
        (d / ruta).parent.mkdir(parents=True, exist_ok=True)
        (d / ruta).write_text(contenido, "utf-8")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "inicial")
    return _git(d, "rev-parse", "HEAD")


def _sha(texto: str) -> str:
    return hashlib.sha256(texto.encode()).hexdigest()


CLIENTE = "class CauceSessionClient:\n    pass\n"


class Mundo:
    """Tres copias git falsas (NE, Monitor, Forms) que casan entre sí, y su manifiesto."""

    def __init__(self, base: Path):
        self.ne, self.mon, self.forms = base / "ne", base / "monitor", base / "forms"
        self.ne_base = _repo(self.ne, {"cauce/__init__.py": '__version__ = "0.9.0"\n', "cauce/client.py": CLIENTE})
        self.mon_c = _repo(self.mon, {"monitoreo/version.py": 'VERSION = "9.9.9"\n',
                                      "scripts/preparar_navegador.py": 'VERSION = "1.63.0"\n'})
        self.escribir_forms(self.ne_base, _sha(CLIENTE))
        self.m = {"esquema": C.ESQUEMA, "nombre": "prueba",
                  "network_engine": {"repo": "x/ne", "version": "0.9.0", "base": self.ne_base},
                  "monitor": {"repo": "x/m", "commit": self.mon_c, "version": "9.9.9"},
                  "forms": {"repo": "x/f", "commit": self.forms_c, "version": "0.1.0"},
                  "coordinador_nodos": {"repo": "x/ne", "commit": self.ne_base, "version": "0.9.0"},
                  "puertos": {"monitor": 1, "forms": 2, "network_engine": 3, "servidor_laboratorio": 4},
                  "chromium": {"monitor": {"playwright": "1.63.0", "revision": "1243"},
                               "forms": {"playwright": "1.65.3", "revision": "1255"}}}

    def escribir_forms(self, pin_commit: str, sha: str) -> None:
        pin = f"commit: {pin_commit}\nsha256 cauce/client.py: {sha}\n"
        if (self.forms / ".git").exists():
            (self.forms / "cauce_form_connector" / "red" / "PIN.txt").write_text(pin, "utf-8")
            _git(self.forms, "commit", "-q", "-am", "pin")
            self.forms_c = _git(self.forms, "rev-parse", "HEAD")
        else:
            self.forms_c = _repo(self.forms, {"pyproject.toml": 'version = "0.1.0"\n',
                                              "requirements.lock": "playwright==1.65.3\n",
                                              "cauce_form_connector/red/PIN.txt": pin})
        if hasattr(self, "m"):
            self.m["forms"]["commit"] = self.forms_c

    def verificar(self):
        return C.verificar(self.m, self.ne, self.mon, self.forms, self.ne)


def _fallos(inf) -> dict:
    return {n: d for e, n, d in inf.filas if e == "FALLA"}


class ManifiestoRealTest(unittest.TestCase):
    def test_el_manifiesto_del_repositorio_es_valido_y_sirve_de_versiones_del_laboratorio(self):
        m = C.leer_manifiesto()
        inf = C.Informe()
        C.validar_esquema(m, inf)
        self.assertEqual(inf.fallos, [], inf.filas)
        # mismas claves que lee lab.py (VERSIONES[nombre]["commit"|"repo"|"version"], VERSIONES["puertos"])
        for c in ("monitor", "forms"):
            self.assertTrue({"repo", "commit", "version"} <= set(m[c]))
        self.assertEqual(m["puertos"], json.loads((RAIZ / "scripts" / "laboratorio_integrado" /
                                                   "versiones.json").read_text("utf-8"))["puertos"])
        # lab.py solo acepta archivos de versiones dentro de scripts/: el manifiesto lo está
        self.assertTrue(C.MANIFIESTO.resolve().is_relative_to((RAIZ / "scripts").resolve()))

    def test_este_network_engine_contiene_la_base_del_manifiesto(self):
        if not (RAIZ / ".git").exists():
            self.skipTest("sin historia git (copia del paquete)")
        base = C.leer_manifiesto()["network_engine"]["base"]
        r = subprocess.run(["git", "-C", str(RAIZ), "merge-base", "--is-ancestor", base, "HEAD"], capture_output=True)
        if r.returncode == 128:
            self.skipTest("historia git recortada (checkout superficial): lo comprueba el flujo de la combinación")
        self.assertEqual(r.returncode, 0, f"este Network Engine no contiene {base}")

    def test_los_perfiles_del_manifiesto_casan_con_la_tabla_de_puertos(self):
        m = C.leer_manifiesto()
        par = m["perfiles"]["candidata_paralela"]
        self.assertEqual(P.INSTALACIONES["candidata E30"]["monitor"], m["puertos"]["monitor"] + par["desplazamiento"])
        self.assertEqual(P.INSTALACIONES["candidata E30"]["portal_citas"], par["puerto_citas"])
        op = m["perfiles"]["operativo"]
        self.assertEqual(P.INSTALACIONES["perfil operativo E30"]["monitor"], m["puertos"]["monitor"] + op["desplazamiento"])
        self.assertFalse(op["publicador_nodos"] or op["rotacion"] or op["laboratorio"])
        self.assertEqual(op["monitor_entorno"], "produccion")


class CombinacionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.w = Mundo(self.tmp)

    def test_combinacion_coherente_pasa(self):
        inf = self.w.verificar()
        self.assertEqual(_fallos(inf), {}, inf.filas)

    def test_incompatibilidad_deliberada_ne_cambia_un_archivo_del_contrato(self):
        """El caso que pide Diego: Network Engine cambia el cliente que Forms copió → la combinación FALLA."""
        (self.w.ne / "cauce" / "client.py").write_text(CLIENTE + "    def nuevo(self): ...\n", "utf-8")
        _git(self.w.ne, "commit", "-q", "-am", "cambio incompatible")
        f = _fallos(self.w.verificar())
        self.assertIn("contrato Forms↔NE", f)
        self.assertIn("cauce/client.py cambió", f["contrato Forms↔NE"])

    def test_forms_fijado_a_un_motor_que_no_es_este_falla(self):
        self.w.escribir_forms("f" * 40, _sha(CLIENTE))
        f = _fallos(self.w.verificar())
        self.assertIn("no está en este Network Engine", f.get("contrato Forms↔NE", ""))

    def test_monitor_en_otro_commit_o_con_cambios_falla(self):
        (self.w.mon / "monitoreo" / "version.py").write_text('VERSION = "9.9.9"\n# cambio\n', "utf-8")
        self.assertIn("cambios sin confirmar", _fallos(self.w.verificar()).get("monitor", ""))
        _git(self.w.mon, "commit", "-q", "-am", "otro")
        self.assertIn("el manifiesto fija", _fallos(self.w.verificar()).get("monitor", ""))

    def test_ne_que_no_contiene_la_base_falla(self):
        self.w.m["network_engine"]["base"] = "a" * 40
        self.assertIn("Network Engine", _fallos(self.w.verificar()))

    def test_version_y_playwright_distintos_fallan(self):
        self.w.m["monitor"]["version"] = "1.0.0"
        self.w.m["chromium"]["forms"]["playwright"] = "1.63.0"
        f = _fallos(self.w.verificar())
        self.assertIn("versión de monitor", f)
        self.assertIn("Playwright/Chromium de forms", f)
        self.assertNotIn("Playwright/Chromium de monitor", f)

    def test_monitor_con_otro_playwright_que_el_declarado_falla(self):
        self.w.m["chromium"]["monitor"]["playwright"] = "1.65.3"
        self.assertIn("Playwright/Chromium de monitor", _fallos(self.w.verificar()))

    def test_junit_con_una_omitida_no_cuenta_como_compatible(self):
        x = self.tmp / "r.xml"
        x.write_text('<testsuites><testsuite tests="2" failures="0" errors="0" skipped="1">'
                     '<testcase classname="a" name="b"/><testcase classname="a" name="c"><skipped message="sin NE"/>'
                     '</testcase></testsuite></testsuites>', "utf-8")
        t = C._junit(x)
        self.assertEqual((t["tests"], t["skipped"]), (2, 1))
        self.assertIn("sin NE", t["omitidas"][0])

    def test_solo_la_omision_de_plataforma_declarada_se_acepta_y_solo_en_su_plataforma(self):
        sig = "tests.test_red_ne_rc3.test_16_motor_lento_o_congelado_no_retiene_la_accion: SIGSTOP no existe en Windows"
        self.assertTrue(C.omision_aceptada(sig, "win32"))
        self.assertFalse(C.omision_aceptada(sig, "linux"), "en Linux esa prueba debe ejecutarse")
        self.assertFalse(C.omision_aceptada(sig.replace("SIGSTOP no existe en Windows", "sin NE"), "win32"))
        self.assertFalse(C.omision_aceptada("tests.test_red_ne_rc3.test_otra: SIGSTOP no existe en Windows", "win32"))

    def test_contratos_con_salida_relativa_encuentra_los_resultados(self):
        # En la CI se pasa «--salida resultados» (relativa) y pytest corre con cwd en cada repositorio: el XML debe
        # quedar donde se busca. Un «pytest.py» falso en cada repositorio sustituye al real (python -m busca primero en cwd).
        falso = ("import sys\nx = [a.split('=', 1)[1] for a in sys.argv if a.startswith('--junitxml=')][0]\n"
                 "open(x, 'w').write('<testsuite tests=\"1\" failures=\"0\" errors=\"0\" skipped=\"0\">"
                 "<testcase classname=\"a\" name=\"b\"/></testsuite>')\n")
        base = self.tmp / "rel"
        for n in ("ne", "monitor", "forms"):
            (base / n).mkdir(parents=True)
            (base / n / "pytest.py").write_text(falso, "utf-8")
        antes = os.getcwd()
        os.chdir(base)
        try:
            inf = C.contratos(Path("ne"), Path("monitor"), Path("forms"), sys.executable, sys.executable, Path("resultados"))
        finally:
            os.chdir(antes)
        self.assertEqual(_fallos(inf), {}, "con --salida relativa los contratos no encontraron su XML")
        self.assertTrue((base / "resultados" / "contratos_monitor.xml").exists())


class PaqueteE31Test(unittest.TestCase):
    def test_el_paquete_e30_lleva_sus_documentos_y_no_los_de_e14(self):
        sys.path.insert(0, str(RAIZ / "scripts" / "e14"))
        import crear_paquete_e14 as CP
        docs = CP.documentos("cauce.distribucion/1")
        self.assertTrue(all(d.startswith(("E30_", "E31_")) for d in docs), docs)
        self.assertTrue(set(CP.documentos(None)) == set(CP.DOCS_E14))
        faltan = [d for d in docs if not (RAIZ / "docs" / d).exists()]
        self.assertEqual(faltan, [], f"el paquete anuncia documentos que no existen: {faltan}")

    def test_el_instalador_paralelo_aparta_la_raiz_de_lo_compartido_con_e14(self):
        raw = (RAIZ / "scripts" / "e14" / "paquete" / "candidata.ps1").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "candidata.ps1 debe conservar su BOM (PowerShell 5.1 y los acentos)")
        t = raw.decode("utf-8")
        self.assertIn("CAUCE_CONECTOR_RAIZ = Join-Path (Split-Path $lab -Parent) 'sin-conector'", t)
        self.assertIn("CAUCE_CONECTOR_RAIZ=$dest\\sin-conector", t)


class PuertosTest(unittest.TestCase):
    def test_desplazamientos_declarados_iguales_que_en_el_codigo(self):
        for n in ("e11", "e12", "e13", "e14"):
            m = re.search(r'setdefault\("CAUCE_E10_DESPLAZAMIENTO", "(\d+)"\)',
                          (RAIZ / "scripts" / n / f"{n}.py").read_text("utf-8"))
            self.assertEqual(int(m.group(1)), P.DESPLAZAMIENTOS[n.upper()], n)
        m = re.search(r'CAUCE_E10_DESPLAZAMIENTO"\) or (\d+)\)', (RAIZ / "scripts" / "e10" / "e10.py").read_text("utf-8"))
        self.assertEqual(int(m.group(1)), P.DESPLAZAMIENTOS["E10"])
        base = json.loads((RAIZ / "scripts" / "laboratorio_integrado" / "versiones.json").read_text("utf-8"))["puertos"]
        self.assertEqual(P.BASE, {"monitor": base["monitor"], "forms": base["forms"],
                                  "network_engine": base["network_engine"], "portal_propio": base["servidor_laboratorio"]})
        cand = (RAIZ / "scripts" / "candidatas" / "candidatas.py").read_text("utf-8")
        self.assertIn("PUERTOS_RC2 = (8100, 8865, 8880, 8870)", cand)
        self.assertEqual(P.citas(500), 8200)                       # fórmula de e14.py (PUERTO_CITAS)
        self.assertIn("8200 + (int(os.environ.get(\"CAUCE_E10_DESPLAZAMIENTO\") or 500) - 500)",
                      (RAIZ / "scripts" / "e14" / "e14.py").read_text("utf-8"))

    def test_no_hay_coincidencias_sin_declarar(self):
        self.assertEqual(P.no_declaradas(), [])

    def test_una_coincidencia_nueva_sin_declarar_se_detecta(self):
        """Lo que ocurrió al diseñar E30: con +600 la fórmula daba 8300 al portal de citas = Monitor de E10."""
        inst = dict(P.INSTALACIONES)
        inst["candidata E30"] = P.lab(600, con_citas=True)                 # sin CAUCE_E14_PUERTO_CITAS
        nd = P.no_declaradas(inst)
        self.assertEqual([(c["puerto"], c["a"].split(":")[0], c["b"].split(":")[0]) for c in nd],
                         [(8300, "E10", "candidata E30")])

    def test_quien_ocupa_un_puerto(self):
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        self.addCleanup(s.close)
        o = P.ocupante(s.getsockname()[1])
        self.assertTrue(o["escucha"])
        if o["procesos"]:                     # si el sistema deja verlo, debe ser este mismo proceso
            self.assertIn(os.getpid(), [p["pid"] for p in o["procesos"]])
        else:
            self.assertIn("permisos", o.get("nota", ""))
        libre = socket.socket()
        libre.bind(("127.0.0.1", 0))
        p = libre.getsockname()[1]
        libre.close()
        self.assertEqual(P.ocupante(p), {"puerto": p, "escucha": False, "procesos": [], "declarado_para": []})


if __name__ == "__main__":
    unittest.main()
