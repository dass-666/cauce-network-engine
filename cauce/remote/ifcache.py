"""Caché de la lista de adaptadores del nodo, renovada en segundo plano.

Detectar los adaptadores en Windows lanza PowerShell (Get-NetAdapter y compañía) y tarda de 2 a 7 s. Antes se hacía
dentro de la petición que encontraba la caché vencida, con un candado: ``/info`` y las consultas esperaban esos
segundos y la MSI lo veía como una caída. Ahora:

* Un hilo propio mide al arrancar y luego cada ``ttl_s``. Ninguna petición espera a PowerShell.
* Cada lectura devuelve la medición CON su hora (``measured_at``) y su edad (``age_s``), y un estado:
    - ``pending``: todavía no hay ninguna medición (recién arrancado). Lista vacía.
    - ``fresh``: medida hace como mucho ``ttl_s`` + ``grace_s``.
    - ``stale``: más antigua de lo previsto (la renovación falló o se retrasó), pero dentro de ``max_age_s``:
      se entrega marcada como antigua, nunca como actual.
    - ``expired``: más antigua que ``max_age_s``. NO se entrega (lista vacía): no se atribuye un adaptador con
      datos tan viejos.
* Si una renovación falla se conserva la última medición buena (con su edad real) y se informa ``last_error``.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

Fetch = Callable[[], list[dict[str, Any]]]

PENDING, FRESH, STALE, EXPIRED = "pending", "fresh", "stale", "expired"


class InterfaceCache:
    def __init__(self, fetch: Fetch, ttl_s: float = 60.0, max_age_s: float = 300.0, grace_s: float = 30.0,
                 clock: Callable[[], float] = time.time, monotonic: Callable[[], float] = time.monotonic):
        if max_age_s < ttl_s:
            raise ValueError("max_age_s debe ser >= ttl_s")
        self._fetch = fetch
        self.ttl_s, self.max_age_s, self.grace_s = float(ttl_s), float(max_age_s), float(grace_s)
        self._clock, self._mono = clock, monotonic
        self._lock = threading.Lock()
        self._data: list[dict[str, Any]] = []
        self._measured_at: Optional[float] = None      # hora de reloj (para mostrar)
        self._measured_mono: Optional[float] = None    # reloj monótono (para calcular la edad)
        self._refresh_ms: Optional[float] = None
        self._refreshing_since: Optional[float] = None
        self._last_error: Optional[str] = None
        self._last_error_at: Optional[float] = None
        self._first = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # --- renovación -----------------------------------------------------
    def refresh_now(self) -> None:
        """Mide una vez (la llama el hilo; las pruebas pueden llamarla directamente)."""
        with self._lock:
            self._refreshing_since = self._mono()
        started = self._mono()
        try:
            data = list(self._fetch() or [])
        except Exception as e:   # la detección nunca debe tumbar el agente
            with self._lock:
                self._last_error = f"{type(e).__name__}: {e}"[:300]
                self._last_error_at = self._clock()
                self._refreshing_since = None
            self._first.set()
            return
        done = self._mono()
        with self._lock:
            self._data = data
            self._measured_mono = done
            self._measured_at = self._clock()
            self._refresh_ms = round((done - started) * 1000, 1)
            self._refreshing_since = None
            self._last_error = None
            self._last_error_at = None
        self._first.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.refresh_now()
            self._stop.wait(self.ttl_s)

    def start(self, wait_first_s: float = 0.0) -> "InterfaceCache":
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="cauce-node-ifaces", daemon=True)
            self._thread.start()
        if wait_first_s > 0:
            self._first.wait(wait_first_s)
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    # --- lectura (nunca bloquea más que un candado corto) ----------------
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            data, mono, at = self._data, self._measured_mono, self._measured_at
            meta = {"ttl_s": self.ttl_s, "max_age_s": self.max_age_s, "refresh_ms": self._refresh_ms,
                    "last_error": self._last_error, "last_error_at": self._last_error_at,
                    "refreshing": self._refreshing_since is not None}
            refreshing_since = self._refreshing_since
        now = self._mono()
        if refreshing_since is not None:
            meta["refreshing_for_s"] = round(now - refreshing_since, 1)
        if mono is None:
            return dict(meta, state=PENDING, measured_at=None, age_s=None, interfaces=[])
        age = now - mono
        if age > self.max_age_s:
            state, usable = EXPIRED, []
        elif age > self.ttl_s + self.grace_s:
            state, usable = STALE, data
        else:
            state, usable = FRESH, data
        return dict(meta, state=state, measured_at=round(at, 3), age_s=round(age, 1), interfaces=usable)

    def interfaces(self) -> list[dict[str, Any]]:
        """Solo la lista utilizable (vacía si está pendiente o caducada)."""
        return self.snapshot()["interfaces"]
