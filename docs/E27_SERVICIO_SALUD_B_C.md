# E27.1 · Servicio de salud propio y externo para B y C (preparado, NO desplegado)

## Por qué hace falta (hecho comprobado en E26)
B y C quedaron **NO CONCLUYENTES** porque el único servicio era `127.0.0.1`: una consulta a la propia máquina no sale
por el Wi‑Fi ni por el teléfono, así que no demuestra qué enlace llega a internet.

## Tres preguntas, por separado (E27.1)
| Pregunta | Qué la responde | Qué NO exige |
|---|---|---|
| **a) Disponibilidad de cada enlace** | la última consulta por ese enlace (socket enlazado a su IP) la respondió el servicio de salud externo | — |
| **b) Continuidad efectiva** | tras perder el enlace en uso, las consultas autorizadas siguieron por otro enlace, verificado por el socket y respondidas por el servicio externo | **IP públicas distintas** |
| **c) Independencia de proveedor** | el servicio vio IP públicas distintas (indicio) / la misma (comparten salida) / sin evidencia | — (es informativa; el proveedor sigue siendo declarado) |

Network Engine las publica en `continuity.evidencias` (`disponibilidad`, `continuidad`, `independencia`) sin dar IP.
Monitor: B y C pasan con a) y b); c) aparece aparte en C («no cuenta para el resultado»). Si Wi‑Fi y teléfono salen por la
misma IP pública, C puede pasar igualmente y la independencia dirá «misma salida».

## El servicio (`scripts/e27/servicio_salud/worker.js`)
- **Una sola ruta:** `GET`/`HEAD` `/v1/salud`. Cualquier otra ruta o una URL con `?` → 404; otro método → 405.
- **Autenticado sin que el secreto viaje:** cabecera `Authorization: CauceSalud t=<unix>,f=<HMAC-SHA256>` del instante
  (válida ±120 s). Sin firma, con firma caducada, de otro método o de otro secreto → 401. El secreto en claro no sirve.
- **Solo lectura, sin proxy:** no acepta destinos, cuerpos ni parámetros; no hace subpeticiones.
- **No guarda nada:** sin KV/D1/R2, sin `console.*`, sin cookies ni CORS. Responde `{schema:"cauce.salud/1", ok, ip, ts}`
  y la cabecera `X-Cauce-Observed-Ip`. La IP se devuelve al propio solicitante y no se almacena (ni en el servicio ni en
  la vista de lectura de NE, que solo dice pública/privada).
- **Rotación:** `SALUD_SECRETO` y, mientras se cambia, `SALUD_SECRETO_ANTERIOR`.
- Pruebas (sin red): `node scripts/e27/servicio_salud/prueba_worker.mjs` → 14/14; `tests/test_e27_1_salud.py` comprueba
  que la firma de Python la acepta el worker y que el secreto no aparece en vistas, historial, auditoría ni tráfico.

## Secretos fuera de URL, capturas y registros
- NE guarda el secreto cifrado (DPAPI en Windows) en `<datos de la copia de validación>\salud_secreto.bin` con
  `scripts/e27/guardar_secreto_salud.py --generar`. **Nunca se muestra:** `--emitir` se niega si la salida es la pantalla.
- Se pasa a Cloudflare **por tubería** (documentado por Cloudflare: «The put command can also receive piped input»).
- NE rechaza un objetivo con usuario, contraseña, parámetros o fragmento (`secret_in_url`).
- `wrangler.toml.ejemplo` apaga los registros de Cloudflare (`observability.enabled = false`,
  `invocation_logs = false`): Cloudflare los **activa por defecto** en los Workers nuevos. Aun si se registrara la
  cabecera, contiene una firma que caduca en 2 minutos, no el secreto.

## Requisitos exactos del plan gratuito de Cloudflare (consultados el 2026-12-05; verifica al crear la cuenta)
| Requisito | Dato | Fuente |
|---|---|---|
| Peticiones | 100 000/día (se reinicia a medianoche UTC). B+C usan < 200 | developers.cloudflare.com/workers/platform/limits |
| CPU por petición | 10 ms (este servicio hace un HMAC: muy por debajo) | ídem |
| Workers por cuenta | 100 (se usa 1) | ídem |
| Variables/secretos | 64 por Worker, 5 KB cada uno (se usan 1–2) | ídem |
| Secretos | ocultos en Wrangler y en el panel una vez guardados | developers.cloudflare.com/workers/configuration/secrets |
| Registros | activados por defecto en Workers nuevos → se apagan en `wrangler.toml` | developers.cloudflare.com/workers/observability/logs/workers-logs |
| Herramienta | Wrangler vía `npx` (Node.js en versión mantenida) | developers.cloudflare.com/workers/wrangler/install-and-update |
| Dominio | `https://cauce-salud.<subdominio>.workers.dev` (sin dominio propio) | — |
| Coste | 0; no contratar nada. **No verificado hoy** si pide tarjeta: si la pide, para y decide | — |

## Lo que requiere a Diego (acción humana). **No se despliega hasta que Diego autorice la cuenta de Cloudflare.**
Solo consultas autorizadas al servicio propio (`GET /v1/salud`); la continuidad se comprueba por el enlace físico que usó el socket, sin exigir IP públicas distintas.
1. Crear la cuenta gratuita de Cloudflare.
2. En su equipo, en `scripts\e27\servicio_salud\`: copiar `wrangler.toml.ejemplo` a `wrangler.toml`; `npx wrangler login`.
3. `python scripts\e27\guardar_secreto_salud.py --data-dir <datos de la copia de validación> --generar`
4. `python scripts\e27\guardar_secreto_salud.py --data-dir <...> --emitir | npx wrangler secret put SALUD_SECRETO`
5. `npx wrangler deploy`
6. `python scripts\e27\guardar_secreto_salud.py --data-dir <...> --comprobar https://cauce-salud.<sub>.workers.dev/v1/salud`
   → debe imprimir `{"http": 200, "servicio_de_salud": true, "salida_vista": "publica"}` (no imprime la IP).
7. Retirada: `npx wrangler delete`.

## Límites honestos
- Es SIMULACIÓN hasta que se haga en la MSI: el worker solo se ha probado en local con Node, sin Cloudflare.
- El servicio no prueba el proveedor: IP distintas es un indicio, iguales demuestra salida compartida.
- Si el reloj de la MSI se desvía más de 2 minutos, las firmas se rechazan (401): Windows sincroniza la hora por defecto.
- Los agentes remotos (`egress_check`) siguen sin firma: fuera del alcance de B/C (MSI). Si se usan con este servicio,
  hay que añadirla antes.
