"""Portal PROPIO de laboratorio para E10: el portal ficticio de Forms (``lab_portal/servidor.py``, solo LECTURA de su
código) con dos añadidos del laboratorio, sin modificar el repositorio de Forms:

1. ``GET /_lab/e10/recibidos``: cada recepción con los campos FICTICIOS que llegaron (para comprobar desde fuera que
   ningún expediente se mezcló con otro: todos los campos de una recepción deben ser los de UNA misma fila).
2. ``POST /_lab/e10/modo {"sin_token": true}``: el portal deja de ser idempotente (cada POST cuenta como trámite nuevo,
   aunque repita token). Sirve para separar lo que protege el SOFTWARE de lo que protege el PORTAL: con un portal real
   sin token de un solo uso, un reintento propio de Chromium o un reenvío serían un duplicado.

Solo 127.0.0.1 y datos ficticios. Uso: python portal_e10.py --forms RUTA_FORMS --port N [--capacidad C --por-minuto M]
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--forms", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--capacidad", type=int, default=100000)
    ap.add_argument("--por-minuto", type=int, default=1000)
    ap.add_argument("--citas", default=None,
                    help="E15: dirección LOCAL del portal de citas de laboratorio; sus páginas /cita se sirven también desde "
                         "aquí (el puerto que ya permite el aislamiento firmado: Forms no necesita otro)")
    ap.add_argument("--externo", default=None,
                    help="E15: dirección LOCAL (127.0.0.1) de un software EXTERNO de laboratorio bajo nuestro control (p. ej. "
                         "Easy!Appointments); sus rutas --externo-rutas se sirven desde este puerto, el único que el "
                         "aislamiento firmado deja alcanzar al Forms aislado. El aislamiento no cambia.")
    ap.add_argument("--externo-rutas", default="/index.php,/assets/,/storage/")
    ap.add_argument("--registro", default=None,
                    help="archivo JSONL donde se anota cada POST recibido (datos FICTICIOS): sobrevive al reinicio")
    a = ap.parse_args()
    sys.path.insert(0, str(Path(a.forms).resolve()))
    from lab_portal import servidor as S

    registro: list[dict] = []
    modo = {"sin_token": False}
    lock = threading.Lock()
    H = S._Handler
    recibir0, get0, post0 = H._recibir, H.do_GET, H.do_POST

    def _recibir(self, raw: bytes) -> None:
        p = self.portal
        form = {k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace")).items()}
        if modo["sin_token"]:
            form["cauce_token_formulario"] = p.emitir()          # portal SIN protección: todo POST es un trámite nuevo
            raw = urlencode(form).encode()
        antes = set(p.recibidos)
        try:
            recibir0(self, raw)
        finally:
            with p.lock:
                nuevos = [t for t in p.recibidos if t not in antes]
            with lock:
                for t in nuevos:
                    registro.append({"folio": p.recibidos[t]["folio"],
                                     "campos": {k: v for k, v in form.items() if k != "cauce_token_formulario"}})
                if a.registro:      # incidencia EXP-11001: sin esto, lo recibido se perdía al detener el portal
                    linea = {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                             "resultado": "recibido" if nuevos else "no_recibido",
                             "folios": [p.recibidos[t]["folio"] for t in nuevos],
                             "con_token": bool(form.get("cauce_token_formulario")),
                             "campos": {k: v for k, v in form.items() if k != "cauce_token_formulario"}}
                    with open(a.registro, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(linea, ensure_ascii=False) + "\n")

    from urllib.parse import urlsplit as _us
    if a.externo and _us(a.externo).hostname not in ("127.0.0.1", "localhost"):
        raise SystemExit("--externo debe ser una dirección de este equipo (127.0.0.1)")
    rutas_ext = tuple(r.strip() for r in a.externo_rutas.split(",") if r.strip())

    def _citas(self, metodo: str) -> bool:
        """E15: reenvía /cita… al portal de citas LOCAL (127.0.0.1), sin seguir redirecciones (sus rutas son relativas).
        Y, con --externo, las rutas del software externo de laboratorio (con el Host de ESTE portal, para que el software
        construya sus enlaces sobre este puerto)."""
        externo = bool(a.externo) and self.path.startswith(rutas_ext)
        if externo:
            base = a.externo
        elif a.citas and (self.path == "/cita" or self.path.startswith(("/cita/", "/cita?"))):
            base = a.citas
        else:
            return False
        import urllib.error
        import urllib.request

        class SinRedireccion(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kw):
                return None
        n = int(self.headers.get("Content-Length") or 0)
        req = urllib.request.Request(base.rstrip("/") + self.path, data=self.rfile.read(n) if n else None, method=metodo)
        for k in ("Content-Type", "Cookie", "Accept", "X-Requested-With"):
            if self.headers.get(k):
                req.add_header(k, self.headers[k])
        if externo and self.headers.get("Authorization") and metodo == "GET":
            # E15: consulta de SOLO LECTURA a la API del software externo (p. ej. verificar una cita): solo en GET
            req.add_header("Authorization", self.headers["Authorization"])
        if externo and self.headers.get("Host"):
            req.add_header("Host", self.headers["Host"])
        abrir = urllib.request.build_opener(urllib.request.ProxyHandler({}), SinRedireccion()).open
        try:
            r = abrir(req, timeout=20)
        except urllib.error.HTTPError as e:
            r = e
        except OSError:
            self.send_response(502)
            self.end_headers()
            self.wfile.write(b"portal de citas no disponible")
            return True
        cuerpo = r.read()
        self.send_response(getattr(r, "status", None) or r.code)
        for k, v in r.headers.items():
            if k.lower() in ("content-type", "set-cookie", "location", "cache-control"):
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)
        return True

    def do_GET(self) -> None:
        if _citas(self, "GET"):
            return None
        if self.path.split("?")[0] == "/_lab/e10/recibidos" and self._local():
            with lock:
                return self._json(200, {"recibidos": list(registro), "sin_token": modo["sin_token"]})
        return get0(self)

    def do_POST(self) -> None:
        if _citas(self, "POST"):
            return None
        if self.path.split("?")[0] == "/_lab/e10/modo" and self._local():
            try:
                body = json.loads(self._cuerpo() or b"{}")
            except ValueError:
                return self._json(400, {"detail": "JSON no válido"})
            modo["sin_token"] = body.get("sin_token") is True
            return self._json(200, dict(modo))
        return post0(self)

    H._recibir, H.do_GET, H.do_POST = _recibir, do_GET, do_POST
    srv = S.ServidorPortal(port=a.port, portal=S.Portal(capacidad=a.capacidad, por_minuto=a.por_minuto))
    srv.iniciar()
    print(f"portal E10 en {srv.url}", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        srv.detener()


if __name__ == "__main__":
    main()
