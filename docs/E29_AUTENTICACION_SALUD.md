# E29 · Autenticación del agente remoto con el servicio de salud propio

**Estado:** implementado y probado en laboratorio local (pruebas automáticas). **No** probado contra el servicio real de
Cloudflare ni desde otro domicilio: eso es la validación física D–G.

## Qué problema resuelve
Hasta E28 el servicio de salud tenía **un solo secreto** compartido. Quien lo tuviera podía firmar como cualquiera, y revocar a un
domicilio obligaba a cambiar el secreto de todos. Además, el agente remoto no sabía firmar (Cloudflare le habría contestado 401).

## Diseño (sencillo, sin base de datos ni servicios nuevos)
```
secreto_del_domicilio = HMAC-SHA256(MAESTRO, "cauce.salud.cred/1\n" + id)          (el id es p. ej. casa-ronaldo-g1)
Authorization: CauceSalud id=<id>,t=<unix>,f=HMAC-SHA256(secreto_del_domicilio, "cauce.salud/2\n<id>\n<MÉTODO>\n/v1/salud\n<t>")
```
| Pieza | Dónde vive | Qué contiene |
|---|---|---|
| MAESTRO | Cloudflare (secreto `SALUD_MAESTRO`) y la MSI (cifrado, `salud_maestro.bin`) | Nunca sale hacia un domicilio |
| Secreto de un domicilio | Solo en ese domicilio (cifrado con DPAPI en Windows) y en el archivo de entrega hasta que se borra | Con él **no** se deduce el maestro ni el de otro domicilio |
| Registro (`salud_credenciales.json`) | MSI | id, domicilio, autorización, estado y fechas; **sin secretos** |
| Revocados (`SALUD_REVOCADOS`) | Cloudflare (secreto, lista separada por comas) | ids que el servicio rechaza |

- El secreto **no viaja** en la petición y cada firma caduca a los ±120 s; la firma es de un método concreto (GET o HEAD).
- El servicio sigue sin estado, sin registros (`console.*` ausente) y de solo lectura. La firma antigua (sin `id`, `SALUD_SECRETO`)
  se conserva únicamente para la continuidad local de la MSI (B y C); el agente remoto usa la nueva.
- En el agente, un destino con `"firma": {"id": "..."}` **solo** se admite si: es `http_get/http_head`, la URL es `https://…/v1/salud`
  sin parámetros, y declara `service` (así le aplican los límites y bloqueos globales del coordinador). El secreto nunca va en
  la configuración (el validador lo rechaza).
- **Falla cerrado:** sin credencial instalada, o con el almacén ilegible, el agente no abre ninguna conexión
  (`credential_missing` / `credential_unreadable`).
- Compatibilidad: sin `firma` el agente se comporta como antes; el coordinador nuevo supervisa a un agente 0.1.0 real
  (prueba con el commit b929551); el agente nuevo anuncia `health_auth` en `features`.

## Operación (en la MSI, nunca con E14 sin autorización)
| Acción | Orden |
|---|---|
| Alta del maestro (una vez) | `python scripts/e29/credenciales_salud.py --data-dir <MSI> maestro-emitir \| npx wrangler secret put SALUD_MAESTRO` |
| Emitir | `… emitir --id casa-x-g1 --domicilio "Casa X" --autorizacion "<referencia escrita>" --url-servicio https://<host>/v1/salud --salida <archivo de entrega>` |
| Rotar | `… rotar --id casa-x-g2 --reemplaza casa-x-g1 …`; instalar la nueva, comprobar y **después** revocar la anterior |
| Revocar | `… revocar --id casa-x-g1` y `… revocados \| npx wrangler secret put SALUD_REVOCADOS`; en el domicilio: `python -m cauce.remote salud borrar casa-x-g1` |
| Ver | `… listar` (sin secretos) |
Sin autorización escrita registrada **no se emite** credencial; un id no se reutiliza ni revocado; las órdenes se niegan a escribir un
secreto en pantalla. La entrega (un archivo con el secreto) se lleva **en persona** (USB) y `salud importar` la sobrescribe y borra.

## Límites declarados (honestos)
- El archivo de entrega es texto con el secreto: protegerlo físicamente (USB bajo control, borrar tras importar). La sobrescritura
  previa al borrado es de mejor esfuerzo (no garantiza nada en SSD o con copias de seguridad automáticas de la USB).
- La revocación llega al servicio al publicar `SALUD_REVOCADOS` (segundos, `wrangler secret put`); mientras no se publique, la
  credencial sigue válida. Una credencial robada sirve **solo para consultar la salud** (solo lectura, sin datos).
- La rotación del MAESTRO (invalida a todos) es posible pero no automática: exigiría reemitir todas las credenciales.
- Evidencia pendiente: firma real contra Cloudflare desde un domicilio (validación física D).
