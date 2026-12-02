"""Cauce E13 · Filtros de Windows Filtering Platform (WFP) para la cuenta cauce_conector: SIN acceso a 127.0.0.1 salvo
los puertos que necesita Forms (portal propio 9370, Network Engine 9380, proxy de salida 9399).

Por qué WFP: las reglas del Firewall de Windows no se aplican al tráfico de loopback (medido en la MSI: con la regla
«cauce-conector-loopback-tcp» activa, la cuenta seguía alcanzando 127.0.0.1:1235). WFP es la capa que usa el propio
firewall; un filtro propio en su subcapa sí ve las conexiones de loopback (condición FWP_CONDITION_FLAG_IS_LOOPBACK).

Filtros (persistentes, sobreviven al reinicio), en las capas ALE_AUTH_CONNECT v4 y v6, SOLO para el usuario de la cuenta:
  - BLOQUEAR toda conexión de loopback de cauce_conector (peso 1)
  - PERMITIR loopback de cauce_conector a 9370, 9380 y 9399 (peso 10)
No afecta a ninguna otra cuenta ni programa. Requiere administrador.
Uso: python wfp_conector.py instalar | quitar | ver
"""
from __future__ import annotations

import ctypes
import sys
import uuid
from ctypes import wintypes

CUENTA = "cauce_conector"
PUERTOS = (9370, 9380, 9399)

fwp = ctypes.WinDLL("fwpuclnt.dll")
adv = ctypes.WinDLL("advapi32.dll", use_last_error=True)
k32 = ctypes.WinDLL("kernel32.dll")


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def de(cls, s: str) -> "GUID":
        u = uuid.UUID(s)
        g = cls()
        ctypes.memmove(ctypes.byref(g), u.bytes_le, 16)
        return g


class DISPLAY(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("description", ctypes.c_wchar_p)]


class BLOB(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]


class _VAL(ctypes.Union):
    _fields_ = [("uint8", ctypes.c_uint8), ("uint16", ctypes.c_uint16), ("uint32", ctypes.c_uint32), ("uint64p", ctypes.c_void_p),
                ("blob", ctypes.POINTER(BLOB)), ("ptr", ctypes.c_void_p)]


class VALUE(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("v", _VAL)]


class CONDITION(ctypes.Structure):
    _fields_ = [("fieldKey", GUID), ("matchType", ctypes.c_uint32), ("value", VALUE)]


class _ACCU(ctypes.Union):
    _fields_ = [("filterType", GUID), ("calloutKey", GUID)]


class ACTION(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("u", _ACCU)]


class _CTX(ctypes.Union):
    _fields_ = [("rawContext", ctypes.c_uint64), ("providerContextKey", GUID)]


class FILTER(ctypes.Structure):
    _fields_ = [("filterKey", GUID), ("displayData", DISPLAY), ("flags", ctypes.c_uint32), ("providerKey", ctypes.c_void_p),
                ("providerData", BLOB), ("layerKey", GUID), ("subLayerKey", GUID), ("weight", VALUE),
                ("numFilterConditions", ctypes.c_uint32), ("filterCondition", ctypes.POINTER(CONDITION)), ("action", ACTION),
                ("ctx", _CTX), ("reserved", ctypes.c_void_p), ("filterId", ctypes.c_uint64), ("effectiveWeight", VALUE)]


class SUBLAYER(ctypes.Structure):
    _fields_ = [("subLayerKey", GUID), ("displayData", DISPLAY), ("flags", ctypes.c_uint32), ("providerKey", ctypes.c_void_p),
                ("providerData", BLOB), ("weight", ctypes.c_uint16)]


LAYER_V4 = GUID.de("c38d57d1-05a7-4c33-904f-7fbceee60e82")   # FWPM_LAYER_ALE_AUTH_CONNECT_V4
LAYER_V6 = GUID.de("4a72393b-319f-44bc-84c3-ba54dcb3b6b4")   # FWPM_LAYER_ALE_AUTH_CONNECT_V6
COND_USER = GUID.de("af043a0a-b34d-4f86-979c-c90371af6e66")  # FWPM_CONDITION_ALE_USER_ID
COND_FLAGS = GUID.de("632ce23b-5167-435c-86d7-e903684aa80c")  # FWPM_CONDITION_FLAGS
COND_RPORT = GUID.de("c35a604d-d22b-4e1a-91b4-68f674ee674b")  # FWPM_CONDITION_IP_REMOTE_PORT
COND_LPORT = GUID.de("0c1ba1af-5765-453f-af22-a8f791ac775b")  # FWPM_CONDITION_IP_LOCAL_PORT
LISTEN_V4 = GUID.de("88bb5dad-76d7-4227-9c71-df0a3ed7be7e")   # FWPM_LAYER_ALE_AUTH_LISTEN_V4
LISTEN_V6 = GUID.de("7ac9de24-17dd-4814-b4bd-a9fbc95a321b")   # FWPM_LAYER_ALE_AUTH_LISTEN_V6
SUB = GUID.de("6c2c7a1e-0c8e-4c39-9a7b-4f1c2a13e130")
FWP_UINT8, FWP_UINT16, FWP_UINT32, FWP_SD = 1, 2, 3, 14
MATCH_EQUAL, MATCH_FLAGS_ALL, MATCH_RANGE = 0, 6, 5
FWP_RANGE = 0x102
IS_LOOPBACK = 0x00000001
ACTION_BLOCK, ACTION_PERMIT = 0x1001, 0x1002
PERSISTENT = 0x1


