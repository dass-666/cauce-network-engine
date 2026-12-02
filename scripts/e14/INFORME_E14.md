# Cauce E14 · informe de entrega del candidato (2026-11-29)

Candidato E14 instalado en `C:\Users\MSIGF\cauce-lab-e14`, con acceso «Cauce E14» en el escritorio. Solo laboratorio:
portal propio en 127.0.0.1 y expedientes ficticios. E11, E12, E13, `C:\cauce-msi` y `C:\cauce-coincidencia` no se
tocaron. Nada fusionado. La modalidad automática sigue apagada. Ninguna firma hecha en nombre de nadie: se usa la firma
de aislamiento vigente (29 días restantes al entregar).

## 1. Commits

| Motor | Rama | Commit |
|---|---|---|
| Monitor | `claude/project-thread-91e9y6` | `f5bf493` |
| Forms | `claude/project-thread-91e9y6` | `8466d40` |
| Network Engine | `claude/project-thread-91e9y6` | el que contiene este informe (ver `git log`) |

## 2. Qué quedó COMPROBADO en este equipo (con la cuenta restringida y la firma reales)

- **Puerta de seguridad → lanzamiento de Forms (S1–S10, PASA).** Monitor arranca Forms solo si en ese momento la firma
  es válida, la cuenta es la firmada y la prueba de aislamiento ejecutada como esa cuenta da «denegado». Arranca el proxy
  con una credencial temporal, lanza Forms como `cauce_conector` dentro de un Job, comprueba que quien escucha es esa
  cuenta, y al cerrar revoca la credencial, para el proxy y deja 0 procesos de la cuenta. Bloquea con evidencia
  manipulada, con otra cuenta, con permisos ampliados y con la firma vencida. Si Monitor muere de golpe, Windows cierra
  Forms y el proxy muere con él. La sonda detectó sola una carpeta con permisos demasiado abiertos (el TEMP del usuario).
- **Recuperación ante incidentes (I1–I6 + reglas generales, PASA con Forms aislado).** Forms cerrado antes y durante
  el envío; portal que recibe y no responde; petición que no llega; Monitor muerto durante la conciliación; proxy caído;
  todos los procesos muertos a mitad de un envío. En todos: 0 expedientes duplicados en el portal, ninguna operación
  incierta convertida en nueva, Forms nunca reenvía por su cuenta, el historial se conserva y los registros y la
  auditoría no contienen los datos (ficticios) de las personas.
- **Instalación.** Instalación limpia con los tres commits, arranque aislado, panel sin terminal, pantalla «Estado de
  Cauce» vista en el navegador, y **actualización fallida provocada**: la instalación anterior se restauró sola y los
  datos quedaron respaldados con huella.
- **Network Engine caído y de vuelta, y corte de enlace simulado**: Monitor lo indica, sigue respondiendo y se
  reengancha solo.
- **Rendimiento (medición real, 20 de 20 expedientes, Forms aislado).**

| | E13 (referencia) | E14 |
|---|---|---|
| Tiempo por expediente | 5,8 s | 5,79 s (p95 5,91) |
| Preparar el formulario | — | 5,14 s (89 % del total) |
| Enviar / conciliar | — | 0,55 s / 0,07 s |
| Forms + Chromium, RAM | «≈1,4 GB» | **637 MB de media, 702 MB máx.** |
| Monitor / Network Engine | 134 MB / 31 MB | 134 MB / 31 MB |

  La cifra de 1,4 GB de E13 estaba mal medida: en Windows el Python de un entorno virtual es un lanzador más el
  intérprete real, y la medición contaba dos veces todo el árbol. Medido bien, E13 habría dado unos 700 MB.
  Reducción real en E14: Chromium arranca sin servicios de fondo que un formulario no usa (701 → 637 MB, −9 % sobre el
  total de Forms; −13 % en Chromium medido aparte). Cada expediente sigue en un contexto nuevo que se cierra: el
  aislamiento entre expedientes no cambió ni se reutilizan sesiones.
  Cuello de botella: el 89 % del tiempo es «preparar», y dentro de él domina la escritura carácter a carácter con
  pausa fija de 35 ms y las esperas a que la página se asiente; Chromium en sí tarda 0,3 s. Bajar la pausa a 10 ms
  ahorraría unos 0,8 s por expediente y a 0 ms unos 2 s, pero esa pausa es parte de cómo Forms detecta pérdidas de
  foco: no se cambió. Queda como parámetro (`CAUCE_TYPING_DELAY_MS`) para decidirlo con pruebas en el portal real.

## 3. Qué quedó SIMULADO (no cuenta como prueba física)

- **Resiliencia de red (N1–N10 y sesión de navegador, PASA SIMULADO).** Relé de fallos propio delante del servidor de
  validación propio, todo en 127.0.0.1: latencia, pérdida, caída y vuelta, enlace que se traga el tráfico, respuesta
  perdida, respuesta incompleta, petición incompleta, cortes a mitad de serie y escrituras sin clave de idempotencia.
  0 duplicadas y 0 perdidas en todos; la pestaña sobrevivió sin recargar a una caída de 6 s. Equivalen a F4, F5, F8 y
  F9 **solo como simulación** (F4s–F9s): no los aprueban.
- **«Apagón» (I6)**: se mataron todos los procesos a la vez. No es un corte eléctrico: no prueba escrituras en caché
  perdidas por Windows.

## 4. Fallos corregidos

- **CI de Monitor, fallo 1:** el archivo PID de la prueba se escribía en dos pasos y se leía vacío. Ahora es atómico.
- **CI de Monitor, fallo intermitente real:** la evaluación de recuperación leía el diario antes que su ancla; un
  evento de otro hilo entre ambas lecturas parecía un diario truncado y bloqueaba el portal sin motivo. Reproducido
  aquí (2 de 20 recorridos) y corregido (24 de 24 después). No se pudo demostrar que el 48/49 del run 46230730741 fuera
  exactamente esto: ahora el recorrido conserva los registros para que un fallo futuro se explique solo.
