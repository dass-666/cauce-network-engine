"""Cauce E14 · utilidades comunes de las pruebas contra la instalación E14 (laboratorio, portal propio, datos ficticios).

Todo va por las API locales de los tres motores, como lo haría la interfaz. El testigo de la interfaz de Forms se pide a
Monitor (con el puesto aislado, Forms lo guarda donde solo lo lee la cuenta restringida)."""
from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("USERPROFILE") or Path.home())
LAB = Path(os.environ.get("CAUCE_E14_LAB") or HOME / "cauce-lab-e14")
E14 = Path(__file__).resolve().parents[1] / "e14.py"
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "distribucion"))
import puertos as _TP  # noqa: E402  (tabla única de puertos)


def _puertos_de_la_instalacion() -> dict[str, int]:
    """E31.1: los puertos de la instalación que se prueba, con el MISMO entorno que su ejecutar.cmd
    (CAUCE_E10_DESPLAZAMIENTO y CAUCE_E14_PUERTO_CITAS; sin ellos, E14: 8600/9365/9370/8200). Antes estaban fijos en
    los de E14: una prueba lanzada contra una candidata habría hablado con E14. Un valor inválido detiene la prueba."""
    crudo = os.environ.get("CAUCE_E10_DESPLAZAMIENTO") or "500"
    try:
        d = int(crudo)
        citas = int(os.environ.get("CAUCE_E14_PUERTO_CITAS") or _TP.citas(d))
    except ValueError:
        raise SystemExit(f"Configuración de puertos inválida: CAUCE_E10_DESPLAZAMIENTO={crudo!r}") from None
    if not 0 <= d <= _TP.DESPLAZAMIENTO_MAX:
        raise SystemExit(f"Configuración de puertos inválida: desplazamiento {d} fuera de 0–{_TP.DESPLAZAMIENTO_MAX}")
    p = _TP.lab(d, con_citas=True, puerto_citas=citas)
    lo, hi = _TP.RESERVADO_WFP
    if any(lo <= v <= hi for v in p.values()):
        raise SystemExit(f"Configuración de puertos inválida: {p} tiene puertos en {lo}–{hi}")
    if LAB.resolve() != (HOME / "cauce-lab-e14").resolve() and set(p.values()) & set(_TP.INSTALACIONES["E14"].values()):
        raise SystemExit(f"{LAB} no es E14 y sus puertos {p} coinciden con los de E14: fije CAUCE_E10_DESPLAZAMIENTO y "
                         "CAUCE_E14_PUERTO_CITAS como en su ejecutar.cmd")
    return p


PUERTOS = _puertos_de_la_instalacion()
M, F, P = (f"http://127.0.0.1:{PUERTOS[k]}" for k in ("monitor", "forms", "portal_propio"))
ABRIDOR = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PERFIL = {"version": 1, "formulario_id": "frm_tramite_lab", "perfil": "tramite_lab",
          "nombre": "Trámite de laboratorio (portal propio E14)", "url": P + "/tramite",
          "campos_formulario": {"expediente": "tramite::expediente", "nombre": "tramite::nombre", "correo": "tramite::correo",
                                "telefono": "tramite::telefono", "tipo": "tramite::tipo"},
          "campos_expediente": {"expediente": "id_registro_previo", "nombre": "nombre", "correo": "correo",
                                "telefono": "telefono", "tipo": "tipo_tramite"},
          "equivalencias": {"tipo": {"campo_monitor": "tipo_tramite", "valores": {"alta": "alta", "renovacion": "cambio"}}},
          "_borrador": {"estado": "pendiente_revision"}}


