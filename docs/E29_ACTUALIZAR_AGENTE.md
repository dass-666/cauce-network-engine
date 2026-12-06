# E29 · Actualizar el agente de un nodo existente (caso: agente 0.1.0 de Ronaldo)

**Preparado, NO instalado ni enviado a nadie.** Lo ejecuta quien administra el equipo del nodo, con el agente detenido. Todo es
local: no contacta con la MSI, ni con Cloudflare, ni con servicios de salud, y no arranca el agente.

## Qué conserva (y comprueba que conserva)
Identidad (`node_id`), archivo de configuración, carpeta de datos (credencial `tokens.dat`, auditoría, resultados, operaciones),
escucha y destinos, y el **modo de arranque** (no se toca: es la misma orden de siempre). Tras reemplazar el código se compara
todo con una foto previa; si algo difiere (identidad, datos, credenciales, cadena de auditoría) o el código nuevo no carga,
**vuelve solo al código anterior**. Además deja un respaldo (código anterior, datos, configuración y foto) junto a la carpeta.

## Qué cambia
Solo la carpeta `cauce` del código (el agente nuevo agrega firma de salud, conexiones, diario de operaciones, recuperación por lectura
y los cierres de seguridad de E27.1). La configuración antigua sigue siendo válida tal cual.

## Evidencia (laboratorio, no físico)
`tests/test_e29_actualizar_agente.py` usa el código REAL del agente anterior (commit b929551, versión 0.1.0), crea con él la
credencial y la auditoría, actualiza, arranca el nuevo con la MISMA credencial y comprueba identidad, credencial, cadena de
auditoría; además la reversión ante código roto, el rechazo de un paquete manipulado, la negativa con el agente en marcha, la
restauración y la supervisión del 0.1.0 por el coordinador actual. **No** se probó en el equipo de Ronaldo (su carpeta, Python y
Windows pueden diferir; por eso existe `inspeccionar` antes de tocar nada).

## Pasos en el equipo del nodo (intervención breve; ver ENCARGO)
```
python actualizar_agente.py inspeccionar --codigo <carpeta con «cauce»> --config <nodo.json>     (solo lectura; guardar la salida)
python actualizar_agente.py actualizar   --paquete cauce-agente-<commit>.zip --codigo … --config …
python -m cauce.remote salud importar <entrega.json>                       (cifra la credencial y borra el archivo)
python actualizar_agente.py configurar-salud --codigo … --config … --id casa-ronaldo-g1
python -m cauce.remote agent --config <nodo.json>                          (la misma orden de arranque de siempre)
```
Antes: comprobar el SHA256 del paquete contra el valor que dé Diego por otro canal. Marcha atrás:
`python actualizar_agente.py restaurar --respaldo <carpeta cauce-agente-respaldo-…> --codigo …` (código; `--datos` restaura también datos).

## Qué hay que saber antes (no verificado)
- La carpeta real del código, la versión de Python y cómo arranca el agente en el equipo de Ronaldo son **desconocidas**: el informe
  de la MSI solo dice «0.1.0», `nodo-prueba`, `100.100.24.25:8790`, `DESKTOP-6E92VDJ`. `inspeccionar` lo confirma sin cambiar nada.
- Se supone Python ≥ 3.10 (el agente anterior ya lo exigía).
