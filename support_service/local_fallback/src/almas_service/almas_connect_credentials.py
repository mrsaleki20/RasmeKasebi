# -*- coding: utf-8 -*-
"""Secure local credential storage for the ALMAS Connect company workstation.

The Bale support-bot token is encrypted with Windows DPAPI in the current-user
scope. It is deliberately NOT embedded, obfuscated, or hard-coded in a client
EXE and is never written to disk in plaintext.

This component is intended to run only on the company's support workstation.
It is not a customer-side token provider and it does not start a bot by itself.
"""
from __future__ import annotations

import base64
import binascii
import ctypes
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional

CONFIG_FILENAME = "credentials.json"
CONFIG_SCHEMA_VERSION = 1
_DPAPI_DESCRIPTION = "ALMAS Connect support bot credential"
_DPAPI_UI_FORBIDDEN = 0x1


class CredentialStoreError(RuntimeError):
    """Safe, user-displayable credential-store error (never includes secrets)."""


def normalize_bale_bot_token(value: str) -> str:
    """Normalize common clipboard artifacts and validate the Bale token shape."""
    token = str(value or "")
    token = token.replace("\ufeff", "").replace("\u200b", "")
    token = token.replace("\u200c", "").replace("\u200d", "")
    token = token.strip().strip("\"'`“”‘’")

    # Accept a full Bot API URL only when it is the official Bale API host.
    match = re.match(
        r"(?i)^https://tapi\.bale\.ai/bot([^/?#\s]+)(?:/[^?#]*)?(?:[?#].*)?$",
        token,
    )
    if match:
        token = match.group(1)

    token = re.sub(r"\s+", "", token)
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError(
            "قالب توکن معتبر نیست؛ فقط خود توکن ربات بله را وارد کنید."
        )
    if len(token) > 512:
        raise ValueError("طول توکن ربات معتبر نیست.")
    return token


def _dpapi_transform(data: bytes, protect: bool) -> bytes:
    """Encrypt/decrypt bytes with Windows DPAPI (current Windows user scope)."""
    if os.name != "nt":
        raise CredentialStoreError(
            "ذخیره امن توکن فقط روی ویندوز و با DPAPI انجام می‌شود."
        )

    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    raw = bytes(data)
    if not raw:
        raise CredentialStoreError("دادهٔ ورودی برای رمزنگاری خالی است.")

    source_buffer = ctypes.create_string_buffer(raw, len(raw))
    source = DATA_BLOB(
        len(raw), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte))
    )
    target = DATA_BLOB()

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    if protect:
        crypt32.CryptProtectData.restype = wintypes.BOOL
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(DATA_BLOB),
            wintypes.LPCWSTR,
            ctypes.POINTER(DATA_BLOB),
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(DATA_BLOB),
        ]
        ok = crypt32.CryptProtectData(
            ctypes.byref(source),
            _DPAPI_DESCRIPTION,
            None,
            None,
            None,
            _DPAPI_UI_FORBIDDEN,
            ctypes.byref(target),
        )
    else:
        description = wintypes.LPWSTR()
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(DATA_BLOB),
            ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(DATA_BLOB),
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(DATA_BLOB),
        ]
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(source),
            ctypes.byref(description),
            None,
            None,
            None,
            _DPAPI_UI_FORBIDDEN,
            ctypes.byref(target),
        )
        if description:
            kernel32.LocalFree(ctypes.cast(description, ctypes.c_void_p))

    if not ok:
        # Do not expose raw Win32 errors or any input bytes in diagnostics.
        raise CredentialStoreError(
            "ویندوز نتوانست اطلاعات محرمانهٔ ALMAS Connect را باز یا رمزنگاری کند."
        )

    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        if target.pbData:
            kernel32.LocalFree(ctypes.cast(target.pbData, ctypes.c_void_p))


