# -*- coding: utf-8 -*-
"""One shared, correctly typed Windows DPAPI binding for the application.

ctypes stores argtypes on the function object returned by a loaded DLL.  Defining
separate, local DATA_BLOB classes in multiple modules can therefore cause a
TypeError when one module changes CryptProtectData/CryptUnprotectData.argtypes
and another module passes an instance of its own class.  All DPAPI consumers must
use this module and this single DATA_BLOB type.
"""
from __future__ import print_function

import ctypes
import os
from ctypes import wintypes


class DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


_crypt32 = None
_kernel32 = None


def _configure_signatures(crypt32, kernel32):
    """Apply signatures using this module's canonical DATA_BLOB class."""
    blob_pointer = ctypes.POINTER(DATA_BLOB)
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptProtectData.argtypes = [
        blob_pointer, wintypes.LPCWSTR, blob_pointer,
        wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, blob_pointer,
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        blob_pointer, ctypes.POINTER(wintypes.LPWSTR), blob_pointer,
        wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, blob_pointer,
    ]
    # LocalFree returns a pointer.  The default ctypes c_int return type can
    # truncate it on 64-bit Windows, so keep the pointer-sized signature.
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p


def _apis():
    global _crypt32, _kernel32
    if os.name != "nt":
        raise OSError("Windows DPAPI is available only on Windows.")
    if _crypt32 is None or _kernel32 is None:
        _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _configure_signatures(_crypt32, _kernel32)
    return _crypt32, _kernel32


def _to_blob(value):
    raw = bytes(value)
    # create_string_buffer requires a positive size for an empty byte string.
    buffer = ctypes.create_string_buffer(raw, max(1, len(raw)))
    blob = DATA_BLOB(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    return blob, buffer


def _raise_last_error(operation):
    code = ctypes.get_last_error()
    if code:
        try:
            detail = ctypes.FormatError(code).strip()
        except Exception:
            detail = "Windows error {}".format(code)
        raise OSError(code, "{} failed: {}".format(operation, detail))
    raise OSError("{} failed in Windows DPAPI.".format(operation))


def protect_data(data, description, entropy=None, flags=0x1):
    """Protect bytes for the current Windows user using CryptProtectData."""
    crypt32, kernel32 = _apis()
    source_blob, source_buffer = _to_blob(data)
    entropy_blob = None
    entropy_buffer = None
    if entropy is not None:
        entropy_blob, entropy_buffer = _to_blob(entropy)
    target_blob = DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(source_blob), str(description or ""),
        ctypes.byref(entropy_blob) if entropy_blob is not None else None,
        None, None, int(flags), ctypes.byref(target_blob),
    )
    if not ok:
        _raise_last_error("CryptProtectData")
    try:
        return ctypes.string_at(target_blob.pbData, target_blob.cbData)
    finally:
        if target_blob.pbData:
            kernel32.LocalFree(ctypes.cast(target_blob.pbData, ctypes.c_void_p))
        # Retain input backing buffers through the native call and output copy.
        _ = source_buffer, entropy_buffer


def unprotect_data(data, entropy=None, flags=0x1, return_description=False):
    """Unprotect bytes for the current Windows user using CryptUnprotectData."""
    crypt32, kernel32 = _apis()
    source_blob, source_buffer = _to_blob(data)
    entropy_blob = None
    entropy_buffer = None
    if entropy is not None:
        entropy_blob, entropy_buffer = _to_blob(entropy)
    target_blob = DATA_BLOB()
    description = wintypes.LPWSTR()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(source_blob), ctypes.byref(description),
        ctypes.byref(entropy_blob) if entropy_blob is not None else None,
        None, None, int(flags), ctypes.byref(target_blob),
    )
    if not ok:
        _raise_last_error("CryptUnprotectData")
    try:
        clear = ctypes.string_at(target_blob.pbData, target_blob.cbData)
        if return_description:
            return clear, (description.value or "")
        return clear
    finally:
        if target_blob.pbData:
            kernel32.LocalFree(ctypes.cast(target_blob.pbData, ctypes.c_void_p))
        if description:
            kernel32.LocalFree(ctypes.cast(description, ctypes.c_void_p))
        _ = source_buffer, entropy_buffer
