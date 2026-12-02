"""Reglas de direcciones: dónde puede escuchar el agente y a quién puede hablar el coordinador.

Tailscale asigna a cada equipo una IPv4 del rango 100.64.0.0/10. Ese rango (CGNAT) también lo usan
algunos operadores en el lado WAN de un módem, así que pertenecer al rango NO basta: la IP de escucha
se contrasta con la que informa el propio cliente de Tailscale (``tailscale ip -4``).
"""
from __future__ import annotations

import ipaddress
import os
import shutil
import subprocess
from typing import Callable, Optional

TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
LOOPBACK = "127.0.0.1"


class AddressError(Exception):
    pass


def is_tailscale_range(host: str) -> bool:
    try:
        return ipaddress.ip_address(host) in TAILSCALE_NET
    except ValueError:
        return False


def is_allowed_peer_address(host: str) -> bool:
    """Direcciones con las que el coordinador y el agente aceptan hablar: loopback o rango de Tailscale."""
    return host == LOOPBACK or is_tailscale_range(host)


def _tailscale_exe() -> Optional[str]:
    exe = shutil.which("tailscale")
    if exe:
        return exe
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            cand = os.path.join(base, "Tailscale", "tailscale.exe")
            if os.path.isfile(cand):
                return cand
    return None


def detect_tailscale_ip() -> Optional[str]:
    """IPv4 de Tailscale de este equipo según su cliente, o None si no hay cliente o no está conectado.

    Solo lectura: ejecuta ``tailscale ip -4``. No cambia ninguna configuración de Tailscale ni del sistema.
    """
    exe = _tailscale_exe()
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    for line in out.stdout.splitlines():
        line = line.strip()
        if is_tailscale_range(line):
            return line
    return None


def resolve_listen_host(host: str, detector: Callable[[], Optional[str]] = detect_tailscale_ip) -> str:
    """Devuelve la IP en la que escuchará el agente o lanza AddressError.

    Admite ``127.0.0.1``, ``tailscale`` (detección) o una IP 100.x explícita que coincida con la detectada.
    Cualquier otra cosa (``0.0.0.0``, ``::``, IP de la red local, nombre de equipo) se rechaza.
    """
    if host == LOOPBACK:
        return host
    if host in ("0.0.0.0", "::", "", "*"):
        raise AddressError("El agente nunca escucha en todas las interfaces (0.0.0.0): use 'tailscale' o 127.0.0.1")
    if host != "tailscale" and not is_tailscale_range(host):
        raise AddressError(f"Dirección de escucha no permitida: {host!r}. Solo 127.0.0.1, 'tailscale' o la IP 100.x de Tailscale")
    detected = detector()
    if not detected:
        raise AddressError("No se pudo confirmar la IP de Tailscale de este equipo ('tailscale ip -4' no respondió). "
                           "Compruebe que Tailscale está instalado y conectado; el agente no arranca sin esa confirmación.")
    if host != "tailscale" and host != detected:
        raise AddressError(f"La IP {host} no es la IP de Tailscale de este equipo (el cliente informa {detected})")
    return detected
