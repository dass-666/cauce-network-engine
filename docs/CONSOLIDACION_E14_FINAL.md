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

Pruebas intermitentes vistas en la consolidación (pasan al repetir; mismo árbol): `test_supervisor_v222::test_recuperacion_tras_reiniciar_el_programa[postgres]`, `test_repeticion_del_escenario_intermitente[postgres-N]` y el recorrido de calendario de «Reservaciones de laboratorio · Windows». Son pruebas de tiempos en ejecutores cargados; pendiente estabilizarlas sin quitar la comprobación.
Tras fusionar, `master` de Monitor no lanzó CI propia: la evidencia es la CI del PR #22.

## Pendiente

Arranque conjunto de los tres motores en una instalación independiente: no es posible mientras E14 corre (comparten el puerto 8200, que fija el portal de citas). Se hace cuando E14 no esté en uso. La comprobación estática de la instalación independiente (commits, versiones) fue correcta.
