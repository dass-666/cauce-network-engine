# Informe: primer nodo remoto por Tailscale — comprobado y pendiente

Fecha: 2026-12-01 (hora de Ciudad de México). Entorno de trabajo: contenedor Linux en la nube, Python 3.13,
**sin Tailscale, sin Windows y sin acceso a ningún segundo domicilio**.

Tres niveles de evidencia, sin mezclarlos:

- **Comprobado (simulación)**: ejecutado aquí, reproducible, pero con todo en la misma máquina por 127.0.0.1.
- **Razonado, sin probar**: se desprende del código, pero nadie lo ha ejecutado en el entorno real.
- **Pendiente físico**: solo puede comprobarse en la MSI y en el equipo remoto.

## 1. Comprobado en simulación

Reproducir: `cd tests && python -m unittest test_remote_node` y `python -m cauce.remote simulate --out reports`.
Salidas guardadas: [pruebas-nodo-remoto-linux.txt](pruebas-nodo-remoto-linux.txt) (35 pruebas, OK) y
[nodo-remoto-simulacion-linux-nube.md](nodo-remoto-simulacion-linux-nube.md) (12 comprobaciones entre dos procesos).
Suite completa del repositorio tras el cambio: 158 pruebas, OK, 5 omitidas (solo Windows).

| Requisito de Ronaldo | Qué se comprobó | Prueba |
|---|---|---|
| Agente que recibe tareas autorizadas | Sin credencial válida, con credencial falsa o desde una IP no autorizada no se ejecuta nada y el servicio de destino no recibe ninguna petición | `test_sin_credencial_o_con_credencial_falsa`, `test_equipo_no_autorizado` |
| Consultas de solo lectura contra servicios propios | El destino solo recibe GET/HEAD, sin cookies, sin `Authorization`, sin cuerpo | `test_get_solo_lectura_con_evidencia`, `test_head_tcp_dns` |
| No convertirlo en proxy | Rechaza `url`, `headers`, `method`, `body`, destinos fuera de lista, `CONNECT`/`PUT`/`DELETE` y peticiones con forma de proxy; no sigue redirecciones | `test_no_es_un_proxy`, `test_no_sigue_redirecciones` |
| No escuchar en abierto | `0.0.0.0`, `::`, IP de red local y nombres de equipo impiden arrancar; una IP 100.x que no coincide con la del cliente de Tailscale también | `test_nunca_todas_las_interfaces_ni_red_local`, `test_tailscale_exige_confirmacion_del_cliente` |
| Disponibilidad, latencia y estado | El coordinador distingue `online`, `offline`, `unauthorized`, `mismatch` y `error`, y guarda cada comprobación | `test_estados_offline_mismatch_y_sin_permiso` |
| Evidencia del enlace usado | IP local real del socket, interfaz que la posee, IP remota y tiempos por fase en cada resultado | `test_get_solo_lectura_con_evidencia` |
| No dar por comprobada la salida | Sin servidor propio: `egress_verified: false`. Con servidor propio que no devuelve IP, o que ve una IP no pública, o desde otra IP local: también `false` | `test_respuesta_sin_ip_no_se_da_por_verificada`, `test_ip_vista_por_el_propio_destino`, `test_ip_local_distinta_no_se_da_por_verificada` |
| La MSI coordina y recibe resultados | Dos procesos separados: el coordinador pide, recibe, archiva y puede recuperar los resultados del nodo | `simulate`, `test_coordina_y_recibe_resultados` |
| No superar restricciones externas | Un 429 o 403 del destino lo pone en pausa en el nodo; la segunda petición no llega al destino; el coordinador no reintenta ni cambia de nodo | `test_403_y_429_detienen_el_destino`, `test_barrido_sin_conmutacion` |
| Credenciales con el modelo existente | Solo se guarda el hash; el secreto no aparece en registros; crear y revocar desde otro proceso surte efecto sin reiniciar | `test_credencial_creada_y_revocada_desde_otro_proceso`, `test_resultados_y_auditoria` |
| La credencial no sale de Tailscale | El coordinador rechaza direcciones públicas, de red local, `https`, con ruta o con usuario | `test_solo_direcciones_de_tailscale_o_loopback` |
| TLS verificado | Un certificado no confiable se rechaza antes de enviar la petición | `test_certificado_no_confiable_se_rechaza` |
| Compatibilidad con el trabajo en curso | Las 34 pruebas de entonces pasaron también sobre la punta de la cadena de PR abiertos (`claude/project-thread-ftl439` @ 33cb664) copiando solo los archivos nuevos | ejecución manual, sin guardar salida |

