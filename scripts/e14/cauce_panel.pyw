"""Cauce E14 · Panel de inicio y cierre (una ventana, sin terminal).

Botones: Iniciar, Detener, Abrir Cauce, Copiar contraseña, Diagnóstico, Respaldar. Muestra el estado de los tres motores,
del portal propio y del puesto Forms aislado (con la vigencia de la firma). No decide nada por su cuenta: cada botón
ejecuta la orden correspondiente de e14.py en segundo plano y enseña su salida. No muestra contraseñas ni credenciales.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import scrolledtext, ttk

AQUI = Path(__file__).resolve().parent
PY = Path(sys.executable).with_name("python.exe") if os.name == "nt" else Path(sys.executable)
OCULTA = {"creationflags": 0x08000000} if os.name == "nt" else {}        # CREATE_NO_WINDOW
COLOR = {"ok": "#1a7f37", "mal": "#b42318", "aviso": "#9a6700", "gris": "#57606a"}


def orden(*args, tiempo: float = 1800.0) -> tuple[int, str]:
    env = dict(os.environ, PYTHONIOENCODING="utf-8", CAUCE_LAB_SIN_PAUSA="1")
    try:
        r = subprocess.run([str(PY if PY.exists() else sys.executable), str(AQUI / "e14.py"), *args], cwd=str(AQUI),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=tiempo,
                           stdin=subprocess.DEVNULL, **OCULTA)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "La orden tardó demasiado y se canceló."
    except OSError as e:
        return 1, f"No se pudo ejecutar: {type(e).__name__}"


class Panel:
    def __init__(self, raiz: tk.Tk):
        self.raiz = raiz
        raiz.title("Cauce E14 (candidato) · laboratorio")
        raiz.geometry("760x560")
        raiz.minsize(640, 480)
        self.cola: queue.Queue = queue.Queue()
        self.ocupado = False
        self.situacion: dict = {}
        cab = ttk.Frame(raiz, padding=(12, 10, 12, 4))
        cab.pack(fill="x")
        ttk.Label(cab, text="Cauce", font=("Segoe UI", 18, "bold")).pack(side="left")
        ttk.Label(cab, text="  Network Engine + Monitor + Forms · solo laboratorio, datos ficticios",
                  foreground=COLOR["gris"]).pack(side="left", pady=(8, 0))
        est = ttk.LabelFrame(raiz, text="Estado", padding=10)
        est.pack(fill="x", padx=12, pady=6)
        self.filas: dict[str, tuple[tk.Label, ttk.Label]] = {}
        for i, (clave, titulo) in enumerate((("network_engine", "Network Engine"), ("monitor", "Monitor"), ("forms", "Forms"),
                                             ("portal", "Portal propio"), ("aislado", "Puesto aislado"), ("firma", "Firma"),
                                             ("nodos", "Nodos remotos"), ("paradas", "Paradas"))):
            punto = tk.Label(est, text="●", fg=COLOR["gris"], font=("Segoe UI", 12))
            punto.grid(row=i // 2, column=(i % 2) * 3, sticky="w", padx=(0, 4))
            ttk.Label(est, text=titulo, width=15).grid(row=i // 2, column=(i % 2) * 3 + 1, sticky="w")
            texto = ttk.Label(est, text="…", width=38)
            texto.grid(row=i // 2, column=(i % 2) * 3 + 2, sticky="w", padx=(0, 12))
            self.filas[clave] = (punto, texto)
        bot = ttk.Frame(raiz, padding=(12, 2))
        bot.pack(fill="x")
        self.botones = {}
        for nombre, texto, fn in (("iniciar", "Iniciar Cauce", self.iniciar), ("real", "Iniciar (mediciones reales)", self.iniciar_real),
                                  ("detener", "Detener todo", self.detener),
                                  ("abrir", "Abrir Cauce", self.abrir), ("conex", "Conexiones", self.conexiones), ("clave", "Copiar contraseña", self.clave),
                                  ("diag", "Diagnóstico", self.diagnostico), ("resp", "Respaldar datos", self.respaldar), ("fis", "Prueba física", self.fisica)):
            b = ttk.Button(bot, text=texto, command=fn)
            b.pack(side="left", padx=(0, 6), pady=6)
            self.botones[nombre] = b
        self.aviso = ttk.Label(raiz, text="", foreground=COLOR["aviso"], padding=(12, 0), wraplength=720)
        self.aviso.pack(fill="x")
        self.texto = scrolledtext.ScrolledText(raiz, height=14, font=("Consolas", 9), state="disabled", wrap="word")
        self.texto.pack(fill="both", expand=True, padx=12, pady=(6, 12))
        self.escribir("Panel de Cauce E14. «Iniciar Cauce» arranca los tres motores, los portales propios y abre «Jornada».\n")
        raiz.after(200, self.bombear)
        raiz.after(300, self.refrescar)

    # ------------------------------------------------------------------ utilidades
    def escribir(self, s: str) -> None:
        self.texto.configure(state="normal")
        self.texto.insert("end", s if s.endswith("\n") else s + "\n")
        self.texto.see("end")
        self.texto.configure(state="disabled")

    def fila(self, clave: str, color: str, texto: str) -> None:
        punto, etiqueta = self.filas[clave]
        punto.configure(fg=COLOR[color])
        etiqueta.configure(text=texto[:60])

    def en_segundo_plano(self, titulo: str, *args, despues=None) -> None:
        if self.ocupado:
            return
        self.ocupado = True
        for b in self.botones.values():
            b.state(["disabled"])
        self.escribir(f"\n— {titulo} —")

        def trabajo():
            rc, salida = orden(*args)
            self.cola.put(("fin", rc, salida, despues))
        threading.Thread(target=trabajo, daemon=True).start()

    def bombear(self) -> None:
        try:
            while True:
                tipo, *resto = self.cola.get_nowait()
                if tipo == "fin":
                    rc, salida, despues = resto
                    self.escribir(salida.strip() or "(sin salida)")
                    self.escribir("Hecho." if rc == 0 else f"Terminó con aviso o error (código {rc}). Lee las líneas de arriba.")
                    self.ocupado = False
                    for b in self.botones.values():
                        b.state(["!disabled"])
                    if despues and rc == 0:
                        despues()
                    self.refrescar(una_vez=True)
                elif tipo == "situacion":
                    self.pintar(resto[0])
        except queue.Empty:
            pass
        self.raiz.after(200, self.bombear)

    # ------------------------------------------------------------------ estado
    def refrescar(self, una_vez: bool = False) -> None:
        def trabajo():
            rc, salida = orden("situacion", tiempo=90)
            try:
                self.cola.put(("situacion", json.loads(salida.strip().splitlines()[-1])))
            except (ValueError, IndexError):
                self.cola.put(("situacion", {"error": salida[-200:]}))
        if not self.ocupado or una_vez:
            threading.Thread(target=trabajo, daemon=True).start()
        if not una_vez:
            self.raiz.after(8000, self.refrescar)

    def pintar(self, s: dict) -> None:
        self.situacion = s
        if s.get("error"):
            self.aviso.configure(text="No se pudo leer el estado: " + s["error"])
            return
        lab = s.get("lab") or {}
        if not s.get("instalado"):
            for k in self.filas:
                self.fila(k, "gris", "sin instalar")
            self.aviso.configure(text="E14 no está instalada: ejecuta INSTALAR_E14.cmd (una vez).")
            return
        mot = lab.get("motores") or {}
        for k in ("network_engine", "monitor", "forms"):
            m = mot.get(k) or {}
            self.fila(k, "ok" if m.get("en_marcha") else "gris", (f"en marcha · puerto {m.get('puerto')}" if m.get("en_marcha") else "detenido"))
        p = s.get("portal") or {}
        self.fila("portal", "ok" if p.get("en_marcha") else "gris", f"en marcha · puerto {p.get('puerto')}" if p.get("en_marcha") else "detenido")
        ais = lab.get("aislado") or {}
        avisos = list(s.get("otras") or [])
        if not s.get("aislado"):
            self.fila("aislado", "aviso", "SIN AISLAR (solo datos ficticios)")
            self.fila("firma", "gris", "no aplica")
        else:
            falta = (ais.get("faltantes") or []) + (ais.get("conector") or [])
            puesto = ais.get("puesto") or {}
            if falta:
                self.fila("aislado", "mal", "no disponible")
                avisos += falta
            elif puesto.get("estado") == "ACTIVO":
                self.fila("aislado", "ok", "abierto como la cuenta restringida")
            elif puesto.get("estado") in ("COMPROBANDO", "ARRANCANDO"):
                self.fila("aislado", "aviso", "comprobando y arrancando…")
            else:
                fin = (puesto.get("ultimo_fin") or {}).get("motivo")
                self.fila("aislado", "gris" if fin in (None, "DETENIDO_POR_USUARIO", "MONITOR_SE_APAGA") else "mal",
                          "cerrado" + (f" ({fin})" if fin else ""))
                if puesto.get("puerta") and not str(puesto["puerta"]).startswith("AISLADO"):
                    avisos.append(str(puesto["puerta"]))
            fir = puesto.get("firma") or {}
            if fir.get("valida"):
                dias = fir.get("dias_restantes") or 0
                self.fila("firma", "ok" if dias > 5 else "aviso", f"vigente · {dias} día(s) · {fir.get('firmado_por')}")
            elif fir:
                self.fila("firma", "mal", "NO válida: " + ", ".join(fir.get("fallos") or []))
            else:
                self.fila("firma", "gris", "se comprueba con Monitor en marcha")
        # E30 · T1: el publicador de nodos solo funciona con autorización guardada (e14.py nodos activar)
        aut = s.get("publicador_nodos") or {}
        if aut.get("forzado_apagado"):
            self.fila("nodos", "gris", "apagado forzado")
        elif aut.get("efectivo"):
            self.fila("nodos", "aviso", ("AUTORIZADO · en marcha" if aut.get("en_marcha") else "AUTORIZADO · detenido")
                      + f" ({aut.get('por')})")
        else:
            self.fila("nodos", "ok", "apagado (sin autorización): no contacta nodos")
        # E30 · T7a: paradas inesperadas registradas (la causa no se deduce)
        par = s.get("paradas") or {}
        n = par.get("paradas_inesperadas") or 0
        self.fila("paradas", "aviso" if n else "ok", f"{n} inesperada(s) registradas" if n else "sin paradas inesperadas")
        des = lab.get("desactualizado") or []
        if des:
            avisos.append("La instalación no corresponde a este paquete: " + "; ".join(des))
        self.aviso.configure(text=" · ".join(avisos)[:600])

    # ------------------------------------------------------------------ botones
    def iniciar(self) -> None:
        self.en_segundo_plano("Iniciando Cauce (puede tardar un minuto)", "iniciar", "--no-abrir", despues=self.abrir)

    def iniciar_real(self) -> None:
        self.en_segundo_plano("Iniciando con mediciones REALES de red (Network Engine mide este equipo)", "iniciar", "--no-abrir", "--real",
                              despues=self.abrir)

    def detener(self) -> None:
        self.en_segundo_plano("Deteniendo todo", "detener")

    def abrir(self) -> None:
        rc, salida = orden("urls", tiempo=60)
        try:
            webbrowser.open(next(iter(json.loads(salida.strip().splitlines()[-1]).values())))
            self.escribir("Cauce abierto en «Jornada». Forms se abre desde Cauce (Estado de Cauce → Abrir Forms). Usuario: admin "
                          "(«Copiar contraseña»).")
        except (ValueError, IndexError):
            self.escribir("No se pudieron leer las direcciones. ¿Está iniciada?")

    def conexiones(self) -> None:
        self.en_segundo_plano("Abriendo «Conexiones» (Network Engine)", "conexiones")

    def clave(self) -> None:
        self.en_segundo_plano("Contraseña de Monitor al portapapeles (no se muestra)", "clave")

    def diagnostico(self) -> None:
        self.en_segundo_plano("Diagnóstico del equipo y de la instalación", "diagnostico")

    def fisica(self) -> None:
        """Abre la prueba física de multiconexión en su propia ventana: es interactiva (pide desconectar y reconectar)."""
        import subprocess as sp
        sp.Popen(["cmd.exe", "/c", "start", "Cauce E14 · prueba física", "cmd", "/k", str(AQUI / "FISICA_MONITOR_E14.cmd")], cwd=str(AQUI))
        self.escribir("Se abrió la prueba física (Monitor ante un corte real) en otra ventana. Hazla frente al equipo: "
                      "Samsung por USB con «Módem USB» y Wi‑Fi encendido. Para F6/F7: REPETIR_F6_E14.cmd.")

    def respaldar(self) -> None:
        self.en_segundo_plano("Respaldo de los datos (con todo detenido)", "respaldar")


def main() -> None:
    raiz = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if os.name == "nt" else "clam")
    except tk.TclError:
        pass
    Panel(raiz)
    raiz.mainloop()


if __name__ == "__main__":
    main()
