# E30 · Candidata paralela y pruebas físicas P0–P7

**Nada de esto está hecho todavía.** Son pruebas para la MSI con datos **ficticios**. Los envíos van **solo al portal
propio** (127.0.0.1). Una prueba simulada en la nube **no** cuenta como física.

Lo que necesita una autorización expresa de Diego está marcado con **[AUTORIZACIÓN]**.

## Candidata paralela (Fase 6)

- **Carpeta propuesta:** `D:\Cauce\candidata-e30`. Va en D: porque C: tenía unos 13 GB libres (05-12) y D:\Cauce es la
  ubicación preferente de paquetes y paralelas.
- **Puertos (+600):**

| Componente | Puerto |
|---|---|
| Monitor | 8700 |
| Forms | 9465 |
| Network Engine | 9480 |
| Portal propio | 9470 |
| Portal de citas | 9475 |

- **Choques:** ninguno con ninguna instalación conocida (`python scripts\distribucion\puertos.py`). E14 (8600/9365/9380/
  9370/8200/9399) puede seguir en marcha a la vez.
- **Sin puesto aislado:** sus reglas de cortafuegos son las de E14. Crear otras exige administrador **[AUTORIZACIÓN]**.
- **Publicador de nodos:** apagado. **Consultas:** pausadas.
- **E14 no se toca:** el instalador se niega a instalar dentro de `cauce-lab-e14` o de sus respaldos.

### Paquete

```
set CAUCE_E10_VERSIONES=<clon NE>\scripts\distribucion\manifiesto.json
python scripts\e14\crear_paquete_e14.py
python scripts\e14\crear_paquete_e14.py --verificar <zip>
```

El paquete lleva NE como `git bundle` (commit exacto) y un manifiesto con:
- los commits de Monitor, Forms y el coordinador;
- `instalacion` (+600, citas 9475, archivo de versiones).

## P0 · Antes de instalar (solo lectura)

> **Sustituido por `E31_ACEPTACION_FISICA.md` (§3).** Antes de instalar no existe todavía el clon de la candidata, así
> que los pasos de abajo que lo usan no se pueden hacer; E31 trae las comprobaciones previas que sí se pueden.

1. Desde el clon de la candidata (solo después de P1), `python scripts\distribucion\puertos.py --ocupacion`. Ningún puerto
   de la candidata debe estar ocupado; si hay alguno, la salida dice **qué proceso** lo ocupa.
2. `D:\Cauce\candidata-e30` no existe o está vacía, y hay más de 3 GB libres en D:.
3. Ejecutar `python scripts\distribucion\combinacion.py verificar --monitor ... --forms ...` con los clones del
   paquete: 12/12 OK.
4. `crear_paquete_e14.py --verificar <zip>` sin fallos. Desde la nube, Forms da 403 en codeload; en la MSI debe pasar.

## P1 · Instalación

1. Ejecutar `INSTALAR_CANDIDATA.cmd D:\Cauce\candidata-e30` desde el paquete. Debe terminar en OK y crear
   `ejecutar.cmd` con +600 y citas 9475.
2. `estado.json`:
   - commits iguales al manifiesto;
   - `navegador_forms.ok = true` con su versión;
   - Forms con `requirements.lock`.
3. **Sin Chromium:** con la descarga bloqueada (cable quitado durante `playwright install`), la instalación debe
   **fallar** y dejar la anterior.
4. **DPAPI:** preparar un perfil operativo de prueba en `D:\Cauce\operativo-prueba` y abrir los `.dat` de `secretos\`.
   El contenido debe ser binario, no texto legible. Pasar después `perfil_operativo.py comprobar`.
5. **Cuenta restringida:** comprobar que el Chromium de Forms arranca **como la cuenta del puesto aislado** solo si
   Diego autoriza usar ese puesto con la candidata **[AUTORIZACIÓN]**.

## P2 · Jornadas con datos ficticios

1. Ejecutar `ejecutar.cmd iniciar --real`, una jornada de 6 expedientes ficticios contra el portal propio y
   `e10.py validar rapido`. Debe dar 16 PASA; en Linux faltaba el comando `ip`.
2. `ejecutar.cmd situacion`: `publicador_nodos.efectivo = false`, y el registro de paradas con un arranque.

## P3 · Fallos parciales y pérdida de conectividad

1. Matar Monitor, Forms y NE uno por uno con el Administrador de tareas. `ejecutar.cmd paradas` debe registrar
   `proceso_terminado` con su código de salida en Windows, sin inventar la causa.
2. Quitar Wi‑Fi o Ethernet en mitad de un envío de prueba al portal propio:
   - la operación queda **incierta** y **no se reenvía**;
   - Monitor muestra el aviso;
   - el enlace usado lo decide Windows (T13), no Monitor.

## P4 · Recuperación de operaciones inciertas

Dejar una incierta y comprobar estos tres puntos:
- con `MONITOREO_INCIERTA_ANTIGUA_H=1`, a la hora aparece el aviso de antigüedad (T8);
- nada se desbloquea solo;
- la revisión en Forms y después en NE la cierra.

## P5 · Reinicio real de Windows **[AUTORIZACIÓN]**

1. Opcional: `ejecutar.cmd arranque activar --crear-tarea-real`. Solo si Diego autoriza crear la tarea.
2. Reiniciar la MSI. Al volver, `ejecutar.cmd paradas` debe mostrar:
   - `parada_inesperada` con «no demostrada»;
   - los eventos de Windows 1074/6006/6008 si los hay.
   Al iniciar se registra la `recuperacion`.
3. Desactivar la tarea: `ejecutar.cmd arranque desactivar --crear-tarea-real`.

## P6 · Suspensión y estabilidad larga

1. Suspender 10 minutos con la candidata en marcha y reanudar. Los motores deben volver a responder. El vigía anota el
   hueco de latidos.
2. Dejar 8 h en marcha. RAM de Monitor por debajo de 150 MB; sin crecimiento sostenido.

## P7 · Restaurar y desinstalar

1. `ejecutar.cmd respaldar` y después `ejecutar.cmd restaurar <respaldo>`. Los datos deben volver y el publicador debe
   quedar **apagado** tras restaurar (T1).
2. Ejecutar `ejecutar.cmd desinstalar`. Quita solo los **programas** de la candidata y conserva datos y respaldos; la
   carpeta `D:\Cauce\candidata-e30` se borra a mano. Comprobar E14 intacta con la foto de E31 (§3, 0.5) y con
   `compatibilidad_e14.py`. (Antes de E31, `desinstalar` también borraba lo compartido con E14: corregido.)

## Lo que no se prueba aquí

- Datos reales y portales externos.
- Multinodo y Cloudflare (D4).
- Cambios en Windows, cortafuegos o controladores.
