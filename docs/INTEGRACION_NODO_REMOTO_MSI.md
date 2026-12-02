# Instrucciones de integración: primer nodo remoto por Tailscale

Para el Claude que trabaja en la MSI de Ronaldo. Léelo entero antes de ejecutar nada.

Rama: `claude/nodo-remoto-tailscale` de `dass-666/cauce-network-engine`. Diseño y límites: [NODO_REMOTO.md](NODO_REMOTO.md).

## Qué está comprobado y qué no (no lo des por hecho)

- **Comprobado en simulación** (nube, Linux, dos procesos por 127.0.0.1): protocolo, autorización, lista blanca,
  límites, archivo de resultados. 36 pruebas automatizadas.
- **Sin comprobar**: todo lo que depende de Tailscale, de Windows físico y del otro domicilio. Tu trabajo es producir
  esa evidencia. Si un paso no da el resultado esperado, **detente y anótalo**; no lo fuerces.

## Reglas que no se negocian

1. No cambies rutas, adaptadores ni el cortafuegos de Windows. Si el cortafuegos bloquea (paso B6), **para y pregunta a Ronaldo**.
2. No actives en Tailscale: nodo de salida (*exit node*), rutas de subred, Funnel ni Serve.
3. No abras puertos en ningún router. No contrates ni configures servicios externos.
4. No toques el motor instalado, Jarvis, Monitor, Forms ni sus carpetas de datos. Esto vive en una carpeta aparte.
5. La lista de destinos solo lleva **servicios propios de Ronaldo**. Si no sabes cuáles son, pregúntale; no inventes.
6. La credencial del nodo no se pega en el chat, ni en archivos de texto, ni en la línea de órdenes. La escribe
   Ronaldo en la pregunta oculta de `node add`.
7. El equipo remoto usa la conexión de internet de otro domicilio: hace falta el consentimiento de quien la paga.
   Confírmalo con Ronaldo antes de la parte B.

## Parte A — MSI: comprobar el código (10 minutos, sin red)

Carpeta nueva y separada; no reutilices la del motor instalado.

```powershell
cd $env:USERPROFILE
git clone --branch claude/nodo-remoto-tailscale --depth 1 https://github.com/dass-666/cauce-network-engine cauce-nodo-remoto
cd cauce-nodo-remoto
python --version                                   # 3.10 o superior (la MSI tiene 3.13)
cd tests; python -m unittest test_remote_node; cd ..   # esperado: 36 pruebas, OK
python -m cauce.remote simulate --out reports      # esperado: 12 líneas [OK] y «SIMULACIÓN superada»
```

Guarda `reports\nodo-remoto-simulacion.md`: es la primera evidencia en Windows físico (sigue siendo simulación).

Anota la IP de Tailscale de la MSI, hará falta en el nodo:

```powershell
tailscale ip -4          # ejemplo: 100.101.102.103  → la llamaremos IP_MSI
tailscale status         # el equipo remoto debe aparecer en la lista, sin «offline»
```

## Parte B — Equipo remoto: instalar el agente

Lo hace quien esté delante de ese equipo (o Ronaldo por escritorio remoto). Requisitos: Python ≥ 3.10, git y
Tailscale conectado a la **misma red Tailscale** que la MSI.

**B1. Copiar el código** (misma orden `git clone` de la parte A).

**B2. Comprobar Tailscale y anotar la IP del nodo:**

```powershell
tailscale ip -4          # → IP_NODO
tailscale status         # comprobar que NO usa nodo de salida («exit node»)
```

**B3. Crear `nodo.json`** a partir de `nodo.example.json`:

```json
{
  "node_id": "casa2",
  "listen": {"host": "tailscale", "port": 8790},
  "allowed_peers": ["IP_MSI"],
  "targets": {
    "servicio-salud": {"kind": "http_get", "url": "https://<servicio propio de Ronaldo>/<ruta de solo lectura>"},
    "servicio-tcp":   {"kind": "tcp_connect", "address": "<servicio propio>:443"}
  },
  "egress_check": null
}
```

- `node_id`: nombre corto del domicilio.
- `targets`: solo servicios propios, solo rutas de lectura, sin credenciales en la dirección.
- `egress_check`: déjalo en `null` salvo que Ronaldo tenga un servidor propio en internet que devuelva la IP que ve
  (cabecera `X-Cauce-Observed-Ip`, JSON `{"ip": "…"}` o texto plano). **No pongas servicios de terceros.**

**B4. Crear la credencial** (se muestra una sola vez):

```powershell
python -m cauce.remote token create --name msi --config nodo.json
```

Ronaldo la copia a la MSI por un canal privado (lo más simple: leerla en una pantalla y escribirla en la otra, o
Taildrop de Tailscale). No por correo ni mensajería.

**B5. Arrancar el agente** (queda en primer plano; se cierra con Ctrl+C o al cerrar la ventana):

```powershell
python -m cauce.remote agent --config nodo.json
```

Esperado: `Agente 'casa2' escuchando en http://IP_NODO:8790 (equipos autorizados: IP_MSI; …)`.