def clave_filtro(capa: str, nombre: str) -> GUID:
    return GUID.de(str(uuid.uuid5(uuid.UUID("6c2c7a1e-0c8e-4c39-9a7b-4f1c2a13e130"), f"{capa}:{nombre}")))


def sd_de_la_cuenta() -> BLOB:
    sid = ctypes.c_void_p()
    tam = wintypes.DWORD(0)
    dom = wintypes.DWORD(0)
    uso = wintypes.DWORD()
    adv.LookupAccountNameW(None, CUENTA, None, ctypes.byref(tam), None, ctypes.byref(dom), ctypes.byref(uso))
    buf = ctypes.create_string_buffer(tam.value)
    dbuf = ctypes.create_unicode_buffer(dom.value)
    if not adv.LookupAccountNameW(None, CUENTA, buf, ctypes.byref(tam), dbuf, ctypes.byref(dom), ctypes.byref(uso)):
        raise OSError(f"no existe la cuenta {CUENTA}")
    psid = ctypes.c_wchar_p()
    adv.ConvertSidToStringSidW(buf, ctypes.byref(psid))
    sddl = f"O:LSD:(A;;CC;;;{psid.value})"
    psd = ctypes.c_void_p()
    n = wintypes.ULONG()
    if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(psd), ctypes.byref(n)):
        raise ctypes.WinError(ctypes.get_last_error())
    return BLOB(n.value, psd.value)


def abrir():
    h = wintypes.HANDLE()
    r = fwp.FwpmEngineOpen0(None, 10, None, None, ctypes.byref(h))
    if r:
        raise OSError(f"FwpmEngineOpen0: 0x{r & 0xffffffff:08x}")
    return h


def _ok(r, que):
    if r and (r & 0xffffffff) not in (0x80320009, 0x80320008):   # ya existe / no existe: idempotente
        raise OSError(f"{que}: 0x{r & 0xffffffff:08x}")


ESTADO = __import__("pathlib").Path(__file__).with_name("wfp_conector_estado.json")
RESERVADO = (9400, 9499)           # E13 v2: rango propio de la cuenta (socketpair, ver cauce_socketpair.py); nadie más escucha
NOMBRES_V2 = ["bloquear", "permitir_reservado", "escucha_bloquear_reservado", "escucha_permitir_reservado"]


class RANGE(ctypes.Structure):
    _fields_ = [("low", VALUE), ("high", VALUE)]


def ajenos_en_rango_dinamico() -> list[int]:
    """Puertos efímeros en escucha AHORA por procesos de OTRAS cuentas (Steam, NVIDIA, RPC…): se bloquean uno a uno."""
    import subprocess
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True).stdout
    pids_cuenta = set()
    try:
        q = subprocess.run(["tasklist", "/FI", f"USERNAME eq {CUENTA}", "/FO", "CSV", "/NH"], capture_output=True, text=True).stdout
        pids_cuenta = {int(l.split('","')[1]) for l in q.splitlines() if l.startswith('"') and '","' in l}
    except (ValueError, IndexError):
        pass
    puertos = set()
    for l in out.splitlines():
        c = l.split()
        if len(c) >= 5 and c[3].upper() in ("LISTENING", "ESCUCHANDO") and c[1].startswith(("127.0.0.1:", "0.0.0.0:", "[::]:", "[::1]:")):
            pto, pid = int(c[1].rsplit(":", 1)[1]), int(c[4])
            if DINAMICO[0] <= pto <= DINAMICO[1] and pid not in pids_cuenta:
                puertos.add(pto)
    return sorted(puertos)


def quitar(h):
    import json as _j
    extra = _j.loads(ESTADO.read_text("utf-8")).get("nombres", []) if ESTADO.exists() else []
    for capa in ("v4", "v6"):
        for nombre in NOMBRES_V2 + ["permitir_dinamico"] + [f"permitir_{p}" for p in PUERTOS] + extra:
            k = clave_filtro(capa, nombre)
            fwp.FwpmFilterDeleteByKey0(h, ctypes.byref(k))
    fwp.FwpmSubLayerDeleteByKey0(h, ctypes.byref(SUB))


