# -*- coding: utf-8 -*-
"""One-file, signed device-to-device license transfer for Rasme Kasebi.

The transfer artifact contains only licensing/device identity data and the
new computer's signed activation request. It never contains customer databases,
attachments, backups, bot tokens, or issuer private keys.

The local lock is stored outside the application's backup directory. On Windows
it is protected with machine-scope DPAPI under ProgramData so it survives a
normal user switch and is not included in the business-data backup. A complete
OS-image rollback or privileged deletion still requires an online revocation
service to be made impossible; this module does not claim otherwise.
"""
from __future__ import print_function

import base64
import hashlib
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

TRANSFER_IDENTITY_FIX_STAGE518 = True  # destination brand/org is not compared to the source license
TRANSFER_FORMAT = "ALMAS-LICENSE-TRANSFER-1"
TRANSFER_SCHEMA_VERSION = 2
STATE_MAGIC = b"ALMAS-TRANSFER-LOCK-2\n"
STATE_ENTROPY = b"ALMAS-RASME-TRANSFER-LOCK-v2"
MAX_TARGET_REQUEST_BYTES = 1024 * 1024


class LicenseTransferError(Exception):
    pass


def _utc_now_text():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _canonical(payload):
    unsigned = dict(payload)
    unsigned.pop("transfer_signature", None)
    return json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _atomic_write(path, data):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".almas-transfer-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _state_directory():
    # Installers create this common directory with Users: Modify permissions.
    if os.name == "nt":
        root = os.environ.get("PROGRAMDATA") or os.environ.get("ALLUSERSPROFILE")
        if not root:
            raise LicenseTransferError("مسیر امن وضعیت مجوز ویندوز پیدا نشد؛ انتقال انجام نشد.")
        return os.path.join(root, "AlmasTradingGroup", "RasmeKasebi", "LicenseState")
    test_root = os.environ.get("ALMAS_TEST_LICENSE_STATE_DIR")
    if test_root:
        return os.path.abspath(test_root)
    root = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(root, "almas", "rasme-kasebi", "license-state")


def _state_path(data_directory=None):
    """Primary machine-wide location, provisioned by the Windows installer."""
    return os.path.join(_state_directory(), "transfer.lock")


def _profile_state_path():
    """Last-resort state location outside the business-data backup tree.

    This is still encrypted with machine-scope DPAPI on Windows. The profile
    location is only used when the machine-wide and application-data locations
    cannot be written; online revocation remains the stronger protection against
    OS-image rollback or privileged deletion.
    """
    if os.name == "nt":
        root = (os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
                or os.path.expanduser("~"))
    else:
        root = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(root, "AlmasTradingGroup", "RasmeKasebi", "LicenseState", "transfer.lock")


def _state_paths(data_directory=None):
    """Return machine, app-data, then profile locations without masking any lock."""
    paths = []
    primary_error = None
    try:
        paths.append(_state_path(data_directory))
    except LicenseTransferError as exc:
        # A missing ProgramData/ALLUSERSPROFILE environment value must not
        # prevent use of a protected fallback location.
        primary_error = exc

    # Older installs may have data under a directory whose ACL also prevents
    # creating .almas-license-state. Try this before the profile fallback.
    if data_directory:
        fallback_dir = os.path.join(os.path.abspath(data_directory), ".almas-license-state")
        fallback = os.path.join(fallback_dir, "transfer.lock")
        if os.path.normcase(os.path.abspath(fallback)) not in {
            os.path.normcase(os.path.abspath(item)) for item in paths
        }:
            paths.append(fallback)

    # Third location: a standard writable user profile state directory. It is
    # intentionally outside the app data tree and therefore outside backups.
    profile_fallback = _profile_state_path()
    if os.path.normcase(os.path.abspath(profile_fallback)) not in {
        os.path.normcase(os.path.abspath(item)) for item in paths
    }:
        paths.append(profile_fallback)

    if not paths and primary_error:
        raise primary_error
    return paths


def _encode_state(state):
    raw = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if os.name == "nt":
        try:
            from rasme_shared_core.windows_dpapi import protect_data
            # CRYPTPROTECT_LOCAL_MACHINE + CRYPTPROTECT_UI_FORBIDDEN.
            protected = protect_data(raw, "ALMAS license transfer lock", entropy=STATE_ENTROPY, flags=0x5)
            return STATE_MAGIC + b"DPAPI-MACHINE\n" + protected
        except Exception as exc:
            raise LicenseTransferError("ویندوز نتوانست قفل انتقال را در محل امن سیستم ثبت کند: {}".format(exc))
    return STATE_MAGIC + b"TEST-ONLY-PLAINTEXT\n" + raw


