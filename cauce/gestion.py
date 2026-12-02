"""E17 · Gestión de conexiones: uso que el operador permite a Cauce y por dónde sale cada operación.

Uso por conexión (lo decide una persona desde la pantalla «Conexiones»; se guarda en ``gestion_conexiones.json``):

- ``automatica``    (por omisión) Cauce puede elegirla para operaciones nuevas y como alternativa si otra cae.
- ``solo_explicita`` Cauce no la elige por su cuenta (ni como alternativa); solo si una operación la pide por nombre.
                     Útil para un teléfono con datos limitados que se quiere reservar.
- ``excluida``      Cauce no la usa nunca (ni pedida explícitamente). Las operaciones que ya iban por ella pasan
                     a otra conexión permitida, o se quedan sin ruta (nunca a una excluida).

Nada de esto toca Windows: ni la tabla de rutas, ni los adaptadores, ni el cortafuegos. Solo cambia lo que el motor
elige para SUS operaciones. Las aplicaciones que no piden ruta al motor (p. ej. el navegador de Forms) siguen saliendo
por la ruta predeterminada de Windows; por eso la pantalla mide y muestra cuál es (``route_for``).

``route_for`` responde «¿por qué interfaz saldría hoy una conexión hacia X?» preguntándoselo al propio Windows: abre
un socket UDP y lo «conecta» al destino. Eso NO envía ningún paquete (UDP no tiene saludo); solo hace que el sistema
elija la IP de origen según su tabla de rutas, que se lee con ``getsockname``. Si el destino es un nombre, se resuelve
con el DNS del sistema (una consulta DNS normal).
"""
from __future__ import annotations

import ipaddress
import json
import os
import socket
import threading
import time
from typing import Any, Callable, Optional

from .models import Connection, Kind

USES = ("automatica", "solo_explicita", "excluida")
DEFAULT_USE = "automatica"
# Destino para medir la salida predeterminada de Windows. Es una IP literal (sin DNS) y no se le envía nada.
EGRESS_REFERENCE = "1.1.1.1"


def _mac_key(mac: Optional[str]) -> Optional[str]:
    m = "".join(ch for ch in str(mac or "").lower() if ch in "0123456789abcdef")
    return m if len(m) == 12 and m.strip("0") and m != "f" * 12 else None


def policy_key(c: Connection) -> str:
    """La MAC identifica el mismo adaptador aunque Windows le cambie el ifIndex (otro puerto USB)."""
    mk = _mac_key(c.mac)
    return f"mac:{mk}" if mk else f"id:{c.id}"


class ConnectionPolicyStore:
    def __init__(self, path: Optional[str]):
        self.path = path
        self._lock = threading.RLock()
        self._data: dict[str, dict] = {}
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    raw = json.load(fh)
                for k, v in (raw.get("connections") or {}).items():
                    if isinstance(v, dict) and v.get("use") in USES:
                        self._data[str(k)] = {"use": v["use"], "by": str(v.get("by") or "")[:40],
                                              "at": float(v.get("at") or 0), "name": str(v.get("name") or "")[:80]}
            except (OSError, ValueError, TypeError, AttributeError):
                self._data = {}             # archivo dañado: todo vuelve a «automática» (lo menos restrictivo conocido)

    def use_of(self, c: Optional[Connection]) -> str:
        if c is None:
            return DEFAULT_USE
        with self._lock:
            return (self._data.get(policy_key(c)) or {}).get("use", DEFAULT_USE)

    def set(self, c: Connection, use: str, actor: str) -> dict:
        if use not in USES:
            raise ValueError(f"uso debe ser uno de: {', '.join(USES)}")
        with self._lock:
            k = policy_key(c)
            if use == DEFAULT_USE:
                self._data.pop(k, None)
            else:
                self._data[k] = {"use": use, "by": actor[:40], "at": time.time(), "name": c.name[:80]}
            self._save()
            return {"connection_id": c.id, "use": use}

    def _save(self) -> None:
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "connections": self._data}, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)


