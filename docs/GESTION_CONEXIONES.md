# E17 · Gestión de conexiones (pantalla «Conexiones»)

Objetivo: pasar de **supervisar** conexiones a **gestionarlas** para que las operaciones autorizadas sigan, sin tocar
Windows, sin duplicar envíos y sin perder lo que estaba a medias.

Acceso: panel de E14 → botón **Conexiones** (o `e14.py conexiones`). Dirección: `http://127.0.0.1:9380/conexiones?t=…`
(credencial de sesión de administrador del motor; la orden no la imprime).

## 1. Qué es real y qué es simulado (auditoría del código)

La misma tabla se ve en la pantalla (`GET /api/v1/capabilities`, fuente `cauce/capacidades.py`).

| Capacidad | Estado | Evidencia |
|---|---|---|
| Detección de interfaces (Wi‑Fi, Ethernet, USB, Bluetooth, VPN) | **Real, medida** | `discovery/windows.py` (Get‑NetAdapter…, solo lectura). MSI: Wi‑Fi, Ethernet sin cable, Bluetooth, Tailscale |
| Detección inmediata al enchufar/desenchufar | **Real, medida** (nuevo) | `discovery/watch.py`: NotifyAddrChange/NotifyRouteChange; activo en la MSI. Falta medirlo con un teléfono real |
| Salud por conexión (TCP enlazado a su IP) | **Real, medida** | E14 «Iniciar (mediciones reales)», destino github.com:443 |
| Interfaz que usa Windows hacia un destino | **Real, medida** (nuevo) | `gestion.route_for`: UDP «conectado» (no envía paquetes) + getsockname |
| Ruta propia por operación del motor (lease) | Real **sin prueba física** | bind a IP de origen; probado en loopback y con una sola salida |
| Conmutación automática entre dos proveedores | **Simulada** | simulador; falta hardware con dos salidas |
| Llevar el navegador de Forms por un enlace | **No implementada** (a propósito) | el navegador usa la ruta de Windows; el motor la mide y la muestra |
| Seguimiento de sesiones de Forms | **Real, medida** con Forms sin aislar | **Hallazgo E17**: el Forms AISLADO de E14 no se registra (Monitor no le pasa `CAUCE_NE_SESSION_TOKEN_FILE`); hoy sus envíos no aparecen en la pantalla. Arreglarlo exige tocar Monitor |
| Rotación | **Apagada** en modo real | nunca para sortear límites; 429/403 detiene |
| Routers MikroTik/OpenWrt | **Simulada** | transportes ficticios |
| IP pública / independencia de proveedor | Real **sin servidor propio** | `egress_check_url` sin configurar |
| Conectar Wi‑Fi, activar adaptadores, cambiar rutas | **No implementada** (a propósito) | sin administrador ni contraseñas |

Antes de E17, además: el **modo por omisión de E14 («Iniciar Cauce») es simulado** (enlaces ficticios); solo
«Iniciar (mediciones reales)» mide este equipo. La pantalla lo dice en la cabecera.

## 2. Detección automática de interfaces físicas

- Cada interfaz lleva ahora **bus** (`pci`, `usb`, `bluetooth`, `software`), **físico sí/no** y **estado del cable**
  (`MediaConnectionState`): «Ethernet · Sin cable o sin red al otro lado».
- Un teléfono por USB (RNDIS/NCM) o un adaptador Ethernet USB cuentan siempre como hardware aunque Windows diga lo
  contrario. La red personal **Bluetooth** (anclaje) ya no se descarta como virtual.
- Windows avisa al cambiar direcciones o rutas → el motor vuelve a detectar en ~1,5 s (agrupa ráfagas). La detección
  periódica (30 s) queda de respaldo. «Detectar ahora» la fuerza.
- Las tarjetas vacías dicen qué falta («Ningún teléfono compartiendo datos por USB…»).

## 3. Pantalla central

- **Interfaces físicas**: estado, IP, latencia, si es la **salida de Windows**, cuántas rutas del motor la usan y el
  **uso por Cauce**: *Automática* · *Solo si se pide* (no se elige sola ni como alternativa; p. ej. un teléfono con
  datos limitados) · *Excluida* (nunca; sus rutas pasan a otra permitida). Se guarda por MAC
  (`gestion_conexiones.json`) y **no cambia Windows**.
- **Operaciones y enlace**: cada sesión de Forms (enlace = ruta de Windows medida, o la conexión declarada), cada tarea
  y cada ruta pedida al motor (IP de origen, cambios de enlace).
