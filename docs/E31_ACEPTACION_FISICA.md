# E31 · Aceptación física de la candidata E30-rc1

**Estado: preparada, NADA ejecutado en la MSI.** Esta guía no declara apta ninguna parte de la candidata. Una prueba solo
cuenta como aprobada cuando la persona que la hizo guarda su evidencia y escribe «PASA» en la matriz con fecha.

Alcance fijo: no se modifica E14, no se fusiona ningún PR, no se toca Cloudflare, Jarvis, el cortafuegos ni la red, no se
activan nodos remotos, no se envía nada a portales externos y solo hay datos ficticios y portal propio (127.0.0.1).

## 1. Matriz de aceptación

| Prueba | Qué demuestra | Requiere | Evidencia que se conserva | PASA si… | Estado |
|---|---|---|---|---|---|
| **P0** Previas (solo lectura) | Paquete íntegro, disco y puertos libres, E14 no se mueve | nada | salidas de §3 pegadas en `D:\Cauce\evidencias\e31\p0.txt` | SHA-256 igual; ≥ 3 GB libres en D:; los 5 puertos libres; la simulación no crea nada | PENDIENTE |
| **P1** Instalación paralela | La candidata se instala sola en `D:\Cauce\candidata-e31` con los commits del manifiesto | **autorización de Diego**; internet (GitHub, PyPI, npm, descarga de Chromium) | `estado.json`, salida del instalador, antes/después de E14 | commits = manifiesto; Chromium de Forms comprobado; E14 idéntica antes y después | PENDIENTE |
| **P2** Jornadas ficticias | La combinación funciona de punta a punta | P1 aprobada | informe de `validar rapido` y de la jornada | 16 PASA, o 15 PASA con 06 PENDIENTE si no hay teléfono (06 es el único paso que puede quedar pendiente) | PENDIENTE |
| **P3** Fallos y pérdida de red | Un corte deja la operación **incierta**, no la repite | P2; **OK de Diego a la sonda `github.com:443`** del modo real; acción física de Diego | `paradas`, estado de operaciones, captura de «Estado de Cauce» | operación incierta, 0 reenvíos, aviso visible, Windows decide el enlace | PENDIENTE |
| **P4** Recuperación | Una incierta no se desbloquea sola; el aviso de antigüedad aparece | P3 (usa su incierta) | captura del aviso y de la revisión | aviso a las 24 h reales; nada se cierra solo; solo se cierra tras revisar en Forms | PENDIENTE |
| **P5** Reinicio de Windows | Parada inesperada registrada con su causa «no demostrada» | **autorización expresa y presencia de Diego** | `paradas` tras el reinicio | `parada_inesperada` con causa no demostrada; nada arranca solo si no se activó | **NO SE PREPARA PARA EJECUTAR** hasta que Diego lo pida |
| **P6** Suspensión y estabilidad | Los motores sobreviven a suspender y a 8 h | P2 | RAM por hora, latidos, `paradas` | vuelven a responder; Monitor < 150 MB sin crecer | PENDIENTE |
| **P7** Restaurar y desinstalar | Se vuelve atrás sin tocar E14 | P2 | respaldo, antes/después de E14 | datos vuelven; publicador apagado; E14 idéntica | PENDIENTE |

Orden: P0 → (parar y esperar autorización) → P1 → P2 → P3 → P4 → P6 → P7. P5 va aparte.

## 2. Revisión final de esta preparación (qué se encontró)

