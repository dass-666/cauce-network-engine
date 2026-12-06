"""E27.1 · Secreto del servicio de salud propio (scripts/e27/servicio_salud), SIN que aparezca en pantalla ni en registros.

  python scripts/e27/guardar_secreto_salud.py --data-dir <carpeta de datos de NE> --generar
      crea un secreto aleatorio (48 caracteres) y lo guarda cifrado (DPAPI en Windows) como salud_secreto.bin.
  python scripts/e27/guardar_secreto_salud.py --data-dir <...> --emitir | npx wrangler secret put SALUD_SECRETO
      lo pasa POR TUBERÍA a Cloudflare. Si la salida es la pantalla, se niega (no se muestra nunca).
  python scripts/e27/guardar_secreto_salud.py --data-dir <...> --comprobar https://cauce-salud.<sub>.workers.dev/v1/salud
      una consulta firmada; muestra el código, si respondió el servicio de salud y si la IP vista es pública (no la IP).

No instala nada, no abre puertos y no guarda la IP. Usar SOLO con la copia de validación, nunca con E14.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from cauce.continuidad import RUTA_SALUD, SECRETO_SALUD, _salida, firma_salud  # noqa: E402
from cauce.secrets_store import read_secret, write_secret  # noqa: E402


USER_AGENT = "CauceSaludCheck/1.0 (laboratorio propio; solo lectura)"


def construir_peticion(url: str, secreto: str, ahora: int | None = None) -> urllib.request.Request:
    """E28: cliente identificable. Cloudflare rechaza con 403 (error 1010) la firma de navegador por defecto de
    ``Python-urllib``; un User-Agent propio y descriptivo no intenta pasar por un navegador ni elude nada."""
    return urllib.request.Request(url, headers={"Authorization": firma_salud(secreto, "GET", int(ahora or time.time())),
                                                "User-Agent": USER_AGENT, "Accept": "application/json"})


def consultar(url: str, secreto: str, timeout: float = 10.0) -> tuple[int, dict, str | None, str | None]:
    """Una consulta firmada. Devuelve (estado HTTP, JSON, IP vista, error). No sigue redirecciones ni reintenta."""
    try:
        with urllib.request.urlopen(construir_peticion(url, secreto), timeout=timeout) as r:
            st, body, ip = r.status, r.read(), r.headers.get("X-Cauce-Observed-Ip")
    except urllib.error.HTTPError as e:
        st, body, ip = e.code, b"", None
    except OSError as e:
        return 0, {}, None, type(e).__name__
    try:
        d = json.loads(body or b"{}")
    except ValueError:
        d = {}
    return st, d if isinstance(d, dict) else {}, ip, None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--generar", action="store_true")
    g.add_argument("--emitir", action="store_true")
    g.add_argument("--comprobar", metavar="URL")
    ap.add_argument("--reemplazar", action="store_true", help="con --generar: sustituye un secreto existente")
    a = ap.parse_args(argv)
    path = os.path.join(a.data_dir, SECRETO_SALUD)
    if a.generar:
        if os.path.exists(path) and not a.reemplazar:
            print("Ya hay un secreto guardado; use --reemplazar para cambiarlo (rotación).", file=sys.stderr)
            return 2
        os.makedirs(a.data_dir, exist_ok=True)
        write_secret(path, secrets.token_urlsafe(36), atomic=True)
        print(f"Secreto guardado en {path} (no se muestra). Siguiente paso: --emitir por tubería a wrangler.")
        return 0
    try:
        sec = read_secret(path).strip()
    except OSError as e:
        print(f"No hay secreto legible en {path}: {type(e).__name__}", file=sys.stderr)
        return 2
    if a.emitir:
        if sys.stdout.isatty():
            print("Me niego a mostrar el secreto en pantalla: use una tubería (… --emitir | npx wrangler secret put "
                  "SALUD_SECRETO).", file=sys.stderr)
            return 2
        sys.stdout.write(sec)
        return 0
    if not a.comprobar.startswith("https://") or "?" in a.comprobar or "@" in a.comprobar or \
            not a.comprobar.rstrip("/").endswith(RUTA_SALUD):
        print(f"La dirección debe ser https://…{RUTA_SALUD}, sin parámetros ni credenciales.", file=sys.stderr)
        return 2
    st, d, ip, err = consultar(a.comprobar, sec)
    if err:
        print(json.dumps({"ok": False, "error": err}))
        return 1
    res = {"http": st, "servicio_de_salud": d.get("schema") == "cauce.salud/1" and d.get("ok") is True,
           "salida_vista": _salida(ip)}
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["servicio_de_salud"] and res["salida_vista"] == "publica" else 1


if __name__ == "__main__":
    sys.exit(main())
