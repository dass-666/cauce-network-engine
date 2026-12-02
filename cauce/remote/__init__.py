"""Nodos remotos de Cauce Network Engine (primer nodo por Tailscale).

Dos papeles, en dos equipos distintos:

- ``agent``: proceso ligero en el equipo remoto. Escucha SOLO en 127.0.0.1 o en la IP de
  Tailscale del equipo, y ejecuta consultas de solo lectura contra una lista blanca de
  destinos fijada en su propia configuración. No es un proxy: la petición del coordinador
  nombra un destino de la lista, nunca una dirección, cabeceras ni cuerpo.
- ``coordinator``: en la MSI. Guarda el registro de nodos, les pide consultas y archiva los
  resultados con la evidencia del enlace usado.

Diseño, límites y lo que NO está comprobado: docs/NODO_REMOTO.md.
"""
NODE_API = "v1"
NODE_PREFIX = f"/node/{NODE_API}"
DEFAULT_NODE_PORT = 8790
SERVICE = "cauce-remote-node"