def instalar(h):
    """E13 v2: DENEGAR POR DEFECTO todo el loopback de la cuenta, sin instantáneas. Solo se permiten:
       - conectar a 9370 (portal propio), 9380 (Network Engine), 9399 (proxy de salida);
       - conectar a 9400–9499, el rango reservado donde SOLO la cuenta puede escuchar (sus propios socketpair).
    Un servicio nuevo, abra el puerto que abra (efímero o fijo, IPv4 o IPv6), queda fuera de su alcance."""
    sd = sd_de_la_cuenta()
    _ok(fwp.FwpmTransactionBegin0(h, 0), "TransactionBegin")
    try:
        quitar(h)
        sl = SUBLAYER(SUB, DISPLAY("Cauce: cuenta del conector", "loopback denegado por defecto"), PERSISTENT, None, BLOB(0, None), 0x8000)
        _ok(fwp.FwpmSubLayerAdd0(h, ctypes.byref(sl), None), "SubLayerAdd")
        vivos = []
        for capa, layer, escucha in (("v4", LAYER_V4, LISTEN_V4), ("v6", LAYER_V6, LISTEN_V6)):
            def filtro(nombre, capa_guid, accion, peso, conds):
                arr = (CONDITION * len(conds))(*conds)
                f = FILTER()
                f.filterKey = clave_filtro(capa, nombre)
                f.displayData = DISPLAY(f"Cauce conector {capa} {nombre}", None)
                f.flags = PERSISTENT
                f.layerKey = capa_guid
                f.subLayerKey = SUB
                f.weight = VALUE(FWP_UINT8, _VAL(uint8=peso))
                f.numFilterConditions = len(conds)
                f.filterCondition = arr
                f.action = ACTION(accion)
                fid = ctypes.c_uint64()
                _ok(fwp.FwpmFilterAdd0(h, ctypes.byref(f), None, ctypes.byref(fid)), f"FilterAdd {capa} {nombre}")
            usuario = CONDITION(COND_USER, MATCH_EQUAL, VALUE(FWP_SD, _VAL(blob=ctypes.pointer(sd))))
            loop = CONDITION(COND_FLAGS, MATCH_FLAGS_ALL, VALUE(FWP_UINT32, _VAL(uint32=IS_LOOPBACK)))
            rango = RANGE(VALUE(FWP_UINT16, _VAL(uint16=RESERVADO[0])), VALUE(FWP_UINT16, _VAL(uint16=RESERVADO[1])))
            vivos.append(rango)
            rptr = ctypes.cast(ctypes.pointer(rango), ctypes.c_void_p).value
            filtro("bloquear", layer, ACTION_BLOCK, 1, [usuario, loop])
            for p in PUERTOS:
                filtro(f"permitir_{p}", layer, ACTION_PERMIT, 10,
                       [usuario, loop, CONDITION(COND_RPORT, MATCH_EQUAL, VALUE(FWP_UINT16, _VAL(uint16=p)))])
            filtro("permitir_reservado", layer, ACTION_PERMIT, 10,
                   [usuario, loop, CONDITION(COND_RPORT, MATCH_RANGE, VALUE(FWP_RANGE, _VAL(ptr=rptr)))])
            # en el rango reservado solo escucha la cuenta: ningún otro programa puede ponerse ahí para que ella lo alcance
            filtro("escucha_bloquear_reservado", escucha, ACTION_BLOCK, 1,
                   [CONDITION(COND_LPORT, MATCH_RANGE, VALUE(FWP_RANGE, _VAL(ptr=rptr)))])
            filtro("escucha_permitir_reservado", escucha, ACTION_PERMIT, 10,
                   [usuario, CONDITION(COND_LPORT, MATCH_RANGE, VALUE(FWP_RANGE, _VAL(ptr=rptr)))])
        _ok(fwp.FwpmTransactionCommit0(h), "TransactionCommit")
        if ESTADO.exists():
            ESTADO.unlink()
    except Exception:
        fwp.FwpmTransactionAbort0(h)
        raise


def comprobar_persistencia(h) -> dict:
    """Lee los filtros instalados y comprueba que estén marcados como PERSISTENTES (sobreviven al reinicio)."""
    out = {}
    for capa in ("v4", "v6"):
        for nombre in NOMBRES_V2 + [f"permitir_{p}" for p in PUERTOS]:
            pf = ctypes.POINTER(FILTER)()
            r = fwp.FwpmFilterGetByKey0(h, ctypes.byref(clave_filtro(capa, nombre)), ctypes.byref(pf))
            out[f"{capa}:{nombre}"] = bool(r == 0 and pf and pf.contents.flags & PERSISTENT)
            if r == 0:
                fwp.FwpmFreeMemory0(ctypes.byref(pf))
    return out


def main():
    orden = sys.argv[1] if len(sys.argv) > 1 else "ver"
    h = abrir()
    try:
        if orden == "instalar":
            instalar(h)
            print(f"Filtros WFP instalados para {CUENTA}: loopback DENEGADO por defecto salvo {', '.join(map(str, PUERTOS))} "
                  f"y su rango propio {RESERVADO[0]}-{RESERVADO[1]}.")
        elif orden == "quitar":
            _ok(fwp.FwpmTransactionBegin0(h, 0), "TransactionBegin")
            quitar(h)
            _ok(fwp.FwpmTransactionCommit0(h), "TransactionCommit")
            print("Filtros WFP de Cauce retirados.")
        else:
            import json as _j
            p = comprobar_persistencia(h)
            print(_j.dumps({"instalados_y_persistentes": all(p.values()), "filtros": p}))
    finally:
        fwp.FwpmEngineClose0(h)


if __name__ == "__main__":
    main()
