"""E31.3 · Ninguna de las cinco rutas que terminan procesos puede terminar un proceso AJENO.

Defecto (revisión E31.3): `detener` terminaba el PID de un archivo con `taskkill /PID /T /F`, cuatro rutas sin comprobar
identidad. Si Windows reutiliza el número, se terminaba otro programa. Aquí cada ruta recibe un archivo de PID que apunta a
un proceso SEÑUELO ajeno: debe quedar vivo; y con identidad registrada, la ruta legítima sí lo termina."""
from __future__ import annotations

import importlib.util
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
import identidad_proceso as IP  # noqa: E402
import lab as L  # noqa: E402
import operacion_e14 as OP  # noqa: E402

DORMIR = "import time; time.sleep(300)"
PADRE_CON_HIJO = ("import subprocess, sys, time; "
                  "h = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)']); "
                  "print(h.pid, flush=True); time.sleep(300)")


def vivo(p: subprocess.Popen) -> bool:
    return p.poll() is None


def pid_existe(pid: int) -> bool:
    return IP.identidad(pid, con_cmd=False) is not None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self._procs: list[subprocess.Popen] = []

    def tearDown(self):
        for p in self._procs:
            try:
                p.kill()
                p.wait(timeout=10)
            except (OSError, subprocess.SubprocessError):
                pass
        self.tmp.cleanup()

    def senuelo(self, codigo: str = DORMIR, *extra: str) -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-c", codigo, *extra], stdout=subprocess.PIPE if codigo != DORMIR else None)
        self._procs.append(p)
        time.sleep(0.4)
        return p


class MecanismoComunTest(Base):
    def test_sin_registro_un_proceso_ajeno_no_se_termina(self):
        p = self.senuelo()
        f = self.d / "x.pid"
        f.write_text(str(p.pid))
        r = IP.terminar(p.pid, archivo_pid=f, raices=(self.d,), marcas=("portal_e10",))
        self.assertFalse(r["terminado"], r)
        self.assertTrue(vivo(p))

    def test_con_identidad_correcta_si_se_termina(self):
        p = self.senuelo()
        f = self.d / "x.pid"
        f.write_text(str(p.pid))
        self.assertTrue(IP.registrar(f, p.pid))
        r = IP.terminar(p.pid, archivo_pid=f)
        self.assertTrue(r["terminado"], r)
        p.wait(timeout=15)
        self.assertFalse(vivo(p))

    def test_pid_reutilizado_hora_de_creacion_distinta(self):
        p = self.senuelo()
        f = self.d / "x.pid"
        f.write_text(str(p.pid))
        IP.registrar(f, p.pid)
        reg = IP.leer_registro(f)
        reg["creacion"] -= 3600                      # el proceso registrado era OTRO, nacido una hora antes
        r = IP.terminar(p.pid, registro=reg)
        self.assertFalse(r["terminado"])
        self.assertIn("PID reutilizado", r["motivo"])
        self.assertTrue(r["ausente"])                # el original ya no existe: se limpia el archivo, no se toca el ajeno
        self.assertTrue(vivo(p))

    def test_ejecutable_u_ordenes_distintos_no_se_terminan(self):
        p = self.senuelo()
        base = IP.identidad(p.pid)
        for campo, valor in (("exe", base["exe"] + ".otro"), ("cmd", (base["cmd"] or "") + " --otra")):
            reg = dict(base, **{campo: valor})
            self.assertFalse(IP.terminar(p.pid, registro=reg)["terminado"], campo)
            self.assertTrue(vivo(p), campo)

    def test_registro_de_otro_pid_o_pid_propio_o_ilegible(self):
        p = self.senuelo()
        reg = dict(IP.identidad(p.pid), pid=p.pid + 1)
        self.assertFalse(IP.terminar(p.pid, registro=reg)["terminado"])
        self.assertFalse(IP.terminar(os.getpid(), registro=IP.identidad(os.getpid()))["terminado"])
        self.assertFalse(IP.terminar("no-es-un-pid")["terminado"])
        self.assertFalse(IP.terminar(-5)["terminado"])
        self.assertTrue(vivo(p))

    def test_sin_registro_pero_con_marca_y_carpeta_y_anterior_al_archivo_si_se_termina(self):
        marca = "marca_e31_3_" + str(time.time_ns())
        p = self.senuelo(DORMIR + f"  # {marca} {self.d}")
        f = self.d / "x.pid"
        f.write_text(str(p.pid))
        r = IP.terminar(p.pid, archivo_pid=f, raices=(self.d,), marcas=(marca,))
        self.assertTrue(r["terminado"], r)

    def test_sin_registro_un_proceso_nacido_despues_del_archivo_no_se_termina(self):
        marca = "marca_e31_3_" + str(time.time_ns())
        p = self.senuelo(DORMIR + f"  # {marca} {self.d}")
        f = self.d / "x.pid"
        f.write_text(str(p.pid))
        viejo = time.time() - 3600
        os.utime(f, (viejo, viejo))                  # el archivo es de hace una hora; el proceso nació hoy: PID reutilizado
        r = IP.terminar(p.pid, archivo_pid=f, raices=(self.d,), marcas=(marca,))
        self.assertFalse(r["terminado"], r)
        self.assertTrue(vivo(p))

    def test_sin_registro_de_otra_carpeta_o_sin_marca_no_se_termina(self):
        marca = "marca_e31_3_" + str(time.time_ns())
        p = self.senuelo(DORMIR + f"  # {marca}")
        f = self.d / "x.pid"
        f.write_text(str(p.pid))
        self.assertFalse(IP.terminar(p.pid, archivo_pid=f, raices=(self.d / "otra",), marcas=(marca,))["terminado"])
        self.assertFalse(IP.terminar(p.pid, archivo_pid=f, raices=(), marcas=("no_esta",))["terminado"])
        self.assertTrue(vivo(p))

    def test_cambio_de_identidad_entre_comprobar_y_terminar_no_termina(self):
        p = self.senuelo()
        f = self.d / "x.pid"
        f.write_text(str(p.pid))
        IP.registrar(f, p.pid)
        real = IP._creacion_h if IP.WINDOWS else IP._creacion_proc
        n = {"v": 0}

        def cambiante(arg):
            n["v"] += 1
            return real(arg) + (7200 if n["v"] >= 1 else 0)     # la segunda lectura (al fijar el proceso) ya es otra

        nombre = "_creacion_h" if IP.WINDOWS else "_creacion_proc"
        with mock.patch.object(IP, nombre, side_effect=cambiante):
            r = IP.terminar(p.pid, archivo_pid=f)
        self.assertFalse(r["terminado"], r)
        self.assertTrue(vivo(p))

    def test_arbol_los_hijos_verificados_tambien_terminan(self):
        padre = self.senuelo(PADRE_CON_HIJO)
        hijo = int(padre.stdout.readline().decode().strip())
        f = self.d / "x.pid"
        f.write_text(str(padre.pid))
        IP.registrar(f, padre.pid)
        self.assertTrue(pid_existe(hijo))
        r = IP.terminar(padre.pid, archivo_pid=f)
        self.assertTrue(r["terminado"], r)
        padre.wait(timeout=15)
        t0 = time.time()
        while pid_existe(hijo) and time.time() - t0 < 10:
            time.sleep(0.2)
        self.assertFalse(pid_existe(hijo), "el hijo debía terminar con su padre verificado")


