# Orden de fusión de los PR pendientes (E14) · NADA fusionado

Desarrollo funcional **congelado**. Comprobado en GitHub el 2 de diciembre de 2026. Los commits de la candidata son los de
`versiones_e14.json`; todos están en la rama `claude/project-thread-ftl439` de su repositorio.

## Estado de las pilas (cada PR apunta al anterior, no a `main`)

| Motor | Pila, de abajo (más cerca de `main`) a arriba | Sin PR propio |
|---|---|---|
| Network Engine (`main`) | #9 → #10 → #11 → #12 y #13 (los consolida #14) → #14 → #15 → #16 → #17 → **#18** (E14) | `claude/project-thread-3652j9` (81 por encima de #17; #18 apunta a ella) |
| Monitor (`master`) | `claude/lab-puerto-estable` → #18 → #19 → **#20** (E14). #17, #5 y #4 cuelgan de `lab-puerto-estable` | `lab-puerto-estable` (205 por encima de `master`) y `claude/project-thread-3652j9` (44 por encima de #19) |
| Forms (`main`) | #7 (consolida #3–#6) → #8 → E14 | `3652j9` (19 por encima de #8) y `ftl439` (2 por encima de `3652j9`) |
| Coordinador remoto (`main`) | **#19**, independiente, sin pila | — |

## Orden recomendado (de abajo arriba; después de cada fusión se vuelve a apuntar el siguiente PR a `main`/`master`)

1. **Network Engine**: #9, #10, #11, #14 (con #12 y #13), #15, #16, #17; abrir y fusionar el PR de `3652j9`; luego **#18**.
2. **Coordinador remoto #19**: en cualquier momento (no depende de la pila ni la pila de él). Mejor antes del primer arranque de E14 desde `main`.
3. **Forms**: #7, #8; abrir y fusionar `3652j9` y `ftl439` (la rama E14).
4. **Monitor**: abrir y fusionar `lab-puerto-estable` → `master`; #18, #19; abrir y fusionar `3652j9`; luego **#20**.
5. Orden entre motores: Network Engine → Forms → Monitor (Forms y Monitor leen contratos de Network Engine; si faltan, **bloquean** los envíos, nunca los permiten).

Reglas: usar **fusión con commit de fusión** (no «squash»), para que los commits fijados en `versiones_e14.json` y el del coordinador
(`d233945`) sigan existiendo en `main`; **no borrar ramas** hasta terminar; tras la última fusión, ejecutar `compatibilidad_e14.py` en una instalación
que no sea la de E14 en uso (`INSTALAR_CANDIDATA.cmd` en carpeta nueva).

Alternativa más corta (decide Diego): un único PR `ftl439` → `main` por motor. Lleva el mismo contenido (Network Engine 189 commits por
encima de `main`), pero pierde la revisión por pasos de la pila.
