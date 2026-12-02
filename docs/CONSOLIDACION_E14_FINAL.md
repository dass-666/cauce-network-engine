# E14 consolidada · commits definitivos (2 de diciembre de 2026)

Solo laboratorio, datos ficticios. Fusionado con **commit de fusión** (sin squash), ramas originales conservadas.

| Motor | PR | Commit en la rama principal | Árbol |
|---|---|---|---|
| Network Engine (`main`) | #20 (incluye el coordinador #19, fusionado con él) | `55966cb` | idéntico a `claude/integracion-e14` (`689ac22`) |
| Forms (`main`) | #9 | `7a93cb7` | idéntico a `claude/integracion-e14` |
| Monitor (`master`) | #22 | `75731a4` | idéntico al commit de la candidata `0e751dd` |

Commits fijados de la candidata (`versiones_e14.json`), todos alcanzables desde las ramas principales: Monitor `0e751dd`, Forms `1306e2a`, coordinador `d233945`.
PR de Monitor #4, #5 y #17 siguen abiertos para revisión posterior (chocan con la rama E14).

## Fallos conocidos de la CI de Monitor (no bloqueantes; sin ocultarlos ni desactivar pruebas)

1. `Windows · PostgreSQL preinstalado (experimental)`: `continue-on-error: true` en `ci.yml`; depende del PostgreSQL de la imagen del ejecutor de Windows. Queda en rojo, visible.
2. `Investigación integración HTTP · Windows · repetición 1`: `continue-on-error: true`; trabajo de investigación de una intermitencia ya conocida.

### Fallo registrado: `test_two_schedulers_only_one_works_and_failover[postgres]`

- Trabajo `Windows · PostgreSQL preinstalado (experimental)`, job **143647853513** (ejecución 46933272967, commit `e142eeb` del PR #22 de Monitor): https://github.com/dass-666/Cauce-monitor-engine/actions/runs/46933272967/job/143647853513
- Prueba `tests/test_recovery.py:75`: tras detener el planificador líder y esperar 1,0 s, el segundo seguía `EN_ESPERA` y se esperaba `LIDER` con recuperación registrada.
- En el registro de preparación aparece también el aviso `relation "observadores_config" does not exist` (ProgrammingError de PostgreSQL).
- **Causa no determinada.** No hay evidencia concluyente de que sea un problema de tiempos ni de otra naturaleza; no se atribuye. Queda como fallo abierto del trabajo experimental, no bloqueante.

### Otras pruebas que fallaron y pasaron al repetir (mismo árbol; causa tampoco determinada)

`test_supervisor_v222::test_recuperacion_tras_reiniciar_el_programa[postgres]`, `test_repeticion_del_escenario_intermitente[postgres-N]` y el recorrido de calendario de «Reservaciones de laboratorio · Windows». Pendiente investigarlas sin quitar ni relajar la comprobación.
Tras fusionar, `master` de Monitor no lanzó CI propia: la evidencia es la CI del PR #22.

## Pendiente

Arranque conjunto de los tres motores en una instalación independiente: no es posible mientras E14 corre (comparten el puerto 8200, que fija el portal de citas). Se hace cuando E14 no esté en uso. La comprobación estática de la instalación independiente (commits, versiones) fue correcta.

### Continuidad física y salida pública de los nodos remotos (sin validar)

1. Dos enlaces de internet a la vez de forma permanente: falta repetir con el teléfono conectado (la directiva de Windows soltaba la Wi‑Fi).
2. Servidor propio accesible desde ambas conexiones, con IP pública y que informe la IP que ve: sin él no se valida la conmutación real ni la salida pública.
3. Segundo nodo remoto o segundo enlace del nodo: con un solo nodo no hay a dónde conmutar; la salida pública del nodo sigue «NO verificada».
4. Recuperación y restricción reales del servicio en un nodo: solo hay pruebas automáticas.
5. Corte físico real de la conexión: detección por sondeo probada, no con el cable.
6. Pruebas físicas F4–F9, túnel con Ronaldo y apagado real.

