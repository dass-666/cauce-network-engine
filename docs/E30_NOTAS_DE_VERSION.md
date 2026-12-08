# Cauce E30-rc1 · notas de versión, manifiesto único y restauración (T10)

Estado: **candidata de laboratorio, sin fusionar ni etiquetar**. Nada de esto está instalado en la MSI ni en E14.

## 1. Identidad de la combinación

La identidad de la versión la lleva **un único archivo**: `scripts/distribucion/manifiesto.json` (esquema
`cauce.distribucion/1`). Es la única fuente de commits, puertos, versión de Chromium y perfiles.

| Componente | Repositorio / rama | Commit fijado | Versión declarada |
|---|---|---|---|
| Network Engine | cauce-network-engine `claude/e30-bloqueos` | el commit que contiene el manifiesto (base obligatoria `e0ddbbb`) | 0.2.0.dev0 |
| Monitor | cauce-monitor-engine `claude/project-thread-we4qf7` | ver `monitor.commit` | 2.2.2-dev |
| Forms | CAUCE-UNIVERSAL-CONEXION `claude/e30-contrato-vigente` | `9eb3ee9` | 0.2.0rc2 |
| Coordinador de nodos | cauce-network-engine | `703be26` (opcional, apagado por defecto) | — |
| Chromium de Monitor | Playwright 1.63.0 (Node) | revisión 1243 | — |
| Chromium de Forms | Playwright 1.65.3 (Python, `requirements.lock`) | revisión 1255 | — |

**Por qué no se subieron los números de versión.** La versión de Monitor sale de `jarvis/project.yaml` (regla: no
tocar Jarvis) y NE tiene una prueba que fija `0.2.0.dev0`. Subirlas sin decisión de producto rompería pruebas o
tocaría otro proyecto. La identidad verificable es el manifiesto + los commits exactos; `combinacion.py verificar`
comprueba que las versiones declaradas coinciden con las que cada repositorio dice de sí mismo.

Comprobar la combinación:

```
python scripts/distribucion/combinacion.py verificar --monitor <clon> --forms <clon> --coordinador <clon>
python scripts/distribucion/combinacion.py contratos  --monitor <clon> --forms <clon> --py-monitor <python> --py-forms <python>
python scripts/distribucion/puertos.py --ocupacion
```

`verificar` falla (rc 1) si cualquier commit, PIN o huella de contrato no coincide. La prueba
`test_incompatibilidad_deliberada_ne_cambia_un_archivo_del_contrato` demuestra que un cambio incompatible se detecta.

## 2. Cambios de E30 (resumen)

| Tarea | Cambio | Dónde |
|---|---|---|
| T1 | Publicador de nodos apagado por defecto; activación/desactivación explícita, persistente y visible; `iniciar` no contacta nodos sin autorización; se conserva `CAUCE_E14_SIN_NODOS` | NE `scripts/e14` |
| T2 | El instalador falla si el Chromium de Forms no arranca de verdad (comprobación en contexto); conserva la restauración | NE `scripts/laboratorio_integrado/lab.py` |
| T3 | CI de la combinación exacta del manifiesto (Linux y Windows): verificar, contratos, instalación y `validar rapido` | NE `.github/workflows/combinacion.yml` |
| T4 | Contrato Forms↔NE apuntado a NE `e0ddbbb` (PIN, huellas, semántica aditiva; `owner_local_review_pending` intacto) | Forms PR #10 |
| T5 | `requirements.lock` en Forms (Playwright 1.65.3); el instalador prefiere el lock y registra su huella. **Chromium no unificado**: con 1.63.0 (la de Monitor) Forms se bloquea al cerrar WebSockets en modo sin conexión; Forms exige >= 1.65 | Forms PR #10, NE `lab.py` |
| T6 | Perfil operativo separado (+700, secretos fuera de archivos en claro, Monitor en producción, sin rutas de laboratorio) | NE `scripts/distribucion/perfil_operativo.py`, `docs/E30_PERFIL_OPERATIVO.md` |
| T7a | Registro de paradas con eventos de Windows en solo lectura; nunca inventa causa | NE `scripts/e14/operacion_e14.py` |
| T7b | Arranque al iniciar sesión **opcional, apagado**; sin `--crear-tarea-real` solo simula | NE `e14.py arranque` |
| T8 | Aviso grave de operaciones/reservaciones inciertas antiguas (umbral 24 h configurable); nunca se resuelven solas | Monitor PR #29 |
| T9 | Tabla única de puertos con detección de quién ocupa cada uno | NE `scripts/distribucion/puertos.py` |
| T10 | Este documento + manifiesto único | NE |
| T11 | Las credenciales de laboratorio solo van a destinos autorizados; falla antes de la petición | Monitor PR #29 |
| T12 | Verificación de fuentes de instalación (commit exacto, árbol limpio) | NE |
| T13 | En producción (o con `MONITOREO_RUTA_SISTEMA=1`) Monitor deja el tráfico en la ruta del sistema: NE observa e informa, no elige interfaz | Monitor PR #29 |

## 3. Instalación de la candidata (paralela, +150)

1. Generar el paquete desde el manifiesto (equipo con acceso a los tres repositorios):
   `CAUCE_E10_VERSIONES=scripts/distribucion/manifiesto.json python scripts/e14/crear_paquete_e14.py`
2. Verificar: `python scripts/e14/crear_paquete_e14.py --verificar <zip>` y comparar el SHA256 con el `.sha256`.
3. Comprobar puertos libres: `python scripts/distribucion/puertos.py --ocupacion` (8250, 9015, 9030, 9020, 9025).
4. Instalar en carpeta nueva y vacía (propuesta `D:\Cauce\candidata-e31`) con `INSTALAR_CANDIDATA.cmd`; primero con
   `-Simular`. No toca E14, sus respaldos ni sus accesos.

## 4. Desinstalar / volver atrás

- **Candidata paralela**: detenerla (`e14.py detener` con su `CAUCE_E14_LAB`) y borrar su carpeta. E14 no se ve
  afectada porque no comparte carpeta, puertos ni datos.
- **Actualización de una instalación existente** (`ACTUALIZAR_CANDIDATA.cmd`): hace un respaldo previo y, si falla,
  restaura la versión anterior automáticamente. Restauración manual:
  `python scripts/e14/e14.py restaurar <respaldo.zip>` (deja el publicador APAGADO; hay que volver a autorizarlo).
- **Perfil operativo**: detener Monitor/NE del perfil y borrar la carpeta del perfil. Los secretos están en
  `secretos/` (DPAPI en Windows); la contraseña de administrador solo se mostró una vez.
- **Arranque al iniciar sesión** (si algún día se activó con permiso): `e14.py arranque desactivar --crear-tarea-real`.

## 5. Límites conocidos

- Dos revisiones de Chromium (Monitor 1243, Forms 1255): dos descargas. Unificar = subir Monitor a Playwright 1.65.3
  con su CI completa, en un cambio aparte.

- Monitor en producción no monta autorrelleno/Forms ni «Estado de Cauce» (decisión D-5 pendiente).
- El aislamiento de Forms depende de reglas de cortafuegos de E14 (9370/9380/9399).
- `huella.key` de Forms no está cifrada con DPAPI; el perfil comprueba su integridad contra `clave_id`.
- `candidata.ps1` con +150 no se ha ejecutado en Windows (el contenedor no tiene PowerShell): es prueba física P1.
- Ninguna prueba física P0–P7 se ha hecho; ver `docs/E30_PRUEBAS_FISICAS_P0_P7.md`.
