# E27.2 · Paquete de incorporación de un nuevo domicilio autorizado (preparado; NO se ha enviado a nadie)

Para incorporar un domicilio **adicional** a Cauce. Lo ejecuta el administrador de ese equipo, con permiso escrito del
titular. No requiere abrir puertos, tocar el cortafuegos, rutas ni controladores, ni instalar nada fuera de Python y
Tailscale (ya necesarios). Se puede retirar en cualquier momento.

## 0. Autorización (antes de nada; lo aporta Diego)
| Dato | Valor |
|---|---|
| Identificador del domicilio (`casa-xxx`) | |
| Titular que autoriza (nombre) | |
| Referencia de la autorización escrita (fecha / documento / mensaje) | |
| Servicios permitidos (equipos de destino propios) | |
| **Límites reales de cada servicio**: por minuto, intervalo mínimo, concurrencia, pausa tras bloqueo, y la referencia de quién los autorizó | |
Sin esta tabla completa no se registra el domicilio ni se consulta ningún servicio (E27.1: los límites son obligatorios).

## 1. En el equipo del nodo (administrador del equipo)
1. `python scripts\e27\incorporar_nodo.py comprobar` → requisitos (no contiene claves ni IP públicas).
2. `python scripts\e27\incorporar_nodo.py configurar --nodo <id> --domicilio <casa-xxx> --nombre-domicilio "<nombre>" --coordinador <IP Tailscale de Cauce Central> --escuchar <IP Tailscale del nodo> --conexion <id>:<papel>:<tipo>:"<proveedor declarado>" [--conexion …] --continuidad`
   - El proveedor se **declara**; Cauce nunca lo deduce.
   - Destinos: solo de la lista blanca, y los servicios propios con autenticación firmada no se declaran aquí (B y C se miden desde la MSI).
3. `python scripts\e27\incorporar_nodo.py diagnosticar` → una medición por conexión.
4. Arrancar el agente, **sin abrir puertos públicos**: escucha solo en la IP de Tailscale.

## 2. En Cauce Central (Diego)
1. Conexiones → «Domicilios»: alta con la tabla del punto 0.
2. Conexiones → «Límites de los servicios»: declarar los límites de cada servicio permitido con su referencia.
3. Registrar el nodo con su domicilio (credencial `cr1.…`, que se entrega por un canal privado, nunca por la URL).
4. Las consultas automáticas quedan **pausadas** hasta que Diego las active.

## 3. Comprobación de aceptación (con evidencia)
- `compatibilidad_e14.py` y la vista Conexiones: nodo «disponible», conexiones declaradas con su estado, domicilio correcto.
- Cortar una conexión 2 min (solo con aviso previo del titular): `link_used` cambia al respaldo, sin cambiar de nodo ni de servicio.
- Un 429/403 del servicio **bloquea ese servicio para todos los nodos**; ningún cambio de conexión lo levanta.

## 4. Retirada
`python scripts\e27\incorporar_nodo.py retirar` (revoca credenciales locales, conserva resultados y auditoría) y, en
Cauce Central, «Retirar domicilio» con su motivo.

## Qué NO hace este paquete
No contacta a ninguna persona ni a su Claude, no despliega nada, no consulta portales de trámites y no habilita producción.