- **¿Por dónde saldría…?**: pregunta a Windows sin enviar nada. `127.0.0.1` (portal propio) → «Local: un corte de red
  no lo afecta».

## 4. Recuperación segura (`cauce/recovery.py`)

Fases: `estable` → (`conmutada` | `sin_conexion`) → `estabilizando` (20 s seguidos sin caídas) → `estable`.

- Mientras no es `estable`, **no empieza ninguna tarea con pasos no idempotentes** (409 `network_recovering`). Con clave
  de idempotencia sí (el destino deduplica).
- **Nada se reenvía solo.** Una sesión con envío en curso durante el corte queda en **revisión humana** (ya existía) y
  ahora además en el **incidente**, guardado en disco (`incidentes_red.json`) con qué se perdió, duración, recaídas y
  qué se hizo con cada operación. Un incidente abierto al cerrar el motor se cierra al volver como «motor reiniciado».
- **Diario de tareas** (`diario_tareas.json`): una tarea a medias cuando el motor se reinicia aparece como
  interrumpida; si el paso en curso no era idempotente, «resultado desconocido, NO se repite». Nunca se relanza sola.

## 5. Conexión recuperada ≠ sesión conservada

Cada sesión tiene `continuity` (aditivo; las fases antiguas no cambian):

| ¿Volvió la conexión? | ¿Se conservó la sesión? | Cuándo |
|---|---|---|
| Sin cortes | Sin cortes | nunca hubo corte |
| Caída | En espera | la red sigue caída |
| Recuperada | **Sin confirmar** | volvió la red, pero el dueño no ha latido «ok» después |
| Recuperada | **Conservada** | latido «ok» con la misma sesión **posterior** a la vuelta |
| — | Requiere revisión / Perdida | operación interrumpida, o `session_expired` / `browser_closed` |

Si la red vuelve por **otra interfaz**, se avisa: otra IP de salida y el servidor puede no reconocer la sesión.

## 6. Restricciones que se conservan

Rutas nuevas solo para administrador (una credencial `read`/`session` recibe 403), con las comprobaciones de Host y
Origin de siempre. Sin cambios en tabla de rutas, adaptadores ni cortafuegos. Rotación apagada en modo real; 429/403
detienen sin cambiar de conexión. Las tareas solo van a `lab.allowed_hosts`. Monitor y Forms no se tocaron.

## 7. Evidencias (carpeta `cauce-lab-e14/evidencias/e17-conexiones`)

- `tests/test_e17_gestion.py`: 29 pruebas.
- Recorrido en **simulación** con Chromium (9/9): teléfono USB en caliente, uso «Solo si se pide», corte total con envío
  en curso, «Recuperada / Sin confirmar», «Conservada», incidente cerrado.
- Corte **real de sockets** (12/12), motor en modo real en la MSI: el destino de sondeo propio (en la IP de la Wi‑Fi)
  deja de aceptar conexiones → «Sin conexión» en ~6 s, tarea no idempotente rechazada (409), vuelta en ~6 s, sesión
  sin confirmar → conservada, «Red estable» a los ~16 s. **No es un corte físico**: la Wi‑Fi no se desconectó.

**Sin probar**: corte físico real (cortaría también el control remoto de este equipo), teléfono USB real, dos
proveedores reales a la vez.

## 8. E17b · Forms aislado integrado (con Monitor ea70111)

- **Credencial del puesto**: Monitor tiene una credencial `issuer` (solo `GET/POST /issued-sessions` y
  `DELETE /issued-sessions/{id}` de las que él emitió; nombre `puesto-…`, como mucho 2 activas, caducidad ≤ 25 h).
  Al abrir el puesto emite una `session` para esa sesión, la deja en la carpeta de trabajo de la cuenta y la pasa a
  Forms como `CAUCE_NE_SESSION_TOKEN_FILE`; al cerrar la revoca (la sesión del motor se cierra con ella) y borra el
  archivo. Antes el laboratorio dejaba una credencial fija, sin caducidad y en un formato que Forms no leía.
- **Enlace**: cada sesión muestra la *ruta estimada* (tabla de rutas de Windows) y el *enlace comprobado* (sondeo TCP
  correcto por esa interfaz hace poco); el Forms aislado sale por el proxy de Monitor.
