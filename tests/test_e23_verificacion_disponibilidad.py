"""E23 · Herramientas de la MSI: coherencia entre la disponibilidad publicada, su registro y lo que muestran Conexiones y
Jornada, y la sonda de interrupciones coordinadas (observada / no observada / sin sonda).

Recorre con el publicador real (coordinador de mentira, reloj falso) los ocho casos de la clasificación: fallo puntual,
degradada, desconexión confirmada, recuperación sin confirmar, recuperación confirmada, rechazo de autenticación,
restricción del servicio y medición antigua o caducada.
"""
import http.server
import json
import os
import shutil
import sys
import threading
import time
import unittest
from datetime import datetime

import helpers  # noqa: F401  (ajusta sys.path)
from cauce import nodos_remotos as NR
from test_e20_nodos_remotos import NP, TOKEN, _caida, _orden, _pub, _vuelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "e14"))
import verificar_disponibilidad_nodos as V  # noqa: E402


class CoherenciaTest(unittest.TestCase):
    def setUp(self):
        self.pub, self.co, self.clk, self.d = _pub()
        self.addCleanup(shutil.rmtree, self.d, True)
        _orden(self.d, "register", "casa2", url="http://100.100.2.3:8790", token=TOKEN, name="Casa")
        self.pub.tick()
        self.vistos = []

    def disp(self):
        n = NR.view(self.d, self.clk())["nodes"][0]
        j = NR.status_view(self.d, self.clk())["nodes"][0]
        self.assertEqual(n["availability"]["display"], j["availability"]["display"])   # Conexiones = Jornada
        self.vistos.append(n["availability"]["display"])
        return n["availability"]["display"]

    def paso(self, s=None):
        self.clk.t += s if s is not None else (NP.RECHECK_S if self.pub.needs_confirmation() else NP.CHECK_S)
        self.pub.tick()

    def recorrido_completo(self):
        """Los ocho casos, en el orden en que pueden ocurrir en una jornada."""
        self.assertEqual(self.disp(), "disponible")
        _caida(self.pub, self.co, self.clk, fallos=1)                         # 1 fallo puntual
        self.assertEqual(self.disp(), "degradado")
        self.co.online["casa2"] = True
        self.paso()
        self.assertEqual(self.disp(), "disponible")                           # un fallo aislado en la ventana no basta
        _caida(self.pub, self.co, self.clk, fallos=1)                         # 2 degradada: 2 fallos en la ventana
        self.co.online["casa2"] = True
        self.paso()
        self.assertEqual(self.disp(), "degradado")
        _caida(self.pub, self.co, self.clk)                                   # 3 desconexión confirmada
        self.assertEqual(self.disp(), "desconectado")
        self.co.online["casa2"] = True
        self.paso(NP.CHECK_S)                                                 # 4 recuperación sin confirmar
        self.assertEqual(self.disp(), "recuperando")
        self.paso()                                                           # 5 recuperación confirmada
        self.assertEqual(self.disp(), "recuperado")
        orig = self.co.check                                                  # 6 rechazo de autenticación
        self.co.check = lambda nid: dict(orig(nid), state="unauthorized", detail="unauthorized: credencial no válida")
        self.paso()
        self.assertEqual(self.disp(), "rechazado")
        self.co.check = orig
        self.paso()
        self.co.outcome["casa2"] = "blocked_by_target"                        # 7 restricción del servicio
        _orden(self.d, "queries", "casa2", queries="start", interval_s=60)
        self.paso(1)
        return NR.view(self.d, self.clk())["nodes"][0]

    def test_los_ocho_casos_cuadran_entre_registro_publicado_conexiones_y_jornada(self):
        n = self.recorrido_completo()
        self.assertTrue(n["queries"]["paused_by_restriction"])
        self.assertNotEqual(n["availability"]["display"], "desconectado")     # la restricción no toca la disponibilidad
        self.assertEqual({r[0] for r in self.co.runs}, {"casa2"})             # ni lleva a otro nodo
        r = V.coherencia(self.d, now=self.clk())
        self.assertTrue(r["ok"], r["hallazgos"])
        c = r["nodos"]["casa2"]
        self.assertEqual(c["fallos_individuales"], 1 + 1 + NP.OFFLINE_AFTER)  # ninguno se resume
        self.assertEqual((c["fallos_puntuales"], c["desconexiones"], c["recuperaciones"], c["rechazos"]), (3, 1, 1, 1))
        self.assertEqual(c["muestra_conexiones"], c["publicado"])
        self.assertEqual(c["muestra_jornada"], c["publicado"])
        self.assertTrue(c["pausa_por_restriccion"])
        self.assertFalse(c["consultas_activas"])
        for st in ("degradado", "desconectado", "recuperando", "recuperado", "rechazado"):
            self.assertIn(st, self.vistos)

    def test_8_medicion_antigua_o_caducada(self):
        """La medición de adaptadores envejece con el tiempo de la MSI aunque el agente no vuelva a informar."""
        doc = json.load(open(os.path.join(self.d, NR.STATUS_FILE), encoding="utf-8"))
        node = doc["nodes"][0]
        node["interfaces_meta"] = {"state": "fresh", "age_s": 5.0, "stale_after_s": 90.0, "max_age_s": 300.0}
        now = node["checked_at"]
        with open(os.path.join(self.d, NR.STATUS_FILE), "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        self.assertEqual(NR.status_view(self.d, now)["nodes"][0]["adapters"]["state"], "fresh")
        self.assertEqual(NR.status_view(self.d, now + 100)["nodes"][0]["adapters"]["state"], "stale")
        self.assertEqual(NR.status_view(self.d, now + 400)["nodes"][0]["adapters"]["state"], "expired")

    def test_detecta_una_transicion_borrada_del_registro(self):
        self.recorrido_completo()
        p = os.path.join(self.d, NP.AVAIL_FILE)
        filas = open(p, encoding="utf-8").readlines()
        i = next(i for i, ln in enumerate(filas) if json.loads(ln)["availability"] == "recuperando")
        with open(p, "w", encoding="utf-8") as fh:
            fh.writelines(filas[:i] + filas[i + 1:])
        r = V.coherencia(self.d, now=self.clk())
        self.assertFalse(r["ok"])
        self.assertIn("C1", {h["regla"] for h in r["hallazgos"]})

    def test_detecta_lo_publicado_distinto_del_registro(self):
        self.recorrido_completo()
        p = os.path.join(self.d, NR.STATUS_FILE)
        doc = json.load(open(p, encoding="utf-8"))
        doc["nodes"][0]["availability"]["state"] = "desconectado"
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        reglas = {h["regla"] for h in V.coherencia(self.d, now=self.clk())["hallazgos"]}
        self.assertIn("C2", reglas)

    def test_detecta_una_desconexion_sin_fallos_suficientes(self):
        self.recorrido_completo()
        p = os.path.join(self.d, NP.AVAIL_FILE)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": self.clk() + 1, "node_id": "casa2", "check": "offline",
                                 "availability": "desconectado", "from": "disponible", "fails": 1, "oks": 0}) + "\n")
        reglas = {h["regla"] for h in V.coherencia(self.d, now=self.clk() + 2)["hallazgos"]}
        self.assertIn("C3", reglas)

    def test_la_orden_de_linea_de_comandos(self):
        self.recorrido_completo()
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = V.main(["coherencia", "--datos", self.d, "--json"])
        self.assertIn(rc, (0, 1))
        self.assertIn("hallazgos", json.loads(out.getvalue()))


