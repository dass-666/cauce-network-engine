"""Consultas de solo lectura que ejecuta el agente, con evidencia del enlace usado.

Propiedades que este módulo garantiza por construcción:

- Solo GET, HEAD, apertura de conexión TCP (sin enviar datos) y resolución de nombres.
- Cabeceras fijas: nunca cookies ni cuerpo de petición. ``Authorization`` solo lo añade el agente (E29) con la firma
  de salud de una credencial individual, hacia un destino propio configurado con ``firma`` (caduca en 2 minutos).
- No se siguen redirecciones (un destino de la lista blanca no puede llevar el tráfico a otro sitio):
  se informa el código 3xx y la cabecera ``Location`` tal cual.
- TLS siempre verificado con el almacén de certificados del sistema.
- Lectura acotada (``MAX_READ``); del cuerpo se devuelve tamaño y SHA-256, y solo los primeros bytes
  si el destino lo tiene permitido en la configuración del nodo.

Evidencia del enlace: IP local real del socket (``getsockname``), interfaz que posee esa IP, IP remota
a la que se conectó y, SOLO si un servidor propio la informa, la IP pública de salida. Sin servidor propio
la salida a internet queda marcada como no verificada; no se consulta ningún servicio de terceros.
"""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import socket
import ssl
import time
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from .. import __version__
from .netcheck import is_tailscale_range

MAX_READ = 1024 * 1024
USER_AGENT = f"CauceRemoteNode/{__version__} (consulta de solo lectura a servicio propio)"
BLOCK_STATUSES = (429, 403)

Interfaces = Callable[[], list[dict[str, Any]]]


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 2)


def _valid_ip(text: Optional[str]) -> Optional[str]:
    try:
        return str(ipaddress.ip_address((text or "").strip()))
    except ValueError:
        return None


def apply_egress(link: dict[str, Any], ip: str, source: str, note: str) -> None:
    """Anota la IP que vio un servidor propio. Solo cuenta como salida a internet verificada si es una IP pública."""
    public = ipaddress.ip_address(ip).is_global
    link.update(egress_ip=ip, egress_source=source, egress_verified=public,
                egress_note=note if public else
                f"El servidor propio vio la IP {ip}, que no es pública (misma máquina o red privada): "
                "NO demuestra la salida a internet.")


def link_evidence(local_ip: Optional[str], remote: Optional[tuple], interfaces: Optional[Interfaces]) -> dict[str, Any]:
    iface = None
    if local_ip and interfaces:
        try:
            for i in interfaces():
                if local_ip in (i.get("ips") or []):
                    iface = {k: i.get(k) for k in ("name", "description", "kind", "gateway")}
                    break
        except Exception:   # la detección de interfaces nunca debe tumbar una consulta
            iface = None
    return {
        "local_ip": local_ip,
        "remote_ip": remote[0] if remote else None,
        "remote_port": remote[1] if remote else None,
        "interface": iface,
        # Si la IP local es de Tailscale, el tráfico NO salió por la conexión de internet del domicilio
        # (destino dentro de la red de Tailscale o nodo de salida activado): hay que revisarlo.
        "via_tailscale": bool(local_ip and is_tailscale_range(local_ip)),
        "egress_ip": None,
        "egress_verified": False,
        "egress_source": None,
        "egress_note": "Sin servidor propio que informe la IP de salida: salida a internet NO verificada.",
    }


def _open(host: str, port: int, timeout: float, source_ip: Optional[str] = None) -> tuple[socket.socket, dict[str, float]]:
    """Abre la conexión. Con ``source_ip`` (E27) el socket se ENLAZA a esa IP local antes de conectar: así se elige la
    conexión física del nodo sin tocar la tabla de rutas del equipo. Solo se prueban direcciones de la misma familia."""
    lat: dict[str, float] = {}
    t0 = time.perf_counter()
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    lat["dns"] = _ms(t0)
    # Como socket.create_connection: se prueban las direcciones en orden (un nombre puede resolver antes a una
    # IPv6 sin ruta que a la IPv4 que sí responde). Cada intento reparte el tiempo de espera restante.
    t1 = time.perf_counter()
    last: Optional[OSError] = None
    src_family = None
    if source_ip:
        src_family = socket.AF_INET6 if ":" in source_ip else socket.AF_INET
    for family, stype, proto, _canon, addr in infos[:4]:
        if src_family is not None and family != src_family:
            continue
        left = timeout - (time.perf_counter() - t1)
        if left <= 0:
            break
        try:
            s = socket.socket(family, stype, proto)   # puede fallar si el equipo no tiene esa familia (IPv6)
        except OSError as e:
            last = e
            continue
        s.settimeout(left)
        try:
            if source_ip:
                s.bind((source_ip, 0))                # WinError 10049 / EADDRNOTAVAIL si la IP ya no existe
            s.connect(addr)
        except OSError as e:
            s.close()
            last = e
            continue
        except BaseException:
            s.close()
            raise
        s.settimeout(timeout)
        lat["connect"] = _ms(t1)
        return s, lat
    raise last or socket.timeout("tiempo de espera agotado")