- **Envíos**: `/status/connectivity` publica `recovery` (fase y `unsafe_operations_allowed`). Monitor solo confirma
  un envío a un portal NO local con mediciones reales, red utilizable y fase `estable`; si no, 409 `RED_NO_FIABLE`
  sin pedir nada a Forms. Límite: un envío pulsado directamente en la interfaz de Forms no pasa por este control.

## 9. E18 · Continuidad efectiva (principal y respaldo)

- En «Conexiones → Continuidad» se elige la conexión **principal** y la de **respaldo** (`continuidad.json`, por MAC).
  Las rutas del motor sin conexión pedida empiezan por la principal; ante una caída confirmada pasan primero al
  respaldo (aunque esté «solo si se pide») y vuelven cuando la principal lleva `retorno_s` seguidos sana.
- **Consultas seguras**: solo `GET` a un servicio PROPIO (`continuity.own_hosts` ∩ `lab.allowed_hosts`). Cada una se
  verifica por la IP de origen del socket: la pantalla separa la conexión **seleccionada**, la **asignada** y la
  **realmente usada**. Un fallo suelto con la conexión sana no conmuta; una pérdida confirmada sí, y esa consulta se
  repite por el respaldo (es GET).
- 429/503/403/451 detienen las consultas **sin cambiar de conexión**; tras un reinicio no se reanudan solas.
- Lo que modifica algo (tareas no idempotentes, envíos de Forms) no cambia: puerta de red, registro de operaciones,
  inciertas detenidas para revisión humana.
- Probado: simulador (conmutación y vuelta) y sockets reales en la MSI con una sola salida (servicio propio en la IP de
  la Wi‑Fi). **Pendiente de hardware**: un segundo enlace con internet a la vez para ver la conmutación real.

## 10. E18b · Consultas de Monitor por la ruta de continuidad

- `GET /status/continuity` (permiso `read`, sin IP ni MAC): elegida, respaldo, asignada, realmente usada, cambios.
- `GET /continuity/source` (permiso `issuer` de Monitor): IP de origen de la ruta de continuidad, solo con las consultas
  seguras activas. Monitor enlaza a ella sus consultas de SOLO LECTURA a servicios propios no locales; los destinos
  locales (127.0.0.1) van directos y, sin continuidad activa, todo sale por la ruta de Windows como antes.
- Monitor nunca cambia de conexión: sigue lo que decide el motor ante una pérdida real. Una restricción del servicio
  (429/503/401/403/451) por esta ruta suspende la fuente («Reanudar» a mano). Jornada muestra «Conexión que usa el motor».

## 11. E21 · Nodos remotos con Monitor (Jornada)

- **Historial persistente** (`nodos_remotos_historial.jsonl`, 3000 consultas): lo escribe el publicador. Cada consulta entra una
  sola vez (marca `(ts, seq)` por nodo guardada en la configuración): una lectura repetida, un reinicio del publicador o un
  nodo que repite resultados no duplican. Los eventos de desconexión/recuperación tampoco se repiten tras un reinicio
  (el último estado de cada nodo se guarda).
- **Consultas pausadas por defecto**: al registrar un nodo y cada vez que arranca el publicador. Un destino que el nodo declara
  «en enfriamiento» tras un rechazo no se consulta; un rechazo (`blocked_by_target`) o el límite del nodo pausa ESE nodo,
  sin pasar a otro ni reintentar.
- `GET /status/remote-nodes` (permiso `read`, sin IP ni interfaces): nodos, estado, consultas, historial y eventos. Monitor lo
  lee (`GET /api/red/nodos`) y **Jornada** muestra «Nodos remotos: quién ejecuta cada consulta» con el nodo que ejecutó cada una y
  los eventos separados en *Desconexión*, *Recuperación* y *Restricción del servicio*.

### Qué falta para demostrar la continuidad REAL entre nodos o enlaces (bloqueos, no resueltos)
1. **Un segundo nodo** (otro equipo con el agente) o un segundo enlace de internet en el mismo nodo: con uno solo no hay a dónde
   conmutar. Además, por diseño, ante un rechazo del servicio NO se cambia de nodo: la conmutación solo se plantea ante una
   pérdida real del nodo y para consultas de solo lectura.
2. **Un servidor propio con IP pública** al que el nodo pueda consultar y que informe la IP que ve: sin él la salida pública del
   nodo sigue «NO verificada». Los destinos del nodo de prueba son locales de su equipo (127.0.0.1).
3. Una **recuperación y una restricción reales** del servicio: no se han provocado en el nodo real (están en pruebas
   automáticas); provocarlas exige detener/limitar un servicio de Ronaldo.
