# E29 · Procedimiento para incorporar un domicilio autorizado (reutilizable)

Sustituye a `E27_PAQUETE_NUEVO_DOMICILIO.md` en lo que toca a autenticación. **No registra ningún domicilio**: la tabla de la
sección 0 está VACÍA a propósito y la rellena solo quien tiene la autorización real. Ningún dato de ejemplo es un domicilio real.

## 0. Tabla de autorización (la rellena Diego; sin ella no se emite credencial ni se registra nada)
| Dato | Valor |
|---|---|
| Identificador del domicilio (`casa-xxx`) | |
| Titular que autoriza (nombre) | |
| Referencia ESCRITA de la autorización (fecha y documento/mensaje) | |
| Equipo y administrador del equipo | |
| Servicios permitidos (solo servicios propios; para salud: `salud-propia`) | |
| Límites por servicio: consultas/min, intervalo mínimo, concurrencia, pausa tras 429/403, quién los autorizó | |
| Conexiones declaradas (id, papel, tipo, proveedor DECLARADO por el titular) | |
| Vigencia / fecha de revisión | |
| Quién puede revocar y cómo se avisa | |

## 1. Preparar en la MSI (Diego; sin tocar el domicilio)
1. Alta del domicilio y de sus **límites declarados** en Conexiones (Monitor). Sin límites el coordinador no consulta.
2. Credencial individual de salud: `credenciales_salud.py emitir …` con la referencia de la tabla (ver `E29_AUTENTICACION_SALUD.md`).
3. Paquete del agente (`crear_paquete_agente.py`) y, si el nodo ya existe, su actualización (`E29_ACTUALIZAR_AGENTE.md`).
4. Las consultas automáticas y el publicador quedan **pausados** hasta que Diego los active.

## 2. En el domicilio (administrador del equipo, con su permiso; ~20-30 min)
Nada de puertos públicos, cortafuegos, rutas, controladores ni reinicios. Agente en primer plano o como ya lo tenga arrancado.
1. `python scripts/e27/incorporar_nodo.py comprobar` (requisitos).
2. Nodo nuevo: `incorporar_nodo.py configurar …` (ver E27). Nodo existente: actualizar el agente (E29_ACTUALIZAR_AGENTE.md).
3. `python -m cauce.remote salud importar <entrega.json>` y `python scripts/e29/actualizar_agente.py configurar-salud --codigo … --config … --id <id>`.
4. Arrancar el agente con la misma orden de siempre. `diagnosticar` (una medición por conexión declarada).

## 3. Aceptación (en la MSI, con evidencia; ver E29_PRUEBAS_FISICAS_D_G.md)
Disponibilidad autenticada → conexiones declaradas visibles → una consulta de salud firmada ejecutada POR el nodo (no desde la MSI)
con IP de salida pública distinta de la de la MSI. Una por una: cada capacidad se declara aprobada solo con su evidencia física.

## 4. Revocación / retirada
1. `credenciales_salud.py revocar` + publicar `revocados` en Cloudflare (la credencial deja de valer en el servicio).
2. En el domicilio: `python -m cauce.remote salud borrar <id>`; `incorporar_nodo.py retirar` si se retira todo.
3. En Monitor: «Retirar domicilio» con su motivo. Se conservan resultados y auditoría.
4. Rotación: emitir `…-g2`, instalar, comprobar, revocar `…-g1`.

## Qué NO hace
No contacta a personas ni a su Claude, no despliega nada fuera de la cuenta gratuita de Cloudflare ya existente, no consulta
portales de trámites ni eleva límites ni elude restricciones de ningún servicio, y no habilita producción.