| # | Gravedad | Hallazgo | Estado |
|---|---|---|---|
| H1 | **Alta** | `desinstalar` de una instalación **paralela** borraba lo compartido con E14: `C:\CauceConector\forms-e14`, `ms-playwright-e14`, `config-e14`, `forms-e14.anterior`, con `--borrar-datos` también los datos del puesto aislado, y el acceso «Cauce E14.lnk» del escritorio. P7 habría dañado E14. | **Corregido** (`e14.py`) y con prueba que falla sin el arreglo |
| H2 | Media | `e14.py acceso` de la candidata pisaba «Cauce E14.lnk» (mismo nombre). El instalador lo evita con `--sin-acceso`, pero la orden suelta no. | **Corregido** (se niega en instalaciones paralelas) + prueba |
| H3 | Media | El paquete incluía los documentos de E14 del 02-12 (commits y PR que ya no son los de esta combinación, «orden de fusión» obsoleta). | **Corregido**: el paquete lleva los documentos E30/E31 |
| H4 | Baja | Defensa en profundidad: la instalación paralela ahora fija `CAUCE_CONECTOR_RAIZ` en una carpeta que no existe (`sin-conector`), de modo que ninguna ruta de código puede alcanzar `C:\CauceConector`. | **Hecho** (en `candidata.ps1` y en `ejecutar.cmd`) |
| H5 | Informativo | `iniciar --real` hace una sonda TCP a `github.com:443` (medir conectividad). No es un portal de trámites, pero es tráfico real. Sin `--real` todo es simulado. | P2 se hace **simulado**; `--real` solo en P3 y con OK de Diego |
| H6 | Informativo | La simulación del instalador (`/SIMULAR`) no mira disco ni puertos. | Por eso P0 los comprueba antes (§3) |
| H7 | **Límite de esta revisión** | `candidata.ps1` con +150 **no pudo ejecutarse ni analizarse sintácticamente** desde aquí: no hay PowerShell en el entorno y no se pudo obtener uno. Solo hubo lectura del código. | Riesgo residual R1: `/SIMULAR` es la primera prueba y no cambia nada |