def _decode_state(data):
    if not data.startswith(STATE_MAGIC):
        raise LicenseTransferError("پروندهٔ قفل انتقال قالب معتبر ندارد؛ برنامه برای ایمنی قفل می‌ماند.")
    body = data[len(STATE_MAGIC):]
    if body.startswith(b"DPAPI-MACHINE\n"):
        if os.name != "nt":
            raise LicenseTransferError("قفل انتقال این رایانه فقط روی ویندوز قابل بررسی است.")
        from rasme_shared_core.windows_dpapi import unprotect_data
        raw = unprotect_data(body[len(b"DPAPI-MACHINE\n"):], entropy=STATE_ENTROPY, flags=0x1)
    elif body.startswith(b"TEST-ONLY-PLAINTEXT\n") and os.name != "nt":
        raw = body[len(b"TEST-ONLY-PLAINTEXT\n"):]
    else:
        raise LicenseTransferError("نوع محافظت پروندهٔ قفل انتقال با این سیستم سازگار نیست.")
    try:
        state = json.loads(raw.decode("utf-8"))
    except Exception:
        raise LicenseTransferError("محتوای قفل انتقال قابل اعتماد نیست؛ برنامه قفل می‌ماند.")
    if not isinstance(state, dict) or state.get("format") != "ALMAS-TRANSFER-LOCK-2" or state.get("status") != "locked":
        raise LicenseTransferError("ساختار قفل انتقال معتبر نیست؛ برنامه قفل می‌ماند.")
    if not state.get("transfer_id") or not state.get("source_license_id"):
        raise LicenseTransferError("اطلاعات ضروری قفل انتقال ناقص است؛ برنامه قفل می‌ماند.")
    return state


def read_transfer_state(data_directory=None):
    """Return a persistent transfer lock; fail closed if either copy is uncertain."""
    found = []
    for path in _state_paths(data_directory):
        if not os.path.exists(path):
            continue
        try:
            with open(path, "rb") as stream:
                data = stream.read(1024 * 1024)
        except OSError as exc:
            raise LicenseTransferError("خواندن وضعیت قفل انتقال ناموفق بود: {}".format(exc))
        found.append((path, _decode_state(data)))
    if not found:
        return None
    # Conflicting lock copies are an integrity problem, not an invitation to
    # choose whichever one is more convenient.
    first_state = found[0][1]
    for _path, state in found[1:]:
        if (state.get("transfer_id") != first_state.get("transfer_id")
                or state.get("manifest_sha256") != first_state.get("manifest_sha256")):
            raise LicenseTransferError(
                "دو وضعیت قفل انتقال متفاوت پیدا شد؛ برنامه برای ایمنی قفل می‌ماند. با پشتیبانی تماس بگیرید."
            )
    return first_state


def _write_transfer_state(state, data_directory=None):
    paths = _state_paths(data_directory)
    if read_transfer_state(data_directory):
        raise LicenseTransferError("این نصب قبلاً وارد فرایند انتقال شده و دوباره قابل انتقال نیست.")
    encoded = _encode_state(state)
    write_errors = []
    for path in paths:
        try:
            if os.path.exists(path):
                raise LicenseTransferError("پروندهٔ قفل انتقال از قبل وجود دارد؛ نصب دوباره قابل انتقال نیست.")
            _atomic_write(path, encoded)
            # Verify against both primary and fallback paths before reporting success.
            stored = read_transfer_state(data_directory)
            if not stored or stored.get("transfer_id") != state.get("transfer_id"):
                raise LicenseTransferError("قفل انتقال پس از ذخیره‌سازی قابل تأیید نبود.")
            return path
        except LicenseTransferError:
            # A failed verification may mean the lock reached disk. Never
            # attempt a second location or remove the first ambiguous artifact.
            raise
        except OSError as exc:
            write_errors.append("{} [{}]: {}".format(path, type(exc).__name__, exc))
            # Permission/path failures may safely fall back to the profile-local
            # directory because no lock was committed by _atomic_write.
            continue
    raise LicenseTransferError(
        "ثبت قفل انتقال در همهٔ محل‌های امن ناموفق بود؛ این نصب هنوز قفل نشده است و فایل انتقال قابل ارسال نیست. "
        "دسترسی ProgramData، پوشهٔ داده و LocalAppData ویندوز را بررسی کنید. جزئیات: {}".format(" | ".join(write_errors))
    )


def transfer_state_to_evaluation(state):
    from rasme_shared_core.licensing import LicenseEvaluation, MODULE_CATALOG
    all_disabled = {code: "disabled" for code in MODULE_CATALOG}
    return LicenseEvaluation(
        "transfer_locked", all_disabled,
        errors=("مجوز این رایانه برای انتقال قفل شده است. این نصب تا دریافت مجوز جایگزین روی رایانهٔ مقصد قابل استفاده نیست. "
                "شناسهٔ پیگیری انتقال: {}".format(state.get("transfer_id", "—")),),
        menu_module_states=all_disabled,
    )


def inspect_transfer_target_request(path, product_id):
    """Verify a destination request and return safe, display-only device details."""
    from rasme_shared_core.activation_request import load_activation_request_file
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise LicenseTransferError("فایل درخواست رایانهٔ جدید پیدا نشد: {}".format(exc))
    if size <= 0 or size > MAX_TARGET_REQUEST_BYTES:
        raise LicenseTransferError("حجم فایل درخواست رایانهٔ جدید معتبر نیست.")
    try:
        request = load_activation_request_file(path)
    except Exception as exc:
        raise LicenseTransferError("درخواست رایانهٔ جدید معتبر نیست: {}".format(exc))
    if request.get("format") != "ALMAS-ACTIVATION-REQUEST-2" or not request.get("request_signature_verified"):
        raise LicenseTransferError("درخواست مقصد باید از نسخهٔ جدید رسم کاسبی و با امضای هویت دستگاه ساخته شده باشد.")
    if request.get("product_id") != product_id:
        raise LicenseTransferError("محصول درخواست رایانهٔ مقصد با محصول رسم کاسبی یکسان نیست.")
    if str(request.get("device_id") or "").lower() != str(request.get("hardware_fingerprint") or "").lower():
        raise LicenseTransferError("شناسه و اثرانگشت رایانهٔ مقصد با هم مطابقت ندارند.")
    return {
        "device_label": str(request.get("device_label") or "").strip()[:120],
        "business_name": str(request.get("business_name") or "").strip()[:150],
        "device_id": str(request.get("device_id") or "").lower(),
        "device_key_id": str(request.get("device_key_id") or "").lower(),
        "product_id": request.get("product_id"),
    }


def _load_target_request(path, source_payload, product_id, source_key_id):
    details = inspect_transfer_target_request(path, product_id)
    if details.get("product_id") != source_payload.get("product_id"):
        raise LicenseTransferError("محصول درخواست رایانهٔ مقصد با مجوز این رایانه یکسان نیست.")
    target_key_id = details["device_key_id"]
    if not target_key_id or target_key_id == str(source_key_id or "").lower():
        raise LicenseTransferError("درخواست مقصد باید از رایانه‌ای دیگر با هویت رمزنگاری‌شدهٔ مستقل ساخته شده باشد.")
    if str(details.get("device_id") or "").lower() == str(source_payload.get("device_id") or "").lower():
        raise LicenseTransferError("درخواست مقصد شناسهٔ همین رایانه را دارد؛ یک رایانهٔ متفاوت را انتخاب کن.")
    from rasme_shared_core.activation_request import load_activation_request_file
    request = dict(load_activation_request_file(path))
    request.pop("request_signature_verified", None)
    return request


def _existing_source_key_candidates(data_directory):
    """Known, audited locations only; never scan disks or generate a new key."""
    key_name = "almas_device_signing_key.dat"
    app_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    candidates = [
        os.path.join(os.path.abspath(data_directory), key_name),
        os.path.join(app_root, "DEV_TEST_DATA_STAGE496", key_name),
        r"D:\Android projects\tets\rasme kasebi 2\DEV_TEST_DATA_STAGE496\almas_device_signing_key.dat",
    ]
    result = []
    seen = set()
    for path in candidates:
        normalized = os.path.normcase(os.path.abspath(path))
        if normalized not in seen and os.path.isfile(path):
            seen.add(normalized)
            result.append(os.path.abspath(path))
    return result