def _cargar_e14(lab_dir: str):
    env = {"CAUCE_E10_DESPLAZAMIENTO": "500", "CAUCE_E14_LAB": lab_dir, "CAUCE_E10_LAB": lab_dir}
    with mock.patch.dict(os.environ, env):
        sp = importlib.util.spec_from_file_location(f"e14_e31_3_{time.time_ns()}", RAIZ / "scripts" / "e14" / "e14.py")
        m = importlib.util.module_from_spec(sp)
        sys.path.insert(0, str(RAIZ / "scripts" / "e10"))
        sp.loader.exec_module(m)
        return m


class CincoRutasTest(Base):
    """Cada ruta: (1) con un señuelo AJENO sin identidad, no lo toca; (2) con su identidad registrada, sí lo termina."""

    def setUp(self):
        super().setUp()
        self._env = mock.patch.dict(os.environ, {"CAUCE_E10_DESPLAZAMIENTO": "500", "CAUCE_E14_LAB": str(self.d),
                                                 "CAUCE_E10_LAB": str(self.d)})
        self._env.start()
        self.e14 = _cargar_e14(str(self.d))

    def tearDown(self):
        self._env.stop()
        super().tearDown()

    def _ruta(self, nombre: str):
        """(archivo_pid, función que detiene) de cada ruta."""
        e14 = self.e14
        if nombre == "portal_propio":
            return e14.T._pid_portal(), e14.T.detener_portal
        if nombre == "portal_citas":
            return self.d / "portal_citas.pid", e14.detener_portal_citas
        if nombre == "publicador":
            ne = e14._datos_ne()
            ne.mkdir(parents=True, exist_ok=True)
            return ne / "nodos_remotos_publicador.pid", e14.detener_publicador_nodos
        if nombre == "vigia":
            reg = self.d / "registros"
            reg.mkdir(parents=True, exist_ok=True)
            return reg / "vigia.pid", lambda: OP.detener_vigia(reg)
        raise AssertionError(nombre)

    def _comprobar(self, nombre: str):
        # (1) ajeno
        ajeno = self.senuelo()
        f, detener = self._ruta(nombre)
        f.write_text(str(ajeno.pid))
        detener()
        self.assertTrue(vivo(ajeno), f"{nombre}: terminó un proceso AJENO")
        # (2) propio, con identidad registrada al nacer
        propio = self.senuelo()
        f.write_text(str(propio.pid))
        self.assertTrue(IP.registrar(f, propio.pid))
        detener()
        propio.wait(timeout=20)
        self.assertFalse(vivo(propio), f"{nombre}: no terminó su propio proceso con identidad registrada")
        self.assertTrue(vivo(ajeno), f"{nombre}: terminó el ajeno al terminar el propio")

    def test_portal_propio(self):
        self._comprobar("portal_propio")

    def test_portal_de_citas(self):
        self._comprobar("portal_citas")

    def test_publicador_de_nodos(self):
        self._comprobar("publicador")

    def test_vigia(self):
        self._comprobar("vigia")

    def test_motores_de_lab_detener(self):
        ajeno = self.senuelo()
        lab_obj = object.__new__(L.Lab)
        lab_obj.d = self.d
        lab_obj.estado = {"pids": {"monitor": ajeno.pid}}
        lab_obj.p = {"monitor": 1, "forms": 1, "network_engine": 1}
        lab_obj.guardar = lambda: None
        lab_obj.puesto_aislado = lambda: False
        hechos = lab_obj.detener(forzar=True)
        self.assertTrue(vivo(ajeno), "lab.detener terminó un proceso AJENO")
        self.assertTrue(str(hechos["monitor"]).startswith("NO se terminó"), hechos)
        self.assertIn("monitor", lab_obj.estado["pids"], "ante la duda se conserva el PID para que lo decida una persona")
        # propio con identidad registrada
        propio = self.senuelo()
        lab_obj.estado = {"pids": {"monitor": propio.pid}, "identidades": {"monitor": IP.identidad(propio.pid)}}
        with mock.patch.object(L, "puerto_libre", return_value=True):
            hechos = lab_obj.detener(forzar=True)
        propio.wait(timeout=20)
        self.assertFalse(vivo(propio))
        self.assertEqual(hechos["monitor"], "detenido")
        self.assertTrue(vivo(ajeno))