Si dice «No se pudo confirmar la IP de Tailscale», Tailscale no está conectado. No lo cambies a `0.0.0.0`: se rechaza a propósito.

**B6. Cortafuegos de Windows — punto de decisión de Ronaldo.** Al arrancar, Windows puede preguntar si permite a
Python aceptar conexiones. **No está comprobado** si en una red Tailscale hace falta o no. Procede así:

1. Primero cierra o ignora el aviso sin aceptar y prueba el paso C2 desde la MSI.
2. Si C2 responde, no hace falta tocar nada. Anótalo.
3. Si C2 da `offline`, **no crees reglas por tu cuenta**. Explícale a Ronaldo que la alternativa es una regla de
   entrada acotada (programa: ese `python.exe`; IP local: IP_NODO; IP remota: IP_MSI; TCP 8790) y que requiere
   administrador. Solo con su aprobación expresa.

## Parte C — MSI: registrar el nodo y comprobar

```powershell
cd $env:USERPROFILE\cauce-nodo-remoto

# C1. Registrar (pide la credencial sin mostrarla; la escribe Ronaldo)
python -m cauce.remote node add --id casa2 --url http://IP_NODO:8790

# C2. Disponibilidad y latencia
python -m cauce.remote check

# C3. Una consulta
python -m cauce.remote run casa2 servicio-salud

# C4. Pasada completa con informe
python -m cauce.remote sweep --out reports
```

Qué esperar y qué significa:

| Paso | Resultado esperado | Si no |
|---|---|---|
| C1 | `Nodo casa2 registrado… guardada con dpapi` y una línea `online` | `address_not_allowed`: la dirección no es 100.x. `unauthorized`: credencial mal escrita. |
| C2 | `casa2  online  rtt=<ms>  destinos=…` | `offline`: Tailscale caído, agente parado o cortafuegos (B6). `unauthorized` con `peer_not_allowed`: `allowed_peers` no contiene la IP real de la MSI. `mismatch`: `--id` distinto del `node_id`. |
| C3 | `ok`, `HTTP 200`, y la línea `enlace: IP local <IP del adaptador del otro domicilio>` | `via_tailscale`: el destino está dentro de Tailscale o hay nodo de salida. `tls_error`: certificado del servicio. |
| C4 | `reports\nodos-remotos.md` con una fila por destino | — |

**La comprobación clave de C3:** la «IP local» debe ser la del adaptador Wi-Fi o Ethernet **del equipo remoto**
(típicamente 192.168.x.x de aquel domicilio), no una 100.x ni una IP de la MSI, y la «interfaz» debe nombrar ese
adaptador. Eso demuestra que la consulta salió por la conexión del otro domicilio.

«Salida a internet verificada: NO» es el resultado **correcto y esperado** mientras no haya servidor propio que
informe la IP. No lo presentes como comprobado.

## Parte D — Pruebas de seguridad en hardware (5 minutos)

Desde la MSI; todas deben **fallar** de la forma indicada:

```powershell
# D1. El agente no escucha fuera de Tailscale (IP_LAN_NODO = IP 192.168.x.x del nodo; solo si ambos equipos
#     estuvieran en la misma red local; si están en domicilios distintos, hazlo desde el propio nodo)
Test-NetConnection IP_LAN_NODO -Port 8790           # esperado: TcpTestSucceeded : False

# D2. Destino fuera de la lista
python -m cauce.remote run casa2 https://example.com    # esperado: Error (unknown_target)

# D3. Revocar en el nodo y volver a comprobar desde la MSI
#     (en el nodo)  python -m cauce.remote token list --config nodo.json
#     (en el nodo)  python -m cauce.remote token revoke <id> --config nodo.json
python -m cauce.remote check                            # esperado: unauthorized
```

Tras D3 crea una credencial nueva (B4) y repite C1 para dejarlo operativo.

En el nodo, además: `netstat -ano | findstr 8790` debe mostrar **solo** `IP_NODO:8790`, nunca `0.0.0.0:8790`.

## Parte E — Qué devolver a Ronaldo

1. `reports\nodo-remoto-simulacion.md` (A) y `reports\nodos-remotos.md` (C4).
2. Salida literal de C2, C3 y D1–D3, y de `netstat` en el nodo.
3. Respuesta al punto B6: ¿hizo falta el cortafuegos? ¿Qué decidió Ronaldo?
4. Versión de Windows, de Python y de Tailscale en ambos equipos.
5. Lista de lo que **no** pudiste comprobar. En particular: IP de salida real (si no hay servidor propio) y
   comportamiento ante corte de Tailscale a mitad de consulta.

No fusiones el PR ni subas etiquetas: es un borrador hasta que Ronaldo revise esta evidencia.

## Deshacer

- Nodo: Ctrl+C en el agente; borrar la carpeta `cauce-nodo-remoto` y `%LOCALAPPDATA%\CauceNetworkEngine\remote-node`.
- MSI: `python -m cauce.remote node remove casa2`; borrar la carpeta y `%LOCALAPPDATA%\CauceNetworkEngine\remote`.
- No queda nada más en el sistema: no hay servicio, tarea programada, regla ni ruta creadas por este código.
