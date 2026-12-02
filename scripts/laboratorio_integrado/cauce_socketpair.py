"""Cauce E13 · socketpair para la cuenta del conector en Windows (se carga con `sitecustomize`).

En Windows, `socket.socketpair()` se emula con una conexión TCP a 127.0.0.1 en un puerto efímero cualquiera; asyncio la
usa internamente (Playwright depende de ella). El filtro WFP del conector niega por defecto TODO el loopback, así que aquí
el par se crea en el rango RESERVADO 9400–9499: el filtro solo deja a la cuenta conectar ahí, y solo la cuenta puede
escuchar en ese rango. Además se comprueba, como CPython, que quien conecta es el propio extremo.
"""
from __future__ import annotations

import random
import socket

RANGO = range(9400, 9500)
_original = socket.socketpair


def socketpair(family=socket.AF_INET, type=socket.SOCK_STREAM, proto=0):
    if family not in (socket.AF_INET, socket.AF_INET6) or type != socket.SOCK_STREAM:
        return _original(family, type, proto)
    host = "127.0.0.1" if family == socket.AF_INET else "::1"
    for port in random.sample(RANGO, len(RANGO)):
        lsock = socket.socket(family, type, proto)
        try:
            lsock.bind((host, port))
            lsock.listen()
            break
        except OSError:
            lsock.close()
    else:
        raise OSError("no hay puerto libre en 9400-9499 para socketpair")
    try:
        addr, port = lsock.getsockname()[:2]
        csock = socket.socket(family, type, proto)
        try:
            csock.setblocking(False)
            try:
                csock.connect((addr, port))
            except (BlockingIOError, InterruptedError):
                pass
            csock.setblocking(True)
            ssock, _ = lsock.accept()
        except BaseException:
            csock.close()
            raise
    finally:
        lsock.close()
    if ssock.getpeername() != csock.getsockname() or csock.getpeername() != ssock.getsockname():
        ssock.close()
        csock.close()
        raise ConnectionError("socketpair: conexión inesperada")
    return ssock, csock


def instalar():
    socket.socketpair = socketpair