def _classify(e: BaseException) -> tuple[str, str]:
    if isinstance(e, socket.gaierror):
        return "dns_failed", "No se pudo resolver el nombre"
    if isinstance(e, ssl.SSLCertVerificationError):
        return "tls_error", f"Certificado no válido: {e.verify_message}"
    if isinstance(e, ssl.SSLError):
        return "tls_error", f"Fallo de TLS: {e.__class__.__name__}"
    if isinstance(e, (socket.timeout, TimeoutError)):
        return "timeout", "Tiempo de espera agotado"
    if isinstance(e, ConnectionRefusedError):
        return "connect_failed", "Conexión rechazada"
    if isinstance(e, http.client.HTTPException):
        return "bad_response", f"Respuesta HTTP no válida: {e.__class__.__name__}"
    return "connect_failed", f"{e.__class__.__name__}"


def tcp_connect(address: str, timeout: float, interfaces: Optional[Interfaces] = None,
                source_ip: Optional[str] = None) -> dict[str, Any]:
    host, _, port = address.rpartition(":")
    t0 = time.perf_counter()
    try:
        s, lat = _open(host, int(port), timeout, source_ip)
    except OSError as e:
        outcome, detail = _classify(e)
        return {"ok": False, "outcome": outcome, "detail": detail, "latency_ms": {"total": _ms(t0)},
                "link": link_evidence(None, None, interfaces)}
    try:
        link = link_evidence(s.getsockname()[0], s.getpeername()[:2], interfaces)
    finally:
        s.close()
    lat["total"] = _ms(t0)
    return {"ok": True, "outcome": "ok", "detail": "Conexión TCP abierta y cerrada sin enviar datos",
            "latency_ms": lat, "link": link}


