# Incorporar un portal real autorizado (E13)

Cauce no rellena ni envía nada en un dominio externo mientras no se cumplan los pasos 1 a 5. La lista de dominios del
puesto Forms sigue vacía, y la modalidad automática solo existe para el portal propio.

| Paso | Quién | Cómo | Resultado que se guarda |
|---|---|---|---|
| 1. Autorización escrita | Diego y el dueño del portal | Documento firmado que permite automatizar el formulario, con su alcance | Referencia y huella SHA-256 del documento |
| 2. Análisis de solo lectura | Cauce | Menú, opción **B**: se autoriza el dominio solo para análisis (hay que escribir AUTORIZO). Después, opción **A** con la URL | `informes\analisis-…\evaluacion.md` |
| 3. Varias etapas | Cauce y la persona | La evaluación dice si el formulario tiene varias etapas, pero solo describe la que está visible. Cada etapa se analiza con su propia URL, si la tiene. Si no la tiene, la etapa queda para una persona | Una evaluación por etapa |
| 4. Duplicados (D1) | El dueño del portal | La evaluación busca indicios de protección, como un token de un solo uso o un campo `nonce`/`csrf`/`idempotency`. **Un indicio no es una garantía.** La garantía la da el dueño por escrito, o una prueba en SU entorno de pruebas: enviar dos veces lo mismo y comprobar que solo cuenta una | Garantía escrita o informe de esa prueba |
| 5. Perfil aprobado | La persona | Forms, sección P: importar el perfil de la vista previa, revisar las correspondencias y aprobar. Cualquier cambio exige aprobarlo de nuevo | Perfil aprobado con su huella |
| 6. Habilitar el dominio para rellenar | Diego | Añadirlo a la lista del puesto, solo para la modalidad **supervisada** o **manual** | — |

Sin el paso 4 no hay envío por Forms en ese dominio, ni supervisado ni automático. La persona puede rellenar con Forms
y enviar a mano (modalidad manual), pero el resultado queda «incierto» hasta comprobar el acuse.

Con datos personales reales hace falta además el aislamiento de Forms. Mientras `puede_lanzar()` siga en False
(Monitor, `conector/aislamiento.py`), solo se usan datos ficticios.
