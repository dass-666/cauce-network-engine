# E27 · Procedimiento físico definitivo para B y C (reutiliza el asistente A–G)

**Ámbito:** solo una copia de VALIDACIÓN de Network Engine + Monitor en la MSI. E14 no se toca. Producción apagada. Sin
portales externos: el único destino es tu servicio eco propio (`docs/E27_SERVICIO_ECO_B_C.md`).

## Antes (una vez)
1. Servicio eco desplegado y comprobado en el navegador (devuelve tu IP pública).
2. Copia de validación arrancada con E14 **detenido** (comparten puertos). En su configuración:
   `continuity.own_hosts` y `lab.allowed_hosts` incluyen el nombre del servicio eco.
3. En «Conexiones → Continuidad»: principal = Wi‑Fi, respaldo = teléfono USB, objetivo =
   `https://<servicio-eco>/<CLAVE>/ip`, intervalo 5 s.

## B · Wi‑Fi y teléfono por USB (≈5 min)
1. Cable de red desconectado. Wi‑Fi encendido. Teléfono por USB con anclaje activo **y datos móviles** (no compartiendo
   el Wi‑Fi de casa: en el teléfono, Wi‑Fi apagado).
2. Activa las consultas seguras. Espera a ver 3 consultas «ok».
3. Monitor → Estado de Cauce → Validaciones → B → «Tomar lectura».
4. **PASA** solo si: Wi‑Fi y teléfono disponibles, Ethernet sin enlace, la consulta salió por Wi‑Fi (socket verificado)
   y la salida observada es **pública**. Si dice «salida sin demostrar», el objetivo sigue siendo 127.0.0.1.

## C · Conmutación y vuelta (≈5 min)
1. Situación de B. Lectura «antes».
2. Apaga el Wi‑Fi desde la bandeja (no desenchufes nada más). Cuando «Red» lo marque caído (E26 midió 13–15 s), lectura
   «durante».
3. Enciende el Wi‑Fi. Espera a que NE vuelva a la principal (E26: ~26 s), lectura «después».
4. **PASA** solo si además el servidor externo vio **IP públicas distintas** por Wi‑Fi y por teléfono. Si son iguales,
   **FALLA** (no son salidas independientes); no se repite para «conseguir» el verde.

## Después
- Desactiva las consultas seguras, detén la copia de validación, arranca E14 como estaba.
- La evidencia queda en el asistente (JSON con lecturas). Copia el informe a `Cauce-AI-Center\validacion-e27-bc\`.

## Qué NO prueba esto
- No prueba el proveedor ni que una sesión de navegador sobreviva al cambio (eso es D/E con servidor propio).
- No prueba el agente remoto multiconexión en hardware: eso es la prueba distribuida futura (abajo).

---

# Prueba distribuida futura (MSI + Ronaldo + tercer nodo) — NO ejecutar ahora

**Requisitos previos:** E27 revisado y fusionado por Diego; B y C físicas aprobadas; autorización de Ronaldo y del
titular del tercer equipo; servicio eco en marcha.

| Paso | Dónde | Evidencia que cuenta |
|---|---|---|
| 1 | Cada nodo: `scripts/e27/incorporar_nodo.py comprobar` | requisitos OK (Python, Tailscale, adaptadores) |
| 2 | Coordinador: alta de domicilio con autorización y servicios permitidos | `locations.json` con `authorization_ref` |
| 3 | Cada nodo: configuración generada con ≥2 enlaces y continuidad | `info()` con `features: links` |
| 4 | Coordinador: barrido de 30 min | estados por enlace, sin «ruta_distinta» |
| 5 | Ronaldo corta su enlace principal 2 min | `link_used` = respaldo, `continuity.switched` |
| 6 | Servicio eco ve IP públicas distintas por enlace y por domicilio | veredicto `salidas_distintas_verificadas` |
| 7 | Simular 429 en el eco (bandera de laboratorio) | servicio pausado para TODOS; 0 cambios de enlace |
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