class Sesion:
    """Sesiones con Monitor (administrador del laboratorio) y con la interfaz de Forms. Se renuevan tras un reinicio."""

    def __init__(self):
        self.tok = None
        self.forms = ""

    def clave(self) -> str:
        return json.loads((LAB / "estado.json").read_text("utf-8"))["monitor_admin"]

    def http(self, m: str, url: str, body=None, t: float = 180.0, cab: dict | None = None):
        h = {"Content-Type": "application/json", **(cab or {})}
        if url.startswith(M) and self.tok:
            h["Authorization"] = "Bearer " + self.tok
        if url.startswith(F) and self.forms:
            h["X-Cauce-Sesion"] = self.forms
        req = urllib.request.Request(url, method=m, headers=h, data=None if body is None else json.dumps(body).encode())
        try:
            with ABRIDOR.open(req, timeout=t) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"null")
            except ValueError:
                return e.code, None
        except (OSError, ValueError) as e:
            return 0, {"error": type(e).__name__}

    def entrar(self, espera_s: float = 90.0) -> bool:
        fin = time.time() + espera_s
        self.tok = None
        while time.time() < fin:
            st, d = self.http("POST", M + "/api/auth/login", {"username": "admin", "password": self.clave()}, t=10)
            if st == 200:
                self.tok = d["token"]
                break
            time.sleep(1)
        if not self.tok:
            return False
        self.forms = ""
        st, d = self.http("POST", M + "/api/forms-puesto/seguro/abrir", t=10)       # puesto aislado: lo da Monitor
        if st == 200:
            self.forms = d["url"].split("#sesion=", 1)[1]
        else:                                                                       # sin aislar: el archivo de Forms
            try:
                u = (LAB / "datos" / "forms" / "estado" / "interfaz_sesion.url").read_text("utf-8").strip()
                self.forms = u.split("#sesion=", 1)[1] if "#sesion=" in u else ""
            except OSError:
                pass
        return True

    # ---------------------------------------------------------------- Monitor
    def puesto(self) -> dict:
        return self.http("GET", M + "/api/forms-puesto/seguro", t=15)[1] or {}

    def abrir_puesto(self, limite_s: float = 240.0) -> bool:
        st, d = self.http("POST", M + "/api/forms-puesto/seguro/arrancar", t=20)
        fin = time.time() + limite_s
        while time.time() < fin:
            e = self.puesto().get("estado")
            if e == "ACTIVO":
                return self.entrar(20)
            if e == "DETENIDO" and time.time() > fin - limite_s + 5:
                return False
            time.sleep(0.5)
        return False

    def cerrar_puesto(self) -> dict:
        return self.http("POST", M + "/api/forms-puesto/seguro/detener", t=90)[1] or {}

    def crear_expediente(self, n: int, rnd: random.Random | None = None) -> dict:
        rnd = rnd or random.Random(n)
        nombres = ["Alba", "Bruno", "Carmen", "Dario", "Elena", "Fausto", "Gilda", "Hector", "Irene", "Julian", "Karla", "Leon"]
        apellidos = ["Montes", "Quiroga", "Salinas", "Trevino", "Urbina", "Valdes", "Zamora", "Ibarra", "Lozano", "Nava", "Ochoa"]
        tel = f"555{rnd.randrange(10**7):07d}"
        d = {"nombre": f"{rnd.choice(nombres)} {rnd.choice(apellidos)} {rnd.choice(apellidos)}",
             "fecha_nacimiento": f"19{rnd.randrange(60, 99)}-0{rnd.randrange(1, 9)}-1{rnd.randrange(0, 9)}",
             "telefono": tel, "telefono_confirmacion": tel, "correo": f"ficticio{n}@example.test",
             "correo_confirmacion": f"ficticio{n}@example.test", "region": "NORTE", "tipo_tramite": "alta", "operacion": "nueva",
             "id_registro_previo": f"EXP-{n}", "modo": "POR_DIA",
             "consentimiento": {"medio": "FIRMA_PAPEL", "aviso_privacidad": "AP-2026-01",
                                "evidencia_sha256": hashlib.sha256(f"formato ficticio {n}".encode()).hexdigest()}}
        st, r = self.http("POST", M + "/api/expedientes", d)
        if st != 201:
            raise RuntimeError(f"alta de expediente: {st} {str(r)[:200]}")
        r["_ficticio"] = {"nombre": d["nombre"], "telefono": tel, "correo": d["correo"], "ref": d["id_registro_previo"]}
        return r

    def preparar(self, e: dict, perfil: str = "tramite_lab"):
        return self.http("POST", M + f"/api/expedientes/{e['id']}/forms-puesto/preparar", {"perfil": perfil}, t=200)

    def conciliar(self, e: dict):
        return self.http("POST", M + f"/api/expedientes/{e['id']}/forms-puesto/conciliar", t=60)

    def historial(self, e: dict) -> list[str]:
        st, d = self.http("GET", M + f"/api/expedientes/{e['id']}/trazabilidad", t=30)
        ev = (d or {}).get("linea_de_tiempo") or (d or {}).get("eventos") or []
        return [str(x.get("tipo")) for x in ev if isinstance(x, dict)]

    # ---------------------------------------------------------------- Forms y portal
    def asegurar_perfil(self) -> bool:
        st, lista = self.http("GET", F + "/api/perfiles-formulario", t=20)
        if st == 200 and any(p.get("archivo") == "tramite_lab" and p.get("estado") == "aprobado" for p in lista or []):
            return True
        st, r = self.http("POST", F + "/api/perfiles-formulario/importar", {"perfil": PERFIL, "reemplazar": True}, t=30)
        if st != 200:
            return False
        st, r = self.http("POST", F + "/api/perfiles-formulario/tramite_lab/aprobar",
                          {"aprobado_por": "rev_pruebas_e14", "confirmar": "tramite_lab"}, t=30)
        self.http("POST", F + "/api/modalidad", {"modalidad": "supervisada"}, t=15)
        return st == 200

    def enviar(self, t: float = 120.0):
        return self.http("POST", F + "/api/submit", {"phrase": "ENVIAR"}, t=t)

    def operaciones(self, e: dict | None = None) -> list[dict]:
        ruta = "/api/operaciones" + (f"?referencia={e['_ficticio']['ref']}" if e else "?limit=200")
        st, d = self.http("GET", F + ruta, t=30)
        return [o for o in (d or {}).get("operaciones") or [] if isinstance(o, dict)] if st == 200 else []

    def portal(self) -> dict:
        return self.http("GET", P + "/_lab/estadisticas", t=15)[1] or {}

    def portal_recibidos(self) -> list[dict]:
        return (self.http("GET", P + "/_lab/e10/recibidos", t=15)[1] or {}).get("recibidos") or []

    def veces_en_el_portal(self, e: dict) -> int:
        """Recepciones REGISTRADAS por el portal para ese expediente, según su registro durable (sobrevive a reinicios)."""
        ref, n = e["_ficticio"]["ref"], 0
        try:
            for linea in (LAB / "informes" / "portal_recepciones.jsonl").read_text("utf-8").splitlines():
                try:
                    x = json.loads(linea)
                except ValueError:
                    continue
                if x.get("resultado") == "recibido" and (x.get("campos") or {}).get("expediente") == ref:
                    n += len(x.get("folios") or [1])
        except OSError:
            pass
        return n

    def posts_al_portal(self) -> int:
        """Todas las peticiones de envío que llegaron al portal (recibidas o no), según su registro durable."""
        try:
            return sum(1 for x in (LAB / "informes" / "portal_recepciones.jsonl").read_text("utf-8").splitlines() if x.strip())
        except OSError:
            return 0

    def fallo_portal(self, tipo: str, **kw):
        return self.http("POST", P + "/_lab/fallo", {"tipo": tipo, **kw}, t=15)


def e14(*args, tiempo: float = 600.0) -> tuple[int, str]:
    # con el Python del sistema, no con el del entorno de un motor (el laboratorio distingue uno de otro)
    py = os.environ.get("CAUCE_PYTHON") or shutil.which("python") or sys.executable
    r = subprocess.run([py, str(E14), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=tiempo, env={**os.environ, "PYTHONIOENCODING": "utf-8", "CAUCE_LAB_SIN_PAUSA": "1"})
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def pids_lab() -> dict:
    try:
        d = json.loads((LAB / "estado.json").read_text("utf-8")).get("pids") or {}
    except (OSError, ValueError):
        d = {}
    try:
        d["portal"] = int((LAB / "portal_demo.pid").read_text().strip())
    except (OSError, ValueError):
        pass
    return d


def matar(pid: int) -> None:
    """Corte seco de UN proceso (sin su árbol), como un fallo del programa."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass
