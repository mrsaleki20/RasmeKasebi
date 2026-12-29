# -*- coding: utf-8 -*-
"""Windows-native biometric helpers for Rasme Kasebi.

No fingerprint/face image or biometric template is read or stored by this module.
Fingerprint verification is delegated to Windows Biometric Framework (WBF).
Windows Hello verification is delegated to the Windows WebAuthn platform
 authenticator and checked with the registered public key.
"""
import base64
import ctypes
import hashlib
import json
import os
import platform
import secrets
import struct
from functools import lru_cache

RP_ID = "rasmekasebi.almas.local"
RP_NAME = "رسم کاسبی - گروه تجاری الماس"
WINBIO_TYPE_FINGERPRINT = 0x00000008
WINBIO_POOL_SYSTEM = 1
WINBIO_ID_TYPE_SID = 3
WINBIO_SUBTYPE_ANY = 0xFF
WINBIO_FACTOR_FINGERPRINT = 0x00000008
WINBIO_FLAG_DEFAULT = 0x00000000
WINBIO_E_UNKNOWN_ID = 0x80098003
WINBIO_E_ENROLLMENT_IN_PROGRESS = 0x80098007
WEBAUTHN_ATTACHMENT_PLATFORM = 1
WEBAUTHN_USER_VERIFICATION_REQUIRED = 1
WEBAUTHN_ATTESTATION_NONE = 1


class BiometricUnavailable(RuntimeError):
    """The Windows version, API, or enrolled authenticator is unavailable."""


class BiometricVerificationFailed(RuntimeError):
    """The local Windows biometric prompt was cancelled or not verified."""


class BiometricEnrollmentError(RuntimeError):
    """Windows could not create or validate the local credential."""


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value):
    raw = value.encode("ascii") if isinstance(value, str) else bytes(value)
    return base64.urlsafe_b64decode(raw + b"=" * ((4 - len(raw) % 4) % 4))


def current_windows_context():
    """Return current Windows SID and a one-way device binding; never raw IDs."""
    if os.name != "nt":
        raise BiometricUnavailable("ورود بیومتریک فقط در ویندوز قابل استفاده است.")
    sid_text, sid_bytes = _current_windows_sid()
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Cryptography") as key:
            machine_guid, _kind = winreg.QueryValueEx(key, "MachineGuid")
    except Exception as exc:
        raise BiometricUnavailable("شناسه امن این رایانه از ویندوز خوانده نشد.") from exc
    machine_guid = str(machine_guid).strip().lower()
    if not machine_guid or len(machine_guid) > 128:
        raise BiometricUnavailable("شناسه امن این رایانه معتبر نیست.")
    device_fingerprint = hashlib.sha256(
        (machine_guid + "|" + sid_text).encode("utf-8")
    ).hexdigest()
    return {
        "windows_sid": sid_text,
        "windows_sid_bytes": sid_bytes,
        "device_fingerprint": device_fingerprint,
        "device_id": platform.node()[:120],
    }


def _current_windows_sid():
    """Read the current process token SID using Win32; no pywin32 dependency."""
    if os.name != "nt":
        raise BiometricUnavailable("Windows identity is unavailable on this platform.")
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    TOKEN_QUERY = 0x0008
    TOKEN_USER = 1
    HANDLE = ctypes.c_void_p
    DWORD = ctypes.c_ulong
    kernel32.GetCurrentProcess.restype = HANDLE
    kernel32.CloseHandle.argtypes = [HANDLE]
    advapi32.OpenProcessToken.argtypes = [HANDLE, DWORD, ctypes.POINTER(HANDLE)]
    advapi32.OpenProcessToken.restype = ctypes.c_int
    advapi32.GetTokenInformation.argtypes = [HANDLE, DWORD, ctypes.c_void_p, DWORD,
                                             ctypes.POINTER(DWORD)]
    advapi32.GetTokenInformation.restype = ctypes.c_int
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    advapi32.ConvertSidToStringSidW.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    token = HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY,
                                     ctypes.byref(token)):
        raise BiometricUnavailable("شناسه کاربر ویندوز دریافت نشد.")
    try:
        needed = ctypes.c_ulong(0)
        advapi32.GetTokenInformation(token, TOKEN_USER, None, 0, ctypes.byref(needed))
        if not needed.value or needed.value > 1024 * 1024:
            raise BiometricUnavailable("اطلاعات حساب ویندوز معتبر نیست.")
        buffer = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(token, TOKEN_USER, buffer,
                                            needed.value, ctypes.byref(needed)):
            raise BiometricUnavailable("اطلاعات حساب ویندوز خوانده نشد.")
        class TOKEN_USER_STRUCT(ctypes.Structure):
            _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", ctypes.c_ulong)]
        token_user = ctypes.cast(buffer, ctypes.POINTER(TOKEN_USER_STRUCT)).contents
        if not token_user.Sid:
            raise BiometricUnavailable("شناسه حساب ویندوز خالی است.")
        advapi32.GetLengthSid.argtypes = [ctypes.c_void_p]
        advapi32.GetLengthSid.restype = ctypes.c_ulong
        sid_length = advapi32.GetLengthSid(token_user.Sid)
        if not sid_length or sid_length > 68:
            raise BiometricUnavailable("شناسه حساب ویندوز خارج از محدوده مجاز است.")
        sid_bytes = ctypes.string_at(token_user.Sid, sid_length)
        sid_string = ctypes.c_wchar_p()
        if not advapi32.ConvertSidToStringSidW(token_user.Sid, ctypes.byref(sid_string)):
            raise BiometricUnavailable("شناسه حساب ویندوز به قالب امن تبدیل نشد.")
        try:
            return str(sid_string.value), sid_bytes
        finally:
            kernel32.LocalFree(ctypes.cast(sid_string, ctypes.c_void_p))
    finally:
        kernel32.CloseHandle(token)


class _WINBIO_ACCOUNT_SID(ctypes.Structure):
    _fields_ = [("Size", ctypes.c_ulong), ("Data", ctypes.c_ubyte * 68)]


class _WINBIO_IDENTITY_VALUE(ctypes.Union):
    _fields_ = [("Null", ctypes.c_ulong), ("AccountSid", _WINBIO_ACCOUNT_SID)]


class _WINBIO_IDENTITY(ctypes.Structure):
    _fields_ = [("Type", ctypes.c_ulong), ("Value", _WINBIO_IDENTITY_VALUE)]


class _WINBIO_VERSION(ctypes.Structure):
    _fields_ = [("MajorVersion", ctypes.c_uint32), ("MinorVersion", ctypes.c_uint32)]


class _WINBIO_UNIT_SCHEMA(ctypes.Structure):
    """WINBIO_UNIT_SCHEMA with fixed-width WCHAR storage for cross-OS tests."""
    _fields_ = [
        ("UnitId", ctypes.c_uint32),
        ("PoolType", ctypes.c_uint32),
        ("BiometricFactor", ctypes.c_uint32),
        ("SensorSubType", ctypes.c_uint32),
        ("Capabilities", ctypes.c_uint32),
        ("DeviceInstanceId", ctypes.c_uint16 * 256),
        ("Description", ctypes.c_uint16 * 256),
        ("Manufacturer", ctypes.c_uint16 * 256),
        ("Model", ctypes.c_uint16 * 256),
        ("SerialNumber", ctypes.c_uint16 * 256),
        ("FirmwareVersion", _WINBIO_VERSION),
    ]


def _winbio_identity(sid_bytes):
    sid_bytes = bytes(sid_bytes)
    if not sid_bytes or len(sid_bytes) > 68:
        raise BiometricUnavailable("شناسه حساب ویندوز برای اثر انگشت معتبر نیست.")
    identity = _WINBIO_IDENTITY()
    identity.Type = WINBIO_ID_TYPE_SID
    identity.Value.AccountSid.Size = len(sid_bytes)
    ctypes.memmove(identity.Value.AccountSid.Data, sid_bytes, len(sid_bytes))
    return identity


def _winbio_dll():
    if os.name != "nt":
        raise BiometricUnavailable("چارچوب اثر انگشت ویندوز در این سیستم موجود نیست.")
    try:
        dll = ctypes.WinDLL("winbio.dll", use_last_error=True)
    except Exception as exc:
        raise BiometricUnavailable("چارچوب اثر انگشت ویندوز نصب یا فعال نیست.") from exc
    return dll


def _open_wbf_system_session(dll):
    """Open the shared WBF sensor pool using Windows 7-compatible flags."""
    session = ctypes.c_uint32(0)
    open_session = dll.WinBioOpenSession
    open_session.argtypes = [ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
                             ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
                             ctypes.POINTER(ctypes.c_uint32)]
    open_session.restype = ctypes.c_long
    # Microsoft’s WinBioEnumEnrollments sample uses NULL for DatabaseId in the
    # system pool. WINBIO_FLAG_DEFAULT is mandatory for WINBIO_POOL_SYSTEM.
    hr = open_session(WINBIO_TYPE_FINGERPRINT, WINBIO_POOL_SYSTEM,
                      WINBIO_FLAG_DEFAULT, None, 0, None, ctypes.byref(session))
    if hr != 0 or not session.value:
        raise BiometricUnavailable(
            "نشست اثر انگشت ویندوز باز نشد (کد {0}).".format(hr & 0xFFFFFFFF)
        )
    return session


def _enum_fingerprint_units(dll):
    """Return WBF fingerprint units; caller must free the returned array."""
    units = ctypes.POINTER(_WINBIO_UNIT_SCHEMA)()
    count = ctypes.c_size_t(0)
    enum_units = dll.WinBioEnumBiometricUnits
    enum_units.argtypes = [ctypes.c_ulong,
                           ctypes.POINTER(ctypes.POINTER(_WINBIO_UNIT_SCHEMA)),
                           ctypes.POINTER(ctypes.c_size_t)]
    enum_units.restype = ctypes.c_long
    hr = enum_units(WINBIO_TYPE_FINGERPRINT, ctypes.byref(units), ctypes.byref(count))
    if hr != 0:
        raise BiometricUnavailable(
            "فهرست حسگرهای اثر انگشت ویندوز خوانده نشد (کد {0}).".format(hr & 0xFFFFFFFF)
        )
    if count.value > 64:
        if units:
            dll.WinBioFree.argtypes = [ctypes.c_void_p]
            dll.WinBioFree.restype = ctypes.c_long
            dll.WinBioFree(ctypes.cast(units, ctypes.c_void_p))
        raise BiometricUnavailable("تعداد حسگرهای اثر انگشت خارج از محدوده مجاز است.")
    return units, int(count.value)


def fingerprint_is_enrolled(sid_bytes=None):
    """Check enrollment using APIs supported by Windows 7 desktop apps.

    WinBioGetEnrolledFactors is Windows 10-only, so this function deliberately
    enumerates WBF units and asks WinBioEnumEnrollments for the current SID.
    No sample, template, or fingerprint image is retrieved.
    """
    context = current_windows_context()
    identity = _winbio_identity(sid_bytes or context["windows_sid_bytes"])
    dll = _winbio_dll()
    units = None
    session = None
    enrolled = False
    try:
        units, unit_count = _enum_fingerprint_units(dll)
        if not unit_count:
            return False
        session = _open_wbf_system_session(dll)
        enum_enrollments = dll.WinBioEnumEnrollments
        enum_enrollments.argtypes = [ctypes.c_uint32, ctypes.c_ulong,
                                     ctypes.POINTER(_WINBIO_IDENTITY),
                                     ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)),
                                     ctypes.POINTER(ctypes.c_size_t)]
        enum_enrollments.restype = ctypes.c_long
        free_memory = dll.WinBioFree
        free_memory.argtypes = [ctypes.c_void_p]
        free_memory.restype = ctypes.c_long
        for index in range(unit_count):
            unit_id = int(units[index].UnitId)
            if not unit_id:
                continue
            subfactors = ctypes.POINTER(ctypes.c_ubyte)()
            subfactor_count = ctypes.c_size_t(0)
            hr = enum_enrollments(session, unit_id, ctypes.byref(identity),
                                  ctypes.byref(subfactors), ctypes.byref(subfactor_count))
            try:
                if hr == 0 and subfactor_count.value:
                    enrolled = True
                    break
                if (hr & 0xFFFFFFFF) in (WINBIO_E_UNKNOWN_ID,
                                         WINBIO_E_ENROLLMENT_IN_PROGRESS):
                    continue
                if hr != 0:
                    raise BiometricUnavailable(
                        "ثبت اثر انگشت این حساب بررسی نشد (کد {0}).".format(hr & 0xFFFFFFFF)
                    )
            finally:
                if subfactors:
                    free_memory(ctypes.cast(subfactors, ctypes.c_void_p))
        return enrolled
    finally:
        if session is not None and session.value:
            try:
                close_session = dll.WinBioCloseSession
                close_session.argtypes = [ctypes.c_uint32]
                close_session.restype = ctypes.c_long
                close_session(session)
            except Exception:
                pass
        if units:
            try:
                free_units = dll.WinBioFree
                free_units.argtypes = [ctypes.c_void_p]
                free_units.restype = ctypes.c_long
                free_units(ctypes.cast(units, ctypes.c_void_p))
            except Exception:
                pass


def verify_fingerprint(hwnd=None):
    """Ask WBF to verify the current Windows user's enrolled fingerprint."""
    context = current_windows_context()
    if not fingerprint_is_enrolled(context["windows_sid_bytes"]):
        raise BiometricUnavailable("برای حساب فعلی ویندوز هنوز اثر انگشتی ثبت نشده است.")
    identity = _winbio_identity(context["windows_sid_bytes"])
    dll = _winbio_dll()
    session = _open_wbf_system_session(dll)
    try:
        unit = ctypes.c_ulong(0)
        matched = ctypes.c_ubyte(0)
        reject_detail = ctypes.c_ulong(0)
        verify = dll.WinBioVerify
        verify.argtypes = [ctypes.c_uint32, ctypes.POINTER(_WINBIO_IDENTITY),
                           ctypes.c_ubyte, ctypes.POINTER(ctypes.c_ulong),
                           ctypes.POINTER(ctypes.c_ubyte), ctypes.POINTER(ctypes.c_ulong)]
        verify.restype = ctypes.c_long
        hr = verify(session, ctypes.byref(identity), WINBIO_SUBTYPE_ANY,
                    ctypes.byref(unit), ctypes.byref(matched), ctypes.byref(reject_detail))
        if hr != 0 or not matched.value:
            raise BiometricVerificationFailed("اثر انگشت تأیید نشد. دوباره تلاش کنید یا با رمز عبور وارد شوید.")
        return True
    finally:
        try:
            dll.WinBioCloseSession.argtypes = [ctypes.c_uint32]
            dll.WinBioCloseSession.restype = ctypes.c_long
            dll.WinBioCloseSession(session)
        except Exception:
            pass


# --- Small strict CBOR decoder for the ES256 COSE key emitted by WebAuthn. ---
def _cbor_length(data, offset, additional):
    if additional < 24:
        return additional, offset
    sizes = {24: 1, 25: 2, 26: 4, 27: 8}
    size = sizes.get(additional)
    if size is None or offset + size > len(data):
        raise ValueError("Invalid CBOR length")
    return int.from_bytes(data[offset:offset + size], "big"), offset + size


def _decode_cbor_item(data, offset=0):
    if offset >= len(data):
        raise ValueError("Truncated CBOR")
    initial = data[offset]
    offset += 1
    major, additional = initial >> 5, initial & 31
    if major == 7:
        if additional == 20:
            return False, offset
        if additional == 21:
            return True, offset
        if additional == 22:
            return None, offset
        raise ValueError("Unsupported CBOR simple value")
    length, offset = _cbor_length(data, offset, additional)
    if major == 0:
        return length, offset
    if major == 1:
        return -1 - length, offset
    if major in (2, 3):
        end = offset + length
        if end > len(data):
            raise ValueError("Truncated CBOR string")
        raw = data[offset:end]
        return (raw if major == 2 else raw.decode("utf-8")), end
    if major == 4:
        items = []
        for _ in range(length):
            item, offset = _decode_cbor_item(data, offset)
            items.append(item)
        return items, offset
    if major == 5:
        result = {}
        for _ in range(length):
            key, offset = _decode_cbor_item(data, offset)
            value, offset = _decode_cbor_item(data, offset)
            result[key] = value
        return result, offset
    raise ValueError("Unsupported CBOR major type")


def _extract_es256_cose_key(authenticator_data):
    data = bytes(authenticator_data)
    if len(data) < 55:
        raise BiometricEnrollmentError("دادهٔ ثبت Windows Hello ناقص است.")
    flags = data[32]
    if not (flags & 0x01 and flags & 0x04 and flags & 0x40):
        raise BiometricEnrollmentError("Windows Hello تأیید کاربر یا دادهٔ کلید معتبر ارائه نکرد.")
    credential_length = struct.unpack(">H", data[53:55])[0]
    credential_start = 55
    cose_start = credential_start + credential_length
    if credential_length <= 0 or cose_start >= len(data):
        raise BiometricEnrollmentError("شناسه اعتبارنامه Windows Hello معتبر نیست.")
    cose, _end = _decode_cbor_item(data, cose_start)
    if not isinstance(cose, dict) or cose.get(1) != 2 or cose.get(3) != -7 or cose.get(-1) != 1:
        raise BiometricEnrollmentError("کلید Windows Hello باید از نوع ES256 روی منحنی P-256 باشد.")
    x, y = cose.get(-2), cose.get(-3)
    if not isinstance(x, bytes) or not isinstance(y, bytes) or len(x) != 32 or len(y) != 32:
        raise BiometricEnrollmentError("کلید عمومی Windows Hello معتبر نیست.")
    cred_id = data[credential_start:cose_start]
    return cred_id, x + y, struct.unpack(">I", data[33:37])[0]


def _der_ecdsa_signature_to_rs(signature):
    sig = bytes(signature)
    if len(sig) < 8 or sig[0] != 0x30:
        raise ValueError("Invalid ECDSA DER sequence")
    pos = 2
    if sig[1] & 0x80:
        n = sig[1] & 0x7F
        if n == 0 or n > 2:
            raise ValueError("Invalid DER sequence length")
        sequence_length = int.from_bytes(sig[pos:pos + n], "big")
        pos += n
    else:
        sequence_length = sig[1]
    if pos + sequence_length != len(sig) or sig[pos] != 0x02:
        raise ValueError("Invalid ECDSA DER r")
    rlen = sig[pos + 1]
    rraw = sig[pos + 2:pos + 2 + rlen]
    pos += 2 + rlen
    if pos + 2 > len(sig) or sig[pos] != 0x02:
        raise ValueError("Invalid ECDSA DER s")
    slen = sig[pos + 1]
    sraw = sig[pos + 2:pos + 2 + slen]
    if pos + 2 + slen != len(sig):
        raise ValueError("Invalid ECDSA DER trailing bytes")
    rraw = rraw.lstrip(b"\x00")
    sraw = sraw.lstrip(b"\x00")
    if len(rraw) > 32 or len(sraw) > 32 or not rraw or not sraw:
        raise ValueError("Invalid ECDSA integer size")
    return int.from_bytes(rraw, "big"), int.from_bytes(sraw, "big")


# secp256r1 / NIST P-256 constants, for self-contained ES256 verification.
_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_A = _P - 3
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_G = (
    0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
    0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5,
)


def _point_add(left, right):
    if left is None:
        return right
    if right is None:
        return left
    x1, y1 = left
    x2, y2 = right
    if x1 == x2 and (y1 + y2) % _P == 0:
        return None
    if left == right:
        if y1 % _P == 0:
            return None
        slope = ((3 * x1 * x1 + _A) * pow(2 * y1, -1, _P)) % _P
    else:
        slope = ((y2 - y1) * pow((x2 - x1) % _P, -1, _P)) % _P
    x3 = (slope * slope - x1 - x2) % _P
    y3 = (slope * (x1 - x3) - y1) % _P
    return x3, y3


def _point_multiply(scalar, point):
    result = None
    addend = point
    while scalar:
        if scalar & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        scalar >>= 1
    return result


def verify_es256(public_key_xy, message, der_signature):
    """Verify ECDSA P-256/SHA-256 (the only allowed WebAuthn algorithm here)."""
    public_key_xy = bytes(public_key_xy)
    if len(public_key_xy) != 64:
        return False
    x = int.from_bytes(public_key_xy[:32], "big")
    y = int.from_bytes(public_key_xy[32:], "big")
    if x >= _P or y >= _P or (y * y - (x * x * x + _A * x + 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B)) % _P:
        return False
    try:
        r, s = _der_ecdsa_signature_to_rs(der_signature)
    except ValueError:
        return False
    if not (1 <= r < _N and 1 <= s < _N):
        return False
    digest = hashlib.sha256(bytes(message)).digest()
    z = int.from_bytes(digest, "big")
    w = pow(s, -1, _N)
    u1, u2 = (z * w) % _N, (r * w) % _N
    point = _point_add(_point_multiply(u1, _G), _point_multiply(u2, (x, y)))
    return point is not None and (point[0] % _N) == r


# ctypes declarations use API structure version 1 for broad Windows 10 1903+
# compatibility. The native API owns the biometric UI and private key.
class _WEBAUTHN_RP_ENTITY_INFORMATION(ctypes.Structure):
    _fields_ = [("dwVersion", ctypes.c_ulong), ("pwszId", ctypes.c_wchar_p),
                ("pwszName", ctypes.c_wchar_p), ("pwszIcon", ctypes.c_wchar_p)]


class _WEBAUTHN_USER_ENTITY_INFORMATION(ctypes.Structure):
    _fields_ = [("dwVersion", ctypes.c_ulong), ("cbId", ctypes.c_ulong),
                ("pbId", ctypes.POINTER(ctypes.c_ubyte)), ("pwszName", ctypes.c_wchar_p),
                ("pwszIcon", ctypes.c_wchar_p), ("pwszDisplayName", ctypes.c_wchar_p)]


class _WEBAUTHN_CLIENT_DATA(ctypes.Structure):
    _fields_ = [("dwVersion", ctypes.c_ulong), ("cbClientDataJSON", ctypes.c_ulong),
                ("pbClientDataJSON", ctypes.POINTER(ctypes.c_ubyte)),
                ("pwszHashAlgId", ctypes.c_wchar_p)]


class _WEBAUTHN_COSE_CREDENTIAL_PARAMETER(ctypes.Structure):
    _fields_ = [("dwVersion", ctypes.c_ulong), ("pwszCredentialType", ctypes.c_wchar_p),
                ("lAlg", ctypes.c_long)]


class _WEBAUTHN_COSE_CREDENTIAL_PARAMETERS(ctypes.Structure):
    _fields_ = [("cCredentialParameters", ctypes.c_ulong),
                ("pCredentialParameters", ctypes.POINTER(_WEBAUTHN_COSE_CREDENTIAL_PARAMETER))]


class _WEBAUTHN_CREDENTIAL(ctypes.Structure):
    _fields_ = [("dwVersion", ctypes.c_ulong), ("cbId", ctypes.c_ulong),
                ("pbId", ctypes.POINTER(ctypes.c_ubyte)), ("pwszCredentialType", ctypes.c_wchar_p)]


class _WEBAUTHN_CREDENTIALS(ctypes.Structure):
    _fields_ = [("cCredentials", ctypes.c_ulong),
                ("pCredentials", ctypes.POINTER(_WEBAUTHN_CREDENTIAL))]


class _WEBAUTHN_EXTENSION(ctypes.Structure):
    _fields_ = [("pwszExtensionIdentifier", ctypes.c_wchar_p), ("cbExtension", ctypes.c_ulong),
                ("pvExtension", ctypes.c_void_p)]


class _WEBAUTHN_EXTENSIONS(ctypes.Structure):
    _fields_ = [("cExtensions", ctypes.c_ulong),
                ("pExtensions", ctypes.POINTER(_WEBAUTHN_EXTENSION))]


class _WEBAUTHN_MAKE_OPTIONS_V1(ctypes.Structure):
    _fields_ = [("dwVersion", ctypes.c_ulong), ("dwTimeoutMilliseconds", ctypes.c_ulong),
                ("CredentialList", _WEBAUTHN_CREDENTIALS), ("Extensions", _WEBAUTHN_EXTENSIONS),
                ("dwAuthenticatorAttachment", ctypes.c_ulong), ("bRequireResidentKey", ctypes.c_int),
                ("dwUserVerificationRequirement", ctypes.c_ulong),
                ("dwAttestationConveyancePreference", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong)]


class _WEBAUTHN_GET_OPTIONS_V1(ctypes.Structure):
    _fields_ = [("dwVersion", ctypes.c_ulong), ("dwTimeoutMilliseconds", ctypes.c_ulong),
                ("CredentialList", _WEBAUTHN_CREDENTIALS), ("Extensions", _WEBAUTHN_EXTENSIONS),
                ("dwAuthenticatorAttachment", ctypes.c_ulong),
                ("dwUserVerificationRequirement", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong)]


class _WEBAUTHN_CREDENTIAL_ATTESTATION_V1(ctypes.Structure):
    _fields_ = [("dwVersion", ctypes.c_ulong), ("pwszFormatType", ctypes.c_wchar_p),
                ("cbAuthenticatorData", ctypes.c_ulong), ("pbAuthenticatorData", ctypes.POINTER(ctypes.c_ubyte)),
                ("cbAttestation", ctypes.c_ulong), ("pbAttestation", ctypes.POINTER(ctypes.c_ubyte)),
                ("dwAttestationDecodeType", ctypes.c_ulong), ("pvAttestationDecode", ctypes.c_void_p),
                ("cbAttestationObject", ctypes.c_ulong), ("pbAttestationObject", ctypes.POINTER(ctypes.c_ubyte)),
                ("cbCredentialId", ctypes.c_ulong), ("pbCredentialId", ctypes.POINTER(ctypes.c_ubyte))]


class _WEBAUTHN_ASSERTION_V1(ctypes.Structure):
    _fields_ = [("dwVersion", ctypes.c_ulong), ("cbAuthenticatorData", ctypes.c_ulong),
                ("pbAuthenticatorData", ctypes.POINTER(ctypes.c_ubyte)),
                ("cbSignature", ctypes.c_ulong), ("pbSignature", ctypes.POINTER(ctypes.c_ubyte)),
                ("Credential", _WEBAUTHN_CREDENTIAL), ("cbUserId", ctypes.c_ulong),
                ("pbUserId", ctypes.POINTER(ctypes.c_ubyte))]


def _pointer_bytes(pointer, size):
    if not pointer or not size or size > 1024 * 1024:
        raise ValueError("Invalid native buffer")
    return ctypes.string_at(pointer, size)


def _webauthn_api():
    if os.name != "nt":
        raise BiometricUnavailable("Windows Hello فقط در ویندوز ۱۰ نسخهٔ ۱۹۰۳ به بعد و ویندوز ۱۱ قابل استفاده است.")
    try:
        dll = ctypes.WinDLL("webauthn.dll", use_last_error=True)
    except Exception as exc:
        raise BiometricUnavailable("API رسمی Windows Hello در این نسخه ویندوز موجود نیست.") from exc
    dll.WebAuthNGetApiVersionNumber.restype = ctypes.c_ulong
    version = int(dll.WebAuthNGetApiVersionNumber())
    if version < 1:
        raise BiometricUnavailable("نسخهٔ API Windows Hello پشتیبانی نمی‌شود.")
    available = ctypes.c_int(0)
    fn = dll.WebAuthNIsUserVerifyingPlatformAuthenticatorAvailable
    fn.argtypes = [ctypes.POINTER(ctypes.c_int)]
    fn.restype = ctypes.c_long
    hr = fn(ctypes.byref(available))
    if hr != 0 or not available.value:
        raise BiometricUnavailable("Windows Hello یا احراز هویت امن دستگاه در ویندوز فعال نیست.")
    return dll


