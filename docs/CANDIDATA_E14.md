# Cauce E14 · versión candidata consolidada (2 de diciembre de 2026)

**Estado: candidata de LABORATORIO. Sin fusionar.** Los tres motores están en la rama `claude/project-thread-ftl439` de su
repositorio (ninguna se ha fusionado en `main`). Datos ficticios, solo instancias locales.

## 1. Combinación

| Motor | Repositorio | Rama | Commit | Versión | Pull request |
|---|---|---|---|---|---|
| Network Engine | dass-666/cauce-network-engine | `claude/project-thread-ftl439` | el de esta candidata (ver `estado.json`; la comprobación lo muestra) | 0.2.0.dev0 | #18 |
| Monitor | dass-666/Cauce-monitor-engine | `claude/project-thread-ftl439` | `0e751dd` | 2.2.2-dev | #20 |
| Forms | dass-666/CAUCE-UNIVERSAL-CONEXION | `claude/project-thread-ftl439` | `1306e2a` | 0.2.0rc2 | — |
| Coordinador de nodos remotos (**componente opcional** de la instalación, en `nodos-coordinador`) | dass-666/cauce-network-engine | `claude/nodo-remoto-tailscale` (PR #19) | `d233945` | 0.1.0 | #19 |

El commit de Network Engine de la candidata es el que fija `scripts/e14/versiones_e14.json` en la instalación; la orden
`python scripts/e14/compatibilidad_e14.py` lo compara con la rama local y con lo publicado.

Qué contiene (resumen; el detalle está en `GESTION_CONEXIONES.md`): pantalla «Conexiones» con interfaces físicas, uso por
conexión, recuperación segura de la red e incidentes, continuidad principal/respaldo, nodos remotos (alta, baja, nombre,
consultas, supervisión del publicador); Monitor lee el estado (Jornada) y emite la credencial temporal del puesto Forms
aislado; Forms no envía a portales externos sin conectividad comprobada y estable.

## 2. Compatibilidad entre versiones (comprobada el 2026‑12‑02 con `compatibilidad_e14.py`, solo lectura)

Contratos que usan unos motores de otros y versión mínima que los trae:

| Quién → a quién | Contrato | Lo trae |
|---|---|---|
| Monitor → NE (read) | `/status/connectivity` con `recovery`, `/status/continuity`, `/status/remote-nodes` | NE E17b/E18b/E21 |
| Monitor → NE (issuer) | `/issued-sessions`, `/continuity/source` | NE E17b/E18b |
| Forms → NE (session) | registro y latidos; la vista de la sesión lleva `network_gate` | NE E17c |
| Monitor → Forms | `CAUCE_NE_SESSION_TOKEN_FILE` temporal en el entorno del puesto aislado | Monitor E17b |
| Publicador → coordinador | `Coordinator`, `NodeRegistry` de la rama de nodos remotos | `d233945` |

Reglas de compatibilidad que se comprueban: un Network Engine **sin** `recovery`/`network_gate` hace que Monitor y Forms
**bloqueen** los envíos externos (nunca los permiten por omisión); un Monitor sin `remote_nodes` muestra «Network Engine no informa»;
la credencial `read` no llega a la administración (403). Resultado de la última comprobación: **26 OK, 0 fallos**.

Hallazgo de esta revisión (corregido): `restaurar` devolvía el archivo PID del publicador de nodos y órdenes pendientes
(con credenciales cifradas con DPAPI). Un PID viejo podía coincidir con otro proceso vivo y el publicador «ya estaría en
marcha». Ahora `respaldar` y `restaurar` los descartan (con el publicador detenido).

## 3. Arranque conjunto

`INICIAR_E14.cmd` (o el botón del panel) arranca, en este orden: portal de citas → Network Engine → Monitor → Forms (puesto aislado
por la puerta firmada) → portal propio → **publicador de nodos** (solo si el coordinador está instalado y arranca;
`CAUCE_E14_SIN_NODOS=1` lo omite; si falla se avisa y el resto sigue). «Iniciar Cauce» usa enlaces **simulados**; «Iniciar (mediciones reales)» mide este equipo. `DETENER_E14.cmd` los
detiene todos, incluido el publicador. E14 y E13 usan los mismos puertos: no corren a la vez.

Valores por omisión al arrancar: consultas de continuidad **pausadas**; consultas automáticas de **todos** los nodos
**pausadas** (también tras reiniciar el publicador); rotación de conexiones **apagada**; el motor no modifica las rutas de
Windows; los 429/403 detienen sin cambiar de conexión ni de nodo.

## 4. Instalación y restauración

```powershell
cd C:\Users\MSIGF\Cauce-AI-Center\cauce-lab-e14\ne-src\scripts\e14
python e14.py instalar --esperado <commit de Network Engine>   # respalda los datos, aparta lo anterior y lo restaura si falla
python e14.py iniciar --real --no-abrir
python compatibilidad_e14.py                                   # 26 OK esperados
python e14.py detener
python e14.py respaldar                                        # zip + .sha256 en %USERPROFILE%\cauce-lab-e14-respaldos
python e14.py restaurar <zip>                                  # exige la huella; el registro de operaciones de Forms NO retrocede
```

- La instalación exige un clon **sin cambios sin guardar** y un commit exacto.
- Tras `restaurar`, Network Engine arranca con una **marca general** y todas las sesiones piden revisión humana (diseño: el
  estado de sesiones restaurado se trata como copia anterior). Hay que revisarlas desde «Conexiones» o Monitor; no se resuelven solas.
- Nota operativa: la instalación descarga de GitHub sin límite de tiempo; una descarga colgada la dejó 20 min parada
  (se cortó el proceso y se repitió sin pérdida: `.anterior` se recupera solo).
- **Coordinador de nodos remotos**: se instala con la candidata en su commit exacto (`nodos-coordinador`) y sus datos están en
  `datos
odos-coordinador`, dentro del respaldo (credenciales cifradas con DPAPI, nunca en claro). En otro usuario o equipo hay que
  volver a registrar los nodos. Si no está o no arranca, Cauce funciona igual. Paquete instalable y actualización: `ACTUALIZACION_E14.md`.

**Instalación nueva (paquete): sin el aislamiento operativo de Forms** (ni cuenta restringida ni `C:\CauceConector`); solo laboratorio. Orden de fusión de los PR: `ORDEN_FUSION_E14.md`.

## 5. Bloqueos pendientes de validación física (no resueltos)

1. **Dos enlaces de internet a la vez de forma permanente**: Wi‑Fi + teléfono por USB funcionó, pero Windows soltaba la Wi‑Fi
   (directiva «minimizar conexiones simultáneas»). Se aplicó una solución reversible con aprobación (`CONEXIONES_SIMULTANEAS.ps1`;
   copia en `cauce-lab-e14-respaldos`). El teléfono se desenchufó después: falta repetir con el teléfono conectado.
2. **Servidor propio accesible desde ambas conexiones** (con IP pública y que informe la IP que ve): sin él no se puede validar la
   conmutación real ni verificar la salida pública. Un destino local no usa ninguna conexión física.
3. **Segundo nodo remoto o segundo enlace del nodo**: con un solo nodo no hay a dónde conmutar; la salida pública del nodo
   sigue «NO verificada».
4. **Recuperación y restricción reales del servicio** en un nodo: solo están en pruebas automáticas.
5. **Corte físico real** de la conexión (cortaría el control remoto): detección por sondeo real probada, no con el cable.
6. Pruebas físicas F4–F9 y túnel con Ronaldo, apagado real y exportar operaciones del Forms aislado a respaldos (pendientes de E14).
7. Hallazgos de permisos del equipo sin decidir: `C:\cauce-coincidencia` modificable por cualquier cuenta local y `%TEMP%` de
   MSIGF con «Todos: control total» (la propuesta `PERMISOS_PROPUESTA.ps1` simula por omisión y no se ha aplicado).

## 6. Fuera de alcance de esta candidata

Datos reales, rotación de IP, proxies abiertos, cambio de nodo para superar restricciones y cualquier fusión en `main`.