Cambios de H1–H4 en Network Engine, rama `claude/e30-bloqueos` (PR #30). **El paquete nuevo sustituye al de `c1a57a2`:
no uses `c1a57a2`**, que contiene H1.

Dependencias y Chromium (revisado en el código, no es hallazgo): Monitor usa Playwright 1.63.0 (Chromium 1243, carpeta
`.browsers` de su instalación) y Forms usa 1.65.3 (Chromium 1255, `datos\ms-playwright`). Cada una vive dentro de la
carpeta de la candidata. Forms no funciona con 1.63.0 (se bloquea).. Por eso hay dos descargas de Chromium.

## 3. Instrucciones exactas para Windows

Todo en una ventana de PowerShell normal (no administrador). Cada bloque solo lee, salvo el que dice lo contrario. No
las he ejecutado en Windows: si algún comando falla, **para y manda la salida**; no improvises.

### P0 · Antes de instalar

Carpeta de evidencia (crea una carpeta nueva y vacía):

```
New-Item -ItemType Directory D:\Cauce\evidencias\e31 -Force | Out-Null
Start-Transcript D:\Cauce\evidencias\e31\p0.txt
```

**0.1 Integridad del paquete.** Copia el `.zip` y el `.sha256` a `D:\Cauce\paquetes\` y ejecuta (cambia `<zip>` por el
nombre del archivo):

```
$z = "D:\Cauce\paquetes\<zip>"
(Get-FileHash $z -Algorithm SHA256).Hash.ToLower()
(Get-Content "$z.sha256").Split()[0]
```

Las dos líneas deben ser idénticas. Si no, no sigas.

**0.2 Disco** (el instalador exige al menos 3 GB libres):

```
[math]::Round((Get-PSDrive D).Free / 1GB, 1)
Test-Path D:\Cauce\candidata-e31      # debe dar False (o existir y estar vacía)
```

**0.3 Puertos (E31.1: que nadie escuche NO basta).** En P2 (06-12) la candidata anterior (+600) no pudo arrancar:
Windows prohíbe a tu usuario abrir cualquier puerto de 9400–9499 (filtros de aislamiento de E13/E14) y el P0 antiguo solo
miraba si alguien escuchaba. Ahora se comprueba la **capacidad real de escucha** abriendo y cerrando un socket temporal en
cada puerto (127.0.0.1; no se envía nada a E14), el rango reservado, las coincidencias con otras instalaciones y que los
puertos declarados sean los que usarán los motores. Primero se clona el código del paquete dentro de su carpeta de
extracción (0.6) y luego:

```
D:\Cauce\paquetes\e31-paquete\COMPROBAR_PUERTOS.cmd --raiz D:\Cauce\paquetes\e31-paquete\fuente
```

Debe terminar en «PUERTOS: TODO PASA» (código 0). Cualquier FALLA o PENDIENTE = no instales. Además, ocupación:

```
8250,9015,9030,9020,9025 | ForEach-Object {
  $c = Get-NetTCPConnection -State Listen -LocalPort $_ -ErrorAction SilentlyContinue
  "{0}: {1}" -f $_, $(if ($c) { "OCUPADO por PID " + (($c.OwningProcess | Select-Object -Unique) -join ',') } else { 'libre' })
}
```

(Si `Get-NetTCPConnection` falla por otra causa distinta de «no hay objetos», anótalo: no es lo mismo que «libre».)

**0.4 Python, git y Node** (solo versiones):

```
python --version ; git --version ; node --version ; npm --version
```

Se necesita Python 3.10 o superior, git, Node.js y npm.

**0.5 Foto de E14 antes** (para comparar después; no la modifica):

```
$e14 = "$env:USERPROFILE\cauce-lab-e14"
"E14 carpeta existe: " + (Test-Path $e14)
"acceso del escritorio: " + (Test-Path "$env:USERPROFILE\Desktop\Cauce E14.lnk")
"forms-e14: " + (Get-ChildItem C:\CauceConector\forms-e14 -Recurse -File -ErrorAction SilentlyContinue | Measure-Object).Count + " archivos"
git -C "$e14\network-engine" rev-parse HEAD 2>$null
8600,9365,9380,9370,8200,9399 | ForEach-Object { "{0}: {1}" -f $_, [bool](Get-NetTCPConnection -State Listen -LocalPort $_ -ErrorAction SilentlyContinue) }
```

Anota si E14 está en marcha o detenida y **déjala como está**.

**0.6 Extraer el paquete y simular.** Crea una carpeta nueva y vacía, extrae ahí y simula (no instala nada):

```
Expand-Archive $z -DestinationPath D:\Cauce\paquetes\e31-paquete
git clone D:\Cauce\paquetes\e31-paquete\cauce-network-engine.bundle D:\Cauce\paquetes\e31-paquete\fuente   # solo lectura del código
D:\Cauce\paquetes\e31-paquete\COMPROBAR_PUERTOS.cmd --raiz D:\Cauce\paquetes\e31-paquete\fuente   # 0.3
D:\Cauce\paquetes\e31-paquete\INSTALAR_CANDIDATA.cmd D:\Cauce\candidata-e31 /SIMULAR
Test-Path D:\Cauce\candidata-e31      # debe seguir en False
Stop-Transcript
```

Debe imprimir «INSTALACIÓN NUEVA de la candidata …», las rutas dentro de `D:\Cauce\candidata-e31`, la lista de lo que se
omite a propósito y «SIMULACIÓN: no se ha creado ni instalado nada». **Para aquí y manda `p0.txt` a Diego.** No
continúes sin su autorización escrita.

### P1 · Instalación (solo con autorización)

```
Start-Transcript D:\Cauce\evidencias\e31\p1.txt
D:\Cauce\paquetes\e31-paquete\INSTALAR_CANDIDATA.cmd D:\Cauce\candidata-e31
```

Descarga de internet (GitHub, PyPI, npm y la descarga de Chromium); tarda varios minutos. Después:

```
Get-Content D:\Cauce\candidata-e31\cauce-lab-e14\estado.json | Select-String -Pattern 'commits|navegador_forms|requisitos'
D:\Cauce\candidata-e31\ejecutar.cmd situacion
```

Aprobado si los commits del `estado.json` coinciden con el manifiesto del paquete, `navegador_forms` dice comprobado con
versión, y repites la **foto de E14 (0.5)** con el mismo resultado. **No ejecutes `ejecutar.cmd acceso` ni `panel`**: la
candidata no debe crear accesos directos.

Prueba de «sin Chromium» (opcional, en otra carpeta que se borra después): en una ventana nueva,
`$env:PLAYWRIGHT_DOWNLOAD_HOST = "http://127.0.0.1:9"` y luego `INSTALAR_CANDIDATA.cmd D:\Cauce\p1-sin-chromium`. Debe
**fallar** sin dejar nada instalado fuera de esa carpeta. (Cambia solo esa ventana, no el equipo. Si prefieres no
hacerla, queda cubierta por la prueba automática T2.)

### P2 · Jornadas ficticias (simulado, sin `--real`)

```
D:\Cauce\candidata-e31\ejecutar.cmd iniciar
D:\Cauce\candidata-e31\ejecutar.cmd situacion
D:\Cauce\candidata-e31\ejecutar.cmd validar rapido --no-interactivo
```

Esperado: Monitor en `http://127.0.0.1:8250`, portal propio en 9020; `publicador_nodos.efectivo = false`; la validación da
16 PASA o, sin teléfono, 15 PASA y 06 PENDIENTE. No hay conexión a ningún portal externo.

### P3 · Fallos y pérdida de red (con OK de Diego)

**Corrección (hallazgo de la revisión de P0):** el portal de pruebas vive en `127.0.0.1`. Apagar el Wi‑Fi **no** lo
afecta, y Forms no exige conectividad para enviar a un portal de esta máquina (`envio.py:66`). Por eso apagar el Wi‑Fi
**no puede** dejar incierta una operación contra el portal propio. La regla «sin envío sin conectividad verificada» solo
aplica a portales externos, y eso **no se puede comprobar físicamente** sin enviar a un portal externo (prohibido).
P3 se divide en dos:

**P3a · Incertidumbre por fallo del portal (inyector del laboratorio, sin tocar la red).** Con una operación de prueba
en curso contra el portal propio (`http://127.0.0.1:9020`), en PowerShell:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:9020/_lab/fallo -ContentType 'application/json' -Body '{"tipo":"cortar_despues"}'
# ... lanzar la operación; debe quedar INCIERTA y no repetirse ...
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:9020/_lab/limpiar_fallos
```

(Tipos disponibles: `cortar_despues`, `acuse_lento`, `lento`. El cuerpo exacto se confirma contra
`scripts/e11/recorrido_demo_e11.py` antes de ejecutar; estos comandos **no se han probado en Windows**.)
Además, con otra operación, termina `python.exe` de Forms desde el Administrador de tareas y revisa
`ejecutar.cmd paradas`: debe registrar `proceso_terminado` con su código y sin inventar la causa.
PASA si: operación incierta, 0 reenvíos, aviso visible.

**P3b · Corte real de red (solo observación).** Reinicia con `ejecutar.cmd detener` y `ejecutar.cmd iniciar --real`
(sonda a `github.com:443`; requiere OK de Diego). **Diego** apaga el Wi‑Fi con el interruptor físico o desenchufa el
cable (sin cambiar ajustes de red, adaptadores ni cortafuegos). Se observa **solo** cómo NE y Monitor reportan el
enlace caído y su recuperación; el portal local sigue funcionando y eso es lo esperado. No se afirma nada sobre portales
externos.

### P4 · Recuperación de operaciones inciertas

Con la incierta de P3a. **Decisión de Diego (06-12): opción A, esperar 24 h reales** sin tocar relojes ni fechas
guardadas y sin regenerar el paquete para cambiar el umbral. **Hallazgo que lo justifica:** `lab.py entorno_limpio`
elimina todas las variables `MONITOREO_*`, `CAUCE_*` y `PLAYWRIGHT_*` antes de lanzar los motores, así que fijar
`MONITOREO_INCIERTA_ANTIGUA_H` en la ventana **nunca llegaba a Monitor** (el umbral real es 24 h por defecto). No
vale la pena «reducirlo con `set`» ni con `$env:`: no tendría efecto.

Procedimiento: con la incierta de P3a presente y la candidata en marcha, no se toca. Pasadas 24 h reales, en «Estado de
Cauce» debe aparecer el aviso grave de antigüedad. Nada se desbloquea solo; solo se cierra revisando en Forms y después en
Network Engine. Captura de cada paso. **Coordinación con P6:** las 8 h de estabilidad (y la suspensión) se ejecutan
**dentro** de esa ventana de 24 h, con la misma candidata en marcha y la incierta sin tocar; así se aprovecha el tiempo.
Cada muestra de P6 anota también la hora local y si la incierta sigue ahí (`ejecutar.cmd situacion`), de modo que quede
demostrado que el aviso aparece por el paso del tiempo real y no por cambios de reloj.

### P5 · Reinicio de Windows

**No se prepara para ejecutar.** Solo con autorización expresa y con Diego presente: ver `E30_PRUEBAS_FISICAS_P0_P7.md`
(P5). Sin tarea programada salvo que Diego la autorice por separado.

### P6 · Suspensión y estabilidad

Suspende el equipo 10 minutos con la candidata en marcha y reanuda: `situacion` debe mostrar los tres motores
respondiendo y `paradas` el hueco anotado.

Para las 8 h **no midas «python» en general** (hay procesos de otros proyectos). Identifica el PID exacto de Monitor
por su puerto (8250 en la candidata) y comprueba que su línea de comandos pertenece a `candidata-e31`:

```powershell
$pidMonitor = (Get-NetTCPConnection -LocalPort 8250 -State Listen).OwningProcess
(Get-CimInstance Win32_Process -Filter "ProcessId=$pidMonitor").CommandLine   # debe contener candidata-e31
# muestreo cada 10 min durante 8 h
New-Item -ItemType Directory -Force D:\Cauce\evidencias\e31 | Out-Null
1..48 | ForEach-Object {
  $p = Get-Process -Id $pidMonitor -ErrorAction SilentlyContinue
  "{0},{1},{2}" -f (Get-Date -Format s), $pidMonitor, $(if($p){[int]($p.WS/1MB)}else{'MUERTO'}) |
    Add-Content D:\Cauce\evidencias\e31\p6_ram.csv
  Start-Sleep 600
}
```

Si la línea de comandos **no** contiene `candidata-e31`, detente: es otro proceso. Estos comandos no se han probado en
Windows. PASA si Monitor responde tras suspender y su RAM < 150 MB sin crecer de forma sostenida.

### P7 · Restaurar y desinstalar

```
D:\Cauce\candidata-e31\ejecutar.cmd detener
D:\Cauce\candidata-e31\ejecutar.cmd respaldar
D:\Cauce\candidata-e31\ejecutar.cmd restaurar <el .zip del respaldo>
D:\Cauce\candidata-e31\ejecutar.cmd situacion          # publicador_nodos.efectivo debe seguir en false
D:\Cauce\candidata-e31\ejecutar.cmd detener
D:\Cauce\candidata-e31\ejecutar.cmd desinstalar
```

`desinstalar` quita los **programas** y conserva datos y respaldos. Para quitar la candidata entera se borra a mano
**solo** `D:\Cauce\candidata-e31` (comprueba la ruta antes). Después repite la **foto de E14 (0.5)**: tiene que ser
idéntica. (Con el arreglo H1, `desinstalar` ya no toca `C:\CauceConector` ni el acceso de E14.)

## 4. Riesgos residuales

| # | Riesgo | Mitigación |
|---|---|---|
| R1 | `candidata.ps1` con +150 nunca corrió en Windows; un error de sintaxis o de rutas es posible. | `/SIMULAR` primero; el instalador solo escribe dentro de la carpeta nueva y se niega si ya tiene algo |
| R2 | Sin puesto aislado de Forms: la candidata usa las reglas de cortafuegos de E14 (9370/9380/9399); no hay aislamiento propio. | Solo datos ficticios y portal propio; crear reglas exige administrador y autorización |
| R3 | `huella.key` de Forms no está cifrada con DPAPI. | Solo datos ficticios; el perfil operativo comprueba su integridad |
| R4 | Dos Chromium distintos (1243 y 1255) por incompatibilidad de Forms con 1.63.0. | Declarado en el manifiesto; unificar es un cambio aparte en Monitor |
| R5 | Intermitente de CI: el paso 05 («Interfaces físicas») agotó 20 s una vez en el corredor de Windows (PowerShell frío). | Ver §5; en producción el motor registra el error y conserva el inventario |
| R6 | Perfil operativo y Estado de Cauce en producción sin pruebas físicas ni revisión de seguridad. | Apagado por defecto; ver §6 |
| R7 | El modo real mide contra `github.com:443`. | Solo en P3 y con OK de Diego |

## 5. Intermitentes de CI investigados

- **Paso 05 (adaptadores).** `Get-NetAdapter` se ejecuta en PowerShell con un tope de 20 s (`cauce/discovery/windows.py`,
  `WindowsDiscovery(timeout=20.0)`). En el commit `c1a57a2` el corredor de Windows lo superó una vez (los pasos 02–04, que
  corren antes, tardaron 14 s: arranque en frío) y pasó al reintentar; en los otros intentos tardó 3,5 s. Causa de fondo **no
  demostrada** (arranque en frío de PowerShell/CIM del corredor). Impacto: en el motor un fallo de detección se
  registra y se conserva el inventario anterior (`engine.refresh`); lo que falla es solo esa comprobación. No se
  cambia el tope sin evidencia en la MSI: si P2 da la misma excepción, se sube el tope a 60 s y se reintenta una vez.
- **PostgreSQL experimental de Monitor** («Windows · PostgreSQL preinstalado»). No es un fallo: tarda unos 28 minutos y su
  límite es 30, así que a veces la plataforma lo corta. Pasó al relanzarlo (28 min). Es `continue-on-error`. Propuesta:
  subir su límite a 45 minutos (cambio de una línea en `.github/workflows/ci.yml` de Monitor, sin tocar pruebas).
  No se ha hecho: es otro PR.

## 6. D-5 · Estado de Cauce informativo y de solo lectura

Hoy, `Estado de Cauce` está montado siempre, pero `GET /api/cauce/resumen` responde `{"laboratorio": false}` en
producción. El autorrelleno **no** se monta en producción (`SOLO_LABORATORIO`) y se mantiene así (prueba nueva).

Propuesta (Monitor, rama `claude/e31-estado-cauce-solo-lectura`, PR borrador aparte; **no cambia la candidata**):
`GET /api/cauce/estado`.
- Solo administrador; solo lectura (POST/PUT/PATCH/DELETE → 405).
- Apagado por defecto en producción (404) y solo con `MONITOREO_ESTADO_CAUCE_PRODUCCION=1`.
- Sin dirección del puesto Forms, perfiles, identificadores de operaciones, cuenta/usuario/puertos/dominios del
  aislamiento, sin nodos remotos.
- Contenido: versión de Monitor, estado de red según NE, expedientes por estado, recuperación, operaciones de Forms por
  revisar, vigencia de la firma del aislamiento y la lista «necesita a una persona».

**Pendiente antes de activarlo** (revisión de seguridad, por quien decida Diego):
1. Confirmar que ningún campo permite deducir datos personales (hoy solo cuentas y estados).
2. Decidir si el puesto Forms (llamada local `GET /api/operaciones`) debe consultarse desde producción o si basta el
   contador del propio Monitor.
3. Falta la interfaz (hoy solo la API): `cauce.js` sigue leyendo `/api/cauce/resumen`.
4. Pruebas físicas del perfil operativo.

## 7. Criterios para autorizar la fusión

Se puede pedir a Diego que autorice fusionar **cuando se cumpla todo esto** (y no antes):

1. **P0, P1, P2, P3, P4, P6 y P7 en PASA**, con evidencia guardada, sobre el paquete que se va a fusionar (mismo commit).
2. E14 idéntica antes y después de cada prueba (foto 0.5).
3. CI verde en los tres PR con el commit final (se permite un reintento de un trabajo de Windows solo si falló por
   tiempo y está registrado; el experimental de PostgreSQL no cuenta).
4. Ningún hallazgo de gravedad alta sin corregir (H1 está corregido).
5. Decisión de Diego sobre D-5 y sobre el perfil operativo, y revisión de seguridad hecha si se activa Estado de Cauce.
6. Fusión con commit de fusión (sin squash), en este orden: Network Engine, Forms y Monitor; el manifiesto se actualiza
   si cambia algún commit y se regenera y verifica el paquete.
7. P5 aparte: no bloquea la fusión, pero **sí bloquea declarar** que la candidata arranca bien tras reiniciar.

**Esto no declara aptitud para producción.** Para producción faltan además la base legal de los datos reales, la
autorización de los proveedores de cada portal, DPAPI verificado en Windows y la decisión D-5.

## 8. E31.1 · Corrección de puertos (06-12, tras P1 PASA y P2 FALLA)

| Defecto | Evidencia (MSI, P2) | Corrección | Cómo se comprueba |
|---|---|---|---|
| **D1** Cuatro puertos de +600 (9465, 9470, 9475, 9480) caían en 9400–9499, rango que los filtros de E13/E14 reservan a la cuenta aislada: WinError 10013 aunque nadie escuchara | `iniciar` falló: «el portal de citas no respondió en 9475»; un socket de prueba no pudo abrir ningún puerto de 9400 a 9499 | La candidata pasa a **+150**: Monitor 8250, Forms 9015, NE 9030, portal 9020, citas 9025 (manifiesto). Sin coincidencias con E14 ni otras instalaciones | `COMPROBAR_PUERTOS.cmd` (capacidad real de escucha, rango, coincidencias, motores) y `tests/test_e31_puertos.py` |
| **D2** `lab.py` convertía en 0 un desplazamiento fuera de 0–500: los motores iban a los puertos base (8100/8865/8880) | La validación rápida de P2 corrió en los puertos base | `desplazamiento_puertos()` detiene el arranque con error si no es un entero de 0 a 500 | `tests/test_e31_puertos.py::D2DesplazamientoInvalidoTest` |

Consecuencias que conviene saber: (1) la CI de «Combinación» validaba el +600 **sin saberlo en los puertos base**, porque
D2 lo convertía en 0; ahora corre de verdad en +150. (2) Una única fuente de puertos: el manifiesto
(`perfiles.candidata_paralela`) alimenta el instalador, `puertos.py`, `comprobar_puertos.py` y `e14.py`; `iniciar` de una
instalación paralela se niega a arrancar si sus puertos no se pueden abrir. (3) La comprobación no envía ninguna solicitud
a servicios de E14. (4) El paquete `ec8797a` queda **NO_USAR** para nuevas instalaciones. (5) El perfil operativo (+700)
no se instaló y su tope de lab.py (500) no le aplica, pero su tabla de puertos sí pasa por la misma comprobación.
Límite: «puede abrir un socket ahora» no garantiza que siga pudiendo; lo demuestra el arranque real en P2.