## 2. Razonado, sin probar

- **DPAPI en el nodo y en la MSI.** Se reutiliza `secrets_store.py` sin cambios. El CI de Windows ejercitará esta ruta
  al ejecutar las pruebas, pero en un equipo de GitHub, no en los de Ronaldo.
- **Detección de la IP de Tailscale** con `tailscale ip -4`, incluida la ruta `C:\Program Files\Tailscale\tailscale.exe`.
  En las pruebas la detección está sustituida por una función; la orden real no se ha ejecutado nunca.
- **Nombre de la interfaz en Windows.** Usa la detección del motor, que Ronaldo informó correcta en la MSI. En la
  simulación la interfaz sale «no identificada» porque la detección no lista el bucle local.
- **No toca rutas ni cortafuegos.** El código no contiene ninguna llamada que los cambie (solo `socket.bind` en una
  IP existente y la lectura `tailscale ip -4`). Lo que haga Windows al ver un puerto nuevo no está probado.

## 3. Pendiente de prueba física

| # | Qué falta | Cómo se comprueba | Riesgo si falla |
|---|---|---|---|
| F1 | Que el agente arranque en la IP de Tailscale real en Windows | Parte B5 de las instrucciones | Bloqueante |
| F2 | Que la MSI alcance el nodo por Tailscale | Parte C2 | Bloqueante |
| F3 | **Si el cortafuegos de Windows bloquea el puerto** en la interfaz de Tailscale | Parte B6 | Alto: exigiría una regla de cortafuegos, que requiere decisión de Ronaldo |
| F4 | Que la consulta salga por el adaptador del otro domicilio y no por Tailscale | Parte C3: «IP local» del adaptador remoto, `via_tailscale` ausente | Alto: es el objetivo del proyecto |
| F5 | **IP pública de salida real** | Requiere un servidor propio en internet. **Hoy no consta que exista**: queda sin comprobar | Medio: sin él solo se demuestra interfaz e IP local |
| F6 | Que el puerto no sea alcanzable desde la red local del nodo | Parte D1 y `netstat` | Alto |
| F7 | Latencia real MSI↔nodo y nodo↔servicio | Parte C4 | Bajo |
| F8 | Corte de Tailscale a mitad de consulta y recuperación con `request_id` | Desconectar Tailscale en el nodo durante `run` | Medio |
| F9 | Conexión directa o por repetidor (DERP) de Tailscale | `tailscale status` en ambos | Bajo: solo afecta a la latencia |
| F10 | Varias horas en marcha (memoria, rotación de registros) | Dejarlo una noche | Bajo |
| F11 | Un segundo nodo | Repetir B y C con otro `node_id` | Bajo: el registro ya lo admite, sin probar con dos reales |

## 4. Decisiones que tomé y por qué (discutibles)

1. **Herramienta aparte (`python -m cauce.remote`), no integrada en la API ni en el panel del motor.** `main` sigue en
   0.1.0 y el trabajo real está en diez PR encadenados sin fusionar (#9–#18) que modifican `api.py`, `tokens.py` y el
   CI. Integrarlo ahora habría chocado con ese trabajo. Coste: no aparece en el panel y no hay comprobación periódica.
2. **Credencial `read` en un almacén propio del nodo**, en lugar de un permiso nuevo. Evita tocar `tokens.py`.
   Coste: el nombre «read» significa aquí «puede pedir consultas de la lista», lo cual hay que saber.
3. **HTTP sin TLS propio dentro de Tailscale.** Más simple y sin certificados que mantener. Coste: la seguridad del
   transporte depende por completo de Tailscale. Recomiendo una regla de acceso MSI → nodo:8790 en Tailscale.
4. **Síncrono, sin cola.** Una consulta tarda como mucho el tiempo de espera (10 s). Suficiente para un nodo; con
   muchos nodos convendría paralelizar el barrido.
5. **Una IP no pública nunca cuenta como salida verificada**, aunque la informe un servidor propio.

## 5. Advertencia sobre el estado del repositorio

`main` está muy por detrás del trabajo real (cadena #9–#18 abierta, #18 no es borrador). Este cambio se basa en `main`
porque así se pidió y es puramente aditivo (archivos nuevos, más una línea en `pyproject.toml`, un paso en el CI y un
párrafo en el README). Cuando esa cadena se fusione habrá que rebasarlo; los únicos puntos de conflicto previsibles son
esos tres archivos.
