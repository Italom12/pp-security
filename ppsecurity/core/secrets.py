"""Proteção das senhas dos dispositivos com o DPAPI do Windows.

As senhas ficam cifradas no banco e só podem ser abertas pelo mesmo usuário
do Windows, no mesmo PC. Ao levar o banco para outro PC, as senhas precisam
ser digitadas novamente.
"""
import base64
import binascii
import ctypes
import sys
from ctypes import wintypes


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _to_blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf  # buf precisa continuar vivo enquanto o blob for usado


def _from_blob(blob: _DataBlob) -> bytes:
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(blob.pbData, ctypes.c_void_p))


def protect(text: str) -> str:
    if not text:
        return ""
    if sys.platform != "win32":
        return "plain:" + base64.b64encode(text.encode("utf-8")).decode("ascii")
    blob_in, _buf = _to_blob(text.encode("utf-8"))
    blob_out = _DataBlob()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        raise OSError("Não foi possível proteger a senha (CryptProtectData).")
    return "dpapi:" + base64.b64encode(_from_blob(blob_out)).decode("ascii")


def unprotect(value: str) -> str:
    if not value:
        return ""
    scheme, _, payload = value.partition(":")
    try:
        raw = base64.b64decode(payload)
    except (ValueError, binascii.Error):
        return ""
    if scheme == "plain":
        return raw.decode("utf-8")
    if scheme != "dpapi" or sys.platform != "win32":
        return ""
    blob_in, _buf = _to_blob(raw)
    blob_out = _DataBlob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        return ""  # banco veio de outro PC/usuário: senha precisa ser redigitada
    return _from_blob(blob_out).decode("utf-8")
