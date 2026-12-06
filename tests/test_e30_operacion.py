"""E30 · T1 (publicador de nodos con autorización persistente), T7a (registro de arranques y paradas) y T2/T12 (instalador
sin falsos positivos y fuentes verificadas). Datos ficticios, procesos locales; no contacta ningún nodo ni descarga nada."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts" / "e14"))
sys.path.insert(0, str(RAIZ / "scripts" / "laboratorio_integrado"))
import operacion_e14 as OP  # noqa: E402
import lab  # noqa: E402


def _cargar_e14(lab_dir: str):
    env = {"CAUCE_E10_DESPLAZAMIENTO": "500", "CAUCE_E14_LAB": lab_dir, "CAUCE_E10_LAB": lab_dir}
    with mock.patch.dict(os.environ, env):
        os.environ.pop("CAUCE_E14_SIN_NODOS", None)
        sp = importlib.util.spec_from_file_location(f"e14_e30_{time.time_ns()}", RAIZ / "scripts" / "e14" / "e14.py")
        m = importlib.util.module_from_spec(sp)
        sys.path.insert(0, str(RAIZ / "scripts" / "e10"))
        sp.loader.exec_module(m)
        return m


def _coordinador_falso(d: Path) -> Path:
    c = d / "nodos-coordinador"
    (c / "cauce" / "remote").mkdir(parents=True)
    (c / "cauce" / "remote" / "coordinator.py").write_text("raise SystemExit('no debe importarse')\n", "utf-8")
    return c


class PublicadorAutorizacionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.ne = self.d / "datos" / "network-engine"
        self.ne.mkdir(parents=True)
        self.reg = self.d / "registros"
        self._env = mock.patch.dict(os.environ, {"CAUCE_E10_DESPLAZAMIENTO": "500", "CAUCE_E14_LAB": str(self.d),
                                                 "CAUCE_E10_LAB": str(self.d)}, clear=False)
        self._env.start()
        os.environ.pop("CAUCE_E14_SIN_NODOS", None)

    def tearDown(self):
        self._env.stop()
        self.tmp.cleanup()

    def test_apagado_por_defecto_y_ante_archivo_ilegible(self):
        a = OP.autorizacion_publicador(self.ne)
        self.assertFalse(a["activo"])
        self.assertFalse(a["efectivo"])
        (self.ne / OP.ARCHIVO_AUT).write_text("{no es json", "utf-8")
        self.assertFalse(OP.autorizacion_publicador(self.ne)["efectivo"])
        (self.ne / OP.ARCHIVO_AUT).write_text(json.dumps({"activo": True}), "utf-8")      # sin esquema: no vale
        self.assertFalse(OP.autorizacion_publicador(self.ne)["efectivo"])

    def test_activar_exige_quien_y_motivo_y_queda_anotado(self):
        with self.assertRaises(ValueError):
            OP.fijar_publicador(self.ne, True, "", "", self.reg)
        a = OP.fijar_publicador(self.ne, True, "Diego", "prueba de laboratorio", self.reg)
        self.assertTrue(a["efectivo"])
        ev = OP.eventos(self.reg)
        self.assertEqual(ev[-1]["evento"], "publicador_activado")
        OP.fijar_publicador(self.ne, False, "Diego", "fin", self.reg)
        self.assertFalse(OP.autorizacion_publicador(self.ne)["efectivo"])

    def test_apagado_forzado_gana_a_la_autorizacion(self):
        OP.fijar_publicador(self.ne, True, "Diego", "x", self.reg)
        with mock.patch.dict(os.environ, {"CAUCE_E14_SIN_NODOS": "1"}):
            a = OP.autorizacion_publicador(self.ne)
        self.assertTrue(a["activo"])
        self.assertFalse(a["efectivo"])

    def test_restaurar_un_respaldo_apaga_el_publicador(self):
        OP.fijar_publicador(self.ne, True, "Diego", "x", self.reg)
        OP.apagar_por_restauracion(self.ne, self.reg)
        self.assertFalse(OP.autorizacion_publicador(self.ne)["efectivo"])
        self.assertIn("restauración", OP.eventos(self.reg)[-1]["motivo"])

    def test_iniciar_sin_autorizacion_no_arranca_el_publicador(self):
        m = _cargar_e14(str(self.d))
        _coordinador_falso(self.d)
        with mock.patch.object(m.subprocess, "Popen") as popen:
            msg = m.iniciar_publicador_nodos()
        popen.assert_not_called()
        self.assertIn("APAGADO", msg)
        self.assertFalse((self.ne / "nodos_remotos_publicador.pid").exists())

    def test_iniciar_con_autorizacion_arranca_y_exige_la_autorizacion_al_publicador(self):
        m = _cargar_e14(str(self.d))
        _coordinador_falso(self.d)
        (self.d / "informes").mkdir()
        OP.fijar_publicador(self.ne, True, "Diego", "prueba", self.reg)
        proc = mock.Mock(pid=4242)
        proc.poll.return_value = None
        with mock.patch.object(m.subprocess, "Popen", return_value=proc) as popen, mock.patch.object(m.time, "sleep"):
            msg = m.iniciar_publicador_nodos()
        popen.assert_called_once()
        self.assertIn("--exigir-autorizacion", popen.call_args.args[0])
        self.assertIn("iniciado", msg)
        # este proceso no se queda con el registro abierto (en Windows impedía borrarlo)
        self.assertTrue(popen.call_args.kwargs["stdout"].closed)

    def test_apagado_forzado_no_arranca_aunque_este_autorizado(self):
        m = _cargar_e14(str(self.d))
        _coordinador_falso(self.d)
        OP.fijar_publicador(self.ne, True, "Diego", "x", self.reg)
        with mock.patch.dict(os.environ, {"CAUCE_E14_SIN_NODOS": "1"}), mock.patch.object(m.subprocess, "Popen") as popen:
            msg = m.iniciar_publicador_nodos()
        popen.assert_not_called()
        self.assertIn("forzado", msg)

    def test_el_publicador_sin_autorizacion_sale_sin_cargar_el_coordinador(self):
        # el coordinador «falso» lanza SystemExit al importarse: si el publicador lo cargara, la prueba fallaría
        coord = _coordinador_falso(self.d)
        r = subprocess.run([sys.executable, str(RAIZ / "scripts" / "e14" / "nodos_remotos_publicador.py"),
                            "--coordinador", str(coord), "--datos", str(self.ne), "--exigir-autorizacion"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("SIN autorización", r.stdout)
        self.assertFalse((self.ne / "nodos_remotos_publicador.pid").exists())

    def test_retirar_la_autorizacion_la_detecta_el_publicador(self):
        spec = importlib.util.spec_from_file_location("pub_e30", RAIZ / "scripts" / "e14" / "nodos_remotos_publicador.py")
        pub = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pub)
        self.assertFalse(pub.autorizado(str(self.ne)))
        OP.fijar_publicador(self.ne, True, "Diego", "x")
        self.assertTrue(pub.autorizado(str(self.ne)))
        OP.fijar_publicador(self.ne, False, "Diego", "y")
        self.assertFalse(pub.autorizado(str(self.ne)))


class RegistroParadasTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.reg = Path(self.tmp.name) / "registros"

    def tearDown(self):
        self.tmp.cleanup()

    def test_arranque_y_parada_ordenada(self):
        aid = OP.registrar_arranque(self.reg, {"monitor": 111, "forms": 222})
        OP.registrar_parada(self.reg, "detener", 0, {"monitor": True, "forms": True})
        ev = OP.eventos(self.reg)
        self.assertEqual([e["evento"] for e in ev], ["arranque", "parada_ordenada"])
        self.assertEqual(ev[1]["id_arranque"], aid)
        self.assertIsNone(OP.revisar_parada_anterior(self.reg, vivo=lambda p: False))

    def test_parada_inesperada_se_anota_una_vez_sin_inventar_la_causa(self):
        aid = OP.registrar_arranque(self.reg, {"monitor": 111})
        OP._escribir_atomico(self.reg / OP.ARCHIVO_LATIDO, {"ts": "2026-12-06T10:00:00-06:00", "epoch": time.time() - 30,
                                                            "id_arranque": aid, "vivos": {"monitor": True}})
        win = {"disponible": True, "eventos": [{"id": 41, "hora": "x", "significado": OP.EVENTOS_WINDOWS[41]}]}
        self.assertIsNone(OP.revisar_parada_anterior(self.reg, vivo=lambda p: True))       # sigue vivo
        f = OP.revisar_parada_anterior(self.reg, vivo=lambda p: False, leer_eventos_windows=lambda a, b: win)
        self.assertEqual(f["evento"], "parada_inesperada")
        self.assertEqual(f["causa"], "no demostrada")
        self.assertEqual(f["ultimo_latido"], "2026-12-06T10:00:00-06:00")
        self.assertEqual(f["eventos_windows_en_el_intervalo"], win)
        self.assertIsNone(OP.revisar_parada_anterior(self.reg, vivo=lambda p: False))      # una sola vez

    def test_el_arranque_siguiente_anota_la_recuperacion(self):
        OP.registrar_arranque(self.reg, {"monitor": 999999})
        with mock.patch.object(OP, "pid_vivo", return_value=False), \
                mock.patch.object(OP, "eventos_windows", return_value={"disponible": False, "eventos": []}):
            OP.registrar_arranque(self.reg, {"monitor": 1})
        evs = [e["evento"] for e in OP.eventos(self.reg)]
        self.assertEqual(evs, ["arranque", "parada_inesperada", "recuperacion", "arranque"])

    def test_parada_sin_arranque_abierto_no_se_atribuye_a_otro(self):
        OP.registrar_arranque(self.reg, {"m": 1})
        OP.registrar_parada(self.reg, "detener", 0, {})
        f = OP.registrar_parada(self.reg, "detener", 1, {})
        self.assertIsNone(f["id_arranque"])

    def test_linea_cortada_por_un_apagado_no_rompe_el_registro(self):
        OP.registrar_arranque(self.reg, {"m": 1})
        with open(self.reg / OP.ARCHIVO_PARADAS, "a", encoding="utf-8") as fh:
            fh.write('{"evento": "parada_ord')
        self.assertEqual(OP.eventos(self.reg)[-1]["evento"], "linea_ilegible")

    def test_vigia_anota_la_muerte_de_un_proceso_y_su_codigo_cuando_se_puede(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5); raise SystemExit(7)"])
        # en la instalación real el vigía no es el padre y el proceso muerto lo recoge el sistema; aquí lo recoge un hilo
        import threading
        threading.Thread(target=p.wait, daemon=True).start()
        self.reg.mkdir(parents=True)
        OP.vigia(self.reg, "A1", {"forms": p.pid}, latido_s=0.5, max_vueltas=20)
        p.wait()
        t = [e for e in OP.eventos(self.reg) if e["evento"] == "proceso_terminado"]
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0]["proceso"], "forms")
        if os.name == "nt":
            self.assertEqual(t[0]["codigo_salida"], 7)
        else:      # no es su padre: no hay código y se dice
            self.assertIsNone(t[0]["codigo_salida"])
            self.assertIn("no disponible", t[0]["nota"])
        lat = json.loads((self.reg / OP.ARCHIVO_LATIDO).read_text("utf-8"))
        self.assertEqual(lat["vivos"], {"forms": False})

    def test_muerte_durante_detener_se_marca_como_parte_de_la_parada(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.reg.mkdir(parents=True)
        OP.marcar_deteniendo(self.reg, "detener")
        OP.vigia(self.reg, "A2", {"forms": p.pid}, latido_s=0.1, max_vueltas=2)
        t = [e for e in OP.eventos(self.reg) if e["evento"] == "proceso_terminado"]
        self.assertTrue(t[0]["durante_parada_ordenada"])

    def test_eventos_de_windows_se_leen_del_xml_sin_deducir_nada(self):
        ahora = time.time()
        hora = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ahora - 100))
        xml = (f"<Event xmlns='x'><System><Provider Name='Microsoft-Windows-Kernel-Power'/><EventID>41</EventID>"
               f"<TimeCreated SystemTime='{hora}.1234567Z'/></System></Event>"
               f"<Event xmlns='x'><System><Provider Name='EventLog'/><EventID>6006</EventID>"
               f"<TimeCreated SystemTime='2001-01-01T00:00:00.0Z'/></System></Event>")
        ev = OP._parsear_eventos(xml, ahora - 200, ahora)
        self.assertEqual([e["id"] for e in ev], [41])            # el de 2001 queda fuera del intervalo
        self.assertEqual(ev[0]["proveedor"], "Microsoft-Windows-Kernel-Power")
        if os.name != "nt":
            self.assertFalse(OP.eventos_windows(ahora - 60, ahora)["disponible"])


class InstaladorSinFalsosPositivosTest(unittest.TestCase):
    """T2: si Chromium de Forms se pide y no se instala o NO ARRANCA, la instalación falla y se restaura la anterior."""

    def _lab(self, d):
        lb = lab.Lab(Path(d) / "l")
        lb.d.mkdir(parents=True)
        return lb

    def test_descarga_fallida_lanza_error(self):
        with tempfile.TemporaryDirectory() as d:
            lb = self._lab(d)
            with mock.patch.dict(os.environ, {}, clear=False), \
                    mock.patch.object(lab.subprocess, "run", return_value=mock.Mock(returncode=1)):
                os.environ.pop("CAUCE_LAB_BROWSER_PATH", None)
                with self.assertRaises(lab.NavegadorNoFunciona):
                    lb._navegador_forms()

    def test_chromium_presente_pero_que_no_arranca_lanza_error(self):
        with tempfile.TemporaryDirectory() as d:
            lb = self._lab(d)
            with mock.patch.dict(os.environ, {}, clear=False), \
                    mock.patch.object(lab.subprocess, "run", return_value=mock.Mock(returncode=0)), \
                    mock.patch.object(lab, "verificar_chromium", return_value={"ok": False, "error": "libnss3.so falta"}):
                os.environ.pop("CAUCE_LAB_BROWSER_PATH", None)
                with self.assertRaises(lab.NavegadorNoFunciona) as cm:
                    lb._navegador_forms()
            self.assertIn("no arranca", str(cm.exception))

    def test_verificar_chromium_detecta_un_python_sin_playwright(self):
        v = lab.verificar_chromium(sys.executable, {**os.environ, "PYTHONPATH": ""}, limite_s=60)
        try:
            import playwright  # noqa: F401
            tiene = True
        except ImportError:
            tiene = False
        if not tiene:
            self.assertFalse(v["ok"])
            self.assertIn("playwright", v["error"].lower())

    def test_fallo_del_navegador_restaura_la_instalacion_anterior(self):
        with tempfile.TemporaryDirectory() as d:
            lb = self._lab(d)
            for x in (lb.ne, lb.monitor, lb.forms):
                x.mkdir(parents=True)
                (x / "marca_anterior").write_text("vieja", "utf-8")
            lb.estado = {"instalado": "2026-12-01T00:00:00", "monitor_admin": "x"}
            lb.guardar()

            def falla(*a, **k):
                raise lab.NavegadorNoFunciona("Forms quedó sin navegador: prueba")
            with mock.patch.object(lb, "_instalar", side_effect=falla):
                with self.assertRaises(lab.NavegadorNoFunciona):
                    lb.instalar(False, False, True, {})
            for x in (lb.ne, lb.monitor, lb.forms):
                self.assertEqual((x / "marca_anterior").read_text("utf-8"), "vieja")
            self.assertFalse((lb.d / ".anterior").exists())


class FuentesVerificadasTest(unittest.TestCase):
    """T12: una fuente local en otro commit, con cambios sin confirmar o incompleta NO se instala."""

    def _repo(self, d: Path, archivos: dict) -> str:
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        for k, v in archivos.items():
            (d / k).parent.mkdir(parents=True, exist_ok=True)
            (d / k).write_text(v, "utf-8")
        subprocess.run(["git", "-C", str(d), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"], check=True)
        return subprocess.run(["git", "-C", str(d), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    def test_otro_commit_sucia_e_incompleta_se_rechazan(self):
        completos = {f: "x" for f in lab.ESENCIALES["forms"]}
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "src"
            head = self._repo(src, completos)
            lb = lab.Lab(Path(d) / "l")
            lb.d.mkdir()
            with mock.patch.dict(lab.VERSIONES, {"forms": {**lab.VERSIONES["forms"], "commit": "0" * 40}}):
                with self.assertRaises(lab.FuenteIncompatible):
                    lb._descargar("forms", lb.forms, str(src))
            with mock.patch.dict(lab.VERSIONES, {"forms": {**lab.VERSIONES["forms"], "commit": head}}):
                self.assertEqual(lb._descargar("forms", lb.forms, str(src)), head)          # correcta: se acepta
                (src / "requirements.txt").write_text("cambiado", "utf-8")
                with self.assertRaises(lab.FuenteIncompatible):
                    lb._descargar("forms", lb.forms, str(src))
            src2 = Path(d) / "src2"
            head2 = self._repo(src2, {"requirements.txt": "x"})
            with mock.patch.dict(lab.VERSIONES, {"forms": {**lab.VERSIONES["forms"], "commit": head2}}):
                with self.assertRaises(lab.FuenteIncompatible) as cm:
                    lb._descargar("forms", lb.forms, str(src2))
            self.assertIn("incompleto", str(cm.exception))



class ArranqueAlIniciarSesionTest(unittest.TestCase):
    """E30 · T7b: apagado por defecto; sin --crear-tarea-real no se toca el Programador de tareas."""

    def test_orden_es_de_la_cuenta_actual_sin_privilegios_ni_contrasena(self):
        o = OP.orden_tarea_inicio("activar", r"C:\Py\python.exe", r"C:\ne\scripts\e14\e14.py")
        self.assertEqual(o[:2], ["schtasks", "/Create"])
        self.assertIn("ONLOGON", o)
        self.assertEqual(o[o.index("/RL") + 1], "LIMITED")
        for prohibido in ("/RU", "/RP", "SYSTEM", "HIGHEST"):
            self.assertNotIn(prohibido, o)
        self.assertTrue(o[-1].endswith("iniciar --no-abrir"))

    def test_sin_permiso_expreso_no_se_ejecuta_nada(self):
        llamadas = []
        with mock.patch.object(OP.sys, "platform", "win32"):
            for acc in ("activar", "desactivar"):
                r = OP.arranque_al_iniciar_sesion(acc, "py", "e14.py", ["arranque", acc], ejecutar=llamadas.append)
                self.assertFalse(r["ejecutada"])
                self.assertIn("simulación", r["motivo"])
        self.assertEqual(llamadas, [])

    def test_con_permiso_expreso_ejecuta_la_orden_exacta_y_estado_solo_consulta(self):
        llamadas = []

        def ejecutar(o):
            llamadas.append(o)
            return mock.Mock(returncode=0, stdout="ok", stderr="")
        with mock.patch.object(OP.sys, "platform", "win32"):
            r = OP.arranque_al_iniciar_sesion("activar", "py", "e14.py", ["arranque", "activar", OP.PERMISO_TAREA_REAL],
                                              ejecutar=ejecutar)
            e = OP.arranque_al_iniciar_sesion("estado", "py", "e14.py", ["arranque"], ejecutar=ejecutar)
        self.assertTrue(r["ejecutada"] and r["codigo"] == 0)
        self.assertEqual(llamadas[0], OP.orden_tarea_inicio("activar", "py", "e14.py"))
        self.assertEqual(llamadas[1][:2], ["schtasks", "/Query"])
        self.assertTrue(e["existe"])

    def test_fuera_de_windows_no_hace_nada(self):
        with mock.patch.object(OP.sys, "platform", "linux"):
            r = OP.arranque_al_iniciar_sesion("activar", "py", "e14.py", [OP.PERMISO_TAREA_REAL],
                                              ejecutar=lambda o: self.fail("no debe ejecutarse"))
        self.assertFalse(r["ejecutada"])

class DesinstalarNoTocaLoDeE14Test(unittest.TestCase):
    """E31: desinstalar una instalación PARALELA (sin aislar) no puede borrar nada de la E14 del equipo
    (C:\\CauceConector\\forms-e14, ms-playwright-e14, config-e14 y el acceso «Cauce E14.lnk»)."""

    def _escenario(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        lab_dir = d / "candidata" / "cauce-lab-e14"
        (lab_dir / "datos").mkdir(parents=True)
        (lab_dir / "network-engine").mkdir()
        raiz = d / "CauceConector"
        for n in ("forms-e14", "ms-playwright-e14", "config-e14", "forms-e14.anterior", "trabajo/e14"):
            (raiz / n).mkdir(parents=True)
            (raiz / n / "dato.txt").write_text("de E14", "utf-8")
        home = d / "home"
        (home / "Desktop").mkdir(parents=True)
        (home / "Desktop" / "Cauce E14.lnk").write_text("acceso de E14", "utf-8")
        return d, lab_dir, raiz, home

    def _desinstalar(self, d, lab_dir, raiz, home, sin_aislar, borrar_datos=False):
        env = {"CAUCE_E10_DESPLAZAMIENTO": "600", "CAUCE_E14_LAB": str(lab_dir), "CAUCE_E10_LAB": str(lab_dir),
               "CAUCE_E10_RESPALDOS": str(d / "resp"), "CAUCE_CONECTOR_RAIZ": str(raiz), "USERPROFILE": str(home),
               "HOME": str(home), "CAUCE_E14_SIN_AISLAR": "1" if sin_aislar else "0"}
        with mock.patch.dict(os.environ, env):
            m = _cargar_e14(str(lab_dir))
            m._home = home
            with mock.patch.object(m, "e14_en_marcha", return_value=False), \
                    mock.patch.object(m, "respaldar", return_value="resp.zip"), \
                    mock.patch("builtins.input", return_value="BORRAR DATOS E14"):
                return m.desinstalar(borrar_datos)

    def test_una_instalacion_paralela_no_borra_nada_de_e14(self):
        d, lab_dir, raiz, home = self._escenario()
        self.assertEqual(self._desinstalar(d, lab_dir, raiz, home, sin_aislar=True, borrar_datos=True), 0)
        for n in ("forms-e14", "ms-playwright-e14", "config-e14", "forms-e14.anterior", "trabajo/e14"):
            self.assertTrue((raiz / n / "dato.txt").exists(), f"se borró {n} de E14")
        self.assertTrue((home / "Desktop" / "Cauce E14.lnk").exists(), "se borró el acceso de E14")
        self.assertFalse((lab_dir / "network-engine").exists(), "sí debía quitar sus propios programas")

    def test_la_instalacion_aislada_sigue_quitando_lo_suyo(self):
        d, lab_dir, raiz, home = self._escenario()
        with mock.patch.dict(os.environ, {"CAUCE_E10_DESPLAZAMIENTO": "600", "CAUCE_E14_LAB": str(lab_dir),
                                          "CAUCE_E10_LAB": str(lab_dir), "CAUCE_E10_RESPALDOS": str(d / "resp"),
                                          "CAUCE_CONECTOR_RAIZ": str(raiz), "USERPROFILE": str(home)}):
            m = _cargar_e14(str(lab_dir))
            m._home = home
            with mock.patch.object(m, "modo_aislado", return_value=True), \
                    mock.patch.object(m, "e14_en_marcha", return_value=False), \
                    mock.patch.object(m, "respaldar", return_value="resp.zip"):
                self.assertEqual(m.desinstalar(False), 0)
        self.assertFalse((raiz / "forms-e14").exists())
        self.assertFalse((home / "Desktop" / "Cauce E14.lnk").exists())

    def test_una_instalacion_paralela_no_pisa_el_acceso_directo_de_e14(self):
        d, lab_dir, raiz, home = self._escenario()
        with mock.patch.dict(os.environ, {"CAUCE_E10_DESPLAZAMIENTO": "600", "CAUCE_E14_LAB": str(lab_dir),
                                          "CAUCE_E10_LAB": str(lab_dir), "CAUCE_E14_SIN_AISLAR": "1",
                                          "USERPROFILE": str(home)}):
            m = _cargar_e14(str(lab_dir))
            m._home = home
            with mock.patch.object(m.os, "name", "nt"), mock.patch.object(m.subprocess, "run") as run:
                self.assertEqual(m.acceso_directo(), 0)
            run.assert_not_called()
        self.assertEqual((home / "Desktop" / "Cauce E14.lnk").read_text("utf-8"), "acceso de E14")


class EntornoLimpioTest(unittest.TestCase):
    def test_solo_el_umbral_de_antiguedad_se_hereda(self):
        with mock.patch.dict(os.environ, {"MONITOREO_INCIERTA_ANTIGUA_H": "1", "MONITOREO_ADMIN_PASSWORD": "x",
                                          "CAUCE_E14_LAB": "y", "PLAYWRIGHT_BROWSERS_PATH": "z", "OTRA": "ok"}):
            env = lab.entorno_limpio({"MONITOREO_PUERTO": "8700"})
        self.assertEqual(env.get("MONITOREO_INCIERTA_ANTIGUA_H"), "1")
        self.assertEqual(env.get("MONITOREO_PUERTO"), "8700")
        for k in ("MONITOREO_ADMIN_PASSWORD", "CAUCE_E14_LAB", "PLAYWRIGHT_BROWSERS_PATH"):
            self.assertNotIn(k, env, k)
        self.assertEqual(env.get("OTRA"), "ok")

