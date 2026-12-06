# E29 · Actualizar el servicio de salud propio de Cloudflare (credenciales individuales)

**Preparado, NO ejecutado.** Lo hace Diego en la MSI (es una acción sobre su cuenta). Mismo plan gratuito, sin cuentas ni servicios
nuevos, registros apagados. No usa skills, MCP ni la CLI `cf`: solo el Wrangler 4.171.0 ya en caché (`D:\\Cauce\\servicio-salud\\npm-cache`).

## Garantías de diseño
- El Worker nuevo **acepta a la vez** la firma anterior (v1, `SALUD_SECRETO`, la que usan B y C de la MSI) y la nueva (v2, por id).
  Desplegar el código **no cambia** cómo se autentica hoy la MSI; el secreto `SALUD_SECRETO` no se toca.
- Orden seguro: primero el código (v2 todavía inactivo: sin `SALUD_MAESTRO` responde 401 a v2), después el maestro, después la prueba.
- Cada paso tiene su comprobación y una marcha atrás. Si algo no cuadra se detiene y no se sigue.

## Pasos
| # | Acción | Comprobación esperada |
|---|---|---|
| 0 | Línea base: `guardar_secreto_salud.py --data-dir <MSI> --comprobar https://<host>/v1/salud` (firma v1). Además una petición sin firma | 200 con firma v1; **401** sin firma |
| 1 | En el repositorio actualizado (NE `main` con el PR #28): `node scripts/e27/servicio_salud/prueba_worker.mjs` | `28/28 comprobaciones OK` (o más) |
| 2 | `wrangler login` (navegador; sesión administrativa de Diego). Nada de tokens en el chat | `wrangler whoami` muestra la cuenta gratuita |
| 3 | `wrangler deploy` con el `wrangler.toml` actual (registros apagados, una sola ruta) | Línea base otra vez: v1 sigue dando **200**; sin firma **401**. La MSI no pierde nada |
| 4 | Maestro: `python scripts/e29/credenciales_salud.py --data-dir <MSI> maestro-emitir \| npx wrangler secret put SALUD_MAESTRO` (por tubería; se niega a escribir en pantalla) | wrangler confirma el secreto; el valor no aparece en ningún sitio |
| 5 | Credencial de PRUEBA de la propia MSI: `… emitir --id msi-prueba-g1 --domicilio "MSI (prueba)" --autorizacion "Diego, 2026-12-.." --url-servicio https://<host>/v1/salud --salida <archivo>` y borrar el archivo | Registro con estado «emitida» |
| 6 | `… comprobar --id msi-prueba-g1 --url https://<host>/v1/salud` | `{"http": 200, "servicio_de_salud": true}` |
| 7 | Negativo: petición sin firma | 401 |
| 8 | Revocación real: `… revocar --id msi-prueba-g1` y `… revocados \| npx wrangler secret put SALUD_REVOCADOS`; repetir el paso 6 | **401**; y v1 (la MSI) sigue en 200 |
| 9 | `wrangler logout` y `wrangler whoami` → «not authenticated»; comprobar que 6/8 se pueden repetir SIN sesión (solo son peticiones HTTP) | |
| 10 | Buscar secretos: comprobar que ni el maestro ni los secretos derivados aparecen en archivos, historiales ni informes (como en E28: 0 coincidencias) | 0 |

## Marcha atrás
- El Worker: `wrangler rollback` (versión anterior que Cloudflare conserva) o volver a desplegar `worker.js` del commit 0665f21. Los secretos
  no se pierden; v1 sigue funcionando en ambos casos.
- Credencial de un domicilio: `revocar` + publicar `revocados`; el maestro solo se rota si se sospecha de él (invalida a todos).

## Qué NO se verifica aquí
Que Cloudflare mantenga el comportamiento (el plan gratuito y sus cuotas pueden cambiar), ni el rendimiento. Cada credencial de un
domicilio real exige antes la tabla de autorización (E29_INCORPORAR_DOMICILIO.md §0); la de prueba `msi-prueba-g1` es de Diego para Diego.
