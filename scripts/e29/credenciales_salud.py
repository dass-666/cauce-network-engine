"""E29 · Credenciales individuales del servicio de salud (se usa SOLO en la MSI de Diego).

  emitir   --id casa-x-g1 --domicilio "Casa X" --autorizacion "<referencia escrita>" --salida D:\\entrega\\casa-x-g1.json
           registra la credencial y escribe el archivo de ENTREGA (id + secreto de ese domicilio) para llevarlo en persona
           (USB cifrada o apagada tras copiar). Nunca por chat, correo ni capturas. Sin --salida se niega a mostrarlo.
  rotar    --id casa-x-g2 --reemplaza casa-x-g1 --domicilio ... --autorizacion ... --salida ...   (la anterior sigue activa
           hasta que se comprueba la nueva; luego «revocar»)
  revocar  --id casa-x-g1          marca la credencial revocada y emite por TUBERÍA la lista para Cloudflare:
           python scripts/e29/credenciales_salud.py --data-dir <...> revocados | npx wrangler secret put SALUD_REVOCADOS
  maestro-emitir    por tubería: npx wrangler secret put SALUD_MAESTRO (una vez; el maestro no sale de la MSI ni de Cloudflare)
  comprobar --id msi-prueba-g1 --url https://<host>/v1/salud      una consulta firmada v2 (solo lectura) con una credencial
           del registro; muestra el código HTTP y si respondió el servicio de salud, nunca el secreto ni la IP
  listar   estado de cada credencial (sin secretos)

No habla con Cloudflare, no abre puertos y no contacta a ningún domicilio.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import time  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402

from cauce import salud_auth  # noqa: E402
from cauce.salud_auth import Registro, SaludAuthError  # noqa: E402

USER_AGENT = "CauceSaludCheck/1.0 (laboratorio propio; solo lectura)"


def consultar_v2(url: str, secreto: str, cred_id: str, timeout: float = 10.0) -> tuple[int, dict, str | None]:
    """Una consulta firmada v2. Devuelve (HTTP, JSON, error). Sin reintentos ni redirecciones."""
    rq = urllib.request.Request(url, headers={"Authorization": salud_auth.firma(secreto, cred_id, "GET"),
                                              "User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(rq, timeout=timeout) as r:
            try:
                return r.status, json.loads(r.read(4096) or b"{}"), None
            except ValueError:
                return r.status, {}, None
    except urllib.error.HTTPError as e:
        return e.code, {}, None
    except OSError as e:
        return 0, {}, type(e).__name__


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="credenciales_salud")
    ap.add_argument("--data-dir", required=True, help="Carpeta de datos de NE en la MSI (nunca la de E14 sin autorización)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("emitir", "rotar"):
        p = sub.add_parser(n)
        p.add_argument("--id", required=True)
        p.add_argument("--domicilio", required=True)
        p.add_argument("--autorizacion", required=True, help="Referencia ESCRITA de la autorización del titular")
        p.add_argument("--salida", help="Archivo de entrega (obligatorio)")
        p.add_argument("--url-servicio", help="https://<host>/v1/salud: viaja en la entrega y no se publica en ningún documento")
        if n == "rotar":
            p.add_argument("--reemplaza", required=True)
    p = sub.add_parser("revocar")
    p.add_argument("--id", required=True)
    sub.add_parser("revocados")
    sub.add_parser("maestro-emitir")
    sub.add_parser("listar")
    p = sub.add_parser("comprobar")
    p.add_argument("--id", required=True)
    p.add_argument("--url", required=True)
    a = ap.parse_args(argv)
    reg = Registro(a.data_dir)
    try:
        if a.cmd in ("emitir", "rotar"):
            if not a.salida:
                print("Se niega a mostrar el secreto: indique --salida <archivo de entrega>.", file=sys.stderr)
                return 2
            if a.cmd == "rotar" and a.reemplaza not in {c["id"] for c in reg.listar()}:
                print("La credencial que se reemplaza no está en el registro.", file=sys.stderr)
                return 2
            if a.url_servicio:
                from cauce.salud_auth import comprobar_url_servicio
                comprobar_url_servicio(a.url_servicio)
            secreto = reg.emitir(a.id, a.domicilio, a.autorizacion, getattr(a, "reemplaza", None))
            fd = os.open(a.salida, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"schema": "cauce.salud.entrega/1", "id": a.id, "domicilio": a.domicilio, "secreto": secreto,
                           **({"url_servicio": a.url_servicio} if a.url_servicio else {})}, fh)
            print(f"Credencial {a.id} emitida para «{a.domicilio}». Entrega en {a.salida} (contiene el secreto: llévela en persona "
                  "y bórrela tras importarla). El secreto no se muestra.")
        elif a.cmd == "revocar":
            reg.marcar(a.id, "revocada")
            print(f"{a.id} marcada como revocada en el registro. Falta publicar la lista: «revocados» por tubería a Cloudflare.")
        elif a.cmd == "revocados":
            if sys.stdout.isatty():
                print("Se niega a escribir en pantalla: use una tubería hacia wrangler secret put SALUD_REVOCADOS.", file=sys.stderr)
                return 2
            sys.stdout.write(",".join(reg.revocados()))
        elif a.cmd == "maestro-emitir":
            if sys.stdout.isatty():
                print("Se niega a escribir en pantalla: use una tubería hacia wrangler secret put SALUD_MAESTRO.", file=sys.stderr)
                return 2
            sys.stdout.write(reg.maestro(crear=True))
        elif a.cmd == "comprobar":
            salud_auth.comprobar_url_servicio(a.url)
            if a.id not in {c["id"] for c in reg.listar()}:
                print("Ese id no está en el registro de esta MSI.", file=sys.stderr)
                return 2
            st, d, err = consultar_v2(a.url, salud_auth.derivar(reg.maestro(), a.id), a.id)
            print(json.dumps({"id": a.id, "http": st, "servicio_de_salud": d.get("schema") == "cauce.salud/1" and d.get("ok") is True,
                              **({"error": err} if err else {})}))
            return 0 if st == 200 else 1
        else:
            for c in reg.listar():
                print(f"{c['id']:<24} {c['estado']:<9} {c['domicilio']}  (autorización: {c['autorizacion']})")
    except SaludAuthError as e:
        print(f"{e.code}: {e.message}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
