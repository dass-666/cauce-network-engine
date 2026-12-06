"""E29 · Firma del servicio de salud propio con CREDENCIAL INDIVIDUAL por domicilio.

Problema que resuelve: con un solo secreto compartido, quien tuviera acceso a un domicilio podría firmar como todos y
revocar a uno obligaba a cambiar el secreto de todos. Aquí cada domicilio tiene su propia credencial ``<id>``:

    secreto_del_domicilio = HMAC-SHA256(MAESTRO, "cauce.salud.cred/1\\n" + id)         (hexadecimal)
    Authorization: CauceSalud id=<id>,t=<unix>,f=HMAC-SHA256(secreto_del_domicilio, mensaje)
    mensaje = "cauce.salud/2\\n" + id + "\\n" + MÉTODO + "\\n/v1/salud\\n" + t

- El MAESTRO solo vive en el servicio (Cloudflare, como secreto) y en la MSI (cifrado); NUNCA sale hacia un domicilio.
- Cada domicilio recibe únicamente SU secreto derivado. Con él no se puede deducir el maestro ni el de otro domicilio.
- Revocar = añadir el id a la lista de revocados del servicio (no cambia nada a los demás domicilios).
- Rotar = emitir un id nuevo (``casa-x-g2``), entregarlo, comprobar y revocar el anterior.
- El secreto no viaja en la petición, y cada firma caduca a los ±120 s.
La firma anterior (sin ``id``, secreto único) sigue existiendo solo para la continuidad local de la MSI (cauce/continuidad.py).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
from typing import Any, Optional

from .secrets_store import read_secret, write_secret

RUTA = "/v1/salud"
VENTANA_S = 120
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,39}$")
MIN_MAESTRO = 32


class SaludAuthError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def comprobar_id(cred_id: Any) -> str:
    if not isinstance(cred_id, str) or not ID_RE.match(cred_id):
        raise SaludAuthError("id_invalido", "El id de credencial usa 3-40 caracteres: minúsculas, dígitos y '-'")
    return cred_id


def derivar(maestro: str, cred_id: str) -> str:
    """Secreto individual (64 caracteres hex) de un domicilio. Función determinista: el servicio lo recalcula al verificar."""
    comprobar_id(cred_id)
    if not isinstance(maestro, str) or len(maestro) < MIN_MAESTRO:
        raise SaludAuthError("maestro_corto", f"El secreto maestro debe tener al menos {MIN_MAESTRO} caracteres")
    return hmac.new(maestro.encode(), f"cauce.salud.cred/1\n{cred_id}".encode(), hashlib.sha256).hexdigest()


def mensaje(cred_id: str, metodo: str, t: int) -> bytes:
    return f"cauce.salud/2\n{cred_id}\n{metodo}\n{RUTA}\n{int(t)}".encode()


def firma(secreto: str, cred_id: str, metodo: str = "GET", t: Optional[int] = None) -> str:
    """Valor de la cabecera Authorization para UNA petición."""
    comprobar_id(cred_id)
    t = int(time.time() if t is None else t)
    f = hmac.new(secreto.encode(), mensaje(cred_id, metodo, t), hashlib.sha256).hexdigest()
    return f"CauceSalud id={cred_id},t={t},f={f}"


def verificar(maestro: str, cabecera: str, metodo: str, ahora: Optional[int] = None,
              revocados: frozenset = frozenset()) -> Optional[str]:
    """Réplica en Python de lo que hace el servicio (para pruebas y diagnóstico). Devuelve el id o None."""
    m = re.match(r"^CauceSalud id=([a-z0-9-]{3,40}),t=(\d{9,11}),f=([0-9a-f]{64})$", cabecera or "")
    if not m or m.group(1) in revocados or not ID_RE.match(m.group(1)):
        return None
    ahora = int(time.time() if ahora is None else ahora)
    if abs(ahora - int(m.group(2))) > VENTANA_S:
        return None
    esperado = firma(derivar(maestro, m.group(1)), m.group(1), metodo, int(m.group(2)))
    return m.group(1) if hmac.compare_digest(esperado, cabecera) else None


# --- Almacén de credenciales en el domicilio (cifrado: DPAPI en Windows) ----------------------------------------
def ruta_credencial(data_dir: str, cred_id: str) -> str:
    return os.path.join(data_dir, "salud", f"{comprobar_id(cred_id)}.bin")


def guardar_credencial(data_dir: str, cred_id: str, secreto: str) -> str:
    if not re.match(r"^[0-9a-f]{64}$", secreto or ""):
        raise SaludAuthError("secreto_invalido", "El secreto de domicilio son 64 caracteres hexadecimales")
    p = ruta_credencial(data_dir, cred_id)
    write_secret(p, secreto, atomic=True)
    return p


def leer_credencial(data_dir: str, cred_id: str) -> Optional[str]:
    """None si no existe (nunca instalada, borrada o revocada localmente): quien llama NO debe consultar."""
    try:
        return read_secret(ruta_credencial(data_dir, cred_id)).strip()
    except FileNotFoundError:
        return None


def _ruta_servicio(data_dir: str, cred_id: str) -> str:
    return os.path.join(data_dir, "salud", f"{comprobar_id(cred_id)}.servicio.json")


def comprobar_url_servicio(url: Any) -> str:
    from urllib.parse import urlsplit
    u = urlsplit(url) if isinstance(url, str) else None
    if not u or u.scheme != "https" or u.path != RUTA or u.query or u.fragment or u.username or u.password or not u.hostname:
        raise SaludAuthError("url_invalida", f"El servicio de salud debe ser https://<host>{RUTA} sin parámetros ni usuario")
    return url


def guardar_servicio(data_dir: str, cred_id: str, url: str) -> None:
    """La dirección del servicio NO es secreta, pero no se publica: vive junto a la credencial, en la carpeta de datos."""
    p = _ruta_servicio(data_dir, cred_id)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump({"id": cred_id, "url": comprobar_url_servicio(url)}, fh)


def leer_servicio(data_dir: str, cred_id: str) -> Optional[str]:
    try:
        with open(_ruta_servicio(data_dir, cred_id), encoding="utf-8") as fh:
            return comprobar_url_servicio(json.load(fh).get("url"))
    except FileNotFoundError:
        return None


def borrar_credencial(data_dir: str, cred_id: str) -> bool:
    try:
        os.remove(_ruta_servicio(data_dir, cred_id))
    except FileNotFoundError:
        pass
    p = ruta_credencial(data_dir, cred_id)
    try:
        os.remove(p)
        return True
    except FileNotFoundError:
        return False


def credenciales_instaladas(data_dir: str) -> list[str]:
    d = os.path.join(data_dir, "salud")
    try:
        return sorted(n[:-4] for n in os.listdir(d) if n.endswith(".bin") and ID_RE.match(n[:-4]))
    except FileNotFoundError:
        return []


# --- Registro en la MSI (sin secretos): quién tiene qué credencial y en qué estado ------------------------------
class Registro:
    """``salud_credenciales.json``: id, domicilio, estado, fechas. El maestro va aparte, cifrado (``salud_maestro.bin``)."""

    def __init__(self, data_dir: str):
        self.dir = data_dir
        self.path = os.path.join(data_dir, "salud_credenciales.json")
        self.maestro_path = os.path.join(data_dir, "salud_maestro.bin")

    def _leer(self) -> dict[str, Any]:
        try:
            with open(self.path, encoding="utf-8") as fh:
                return json.load(fh)
        except FileNotFoundError:
            return {"schema": "cauce.salud.registro/1", "credenciales": []}

    def _guardar(self, d: dict[str, Any]) -> None:
        os.makedirs(self.dir, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, self.path)

    def maestro(self, crear: bool = False) -> str:
        try:
            return read_secret(self.maestro_path).strip()
        except FileNotFoundError:
            if not crear:
                raise SaludAuthError("sin_maestro", "No hay secreto maestro guardado en esta MSI")
            m = secrets.token_hex(32)
            write_secret(self.maestro_path, m)
            return m

    def listar(self) -> list[dict[str, Any]]:
        return self._leer()["credenciales"]

    def emitir(self, cred_id: str, domicilio: str, referencia_autorizacion: str, reemplaza: Optional[str] = None) -> str:
        """Registra la credencial y devuelve su secreto derivado (para entregarlo POR ARCHIVO/TUBERÍA, nunca por pantalla)."""
        comprobar_id(cred_id)
        if not referencia_autorizacion or not str(referencia_autorizacion).strip():
            raise SaludAuthError("sin_autorizacion", "Una credencial exige la referencia escrita de la autorización del domicilio")
        d = self._leer()
        if any(c["id"] == cred_id for c in d["credenciales"]):
            raise SaludAuthError("id_repetido", "Ese id ya existe (los ids no se reutilizan, ni siquiera revocados)")
        secreto = derivar(self.maestro(crear=True), cred_id)
        d["credenciales"].append({"id": cred_id, "domicilio": domicilio, "estado": "emitida",
                                  "emitida": int(time.time()), "autorizacion": str(referencia_autorizacion).strip(),
                                  "reemplaza": reemplaza, "revocada": None})
        self._guardar(d)
        return secreto

    def marcar(self, cred_id: str, estado: str) -> None:
        d = self._leer()
        for c in d["credenciales"]:
            if c["id"] == cred_id:
                c["estado"] = estado
                if estado == "revocada":
                    c["revocada"] = int(time.time())
                self._guardar(d)
                return
        raise SaludAuthError("id_desconocido", "Ese id no está en el registro")

    def revocados(self) -> list[str]:
        return sorted(c["id"] for c in self._leer()["credenciales"] if c["estado"] == "revocada")
