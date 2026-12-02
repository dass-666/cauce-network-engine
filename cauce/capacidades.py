"""E17 · Qué hace Network Engine DE VERDAD y qué solo simula (inventario con evidencia, para la pantalla «Conexiones»).

Estados:
  real_medida        implementado y comprobado con ejecución real en este equipo (MSI) o en la CI de Windows
  real_sin_hardware  implementado con mecanismo real, pero sin la prueba física que lo demostraría (p. ej. dos ISP)
  simulada           solo existe con el simulador o con transportes ficticios
  no_implementada    no existe (a propósito o pendiente); se dice para que nadie lo dé por hecho
  apagada            existe, pero está desactivada a propósito en modo real

El detalle de cada fila está en docs/CAPACIDADES_REALES.md (misma lista, con la evidencia completa).
"""
from __future__ import annotations

from typing import Any

CAPABILITIES: list[dict[str, str]] = [
    {"id": "deteccion", "nombre": "Detección de interfaces (Wi‑Fi, Ethernet, teléfono USB, Bluetooth, VPN)",
     "estado": "real_medida",
     "evidencia": "Get-NetAdapter/Get-NetIPAddress/Get-NetRoute (solo lectura). En la MSI: Wi‑Fi, Ethernet sin cable, "
                  "Bluetooth y Tailscale. E17 añade bus (PCI/USB/Bluetooth/software) y estado del cable.",
     "falta": "Ver un teléfono real por USB (RNDIS/NCM): reconocido por nombre del controlador y bus USB, sin probar "
              "con un teléfono enchufado en la MSI."},
    {"id": "avisos_sistema", "nombre": "Detección inmediata al enchufar/desenchufar (avisos de Windows)",
     "estado": "real_medida",
     "evidencia": "E17: NotifyAddrChange/NotifyRouteChange (IP Helper) en hilos de espera; la llamada funciona en la "
                  "MSI. La detección periódica (30 s) queda de respaldo.",
     "falta": "Medir el tiempo real al enchufar un teléfono o un cable (acción física)."},
    {"id": "salud", "nombre": "Salud de cada conexión (sondeo TCP enlazado a su IP)",
     "estado": "real_medida",
     "evidencia": "E14 «Iniciar (mediciones reales)»: abre y cierra TCP con github.com:443 por la IP de cada interfaz.",
     "falta": ""},
    {"id": "salida_sistema", "nombre": "Qué interfaz usa Windows hacia un destino (ruta del sistema)",
     "estado": "real_medida",
     "evidencia": "E17: socket UDP «conectado» (no envía paquetes) + getsockname. En la MSI: 1.1.1.1 → Wi‑Fi, "
                  "100.100.100.100 → Tailscale, 127.0.0.1 → local.",
     "falta": ""},
    {"id": "ruta_por_operacion", "nombre": "Ruta propia por operación del motor (lease enlazado a la IP de origen)",
     "estado": "real_sin_hardware",
     "evidencia": "Mecanismo real (bind a la IP de origen + verificación de la IP usada). Probado con sockets reales en "
                  "loopback y con una sola salida a internet.",
     "falta": "Dos salidas a internet reales a la vez (dos proveedores) para demostrar que cada operación sale por la suya."},
    {"id": "conmutacion", "nombre": "Conmutación automática a otra conexión si cae la que se usa",
     "estado": "simulada",
     "evidencia": "Lógica completa y probada con el simulador (escenario de 10 pasos, pruebas unitarias).",
     "falta": "Corte físico con dos enlaces reales (paquete de validación física F1–F12, pendiente de hardware)."},
    {"id": "continuidad", "nombre": "Continuidad: principal y respaldo con consultas seguras a un servicio propio",
     "estado": "real_sin_hardware",
     "evidencia": "E18: rutas del motor empiezan por la principal, pasan al respaldo solo ante pérdida REAL confirmada y "
                  "vuelven tras retorno_s estable; consultas GET verificadas por la IP de origen; 429/403 las detiene. "
                  "Probado con el simulador y con sockets reales en la MSI (una sola salida: Wi‑Fi).",
     "falta": "Un segundo enlace con internet a la vez (cable Ethernet o teléfono por USB) para ver la conmutación real."},
    {"id": "nodo_remoto", "nombre": "Nodo remoto por Tailscale (otro domicilio): consultas a servicios propios",
     "estado": "real_sin_hardware",
     "evidencia": "Probado en la MSI con el nodo «nodo-prueba» de otro equipo: ping, autenticación (401 sin credencial), "
                  "check y consultas a su servicio propio con resultados que llegan del equipo remoto. «Conexiones» "
                  "muestra su disponibilidad y latencia (lo publica el coordinador; este motor no habla con el nodo).",
     "falta": "Salida pública a internet NO verificada: hace falta un servidor propio con IP pública que informe qué IP "
              "ve. Los destinos del nodo de prueba son locales de ese equipo (127.0.0.1)."},
    {"id": "trafico_navegador", "nombre": "Llevar el navegador de Forms por un enlace elegido",
     "estado": "no_implementada",
     "evidencia": "A propósito: el navegador sale por la ruta predeterminada de Windows. El motor solo ATRIBUYE a cada "
                  "sesión el estado de la conexión de la que depende y ahora muestra por cuál sale.",
     "falta": "Exigiría un proxy o un controlador de red: fuera de alcance y con más riesgo."},
    {"id": "sesiones", "nombre": "Seguimiento de las sesiones de Forms (latidos, cortes, revisión humana)",
     "estado": "real_medida",
     "evidencia": "Medido con Forms sin aislar (E10–E13) y con un dueño de prueba en E17: una operación en curso "
                  "durante un corte o un reinicio queda en revisión humana; nunca se reenvía.",
     "falta": "El Forms AISLADO de E14 no se registra en el motor: Monitor (congelado) no le pasa la credencial "
              "de sesión. Hasta cambiar eso, sus envíos no aparecen en esta pantalla."},
    {"id": "continuidad_sesion", "nombre": "Distinguir «volvió la conexión» de «se conservó la sesión»",
     "estado": "real_medida",
     "evidencia": "E17: la sesión solo cuenta como conservada con un latido «ok» de su dueño POSTERIOR a la vuelta. "
                  "Pruebas unitarias + recorrido en navegador.",
     "falta": "Comprobar con un corte físico real de la única conexión de la MSI (cortaría también este control remoto)."},
    {"id": "recuperacion", "nombre": "Recuperación segura: estabilización, incidentes y bloqueo de envíos no idempotentes",
     "estado": "real_medida",
     "evidencia": "E17: fases sin_conexion → estabilizando (20 s sin caídas) → estable; incidentes y diario de tareas "
                  "en disco. Probado con cortes provocados del destino de sondeo (sockets reales) y simulador.",
     "falta": "Corte físico real (ver arriba)."},
    {"id": "gestion_uso", "nombre": "Decidir el uso de cada conexión (automática / solo si se pide / excluida)",
     "estado": "real_medida",
     "evidencia": "E17: afecta solo a lo que elige el motor; no toca Windows. Pruebas unitarias y de API.",
     "falta": ""},
    {"id": "wifi", "nombre": "Conectar redes Wi‑Fi, activar/desactivar adaptadores, cambiar rutas de Windows",
     "estado": "no_implementada",
     "evidencia": "A propósito: el motor no necesita administrador, no guarda contraseñas y no afecta a otras aplicaciones.",
     "falta": ""},
    {"id": "rotacion", "nombre": "Rotación entre conexiones",
     "estado": "apagada",
     "evidencia": "Solo en simulación o laboratorio propio; en modo real está apagada. Nunca para sortear límites o "
                  "bloqueos de terceros: un 429/403 detiene la operación sin cambiar de conexión.",
     "falta": ""},
    {"id": "routers", "nombre": "Observación de routers MikroTik/OpenWrt", "estado": "simulada",
     "evidencia": "Solo transportes simulados.", "falta": "Router real y capturas."},
    {"id": "ip_publica", "nombre": "IP pública de cada conexión e independencia de proveedor", "estado": "real_sin_hardware",
     "evidencia": "Necesita un servidor propio que devuelva la IP (egress_check_url); no está configurado en E14. La "
                  "independencia de proveedor no se puede demostrar desde el equipo.",
     "falta": "Servidor propio autorizado."},
]


def capabilities(mode: str, rotation_enabled: bool, watcher: dict) -> dict[str, Any]:
    rows = []
    for c in CAPABILITIES:
        r = dict(c)
        if mode == "simulated" and c["estado"] in ("real_medida", "real_sin_hardware") and c["id"] in (
                "deteccion", "avisos_sistema", "salud", "salida_sistema", "ruta_por_operacion"):
            r["en_esta_ejecucion"] = "SIMULADA: el motor corre con el simulador (enlaces ficticios)"
        if c["id"] == "avisos_sistema" and mode != "simulated" and not watcher.get("available"):
            r["en_esta_ejecucion"] = f"no disponible ({watcher.get('error') or 'sin avisos'}): solo detección periódica"
        if c["id"] == "rotacion" and rotation_enabled:
            r["en_esta_ejecucion"] = "activada (simulación o laboratorio propio)"
        rows.append(r)
    return {"mode": mode, "capabilities": rows}
