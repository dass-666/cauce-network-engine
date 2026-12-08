# E30 · Perfil operativo de Cauce (T6 y T13)

**Estado:** diseño y comprobación automática listos. **No instalado** y **no apto todavía para datos reales**: le faltan
las decisiones y las pruebas físicas que se listan al final.

Decisión D-3 de Diego (06-12-2026): el perfil operativo es aparte de E14. E14 sigue siendo un laboratorio con datos
ficticios.

## Qué es y qué no es

| | E14 (laboratorio) | Perfil operativo E30 |
|---|---|---|
| Carpeta | `%USERPROFILE%\cauce-lab-e14` | la que se elija (no puede estar dentro de E14 ni de otra instalación) |
| Puertos | Monitor 8600 · Forms 9365 · NE 9380 · portal propio 9370 · citas 8200 | Monitor **8800** · Forms **9565** · NE **9580** (sin portal de laboratorio) |
| Monitor | `desarrollo`: laboratorio, `/api/docs`, rutas de prueba | **`produccion`**: sin laboratorio, sin `/api/docs`, sin datos de demostración; se niega a arrancar si la configuración es insegura |
| Contraseña del administrador | en claro en `estado.json` (solo valores ficticios) | **secrets_store** (DPAPI en Windows); se muestra una vez al prepararla |
| Clave de sesión de Monitor | generada por proceso | **secrets_store**, fija y de 48 caracteres o más |
| Network Engine | simulado (`sim`) | real; rotación y arrendamientos apagados |
| Publicador de nodos | apagado salvo autorización (T1) | **apagado siempre** (D4) |
| Interfaz del tráfico del portal | la elige el gestor de conexiones de Monitor | **ruta del sistema** (T13, D-1); NE solo informa y autoriza o bloquea |

## Uso (no instala ni arranca nada)

```
python scripts/distribucion/perfil_operativo.py preparar  D:\Cauce\operativo
python scripts/distribucion/perfil_operativo.py comprobar D:\Cauce\operativo
```

`comprobar` revisa lo siguiente:
- la identidad: el SHA-256 del manifiesto con el que se preparó;
- los puertos;
- que Monitor esté en producción;
- que no haya secretos en la configuración ni en claro en ningún archivo de la carpeta;
- cómo están protegidos los secretos;
- NE en modo real y sin rotación;
- el publicador apagado;
- que no haya portal de laboratorio;
- la integridad de `huella.key` de Forms frente al `clave_id` de `operaciones.json`.

## Evidencia (contenedor Linux, 06-12)

`/mnt/project-files/cauce-e30/evidencias/t6_perfil_operativo_e2e.log`:
- `comprobar` da 12/12 OK.
- Repetir la preparación o prepararla en una carpeta ocupada se niega (código 2).
- Monitor `e727884` (antes de T13; T13 solo cambia la elección de interfaz del navegador) arranca **en producción** con el entorno del perfil. Los secretos solo viven en la memoria del
  proceso.
- Estas rutas dan 404: `/api/docs`, `/api/lab/items`, `/api-prueba/estado` y `/api/autorrelleno/estado`.
- `/api/info` y `/api/cauce/resumen` piden sesión (401).

En Linux el secreto es un archivo 0600, **no** DPAPI. DPAPI queda pendiente de comprobar en Windows (prueba P1).

## Límites y decisiones pendientes (no se resuelven en E30)

1. **Forms y «Estado de Cauce» no existen en producción.**
   - `monitoreo/modulos.py` marca el autorrellenado con Forms y el gestor de conexiones como SOLO_LABORATORIO.
   - `/api/cauce/resumen` devuelve `{"laboratorio": false}`.
   - Un perfil operativo **con Forms** exige un cambio de Monitor y una decisión de alcance nueva (**D-5**).
   - Hasta entonces, el perfil operativo solo cubre la parte de Monitor sin autorrelleno.
2. **Flujo administrativo en producción.**
   - Está apagado: `MONITOREO_PRODUCCION_FLUJO_ADMIN=0`.
   - Para encenderlo, Monitor exige consentimiento verificable y una copia externa del diario en otra unidad
     (`MONITOREO_DIARIO_COPIA`, por ejemplo en D:).
   - Lo decide Diego.
3. **Puesto Forms aislado.**
   - Sus reglas de cortafuegos se crearon como administrador para 9370, 9380 y 9399 (los puertos de E14).
   - En los puertos del perfil hacen falta reglas nuevas: **requiere autorización expresa** y no se crean aquí.
   - Alternativa: el perfil operativo sustituye a E14 en sus puertos. Entonces no podrían correr a la vez.
4. **`huella.key` de Forms** está en claro (carpeta protegida o 0600), no cifrada con DPAPI. Está en los respaldos;
   Forms ya avisa de que exige un medio cifrado.
5. **Datos reales:** no se usan hasta tener la base legal y el consentimiento verificables (regla permanente).
6. **Reenvíos:**
   - Una pérdida de conexión durante una operación nunca provoca un reenvío automático.
   - Lo garantizan Forms (registro de operaciones y bloqueo de inciertas) y Monitor (inciertas que no se repiten).
   - E30 no cambia esa lógica. T8 solo añade el aviso de las inciertas de más de 24 h.

## T13 · Monitor deja de elegir la interfaz (D-1)

En producción, `monitoreo/captura/portal.py::navegador()`:
- no consulta el gestor de conexiones;
- no fija la IP de origen (`local_address=None`);
- no cambia de conexión a mitad de una operación (`cambiar_conexion` → None).

El tráfico sigue la ruta del sistema. En laboratorio sigue el gestor de siempre, para no cambiar E14, salvo con
`MONITOREO_RUTA_SISTEMA=1`. Lo cubre `tests/test_e30_ruta_sistema.py`.

**Lo que no se afirma:** que NE dirija el tráfico. NE observa e informa. La prueba física P3 comprobará qué enlace se usa
realmente al cortar uno.
