# Acceso a internet de Forms aislado: solo destinos autorizados (E13)

## Estado actual (medido en la MSI)
- La cuenta `cauce_conector` **no tiene salida a la red**. Las reglas `cauce-conector-sin-red-v4` y `-v6` bloquean todo salvo 127.0.0.1, y la prueba A9 lo confirma: Monitor llega a 1.1.1.1:443 y la cuenta no.
- **El cortafuegos de Windows no filtra el tráfico de loopback (127.0.0.1).** La cuenta alcanza los 32 servicios locales en escucha: los lista `resultado_A1_A11.md`, comprobado abriendo y cerrando la conexión TCP sin enviar nada. Ahí la protección es la autenticación de cada servicio:
  - **Monitor E13 (8600):** pide sesión; la cuenta recibe 401, comprobado en A9.
  - **Relevo de Jarvis hacia Qwen (1235):** riesgo. Según su diseño, pone la credencial él solo, así que cualquier proceso local podría usarlo. Lo mismo hay que revisar en la API de Jarvis (8767/8768), en el puesto Forms de otras instalaciones (9365, que acepta cualquier proceso local) y en EventGhost (8888, escucha en 0.0.0.0).
  - Ninguno se tocó (Jarvis está fuera del alcance). Mientras no exijan autenticación, son el punto débil del aislamiento local.

## Arquitectura propuesta para salir solo a destinos autorizados

```
Chromium/Forms (cuenta cauce_conector, SIN red) ──► 127.0.0.1:<puerto> ──► proxy de salida (cuenta de Monitor) ──► internet
                                                     (Proxy-Authorization                │
                                                      con testigo por lanzamiento)       └─ solo CONNECT a host:443
                                                                                            de la lista autorizada
```

1. **El cortafuegos de la cuenta no cambia.** Sin salida directa, una página o un proceso que se salte el proxy no llega a ningún sitio.
2. **El proxy de salida es un proceso de Monitor** que escucha solo en 127.0.0.1:
   - Acepta únicamente `CONNECT host:443`.
   - El host debe estar en la **lista autorizada**. La guarda Monitor, la cuenta del conector no puede escribirla, y es la misma lista de dominios del puesto que exige la incorporación de dominios (paso 6).
   - Rechaza IP literales, nombres que resuelvan a rangos privados, loopback, enlace local o CGNAT/Tailscale, y cualquier otro puerto. Así se evita usar el proxy para llegar a la red local o a servicios propios.
   - Resuelve el DNS él mismo, así que la cuenta no necesita DNS.
3. **Autenticación del proxy:** Monitor crea un testigo aleatorio en cada lanzamiento y se lo pasa a Forms por su entrada estándar. Otro proceso local no lo conoce y recibe 407.
4. **Registro:** dominio, hora, bytes y resultado. Nunca contenido; el tráfico va cifrado de extremo a extremo y el proxy no lo inspecciona.
5. **Chromium** se lanza con `--proxy-server=127.0.0.1:<puerto>` y sin excepciones para la red local.
6. **D1 sigue mandando:** que un dominio sea alcanzable no autoriza a enviar. Sin garantía de idempotencia, el envío queda bloqueado.

**Estado:** es un diseño. No está implementado, y nada de Forms sale hoy a internet. Implementarlo requiere el proxy en Monitor o Network Engine, la opción de proxy en Forms y una prueba nueva: con el proxy, un dominio autorizado conecta, uno no autorizado da 403, una IP privada da 403 y una conexión directa sin proxy falla. No hace falta ninguna compra ni abrir puertos.
