# E29 · Preparación de las pruebas distribuidas y de las validaciones D a G

**Ninguna de estas pruebas se ha ejecutado.** Todo lo automático de E27/E29 es laboratorio o simulación y **no** cuenta como
validación física. Cada capacidad se declara aprobada solo con su propia evidencia física, una por una.

## Tres cosas distintas (no se mezclan)
| Nivel | Qué pregunta responde | Quién lo prueba | Estado |
|---|---|---|---|
| 1. **Continuidad local** de un domicilio | ¿Un domicilio con dos conexiones sigue consultando al caer la principal? | La MSI ya lo probó (B y C, E28) con SU Wi‑Fi y SU teléfono. Un nodo remoto lo repetiría con sus conexiones | MSI: PASA. Remoto: sin probar |
| 2. **Comunicación entre domicilios** | ¿La MSI ve al nodo, autenticado, y sabe su estado y sus conexiones declaradas? | MSI ↔ nodo por Tailscale; no usa servicios externos | Parcial (nodo visible el 03-12; agente 0.1.0 no informa conexiones) |
| 3. **Ejecución efectiva de consultas autorizadas desde el nodo** | ¿El NODO ejecutó una consulta firmada al servicio de salud propio, saliendo por SU internet, y el servicio vio una IP pública distinta de la de la MSI? | Nodo + servicio de salud | Sin probar |
Los resultados de una MSI «viéndose a sí misma» (127.0.0.1) **no** prueban el nivel 3.

## Requisitos previos (todos, antes de cualquier consulta remota)
1. Tabla de autorización del domicilio completa (E29_INCORPORAR_DOMICILIO.md §0) — **la aporta Diego**.
2. Domicilio y **límites del servicio `salud-propia`** declarados en Monitor con su referencia (sin ellos el coordinador bloquea).
3. Agente del nodo actualizado (E29_ACTUALIZAR_AGENTE.md) y credencial `casa-…-g1` importada; destino `salud-propia` configurado.
4. Servicio de salud con `SALUD_MAESTRO` publicado (secreto en Cloudflare) y `SALUD_REVOCADOS` vacío. Requiere `wrangler login` de Diego
   y cerrarlo después. **El Worker actual solo tiene el secreto único**: hay que redesplegar `worker.js` (plan gratuito, sin cambios de cuenta).
5. El publicador de nodos arrancado **solo** durante las pruebas (hace ping al nodo); consultas automáticas pausadas al terminar.
6. Aviso al titular del domicilio de que habrá consultas de salud de bajo volumen (límites de la tabla).

## Orden propuesto (una intervención de Ronaldo + sesiones de la MSI)
| Paso | Qué | Evidencia que cuenta |
|---|---|---|
| P0 | Actualizar agente, importar credencial, configurar destino (intervención de Ronaldo, ~25 min) | `informe-actualizacion.json`, `inspeccionar` antes/después |
| P1 | MSI: registrar domicilio+límites, `check` del nodo: online, versión nueva, conexiones declaradas | Salida de `check`, vista Conexiones (nivel 2) |
| P2 | MSI pide UNA consulta `salud-propia` al nodo | Resultado con `link.egress_ip` pública, distinta de la de la MSI, `egress_verified` y 200 del servicio (nivel 3) |
| P3 | Con Ronaldo avisado: cortar su conexión principal 2 min | `link_used` cambia al respaldo del nodo (nivel 1 remoto). Solo si tiene dos conexiones |
| D | Servidor de validación de Ronaldo: sid, `/session-report`, `/stats` durante la conmutación de C | Definido en el asistente de Monitor; requiere el servidor de Ronaldo en marcha |
| E | Desconexión larga del agente con 15 min de registro | Requiere el publicador al día |
| F | Corte breve con la marca «Ronaldo cierra ahora» | Requiere el publicador al día |
| G | Arranque automático del agente al iniciar sesión | Hoy el agente arranca a mano (primer plano): **no hay mecanismo de arranque automático documentado**; hay que decidir cuál (tarea al iniciar sesión, sin servicio ni cortafuegos) o declarar G «no aplica» |
D–G y su contenido exacto están en `D:\Cauce\evidencias\e29\pruebas_A_G_definicion.md` (MSI). A (Ethernet, E26) **ya tiene evidencia original y PASA** (71 lecturas reales; ver FASE1_EVIDENCIAS_A_E26.md).

## Qué NO se hará
Consultas a portales de trámites, producción, datos personales reales, cambios de cortafuegos/rutas/controladores en ningún equipo, ni
ejecutar nada en el equipo de Ronaldo sin él delante. Cualquier 429/403 detiene ese servicio para todos los nodos.
