# E27.1 · Procedimiento físico MÍNIMO para B y C (reutiliza el asistente A–G)

**Ámbito:** solo una copia de VALIDACIÓN de Network Engine + Monitor en la MSI. E14 no se toca. Producción apagada. Sin
portales externos: el único destino es tu servicio de salud propio (`docs/E27_SERVICIO_SALUD_B_C.md`).

Se responden tres preguntas por separado: **a)** ¿cada enlace llega a internet?, **b)** ¿las consultas autorizadas
siguen cuando cae el enlace en uso? (NO hace falta que las IP públicas sean distintas), **c)** ¿son proveedores
independientes? (informativa, aparte).

## Antes (una vez; requiere a Diego)
1. Servicio de salud desplegado y `guardar_secreto_salud.py --comprobar …/v1/salud` → `servicio_de_salud: true`.
2. Copia de validación arrancada con E14 **detenido** (comparten puertos). En su configuración, el nombre
   `cauce-salud.<sub>.workers.dev` en `continuity.own_hosts` y en `lab.allowed_hosts`.
3. «Conexiones → Continuidad»: principal = Wi‑Fi, respaldo = teléfono USB, objetivo =
   `https://cauce-salud.<sub>.workers.dev/v1/salud` (sin clave en la dirección: NE la rechaza), intervalo 5 s.
   «Credencial del servicio de salud: configurada».

## B · Disponibilidad (≈5 min)
1. Cable de red desconectado. Wi‑Fi encendido. Teléfono por USB con anclaje y **datos móviles**.
2. Activa las consultas seguras; espera 3 consultas «ok».
3. Monitor → Validaciones → B → «Tomar lectura».
4. **PASA** si Wi‑Fi y teléfono disponibles, Ethernet fuera, la consulta salió por Wi‑Fi (socket verificado) y la
   respondió el servicio de salud externo. «Salida sin demostrar» = el objetivo sigue siendo 127.0.0.1 o falta la firma.

## C · Continuidad (≈5 min)
1. Situación de B. Lectura «antes».
2. Apaga el Wi‑Fi desde la bandeja. Cuando «Red» lo marque caído (E26: 13–15 s), lectura «durante».
3. Enciende el Wi‑Fi. Cuando NE vuelva a la principal (E26: ~26 s), lectura «después».
4. **PASA** si: antes por Wi‑Fi, durante por el teléfono con una conmutación registrada, después otra vez por Wi‑Fi, y
   las tres respondidas por el servicio externo. **No** exige IP públicas distintas.
5. Debajo, aparte, «Independencia de proveedor»: salidas distintas / misma salida / sin evidencia. «Misma salida» no
   hace fallar C; dice que no hay independencia de proveedor (p. ej. el teléfono compartía el Wi‑Fi de casa).

## Después
- Desactiva las consultas seguras, detén la copia de validación, arranca E14 como estaba.
- Copia el informe del asistente a `Cauce-AI-Center\validacion-e27-bc\`. Ninguna captura debe mostrar el secreto (no
  aparece en ninguna pantalla de Cauce; tampoco lo teclees en la barra del navegador).

## Qué NO prueba esto
- No prueba el proveedor (solo un indicio) ni que una sesión de navegador sobreviva al cambio (eso es D/E).
- No prueba el agente remoto multiconexión en hardware: eso es la prueba distribuida futura (abajo).

---

# Prueba distribuida futura (MSI + Ronaldo + tercer nodo) — NO ejecutar ahora

**Requisitos previos:** E27 revisado y fusionado por Diego; B y C físicas aprobadas; autorización de Ronaldo y del
titular del tercer equipo; servicio de salud en marcha.

| Paso | Dónde | Evidencia que cuenta |
|---|---|---|
| 1 | Cada nodo: `scripts/e27/incorporar_nodo.py comprobar` | requisitos OK (Python, Tailscale, adaptadores) |
| 2 | Coordinador: alta de domicilio con autorización y servicios permitidos | `locations.json` con `authorization_ref` |
| 3 | Cada nodo: configuración generada con ≥2 enlaces y continuidad | `info()` con `features: links` |
| 4 | Coordinador: barrido de 30 min | estados por enlace, sin «ruta_distinta» |
| 5 | Ronaldo corta su enlace principal 2 min | `link_used` = respaldo, `continuity.switched` |
| 6 | Servicio de salud responde por cada enlace; independencia aparte | `evidencias`: continuidad e independencia |
| 7 | 429 en un servicio PROPIO de laboratorio | servicio pausado para TODOS; 0 cambios de enlace |
| 8 | Revocar el tercer nodo | 403 `node_revoked`; token borrado |

Resultado esperado: informe con las 6 evidencias por enlace, separado de la simulación.

---

# Encargo breve para Ronaldo — REDACTADO, NO ENVIADO

> Hola Ronaldo. Cuando Diego te lo confirme (todavía no), te pediría unos 20 minutos con tu PC:
> 1. Ejecutar `python scripts\e27\incorporar_nodo.py comprobar` y mandarle a Diego el resumen que imprime (no contiene
>    claves ni IP públicas).
> 2. Si Diego lo autoriza, `incorporar_nodo.py configurar` con tus dos conexiones (cable y teléfono) y arrancar el agente.
> 3. Cuando Diego te avise, desconectar el cable 2 minutos y volver a conectarlo.
> No hace falta abrir puertos, cambiar el cortafuegos ni instalar nada más que lo que ya tienes (Python y Tailscale).
> Puedes retirarte en cualquier momento con `incorporar_nodo.py retirar`.