def _client_data_json(kind, challenge):
    value = {
        "type": kind,
        "challenge": _b64url(challenge),
        "origin": "https://" + RP_ID,
        "crossOrigin": False,
    }
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def create_windows_hello_credential(user_id, username, display_name, hwnd=None):
    """Register a platform credential with mandatory Windows Hello user verification."""
    dll = _webauthn_api()
    challenge = secrets.token_bytes(32)
    client_json = _client_data_json("webauthn.create", challenge)
    client_buffer = ctypes.create_string_buffer(client_json)
    client = _WEBAUTHN_CLIENT_DATA(1, len(client_json),
        ctypes.cast(client_buffer, ctypes.POINTER(ctypes.c_ubyte)), "SHA-256")
    rp_id = RP_ID
    rp_name = RP_NAME
    rp = _WEBAUTHN_RP_ENTITY_INFORMATION(1, rp_id, rp_name, None)
    user_id_bytes = hashlib.sha256(("rasmekasebi-user:" + str(user_id)).encode("utf-8")).digest()
    user_buffer = ctypes.create_string_buffer(user_id_bytes)
    user = _WEBAUTHN_USER_ENTITY_INFORMATION(
        1, len(user_id_bytes), ctypes.cast(user_buffer, ctypes.POINTER(ctypes.c_ubyte)),
        str(username)[:128], None, str(display_name)[:128],
    )
    param = _WEBAUTHN_COSE_CREDENTIAL_PARAMETER(1, "public-key", -7)
    params = _WEBAUTHN_COSE_CREDENTIAL_PARAMETERS(1, ctypes.pointer(param))
    credentials = _WEBAUTHN_CREDENTIALS(0, None)
    extensions = _WEBAUTHN_EXTENSIONS(0, None)
    options = _WEBAUTHN_MAKE_OPTIONS_V1(
        1, 60000, credentials, extensions, WEBAUTHN_ATTACHMENT_PLATFORM,
        0, WEBAUTHN_USER_VERIFICATION_REQUIRED, WEBAUTHN_ATTESTATION_NONE, 0,
    )
    result = ctypes.POINTER(_WEBAUTHN_CREDENTIAL_ATTESTATION_V1)()
    fn = dll.WebAuthNAuthenticatorMakeCredential
    fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WEBAUTHN_RP_ENTITY_INFORMATION),
                   ctypes.POINTER(_WEBAUTHN_USER_ENTITY_INFORMATION),
                   ctypes.POINTER(_WEBAUTHN_COSE_CREDENTIAL_PARAMETERS),
                   ctypes.POINTER(_WEBAUTHN_CLIENT_DATA), ctypes.POINTER(_WEBAUTHN_MAKE_OPTIONS_V1),
                   ctypes.POINTER(ctypes.POINTER(_WEBAUTHN_CREDENTIAL_ATTESTATION_V1))]
    fn.restype = ctypes.c_long
    hr = fn(ctypes.c_void_p(int(hwnd or 0)), ctypes.byref(rp), ctypes.byref(user),
            ctypes.byref(params), ctypes.byref(client), ctypes.byref(options), ctypes.byref(result))
    if hr != 0 or not result:
        raise BiometricEnrollmentError("ثبت Windows Hello انجام نشد یا توسط کاربر لغو شد (کد {0}).".format(hr & 0xFFFFFFFF))
    try:
        att = result.contents
        auth_data = _pointer_bytes(att.pbAuthenticatorData, int(att.cbAuthenticatorData))
        cred_id = _pointer_bytes(att.pbCredentialId, int(att.cbCredentialId))
        parsed_id, public_key, sign_count = _extract_es256_cose_key(auth_data)
        if cred_id and parsed_id != cred_id:
            raise BiometricEnrollmentError("شناسه کلید ثبت‌شده با دادهٔ اعتبارنامه یکسان نیست.")
        if hashlib.sha256(RP_ID.encode("utf-8")).digest() != auth_data[:32]:
            raise BiometricEnrollmentError("شناسه سرویس Windows Hello معتبر نیست.")
        return {"credential_id": cred_id or parsed_id, "public_key": public_key,
                "sign_count": sign_count, "rp_id": RP_ID}
    finally:
        try:
            free_attestation = dll.WebAuthNFreeCredentialAttestation
            free_attestation.argtypes = [ctypes.POINTER(_WEBAUTHN_CREDENTIAL_ATTESTATION_V1)]
            free_attestation.restype = None
            free_attestation(result)
        except Exception:
            pass


def verify_windows_hello_credential(credential_id, public_key, challenge, sign_count=0,
                                   hwnd=None):
    """Prompt Windows Hello and verify the resulting ES256 assertion locally."""
    dll = _webauthn_api()
    credential_id = bytes(credential_id)
    public_key = bytes(public_key)
    challenge = bytes(challenge)
    if not credential_id or len(credential_id) > 1024 or len(public_key) != 64 or len(challenge) < 16:
        raise BiometricVerificationFailed("اطلاعات ورود Windows Hello معتبر نیست.")
    client_json = _client_data_json("webauthn.get", challenge)
    client_buffer = ctypes.create_string_buffer(client_json)
    client = _WEBAUTHN_CLIENT_DATA(1, len(client_json),
        ctypes.cast(client_buffer, ctypes.POINTER(ctypes.c_ubyte)), "SHA-256")
    credential_buffer = ctypes.create_string_buffer(credential_id)
    credential = _WEBAUTHN_CREDENTIAL(
        1, len(credential_id), ctypes.cast(credential_buffer, ctypes.POINTER(ctypes.c_ubyte)), "public-key")
    credentials = _WEBAUTHN_CREDENTIALS(1, ctypes.pointer(credential))
    extensions = _WEBAUTHN_EXTENSIONS(0, None)
    options = _WEBAUTHN_GET_OPTIONS_V1(
        1, 60000, credentials, extensions, WEBAUTHN_ATTACHMENT_PLATFORM,
        WEBAUTHN_USER_VERIFICATION_REQUIRED, 0,
    )
    result = ctypes.POINTER(_WEBAUTHN_ASSERTION_V1)()
    fn = dll.WebAuthNAuthenticatorGetAssertion
    fn.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.POINTER(_WEBAUTHN_CLIENT_DATA),
                   ctypes.POINTER(_WEBAUTHN_GET_OPTIONS_V1),
                   ctypes.POINTER(ctypes.POINTER(_WEBAUTHN_ASSERTION_V1))]
    fn.restype = ctypes.c_long
    hr = fn(ctypes.c_void_p(int(hwnd or 0)), RP_ID, ctypes.byref(client),
            ctypes.byref(options), ctypes.byref(result))
    if hr != 0 or not result:
        raise BiometricVerificationFailed("تأیید Windows Hello انجام نشد یا لغو شد (کد {0}).".format(hr & 0xFFFFFFFF))
    try:
        assertion = result.contents
        auth_data = _pointer_bytes(assertion.pbAuthenticatorData, int(assertion.cbAuthenticatorData))
        signature = _pointer_bytes(assertion.pbSignature, int(assertion.cbSignature))
        returned_credential_id = _pointer_bytes(assertion.Credential.pbId, int(assertion.Credential.cbId))
        if returned_credential_id != credential_id:
            raise BiometricVerificationFailed("اعتبارنامه Windows Hello با حساب فعلی مطابقت ندارد.")
        if len(auth_data) < 37 or hashlib.sha256(RP_ID.encode("utf-8")).digest() != auth_data[:32]:
            raise BiometricVerificationFailed("پاسخ Windows Hello برای این نرم‌افزار معتبر نیست.")
        flags = auth_data[32]
        if not (flags & 0x01 and flags & 0x04):
            raise BiometricVerificationFailed("تأیید حضور و هویت کاربر توسط Windows Hello کامل نشد.")
        signed_data = auth_data + hashlib.sha256(client_json).digest()
        if not verify_es256(public_key, signed_data, signature):
            raise BiometricVerificationFailed("امضای رمزنگاری‌شده Windows Hello معتبر نیست.")
        new_counter = struct.unpack(">I", auth_data[33:37])[0]
        old_counter = int(sign_count or 0)
        if old_counter and new_counter and new_counter <= old_counter:
            raise BiometricVerificationFailed("شمارنده اعتبارنامه Windows Hello معتبر نیست.")
        return new_counter
    finally:
        try:
            free_assertion = dll.WebAuthNFreeAssertion
            free_assertion.argtypes = [ctypes.POINTER(_WEBAUTHN_ASSERTION_V1)]
            free_assertion.restype = None
            free_assertion(result)
        except Exception:
            pass


def fingerprint_sensor_available():
    """Return True only when WBF reports an attached fingerprint sensor.

    The DLL can exist on a machine that has no sensor, or where the WBF
    service/policy is unavailable. Enumerate actual units rather than using
    DLL presence as a proxy for hardware availability.
    """
    dll = _winbio_dll()
    units = None
    try:
        units, count = _enum_fingerprint_units(dll)
        return any(int(units[index].UnitId) > 0 for index in range(count))
    finally:
        if units:
            try:
                free_units = dll.WinBioFree
                free_units.argtypes = [ctypes.c_void_p]
                free_units.restype = ctypes.c_long
                free_units(ctypes.cast(units, ctypes.c_void_p))
            except Exception:
                pass


@lru_cache(maxsize=1)
def system_capabilities():
    """Return hardware/API capability hints; this does not imply enrollment."""
    capabilities = {"fingerprint": False, "windows_hello": False, "windows": os.name == "nt"}
    if os.name != "nt":
        return capabilities
    try:
        capabilities["fingerprint"] = fingerprint_sensor_available()
    except BiometricUnavailable:
        pass
    try:
        _webauthn_api()
        capabilities["windows_hello"] = True
    except BiometricUnavailable:
        pass
    return dict(capabilities)
