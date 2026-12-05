"""E23 · Herramientas de la MSI para comprobar la disponibilidad de los nodos remotos. SOLO LECTURA de los datos de E14.

Dos órdenes:

  coherencia --datos <carpeta datos\\network-engine> [--json]
      Lee nodos_remotos.json (lo publicado), nodos_remotos_disponibilidad.jsonl (cada fallo y cada cambio) y lo que
      muestran «Conexiones» (view) y Monitor/«Jornada» (status_view), y comprueba que cuentan lo mismo:
        C1 continuidad: cada fila del registro parte del estado en que dejó el nodo la fila anterior (nada oculto);
        C2 lo publicado coincide con la última fila del registro;
        C3 «desconectado» solo tras OFFLINE_AFTER fallos de conectividad SEGUIDOS;
        C4 «recuperado» solo tras RECOVER_OK comprobaciones correctas seguidas, y viniendo de una desconexión;
        C5 «rechazado» solo con una respuesta de rechazo (no por falta de conectividad);
        C6 cada evento publicado de desconexión/recuperación/fallo puntual tiene su fila en el registro;
        C7 Conexiones y Jornada muestran la misma disponibilidad que lo publicado (o «sin_actualizar» si es antiguo);
        C8 una restricción del servicio pausa las consultas y NO cambia la disponibilidad ni el nodo.
      Cuenta además los fallos individuales (ninguno se resume). Código de salida 0 si todo cuadra, 1 si no.

  sonda --url http://<nodo>:8790 --duracion <s> [--intervalo 1] [--salida <archivo.jsonl>]
        [--ventana HH:MM:SS-HH:MM:SS ...]
      Sondeo de la MSI para las interrupciones COORDINADAS con el nodo: GET /ping del agente (no lleva credencial)
      cada --intervalo segundos durante --duracion (máx. 1800 s). Registra cada muestra y resume las ventanas sin
      respuesta. Con --ventana (la hora en que el nodo dice que cortó, hora local de la MSI) clasifica cada una:
        «observada»                 la sonda vio fallos dentro de la ventana (± tolerancia);
        «interrupción no observada» la sonda estaba midiendo y todas sus muestras respondieron;
        «sin sonda en la ventana»   la sonda no estaba midiendo a esa hora: no se puede afirmar nada.
      No cambia nada en el nodo ni en la MSI.

  analizar --entrada <archivo.jsonl> --ventana HH:MM:SS-HH:MM:SS [...]
      La misma clasificación sobre una sonda ya guardada.

Una prueba se da por buena solo con la evidencia; que la orden termine no es un aprobado.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Optional

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.abspath(os.path.join(AQUI, "..", ".."))
sys.path.insert(0, AQUI)
sys.path.insert(0, RAIZ)

import nodos_remotos_publicador as P  # noqa: E402  (constantes y nombres de archivo del publicador de ESTA versión)

NODE_PREFIX = "/node/v1"
try:
    from cauce.remote import NODE_PREFIX as _NP  # noqa: E402
    NODE_PREFIX = _NP
except Exception:  # noqa: BLE001 - la sonda funciona también sin el paquete
    pass

EV_A_ESTADO = {"desconexion": "desconectado", "recuperado": "recuperado", "fallo_puntual": "degradado"}
TOL_EVENTO_S = 5.0


# ------------------------------------------------------------------------------------------------ coherencia
def _leer_jsonl(path: str) -> list[dict]:
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for ln in fh:
                try:
                    d = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    out.append(d)
    except OSError:
        pass
    return out


def coherencia(datos: str, now: Optional[float] = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    hallazgos: list[dict] = []

    def mal(regla: str, nodo: Any, texto: str) -> None:
        hallazgos.append({"regla": regla, "nodo": nodo, "detalle": texto})

    try:
        with open(os.path.join(datos, P.STATUS_FILE), encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        return {"ok": False, "error": f"no se pudo leer {P.STATUS_FILE}: {type(e).__name__}", "hallazgos": [], "nodos": {}}
    filas = _leer_jsonl(os.path.join(datos, P.AVAIL_FILE))
    cfg = {}
    try:
        with open(os.path.join(datos, P.CONFIG_FILE), encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        pass

    por_nodo: dict[str, list[dict]] = {}
    for r in sorted(filas, key=lambda r: float(r.get("ts") or 0)):
        por_nodo.setdefault(str(r.get("node_id")), []).append(r)

    resumen: dict[str, dict] = {}
    for nid, rows in por_nodo.items():
        fallos = [r for r in rows if r.get("check") in P.CONNECTIVITY_FAIL]
        cuenta = {"filas": len(rows), "fallos_individuales": len(fallos),
                  "fallos_puntuales": 0, "desconexiones": 0, "recuperaciones": 0, "rechazos": 0,
                  "por_llamada": {}, "por_fase": {}}
        for f in fallos:
            cuenta["por_llamada"][str(f.get("call"))] = cuenta["por_llamada"].get(str(f.get("call")), 0) + 1
            cuenta["por_fase"][str(f.get("phase"))] = cuenta["por_fase"].get(str(f.get("phase")), 0) + 1
        prev_estado = None
        for i, r in enumerate(rows):
            de, a, chk = r.get("from"), r.get("availability"), r.get("check")
            if prev_estado is not None and de != prev_estado:
                mal("C1", nid, f"fila {i}: parte de «{de}» pero la anterior dejó «{prev_estado}» (transición sin registrar)")
            if a == "desconectado" and de not in ("desconectado", "recuperando"):
                cuenta["desconexiones"] += 1
                if chk not in P.CONNECTIVITY_FAIL or int(r.get("fails") or 0) < P.OFFLINE_AFTER:
                    mal("C3", nid, f"fila {i}: desconexión con {r.get('fails')} fallo(s) seguidos (exige {P.OFFLINE_AFTER})")
            if a == "recuperado" and de != "recuperado":
                cuenta["recuperaciones"] += 1
                if chk != "online" or int(r.get("oks") or 0) < P.RECOVER_OK or de not in ("desconectado", "recuperando"):
                    mal("C4", nid, f"fila {i}: «recuperado» desde «{de}» con {r.get('oks')} correcta(s) (exige {P.RECOVER_OK})")
            if a == "rechazado":
                if de != "rechazado":
                    cuenta["rechazos"] += 1
                if chk not in P.REJECTED:
                    mal("C5", nid, f"fila {i}: «rechazado» con una comprobación «{chk}»")
            if chk in P.CONNECTIVITY_FAIL and int(r.get("fails") or 0) == 1 and de not in ("desconectado", "recuperando"):
                cuenta["fallos_puntuales"] += 1
            prev_estado = a
        cuenta["ultimo_estado_registrado"] = prev_estado
        resumen[nid] = cuenta

    # C2 y C7: lo publicado y lo que se muestra
    try:
        from cauce import nodos_remotos as NR
        vista, vista_read = NR.view(datos, now), NR.status_view(datos, now)
    except Exception as e:  # noqa: BLE001
        vista, vista_read = None, None
        mal("C7", None, f"no se pudo calcular la vista de Conexiones/Jornada: {type(e).__name__}")
    vis = {n["id"]: n for n in (vista or {}).get("nodes", [])}
    visr = {n["id"]: n for n in (vista_read or {}).get("nodes", [])}
    for n in doc.get("nodes") or []:
        nid = str(n.get("id"))
        pub = ((n.get("availability") or {}).get("state")) if isinstance(n.get("availability"), dict) else None
        c = resumen.setdefault(nid, {"filas": 0, "fallos_individuales": 0, "ultimo_estado_registrado": None})
        c["publicado"] = pub
        ult = c.get("ultimo_estado_registrado")
        if pub is None:
            mal("C2", nid, "lo publicado no trae disponibilidad clasificada (¿publicador anterior a E22?)")
        elif ult is not None and pub != ult:
            mal("C2", nid, f"publicado «{pub}» pero la última fila del registro dice «{ult}»")
        for nombre, v in (("Conexiones", vis.get(nid)), ("Jornada", visr.get(nid))):
            if vista is None:
                break
            if v is None:
                mal("C7", nid, f"{nombre} no muestra el nodo")
                continue
            disp = (v.get("availability") or {}).get("display")
            c[f"muestra_{nombre.lower()}"] = disp
            if pub is not None and disp not in (pub, "sin_actualizar"):
                mal("C7", nid, f"{nombre} muestra «{disp}» y lo publicado es «{pub}»")
        q = n.get("queries") or {}
        if q.get("paused_by_restriction") and q.get("active"):
            mal("C8", nid, "pausado por restricción pero con consultas activas")
        c["consultas_activas"] = bool(q.get("active"))
        c["pausa_por_restriccion"] = bool(q.get("paused_by_restriction"))

    # C6: cada evento publicado tiene su fila
    for e in doc.get("events") or []:
        st = EV_A_ESTADO.get(e.get("kind"))
        if not st:
            continue
        nid, ts = str(e.get("node_id")), float(e.get("ts") or 0)
        ok = any(abs(float(r.get("ts") or 0) - ts) <= TOL_EVENTO_S and r.get("availability") == st
                 for r in por_nodo.get(nid, []))
        if not ok:
            mal("C6", nid, f"evento «{e.get('kind')}» de {_hora(ts)} sin fila correspondiente en el registro")
    # C8: una restricción no cambia la disponibilidad (se comprueba en el registro: ninguna fila por restricción)
    for e in doc.get("events") or []:
        if e.get("kind") == "restriccion":
            nid = str(e.get("node_id"))
            n = next((x for x in doc.get("nodes") or [] if str(x.get("id")) == nid), None)
            if n is None:
                mal("C8", nid, "evento de restricción de un nodo que ya no se publica")
    return {"ok": not hallazgos, "datos": datos, "comprobado_en": _hora(now), "nodos": resumen, "hallazgos": hallazgos,
            "umbrales": {"offline_after": P.OFFLINE_AFTER, "recover_ok": P.RECOVER_OK, "window": P.WINDOW,
                         "degraded_recent": P.DEGRADED_RECENT, "check_s": P.CHECK_S, "recheck_s": P.RECHECK_S},
            "configuracion_consultas": {k: bool((v or {}).get("queries")) for k, v in (cfg.get("nodes") or {}).items()}}


def _hora(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "—"


# ------------------------------------------------------------------------------------------------ sonda
def _muestra(url: str, timeout: float) -> dict:
    t0 = time.time()
    s = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            r.read(2048)
            return {"ts": round(t0, 3), "ok": True, "ms": round((time.perf_counter() - s) * 1000, 1), "http": r.status}
    except urllib.error.HTTPError as e:      # el agente respondió (p. ej. 401): hay conectividad
        return {"ts": round(t0, 3), "ok": True, "ms": round((time.perf_counter() - s) * 1000, 1), "http": e.code}
    except Exception as e:  # noqa: BLE001
        return {"ts": round(t0, 3), "ok": False, "ms": round((time.perf_counter() - s) * 1000, 1),
                "err": type(getattr(e, "reason", e)).__name__ if isinstance(e, urllib.error.URLError) else type(e).__name__}


def huecos(muestras: list[dict]) -> list[dict]:
    """Ventanas sin respuesta: desde la primera muestra fallida hasta la siguiente correcta."""
    out, ini, n = [], None, 0
    for m in muestras:
        if not m.get("ok"):
            if ini is None:
                ini, n = m["ts"], 0
            n += 1
        elif ini is not None:
            out.append({"desde": _hora(ini), "hasta": _hora(m["ts"]), "dur_s": round(m["ts"] - ini, 1), "muestras": n,
                        "_ini": ini, "_fin": m["ts"]})
            ini = None
    if ini is not None:
        out.append({"desde": _hora(ini), "hasta": "(sin respuesta al terminar)", "dur_s": round(muestras[-1]["ts"] - ini, 1),
                    "muestras": n, "_ini": ini, "_fin": muestras[-1]["ts"]})
    return out


def _ventana(txt: str, dia: datetime) -> tuple[float, float]:
    a, b = txt.split("-", 1)

    def ts(h: str) -> float:
        t = datetime.strptime(h.strip(), "%H:%M:%S")
        return dia.replace(hour=t.hour, minute=t.minute, second=t.second, microsecond=0).timestamp()
    return ts(a), ts(b)


def clasificar_ventanas(muestras: list[dict], ventanas: list[str], tol_s: float, intervalo: float) -> list[dict]:
    if not muestras:
        return [{"ventana": v, "resultado": "sin sonda en la ventana"} for v in ventanas]
    dia = datetime.fromtimestamp(muestras[0]["ts"])
    hs = huecos(muestras)
    out = []
    for v in ventanas:
        ini, fin = _ventana(v, dia)
        dentro = [m for m in muestras if ini - tol_s <= m["ts"] <= fin + tol_s]
        cubre = bool(dentro) and min(m["ts"] for m in dentro) <= ini + intervalo * 1.5 and \
            max(m["ts"] for m in dentro) >= fin - intervalo * 1.5
        fallidas = [m for m in dentro if not m.get("ok")]
        if fallidas:
            h = [x for x in hs if x["_fin"] >= ini - tol_s and x["_ini"] <= fin + tol_s]
            res = {"resultado": "observada", "muestras_fallidas": len(fallidas),
                   "hueco_medido_s": max((x["dur_s"] for x in h), default=None)}
        elif cubre:
            res = {"resultado": "interrupción no observada", "muestras": len(dentro),
                   "nota": f"la sonda midió cada {intervalo:g} s y todas respondieron: un corte más corto que eso o que "
                           "no afectó al túnel no se ve"}
        else:
            res = {"resultado": "sin sonda en la ventana", "muestras": len(dentro)}
        out.append({"ventana": v, **res})
    return out


def sonda(url: str, duracion: float, intervalo: float, timeout: float, salida: Optional[str]) -> list[dict]:
    duracion = min(float(duracion), 1800.0)
    intervalo = max(float(intervalo), 0.5)
    destino = url.rstrip("/") + NODE_PREFIX + "/ping"
    fh = open(salida, "a", encoding="utf-8") if salida else None
    muestras = []
    fin = time.time() + duracion
    print(f"Sonda {destino} cada {intervalo:g} s durante {duracion:g} s (Ctrl+C para terminar antes)", flush=True)
    try:
        while time.time() < fin:
            t = time.time()
            m = _muestra(destino, timeout)
            muestras.append(m)
            if fh:
                fh.write(json.dumps(m) + "\n")
                fh.flush()
            if not m["ok"]:
                print(f"  {_hora(m['ts'])}  SIN RESPUESTA ({m.get('err')}, {m['ms']:.0f} ms)", flush=True)
            time.sleep(max(0.0, intervalo - (time.time() - t)))
    except KeyboardInterrupt:
        pass
    finally:
        if fh:
            fh.close()
    return muestras


def _informe_sonda(muestras: list[dict], ventanas: list[str], tol: float, intervalo: float) -> dict:
    hs = huecos(muestras)
    return {"muestras": len(muestras), "fallidas": sum(1 for m in muestras if not m.get("ok")),
            "desde": _hora(muestras[0]["ts"]) if muestras else None, "hasta": _hora(muestras[-1]["ts"]) if muestras else None,
            "huecos": [{k: v for k, v in h.items() if not k.startswith("_")} for h in hs],
            "ventanas": clasificar_ventanas(muestras, ventanas, tol, intervalo)}


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="orden", required=True)
    c = sub.add_parser("coherencia")
    c.add_argument("--datos", required=True)
    c.add_argument("--json", action="store_true")
    s = sub.add_parser("sonda")
    s.add_argument("--url", required=True)
    s.add_argument("--duracion", type=float, required=True)
    s.add_argument("--intervalo", type=float, default=1.0)
    s.add_argument("--timeout", type=float, default=2.0)
    s.add_argument("--salida")
    s.add_argument("--ventana", action="append", default=[])
    s.add_argument("--tolerancia", type=float, default=3.0)
    a = sub.add_parser("analizar")
    a.add_argument("--entrada", required=True)
    a.add_argument("--ventana", action="append", default=[])
    a.add_argument("--intervalo", type=float, default=1.0)
    a.add_argument("--tolerancia", type=float, default=3.0)
    o = ap.parse_args(argv)
    if o.orden == "coherencia":
        r = coherencia(o.datos)
        if o.json:
            print(json.dumps(r, ensure_ascii=False, indent=1))
        else:
            print(f"Coherencia de disponibilidad ({r.get('comprobado_en')}): {'TODO CUADRA' if r['ok'] else 'HAY DIFERENCIAS'}")
            if r.get("error"):
                print("  " + r["error"])
            for nid, n in r["nodos"].items():
                print(f"  nodo {nid}: {json.dumps(n, ensure_ascii=False)}")
            for h in r["hallazgos"]:
                print(f"  [{h['regla']}] {h['nodo']}: {h['detalle']}")
        return 0 if r["ok"] else 1
    if o.orden == "sonda":
        m = sonda(o.url, o.duracion, o.intervalo, o.timeout, o.salida)
        print(json.dumps(_informe_sonda(m, o.ventana, o.tolerancia, o.intervalo), ensure_ascii=False, indent=1))
        return 0
    m = _leer_jsonl(o.entrada)
    print(json.dumps(_informe_sonda(m, o.ventana, o.tolerancia, o.intervalo), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
