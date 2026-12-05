"""Diagnóstico de red de la MSI, SOLO LECTURA (E24). No cambia nada: no reinicia adaptadores, no toca controladores,
rutas, DNS, cortafuegos ni Tailscale, y no reinicia Windows.

Uso:  python diagnostico_red_msi.py [--horas 2] [--nodo http://100.100.24.25:8790] [--json salida.json]

Distingue cinco cosas que el 03-12-2026 se mezclaban:
  1. DNS:        ¿se resuelven nombres? (getaddrinfo de varios dominios, con tiempo y familia IPv4/IPv6)
  2. IP:         ¿hay salida por IP sin DNS? (TCP a direcciones IP fijas y a la puerta de enlace)
  3. Controlador: eventos del Wi‑Fi Intel (Netwtw10) y de WLAN-AutoConfig en las últimas N horas
  4. Tailscale:  estado propio y del nodo de Ronaldo, y GET /ping al nodo (sin credencial)
  5. Acceso remoto de Claude: estado del registro de Remote Control y errores de nombres en main.log

Cada bloque acaba en OK / AVISO / FALLA y al final se da un veredicto de qué capa falla.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

HORAS = float(sys.argv[sys.argv.index("--horas") + 1]) if "--horas" in sys.argv else 2.0
NODO = sys.argv[sys.argv.index("--nodo") + 1] if "--nodo" in sys.argv else "http://100.100.24.25:8790"
NOMBRES = ("github.com", "api.anthropic.com", "claude.ai", "login.tailscale.com")
IPS = (("1.1.1.1", 443), ("8.8.8.8", 443), ("140.82.112.3", 443))   # Cloudflare, Google, una IP de GitHub
LOGS = Path(os.environ.get("LOCALAPPDATA", "")) / "Claude" / "logs"
RES: dict[str, dict] = {}


def ps(cmd: str, timeout: float = 60) -> str:
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return r.stdout.strip()


def bloque(nombre: str, estado: str, detalle: dict) -> None:
    RES[nombre] = {"estado": estado, **detalle}
    print(f"[{estado}] {nombre}: " + json.dumps(detalle, ensure_ascii=False)[:600], flush=True)


def dns() -> None:
    out, malos = {}, 0
    for n in NOMBRES:
        t = time.perf_counter()
        try:
            fams = sorted({"v6" if a[0] == socket.AF_INET6 else "v4" for a in socket.getaddrinfo(n, 443, type=socket.SOCK_STREAM)})
            out[n] = {"ok": True, "ms": round((time.perf_counter() - t) * 1000), "familias": fams}
        except OSError as e:
            malos += 1
            out[n] = {"ok": False, "ms": round((time.perf_counter() - t) * 1000), "error": type(e).__name__ + ": " + str(e)[:80]}
    servidores = ps("Get-DnsClientServerAddress | ? { $_.ServerAddresses } | % { $_.InterfaceAlias + ' ' + "
                    "($(if($_.AddressFamily -eq 2){'v4'}else{'v6'})) + ': ' + ($_.ServerAddresses -join ', ') }")
    bloque("1_dns", "OK" if not malos else ("FALLA" if malos == len(NOMBRES) else "AVISO"),
           {"nombres": out, "servidores": servidores.splitlines()})


def ip() -> None:
    out, malos = {}, 0
    gw = ps("(Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Sort-Object RouteMetric | Select-Object -First 1).NextHop")
    for host, port in IPS:
        t = time.perf_counter()
        try:
            socket.create_connection((host, port), timeout=5).close()
            out[f"{host}:{port}"] = {"ok": True, "ms": round((time.perf_counter() - t) * 1000)}
        except OSError as e:
            malos += 1
            out[f"{host}:{port}"] = {"ok": False, "error": type(e).__name__}
    pg = ps(f"Test-Connection -ComputerName {gw} -Count 2 -Quiet") if gw else "sin puerta de enlace"
    enlaces = ps("Get-NetAdapter | ? Status -eq 'Up' | % { $_.Name + ' (' + $_.InterfaceDescription + ', ' + $_.LinkSpeed + ')' }")
    bloque("2_ip", "OK" if not malos else ("FALLA" if malos == len(IPS) else "AVISO"),
           {"tcp_por_ip": out, "puerta_enlace": gw, "ping_puerta": pg, "adaptadores_activos": enlaces.splitlines()})


def controlador() -> None:
    desde = (datetime.now() - timedelta(hours=HORAS)).strftime("%Y-%m-%dT%H:%M:%S")
    q = (f"$d=Get-Date '{desde}'; "
         "$n=@(Get-WinEvent -FilterHashtable @{LogName='System';ProviderName='Netwtw10';StartTime=$d} -EA SilentlyContinue); "
         "$w=@(Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-WLAN-AutoConfig/Operational';Id=8003,11006;StartTime=$d} -EA SilentlyContinue); "
         "[pscustomobject]@{roams_7003=@($n|?{$_.Id -eq 7003}).Count; errores_5002_5005=@($n|?{$_.Id -in 5002,5005}).Count; "
         "desconexiones_8003=@($w|?{$_.Id -eq 8003}).Count; claves_11006=@($w|?{$_.Id -eq 11006}).Count; "
         "ultima_desconexion=\"$(($w|?{$_.Id -eq 8003}|Select-Object -First 1).TimeCreated.ToString('s'))\"} | ConvertTo-Json -Compress")
    try:
        d = json.loads(ps(q) or "{}")
    except ValueError:
        d = {}
    wifi = ps("netsh wlan show interfaces")
    m = {k: (re.search(rf"^\s*{k}\s*:\s*(.+)$", wifi, re.M) or [None, None])[1] for k in ("Estado", "SSID", "Banda", "Tipo de radio", "Señal")}
    horas = max(HORAS, 0.1)
    malo = d.get("errores_5002_5005", 0) > 0 or d.get("desconexiones_8003", 0) / horas > 3 or d.get("roams_7003", 0) / horas > 30
    bloque("3_controlador_wifi", "AVISO" if malo else "OK", {"ultimas_horas": HORAS, **d, "wifi": m,
           "nota": "patrón del 03-12: ~230 roams/h, ~35 desconexiones/h y 5002/5005 horarios"})


def tailscale() -> None:
    try:
        st = json.loads(subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=20).stdout or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        bloque("4_tailscale", "FALLA", {"error": type(e).__name__})
        return
    yo = st.get("Self") or {}
    peers = {p.get("HostName"): p for p in (st.get("Peer") or {}).values()}
    nodo_ip = re.sub(r"^https?://([^:/]+).*$", r"\1", NODO)
    par = next((p for p in peers.values() if nodo_ip in (p.get("TailscaleIPs") or [])), {})
    t = time.perf_counter()
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(NODO + "/node/v1/ping", timeout=10) as r:
            ping = {"ok": r.status == 200, "ms": round((time.perf_counter() - t) * 1000)}
    except OSError as e:
        ping = {"ok": False, "error": type(e).__name__ + ": " + str(e)[:80]}
    estado = "OK" if st.get("BackendState") == "Running" and ping["ok"] else ("AVISO" if st.get("BackendState") == "Running" else "FALLA")
    bloque("4_tailscale", estado, {"backend": st.get("BackendState"), "yo_en_linea": yo.get("Online"),
           "nodo": par.get("HostName"), "nodo_en_linea": par.get("Online"), "ruta_nodo": par.get("CurAddr") or ("DERP " + str(par.get("Relay")) if par else None),
           "ping_nodo": ping})


def acceso_remoto() -> None:
    rc, mn = LOGS / "remote-control.log", LOGS / "main.log"
    limite = (datetime.now() - timedelta(hours=HORAS)).strftime("%Y-%m-%d %H:%M:%S")
    ultimo_estado, errores, sondeos = None, 0, 0
    try:
        for ln in rc.read_text("utf-8", errors="replace").splitlines()[-20000:]:
            if ln[:19] < limite:
                continue
            if "state " in ln and "→" in ln:
                ultimo_estado = ln[:19] + " " + ln.split("state ", 1)[1][:60]
            if "poll error" in ln:
                errores += 1
            if "poll recovered" in ln or "poll error" in ln:
                sondeos += 1
    except OSError:
        ultimo_estado = "sin registro de Remote Control"
    nombres = 0
    try:
        nombres = sum(1 for ln in mn.read_text("utf-8", errors="replace").splitlines()[-20000:]
                      if ln[:19] >= limite and "ERR_NAME_NOT_RESOLVED" in ln)
    except OSError:
        pass
    malo = (ultimo_estado and "offline" in ultimo_estado.split("→")[-1]) or nombres > 10
    bloque("5_acceso_remoto", "FALLA" if malo else ("AVISO" if errores > 30 else "OK"),
           {"ultimo_cambio_de_estado": ultimo_estado, "errores_de_sondeo": errores, "err_name_not_resolved": nombres})


def veredicto() -> str:
    e = {k: v["estado"] for k, v in RES.items()}
    if e["2_ip"] == "FALLA":
        return "Sin salida por IP: problema de enlace (Wi‑Fi/cable) o del router, no solo de DNS."
    if e["1_dns"] == "FALLA":
        return "Hay salida por IP pero NO se resuelven nombres: fallo de DNS (patrón del 03-12). Tailscale por IP puede seguir funcionando."
    if e["5_acceso_remoto"] == "FALLA":
        return "IP y DNS responden ahora, pero el acceso remoto registró una caída o fallos de nombres en el periodo."
    if e["4_tailscale"] != "OK":
        return "Internet OK, pero Tailscale o el nodo remoto no responden."
    if e["3_controlador_wifi"] != "OK":
        return "Todo responde, pero el controlador del Wi‑Fi muestra el patrón de cortes: conviene cable antes de una sesión larga."
    return "Todo en orden."


def main() -> int:
    print(f"Diagnóstico de red de la MSI (solo lectura) · {datetime.now():%Y-%m-%d %H:%M:%S} · últimas {HORAS:g} h")
    for f in (dns, ip, controlador, tailscale, acceso_remoto):
        try:
            f()
        except Exception as e:  # noqa: BLE001 - un bloque roto no impide el resto
            bloque(f.__name__, "AVISO", {"error": type(e).__name__ + ": " + str(e)[:120]})
    v = veredicto()
    print("\nVEREDICTO: " + v)
    if "--json" in sys.argv:
        Path(sys.argv[sys.argv.index("--json") + 1]).write_text(json.dumps({"cuando": datetime.now().isoformat(timespec="seconds"),
                                                                          "veredicto": v, "bloques": RES}, ensure_ascii=False, indent=1), "utf-8")
    return 0 if v == "Todo en orden." else 1


if __name__ == "__main__":
    raise SystemExit(main())
