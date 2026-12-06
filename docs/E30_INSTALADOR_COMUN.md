# E30 · Fase 5 · Instalador común: diseño e inventario de scripts

**Decisión D-2 (Diego, 06-12):** avanzar hacia **un solo instalador**. Por ahora solo se prepara la arquitectura. No se
borran instalaciones anteriores y no se reescribe todo de golpe. **Este documento no borra ni mueve nada.**

## 1. Problema (M5 del informe de integración)

- `scripts/` tiene unas 14 300 líneas, más que el núcleo (`cauce/`, unas 13 600).
- La instalación E14 se construye **encadenando y parcheando** módulos: `e14.py` importa `e13`, que importa `e10`, que
  lanza `laboratorio_integrado/lab.py` (más `candidatas.py`).
- Cada etapa fija sus variables con `os.environ.setdefault` y redefine funciones de la anterior.
- Hay 6 archivos `versiones_eNN.json` y dos copias de Network Engine instaladas: el motor y `nodos-coordinador`.
- Resultado: para saber qué hace «Instalar», hay que leer cuatro archivos y su orden de importación.

## 2. Arquitectura propuesta (por pasos, cada uno reversible)

```
scripts/distribucion/
  manifiesto.json        ← ÚNICA fuente de la combinación (E30, ya existe)
  combinacion.py         ← verificar / contratos (E30, ya existe)
  puertos.py             ← tabla única y quién ocupa (E30, ya existe)
  perfil_operativo.py    ← perfil operativo (E30, ya existe)
  instalador.py          ← (FUTURO) un solo punto de entrada:
        instalar --perfil {laboratorio|candidata|operativo} --carpeta DIR
        actualizar DIR / restaurar DIR / desinstalar DIR / estado DIR
```

Principios:
1. **Un perfil = datos, no código.**
   - Puertos, carpeta, entorno de Monitor, aislamiento, publicador y portal de laboratorio salen de
     `manifiesto.json["perfiles"]`.
   - Nada de `setdefault` encadenados.
2. **Pasos explícitos y en orden**, cada uno idempotente y con su comprobación:
   - descargar o verificar fuentes (T12);
   - crear entornos con `requirements.lock` (T5);
   - Chromium comprobado (T2);
   - configuración del perfil;
   - secretos con secrets_store (T6);
   - comprobación final con `combinacion.py verificar` y `perfil_operativo.py comprobar`.
3. **Se conserva lo que ya funciona** de `lab.py`:
   - la instalación anterior se aparta en `.anterior` y se restaura si algo falla;
   - entorno limpio de procesos hijos;
   - respaldo previo.
   El instalador nuevo **llama** a esas funciones; no las copia.
4. **Compatibilidad:**
   - E14 sigue instalándose con `INSTALAR_E14.cmd` hasta que Diego decida retirarlo.
   - El instalador común nace en paralelo, se prueba con la candidata E30 y solo después sustituye a la cadena.

Orden sugerido (cada paso, un PR pequeño):

| Paso | Cambio | Riesgo | Cómo se comprueba |
|---|---|---|---|
| 5.1 | `instalador.py estado DIR`, solo lectura: lee `estado.json` y el manifiesto | nulo | prueba unitaria y la candidata E30 |
| 5.2 | `instalador.py instalar --perfil candidata` delegando en `lab.Lab.instalar` con el perfil del manifiesto | bajo | flujo `combinacion.yml` paso 3, cambiando la orden |
| 5.3 | Igual para `--perfil operativo`, tras D-5 (Forms en producción) | medio | P0 y P1 físicas |
| 5.4 | `e14.py` pasa a ser un envoltorio de `instalador.py --perfil laboratorio` con los puertos de E14 | medio | `test_e27_2_e14_intacta.py`, `compatibilidad_e14.py` |
| 5.5 | Retirada (archivar en una rama, no borrar) de e10–e13 cuando nada los importe | bajo | `grep` de importaciones vacío y CI en verde |

## 3. Inventario de `scripts/` (06-12, rama `claude/e30-bloqueos`)

Leyenda:
- **N:** necesario hoy.
- **D:** duplicado o encadenado.
- **H:** histórico; nadie lo importa en E14.
- **L:** solo laboratorio.
- **F:** candidato a retirarse en el futuro, sin borrar.

| Carpeta | Archivos | Líneas (py/ps1) | Clase | Notas |
|---|---|---|---|---|
| `distribucion/` | 4 | ~1 000 | **N** | E30: manifiesto, combinación, puertos y perfil operativo. Núcleo del instalador común |
| `laboratorio_integrado/` | 13 | 2 925 | **N, L** | `lab.py`: instalación real, restauración, Chromium, fuentes verificadas. Se conserva y se reutiliza |
| `e14/` | 35 | 5 121 | **N, D** | Instalación usada en la MSI: panel, publicador, paquete, diagnóstico y registro de paradas. Encadena a e13 |
| `e13/` | 34 | 2 456 | **D, L** | Importado por e14: aislamiento del puesto Forms (cortafuegos WFP, firma). Lo del aislamiento debe pasar a un módulo propio |
| `e10/` | 10 | 1 123 | **D** | Importado por e13: comprobaciones previas, instalar y validar. Su lógica debe pasar a `instalador.py` |
| `candidatas/` | 8 | 398 | **D, F** | RC2/RC3 lado a lado. Lo usa e10 (`otras_paradas`). Retirar cuando RC2/RC3 ya no existan en la MSI |
| `e12/` | 21 | 1 231 | **H, F** | E12 en la MSI (`cauce-lab-e12`). Nadie lo importa. Conservar mientras exista esa instalación |
| `e11/` | 13 | 354 | **H, F** | Igual que e12 |
| `e27/` | 6 | 1 511 | **L, F** | Multinodo E27: agente de laboratorio y servicio de salud (Cloudflare). **En pausa por D4**; no se toca |
| `e29/` | 3 | 504 | **L, F** | Actualizador del agente y credenciales de salud. **En pausa por D4** |
| `windows/` | 7 | 213 | **N** | Instalación del servicio NE normal (`C:\cauce-msi`) |
| `diagnostico/` | 1 | 99 | **L** | Latido de Windows (CI) |
| `servidor_validacion/` | 2 | 0 py | **L, F** | Servidor de validación remoto (túnel), sin uso actual |
| `bench_nodo_info.py` | 1 | — | **L, F** | Medición de nodos |

**Duplicados concretos detectados:**
- **6 archivos de versiones:** `laboratorio_integrado/versiones.json`, `e10`–`e14/versiones_eNN.json`. Desde E30 manda
  `distribucion/manifiesto.json`; los demás quedan como **historial** de cada instalación.
- **Dos copias de NE instaladas:** `network-engine` y `nodos-coordinador` (703be26). Se justifica mientras el
  coordinador vaya fijado aparte. Con D4 (multinodo en pausa), el instalador común debería instalarlo **solo bajo
  petición**.
- **Puertos repartidos** en 5 sitios: `BASE` de lab, `PUERTOS_RC2`, `e14.PUERTO_CITAS`, `MONITOREO_PROXY_PUERTO` y los
  desplazamientos de cada eNN. Desde E30 los resume `distribucion/puertos.py`, con una prueba que compara con el código.

**No se ha borrado, movido ni archivado nada.**
