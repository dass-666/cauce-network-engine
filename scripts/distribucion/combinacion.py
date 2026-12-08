"""E30 · T3 · Comprobación de la COMBINACIÓN EXACTA del manifiesto de distribución (scripts/distribucion/manifiesto.json).

Dos órdenes, ninguna cambia nada del equipo ni de los repositorios:

    python scripts/distribucion/combinacion.py verificar --monitor DIR --forms DIR [--coordinador DIR] [--ne DIR]
        Comprueba, sin ejecutar pruebas: que cada copia está en el commit del manifiesto y sin cambios; que este Network
        Engine contiene la base declarada; que el contrato Forms↔NE (PIN.txt de Forms: commit y huellas) casa con ESTE
        Network Engine; versiones declaradas; Playwright/Chromium de cada motor el declarado; tabla de puertos sin
        coincidencias no declaradas.

    python scripts/distribucion/combinacion.py contratos --monitor DIR --forms DIR --py-monitor PY --py-forms PY
        Ejecuta las pruebas de CONTRATO entre los tres motores (Monitor↔NE y Forms↔NE↔Monitor) contra estas copias.
        Falla si alguna falla, da error o se OMITE: una prueba de contrato omitida no demuestra compatibilidad.

Código de salida: 0 todo bien; 1 algo no casa (se dice qué); 2 uso incorrecto.
Las pruebas anteriores (RC3, E10, E14) siguen en sus flujos, pero NO cuentan como evidencia de esta combinación.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

AQUI = Path(__file__).resolve().parent
NE_RAIZ = AQUI.parents[1]
MANIFIESTO = AQUI / "manifiesto.json"
ESQUEMA = "cauce.distribucion/1"
COMPONENTES = ("monitor", "forms")

# Pruebas de CONTRATO entre motores (todas deben ejecutarse; ninguna puede omitirse)
CONTRATOS = {
    "monitor": ["tests/test_red_lectura.py", "tests/test_red_servicio.py", "tests/test_e8_revisiones.py"],
    "forms": ["tests/test_red_ne_rc3.py", "tests/test_red_ne_e10.py", "tests/test_red_cliente_pin.py",
              "tests/test_compat_monitor.py", "tests/test_integracion_contrato.py"],
}
# Única omisión aceptada, y solo en su plataforma: la prueba necesita SIGSTOP (no existe en Windows) y se EJECUTA en
# el trabajo de Linux de la misma CI. Cualquier otra omisión sigue contando como FALLA. No es una exclusión del contrato.
OMISIONES_DE_PLATAFORMA = {
    "tests.test_red_ne_rc3.test_16_motor_lento_o_congelado_no_retiene_la_accion": ("win32", "SIGSTOP no existe en Windows"),
}


def omision_aceptada(omitida: str, plataforma: str | None = None) -> bool:
    nombre, _, motivo = omitida.partition(": ")
    regla = OMISIONES_DE_PLATAFORMA.get(nombre)
    return bool(regla) and (plataforma or sys.platform) == regla[0] and motivo.startswith(regla[1])


def leer_manifiesto(ruta: Path = MANIFIESTO) -> dict:
    return json.loads(Path(ruta).read_text("utf-8"))


def git(carpeta: Path, *args: str) -> tuple[int, str]:
    try:
        r = subprocess.run(["git", "-C", str(carpeta), *args], capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def _sha_lf(ruta: Path) -> str:
    return hashlib.sha256(ruta.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _valor(ruta: Path, patron: str) -> str | None:
    try:
        m = re.search(patron, ruta.read_text("utf-8"), re.M)
    except OSError:
        return None
    return m.group(1) if m else None


class Informe:
    def __init__(self) -> None:
        self.filas: list[tuple[str, str, str]] = []

    def ok(self, nombre: str, detalle: str = "") -> None:
        self.filas.append(("OK", nombre, detalle))

    def falla(self, nombre: str, detalle: str) -> None:
        self.filas.append(("FALLA", nombre, detalle))

    @property
    def fallos(self) -> list[tuple[str, str, str]]:
        return [f for f in self.filas if f[0] == "FALLA"]

    def imprimir(self) -> None:
        for e, n, d in self.filas:
            print(f"  [{e}] {n}" + (f" — {d}" if d else ""), flush=True)


def validar_esquema(m: dict, inf: Informe) -> None:
    if m.get("esquema") != ESQUEMA:
        inf.falla("esquema del manifiesto", f"se esperaba {ESQUEMA}, hay {m.get('esquema')!r}")
    for c in ("monitor", "forms", "coordinador_nodos"):
        v = m.get(c) or {}
        if not re.fullmatch(r"[0-9a-f]{40}", str(v.get("commit", ""))):
            inf.falla(f"commit de {c}", "no es un commit completo de 40 caracteres")
        if not v.get("repo") or not v.get("version"):
            inf.falla(f"datos de {c}", "faltan repo o versión")
    ne = m.get("network_engine") or {}
    if not re.fullmatch(r"[0-9a-f]{40}", str(ne.get("base", ""))):
        inf.falla("base de Network Engine", "no es un commit completo")
    if not isinstance(m.get("puertos"), dict) or set(m["puertos"]) != {"monitor", "forms", "network_engine",
                                                                         "servidor_laboratorio"}:
        inf.falla("puertos base", "deben ser los cuatro del laboratorio")
    if not inf.fallos:
        inf.ok("esquema del manifiesto", m.get("nombre", ""))


def verificar(m: dict, ne: Path, monitor: Path, forms: Path, coordinador: Path | None = None) -> Informe:
    inf = Informe()
    validar_esquema(m, inf)
    # Network Engine: este repositorio (o el indicado) contiene la base; si el manifiesto fija commit, debe ser ese
    rc, head = git(ne, "rev-parse", "HEAD")
    base = (m.get("network_engine") or {}).get("base", "")
    if rc != 0:
        inf.falla("Network Engine", f"{ne} no es una copia git")
    else:
        fijo = (m.get("network_engine") or {}).get("commit")
        if fijo and head != fijo:
            inf.falla("Network Engine", f"está en {head[:12]} y el manifiesto fija {fijo[:12]}")
        elif git(ne, "merge-base", "--is-ancestor", base, "HEAD")[0] != 0:
            inf.falla("Network Engine", f"{head[:12]} no contiene la base {base[:12]} del manifiesto")
        else:
            inf.ok("Network Engine", f"{head[:12]} contiene la base {base[:12]}")
    # Monitor, Forms y coordinador: commit exacto y sin cambios
    for nombre, carpeta in (("monitor", monitor), ("forms", forms), ("coordinador_nodos", coordinador)):
        if carpeta is None:
            continue
        esperado = (m.get(nombre) or {}).get("commit", "")
        rc, h = git(carpeta, "rev-parse", "HEAD")
        if rc != 0:
            inf.falla(nombre, f"{carpeta} no es una copia git")
        elif h != esperado:
            inf.falla(nombre, f"está en {h[:12]} y el manifiesto fija {esperado[:12]}")
        elif git(carpeta, "status", "--porcelain", "--untracked-files=no")[1]:
            inf.falla(nombre, "tiene cambios sin confirmar")
        else:
            inf.ok(nombre, f"{h[:12]} (commit del manifiesto, sin cambios)")
    # Contrato Forms ↔ Network Engine: PIN.txt de Forms frente a ESTE Network Engine
    pin_txt = forms / "cauce_form_connector" / "red" / "PIN.txt"
    try:
        pin = pin_txt.read_text("utf-8")
    except OSError:
        inf.falla("contrato Forms↔NE", "Forms no trae red/PIN.txt")
    else:
        mc = re.search(r"^commit: ([0-9a-f]{40})$", pin, re.M)
        if not mc:
            inf.falla("contrato Forms↔NE", "PIN.txt sin commit")
        elif git(ne, "merge-base", "--is-ancestor", mc.group(1), "HEAD")[0] != 0:
            inf.falla("contrato Forms↔NE", f"Forms está fijado a {mc.group(1)[:12]}, que no está en este Network Engine")
        else:
            malos = []
            pares = re.findall(r"^sha256 (\S+): ([0-9a-f]{64})$", pin, re.M)
            for ruta, sha in pares:
                f = ne / ruta
                if not f.is_file():
                    malos.append(f"{ruta} no existe")
                elif _sha_lf(f) != sha:
                    malos.append(f"{ruta} cambió")
            if not pares:
                inf.falla("contrato Forms↔NE", "PIN.txt sin huellas")
            elif malos:
                inf.falla("contrato Forms↔NE", "; ".join(malos) + ": revisar la copia de Forms (cliente_ne.py) y su PIN")
            else:
                inf.ok("contrato Forms↔NE", f"PIN {mc.group(1)[:12]}, {len(pares)} huellas iguales en este motor")
    # Versiones declaradas
    for nombre, ruta, patron in (("network_engine", ne / "cauce" / "__init__.py", r'^__version__ = "([^"]+)"'),
                                 ("monitor", monitor / "monitoreo" / "version.py", r'^VERSION = "([^"]+)"'),
                                 ("forms", forms / "pyproject.toml", r'^version = "([^"]+)"')):
        real, esperada = _valor(ruta, patron), (m.get(nombre) or {}).get("version")
        if real != esperada:
            inf.falla(f"versión de {nombre}", f"el código dice {real!r} y el manifiesto {esperada!r}")
        else:
            inf.ok(f"versión de {nombre}", real)
    # Playwright/Chromium: cada motor exactamente en la versión que declara el manifiesto. Forms (requirements.lock) y
    # Monitor (preparar_navegador.py) NO piden hoy la misma revisión: con 1.63.0 Forms se bloquea (ver la nota del
    # manifiesto). Si algún día se unifican, basta con declarar la misma versión en los dos.
    ch = m.get("chromium") or {}
    leidas = {"forms": _valor(forms / "requirements.lock", r"^playwright==([0-9.]+)"),
              "monitor": _valor(monitor / "scripts" / "preparar_navegador.py", r'^VERSION = "([0-9.]+)"')}
    for motor, real in leidas.items():
        decl = (ch.get(motor) or {}).get("playwright")
        if not decl or real != decl:
            inf.falla(f"Playwright/Chromium de {motor}", f"manifiesto {decl!r}, {motor} {real!r}")
        else:
            inf.ok(f"Playwright/Chromium de {motor}", f"{real} (revisión {(ch.get(motor) or {}).get('revision')})")
    # Puertos
    sys.path.insert(0, str(AQUI))
    import puertos as P
    nd = P.no_declaradas()
    if nd:
        inf.falla("tabla de puertos", "; ".join(f"{c['puerto']}: {c['a']} <-> {c['b']}" for c in nd))
    else:
        inf.ok("tabla de puertos", f"{len(P.INSTALACIONES)} instalaciones, sin coincidencias no declaradas")
    return inf


def _junit(ruta: Path) -> dict:
    r = ET.parse(ruta).getroot()
    suites = [r] if r.tag == "testsuite" else list(r.iter("testsuite"))
    tot = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "failures", "errors", "skipped")}
    tot["omitidas"] = [f"{c.get('classname')}.{c.get('name')}: {(c.find('skipped').get('message') or '')[:120]}"
                       for s in suites for c in s.iter("testcase") if c.find("skipped") is not None]
    return tot


def contratos(ne: Path, monitor: Path, forms: Path, py_monitor: str, py_forms: str, salida: Path) -> Informe:
    inf = Informe()
    # pytest corre DENTRO de cada repositorio (cwd): una ruta relativa (p. ej. «--salida resultados» en la CI) dejaría el
    # XML en otra carpeta y el resultado parecería «sin pruebas». Todo se resuelve a absoluto antes de lanzar nada.
    ne, monitor, forms, salida = (Path(x).resolve() for x in (ne, monitor, forms, salida))
    salida.mkdir(parents=True, exist_ok=True)
    limpio = {k: v for k, v in os.environ.items() if not k.startswith(("CAUCE_", "MONITOREO_", "NETWORK_ENGINE_"))}
    corridas = (
        ("monitor", monitor, py_monitor, {"NETWORK_ENGINE_REPO": str(ne)}),
        ("forms", forms, py_forms, {"CAUCE_NE_REPO": str(ne), "CAUCE_MONITOR_REPO": str(monitor),
                                    "MONITOR_REPO": str(monitor)}),
    )
    for nombre, carpeta, py, env in corridas:
        xml = salida / f"contratos_{nombre}.xml"
        cmd = [py, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", f"--junitxml={xml}", *CONTRATOS[nombre]]
        print(f"  … {nombre}: {' '.join(CONTRATOS[nombre])}", flush=True)
        r = subprocess.run(cmd, cwd=str(carpeta), env=limpio | env, capture_output=True, text=True)
        (salida / f"contratos_{nombre}.txt").write_text(r.stdout + r.stderr, "utf-8")
        if not xml.exists():
            inf.falla(f"contratos de {nombre}", f"pytest no produjo resultados (código {r.returncode})")
            continue
        t = _junit(xml)
        de_plataforma = [o for o in t["omitidas"] if omision_aceptada(o)]
        no_aceptadas = [o for o in t["omitidas"] if o not in de_plataforma]
        detalle = f"{t['tests']} pruebas, {t['failures']} fallos, {t['errors']} errores, {t['skipped']} omitidas"
        if de_plataforma:
            detalle += f" ({len(de_plataforma)} solo por plataforma, se ejecutan en Linux)"
        # pytest sale con 0 aunque haya omisiones: el código solo se mira si no hay fallos/errores que ya lo expliquen
        if t["tests"] == 0 or t["failures"] or t["errors"] or no_aceptadas or t["skipped"] > len(t["omitidas"]) \
                or r.returncode != 0:
            inf.falla(f"contratos de {nombre}", detalle + "".join(f"\n      omitida: {o}" for o in no_aceptadas[:10]))
        else:
            inf.ok(f"contratos de {nombre}", detalle + "".join(f"\n      omitida por plataforma: {o}" for o in de_plataforma))
    return inf


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Comprobación de la combinación del manifiesto de distribución")
    sub = ap.add_subparsers(dest="orden", required=True)
    v = sub.add_parser("verificar")
    c = sub.add_parser("contratos")
    for p in (v, c):
        p.add_argument("--manifiesto", default=str(MANIFIESTO))
        p.add_argument("--ne", default=str(NE_RAIZ))
        p.add_argument("--monitor", required=True)
        p.add_argument("--forms", required=True)
        p.add_argument("--json", help="guardar el resultado en este archivo")
    v.add_argument("--coordinador")
    c.add_argument("--py-monitor", default=sys.executable)
    c.add_argument("--py-forms", default=sys.executable)
    c.add_argument("--salida", default="resultados-combinacion")
    a = ap.parse_args(argv)
    m = leer_manifiesto(Path(a.manifiesto))
    print(f"Combinación «{m.get('nombre')}» ({a.manifiesto})")
    if a.orden == "verificar":
        inf = verificar(m, Path(a.ne), Path(a.monitor), Path(a.forms), Path(a.coordinador) if a.coordinador else None)
    else:
        inf = contratos(Path(a.ne), Path(a.monitor), Path(a.forms), a.py_monitor, a.py_forms, Path(a.salida))
    inf.imprimir()
    if a.json:
        Path(a.json).write_text(json.dumps({"orden": a.orden, "combinacion": m.get("nombre"),
                                            "filas": [dict(zip(("estado", "nombre", "detalle"), f)) for f in inf.filas]},
                                           indent=1, ensure_ascii=False), "utf-8")
    print("RESULTADO:", "FALLA" if inf.fallos else "OK")
    return 1 if inf.fallos else 0


if __name__ == "__main__":
    sys.exit(main())
