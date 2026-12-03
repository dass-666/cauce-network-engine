# Caché de adaptadores del nodo remoto: rendimiento antes y después (2026-12-03)

Equipo: DESKTOP-6E92VDJ (Windows 11 Pro, Python 3.14.5). Orden: `python scripts/bench_nodo_info.py 45 10`
(agente de prueba en 127.0.0.1 con la detección REAL de adaptadores; TTL reducido a 10 s para ver varias renovaciones en 45 s).

## Antes (main fa38dc1)

```text
detección de adaptadores aislada: 2.90 s
duración 45 s, TTL de adaptadores 10 s
ping        n=18   mediana=    1.7 ms  p95=   28.9 ms  máx=  151.4 ms  >1 s: 0
info        n=18   mediana=   12.6 ms  p95= 2281.9 ms  máx= 2409.7 ms  >1 s: 4
results     n=18   mediana=    1.3 ms  p95=   17.0 ms  máx=   18.1 ms  >1 s: 0
ping_extra  n=89   mediana=    2.2 ms  p95=   25.1 ms  máx=  150.8 ms  >1 s: 0
```

## Después (rama claude/nodo-interfaces-cache)

```text
detección de adaptadores aislada: 2.92 s
duración 45 s, TTL de adaptadores 10 s
ping        n=23   mediana=    1.7 ms  p95=   25.4 ms  máx=  150.9 ms  >1 s: 0
info        n=23   mediana=    1.4 ms  p95=   21.7 ms  máx=   72.6 ms  >1 s: 0
results     n=23   mediana=    1.4 ms  p95=   15.9 ms  máx=   17.8 ms  >1 s: 0
ping_extra  n=91   mediana=    1.7 ms  p95=   18.1 ms  máx=  151.9 ms  >1 s: 0
estado de la medición en /info: {'fresh': 23}  edad máx: 12.1 s
```