def dns_resolve(host: str, timeout: float, interfaces: Optional[Interfaces] = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as e:
        outcome, detail = _classify(e)
        return {"ok": False, "outcome": outcome, "detail": detail, "latency_ms": {"total": _ms(t0)}, "link": None}
    addrs = sorted({i[4][0] for i in infos})
    return {"ok": True, "outcome": "ok", "detail": "Resuelto con el DNS configurado en el equipo",
            "latency_ms": {"dns": _ms(t0), "total": _ms(t0)}, "dns": {"host": host, "addresses": addrs[:16]}, "link": None}


def http_query(url: str, method: str, timeout: float, return_body_bytes: int = 0,
               interfaces: Optional[Interfaces] = None, ssl_context: Optional[ssl.SSLContext] = None,
               source_ip: Optional[str] = None, authorization: Optional[str] = None) -> dict[str, Any]:
    if method not in ("GET", "HEAD"):
        raise ValueError("Solo GET o HEAD")
    u = urlsplit(url)
    tls = u.scheme == "https"
    port = u.port or (443 if tls else 80)
    host = u.hostname or ""
    t0 = time.perf_counter()
    lat: dict[str, float] = {}
    link = link_evidence(None, None, interfaces)
    sock: Optional[socket.socket] = None
    try:
        sock, lat = _open(host, port, timeout, source_ip)
        link = link_evidence(sock.getsockname()[0], sock.getpeername()[:2], interfaces)
        if tls:
            t1 = time.perf_counter()
            sock = (ssl_context or ssl.create_default_context()).wrap_socket(sock, server_hostname=host)
            lat["tls"] = _ms(t1)
        hc = http.client.HTTPConnection(host, port, timeout=timeout)
        hc.sock = sock
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        default = port == (443 if tls else 80)
        t2 = time.perf_counter()
        hc.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        hc.putheader("Host", host if default else f"{host}:{port}")
        hc.putheader("User-Agent", USER_AGENT)
        hc.putheader("Accept", "*/*")
        hc.putheader("Accept-Encoding", "identity")
        if authorization:       # E29: SOLO la firma de salud (caduca en 2 min), nunca un secreto ni una cookie
            hc.putheader("Authorization", authorization)
        hc.putheader("Connection", "close")
        hc.endheaders()
        r = hc.getresponse()
        lat["first_byte"] = _ms(t2)
        body = b"" if method == "HEAD" else r.read(MAX_READ + 1)
    except (OSError, http.client.HTTPException) as e:
        outcome, detail = _classify(e)
        lat["total"] = _ms(t0)
        return {"ok": False, "outcome": outcome, "detail": detail, "latency_ms": lat, "link": link}
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    lat["total"] = _ms(t0)
    truncated = len(body) > MAX_READ
    body = body[:MAX_READ]
    status = r.status
    http_info: dict[str, Any] = {
        "method": method, "status": status, "reason": r.reason,
        "content_type": r.getheader("Content-Type"),
        "bytes_read": len(body), "sha256": hashlib.sha256(body).hexdigest() if method == "GET" else None,
        "truncated": truncated,
        "location": r.getheader("Location") if 300 <= status < 400 else None,
        "retry_after": r.getheader("Retry-After") if status in BLOCK_STATUSES or status == 503 else None,
        "redirect_followed": False,
    }
    if return_body_bytes and method == "GET":
        http_info["body_prefix"] = body[:return_body_bytes].decode("utf-8", "replace")
    observed = _valid_ip(r.getheader("X-Cauce-Observed-Ip"))
    if observed:
        apply_egress(link, observed, "target_header",
                     "IP vista por el propio destino en esta misma conexión (cabecera X-Cauce-Observed-Ip).")
    if status in BLOCK_STATUSES:
        outcome, detail = "blocked_by_target", f"El destino respondió {status}: no se reintenta ni se cambia de conexión"
    elif status == 401 and authorization:
        # E29: el servicio rechazó NUESTRA firma (credencial revocada, desfasada o reloj desajustado). No es una pérdida de
        # internet: la conexión funcionó. Se trata como restricción del servicio, nunca como motivo de conmutar.
        outcome, detail = "rejected_by_service", "El servicio propio rechazó la firma (401): no es una pérdida de conexión"
    elif 200 <= status < 400:
        outcome, detail = "ok", "Respuesta recibida"
    else:
        outcome, detail = "http_error", f"El destino respondió {status}"
    return {"ok": outcome == "ok", "outcome": outcome, "detail": detail, "latency_ms": lat, "http": http_info, "link": link}


def egress_lookup(url: str, timeout: float, interfaces: Optional[Interfaces] = None,
                  ssl_context: Optional[ssl.SSLContext] = None, source_ip: Optional[str] = None,
                  authorization: Optional[str] = None) -> dict[str, Any]:
    """Pregunta a un servidor PROPIO qué IP ve. Acepta cabecera X-Cauce-Observed-Ip, JSON {"ip": ...} o texto plano."""
    r = http_query(url, "GET", timeout, return_body_bytes=256, interfaces=interfaces, ssl_context=ssl_context,
                   source_ip=source_ip, authorization=authorization)
    out = {"ok": False, "ip": None, "local_ip": r["link"]["local_ip"], "checked_at": round(time.time(), 3),
           "detail": r["detail"]}
    if r["outcome"] != "ok":
        return out
    ip = r["link"]["egress_ip"]
    if not ip:
        text = r["http"].get("body_prefix", "")
        try:
            data = json.loads(text)
            ip = _valid_ip(data.get("ip")) if isinstance(data, dict) else None
        except ValueError:
            ip = _valid_ip(text)
    if not ip:
        out["detail"] = "El servidor propio respondió, pero sin una IP reconocible"
        return out
    out.update(ok=True, ip=ip, detail="IP informada por el servidor propio")
    return out


def system_interfaces() -> list[dict[str, Any]]:
    """Interfaces del equipo según la detección del motor (solo lectura)."""
    from ..discovery import default_provider
    out = []
    for c in default_provider().discover():
        out.append({"name": c.name, "description": c.description, "kind": getattr(c.kind, "value", str(c.kind)),
                    "ips": list(c.ipv4), "gateway": c.gateway,
                    # E27: solo para reconocer la conexión declarada en links[].match.mac; /info no la publica
                    "mac": getattr(c, "mac", None)})
    return out
