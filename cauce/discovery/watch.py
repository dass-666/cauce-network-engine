"""E17 · Avisos del sistema cuando cambian las interfaces (enchufar un teléfono, quitar un cable, conectar Wi‑Fi).

Antes la detección solo se repetía cada ``discovery.refresh_s`` (30 s): un teléfono enchufado por USB tardaba hasta
medio minuto en aparecer y un cable quitado otro tanto en desaparecer. Ahora, en Windows, dos hilos esperan los avisos
de la API IP Helper (``NotifyAddrChange`` y ``NotifyRouteChange``: cambió una dirección IPv4 o una ruta) y el motor
vuelve a detectar en cuanto llega uno (agrupando ráfagas). La detección periódica sigue igual como respaldo.

Solo LEE: las dos llamadas son de notificación, no cambian nada y no necesitan administrador. En otros sistemas el
vigilante no está disponible y se informa así (``available=False``); el motor sigue con la detección periódica.
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Callable, Optional


class SystemChangeWatcher:
    """Llama a ``on_change(origen)`` cada vez que Windows avisa de un cambio de direcciones o rutas IPv4."""

    def __init__(self, on_change: Callable[[str], None], api=None):
        self.on_change = on_change
        self._api = api                       # inyectable en pruebas: objeto con NotifyAddrChange / NotifyRouteChange
        self.available = False
        self.error: Optional[str] = None
        self.signals = 0
        self.last_signal_at: Optional[float] = None
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()

    def _load(self):
        if self._api is not None:
            return self._api
        if sys.platform != "win32":
            raise OSError("solo disponible en Windows")
        import ctypes
        lib = ctypes.windll.iphlpapi
        for name in ("NotifyAddrChange", "NotifyRouteChange"):
            f = getattr(lib, name)
            f.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            f.restype = ctypes.c_ulong
        return lib

    def start(self) -> bool:
        try:
            api = self._load()
        except (OSError, AttributeError) as e:
            self.available, self.error = False, f"{type(e).__name__}: {e}"
            return False
        self.available = True
        for name, origin in (("NotifyAddrChange", "direcciones"), ("NotifyRouteChange", "rutas")):
            fn = getattr(api, name)
            th = threading.Thread(target=self._loop, args=(fn, origin), name=f"cauce-watch-{origin}", daemon=True)
            th.start()
            self._threads.append(th)
        return True

    def _loop(self, fn, origin: str) -> None:
        fails = 0
        while not self._stop.is_set():
            # Con los dos argumentos nulos la llamada BLOQUEA hasta el siguiente cambio y devuelve 0 (NO_ERROR).
            rc = fn(None, None)
            if self._stop.is_set():
                return
            if rc != 0:
                fails += 1
                self.error = f"{origin}: código {rc}"
                if fails >= 5:              # el sistema no deja vigilar: se queda la detección periódica
                    self.available = False
                    return
                time.sleep(1.0)
                continue
            fails = 0
            self.signals += 1
            self.last_signal_at = time.time()
            try:
                self.on_change(origin)
            except Exception:   # noqa: BLE001  (un fallo del motor no debe matar al vigilante)
                pass

    def stop(self) -> None:
        # Los hilos están bloqueados en la llamada del sistema: son daemon y terminan con el proceso.
        self._stop.set()

    def view(self) -> dict:
        return {"available": self.available, "error": self.error, "signals": self.signals,
                "last_signal_at": self.last_signal_at}