def _load_existing_transfer_key_file(path):
    from rasme_shared_core.device_binding import (
        _KEY_DPAPI_MAGIC, _KEY_PLAINTEXT_MAGIC, _dpapi_transform, public_key_details,
    )
    try:
        with open(path, "rb") as stream:
            stored = stream.read(1024 * 1024)
    except OSError as exc:
        raise LicenseTransferError("خواندن کلید دستگاه موجود ناموفق بود: {}".format(exc))
    if not stored or len(stored) > 1024 * 1024:
        raise LicenseTransferError("اندازهٔ فایل کلید دستگاه موجود معتبر نیست.")
    if stored.startswith(_KEY_DPAPI_MAGIC):
        pem = _dpapi_transform(stored[len(_KEY_DPAPI_MAGIC):], False)
    elif stored.startswith(_KEY_PLAINTEXT_MAGIC) and os.name != "nt":
        pem = stored[len(_KEY_PLAINTEXT_MAGIC):]
    else:
        raise LicenseTransferError("فایل کلید موجود، قالب محافظت‌شدهٔ شناخته‌شده ندارد؛ هیچ کلید تازه‌ای ساخته نمی‌شود.")
    try:
        key = serialization.load_pem_private_key(pem, password=None)
    except Exception as exc:
        raise LicenseTransferError("کلید دستگاه موجود قابل بازیابی نیست: {}".format(type(exc).__name__))
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
        raise LicenseTransferError("کلید دستگاه موجود باید RSA با اندازهٔ دست‌کم ۲۰۴۸ بیت باشد.")
    key_id, public_pem = public_key_details(key)
    return key, key_id.lower(), public_pem, path


def _load_existing_transfer_key(data_directory):
    candidates = _existing_source_key_candidates(data_directory)
    if not candidates:
        raise LicenseTransferError(
            "کلید خصوصی دستگاهِ قبلی در مسیرهای معتبر پیدا نشد. برای انتقال هیچ کلید تازه‌ای ساخته یا کپی نمی‌شود."
        )
    loaded = []
    for path in candidates:
        try:
            loaded.append(_load_existing_transfer_key_file(path))
        except Exception:
            continue
    if not loaded:
        raise LicenseTransferError(
            "هیچ‌یک از کلیدهای موجود با حساب فعلی ویندوز قابل بازیابی نیست. هیچ کلیدی ساخته یا تغییر داده نشد."
        )
    key_ids = {item[1] for item in loaded}
    if len(key_ids) != 1:
        raise LicenseTransferError(
            "چند کلید دستگاه متفاوت در مسیرهای شناخته‌شده پیدا شد؛ انتخاب خودکار ناامن است و انتقال متوقف شد."
        )
    return loaded[0]


