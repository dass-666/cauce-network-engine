# Configurar un nuevo portal autorizado desde la interfaz (E14)

Solo laboratorio y datos ficticios. Un portal externo exige **autorización escrita** de su proveedor; sin ella, Cauce
solo admite direcciones de este equipo (127.0.0.1). La modalidad automática sigue apagada.

## 0. Dominio (solo si el portal no es de este equipo)
Monitor → **Estado de Cauce → Dominios autorizados**: dominio, referencia de la autorización escrita, «vigente hasta» y el
documento (el navegador calcula su huella SHA-256; el documento no se sube). Vale para el proxy del puesto aislado, Forms y
las páginas observadas desde la **próxima apertura del puesto**; al vencer, deja de pasar. Sin autorización no hay forma
de añadirlo.

## 1. Disponibilidad: «Páginas observadas» (Monitor)
1. Monitor → Operación → **Páginas observadas** → asistente.
2. Escriba la dirección y pulse **Analizar** (una lectura, solo GET). Si la página pide CAPTCHA o acceso, se detiene.
3. Corrija en las listas qué es fecha, disponibilidad, lugares y sucursal (sin escribir selectores).
4. **Vista previa** → **Guardar y activar** con la frecuencia autorizada. Aparece en «Jornada → Disponibilidad».

## 2. Formulario: perfil en Forms
1. Monitor → Estado de Cauce → **Abrir el puesto Forms aislado** → **Abrir Forms**.
2. Sección ★ **Asistente: nuevo perfil**: dirección del formulario → **Analizar** → elija qué dato de Monitor va en cada
   campo (lo que no está en Monitor: `@manual`; opcional sin dato: `@vacio`) → **Guardar**.
3. Revisor con la forma `rev_xxx` → **Aprobar**. Sin perfil aprobado no viaja ningún dato.
4. El puesto aislado solo alcanza los puertos firmados: un portal local nuevo se publica a través del portal propio
   (como `/cita` en 9370); uno externo sale por el proxy, solo si su dominio está autorizado (paso 0).

## 3. Uso en Ventanilla
En la revisión de la atención, **Comprobar con Forms** rellena y verifica el formulario real con los datos del expediente,
**sin enviar**. Es solo una comprobación: el operador marca «He revisado», teclea lo manual, elige el día y confirma.
El folio de cita se comprueba con la API del portal y queda en el expediente.

## 4. Lo que sigue bloqueado a propósito
- Folio de un portal externo sin API de verificación autorizada: se registra como «declarado por una persona»
  (confirmación asistida), nunca como verificado.
- Envíos con resultado incierto: no se reenvían hasta que una persona los resuelve.
- Modalidad automática: apagada.
