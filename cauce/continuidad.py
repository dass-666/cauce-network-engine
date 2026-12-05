"""E18 · Continuidad efectiva: conexión PRINCIPAL y de RESPALDO, y consultas seguras a servicios PROPIOS que siguen
funcionando si la principal pierde conectividad de verdad.

Qué hace
- El operador elige en «Conexiones» una conexión principal y otra de respaldo (se guardan por MAC en
  ``continuidad.json``). Las rutas que el motor asigna sin conexión pedida empiezan por la principal; si cae, pasan
  primero al respaldo; y vuelven a la principal cuando se recupera.
- **Consultas seguras**: solo ``GET`` (no cambian nada en el destino, repetirlas es inocuo) a un servicio PROPIO del
  laboratorio (``continuity.own_hosts`` ∩ ``lab.allowed_hosts``). Cada consulta sale enlazada a la IP de la conexión
  de su ruta y se VERIFICA por cuál salió de verdad (IP de origen del socket; y la que ve el servidor si la informa).
- **Conmutación automática solo ante pérdida REAL**: si la consulta no conecta o pierde la respuesta, se sondea en el
  acto la conexión; solo si el motor la confirma caída (o desapareció) se pasa al respaldo y se repite ESA consulta
  (es GET). Un fallo suelto con la conexión sana no conmuta.
- **Vuelta a la principal**: cuando lleva ``retorno_s`` seguidos sana (no al primer sondeo bueno).

Qué NO hace (a propósito)
- Ninguna operación que cambie algo (POST/PUT/…): esas siguen en las tareas del motor y en Forms, con su registro de
  operaciones, su revisión humana y la puerta de red; una incierta sigue detenida.
- Un 429/503 (con Retry-After), 403 o 451 DETIENE las consultas: nunca se cambia de conexión para superar un límite o
  un bloqueo. Hay que reanudarlas a mano.
- No toca la tabla de rutas de Windows ni afecta a otros programas: solo elige la IP de origen de SUS sockets.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
from collections import deque
from typing import Any, Optional
from urllib.parse import urlsplit

from .gestion import policy_key
from .models import Health
from .net import ConnectFailed, LabRequest, ResponseLost

LIMITE = {429, 503}
DENEGADO = {403, 451}
DEFAULT_OWN_HOSTS = ["127.0.0.1", "localhost"]
OWNER = "continuidad"
# E27.1: secreto del servicio de salud propio (scripts/e27/servicio_salud). Se guarda con secrets_store (DPAPI en
# Windows) con scripts/e27/guardar_secreto_salud.py; nunca va en la URL, en la configuración ni en las vistas.
SECRETO_SALUD = "salud_secreto.bin"
RUTA_SALUD = "/v1/salud"


def firma_salud(secreto: str, metodo: str, t: int) -> str:
    """Cabecera Authorization del servicio de salud: HMAC del instante, nunca el secreto (caduca en ±120 s)."""
    msg = f"cauce.salud/1\n{metodo}\n{RUTA_SALUD}\n{t}".encode()
    return f"CauceSalud t={t},f=" + hmac.new(secreto.encode(), msg, hashlib.sha256).hexdigest()


def _salida(ip: Optional[str]) -> str:
    """E27: clase de la IP que informó el servidor: «publica» (salida a internet demostrada), «privada» (el servidor
    está en la misma red o es esta máquina: no demuestra salida) o «no_informada»."""
    import ipaddress
    try:
        return "publica" if ipaddress.ip_address(str(ip)).is_global else "privada"
    except ValueError:
        return "no_informada"


class ContinuidadError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class ContinuityService:
    def __init__(self, engine, path: Optional[str]):
        self.e = engine
        self.path = path
        self._lock = threading.RLock()
        self.cfg: dict[str, Any] = {"principal": None, "respaldo": None, "objetivo": None, "intervalo_s": 15.0,
                                    "retorno_s": 30.0, "activa": False}
        self.estado = "sin_configurar"
        self.motivo: Optional[str] = None
        self.lease = None
        self.historial: deque = deque(maxlen=60)
        self.conmutaciones = 0
        self._siguiente = 0.0
        self._principal_ok_desde: Optional[float] = None
        self._hist_visto = 0                  # cambios de la ruta ya anotados (los hace también el motor al ver la caída)
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    d = json.load(fh)
                for k in self.cfg:
                    if k in d:
                        self.cfg[k] = d[k]
            except (OSError, ValueError):
                pass
        if self.cfg["principal"]:
            self.estado = "detenida"
        # Tras un reinicio las consultas NO se reanudan solas: una persona decide volver a activarlas.
        self.cfg["activa"] = False

    # ------------------------------------------------------------------ configuración
    def _save(self) -> None:
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.cfg, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def _by_key(self, key: Optional[str]) -> Optional[str]:
        if not key:
            return None
        for c in self.e.connections():
            if policy_key(c) == key:
                return c.id
        return None

    def ids(self) -> tuple[Optional[str], Optional[str]]:
        with self._lock:
            return self._by_key(self.cfg["principal"]), self._by_key(self.cfg["respaldo"])

    def own_hosts(self) -> set[str]:
        own = (self.e.cfg.get("continuity") or {}).get("own_hosts") or DEFAULT_OWN_HOSTS
        return {str(h).lower() for h in own} & {str(h).lower() for h in self.e.cfg["lab"]["allowed_hosts"]}

    def configure(self, body: dict, actor: str) -> dict:
        extra = sorted(set(body) - {"principal", "respaldo", "objetivo", "intervalo_s", "retorno_s", "actor"})
        if extra:
            raise ContinuidadError("unsupported_field", f"Campo no admitido: {', '.join(extra)}")
        # un campo que no viene se conserva; uno que viene vacío (null o "") se quita
        cur_p, cur_r = self.ids()
        p = body["principal"] if "principal" in body else cur_p
        r = body["respaldo"] if "respaldo" in body else cur_r
        cp = self.e.connection(p) if p else None
        cr = self.e.connection(r) if r else None
        if p and cp is None:
            raise ContinuidadError("unknown_connection", "La conexión principal no existe o el motor no la gestiona", 404)
        if r and cr is None:
            raise ContinuidadError("unknown_connection", "La conexión de respaldo no existe o el motor no la gestiona", 404)
        if p and r and p == r:
            raise ContinuidadError("invalid_request", "La principal y el respaldo deben ser conexiones distintas")
        for c in (cp, cr):
            if c is not None and self.e.policies.use_of(c) == "excluida":
                raise ContinuidadError("connection_excluded", f"{c.name} está excluida: cambie su uso antes")
        obj = body.get("objetivo", self.cfg["objetivo"])
        if obj:
            u = urlsplit(str(obj))
            if u.scheme not in ("http", "https") or not u.hostname:
                raise ContinuidadError("invalid_url", "El servicio debe ser una dirección http(s)")
            if u.username or u.password or u.query or u.fragment:
                # E27.1: ningún secreto en la URL (queda en registros, capturas e historial); va firmado en cabecera
                raise ContinuidadError("secret_in_url", "La dirección no admite usuario, contraseña ni parámetros: la "
                                                        "credencial del servicio va aparte (guardar_secreto_salud.py)")
            if u.hostname.lower() not in self.own_hosts():
                raise ContinuidadError("target_not_allowed",
                                       f"{u.hostname} no es un servicio propio autorizado (continuity.own_hosts y "
                                       "lab.allowed_hosts): las consultas solo van a servicios propios", 403)
        iv = float(body.get("intervalo_s", self.cfg["intervalo_s"]))
        rt = float(body.get("retorno_s", self.cfg["retorno_s"]))
        if not (5 <= iv <= 3600) or not (10 <= rt <= 3600):
            raise ContinuidadError("invalid_request", "intervalo_s entre 5 y 3600; retorno_s entre 10 y 3600")
        with self._lock:
            self.cfg.update({"principal": policy_key(cp) if cp else None, "respaldo": policy_key(cr) if cr else None,
                             "objetivo": str(obj) if obj else None, "intervalo_s": iv, "retorno_s": rt})
            self._save()
            if self.lease is not None:                   # la ruta de las consultas se rehace con la nueva elección
                self._soltar("configuración cambiada")
            if self.estado == "sin_configurar" and cp:
                self.estado = "detenida"
        self.e.audit.record("continuity.configured",
                            f"{actor[:40]}: principal {cp.name if cp else '—'}, respaldo {cr.name if cr else '—'}",
                            principal=p, respaldo=r, objetivo=bool(obj), actor=actor[:40])
        return self.view()

    # ------------------------------------------------------------------ ciclo
    def start(self, actor: str) -> dict:
        p, _ = self.ids()
        if not p or not self.cfg["objetivo"]:
            raise ContinuidadError("not_configured", "Elija una conexión principal y un servicio propio antes de activar")
        with self._lock:
            self.cfg["activa"], self.estado, self.motivo, self._siguiente = True, "activa", None, 0.0
        self.e.audit.record("continuity.started", f"{actor[:40]}: consultas seguras activadas", actor=actor[:40])
        return self.view()

    def stop(self, actor: str, motivo: str = "detenida por el operador") -> dict:
        with self._lock:
            self.cfg["activa"], self.estado, self.motivo = False, "detenida", motivo
            self._soltar(motivo)
        self.e.audit.record("continuity.stopped", f"{actor[:40]}: {motivo}", actor=actor[:40])
        return self.view()

    def _soltar(self, motivo: str) -> None:
        self._hist_visto = 0
        if self.lease is not None:
            try:
                self.e.routes.release(self.lease.id, OWNER)
            except Exception:  # noqa: BLE001
                pass
            self.lease = None

    def tick(self, now: float) -> None:
        with self._lock:
            if not self.cfg["activa"]:
                return
            self._vuelta_a_principal(now)
            if now < self._siguiente:
                return
            self._siguiente = now + float(self.cfg["intervalo_s"])
        try:
            self.consulta()
        except ContinuidadError:
            pass

    def _vuelta_a_principal(self, now: float) -> None:
        p, _ = self.ids()
        ok = bool(p and self.e.routes.is_available(p) and self.e.health.state_of(p) == Health.HEALTHY)
        if not ok:
            self._principal_ok_desde = None
            return
        if self._principal_ok_desde is None:
            self._principal_ok_desde = now
        lease = self.lease
        if lease is not None and lease.connection_id != p and now - self._principal_ok_desde >= float(self.cfg["retorno_s"]):
            self.e.routes.reassign(lease, p, f"principal sana {self.cfg['retorno_s']:g} s seguidos", "failback")
            self._hist_visto = len(lease.history)
            self._anotar({"tipo": "vuelta", "a": p, "motivo": "principal recuperada y estable"})

    def _ruta(self):
        if self.lease is None or self.lease.released:
            # la ruta de las consultas no vuelve sola (allow_failback False): la vuelta la decide _vuelta_a_principal
            self.lease = self.e.routes.acquire(OWNER, "consultas seguras a servicio propio", None,
                                               allow_failover=True, allow_failback=False)
        return self.lease

    def _conexion_por_ip(self, ip: Optional[str]) -> Optional[str]:
        for c in self.e.connections():
            if ip and ip in c.ipv4:
                return c.id
        return None

    def consulta(self, manual: bool = False) -> dict:
        """Una consulta GET al servicio propio. Conmuta solo ante pérdida REAL confirmada por el motor."""
        with self._lock:
            if not self.cfg["objetivo"]:
                raise ContinuidadError("not_configured", "Sin servicio propio configurado")
            if self.estado == "detenida_por_limite" and not manual:
                raise ContinuidadError("stopped_by_limit", self.motivo or "Detenida por un límite del servicio", 409)
            try:
                lease = self._ruta()
            except Exception as e:  # noqa: BLE001  RouteError: sin conexión sana
                ent = self._anotar({"tipo": "consulta", "resultado": "sin_ruta", "motivo": getattr(e, "message", str(e))})
                self.estado = "sin_ruta" if self.cfg["activa"] else self.estado
                return ent
            self._cambios_del_motor(lease)
            p, _ = self.ids()
            intento, conmutada = 0, None
            while True:
                intento += 1
                cid = lease.connection_id
                conn = self.e.connection(cid)
                base = {"tipo": "consulta", "seleccionada": p, "asignada": cid}
                try:
                    if conn is None:
                        raise ConnectFailed("la conexión desapareció del sistema")
                    r = self.e.network.request(conn, LabRequest("GET", self.cfg["objetivo"], timeout=5.0,
                                                                headers=self._cabeceras()))
                except (ConnectFailed, ResponseLost) as ex:
                    estado = Health.DOWN if conn is None else self.e.health.check(conn)
                    if estado == Health.DOWN and intento == 1 and lease.connection_id != cid:
                        # el motor ya confirmó la caída y movió ESTA ruta al respaldo al comprobarla
                        self._hist_visto = len(lease.history)
                        self.conmutaciones += 1
                        conmutada = {"de": cid, "a": lease.connection_id}
                        self._anotar({**base, "resultado": "fallo_y_conmutacion", "motivo": str(ex)[:160],
                                      "conmutada": conmutada})
                        continue
                    if estado == Health.DOWN and intento == 1:
                        nuevo = self.e.routes.failover(lease, f"pérdida real de conectividad en {cid} (consulta segura)")
                        if nuevo:
                            self._hist_visto = len(lease.history)
                            self.conmutaciones += 1
                            conmutada = {"de": cid, "a": nuevo}
                            self._anotar({**base, "resultado": "fallo_y_conmutacion", "motivo": str(ex)[:160],
                                          "conmutada": conmutada})
                            continue                       # GET: repetirla por el respaldo es inocuo
                    res = "sin_respaldo" if estado == Health.DOWN else "fallo_puntual"
                    if self.cfg["activa"] and estado == Health.DOWN:
                        self.estado = "sin_ruta"
                    return self._anotar({**base, "resultado": res, "motivo": str(ex)[:160],
                                         "nota": ("la conexión sigue sana: no se cambia por un fallo suelto"
                                                  if res == "fallo_puntual" else "no hay respaldo sano")})
                usada = self._conexion_por_ip(r.local_ip)
                ent = {**base, "usada": usada, "ip_origen": r.local_ip, "ip_vista": r.observed_ip,
                       "estado_http": r.status, "conmutada": conmutada, "salud": self._es_salud(r)}
                if r.local_ip != lease.local_ip:
                    self.cfg["activa"], self.estado = False, "detenida"
                    self.motivo = "El tráfico no salió por la conexión asignada: se detienen las consultas"
                    return self._anotar({**ent, "resultado": "ruta_distinta"})
                if r.status in LIMITE or r.status in DENEGADO:
                    # Nunca se cambia de conexión para superar un límite o un bloqueo: se detiene.
                    self.cfg["activa"], self.estado = False, "detenida_por_limite"
                    self.motivo = (f"El servicio respondió {r.status}: consultas detenidas sin cambiar de conexión. "
                                   "Reanúdelas a mano cuando proceda.")
                    self.e.audit.record("service.limit", self.motivo, status=r.status, connection_id=cid)
                    return self._anotar({**ent, "resultado": "detenida_por_limite"})
                if self.cfg["activa"]:
                    self.estado = "activa"
                return self._anotar({**ent, "resultado": "ok" if r.status < 400 else f"http_{r.status}"})

    # ------------------------------------------------------------------ E27.1 servicio de salud autenticado
    def _secreto_path(self) -> Optional[str]:
        return os.path.join(os.path.dirname(self.path), SECRETO_SALUD) if self.path else None

    def _secreto(self) -> tuple[Optional[str], str]:
        p = self._secreto_path()
        if not p or not os.path.exists(p):
            return None, "no_configurada"
        try:
            from .secrets_store import read_secret
            v = read_secret(p).strip()
        except (OSError, ValueError, UnicodeDecodeError):
            return None, "ilegible"
        return (v, "configurada") if len(v) >= 32 else (None, "ilegible")

    def _cabeceras(self) -> dict[str, str]:
        h = {"X-Cauce-Consulta": "segura"}
        sec, _ = self._secreto()
        if sec:
            h["Authorization"] = firma_salud(sec, "GET", int(time.time()))
        return h

    @staticmethod
    def _es_salud(r) -> bool:
        """La respuesta es del servicio de salud propio (aceptó la firma) y no de otro equipo intermedio."""
        if r.status != 200:
            return False
        try:
            d = json.loads(r.body or b"{}")
        except ValueError:
            return False
        return isinstance(d, dict) and d.get("schema") == "cauce.salud/1" and d.get("ok") is True

    @staticmethod
    def _externa(x: dict) -> bool:
        """Consulta que llegó DE VERDAD a internet: el servicio de salud propio respondió y vio una IP pública. No exige
        que cada conexión tenga una IP pública distinta (eso es la independencia, aparte)."""
        return bool(x.get("salud")) and _salida(x.get("ip_vista")) == "publica" and x.get("resultado") == "ok"

    def evidencias(self) -> dict[str, Any]:
        """E27.1 · Tres preguntas SEPARADAS:
        a) disponibilidad: ¿cada conexión usada llega al servicio de salud externo? (última consulta por conexión)
        b) continuidad: ¿tras perder la conexión en uso, las consultas autorizadas siguieron por otra, verificada por el
           socket y respondida por el servicio externo? NO depende de que las IP públicas sean distintas.
        c) independencia de proveedor: ¿las conexiones salen por IP públicas distintas? Solo es un indicio (el proveedor
           sigue siendo declarado) y no cuenta para la continuidad."""
        hist = [x for x in reversed(list(self.historial))]                     # orden cronológico
        disp: dict[str, str] = {}
        for x in hist:
            if x.get("tipo") == "consulta" and x.get("asignada"):
                k = self._kind(x.get("usada") or x.get("asignada")) or "desconocida"
                disp[k] = ("responde" if self._externa(x) else
                           "responde_sin_servicio_externo" if x.get("resultado") == "ok" else "falla")
        cont, pendiente = "sin_evidencia", None
        for x in hist:
            if x.get("resultado") in ("fallo_y_conmutacion", "conmutada_por_el_motor"):
                pendiente = (x.get("conmutada") or {}).get("a") or x.get("a")
            elif x.get("tipo") == "consulta" and x.get("resultado") == "sin_respaldo":
                cont, pendiente = "interrumpida", None
            elif x.get("tipo") == "consulta" and pendiente and x.get("usada") == pendiente:
                if self._externa(x):
                    cont, pendiente = "demostrada", None
        sp = self._salidas_publicas()["veredicto"]
        indep = {"distintas": "salidas_distintas", "alguna_igual": "misma_salida"}.get(sp, "sin_evidencia")
        return {"disponibilidad": disp, "continuidad": cont, "independencia": indep,
                "nota": "La independencia de proveedor es aparte y no es requisito de la continuidad."}

    def _cambios_del_motor(self, lease) -> None:
        """La caída confirmada por el sondeo de fondo mueve la ruta antes de la consulta: también es una conmutación."""
        hist = list(lease.history)
        for h in hist[self._hist_visto:]:
            if h.get("kind") == "failover":
                self.conmutaciones += 1
                self._anotar({"tipo": "conmutacion", "de": h.get("from"), "a": h.get("to"), "motivo": h.get("reason"),
                              "resultado": "conmutada_por_el_motor"})
        self._hist_visto = len(hist)

    def _anotar(self, ent: dict) -> dict:
        ent = {"ts": time.time(), **ent}
        self.historial.appendleft(ent)
        if ent.get("conmutada") and ent.get("resultado") == "fallo_y_conmutacion":
            self.e.audit.record("continuity.failover", f"Consultas seguras: {ent['conmutada']['de']} -> "
                                f"{ent['conmutada']['a']} (pérdida real)", **ent["conmutada"])
        return ent

    # ------------------------------------------------------------------ para consumidores
    def status_view(self) -> dict[str, Any]:
        """E18b · Vista para Monitor (permiso ``read``): sin IP, sin MAC, sin rutas de otros."""
        v = self.view()
        def n(x):
            return {"name": x.get("name"), "kind": self._kind(x.get("id"))} if x and x.get("id") else None
        u = v.get("usada_ultima")
        return {"configurada": v["configurada"], "activa": v["activa"], "estado": v["estado"],
                "seleccionada": n(v["seleccionada"]), "respaldo": n(v["respaldo"]), "asignada": n(v["asignada"] or {}),
                "usada_ultima": ({"name": u.get("name"), "kind": self._kind(u.get("id")), "age_s": u.get("age_s"),
                                  "verificada": True,
                                  # E27: lo que vio el SERVIDOR (sin dar la IP): pública, privada o no informada
                                  "salida_observada": u.get("salida_observada")} if u else None),
                # E27: ¿las conexiones usadas salen a internet con IP públicas DISTINTAS? (solo con servidor propio externo)
                "salidas_publicas": v.get("salidas_publicas"),
                # E27.1: disponibilidad, continuidad e independencia, por separado (sin IP)
                "evidencias": v.get("evidencias"), "credencial_salud": v.get("credencial_salud"),
                "coincide": bool(u and v["seleccionada"] and u.get("id") == v["seleccionada"].get("id")),
                "conmutaciones": v["conmutaciones"], "detenida_por_limite": v["estado"] == "detenida_por_limite"}

    def source_for_consumer(self) -> dict[str, Any]:
        """E18b · Para el EMISOR (Monitor): la IP de origen de la ruta de continuidad, para que SUS consultas de solo
        lectura a servicios propios salgan por la misma conexión que el motor tiene asignada. Solo con las consultas
        activas (ruta viva); si no, Monitor usa la ruta de Windows como siempre."""
        with self._lock:
            lease = self.lease
            activa = bool(self.cfg["activa"]) and lease is not None and not lease.released
            c = self.e.connection(lease.connection_id) if activa else None
            return {"activa": activa and c is not None, "estado": self.estado,
                    "source_ip": lease.local_ip if activa and c is not None else None,
                    "connection": {"id": c.id, "name": c.name, "kind": c.kind.value} if c is not None else None,
                    "own_hosts": sorted(self.own_hosts()), "conmutaciones": self.conmutaciones}

    def _salidas_publicas(self) -> dict[str, Any]:
        """E27: IP pública vista por el servidor propio EXTERNO para cada conexión usada (últimas consultas). Sirve
        para distinguir «salió por el teléfono» de «salió por otra conexión con la misma salida». Sin IP en la vista
        de lectura: solo si hay dos conexiones con salidas públicas distintas, iguales, o si falta evidencia."""
        por: dict[str, str] = {}
        for x in self.historial:
            if x.get("tipo") == "consulta" and x.get("usada") and _salida(x.get("ip_vista")) == "publica":
                por.setdefault(x["usada"], x["ip_vista"])
        kinds = {self._kind(cid) or cid: ip for cid, ip in por.items()}
        veredicto = ("sin_evidencia" if len(por) < 2 else
                     "distintas" if len(set(por.values())) == len(por) else "alguna_igual")
        return {"conexiones_con_salida_publica": sorted(k for k in kinds if k), "veredicto": veredicto}

    def _kind(self, cid) -> Optional[str]:
        c = self.e.connection(cid) if cid else None
        return c.kind.value if c else None

    # ------------------------------------------------------------------ vista
    def view(self) -> dict[str, Any]:
        p, r = self.ids()
        names = {c.id: c.name for c in self.e.connections()}
        with self._lock:
            lease = self.lease
            ult = next((x for x in self.historial if x.get("tipo") == "consulta"), None)
            return {
                "configurada": bool(self.cfg["principal"]), "activa": bool(self.cfg["activa"]), "estado": self.estado,
                "motivo": self.motivo, "principal": {"id": p, "name": names.get(p)}, "respaldo": {"id": r, "name": names.get(r)},
                "principal_presente": bool(p) or not self.cfg["principal"],
                "objetivo": self.cfg["objetivo"], "intervalo_s": self.cfg["intervalo_s"], "retorno_s": self.cfg["retorno_s"],
                "own_hosts": sorted(self.own_hosts()),
                "seleccionada": {"id": p, "name": names.get(p)},
                "asignada": {"id": lease.connection_id, "name": names.get(lease.connection_id)} if lease else None,
                "usada_ultima": ({"id": ult.get("usada"), "name": names.get(ult.get("usada")), "ip": ult.get("ip_origen"),
                                  "age_s": round(time.time() - ult["ts"], 1),
                                  "salida_observada": _salida(ult.get("ip_vista"))} if ult and ult.get("usada") else None),
                "salidas_publicas": self._salidas_publicas(),
                "evidencias": self.evidencias(), "credencial_salud": self._secreto()[1],
                "conmutaciones": self.conmutaciones,
                "principal_sana_desde_s": (round(time.time() - self._principal_ok_desde, 1)
                                           if self._principal_ok_desde else None),
                "historial": [dict(x, **{k + "_name": names.get(x.get(k)) for k in ("seleccionada", "asignada", "usada", "a")
                                         if x.get(k)}) for x in list(self.historial)[:20]],
            }