# ---------------------------------------------------------------------------------------------- salida por destino
def _local_ip_towards(ip: str, port: int) -> Optional[str]:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((ip, port))          # UDP: no envía nada; solo fija la IP de origen según la tabla de rutas
        return s.getsockname()[0]
    except OSError:
        return None                    # sin ruta hacia ese destino
    finally:
        s.close()


def route_for(host: str, port: int, connections: list[Connection],
              local_ip_towards: Callable[[str, int], Optional[str]] = _local_ip_towards,
              resolve: Callable[[str], str] = None) -> dict[str, Any]:
    """Interfaz por la que Windows sacaría HOY una conexión hacia host:port (lo decide el sistema, no Cauce)."""
    host = str(host or "").strip()
    if not host or len(host) > 253 or any(ch.isspace() for ch in host):
        raise ValueError("destino inválido")
    if not (1 <= int(port) <= 65535):
        raise ValueError("puerto inválido")
    try:
        ip = str(ipaddress.IPv4Address(host))
        resolved = False
    except ValueError:
        try:
            ip = (resolve or (lambda h: socket.getaddrinfo(h, None, socket.AF_INET)[0][4][0]))(host)
        except (OSError, IndexError) as e:
            return {"destination": host, "port": int(port), "ip": None, "kind": "unresolved", "local_ip": None,
                    "connection": None, "managed_by_cauce": False,
                    "note": f"No se pudo resolver el nombre ({type(e).__name__}); no se envió nada"}
        resolved = True
    out: dict[str, Any] = {"destination": host, "port": int(port), "ip": ip, "resolved_by_dns": resolved}
    if ipaddress.IPv4Address(ip).is_loopback:
        return {**out, "kind": "loopback", "local_ip": "127.0.0.1", "connection": None, "managed_by_cauce": False,
                "note": "Destino en este mismo equipo: no usa Wi‑Fi, Ethernet ni datos móviles; un corte de red no lo afecta"}
    local = local_ip_towards(ip, int(port))
    if not local:
        return {**out, "kind": "no_route", "local_ip": None, "connection": None, "managed_by_cauce": False,
                "note": "Windows no tiene ruta hacia ese destino ahora mismo"}
    c = next((x for x in connections if local in x.ipv4), None)
    if c is None:
        return {**out, "kind": "unknown_interface", "local_ip": local, "connection": None, "managed_by_cauce": False,
                "note": "Sale por una interfaz que el motor no tiene en su inventario"}
    kind = "vpn_or_virtual" if (c.is_virtual or c.kind in (Kind.VPN, Kind.VIRTUAL)) else "connection"
    return {**out, "kind": kind, "local_ip": local,
            "connection": {"id": c.id, "name": c.name, "kind": c.kind.value}, "managed_by_cauce": False,
            "note": "Ruta elegida por Windows (tabla de rutas del sistema); Cauce no la cambia"}


def simulated_route_for(host: str, port: int, best: Optional[Connection]) -> dict[str, Any]:
    if str(host).startswith("127.") or host == "localhost":
        return {"destination": host, "port": int(port), "ip": "127.0.0.1", "kind": "loopback", "local_ip": "127.0.0.1",
                "connection": None, "managed_by_cauce": False, "simulated": True,
                "note": "Destino en este mismo equipo (simulación)"}
    if best is None:
        return {"destination": host, "port": int(port), "ip": None, "kind": "no_route", "local_ip": None,
                "connection": None, "managed_by_cauce": False, "simulated": True, "note": "SIMULACIÓN: sin conexión sana"}
    return {"destination": host, "port": int(port), "ip": None, "kind": "connection", "local_ip": best.primary_ip,
            "connection": {"id": best.id, "name": best.name, "kind": best.kind.value}, "managed_by_cauce": False,
            "simulated": True, "note": "SIMULACIÓN: se toma la mejor conexión simulada como salida del sistema"}
