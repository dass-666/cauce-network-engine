# Nodos remotos (primer nodo por Tailscale)

Estado: **implementado y probado solo en simulación local** (dos procesos en la misma máquina por 127.0.0.1).
Nada de este documento está comprobado todavía con Tailscale real, con la MSI ni con otro domicilio.
Lo comprobado y lo pendiente, punto por punto: [evidencia/informe-nodo-remoto.md](evidencia/informe-nodo-remoto.md).
Pasos de instalación: [INTEGRACION_NODO_REMOTO_MSI.md](INTEGRACION_NODO_REMOTO_MSI.md).

## Qué es

Dos piezas pequeñas, sin dependencias fuera de Python (≥ 3.10):

| Pieza | Dónde corre | Qué hace |
|---|---|---|
| **Agente** (`python -m cauce.remote agent`) | Equipo del otro domicilio | Escucha en su IP de Tailscale y ejecuta consultas de solo lectura contra una lista blanca de servicios propios, saliendo por la conexión de internet de ese domicilio. |
| **Coordinador** (`python -m cauce.remote check/run/sweep`) | MSI | Guarda el registro de nodos, les pide consultas, mide disponibilidad y latencia y archiva los resultados con la evidencia del enlace. |

```
   MSI (coordinador)                    túnel Tailscale (WireGuard)             Equipo remoto (agente)
 python -m cauce.remote  ── POST /node/v1/jobs {"target": "servicio-salud"} ──▶  100.x.y.z:8790
        ▲                                                                              │ GET (solo lectura)
        └────────── resultado + evidencia del enlace ◀─────────────────────────────────┤ por la conexión de
                                                                                       ▼ internet del domicilio
                                                                              servicio propio de Ronaldo
```

## Por qué no es un proxy

Un proxy acepta «llévame a esta dirección». El agente no puede:

1. La petición solo admite `{"target": "<nombre>", "request_id": "<opcional>"}`. Cualquier otro campo
   (`url`, `headers`, `method`, `body`…) se rechaza con `400 unsupported_field`.
2. El nombre debe existir en `targets` del archivo de configuración **del propio nodo**. El coordinador no puede
   añadir ni cambiar destinos; solo quien administra el equipo remoto.
3. Solo hay cuatro tipos de consulta: `http_get`, `http_head`, `tcp_connect` (abre y cierra, sin enviar datos) y
   `dns_resolve`. No existe POST, PUT, DELETE ni `CONNECT` hacia fuera.
4. Cabeceras fijas. Nunca se envían cookies, `Authorization` ni cuerpo. La credencial del nodo jamás llega al destino.
5. No se siguen redirecciones: se devuelve el `3xx` y su `Location`, sin visitarla.
6. Del cuerpo de la respuesta solo vuelven tamaño y SHA-256. Los primeros bytes (máx. 64 KiB) solo si el destino lo
   tiene permitido con `return_body_bytes` en la configuración del nodo.

Cada punto tiene una prueba automatizada en `tests/test_remote_node.py` (`test_no_es_un_proxy`,
`test_no_sigue_redirecciones`, `test_get_solo_lectura_con_evidencia`).

## Dónde escucha

- `listen.host` solo admite `127.0.0.1`, `tailscale` (detección) o la IP 100.x explícita.
- `0.0.0.0`, `::`, IP de la red local o nombres de equipo se rechazan y el agente no arranca.
- El rango 100.64.0.0/10 también lo usan algunos operadores en módems (CGNAT), así que pertenecer al rango no basta:
  la IP se contrasta con `tailscale ip -4`. Sin cliente de Tailscale conectado, el agente no arranca en modo Tailscale.
- No se abre ningún puerto público, no se usa Tailscale Funnel ni Serve, y **no se modifican rutas, adaptadores ni el
  cortafuegos de Windows**. El agente solo abre un puerto de escucha en una IP que ya existe.

## Quién puede pedirle algo

En este orden, y cada rechazo queda en `access.jsonl` del nodo:

1. **IP de origen** en `allowed_peers` (la IP de Tailscale de la MSI). Si no, `403 peer_not_allowed`.
2. **Cabecera Host** exacta (`<ip>:<puerto>`). Si no, `421`.
3. **Sin cabecera Origin**: ningún navegador puede usarlo. Si la trae, `403`.
4. **Credencial `read`** creada en el nodo (`python -m cauce.remote token create --name msi`).

La credencial reutiliza el modelo de `cauce/tokens.py` sin cambiarlo: formato `cr1.<id>.<secreto>`, en el nodo solo
se guarda el hash, el archivo va protegido con DPAPI en Windows y la revocación se verifica en disco. El agente relee
el almacén cuando cambia, así que crear o revocar no exige reiniciarlo. En la MSI la credencial se guarda con el mismo
almacén protegido y el coordinador se niega a enviarla a cualquier dirección que no sea 100.64.0.0/10 o 127.0.0.1.

## Evidencia del enlace usado

Cada resultado incluye un bloque `link`:

| Campo | De dónde sale | Qué demuestra |
|---|---|---|
| `local_ip` | `getsockname()` del socket que hizo la consulta | Con qué IP local salió de verdad el tráfico. |
| `interface` | Detección de interfaces del motor, buscando quién posee `local_ip` | Nombre y tipo del adaptador (Wi-Fi, Ethernet…) y su puerta de enlace. |
| `remote_ip`, `remote_port` | `getpeername()` | A qué IP se conectó tras resolver el nombre. |
| `via_tailscale` | `local_ip` dentro de 100.64.0.0/10 | **Aviso**: la consulta salió por Tailscale y no por la conexión del domicilio (p. ej. nodo de salida activado). |
| `egress_ip`, `egress_source` | Servidor **propio**: cabecera `X-Cauce-Observed-Ip` del destino, o `egress_check.url` | La IP con la que ese servidor vio llegar la conexión. |
| `egress_verified` | `true` solo si `egress_ip` es una IP pública | Salida a internet comprobada. |
| `latency_ms` | Reloj del nodo | `dns`, `connect`, `tls`, `first_byte`, `total`. |

