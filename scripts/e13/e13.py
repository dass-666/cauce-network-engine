"""E13 · Laboratorio integral INDEPENDIENTE para la congelación y validación final de Cauce (sin prueba física).

Es el mismo guion de E10 (scripts/e10/e10.py) con OTRA combinación, OTRA carpeta y OTROS puertos, para que E13 no
toque RC2, RC3 ni E10:

- Combinación: scripts/e13/versiones_e13.json (Monitor 1ffbb47 y el Forms fijado para E13).
- Carpeta: %USERPROFILE%\\cauce-lab-e13 (CAUCE_E13_LAB para otra); respaldos en %USERPROFILE%\\cauce-lab-e13-respaldos.
- Clon recomendado de Network Engine: %USERPROFILE%\\Cauce-AI-Center\\cauce-lab-e13\\ne-src, en el commit del informe.
- Puertos +500: Monitor 8600, Forms 9365, Network Engine 9380, portal propio 9370 (RC2 +0, RC3 +100, E10 +200).
- Nunca a la vez que RC2, RC3 o E10: cada orden comprueba que estén paradas.

Órdenes nuevas (las demás son las de e10.py: comprobar | instalar --esperado COMMIT | validar [perfil] |
jornadas [N...] | detener [--forzar] | respaldar | restaurar ZIP | huellas):

  demo     arranca los tres motores (red SIMULADA) y el portal PROPIO de laboratorio y abre Monitor, Forms y el portal
           en el navegador para una demostración con expedientes FICTICIOS. Los deja en marcha hasta «detener».
  detener  además de los tres motores, detiene el portal de la demostración.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent.parent

os.environ.setdefault("CAUCE_E10_VERSIONES", str(AQUI / "versiones_e13.json"))
os.environ.setdefault("CAUCE_E10_DESPLAZAMIENTO", "500")
_home = Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or Path.home())
os.environ.setdefault("CAUCE_E10_LAB", str(Path(os.environ.get("CAUCE_E13_LAB") or _home / "cauce-lab-e13")))
os.environ.setdefault("CAUCE_E10_RESPALDOS", str(_home / "cauce-lab-e13-respaldos"))

sys.path.insert(0, str(RAIZ / "scripts" / "e10"))
import e10 as E  # noqa: E402
sys.path.insert(0, str(RAIZ / "scripts" / "laboratorio_integrado"))
import identidad_proceso as IP  # noqa: E402  (E31.3)
C = E.C

PUERTO_PORTAL = 8870 + E.DESPLAZAMIENTO


def e10_lab_real() -> Path:
    return Path(os.environ.get("CAUCE_E10_LAB_ORIGINAL") or _home / "cauce-lab-e10")


_otras0 = E.otras_paradas


def otras_paradas() -> list[str]:
    """RC2 y RC3 (como E10) y, además, la propia E10: E13 no corre nunca a la vez que otra combinación."""
    err = _otras0()
    o = C.en_uso(e10_lab_real())
    if o:
        err.append(f"E10 está en uso ({e10_lab_real()}: {o.get('quien')}, PID {o.get('pid')}): espera a que termine")
    # Si E10 no está instalada en este equipo, sus puertos no pueden ser de E10: en la MSI el 9080 es de
    # NahimicService (audio de MSI) y bloqueaba la instalación de E13 por un falso positivo.
    ocupados = ([p + 200 for p in C.PUERTOS_RC2 if C.puerto_ocupado(p + 200)]
                if e10_lab_real().exists() else [])
    if ocupados:
        err.append(f"puertos de E10 en uso {ocupados}: detenla antes (DETENER_E10.cmd)")
    e11 = _home / "cauce-lab-e11"
    o = C.en_uso(e11)
    if o:
        err.append(f"E11 está en uso ({e11}: {o.get('quien')}, PID {o.get('pid')}): espera a que termine")
    ocupados = [p + 300 for p in C.PUERTOS_RC2 if C.puerto_ocupado(p + 300)] if e11.exists() else []
    if ocupados:
        err.append(f"E11 está en marcha (puertos {ocupados}): detenla antes con el acceso «Cauce E11», opción 3")
    e12 = _home / "cauce-lab-e12"
    o = C.en_uso(e12)
    if o:
        err.append(f"E12 está en uso ({e12}: {o.get('quien')}, PID {o.get('pid')}): espera a que termine")
    ocupados = [p + 400 for p in C.PUERTOS_RC2 if C.puerto_ocupado(p + 400)] if e12.exists() else []
    if ocupados:
        err.append(f"E12 está en marcha (puertos {ocupados}): detenla antes con el acceso «Cauce E12», opción 2")
    return err


E.otras_paradas = otras_paradas
_huellas0 = E.huellas


def huellas() -> dict:
    h = _huellas0()
    h["e10"] = E.huella(Path(os.environ.get("CAUCE_E10_NE") or _home / "Cauce-AI-Center" / "cauce-lab-e10" / "ne-src"),
                        e10_lab_real())
    return h


E.huellas = huellas


def _pid_portal() -> Path:
    return E.e10_lab() / "portal_demo.pid"


def detener_portal() -> str:
    f = _pid_portal()
    if not f.exists():
        return "sin portal de demostración"
    try:
        pid = int(f.read_text().strip())
    except ValueError:
        IP.olvidar(f)
        return "pid ilegible: borrado"
    # E31.3: solo se termina si se demuestra que ES el portal de esta instalación (identidad registrada al lanzarlo)
    r = IP.terminar(pid, archivo_pid=f, raices=(E.e10_lab(), RAIZ), marcas=("portal_e10",))
    if not r["terminado"] and not r.get("ausente"):
        return f"portal de demostración NO detenido (PID {pid}): {r['motivo']}"
    IP.olvidar(f)
    return f"portal de demostración detenido (PID {pid})" if r["terminado"] else f"portal de demostración: el PID {pid} ya no era suyo ({r['motivo']}); no se tocó"


def url_forms(espera_s: float = 15.0) -> str:
    """Forms E13 escribe su URL con el testigo de sesión (#sesion=…) en su carpeta de datos: sin él, la interfaz no muestra
    valores ni capturas. El fragmento no viaja al servidor ni queda en registros."""
    f = E.e10_lab() / "datos" / "forms" / "estado" / "interfaz_sesion.url"
    fin = time.time() + espera_s
    while time.time() < fin:
        try:
            u = f.read_text("utf-8").strip()
            if u.startswith("http://127.0.0.1:"):
                return u
        except OSError:
            pass
        time.sleep(0.5)
    return f"http://127.0.0.1:{8865 + E.DESPLAZAMIENTO}/"


def demo(abrir: bool = True) -> int:
    err = E.comprobar() + otras_paradas()
    if err:
        for e in err:
            E.decir("ERROR: " + e)
        return 2
    if E.lab_py("al-dia") != 0:
        E.decir("ERROR: el laboratorio E13 no está instalado o no corresponde a este commit: ejecuta INSTALAR_E13.cmd")
        return 2
    if C.puerto_ocupado(PUERTO_PORTAL):
        E.decir(f"ERROR: el puerto {PUERTO_PORTAL} del portal propio está ocupado: DETENER_E13.cmd antes")
        return 2
    lab = E.e10_lab()
    bin_ = "Scripts" if E.WINDOWS else "bin"
    py_f = lab / "forms" / ".venv" / bin_ / ("python.exe" if E.WINDOWS else "python")
    E.decir("E13 · DEMOSTRACIÓN de laboratorio: red SIMULADA, portal PROPIO en 127.0.0.1, expedientes FICTICIOS.")
    rc = E.lab_py("iniciar", "--modo", "simulado", "--no-abrir")
    if rc != 0:
        E.decir("ERROR: no arrancaron los tres motores (ver arriba). Ejecuta DETENER_E13.cmd y vuelve a intentarlo.")
        return 1
    # portal propio de Forms (solo lectura de su código), en su puerto E13; registro dentro de la carpeta E13
    (lab / "informes").mkdir(parents=True, exist_ok=True)
    log = open(lab / "informes" / "portal_demo.log", "ab")
    flags = 0x00000200 if E.WINDOWS else 0          # CREATE_NEW_PROCESS_GROUP: Ctrl+C de esta ventana no lo mata
    p = subprocess.Popen([str(py_f), str(RAIZ / "scripts" / "e10" / "portal_e10.py"), "--forms", str(lab / "forms"),
                          "--port", str(PUERTO_PORTAL),
                          "--registro", str(lab / "informes" / "portal_recepciones.jsonl")], cwd=str(lab / "forms"), stdout=log, stderr=log,
                         creationflags=flags, start_new_session=not E.WINDOWS)
    _pid_portal().write_text(str(p.pid))
    IP.registrar(_pid_portal(), p.pid)          # E31.3: identidad al nacer
    for _ in range(40):
        if C.puerto_ocupado(PUERTO_PORTAL):
            break
        time.sleep(0.5)
    else:
        E.decir(f"ERROR: el portal propio no respondió en {PUERTO_PORTAL}")
        return 1
    urls = {"Monitor (pantalla Red)": f"http://127.0.0.1:{8100 + E.DESPLAZAMIENTO}/#red",
            "Forms (puesto)": url_forms(),
            "Portal propio (trámite ficticio)": f"http://127.0.0.1:{PUERTO_PORTAL}/tramite"}
    E.decir("")
    for k, u in urls.items():
        E.decir(f"  {k}: {u}")
    E.decir("  Usuario de Monitor: admin (menú, opción 4: copia la contraseña al portapapeles otra vez)")
    clave()
    E.decir(f"  Expedientes ficticios para cargar en Forms: {AQUI / 'expedientes_ficticios_demo.csv'}")
    E.decir("  En Forms escriba como formulario la dirección del portal propio de arriba. No use portales externos.")
    E.decir("  Para terminar: DETENER_E13.cmd")
    if abrir:
        import webbrowser
        for u in urls.values():
            webbrowser.open(u)
    return 0


def _monitor(ruta: str, tok: str | None = None, cuerpo=None):
    import urllib.request
    h = {"Content-Type": "application/json"}
    if tok:
        h["Authorization"] = "Bearer " + tok
    req = urllib.request.Request(f"http://127.0.0.1:{8100 + E.DESPLAZAMIENTO}{ruta}", headers=h,
                                 data=None if cuerpo is None else json.dumps(cuerpo).encode())
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"null")


def _clave() -> str:
    try:
        return json.loads((E.e10_lab() / "estado.json").read_text("utf-8")).get("monitor_admin", "")
    except (OSError, ValueError):
        return ""


def clave() -> int:
    """Copia la contraseña del admin de Monitor al portapapeles, sin mostrarla (para no buscarla en estado.json)."""
    c = _clave()
    if not c:
        E.decir("El laboratorio E13 no está instalado todavía.")
        return 2
    if E.WINDOWS:
        subprocess.run(["clip"], input=c.encode("utf-16-le"), check=False)
        E.decir("  Contraseña del usuario «admin» de Monitor copiada al portapapeles: pégala con Ctrl+V. No se muestra aquí.")
    else:
        E.decir("  Solo en Windows se copia al portapapeles; está en estado.json (monitor_admin).")
    return 0


def resumen() -> int:
    """Qué hay pendiente, sin abrir archivos JSON: operaciones de Forms por revisar y lo que recibió el portal propio."""
    lab = E.e10_lab()
    try:
        ops = json.loads((lab / "datos" / "forms" / "estado" / "operaciones.json").read_text("utf-8"))
        ops = ops.get("operaciones", ops) if isinstance(ops, dict) else ops
        ops = list(ops.values()) if isinstance(ops, dict) else list(ops)
        ops = [o for o in ops if isinstance(o, dict)]
    except (OSError, ValueError):
        ops = []
    por: dict = {}
    for o in ops:
        por[o.get("estado", "?")] = por.get(o.get("estado", "?"), 0) + 1
    E.decir(f"Operaciones de Forms registradas: {len(ops)} {por or ''}")
    for o in ops:
        if o.get("estado") == "incierta":
            verificable = "sí" if o.get("token_portal") or o.get("folio") else "no"
            E.decir(f"  NECESITA REVISIÓN: {o.get('id')} · {o.get('motivo')} · creada {o.get('creada')} · "
                    f"acuse verificable: {verificable}")
    f = lab / "informes" / "portal_recepciones.jsonl"
    lineas = [json.loads(x) for x in f.read_text("utf-8").splitlines() if x.strip()] if f.exists() else []
    E.decir(f"Envíos que llegaron al portal propio (desde que se anotan): {len(lineas)}")
    for x in lineas[-10:]:
        folios = ", ".join(x.get("folios") or []) or "sin folio"
        E.decir(f"  {x.get('t')} · {x.get('resultado')} · expediente {x.get('campos', {}).get('expediente')} · {folios}")
    return 0


def fisica_monitor() -> int:
    """E13 · ¿Monitor refleja en tiempo real una pérdida y una recuperación FÍSICAS? (en persona, unos 5 min).

    Arranca el laboratorio con Network Engine en modo REAL (solo observa; solo abre y cierra conexiones TCP a
    github.com:443; no toca rutas ni adaptadores), abre la pantalla Red de Monitor y cronometra cuánto tarda Monitor
    en mostrar el corte y la vuelta del enlace que la persona desconecta. Solo cuenta lo que Monitor muestra DESPUÉS
    de cada aviso. Al terminar deja todo detenido."""
    err = E.comprobar() + otras_paradas()
    if not err and E.lab_py("al-dia") != 0:
        err = ["el laboratorio E13 no está instalado o no corresponde a este commit: INSTALAR_E13.cmd"]
    if not err and not E.parada():
        err = ["E13 está en marcha: detenla (opción 2) antes de esta prueba"]
    if err:
        for e in err:
            E.decir("ERROR: " + e)
        return 2
    lab = E.e10_lab()
    sal = lab / "informes" / ("monitor-fisico-" + time.strftime("%Y%m%d-%H%M%S"))
    sal.mkdir(parents=True, exist_ok=True)
    reg: dict = {"tipo": "FÍSICA (enlaces reales; Monitor leyendo a Network Engine en modo real)", "pasos": [], "muestras": []}
    E.decir("E13 · Monitor ante un corte FÍSICO. Antes de seguir: Samsung por USB con «Módem USB» activo y Wi‑Fi encendido.")
    if E.lab_py("iniciar", "--modo", "real", "--objetivo", "github.com:443", "--no-abrir") != 0:
        E.decir("ERROR: no arrancaron los motores en modo real (ver arriba)")
        E.lab_py("detener")
        return 1
    rc = 1
    try:
        tok = (_monitor("/api/auth/login", cuerpo={"username": "admin", "password": _clave()}) or {}).get("token")

        def leer() -> dict:
            r = _monitor("/api/red", tok)
            disp = sorted(i["nombre"] for i in r.get("interfaces") or [] if i.get("disponible"))
            m = {"t": round(time.time(), 1), "origen": r.get("origen_datos"), "disponibles": disp,
                 "internet": r.get("internet"),
                 "eventos": [(e.get("ts"), e.get("tipo"), e.get("evento"), e.get("interfaz")) for e in r.get("eventos") or []]}
            reg["muestras"].append(m)
            return m

        def esperar(cond, limite: float):
            t0 = time.time()
            while time.time() - t0 < limite:
                m = leer()
                if cond(m):
                    return round(time.time() - t0, 1), m
                time.sleep(1.0)
            return None, leer()

        t, base = esperar(lambda m: len(m["disponibles"]) >= 2 and not str(m["origen"]).upper().startswith("SIMUL"), 90)
        reg["origen_datos"] = base["origen"]
        E.decir(f"  Monitor dice que los datos son: {base['origen']} · enlaces disponibles: "
                f"{', '.join(base['disponibles']) or 'ninguno'}")
        if t is None:
            E.decir("  NO SE PUEDE MEDIR: Monitor no ve dos enlaces reales disponibles (¿«Módem USB» activo? ¿Wi‑Fi encendido?).")
            reg["resultado"] = "PENDIENTE: sin dos enlaces reales disponibles en Monitor"
            return 1
        import webbrowser
        webbrowser.open(f"http://127.0.0.1:{8100 + E.DESPLAZAMIENTO}/#red")
        E.decir("  Se abrió la pantalla Red de Monitor (usuario admin).")
        clave()
        input("\n>>> Mira la pantalla Red de Monitor. QUITA AHORA el cable USB del Samsung y pulsa Enter enseguida… ")
        ev0 = set(base["eventos"])
        t, m = esperar(lambda m: len(m["disponibles"]) < len(base["disponibles"]), 120)
        nuevos = [e for e in m["eventos"] if e not in ev0 and e[1] == "perdida"]
        reg["pasos"].append({"paso": "Monitor muestra la pérdida física", "ok": t is not None, "s_desde_enter": t,
                             "quedan_disponibles": m["disponibles"], "eventos_nuevos": nuevos})
        visto = f"en {t} s" if t is not None else "NO se vio en 120 s"
        E.decir(f"  Pérdida en Monitor: {visto} · siguen disponibles: {', '.join(m['disponibles']) or 'ninguno'} · "
                f"eventos nuevos de pérdida: {len(nuevos)}")
        reg["pasos"].append({"paso": "El otro enlace sigue disponible en Monitor", "ok": bool(m["disponibles"])})
        ev1 = set(m["eventos"])
        input("\n>>> VUELVE A CONECTAR el cable, activa «Módem USB» en el teléfono y pulsa Enter enseguida… ")
        t2, m2 = esperar(lambda m: len(m["disponibles"]) >= len(base["disponibles"]), 240)
        rec = [e for e in m2["eventos"] if e not in ev1 and e[1] == "recuperada"]
        reg["pasos"].append({"paso": "Monitor muestra la recuperación física", "ok": t2 is not None, "s_desde_enter": t2,
                             "disponibles": m2["disponibles"], "eventos_nuevos": rec})
        visto = f"en {t2} s" if t2 is not None else "NO se vio en 240 s"
        E.decir(f"  Recuperación en Monitor: {visto} · disponibles: {', '.join(m2['disponibles']) or 'ninguno'}")
        ok = all(p["ok"] for p in reg["pasos"])
        reg["resultado"] = "PASA (FÍSICA)" if ok else "FALLA"
        rc = 0 if ok else 1
        E.decir(f"\nResultado: {reg['resultado']}. Los tiempos cuentan desde que pulsaste Enter (incluyen tu reacción).")
    except (OSError, ValueError, KeyError) as e:
        reg["resultado"] = f"ERROR: {type(e).__name__}: {e}"
        E.decir("ERROR durante la medición: " + reg["resultado"])
    finally:
        (sal / "monitor_fisico.json").write_text(json.dumps(reg, ensure_ascii=False, indent=1), "utf-8")
        E.decir(f"Informe: {sal / 'monitor_fisico.json'}")
        E.lab_py("detener")
    return rc


DEMO_PUBLICA = "https://www.selenium.dev/selenium/web/web-form.html"   # página de prácticas del proyecto Selenium


def _lista_analisis() -> Path:
    """Dominios autorizados SOLO para el análisis de solo lectura. Es un archivo distinto de la lista del puesto Forms
    (que el laboratorio deja siempre vacía): autorizar aquí un dominio NO permite rellenar ni enviar en él."""
    f = E.e10_lab() / "datos" / "analisis" / "dominios_autorizados.json"
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"_comentario": "Solo para ANALIZAR (lectura). Añade un dominio únicamente si su dueño lo "
                                 "permite expresamente. 127.0.0.1 y localhost siempre valen.",
                                 "allowed_hosts": ["selenium.dev"]}, ensure_ascii=False, indent=1), "utf-8")
    return f


def _dominios() -> list[str]:
    try:
        return [str(h).lower() for h in json.loads(_lista_analisis().read_text("utf-8")).get("allowed_hosts", [])]
    except (OSError, ValueError):
        return []


def _permitido(host: str) -> bool:
    return host in ("127.0.0.1", "localhost") or any(host == h or host.endswith("." + h) for h in _dominios())


def autorizar_dominio() -> int:
    E.decir("Dominios autorizados para ANALIZAR (solo lectura): " + (", ".join(_dominios()) or "ninguno"))
    E.decir("Añade uno SOLO si el dueño del sitio permite expresamente estas pruebas. No habilita rellenar ni enviar.")
    d = input("Dominio a autorizar (p. ej. ejemplo.org), o Enter para no cambiar nada: ").strip().lower()
    if not d:
        return 0
    import re
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", d):
        E.decir("No es un dominio válido (sin http://, sin rutas, sin comodines). No se cambió nada.")
        return 2
    if input(f"Escribe AUTORIZO para confirmar que tienes permiso expreso sobre «{d}»: ").strip() != "AUTORIZO":
        E.decir("No se cambió nada.")
        return 2
    f = _lista_analisis()
    datos = json.loads(f.read_text("utf-8"))
    if d not in datos.setdefault("allowed_hosts", []):
        datos["allowed_hosts"].append(d)
        f.write_text(json.dumps(datos, ensure_ascii=False, indent=1), "utf-8")
    E.decir(f"«{d}» autorizado para análisis de solo lectura. Lista: {', '.join(datos['allowed_hosts'])}")
    return 0


def _evaluacion(inf: dict, sal: Path) -> None:
    """Punto 5 de E13: para cada campo, si Forms lo puede rellenar ya, si necesita que una persona configure la
    correspondencia o si lo tiene que hacer siempre una persona. Solo reordena lo que dice el analizador de Forms."""
    solo_persona = ("contraseña", "archivo", "captcha", "uso humano", "intervención humana")
    grupos: dict = {"Compatibles con Forms (se rellenan solos)": [], "Necesitan configuración (elige el dato en la interfaz)": [],
                    "Requieren a una persona siempre": [], "Ignorados (ocultos, deshabilitados o técnicos)": []}
    for c in inf.get("campos") or []:
        nombre = f"{c.get('etiqueta') or c.get('name') or c.get('selector')} [{c.get('categoria')}]" + (" *obligatorio" if c.get("obligatorio") else "")
        d, motivo = c.get("decision"), str(c.get("motivo") or "")
        if d == "automatico":
            grupos["Compatibles con Forms (se rellenan solos)"].append(nombre)
        elif d == "ignorado":
            grupos["Ignorados (ocultos, deshabilitados o técnicos)"].append(nombre)
        elif d == "humano" and any(x in motivo.lower() for x in solo_persona):
            grupos["Requieren a una persona siempre"].append(f"{nombre}: {motivo}")
        else:
            grupos["Necesitan configuración (elige el dato en la interfaz)"].append(f"{nombre}: {motivo}")
    lineas = [f"# Evaluación de {inf.get('url')}", "", f"Solo lectura: {inf.get('solo_lectura')} · envío realizado: {inf.get('envio_realizado')}", ""]
    et = inf.get("etapas") or {}
    if et:
        lineas.append(f"- Varias etapas: {'SÍ' if et.get('varias_etapas') else 'no detectadas'}"
                      + (f" (paso {et.get('paso')} de {et.get('total')})" if et.get("total") else "")
                      + (f"; indicios: {', '.join(map(str, et.get('indicios') or []))}" if et.get("indicios") else "")
                      + ("; SOLO se analizó la etapa visible: hay que analizar cada etapa por separado" if et.get("varias_etapas") else ""))
    ctr = inf.get("controles") or []
    if ctr:
        lineas.append("- Botones y controles (no se pulsó ninguno): " + ", ".join(f"«{c.get('texto')}» [{c.get('tipo')}]" for c in ctr[:12]))
    import re as _re
    ocultos = [str(c.get("name") or c.get("id") or "") for c in inf.get("campos") or [] if c.get("categoria") == "oculto_tecnico"]
    pistas = [n for n in ocultos if _re.search(r"token|nonce|csrf|xsrf|idempot|once|requestverification", n, _re.I)]
    lineas.append("- Protección contra envíos duplicados: " + (
        f"INDICIOS (campos ocultos {', '.join(pistas)}). Un indicio NO es una garantía: hay que confirmarla por escrito con "
        "el dueño del portal o en su entorno de pruebas. Mientras tanto Forms NO envía en este dominio." if pistas else
        "SIN INDICIOS. Sin garantía de idempotencia el envío por Forms queda BLOQUEADO en este dominio (riesgo D1)."))
    for av in inf.get("advertencias") or []:
        lineas.append(f"- Aviso: {av}")
    for f in inf.get("formularios") or []:
        lineas.append(f"- Formulario «{f.get('clave')}»: {f.get('n_campos')} campos, botones de envío: {', '.join(f.get('botones_envio') or []) or 'ninguno'}")
    E.decir("")
    for x in lineas[4:]:
        E.decir("  " + x.lstrip("- "))
    for titulo, campos in grupos.items():
        E.decir(f"  {titulo}: {len(campos)}")
        lineas += ["", f"## {titulo} ({len(campos)})", ""] + [f"- {x}" for x in campos]
        for x in campos:
            E.decir(f"    - {x}")
    (sal / "evaluacion.md").write_text("\n".join(lineas) + "\n", "utf-8")
    E.decir(f"  Evaluación guardada en {sal / 'evaluacion.md'}")


def analizar(url: str | None = None, abrir: bool = True) -> int:
    """Análisis de SOLO LECTURA de una página autorizada con el analizador de Forms (sondeo pasivo: sin clics, sin
    teclas, sin envíos, sin iniciar sesión, sin CAPTCHA). No necesita los motores en marcha."""
    from urllib.parse import urlsplit
    lab = E.e10_lab()
    bin_ = "Scripts" if E.WINDOWS else "bin"
    py_f = lab / "forms" / ".venv" / bin_ / ("python.exe" if E.WINDOWS else "python")
    if not py_f.exists():
        E.decir("ERROR: el laboratorio E13 no está instalado: INSTALAR_E13.cmd")
        return 2
    propio = f"http://127.0.0.1:{PUERTO_PORTAL}/tramite"
    if url is None:
        E.decir("ANÁLISIS DE SOLO LECTURA: Forms abre la página una vez y describe sus campos. No escribe, no pulsa y no envía.")
        E.decir(f"  1 = portal propio ({propio}; necesita Cauce abierto)")
        E.decir(f"  2 = sitio público de demostración ({DEMO_PUBLICA})")
        E.decir("  o escribe la dirección completa de una página de un dominio ya autorizado: " + (", ".join(_dominios()) or "ninguno"))
        url = input("Página a analizar: ").strip()
    url = {"1": propio, "2": DEMO_PUBLICA}.get(url, url)
    partes = urlsplit(url)
    host = (partes.hostname or "").lower()
    if partes.scheme not in ("http", "https") or not host:
        E.decir("ERROR: escribe una dirección completa que empiece por http:// o https://")
        return 2
    if not _permitido(host):
        E.decir(f"BLOQUEADO: «{host}» no está en la lista de dominios autorizados para análisis. No se abrió nada.")
        E.decir("Si su dueño lo permite expresamente, autorízalo primero desde el menú (opción B).")
        return 3
    sal = lab / "informes" / ("analisis-" + time.strftime("%Y%m%d-%H%M%S"))
    env = dict(os.environ)
    env.update({"CAUCE_ALLOWED_HOSTS_FILE": str(_lista_analisis()), "CAUCE_HEADLESS": "1", "PYTHONIOENCODING": "utf-8",
                "PLAYWRIGHT_BROWSERS_PATH": str(lab / "datos" / "ms-playwright"),
                "CAUCE_AUDIT_PATH": str(lab / "datos" / "analisis" / "audit.jsonl")})
    r = subprocess.run([str(py_f), "-m", "cauce_form_connector", "analizar-formulario", "--url", url, "--authorized",
                        "--sondeo", "pasivo", "--salida", str(sal)], cwd=str(lab / "forms"), env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
    for linea in (r.stdout or "").splitlines():
        if not linea.strip().startswith(("informe_json", "perfil", "diagnostico")):
            E.decir("  " + linea)
    if r.returncode != 0 or not (sal / "informe.json").exists():
        E.decir("El análisis no terminó: " + ((r.stderr or r.stdout or "").strip().splitlines() or ["sin detalle"])[-1])
        return 1
    inf = json.loads((sal / "informe.json").read_text("utf-8"))
    E.decir(f"  Solo lectura: {inf.get('solo_lectura')} · envío realizado: {inf.get('envio_realizado')} · "
            f"exige persona (CAPTCHA o similar): {bool((inf.get('bloqueo_humano') or {}).get('blocked'))}")
    _evaluacion(inf, sal)
    if abrir and (sal / "vista_previa.html").exists():
        import webbrowser
        webbrowser.open((sal / "vista_previa.html").as_uri())
        E.decir("  Se abrió la vista previa en el navegador. El informe completo es informe.md en esa carpeta.")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "demo":
        if "--automatica" in argv:
            os.environ["CAUCE_LAB_FORMS_AUTOMATICA"] = "1"
            E.decir("AVISO: se arranca con la modalidad AUTOMÁTICA de Forms DISPONIBLE (no activa). Solo funciona en el "
                    "portal propio; hay que elegirla en Forms y escribir INICIAR AUTOMATICA en cada lote.")
        return demo("--no-abrir" not in argv)
    if argv and argv[0] == "clave":
        return clave()
    if argv and argv[0] == "resumen":
        return resumen()
    if argv and argv[0] == "fisica-monitor":
        return fisica_monitor()
    if argv and argv[0] == "analizar":
        resto = [x for x in argv[1:] if not x.startswith("--")]
        return analizar(resto[0] if resto else None, "--no-abrir" not in argv)
    if argv and argv[0] == "autorizar-dominio":
        return autorizar_dominio()
    if argv and argv[0] == "tunel":
        import continuidad_tunel
        return continuidad_tunel.main(argv[1:])
    if argv and argv[0] == "detener":
        E.decir(detener_portal())
    return E.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
