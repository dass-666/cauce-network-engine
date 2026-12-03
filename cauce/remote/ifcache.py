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
* Si una renovación falla se conserva la última medición buena (con su edad real) y se informa ``last_error``. Ese
  campo lleva SOLO el tipo de error (p. ej. ``RuntimeError``): el texto de PowerShell puede contener rutas o nombres
  del equipo y ``/info`` lo ve otro equipo. El detalle va, recortado, a ``on_error`` (el agente lo anota en su
  auditoría local, una vez por racha de fallos).
* ``stop()`` pide al hilo que termine y dice si terminó: si una detección está colgada (PowerShell sin responder) el
  hilo, que es «daemon», no impide cerrar el proceso, y su resultado tardío ya no se publica.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

Fetch = Callable[[], list[dict[str, Any]]]
OnError = Callable[[str, str, int], None]      # (tipo, detalle recortado, fallos seguidos)

PENDING, FRESH, STALE, EXPIRED = "pending", "fresh", "stale", "expired"


class InterfaceCache:
    def __init__(self, fetch: Fetch, ttl_s: float = 60.0, max_age_s: float = 300.0, grace_s: float = 30.0,
                 clock: Callable[[], float] = time.time, monotonic: Callable[[], float] = time.monotonic,
                 on_error: Optional[OnError] = None):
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
        self._failures = 0                             # renovaciones fallidas seguidas
        self._on_error = on_error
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
                self._last_error = type(e).__name__          # solo el tipo: el texto puede llevar datos del equipo
                self._last_error_at = self._clock()
                self._refreshing_since = None
                self._failures += 1
                n = self._failures
            self._first.set()
            if self._on_error:
                try:
                    self._on_error(type(e).__name__, str(e)[:300], n)
                except Exception:   # noqa: BLE001 - anotar el fallo tampoco puede tumbar el hilo
                    pass
            return
        done = self._mono()
        if self._stop.is_set():
            return               # medición que terminó después de pedir la parada: no se publica
        with self._lock:
            self._data = data
            self._measured_mono = done
            self._measured_at = self._clock()
            self._refresh_ms = round((done - started) * 1000, 1)
            self._refreshing_since = None
            self._last_error = None
            self._last_error_at = None
            self._failures = 0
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

    def stop(self, timeout_s: float = 2.0) -> bool:
        """Pide la parada y espera como mucho ``timeout_s``. Devuelve True si el hilo terminó (o nunca arrancó)."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=timeout_s)
            return not self._thread.is_alive()
        return True

    # --- lectura (nunca bloquea más que un candado corto) ----------------
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            data, mono, at = self._data, self._measured_mono, self._measured_at
            meta = {"ttl_s": self.ttl_s, "stale_after_s": self.ttl_s + self.grace_s, "max_age_s": self.max_age_s,
                    "refresh_ms": self._refresh_ms,
                    "last_error": self._last_error, "last_error_at": self._last_error_at,
                    "consecutive_failures": self._failures,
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
