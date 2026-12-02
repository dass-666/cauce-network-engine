# Informe de nodos remotos

**SIMULACIÓN LOCAL: agente y coordinador en la misma máquina por 127.0.0.1. No demuestra nada sobre Tailscale ni sobre la conexión de otro domicilio.**

- Inicio: 2026-12-02 01:31:55 +0000
- Coordinador: contenedor de nube (Linux)

## Nodo `sim-nodo` — online

- Dirección: http://127.0.0.1:33835
- Latencia MSI→nodo (ida y vuelta HTTP): 0.97 ms
- Versión: 0.1.0; equipo: vm
- Servidor propio de comprobación de salida configurado: sí

| Destino | Tipo | Resultado | HTTP | Total ms | IP local | Interfaz | IP vista por servidor propio | Salida a internet verificada |
|---|---|---|---|---|---|---|---|---|
| lab-dns | dns_resolve | ok | - | 0.06 | - | - | - | NO |
| lab-limite | http_get | blocked_by_target | 429 | 0.88 | 127.0.0.1 | no identificada | 127.0.0.1 | NO |
| lab-ok | http_get | ok | 200 | 0.64 | 127.0.0.1 | no identificada | 127.0.0.1 | NO |
| lab-tcp | tcp_connect | ok | - | 0.19 | 127.0.0.1 | no identificada | 127.0.0.1 | NO |


## Comprobaciones de la simulación

| Comprobación | Resultado | Detalle |
|---|---|---|
| Agente y coordinador son procesos distintos | correcto | agente pid 2082, coordinador pid 2079 |
| El coordinador ve el nodo disponible y mide la latencia | correcto | online, 0.97 ms |
| Consulta GET de solo lectura con evidencia de IP local | correcto | HTTP 200, 0.64 ms, IP local 127.0.0.1 |
| Se consulta el servidor propio, y una IP no pública no se da por verificada | correcto | el servidor de laboratorio vio 127.0.0.1; por no ser pública queda como NO verificada |
| Un 429 del destino detiene las consultas (sin reintentos) | correcto | 429 registrado; segunda petición rechazado con 409 target_cooling_down sin tocar el destino |
| No es un proxy: rechaza direcciones, destinos libres y cabeceras | correcto | url: rechazado con 400 unsupported_field; destino libre: rechazado con 404 unknown_target; cabeceras: rechazado con 400 unsupported_field |
| El servicio solo recibió peticiones GET | correcto | métodos recibidos por el servicio: ['GET'] |
| Sin credencial válida no hay acceso | correcto | credencial falsa: rechazado con 401 unauthorized; sin credencial: rechazado con 401 unauthorized |
| Una petición repetida no se ejecuta dos veces | correcto | misma respuesta, una sola consulta al destino |
| Los resultados quedan en el nodo y en el coordinador | correcto | 5 resultados en el nodo, 6 archivados en el coordinador |
| Registros de auditoría íntegros | correcto | cadenas de hashes íntegras en nodo y coordinador |
| La revocación de la credencial se aplica sin reiniciar el agente | correcto | revocada desde otro proceso con el agente en marcha: rechazado con 401 token_revoked; estado en el coordinador: unauthorized |

Plataforma: linux, Python 3.13.18. Todo lo anterior es SIMULACIÓN local; ver docs/NODO_REMOTO.md para lo pendiente de prueba física.