def _hms(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


class SondaClasificacionTest(unittest.TestCase):
    def muestras(self, t0, fallos):
        return [{"ts": t0 + i, "ok": i not in fallos, "ms": 1.0} for i in range(60)]

    def test_observada_no_observada_y_sin_sonda(self):
        t0 = (int(time.time()) // 86400) * 86400 + 12 * 3600 + 0.0       # mediodía UTC de hoy: lejos de medianoche local
        t0 = datetime.fromtimestamp(t0).replace(hour=12, minute=0, second=0).timestamp()
        m = self.muestras(t0, fallos={20, 21, 22, 23, 24})
        r = V.clasificar_ventanas(m, [f"{_hms(t0 + 20)}-{_hms(t0 + 25)}",       # corte real de 5 s
                                      f"{_hms(t0 + 40)}-{_hms(t0 + 45)}",       # el nodo dice que cortó, la sonda no lo vio
                                      f"{_hms(t0 + 300)}-{_hms(t0 + 305)}"],    # la sonda no medía
                                  tol_s=2.0, intervalo=1.0)
        self.assertEqual([x["resultado"] for x in r], ["observada", "interrupción no observada", "sin sonda en la ventana"])
        self.assertEqual(r[0]["hueco_medido_s"], 5.0)
        h = V.huecos(m)
        self.assertEqual(len(h), 1)
        self.assertEqual(h[0]["muestras"], 5)

    def test_sin_muestras(self):
        self.assertEqual(V.clasificar_ventanas([], ["10:00:00-10:00:05"], 2.0, 1.0)[0]["resultado"],
                         "sin sonda en la ventana")


class _Ping(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        ok = self.path == V.NODE_PREFIX + "/ping"
        self.send_response(200 if ok else 404)
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, *a):
        pass


class SondaRealTest(unittest.TestCase):
    def test_corte_de_un_agente_local_se_observa(self):
        """Agente de mentira en 127.0.0.1 que se apaga ~2 s mientras la sonda mide cada 0,5 s."""
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Ping)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        marcas = {}

        def cortar():
            time.sleep(1.5)
            srv.shutdown()
            srv.server_close()
            marcas["ini"] = time.time()
            time.sleep(2.0)
            marcas["fin"] = time.time()
            s2 = http.server.ThreadingHTTPServer(("127.0.0.1", port), _Ping)
            marcas["srv"] = s2
            threading.Thread(target=s2.serve_forever, daemon=True).start()

        threading.Thread(target=cortar, daemon=True).start()
        salida = os.path.join(self.tmp(), "sonda.jsonl")
        m = V.sonda(f"http://127.0.0.1:{port}", duracion=6.0, intervalo=0.5, timeout=1.0, salida=salida)
        self.addCleanup(lambda: (marcas["srv"].shutdown(), marcas["srv"].server_close()) if "srv" in marcas else None)
        self.assertTrue(any(not x["ok"] for x in m))
        self.assertTrue(m[0]["ok"] and m[-1]["ok"])
        self.assertEqual(len(V._leer_jsonl(salida)), len(m))                     # cada muestra queda guardada
        r = V.clasificar_ventanas(m, [f"{_hms(marcas['ini'])}-{_hms(marcas['fin'])}"], tol_s=1.0, intervalo=0.5)
        self.assertEqual(r[0]["resultado"], "observada")

    def tmp(self):
        import tempfile
        d = tempfile.mkdtemp(prefix="sonda-")
        self.addCleanup(shutil.rmtree, d, True)
        return d


if __name__ == "__main__":
    unittest.main()
