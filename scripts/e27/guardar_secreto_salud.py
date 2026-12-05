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
    req = urllib.request.Request(a.comprobar, headers={"Authorization": firma_salud(sec, "GET", int(time.time()))})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            st, body, ip = r.status, r.read(), r.headers.get("X-Cauce-Observed-Ip")
    except urllib.error.HTTPError as e:
        st, body, ip = e.code, b"", None
    except OSError as e:
        print(json.dumps({"ok": False, "error": type(e).__name__}))
        return 1
    try:
        d = json.loads(body or b"{}")
    except ValueError:
        d = {}
    res = {"http": st, "servicio_de_salud": d.get("schema") == "cauce.salud/1" and d.get("ok") is True,
           "salida_vista": _salida(ip)}
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["servicio_de_salud"] and res["salida_vista"] == "publica" else 1


if __name__ == "__main__":
    sys.exit(main())
