"""Configuración del agente remoto: JSON con valores por defecto seguros y validación estricta.

La lista blanca de destinos vive AQUÍ, en el equipo remoto, y solo la cambia quien administra ese equipo.
El coordinador no puede añadir destinos, cabeceras ni cuerpos: solo nombra uno de los ya definidos.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Optional
from urllib.parse import urlsplit

from ..audit import _SECRET_HINTS
from ..config import default_data_dir
from . import DEFAULT_NODE_PORT
from .netcheck import LOOPBACK, is_allowed_peer_address

KINDS = ("http_get", "http_head", "tcp_connect", "dns_resolve")
MAX_TARGETS = 32
MAX_RETURN_BODY = 65536
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")

DEFAULTS: dict[str, Any] = {
    "node_id": None,
    "listen": {"host": LOOPBACK, "port": DEFAULT_NODE_PORT},
    "allowed_peers": [],            # IP (Tailscale) de los coordinadores autorizados; obligatorio fuera de 127.0.0.1
    "targets": {},
    "egress_check": None,           # {"url": "https://servidor-propio/ip"}: servidor PROPIO que devuelve la IP que ve
    "limits": {
        "jobs_per_minute": 30,
        "max_concurrent": 2,
        "min_interval_per_target_s": 5.0,
        "timeout_s": 10.0,
        "block_cooldown_s": 900.0,  # pausa de un destino tras responder 429 o 403: no se insiste
    },
    "data_dir": None,
    # E27 (opcionales; sin ellos el agente se comporta como antes, con una sola salida elegida por Windows)
    "location": None,               # {"id": "casa-ronaldo", "name": "Casa de Ronaldo"}: solo informativo para el coordinador
    "links": None,                  # conexiones físicas del nodo: ver cauce/remote/links.py
    "continuity": {
        "enabled": False,           # conmutar principal -> respaldo ante pérdida CONFIRMADA (solo consultas de la lista)
        "probe_interval_s": 30.0,
        "fail_after": 3,
        "recover_after": 3,
        "hold_s": 30.0,
        "max_age_s": 120.0,
        "restriction_pause_s": 900.0,
    },
}
LINK_ROLES = ("principal", "respaldo", "observacion")
LINK_KINDS = ("ethernet", "wifi", "mobile", "tether", "vpn", "virtual", "simulated", "unknown")
MAX_LINKS = 6


class NodeConfigError(Exception):
    pass


def default_node_data_dir() -> str:
    import os
    return os.path.join(default_data_dir(), "remote-node")


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k != "targets":
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _secret_keys(obj: Any, path: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{path}.{k}" if path else str(k)
            if any(h in str(k).lower() for h in _SECRET_HINTS):
                found.append(p)
            found += _secret_keys(v, p)
    return found


def _check_url(url: Any, where: str) -> str:
    if not isinstance(url, str):
        raise NodeConfigError(f"{where}: falta 'url'")
    u = urlsplit(url)
    if u.scheme not in ("http", "https"):
        raise NodeConfigError(f"{where}: solo http o https")
    if u.username or u.password or "@" in u.netloc:
        raise NodeConfigError(f"{where}: la URL no puede llevar usuario ni contraseña")
    if not u.hostname or not _HOST_RE.match(u.hostname):
        raise NodeConfigError(f"{where}: nombre de equipo inválido")
    if u.fragment:
        raise NodeConfigError(f"{where}: la URL no puede llevar fragmento (#)")
    try:
        u.port
    except ValueError:
        raise NodeConfigError(f"{where}: puerto inválido")
    return url


def _check_firma(f: Any, where: str) -> dict[str, str]:
    """E29: el destino pide firmar con una credencial INDIVIDUAL de salud instalada en este equipo (el secreto no va aquí)."""
    from ..salud_auth import ID_RE
    if not isinstance(f, dict) or set(f) - {"id"} or not ID_RE.match(str(f.get("id") or "")):
        raise NodeConfigError(f"{where}.firma: {{\"id\": \"casa-x-g1\"}} (3-40: minúsculas, dígitos y '-'); el secreto se instala aparte")
    return {"id": f["id"]}


def _check_url_firmada(url: str, where: str) -> None:
    """La firma solo se envía a un servicio de salud propio por HTTPS y a su ruta exacta, sin parámetros."""
    from ..salud_auth import RUTA
    u = urlsplit(url)
    if u.scheme != "https" or u.path != RUTA or u.query or u.fragment:
        raise NodeConfigError(f"{where}: un destino con 'firma' debe ser https://<servicio propio>{RUTA} sin parámetros")


def _check_target(name: str, t: Any) -> dict[str, Any]:
    where = f"targets.{name}"
    if not _NAME_RE.match(name):
        raise NodeConfigError(f"{where}: nombre inválido (2-32 caracteres: minúsculas, dígitos, '-' o '_')")
    if not isinstance(t, dict) or t.get("kind") not in KINDS:
        raise NodeConfigError(f"{where}: 'kind' debe ser uno de {', '.join(KINDS)}")
    kind = t["kind"]
    allowed = {"kind", "note", "links", "service", "firma"}
    out: dict[str, Any] = {"kind": kind, "note": str(t.get("note") or "")[:200]}
    if t.get("links") is not None:
        if not isinstance(t["links"], list) or any(not isinstance(x, str) or not _NAME_RE.match(x) for x in t["links"]):
            raise NodeConfigError(f"{where}: 'links' debe ser una lista de identificadores de conexión")
        out["links"] = list(t["links"])
    if t.get("service") is not None:
        if not isinstance(t["service"], str) or not _NAME_RE.match(t["service"]):
            raise NodeConfigError(f"{where}: 'service' inválido (2-32 caracteres: minúsculas, dígitos, '-' o '_')")
        out["service"] = t["service"]
    if t.get("firma") is not None:
        out["firma"] = _check_firma(t["firma"], where)
        if kind not in ("http_get", "http_head"):
            raise NodeConfigError(f"{where}: 'firma' solo se admite en http_get/http_head")
        if not out.get("service"):
            raise NodeConfigError(f"{where}: un destino con 'firma' debe declarar 'service' (para que se apliquen sus límites)")
    if kind in ("http_get", "http_head"):
        allowed |= {"url", "return_body_bytes"}
        out["url"] = _check_url(t.get("url"), where)
        if out.get("firma"):
            _check_url_firmada(out["url"], where)
        n = t.get("return_body_bytes", 0)
        if not isinstance(n, int) or isinstance(n, bool) or not (0 <= n <= MAX_RETURN_BODY):
            raise NodeConfigError(f"{where}: return_body_bytes entre 0 y {MAX_RETURN_BODY}")
        out["return_body_bytes"] = 0 if kind == "http_head" else n
    elif kind == "tcp_connect":
        allowed |= {"address"}
        host, _, port = str(t.get("address") or "").rpartition(":")
        if not _HOST_RE.match(host) or not port.isdigit() or not (1 <= int(port) <= 65535):
            raise NodeConfigError(f"{where}: 'address' con formato equipo:puerto")
        out["address"] = f"{host}:{int(port)}"
    else:
        allowed |= {"host"}
        if not _HOST_RE.match(str(t.get("host") or "")):
            raise NodeConfigError(f"{where}: 'host' inválido")
        out["host"] = t["host"]
    extra = sorted(set(t) - allowed)
    if extra:
        raise NodeConfigError(f"{where}: campos no admitidos: {', '.join(extra)} "
                              "(no se admiten cabeceras, cuerpos, métodos ni credenciales)")
    return out


def validate(cfg: dict) -> dict:
    bad = _secret_keys(cfg)
    if bad:
        raise NodeConfigError("La configuración no puede contener credenciales en texto plano: " + ", ".join(bad))
    unknown = sorted(set(cfg) - set(DEFAULTS))
    if unknown:
        raise NodeConfigError("Claves desconocidas: " + ", ".join(unknown))
    if not isinstance(cfg.get("node_id"), str) or not _NAME_RE.match(cfg["node_id"]):
        raise NodeConfigError("node_id obligatorio (2-32 caracteres: minúsculas, dígitos, '-' o '_')")
    host = cfg["listen"].get("host")
    port = cfg["listen"].get("port")
    if not isinstance(port, int) or not (1024 <= port <= 65535):
        raise NodeConfigError("listen.port fuera de rango (1024-65535)")
    if host != LOOPBACK and host != "tailscale" and not is_allowed_peer_address(str(host)):
        raise NodeConfigError(f"listen.host no permitido: {host!r}. Solo 127.0.0.1, 'tailscale' o la IP 100.x de Tailscale")
    peers = cfg.get("allowed_peers")
    if not isinstance(peers, list) or any(not isinstance(p, str) or not is_allowed_peer_address(p) for p in peers):
        raise NodeConfigError("allowed_peers: lista de IP de Tailscale (100.x) o 127.0.0.1")
    if host == LOOPBACK:
        cfg["allowed_peers"] = sorted(set(peers) | {LOOPBACK})
    elif not peers:
        raise NodeConfigError("allowed_peers no puede estar vacío al escuchar en Tailscale: indique la IP 100.x de la MSI")
    targets = cfg.get("targets")
    if not isinstance(targets, dict) or not targets:
        raise NodeConfigError("targets: defina al menos un destino propio")
    if len(targets) > MAX_TARGETS:
        raise NodeConfigError(f"targets: máximo {MAX_TARGETS}")
    cfg["targets"] = {name: _check_target(name, t) for name, t in targets.items()}
    eg = cfg.get("egress_check")
    if eg is not None:
        if not isinstance(eg, dict) or set(eg) - {"url", "firma"}:
            raise NodeConfigError("egress_check: solo admite 'url' y 'firma'")
        _check_url(eg.get("url"), "egress_check")
        if eg.get("firma") is not None:
            eg["firma"] = _check_firma(eg["firma"], "egress_check")
            _check_url_firmada(eg["url"], "egress_check")
    lim = cfg["limits"]
    unknown = sorted(set(lim) - set(DEFAULTS["limits"]))
    if unknown:
        raise NodeConfigError("limits: claves desconocidas: " + ", ".join(unknown))
    if not (1 <= int(lim["jobs_per_minute"]) <= 120):
        raise NodeConfigError("limits.jobs_per_minute entre 1 y 120")
    if not (1 <= int(lim["max_concurrent"]) <= 4):
        raise NodeConfigError("limits.max_concurrent entre 1 y 4")
    if not (1.0 <= float(lim["timeout_s"]) <= 30.0):
        raise NodeConfigError("limits.timeout_s entre 1 y 30")
    if float(lim["min_interval_per_target_s"]) < 0 or float(lim["block_cooldown_s"]) < 0:
        raise NodeConfigError("limits: los intervalos no pueden ser negativos")
    _validate_e27(cfg)
    cfg["data_dir"] = cfg.get("data_dir") or default_node_data_dir()
    return cfg


def _validate_e27(cfg: dict) -> None:
    loc = cfg.get("location")
    if loc is not None:
        if not isinstance(loc, dict) or set(loc) - {"id", "name"} or not _NAME_RE.match(str(loc.get("id") or "")):
            raise NodeConfigError("location: {\"id\": \"casa-x\", \"name\": \"...\"} (id 2-32: minúsculas, dígitos, '-' o '_')")
        cfg["location"] = {"id": loc["id"], "name": " ".join(str(loc.get("name") or "").split())[:60]}
    cont = cfg["continuity"]
    unknown = sorted(set(cont) - set(DEFAULTS["continuity"]))
    if unknown:
        raise NodeConfigError("continuity: claves desconocidas: " + ", ".join(unknown))
    if not (5.0 <= float(cont["probe_interval_s"]) <= 600.0):
        raise NodeConfigError("continuity.probe_interval_s entre 5 y 600")
    if not (1 <= int(cont["fail_after"]) <= 10) or not (1 <= int(cont["recover_after"]) <= 10):
        raise NodeConfigError("continuity.fail_after y recover_after entre 1 y 10")
    if float(cont["hold_s"]) < 0 or float(cont["max_age_s"]) < float(cont["probe_interval_s"]):
        raise NodeConfigError("continuity.hold_s >= 0 y max_age_s >= probe_interval_s")
    links = cfg.get("links")
    if links is None:
        if cont.get("enabled"):
            raise NodeConfigError("continuity.enabled exige declarar 'links'")
        for name, t in cfg["targets"].items():
            if t.get("links"):
                raise NodeConfigError(f"targets.{name}.links exige declarar 'links'")
        return
    if not isinstance(links, list) or not (1 <= len(links) <= MAX_LINKS):
        raise NodeConfigError(f"links: lista de 1 a {MAX_LINKS} conexiones")
    out, ids, roles = [], set(), []
    for i, ln in enumerate(links):
        where = f"links[{i}]"
        if not isinstance(ln, dict):
            raise NodeConfigError(f"{where}: se esperaba un objeto")
        extra = sorted(set(ln) - {"id", "name", "role", "provider", "match", "probe"})
        if extra:
            raise NodeConfigError(f"{where}: campos no admitidos: {', '.join(extra)}")
        lid = ln.get("id")
        if not isinstance(lid, str) or not _NAME_RE.match(lid) or lid in ids or lid == "auto":
            raise NodeConfigError(f"{where}: 'id' inválido o repetido")
        ids.add(lid)
        role = ln.get("role", "observacion")
        if role not in LINK_ROLES:
            raise NodeConfigError(f"{where}: 'role' debe ser {', '.join(LINK_ROLES)}")
        roles.append(role)
        m = ln.get("match")
        if not isinstance(m, dict) or not m or set(m) - {"name", "mac", "kind"}:
            raise NodeConfigError(f"{where}: 'match' con 'name' (nombre exacto del adaptador), 'mac' o 'kind'")
        if "kind" in m and m["kind"] not in LINK_KINDS:
            raise NodeConfigError(f"{where}: match.kind debe ser uno de {', '.join(LINK_KINDS)}")
        probe = ln.get("probe")
        t = cfg["targets"].get(probe) if isinstance(probe, str) else None
        if not t or t["kind"] not in ("tcp_connect", "http_get", "http_head"):
            raise NodeConfigError(f"{where}: 'probe' debe nombrar un destino tcp_connect/http_get/http_head de 'targets'")
        out.append({"id": lid, "name": " ".join(str(ln.get("name") or lid).split())[:60], "role": role,
                    # proveedor DECLARADO por quien administra el nodo; nunca se deduce (dos conexiones al mismo router
                    # no son dos proveedores)
                    "provider": " ".join(str(ln.get("provider") or "sin_declarar").split())[:40],
                    "match": {k: str(v)[:80] for k, v in m.items()}, "probe": probe})
    if roles.count("principal") > 1 or roles.count("respaldo") > 1:
        raise NodeConfigError("links: como mucho una conexión 'principal' y una 'respaldo'")
    if cont.get("enabled") and not ("principal" in roles and "respaldo" in roles):
        raise NodeConfigError("continuity.enabled exige una conexión 'principal' y otra 'respaldo'")
    for name, t in cfg["targets"].items():
        bad = [x for x in t.get("links") or [] if x not in ids]
        if bad:
            raise NodeConfigError(f"targets.{name}.links: conexiones no declaradas: {', '.join(bad)}")
    cfg["links"] = out


def load(path: Optional[str] = None, overrides: Optional[dict] = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    if path:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise NodeConfigError("Se esperaba un objeto JSON")
        cfg = _merge(cfg, data)
    if overrides:
        cfg = _merge(cfg, overrides)
    return validate(cfg)