class RegistroIlegibleTest(CincoRutasTest):
    """E31.4 (señuelos sobre la candidata instalada): un registro .id PRESENTE pero ilegible o mal formado se trataba como
    «sin registro», y un impostor con la marca y la carpeta de la instalación, anterior al archivo de PID, se terminaba.
    Un registro ilegible es una duda: no se toca nada. Un registro válido escrito con BOM se sigue leyendo."""

    MARCAS = {"portal_propio": "portal_e10", "portal_citas": "portal_reservas",
              "publicador": "nodos_remotos_publicador", "vigia": "operacion_e14"}

    def _comprobar(self, nombre: str):
        impostor = self.senuelo(DORMIR + f"  # {self.MARCAS[nombre]} {self.d}")
        f, detener = self._ruta(nombre)
        f.write_text(str(impostor.pid))
        for contenido in (b"\xef\xbb\xbf{no es json", b"{}", b'{"pid": 0, "creacion": "ayer"}', b"\x00\x01"):
            IP._archivo_id(f).write_bytes(contenido)
            r = IP.terminar(impostor.pid, archivo_pid=f, raices=(self.d,), marcas=(self.MARCAS[nombre],))
            self.assertFalse(r["terminado"], (nombre, contenido, r))
            detener()
            self.assertTrue(vivo(impostor), f"{nombre}: terminó un impostor con registro ilegible {contenido!r}")
            f.write_text(str(impostor.pid))           # la ruta puede haber conservado o limpiado sus archivos
        # registro válido con BOM y de OTRO proceso (hora de creación distinta): se lee y se rechaza por PID reutilizado
        reg = dict(IP.identidad(impostor.pid), creacion=IP.identidad(impostor.pid)["creacion"] - 3600)
        IP._archivo_id(f).write_bytes(b"\xef\xbb\xbf" + __import__("json").dumps(reg).encode("utf-8"))
        self.assertIn("PID reutilizado", IP.terminar(impostor.pid, archivo_pid=f)["motivo"])
        detener()
        self.assertTrue(vivo(impostor), f"{nombre}: terminó un impostor con registro de otro proceso")
        # registro válido con BOM del propio proceso: se termina
        f.write_text(str(impostor.pid))
        IP._archivo_id(f).write_bytes(b"\xef\xbb\xbf" + __import__("json").dumps(IP.identidad(impostor.pid)).encode("utf-8"))
        detener()
        impostor.wait(timeout=20)
        self.assertFalse(vivo(impostor), f"{nombre}: no terminó su proceso con un registro válido escrito con BOM")

    def test_motores_de_lab_detener(self):
        impostor = self.senuelo(DORMIR + f"  # monitoreo {self.d}")
        lab_obj = object.__new__(L.Lab)
        lab_obj.d = self.d
        lab_obj.p = {"monitor": 1, "forms": 1, "network_engine": 1}
        lab_obj.guardar = lambda: None
        lab_obj.puesto_aislado = lambda: False
        (self.d / "estado.json").write_text("{}")      # referencia posterior al impostor
        for malo in ({}, {"pid": impostor.pid}, "texto", {"pid": impostor.pid, "creacion": "ayer"}):
            lab_obj.estado = {"pids": {"monitor": impostor.pid}, "identidades": {"monitor": malo}}
            hechos = lab_obj.detener(forzar=True)
            self.assertTrue(vivo(impostor), f"lab.detener terminó un impostor con identidad mal formada {malo!r}")
            self.assertTrue(str(hechos["monitor"]).startswith("NO se terminó"), hechos)


if __name__ == "__main__":
    unittest.main()