**Sin servidor propio no hay IP de salida.** El agente no consulta servicios de terceros del tipo «cuál es mi IP».
Si `egress_check` es `null` y el destino no envía `X-Cauce-Observed-Ip`, el resultado dice
`egress_verified: false` y `egress_note: "Sin servidor propio…"`. En ese caso lo único demostrado es la IP local y la
interfaz: que el tráfico salió por el adaptador del domicilio, no con qué IP pública llegó.

Contrato del servidor propio de comprobación (cualquiera de las tres formas): cabecera `X-Cauce-Observed-Ip`, cuerpo
JSON `{"ip": "…"}` o la IP en texto plano. Se consulta como mucho una vez cada 60 s.

## Límites y respeto al destino

- `jobs_per_minute` (30), `max_concurrent` (2) y `min_interval_per_target_s` (5 s) en el nodo.
- Si un destino responde **429 o 403**, queda en pausa `block_cooldown_s` (15 min, o el `Retry-After` si es mayor, tope
  1 h) y el nodo rechaza nuevas consultas a ese destino con `409 target_cooling_down`.
- El coordinador **no conmuta entre nodos**: no repite desde otro domicilio lo que un destino rechazó. Los nodos
  remotos no sirven, por diseño, para superar restricciones externas.
- `request_id`: si la respuesta se pierde, repetir con el mismo identificador devuelve el resultado guardado sin
  volver a tocar el destino.

## API del agente (`/node/v1`)

| Método y ruta | Credencial | Devuelve |
|---|---|---|
| `GET /ping` | no (sí IP autorizada) | `{ok, service, api}` |
| `GET /info` | `read` | identidad, destinos, límites, interfaces (con `interfaces_state`, `interfaces_checked_at` e `interfaces_age_s`), pausas activas |
| `POST /jobs` | `read` | resultado de una consulta de la lista blanca |
| `GET /results?since=N&limit=M` | `read` | resultados guardados (últimos 500 en memoria; todos en `results.jsonl`) |

## Archivos

| Equipo | Carpeta por defecto | Contenido |
|---|---|---|
| Nodo | `%LOCALAPPDATA%\CauceNetworkEngine\remote-node\` | `tokens.dat` (hashes, DPAPI), `results.jsonl`, `node-audit.jsonl` (cadena de hashes), `access.jsonl` |
| MSI | `%LOCALAPPDATA%\CauceNetworkEngine\remote\` | `nodes.json`, `node-<id>.token` (DPAPI), `results.jsonl`, `health.jsonl`, `coordinator-audit.jsonl` |

El coordinador no toca los archivos ni la API del motor en marcha.

## Más nodos después

El registro ya admite varios nodos: cada uno con su identificador, su dirección de Tailscale, su propia credencial y su
propia lista blanca. `check` y `sweep` recorren todos. Para añadir otro domicilio se repite la instalación del nodo y
`node add` en la MSI. Queda **fuera de este cambio**, a decidir después:

- Integrarlo en la API y el panel del motor (rutas `/nodes`). No se hizo ahora porque `api.py` está siendo modificado
  en la cadena de PR abiertos #9–#18; hacerlo aquí crearía conflictos con ese trabajo.
- Comprobaciones periódicas automáticas y arranque del agente con el sistema (hoy se lanza a mano y se cierra con la ventana).
- Un permiso propio (`node`) en `tokens.py` en vez de reutilizar `read` en el almacén del nodo.

## Límites conocidos

1. **HTTP sin TLS propio entre MSI y nodo.** La credencial viaja como `Bearer` protegida solo por el cifrado de
   Tailscale. Es razonable dentro de una red Tailscale privada, pero cualquier equipo de esa red cuya IP esté en
   `allowed_peers` y obtenga la credencial puede usar el nodo. Mitigación recomendada: una regla de acceso (ACL) de
   Tailscale que solo permita MSI → nodo en el puerto 8790.
2. **DPAPI no aísla procesos del mismo usuario de Windows** (límite ya conocido del motor).
3. **La lista blanca es tan buena como quien la escribe.** Si se apunta un destino ajeno, el agente lo consultará.
   Deben ser solo servicios propios de Ronaldo.
4. **`dns_resolve` y `tcp_connect` no producen IP de salida** salvo que haya `egress_check`.
5. **La interfaz puede quedar «no identificada»** si la detección del motor no lista el adaptador (ocurre con
   127.0.0.1 en la simulación). La IP local sí se informa siempre.
6. **Sin arranque automático ni servicio de Windows.**
7. **IPv6 de Tailscale no admitida** para escuchar (solo la IPv4 100.x).

## Interfaces en caché: antigüedad y estados

El agente mide las interfaces en un hilo aparte cada 60 s (en Windows `Get-NetAdapter` tarda 2–7 s) y `GET /info`
responde con la última medición sin esperarla. Cada respuesta dice qué tan vieja es:

| `interfaces_state` | Significado | `interfaces` |
|---|---|---|
| `fresh` | medida hace ≤ 120 s | la lista |
| `stale` | entre 120 s y 10 min | la última lista buena; **no es actual** |
| `expired` | más de 10 min | vacía |
| `unknown` | aún no hubo ninguna medición (arranque) | vacía |
| `disabled` | el agente no tiene detección | vacía |

`interfaces_age_s` es la antigüedad y `interfaces_error` solo el tipo de excepción si la última medición falló
(se conserva la última buena, marcada). Un consumidor no debe tratar `stale` como estado actual.
