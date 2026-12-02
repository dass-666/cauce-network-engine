# Cauce E14 · instalar y actualizar la versión candidata

Laboratorio, datos ficticios, sin fusionar. Requisitos: Windows 11, Python 3.10+, git y acceso a GitHub durante la instalación.

## 1. Qué es el paquete

`cauce-e14-candidata-<commit>.zip` (+ `.sha256`), creado con `python scripts\e14\crear_paquete_e14.py`:

| Archivo | Para qué |
|---|---|
| `cauce-network-engine.bundle` | Network Engine completo en su commit exacto (`git bundle`, sin red) |
| `manifiesto.json` | commits de los cuatro componentes, huella del bundle, requisitos |
| `INSTALAR_CANDIDATA.cmd` | instala la primera vez y **actualiza** si ya hay una instalación |
| `CANDIDATA_E14.md`, `ACTUALIZACION_E14.md` | esta documentación |

Componentes y dónde se instalan (todos en el commit exacto de `versiones_e14.json`):

| Componente | Origen | Carpeta |
|---|---|---|
| Network Engine | bundle del paquete | clon `ne-src` + `cauce-lab-e14\network-engine` |
| Monitor, Forms | GitHub (commit exacto, con límite de tiempo) | `cauce-lab-e14\monitor`, `\forms` (+ puesto aislado) |
| **Coordinador de nodos remotos** | GitHub (commit exacto) o `CAUCE_E14_FUENTE_COORDINADOR` (clon local, sin red) | `cauce-lab-e14\nodos-coordinador` (marca `.commit`) |

El coordinador es un componente **opcional**: si no se puede descargar o instalar, la instalación sigue (avisa), Cauce arranca y funciona igual,
y la sección «Nodos remotos» queda vacía («sin publicador»). Sus datos (registro de nodos, resultados, auditoría y las credenciales de los nodos,
**cifradas con DPAPI**) viven en `cauce-lab-e14\datos\nodos-coordinador`, así que entran en `respaldar` y vuelven con `restaurar`.
Si el coordinador se usaba antes con sus datos en `%LOCALAPPDATA%\CauceNetworkEngine\remote`, el instalador los **copia** una sola vez (los originales no se tocan).

## 2. Instalar por primera vez

```powershell
# descomprima el paquete y, en esa carpeta:
.\INSTALAR_CANDIDATA.cmd                      # o INSTALAR_CANDIDATA.cmd C:\ruta\carpeta
python <carpeta>\ne-src\scripts\e14\e14.py iniciar --real
python <carpeta>\ne-src\scripts\e14\compatibilidad_e14.py     # esperado: sin fallos
```

## 3. Actualizar a una candidata nueva

1. Verifique el paquete: `python crear_paquete_e14.py --verificar <zip>` (huella, bundle, commits y que los componentes se pueden descargar).
2. Ejecute `INSTALAR_CANDIDATA.cmd` del paquete nuevo. Detiene E14, **respalda los datos** (incluidos los del coordinador), pasa el clon al commit nuevo
   y llama a `e14.py instalar`, que aparta la instalación anterior y **la restaura sola si la nueva falla**.
3. `iniciar --real` y `compatibilidad_e14.py`. Las consultas automáticas de los nodos arrancan **pausadas**: se activan a mano.
4. Tras actualizar el motor, las sesiones restauradas piden revisión humana (diseño): revíselas desde «Conexiones» o Monitor.

## 4. Volver atrás (rollback)

```powershell
python e14.py detener
python e14.py restaurar C:\Users\<usuario>\cauce-lab-e14-respaldos\datos-e10-<fecha>.zip     # exige la huella; Forms no retrocede su registro de operaciones
# vuelva al commit anterior (paquete anterior o `git checkout --detach <commit anterior>` en ne-src) y:
python e14.py instalar --esperado <commit anterior>
```

## 5. Credenciales de los nodos

- No se exportan en claro: el respaldo lleva los archivos `node-<id>.token` tal como los guarda el coordinador (DPAPI, ligados al usuario de Windows).
- Restaurar en **otro usuario o equipo** no puede descifrarlas: el nodo aparecerá con «Error» y hay que volver a registrarlo (el nodo emite una credencial nueva).
- Las órdenes pendientes de la pantalla (que llevan una credencial) no entran en los respaldos y caducan a los 10 min.
