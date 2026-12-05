# E27 · Cauce distribuido: domicilios, nodos y conexiones

Estado: **rama `claude/e27-multinodo`, PR borrador, sin fusionar y sin instalar en E14.** Todo lo «demostrado» aquí es
en laboratorio SIMULADO (Linux, 127.x); nada se ha probado con hardware de varios domicilios.

## 1. Jerarquía
```
Cauce Central (MSI: Network Engine 9380 + publicador + Monitor 8600)
 └─ Domicilio autorizado  (locations.json: titular, referencia de autorización, servicios permitidos, caducidad)
     └─ Nodo              (agente /node/v1 por Tailscale; identidad, credencial propia revocable, versión, capacidades)
         └─ Conexión física (ethernet / wifi / teléfono / módem: rol principal|respaldo|observacion, proveedor DECLARADO)
             └─ Capacidades y servicios permitidos (lista blanca del nodo ∩ servicios del domicilio)
```

## 2. Qué se reutiliza (no se reescribe)
| Pieza existente | Uso en E27 |
|---|---|
| Agente remoto `cauce/remote/agent.py` (lista blanca, límites, credenciales DPAPI, auditoría con cadena de hashes) | se amplía con conexiones y diario de operaciones |
| Coordinador + publicador E14 (órdenes por archivo, `nodos_remotos.json`) | se amplía; un agente antiguo sigue funcionando |
| Caché de adaptadores (E22), disponibilidad con histéresis (E22/E23) | base del inventario por conexión |
| Continuidad de NE (E18) y asistente A–G de Monitor (E25) | B/C exigen ahora salida pública observada |
| Pantallas Conexiones (NE), Jornada y Estado de Cauce (Monitor) | se añaden columnas y avisos, sin pantallas nuevas |

## 3. Qué es nuevo
- `cauce/remote/links.py` — **LinkManager**: mide cada conexión con su sonda **enlazada a la IP del adaptador** (bind de
  origen; no toca rutas globales). Estados: disponible, degradado, recuperando, sin_internet, sin_enlace, restringido,
  desconocido, caducada. Conmuta principal→respaldo solo tras `fail_after` fallos confirmados y vuelve tras
  `recover_after` + `hold_s`. Un 403/429 de la sonda = `restringido`, **nunca** conmutación.
- Diario de operaciones del agente (`ops.jsonl`): un trabajo empezado y no terminado queda **incierto** tras reiniciar;
  un `request_id` repetido devuelve el resultado guardado, no repite.
- `cauce/remote/fleet.py`:
  - **LocationRegistry**: alta de domicilio exige `authorized_by`, `authorization_ref` y servicios; se puede retirar.
  - **ServiceGuard** global: cupos por servicio (60/min, 4 simultáneas por defecto). Un 403/429/CAPTCHA en **cualquier**
    nodo bloquea el servicio para **todos** los nodos y conexiones durante `block_pause_s`; solo un admin lo levanta.
  - **OperationLedger** (`operations.jsonl`): una operación «enviada» sin respuesta pasa a **incierta**; no se reenvía;
    se concilia leyendo `/results` del nodo o la resuelve una persona.
  - Veredicto de independencia: `misma_red` (misma puerta), `misma_salida`, `salidas_distintas_verificadas`,
    `sin_verificar`. El proveedor nunca se deduce.
- Coordinador: revocar nodo (borra su credencial), pausar/reanudar nodo, pausa general, comprobaciones en paralelo
  (8 a la vez), auditoría solo en cambios de estado y rotación de `health.jsonl`.
- Incorporación: `scripts/e27/incorporar_nodo.py` (comprobar, configurar, diagnosticar, version, retirar, restaurar).
- Servicio de salud propio fuera de la MSI para B/C (E27.1, autenticado por firma, sin desplegar): `scripts/e27/servicio_salud/`.

## 4. Las seis evidencias (no se mezclan)
Adaptador disponible ≠ conectividad efectiva ≠ ruta elegida por NE ≠ interfaz que usó el socket ≠ continuidad del túnel
≠ salida pública vista por un servidor propio. Cada una tiene su campo; solo la última demuestra por dónde sale a
internet. E27.1 separa además disponibilidad, continuidad (sin exigir IP públicas distintas) e independencia: ver
`docs/E27_SERVICIO_SALUD_B_C.md`.

## 5. Seguridad (fase 8)
| Control | Cómo | Evidencia |
|---|---|---|
| Identidad del nodo | `node_id` + credencial propia por nodo (hash en el nodo, DPAPI en la MSI) | pruebas E21–E23 |
| Credenciales revocables | revocar en el nodo (`token revoke`/`incorporar_nodo.py retirar`) **y** en el coordinador (borra el token) | escenario 8 |
| Permisos mínimos | el agente solo ejecuta destinos de su lista blanca (GET/HEAD/TCP/DNS); no es proxy; sin comandos de Windows; sin destinos arbitrarios | pruebas del agente |
| Domicilio autorizado | sin `authorization_ref` no hay alta; consulta fuera de sus servicios → `location_not_permitted` | FleetTest |
| No eludir restricciones | bloqueo global por servicio; ninguna otra conexión ni nodo continúa | escenario 9 |
| Sin duplicados | `request_id` + diario en el nodo + libro en el coordinador | escenarios 10–11 |
| Auditoría | `coordinator-audit.jsonl`, `node-audit.jsonl` (cadena de hashes), eventos de conexión | — |
| Pausa manual | por nodo, general, por servicio | `test_pausa_de_nodo_y_pausa_general_no_envian_nada`, escenario 12 (bloqueos conservados al reiniciar) |
| Retirada | `retirar` revoca y aparta la configuración; conserva la evidencia | `test_e27_incorporar` |
| Red | Tailscale; sin puertos públicos; sin cambios de cortafuegos, rutas ni controladores | revisión de código |
| Producción | apagada; ningún portal externo de trámites; datos ficticios | — |

Límites conocidos: HTTP sin TLS propio dentro de Tailscale (mitigación: ACL de Tailscale MSI→nodo:8790); DPAPI no
aísla procesos del mismo usuario; la lista blanca es tan buena como quien la escribe.

## 6. Compatibilidad
- Agente antiguo (5c44077) con coordinador nuevo: funciona, sin conexiones ni diario (escenario 13).
- Monitor con NE anterior: los campos nuevos quedan a cero (`tests/test_e27_flota.py`).
- `status_view` (lectura de Monitor) sigue sin IP ni nombres de adaptador.