- **`puede_lanzar`** lanzaba la sonda sin `SYSTEMROOT` (no respondía nunca en Windows).
- **Medición de memoria** de E13 (contaba doble).
- Prueba de latencia del observador que fallaba fuera de UTC.

## 5. Seguridad: 10 hallazgos de la revisión dirigida

| # | Hallazgo | Estado |
|---|---|---|
| 1 | Forms: la URL del perfil no entraba en la aprobación | Corregido (huella nueva; los perfiles antiguos piden nueva aprobación) |
| 2 | Forms: la API local aprobaba, importaba y enviaba sin credencial | Corregido (testigo de sesión obligatorio; canal de Monitor limitado a sus rutas) |
| 3 | `C:\cauce-coincidencia` modificable por cualquier cuenta local | **Sin tocar** (instalación operativa): decisión del dueño |
| 4 | Monitor: un respaldo manipulado se restauraba | Corregido (manifiesto firmado; `--sin-verificar` explícito y anotado) |
| 5 | Monitor no autenticaba al puesto Forms | Corregido (secreto por sesión + reto: Forms demuestra tenerlo antes de recibir datos) |
| 6 | Network Engine dejaba el token de administrador en su registro | Corregido |
| 7 | El navegador del observador heredaba los secretos de Monitor | Corregido |
| 8 | Proxy: un nombre de host mal formado tumbaba el hilo sin registro | Corregido |
| 9 | Alta y baja de observadores sin auditoría | Corregido |
| 10 | Término de búsqueda en el registro de accesos | Pendiente (bajo) |

Además: la carpeta TEMP del usuario tiene «Todos: control total» (lo puso otro programa). Cauce no instala código ahí y
la sonda lo detecta, pero conviene restringirla. Dependencias: `pip-audit` sin vulnerabilidades conocidas en Monitor y
Forms.

## 6. Integración de los tres motores

- **Contratos:** sin cambios incompatibles. Forms añade campos opcionales (etapas, veredicto) y cabeceras opcionales
  (`X-Cauce-Monitor`, `X-Cauce-Reto`, `X-Cauce-Prueba`). Un Forms anterior a E14 no sabe responder al reto y Monitor se
  niega a enviarle datos, diciéndolo.
- **Identidad de operaciones y expedientes:** el expediente viaja con su referencia estable; Forms la guarda como HMAC
  y Monitor concilia expediente por expediente. Conciliar dos veces da el mismo resultado.
- **Estados coherentes:** comprobado en los incidentes (incierta ↔ POR_REVISAR, confirmada ↔ RECIBIDO, nada ↔ SIN_ENVIO).
- **Arranque y cierre ordenados, huérfanos y duplicados:** el panel arranca y cierra todo; el cierre pasa por Monitor
  (revoca y limpia); no puede haber dos puestos; E14 y E13 se excluyen; al arrancar se limpian restos de la cuenta.
- **Versiones:** la combinación va fijada por commit y el instalador la verifica.

## 7. Forms: formularios complejos (laboratorio)

Diez formularios propios nuevos y 41 pruebas con Chromium real: etapas, condicionales, listas dependientes,
validaciones dinámicas, obligatorios tardíos, estructura cambiante, vuelta atrás, errores, caducidad de sesión y campos
ambiguos. Forms devuelve `PUEDE_CONTINUAR` o `NECESITA_PERSONA` con un motivo; ante la duda, persona. «Siguiente» no
es un envío; el envío final sigue protegido. CAPTCHA: se detecta y se detiene.
Limitaciones: la interfaz web de Forms aún no ofrece el recorrido por etapas (solo API); asistentes que guardan cada
etapa en el servidor se detienen; listas dependientes de un solo nivel; nada probado en portales reales.

## 8. Limitaciones y riesgos que siguen abiertos

- **Chromium retransmite por su cuenta** una petición cuya conexión se corta (visto en I3: dos peticiones con la misma
  ficha; el portal propio, idempotente, contó una). Por eso el envío automático sigue bloqueado en portales sin
  idempotencia.
- La prueba de aislamiento no se repite con el puesto abierto: un cambio de permisos hecho en ese rato se detecta en la
  siguiente apertura.
- Las evidencias A1–A11 firmadas se obtuvieron con E13; E14 usa la misma cuenta y reglas y repite la sonda sobre sus
  propias carpetas en cada apertura, pero no hay un A1–A11 propio de E14.
- E14 y E13 comparten puertos: no pueden estar abiertas a la vez.
- Los datos de Forms aislado viven en una carpeta que solo lee la cuenta restringida: el respaldo de E14 no puede
  incluir su registro de operaciones sin pasar por Forms. Pendiente una exportación desde Forms.

## 9. Pendientes reales para un piloto institucional autorizado

1. Autorización institucional escrita y dominios autorizados (hoy: ninguno; el proxy arranca vacío).
2. Decidir sobre `C:\cauce-coincidencia` y la carpeta TEMP (permisos), que son del equipo y no de E14.
3. F4–F9 físicos con dos enlaces y servidor en otro equipo, y F4t–F9t por Tailscale: necesitan el equipo de Ronaldo
   con su autorización.
4. Prueba con un apagado real de Windows y con el portal real (formularios complejos, pausa de escritura).
5. Renovar la firma de aislamiento antes de que venza y, si se quiere, un A1–A11 propio de E14.
6. Exportación del registro de operaciones de Forms aislado para los respaldos; recorrido por etapas en su interfaz.
7. Revisar y fusionar las tres ramas cuando el dueño lo decida.