def create_transfer_package(data_directory, target_request_path, output_path, base_payload,
                            product_id, source_device_id, app_version=""):
    """Create exactly one signed .almasxfer file, then immediately persist source lock.

    No backup operation or customer-data file access is performed here.
    The destination request must first be generated on the new computer.
    """
    if not data_directory or not os.path.isdir(data_directory):
        raise LicenseTransferError("پوشهٔ دادهٔ رسم کاسبی پیدا نشد.")
    if not isinstance(base_payload, dict) or not base_payload.get("license_id"):
        raise LicenseTransferError("مجوز پایهٔ معتبر برای انتقال پیدا نشد.")
    if base_payload.get("license_type") == "addon":
        raise LicenseTransferError("برای انتقال باید مجوز پایه انتخاب شود، نه مجوز افزایشی.")
    if not str(base_payload.get("organization_id") or "").strip():
        raise LicenseTransferError(
            "مجوز اصلی شناسهٔ ثابت کسب‌وکار ندارد؛ انتقال امن بدون سابقهٔ مالکیت ممکن نیست. "
            "نام مغازه جایگزین شناسهٔ کسب‌وکار نمی‌شود."
        )
    if read_transfer_state(data_directory):
        raise LicenseTransferError("این نصب قبلاً قفل انتقال شده است و مجدداً قابل استفاده نیست.")

    from rasme_shared_core.device_binding import sign_mapping
    source_device_id = str(source_device_id or "").lower()
    signed_device_id = str(base_payload.get("device_id") or "").lower()
    expected_key_id = str(base_payload.get("device_key_id") or "").lower()
    expected_fingerprint = str(base_payload.get("hardware_fingerprint") or "").lower()
    has_key_id = bool(expected_key_id)
    has_hardware = bool(expected_fingerprint)
    if has_key_id != has_hardware:
        raise LicenseTransferError("مجوز پایه فقط بخشی از هویت دستگاه را دارد؛ انتقال خودکار برای این وضعیت امن نیست و متوقف شد.")
    if not signed_device_id or signed_device_id != source_device_id:
        raise LicenseTransferError("شناسهٔ امضاشدهٔ مجوز پایه با اثر انگشت همین رایانه مطابقت ندارد.")

    # Transfer must read an existing device key, never create or copy one.
    source_key, source_key_id, source_public_pem, source_key_path = _load_existing_transfer_key(data_directory)
    if has_key_id:
        source_binding_mode = "device_key_bound"
        if source_key_id != expected_key_id:
            raise LicenseTransferError("شناسهٔ کلید دستگاه موجود با مجوز امضاشده مطابقت ندارد؛ انتقال متوقف شد.")
        if expected_fingerprint != source_device_id:
            raise LicenseTransferError("اثر انگشت سخت‌افزاری مجوز با همین رایانه مطابقت ندارد؛ انتقال متوقف شد.")
        manifest_hardware_fingerprint = expected_fingerprint
    else:
        # Legacy base tokens predate device_key_id and hardware_fingerprint.
        # Their signed device_id anchors the original computer; its already-
        # existing DPAPI key provides the signature on the transfer artifact.
        source_binding_mode = "legacy_hardware"
        manifest_hardware_fingerprint = signed_device_id

    target_request = _load_target_request(target_request_path, base_payload, product_id, source_key_id)
    stamp = _utc_now_text()
    manifest = {
        "format": TRANSFER_FORMAT,
        "schema_version": TRANSFER_SCHEMA_VERSION,
        "transfer_id": uuid.uuid4().hex,
        "product_id": str(product_id),
        "organization_id": str(base_payload.get("organization_id") or ""),
        "source_license_id": str(base_payload.get("license_id") or ""),
        "source_license_type": str(base_payload.get("license_type") or ""),
        "source_device_id": source_device_id,
        "source_device_key_id": source_key_id,
        "hardware_fingerprint": manifest_hardware_fingerprint,
        "source_binding_mode": source_binding_mode,
        "source_key_location": os.path.basename(source_key_path),
        "device_public_key_pem": source_public_pem,
        "target_request": target_request,
        "created_at": stamp,
        "app_version": str(app_version or "")[:40],
        "transfer_signature": "",
    }
    manifest = sign_mapping(source_key, manifest, "transfer_signature")
    output_path = os.path.abspath(output_path)
    if not output_path.lower().endswith(".almasxfer"):
        output_path += ".almasxfer"
    if os.path.exists(output_path):
        raise LicenseTransferError("فایلی با این نام در مقصد وجود دارد؛ مسیر دیگری انتخاب کن.")
    raw = (json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    if len(raw) > 256 * 1024:
        raise LicenseTransferError("پروندهٔ انتقال بزرگ‌تر از حد مجاز است.")
    _atomic_write(output_path, raw)
    state = {
        "format": "ALMAS-TRANSFER-LOCK-2",
        "schema_version": 1,
        "status": "locked",
        "transfer_id": manifest["transfer_id"],
        "source_license_id": manifest["source_license_id"],
        "source_device_id": source_device_id,
        "target_device_id": target_request["device_id"],
        "target_device_key_id": target_request["device_key_id"],
        "target_device_label": str(target_request.get("device_label") or "").strip()[:120],
        "created_at": stamp,
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
    }
    try:
        _write_transfer_state(state, data_directory)
    except Exception as exc:
        # Never discard the only signed proof after a lock write was attempted:
        # a failure during read-after-write verification could mean the lock
        # reached disk but could not be decoded. Keep the manifest for recovery.
        try:
            observed = read_transfer_state(data_directory)
        except Exception as state_exc:
            raise LicenseTransferError(
                "وضعیت قفل انتقال پس از نوشتن قابل تأیید نیست. برای جلوگیری از استفادهٔ دوباره، "
                "این نصب باید بسته بماند. پروندهٔ انتقال برای بازیابی حفظ شده است: {}. علت: {} / {}".format(
                    output_path, type(exc).__name__, type(state_exc).__name__
                )
            )
        if observed and observed.get("transfer_id") == manifest["transfer_id"]:
            # Lock is present and validated despite a post-write exception.
            pass
        else:
            # The lock was read successfully and is absent or belongs to a
            # different transfer. The signed artifact must never escape in a
            # state where the source installation remains usable.
            try:
                if os.path.isfile(output_path):
                    os.remove(output_path)
            except OSError:
                # The UI will remain fail-closed if the artifact cannot be
                # removed; it must not be sent to the issuer.
                pass
            raise LicenseTransferError(
                "ثبت قفل انتقال انجام نشد؛ این نصب هنوز قفل نشده است و پروندهٔ خروجی قابل استفاده نیست. "
                "هیچ فایلی را ارسال نکن؛ دوباره پس از رفع خطا تلاش کن. علت: {}".format(exc)
            )
    return {
        "transfer_id": manifest["transfer_id"],
        "manifest_path": output_path,
        "source_license_id": manifest["source_license_id"],
        "target_device_id": target_request["device_id"],
        "target_device_key_id": target_request["device_key_id"],
        "target_device_label": str(target_request.get("device_label") or "").strip()[:120],
        "locked": True,
    }
