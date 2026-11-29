# Cauce E14 · candidato instalable (laboratorio)

Network Engine + Monitor + Forms instalados juntos, en su propia carpeta, con Forms **aislado** (lo arranca Monitor como
la cuenta restringida, por la puerta de seguridad firmada). Solo laboratorio: portal propio en 127.0.0.1 y expedientes
ficticios. No sustituye ni toca E11, E12, E13, `C:\cauce-msi` ni `C:\cauce-coincidencia`.

## Usarlo sin terminal

Acceso directo del escritorio **«Cauce E14»** → se abre el panel:

| Botón | Qué hace |
|---|---|
| Iniciar Cauce | Arranca Network Engine, Monitor, el puesto Forms (aislado) y el portal propio, y abre «Estado de Cauce» |
| Detener todo | Cierre ordenado: Monitor cierra Forms, revoca la credencial del proxy y limpia la cuenta; después los motores |
| Abrir Cauce | Abre Monitor (pantalla «Estado de Cauce»), Forms y el portal propio |
| Copiar contraseña | Copia la contraseña de `admin` de Monitor al portapapeles (no se muestra) |
| Diagnóstico | Comprueba el equipo y la instalación (solo lee) |
| Respaldar datos | Respaldo con huella, con todo detenido (incluye los datos del puesto aislado) |

En Monitor, **«Estado de Cauce»** es la pantalla principal: estado de los tres motores, lo que necesita atención,
operaciones inciertas, perfiles aprobados, aislamiento y vigencia de la firma, y los botones para abrir o cerrar el
puesto Forms aislado. **«Abrir Forms»** está ahí: con el puesto aislado, la dirección de Forms la entrega Monitor.

## Instalar, actualizar y desinstalar

- `INSTALAR_E14.cmd <commit>`: instala **o actualiza**. Antes respalda los datos, aparta la instalación anterior y la
  **restaura sola si la nueva falla**. Comprueba Python, espacio, permisos, puertos y que no haya otra combinación en
  marcha. Después prepara el Forms de la cuenta restringida (sin administrador). Conserva datos y configuración.
- `DIAGNOSTICO_E14.cmd`: diagnóstico del equipo (también desde el panel).
- `RESPALDAR_E14.cmd` y `e14.py restaurar <zip>`: el registro de operaciones de Forms nunca retrocede al restaurar.
- `DESINSTALAR_E14.cmd`: quita los programas y conserva datos, informes y respaldos. Con `--borrar-datos` pide escribir
  una frase y borra también los datos (el respaldo previo se conserva). Nunca toca la cuenta restringida, sus permisos,
  los filtros de red ni las otras combinaciones.

## Por qué usa los puertos de E13

El aislamiento firmado (cortafuegos y filtros WFP de la cuenta `cauce_conector`) solo deja a esa cuenta llegar a
`127.0.0.1:9370` (portal propio), `9380` (Network Engine), `9399` (proxy de salida) y su rango `9400–9499`. Cambiar esos
puertos exigiría administrador y una firma nueva. Por eso **E14 y E13 no pueden estar en marcha a la vez**; cada orden
lo comprueba y avisa. La firma vigente de E13 sirve para E14: misma cuenta, mismas reglas; además, cada vez que se abre
el puesto, Monitor repite la prueba de aislamiento como esa cuenta sobre las carpetas de E14.

Si el equipo no tiene el aislamiento preparado y firmado, E14 lo dice y arranca Forms **sin aislar** (como E13): solo
datos ficticios. No degrada en silencio: si se pidió aislado y falta algo, Forms no arranca.

## Qué sigue bloqueado

- Datos reales: todo esto existe solo en laboratorio (`MONITOREO_ENTORNO` distinto de producción). El puesto aislado es
  una condición necesaria, no la única: faltan la autorización institucional y lo demás del piloto.
- Modalidad automática de Forms: apagada. Con el puesto aislado no se habilita.
- Portales externos: ninguno autorizado. El proxy de salida arranca con la lista de dominios vacía.

## Pruebas incluidas (`scripts/e14/pruebas` y `scripts/e14/resiliencia`)

| Guion | Qué es | Tipo de evidencia |
|---|---|---|
| `prueba_puesto_seguro_e14.py` | Puerta de seguridad → lanzamiento (S1–S10) | Física en este equipo, cuenta y firma reales |
| `incidentes_e14.py` | Fallos dirigidos (I1–I6): cierres, respuestas perdidas, reinicios | Provocados sobre la instalación real; sin apagado real de Windows |
| `resiliencia_red_e14.py` | Latencia, pérdida, caída, respuestas incompletas (N1–N10, F4s–F9s) | **Simulación** en 127.0.0.1; no aprueba F4, F5, F8 ni F9 |
| `medir_e14.py` | Tiempos y memoria por proceso | Medición real en este equipo |

Continuidad por túnel Tailscale (F4t–F9t) y pruebas con dos enlaces físicos y servidor en otro equipo: siguen
pendientes; necesitan el equipo de Ronaldo con su autorización.
