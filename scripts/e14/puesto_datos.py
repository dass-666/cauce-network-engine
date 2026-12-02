"""Cauce E14 · respaldo y restauración de los datos del puesto Forms AISLADO, hechos COMO la cuenta restringida.

Forms aislado protege su carpeta de datos para su propia identidad (`cauce_conector`): la cuenta de Monitor no puede
leerla ni escribirla, y así debe seguir. Antes, el respaldo de E14 recorría esa carpeta como Monitor: lo que no podía
leer lo omitía EN SILENCIO (el registro de operaciones de Forms no entraba en el respaldo). Ahora:

- exportar: un proceso lanzado como la cuenta (el mismo lanzador de Monitor: CreateProcessWithLogonW + Job) empaqueta
  su carpeta en un ZIP y lo devuelve por la salida estándar. Nunca incluye la credencial de Network Engine ni temporales.
  Si no se puede, el respaldo FALLA y lo dice: no hay respaldos incompletos sin aviso.
- importar: al restaurar, el ZIP vuelve a la carpeta como la cuenta. El registro de operaciones NO retrocede: si ya
  existe uno, se conserva el actual (como en E10/E13).

Uso (con el Python de Monitor de E14):  python puesto_datos.py exportar <zip> | importar <zip>
"""
from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

HOME = Path(os.environ.get("USERPROFILE") or Path.home())
LAB = Path(os.environ.get("CAUCE_E14_LAB") or HOME / "cauce-lab-e14")
sys.path.insert(0, str(LAB / "monitor"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "laboratorio_integrado"))

NO_VIAJAN = ("ne-session.token",)
NO_RETROCEDEN = ("estado/operaciones.json", "estado/operaciones.json.bak", "estado/huella.key", "estado/puesto.json")

EXPORTAR = r'''
import base64,io,json,sys,zipfile
from pathlib import Path
d=Path(sys.argv[1]); no=set(json.loads(sys.argv[2])); b=io.BytesIO(); n=0
with zipfile.ZipFile(b,"w",zipfile.ZIP_DEFLATED) as z:
    for f in sorted(d.rglob("*")):
        rel=f.relative_to(d).as_posix()
        if f.is_file() and rel not in no and not rel.startswith("tmp/"):
            z.write(f,rel); n+=1
print(json.dumps({"archivos":n,"zip":base64.b64encode(b.getvalue()).decode()}))
'''

IMPORTAR = r'''
import base64,io,json,sys,zipfile
from pathlib import Path
d=Path(sys.argv[1]); keep=set(json.loads(sys.argv[2])); z=zipfile.ZipFile(io.BytesIO(base64.b64decode(sys.stdin.read())))
hechos=conservados=0
for n in z.namelist():
    if n.startswith("/") or ".." in Path(n).parts:
        raise SystemExit("ruta no admitida: "+n)
    dst=d/n
    if n in keep and dst.exists():
        conservados+=1; continue
    dst.parent.mkdir(parents=True,exist_ok=True); dst.write_bytes(z.read(n)); hechos+=1
print(json.dumps({"restaurados":hechos,"conservados":conservados}))
'''


def _config():
    from monitoreo.autorrelleno import aislamiento_lab as al
    import puesto_aislado as PA
    c = PA.claves()
    cfg = al.leer_config({al.VARIABLE_MODO: al.MODO_CUENTA, al.VARIABLE_CUENTA: PA.CUENTA,
                          al.VARIABLE_CLAVE: str(c / "conector.dpapi"), al.VARIABLE_TRABAJO: str(PA.raiz() / "trabajo"),
                          al.VARIABLE_RED: "1.1.1.1:443"})
    py = PA.raiz() / "forms-e14" / ".venv" / "Scripts" / "python.exe"
    env = al.entorno({"SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"), "PYTHONIOENCODING": "utf-8"}, cfg)
    return al, cfg, py, env, PA.raiz() / "trabajo" / "e14"


def _como_cuenta(codigo: str, args: list[str], entrada: str = "") -> dict:
    al, cfg, py, env, _ = _config()
    cargador = "import json,sys;exec(compile(json.loads(sys.stdin.readline()),'<puesto>','exec'))"
    r = al.fabrica(cfg).lanzar([str(py), "-c", cargador, *args], entrada=json.dumps(codigo) + "\n" + entrada,
                               cwd=str(cfg.trabajo), env=env, plazo_s=120)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError(f"como la cuenta restringida: {r.estado}, {(r.stderr or r.stdout)[-300:]}") from None


def exportar(destino: Path) -> dict:
    *_, carpeta = _config()
    r = _como_cuenta(EXPORTAR, [str(carpeta), json.dumps(list(NO_VIAJAN))])
    destino.write_bytes(base64.b64decode(r["zip"]))
    return {"archivos": r["archivos"], "bytes": destino.stat().st_size}


def importar(origen: Path) -> dict:
    *_, carpeta = _config()
    return _como_cuenta(IMPORTAR, [str(carpeta), json.dumps(list(NO_RETROCEDEN))],
                        base64.b64encode(origen.read_bytes()).decode())


if __name__ == "__main__":
    orden, archivo = sys.argv[1], Path(sys.argv[2])
    try:
        print(json.dumps(exportar(archivo) if orden == "exportar" else importar(archivo), ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"error": f"{type(e).__name__}: {str(e)[:300]}"}, ensure_ascii=False))
        sys.exit(1)
