# E27 · Fase 1: servicio propio fuera de la MSI para resolver B y C

## El problema de E26 (hecho comprobado)
B (Wi‑Fi + USB) y C (conmutación) quedaron **NO CONCLUYENTES** porque el único servicio de laboratorio era `127.0.0.1`.
Una consulta a 127.0.0.1 nunca sale por el Wi‑Fi ni por el teléfono (Windows devuelve WinError 10049 al enlazarla a la
IP del enlace). Por tanto no demuestra qué enlace se usó.

## Seis evidencias que E27 mantiene separadas
| # | Evidencia | Quién la produce | Qué demuestra |
|---|---|---|---|
| 1 | Adaptador disponible | inventario (Windows) | el adaptador existe y tiene IP; **no** que haya internet |
| 2 | Conectividad efectiva | sonda TCP/HTTP del enlace | ese enlace llega a un destino |
| 3 | Ruta elegida por NE | `seleccionada`/`asignada` | la **intención** de NE |
| 4 | Interfaz que usó el socket | `ip_origen` (getsockname) | el socket salió enlazado a esa IP |
| 5 | Continuidad del túnel | nodo remoto por Tailscale | el túnel sigue vivo; **no** dice por qué enlace sale internet |
| 6 | Salida pública observada | **servidor propio externo** (`X-Cauce-Observed-Ip`) | la IP pública con la que llegó a internet |

B y C solo pueden pasar con la evidencia 6. Monitor ya lo exige: sin salida **pública** el veredicto es NO_CONCLUYENTE,
y si dos enlaces muestran la **misma** IP pública, C es FALLA (no son salidas independientes).

## Opciones evaluadas (0 pesos)
| Opción | Abre puerto público en casa | Cuenta nueva | Riesgo | Veredicto |
|---|---|---|---|---|
| Redirigir puerto del router | **Sí** | No | prohibido por ti | Descartada |
| Tailscale (sin Funnel) a otro equipo | No | No | mide el túnel, no el enlace | **No sirve** para B/C |
| Tailscale Funnel en otro equipo | No en el router, pero publica una URL de un equipo tuyo | No | equipo encendido; expone un servicio en internet | Posible, peor |
| Máquina virtual gratuita en la nube | No | Sí | administrar un servidor, más superficie | Excesiva |
| **Servicio eco sin servidor (Cloudflare Workers)** | **No** | Sí (gratuita) | mínimo: no guarda nada, no es proxy | **Recomendada** |
| Servicio eco en Deno Deploy | No | Sí (gratuita) | igual al anterior | Alternativa |

Datos de los proveedores (consultados el 2026-12-05; **verifica en la página al crear la cuenta**):
- Cloudflare Workers, plan gratuito: 100 000 peticiones/día y 10 ms de CPU por petición. La cabecera `CF-Connecting-IP`
  da la IP del cliente. Una prueba B+C usa unas decenas de peticiones.
- Deno Deploy tiene plan gratuito; no confirmé sus cifras exactas hoy (https://deno.com/pricing).
- Aclaración: **«Workers» de Cloudflare es un producto ajeno**; no tiene relación con tu componente Workers, que no se
  toca.

## Qué está hecho (verificable)
- `scripts/e27/servicio_eco/worker.js`: GET/HEAD `/<CLAVE>/ip` → `X-Cauce-Observed-Ip` + JSON `{schema, ip, ts}`. Sin
  clave de 24+ caracteres responde 503; ruta o clave incorrecta, 404; otro método, 405. No guarda ni reenvía nada.
  Prueba local: `node scripts/e27/servicio_eco/prueba_worker.mjs` → 6/6 OK (sin red).
- `deno_main.ts`: la misma interfaz para Deno Deploy (no probado: no hay Deno en el entorno).
- NE: `continuidad` clasifica la IP vista (`publica` / `privada` / `no_informada`) y compara salidas entre enlaces
  (`salidas_publicas`: `sin_evidencia` / `distintas` / `alguna_igual`) sin exponer la IP en la vista de lectura
  (`tests/test_e27_multinodo.py::SalidasPublicasTest`).
- Monitor: el asistente A–G aplica esas reglas a B y C (`tests/test_e25_simplificacion.py`).

## Lo que requiere a Diego (acción humana, una vez)
1. Crear una cuenta gratuita de Cloudflare (sin tarjeta) y en el equipo propio ejecutar
   `npx wrangler login`, `npx wrangler secret put ECO_CLAVE` (inventa 30+ caracteres; no los pegues en chats),
   `npx wrangler deploy` con `wrangler.toml.ejemplo` copiado a `wrangler.toml`.
   *No se instaló ninguna herramienta automáticamente; `npx` la descarga solo si tú lo ejecutas.*
2. Probar desde un navegador: `https://cauce-eco.<tu-subdominio>.workers.dev/<CLAVE>/ip` debe mostrar tu IP pública.
3. Solo en una **copia de validación** de NE (no en E14): añadir el nombre `cauce-eco.<subdominio>.workers.dev` a
   `continuity.own_hosts` **y** a `lab.allowed_hosts`, y fijar el objetivo de continuidad a esa URL.
4. Seguir `docs/E27_PROCEDIMIENTO_B_C.md`.

## Límites honestos
- Si el Wi‑Fi y el teléfono salen por la misma IP pública (p. ej. el teléfono compartiendo el Wi‑Fi), C será FALLA: es
  correcto, no son salidas independientes.
- El servicio eco no prueba el **proveedor**; solo que las IP públicas difieren. El proveedor sigue siendo declarado.
- Retirada: `npx wrangler delete` borra el servicio; la cuenta se puede cerrar sin coste.