def default_credentials_directory() -> Path:
    """Return the per-user ALMAS Connect data directory on Windows."""
    if os.name != "nt":
        raise CredentialStoreError(
            "مسیر امن ALMAS Connect برای ویندوز تعریف شده است."
        )
    root = os.environ.get("LOCALAPPDATA")
    if not root:
        root = str(Path.home() / "AppData" / "Local")
    return Path(root) / "ALMAS" / "ALMASConnect"


class AlmasConnectCredentialStore:
    """Stores the ALMAS support bot token as DPAPI ciphertext only."""

    def __init__(self, directory: Optional[os.PathLike] = None):
        self.directory = Path(directory) if directory is not None else default_credentials_directory()
        self.path = self.directory / CONFIG_FILENAME

    def _read_payload(self) -> Dict[str, object]:
        if not self.path.exists():
            return {}
        try:
            raw = self.path.read_text(encoding="utf-8")
            payload = json.loads(raw)
        except (OSError, UnicodeError, ValueError):
            raise CredentialStoreError(
                "فایل تنظیمات امن ALMAS Connect خوانده نشد؛ از بازنویسی خودکار آن جلوگیری شد."
            )
        if not isinstance(payload, dict) or payload.get("schema_version") != CONFIG_SCHEMA_VERSION:
            raise CredentialStoreError(
                "ساختار فایل تنظیمات ALMAS Connect پشتیبانی نمی‌شود."
            )
        return payload

    def save_bale_bot_token(self, token: str, bot_username: str = "") -> str:
        """Validate token syntax, protect it with DPAPI, and atomically save it.

        The caller should validate the token with Bale getMe before calling this
        method. Returns only a masked suffix hint, never the token itself.
        """
        normalized = normalize_bale_bot_token(token)
        protected = _dpapi_transform(normalized.encode("ascii"), protect=True)
        payload = {
            "schema_version": CONFIG_SCHEMA_VERSION,
            "provider": "bale",
            "bot_username": str(bot_username or "").strip().lstrip("@")[:64],
            "bot_token_dpapi": base64.b64encode(protected).decode("ascii"),
            "token_hint": "••••" + normalized[-4:],
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        self._atomic_write(payload)
        return str(payload["token_hint"])

    def load_bale_bot_token(self) -> str:
        """Decrypt and return the token to the local ALMAS Connect runtime."""
        payload = self._read_payload()
        encoded = payload.get("bot_token_dpapi")
        if not isinstance(encoded, str) or not encoded:
            raise CredentialStoreError("توکن ربات پشتیبانی در ALMAS Connect ثبت نشده است.")
        try:
            encrypted = base64.b64decode(encoded.encode("ascii"), validate=True)
            clear = _dpapi_transform(encrypted, protect=False)
            token = clear.decode("ascii")
            return normalize_bale_bot_token(token)
        except (ValueError, UnicodeError, binascii.Error, CredentialStoreError):
            raise CredentialStoreError(
                "توکن ذخیره‌شده قابل بازیابی نیست؛ آن را دوباره از طریق تنظیمات ALMAS Connect ثبت کنید."
            )

    def token_hint(self) -> str:
        payload = self._read_payload()
        return str(payload.get("token_hint") or "")

    def is_configured(self) -> bool:
        try:
            payload = self._read_payload()
            return bool(payload.get("bot_token_dpapi"))
        except CredentialStoreError:
            return False

    def clear_bale_bot_token(self) -> None:
        """Remove the saved token without logging or returning it."""
        payload = self._read_payload()
        if not payload:
            return
        payload.pop("bot_token_dpapi", None)
        payload.pop("token_hint", None)
        payload["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if payload.get("bot_username"):
            self._atomic_write(payload)
        else:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass

    def _atomic_write(self, payload: Dict[str, object]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".credentials-", suffix=".tmp", dir=str(self.directory))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, sort_keys=True, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(temp_name, 0o600)
            except OSError:
                pass
            os.replace(temp_name, str(self.path))
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
