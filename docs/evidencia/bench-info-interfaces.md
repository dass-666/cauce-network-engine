# Medición: GET /node/v1/info con detección de interfaces lenta (SIMULACIÓN)

Comando: `python scripts/bench_agente_info.py --delay 3 --refresh 4 --polls 40 --every 1` (detección simulada de 3 s; no mide PowerShell real).

## Antes (fa38dc1)
```json
{
  "delay_s": 3.0,
  "refresh_s": 4.0,
  "polls": 40,
  "p50_ms": 2.2,
  "p95_ms": 3002.9,
  "max_ms": 3003.7,
  "over_1s": 10,
  "interfaces_state": {
    "(sin campo)": 40
  }
}
```

## Después (esta rama)
```json
{
  "delay_s": 3.0,
  "refresh_s": 4.0,
  "polls": 40,
  "p50_ms": 2.0,
  "p95_ms": 3.5,
  "max_ms": 6.4,
  "over_1s": 0,
  "interfaces_state": {
    "unknown": 3,
    "fresh": 37
  }
}
```

Pendiente físico: repetir en el nodo real (Get-NetAdapter de 2-7 s) tras instalar la corrección.
