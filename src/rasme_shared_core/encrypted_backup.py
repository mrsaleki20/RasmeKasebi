"""Authenticated encrypted backup container for Rasme Kasebi.

Container format: RKBKENC1 + uint32 header length + JSON header + AES-GCM ciphertext + tag.
The archive is streamed directly to the encrypted container; no plaintext ZIP is written.
A random data key is wrapped by the user password and by an independent recovery key.
"""
import base64
import json
import os
import secrets
import shutil
import struct
import tempfile
import zipfile
from datetime import datetime

from rasme_shared_core import backup as backup_core

MAGIC = b"RKBKENC1"
FORMAT_VERSION = 1
PASSWORD_KDF_ITERATIONS = 600000
RECOVERY_KEY_FILE = "backup_recovery_key.dpapi"
RECOVERY_KEY_HEADER = "RASME-KASEBI-RECOVERY-KEY-1"
BACKUP_PREFIX = backup_core.BACKUP_PREFIX
MAX_HEADER_SIZE = 65536
CHUNK_SIZE = 1024 * 1024


class EncryptedBackupError(Exception):
    """Backup encryption, decryption or recovery-key error."""


def _crypto():
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        from cryptography.exceptions import InvalidTag
        return hashes, Cipher, algorithms, modes, AESGCM, PBKDF2HMAC, InvalidTag
    except ImportError:
        raise EncryptedBackupError(
            "کتابخانهٔ رمزنگاری نصب نیست. وابستگی cryptography را مطابق راهنمای نصب اضافه کنید."
        )


def _b64(data):
    return base64.b64encode(data).decode("ascii")


def _unb64(value):
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except Exception:
        raise EncryptedBackupError("ساختار رمزگذاری فایل پشتیبان معتبر نیست.")


def parse_recovery_key(value):
    """Accept a raw 64-hex key or the text exported by the recovery-key action."""
    text = str(value or "").strip()
    if text.startswith(RECOVERY_KEY_HEADER):
        text = "\n".join(text.splitlines()[1:]).strip()
    text = "".join(text.split())
    try:
        key = bytes.fromhex(text)
    except ValueError:
        raise EncryptedBackupError("قالب کلید بازیابی معتبر نیست.")
    if len(key) != 32:
        raise EncryptedBackupError("کلید بازیابی باید ۶۴ رقم هگزادسیمال داشته باشد.")
    return key


def format_recovery_key(key):
    key = bytes(key)
    if len(key) != 32:
        raise EncryptedBackupError("طول کلید بازیابی معتبر نیست.")
    return RECOVERY_KEY_HEADER + "\n" + key.hex() + "\n"


def _dpapi(data, protect):
    if os.name != "nt":
        raise EncryptedBackupError(
            "ذخیرهٔ محلی محافظت‌شدهٔ کلید بازیابی فقط روی ویندوز فعال است؛ برای آزمون، کلید را صریحاً وارد کنید."
        )
    try:
        from rasme_shared_core.windows_dpapi import protect_data, unprotect_data
        if protect:
            return protect_data(data, "Rasme Kasebi Backup Recovery Key")
        return unprotect_data(data)
    except Exception as exc:
        raise EncryptedBackupError(
            "ویندوز نتوانست کلید بازیابی را محافظت یا باز کند: {}".format(exc)
        )


def load_local_recovery_key(data_dir):
    """Load an existing per-Windows-user recovery key; never creates a new key."""
    path = os.path.join(data_dir, RECOVERY_KEY_FILE)
    if not os.path.isfile(path):
        raise EncryptedBackupError("کلید بازیابی محلی وجود ندارد؛ فایل .rkey را انتخاب کنید یا کلید این نصب را بسازید.")
    try:
        with open(path, "rb") as stream:
            key = _dpapi(stream.read(), False)
    except OSError:
        raise EncryptedBackupError("خواندن کلید بازیابی محلی ناموفق بود.")
    if len(key) != 32:
        raise EncryptedBackupError("کلید بازیابی محلی خراب است.")
    return key


def get_or_create_local_recovery_key(data_dir):
    """Persist a per-Windows-user recovery key protected with DPAPI."""
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, RECOVERY_KEY_FILE)
    if os.path.isfile(path):
        return load_local_recovery_key(data_dir)
    key = secrets.token_bytes(32)
    protected = _dpapi(key, True)
    temporary = path + ".tmp"
    with open(temporary, "xb") as stream:
        stream.write(protected)
        stream.flush()
        try:
            os.fsync(stream.fileno())
        except OSError:
            pass
    try:
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass
    return key


def _header_and_aad(password, recovery_key):
    hashes, _Cipher, _algorithms, _modes, AESGCM, PBKDF2HMAC, _InvalidTag = _crypto()
    if recovery_key is None:
        raise EncryptedBackupError("کلید بازیابی برای ساخت فایل امن لازم است.")
    recovery_key = bytes(recovery_key)
    if len(recovery_key) != 32:
        raise EncryptedBackupError("کلید بازیابی نامعتبر است.")
    if password is not None and (not isinstance(password, str) or len(password) < 12):
        raise EncryptedBackupError("رمز نسخهٔ پشتیبان باید حداقل ۱۲ نویسه داشته باشد.")
    dek = secrets.token_bytes(32)
    salt = secrets.token_bytes(16)
    password_nonce = secrets.token_bytes(12)
    recovery_nonce = secrets.token_bytes(12)
    data_nonce = secrets.token_bytes(12)
    descriptor = {
        "version": FORMAT_VERSION,
        "algorithm": "AES-256-GCM",
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": PASSWORD_KDF_ITERATIONS,
        "salt": _b64(salt),
        "password_nonce": _b64(password_nonce),
        "recovery_nonce": _b64(recovery_nonce),
        "data_nonce": _b64(data_nonce),
        "password_wrapped": password is not None,
        "recovery_wrapped": True,
    }
    aad = MAGIC + json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode("utf-8")
    wrap = {}
    if password is not None:
        derived = PBKDF2HMAC(
            algorithm=hashes.SHA256(), length=32, salt=salt,
            iterations=PASSWORD_KDF_ITERATIONS,
        ).derive(password.encode("utf-8"))
        wrap["password"] = _b64(AESGCM(derived).encrypt(password_nonce, dek, aad))
    wrap["recovery"] = _b64(AESGCM(recovery_key).encrypt(recovery_nonce, dek, aad))
    header = {"descriptor": descriptor, "wrap": wrap}
    return dek, data_nonce, aad, header


def inspect_encrypted_backup(path):
    """Read only the authenticated-container header to select the correct restore flow.

    The routine never decrypts payload bytes and never returns wrapped secrets.
    """
    try:
        with open(path, "rb") as source:
            if source.read(len(MAGIC)) != MAGIC:
                raise EncryptedBackupError("این فایل در قالب رمزگذاری‌شدهٔ رسم کاسبی نیست.")
            length_raw = source.read(4)
            if len(length_raw) != 4:
                raise EncryptedBackupError("سربرگ فایل پشتیبان ناقص است.")
            header_length = struct.unpack(">I", length_raw)[0]
            if header_length <= 0 or header_length > MAX_HEADER_SIZE:
                raise EncryptedBackupError("طول سربرگ فایل پشتیبان معتبر نیست.")
            try:
                header = json.loads(source.read(header_length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise EncryptedBackupError("سربرگ فایل پشتیبان خوانا نیست.")
    except OSError as exc:
        raise EncryptedBackupError("خواندن سربرگ پشتیبان ناموفق بود: {}".format(exc))
    descriptor = header.get("descriptor") if isinstance(header, dict) else None
    wrap = header.get("wrap") if isinstance(header, dict) else None
    if not isinstance(descriptor, dict) or not isinstance(wrap, dict):
        raise EncryptedBackupError("سربرگ فایل رمزگذاری‌شده معتبر نیست.")
    return {
        "version": descriptor.get("version"),
        "password_wrapped": bool(descriptor.get("password_wrapped") and "password" in wrap),
        "recovery_wrapped": bool(descriptor.get("recovery_wrapped") and "recovery" in wrap),
    }


def _unwrap_data_key(header, password=None, recovery_key=None):
    hashes, _Cipher, _algorithms, _modes, AESGCM, PBKDF2HMAC, InvalidTag = _crypto()
    descriptor = header.get("descriptor")
    wrap = header.get("wrap")
    if not isinstance(descriptor, dict) or not isinstance(wrap, dict):
        raise EncryptedBackupError("سربرگ فایل رمزگذاری‌شده معتبر نیست.")
    if descriptor.get("version") != FORMAT_VERSION or descriptor.get("algorithm") != "AES-256-GCM":
        raise EncryptedBackupError("نسخه یا الگوریتم فایل پشتیبان پشتیبانی نمی‌شود.")
    aad = MAGIC + json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode("utf-8")
    try:
        if password is not None and "password" in wrap:
            if not isinstance(password, str) or not password:
                raise EncryptedBackupError("رمز فایل پشتیبان وارد نشده است.")
            iterations = int(descriptor.get("iterations", 0))
            if iterations < 100000 or iterations > 2000000:
                raise EncryptedBackupError("پارامتر مشتق‌سازی کلید در فایل معتبر نیست.")
            derived = PBKDF2HMAC(
                algorithm=hashes.SHA256(), length=32, salt=_unb64(descriptor["salt"]),
                iterations=iterations,
            ).derive(password.encode("utf-8"))
            return AESGCM(derived).decrypt(
                _unb64(descriptor["password_nonce"]), _unb64(wrap["password"]), aad,
            ), descriptor, aad
        if recovery_key is not None and "recovery" in wrap:
            key = parse_recovery_key(recovery_key) if isinstance(recovery_key, str) else bytes(recovery_key)
            if len(key) != 32:
                raise EncryptedBackupError("کلید بازیابی نامعتبر است.")
            return AESGCM(key).decrypt(
                _unb64(descriptor["recovery_nonce"]), _unb64(wrap["recovery"]), aad,
            ), descriptor, aad
        if "password" in wrap:
            raise EncryptedBackupError("برای این فایل رمز عبور لازم است.")
        raise EncryptedBackupError("این فایل فقط با کلید بازیابی باز می‌شود.")
    except InvalidTag:
        raise EncryptedBackupError("رمز عبور یا کلید بازیابی نادرست است، یا سربرگ فایل دست‌کاری شده است.")


class _EncryptingWriter(object):
    """Minimal sequential writer so ZipFile can emit ZIP bytes without a plaintext ZIP."""
    def __init__(self, output, dek, nonce, aad):
        _hashes, Cipher, algorithms, modes, _AESGCM, _KDF, _invalid = _crypto()
        self.output = output
        self.bytes_written = 0
        self.encryptor = Cipher(algorithms.AES(dek), modes.GCM(nonce)).encryptor()
        self.encryptor.authenticate_additional_data(aad)

    def write(self, data):
        payload = bytes(data)
        encrypted = self.encryptor.update(payload)
        if encrypted:
            self.output.write(encrypted)
        self.bytes_written += len(payload)
        return len(payload)

    def tell(self):
        return self.bytes_written

    def flush(self):
        self.output.flush()

    def finalize(self):
        tail = self.encryptor.finalize()
        if tail:
            self.output.write(tail)
        self.output.write(self.encryptor.tag)
        self.output.flush()


def create_encrypted_backup(data_dir, destination_dir, app_version="", password=None,
                            recovery_key=None, now=None):
    """Create authenticated .rkbak directly from a streamed ZIP archive."""
    _hashes, _Cipher, _algorithms, _modes, _AESGCM, _KDF, _InvalidTag = _crypto()
    now = now or datetime.now()
    files = backup_core.database_files(data_dir)
    if not files:
        raise EncryptedBackupError("هیچ پایگاه دادهٔ قابل پشتیبان‌گیری در پوشهٔ داده نیست.")
    os.makedirs(destination_dir, exist_ok=True)
    backup_core._check_free_space(data_dir, destination_dir)
    final_path = os.path.join(destination_dir, "{}{}.rkbak".format(
        BACKUP_PREFIX, now.strftime("%Y%m%d_%H%M%S")))
    if os.path.exists(final_path):
        raise EncryptedBackupError("فایلی با همین نام وجود دارد؛ چند ثانیه بعد دوباره تلاش کنید.")
    partial_path = final_path + ".partial"
    temp_dir = tempfile.mkdtemp(prefix="rasme_backup_snapshot_")
    try:
        dek, data_nonce, aad, header = _header_and_aad(password, recovery_key)
        header_bytes = json.dumps(header, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        if len(header_bytes) > MAX_HEADER_SIZE:
            raise EncryptedBackupError("سربرگ فایل پشتیبان بیش از حد بزرگ است.")
        entries = []
        for source_path in files:
            name = os.path.basename(source_path)
            snapshot_path = os.path.join(temp_dir, name)
            backup_core._snapshot(source_path, snapshot_path)
            entries.append({"name": name, "size": os.path.getsize(snapshot_path),
                            "sha256": backup_core._sha256(snapshot_path)})
        support_entries = []
        for source_path, relative_name in backup_core._support_files(data_dir):
            support_entries.append({"name": relative_name, "size": os.path.getsize(source_path),
                                    "sha256": backup_core._sha256(source_path)})
        attachment_entries = []
        for source_path, relative_name in backup_core._attachment_files(data_dir):
            attachment_entries.append({"name": relative_name, "size": os.path.getsize(source_path),
                                       "sha256": backup_core._sha256(source_path)})
        manifest = {"format_version": backup_core.FORMAT_VERSION, "application": "Rasme Kasebi",
                    "app_version": str(app_version or ""), "created_at": now.isoformat(timespec="seconds"),
                    "files": entries}
        has_attachment_store = (os.path.isfile(os.path.join(data_dir, "attachments.sqlite3"))
                                or os.path.isdir(os.path.join(data_dir, "attachments")))
        if has_attachment_store:
            manifest["attachments"] = attachment_entries
        if support_entries:
            manifest["support_files"] = support_entries
        with open(partial_path, "xb") as output:
            output.write(MAGIC)
            output.write(struct.pack(">I", len(header_bytes)))
            output.write(header_bytes)
            writer = _EncryptingWriter(output, dek, data_nonce, aad)
            with zipfile.ZipFile(writer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                for entry in entries:
                    archive.write(os.path.join(temp_dir, entry["name"]), entry["name"])
                for entry in attachment_entries:
                    archive.write(os.path.join(data_dir, *entry["name"].split("/")), entry["name"])
                for entry in support_entries:
                    archive.write(os.path.join(data_dir, entry["name"]), entry["name"])
                archive.writestr(backup_core.MANIFEST_NAME,
                                 json.dumps(manifest, ensure_ascii=False, indent=2))
            writer.finalize()
        verdict = verify_encrypted_backup(partial_path, password=password, recovery_key=recovery_key)
        if not verdict.get("ok"):
            raise EncryptedBackupError("بررسی سلامت فایل رمزگذاری‌شده ناموفق بود: " + "; ".join(verdict.get("problems", [])))
        os.replace(partial_path, final_path)
        return final_path
    except EncryptedBackupError:
        raise
    except Exception as exc:
        raise EncryptedBackupError("ایجاد نسخهٔ پشتیبان رمزگذاری‌شده ناموفق بود: {}".format(exc))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        if os.path.exists(partial_path):
            try:
                os.remove(partial_path)
            except OSError:
                pass


def _decrypt_to_temp_zip(path, password=None, recovery_key=None):
    _hashes, Cipher, algorithms, modes, _AESGCM, _KDF, _InvalidTag = _crypto()
    fd, temp_path = tempfile.mkstemp(prefix="rasme_decrypted_verify_", suffix=".zip")
    os.close(fd)
    try:
        with open(path, "rb") as source:
            if source.read(len(MAGIC)) != MAGIC:
                raise EncryptedBackupError("این فایل در قالب رمزگذاری‌شدهٔ رسم کاسبی نیست.")
            length_raw = source.read(4)
            if len(length_raw) != 4:
                raise EncryptedBackupError("سربرگ فایل پشتیبان ناقص است.")
            header_length = struct.unpack(">I", length_raw)[0]
            if header_length <= 0 or header_length > MAX_HEADER_SIZE:
                raise EncryptedBackupError("طول سربرگ فایل پشتیبان معتبر نیست.")
            try:
                header = json.loads(source.read(header_length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise EncryptedBackupError("سربرگ فایل پشتیبان خوانا نیست.")
            dek, descriptor, aad = _unwrap_data_key(header, password=password, recovery_key=recovery_key)
            nonce = _unb64(descriptor["data_nonce"])
            source.seek(0, os.SEEK_END)
            file_size = source.tell()
            payload_start = len(MAGIC) + 4 + header_length
            payload_size = file_size - payload_start - 16
            if payload_size < 0:
                raise EncryptedBackupError("فایل پشتیبان ناقص است.")
            source.seek(file_size - 16)
            tag = source.read(16)
            source.seek(payload_start)
            decryptor = Cipher(algorithms.AES(dek), modes.GCM(nonce, tag)).decryptor()
            decryptor.authenticate_additional_data(aad)
            remaining = payload_size
            with open(temp_path, "wb") as target:
                while remaining:
                    chunk = source.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        raise EncryptedBackupError("دادهٔ رمزگذاری‌شده ناقص است.")
                    remaining -= len(chunk)
                    plain = decryptor.update(chunk)
                    if plain:
                        target.write(plain)
                tail = decryptor.finalize()  # Authenticates the complete container before use.
                if tail:
                    target.write(tail)
        return temp_path
    except Exception:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise


def verify_encrypted_backup(path, password=None, recovery_key=None):
    """Verify GCM authentication and the internal ZIP manifest without exposing plaintext to callers."""
    temp_path = None
    try:
        temp_path = _decrypt_to_temp_zip(path, password=password, recovery_key=recovery_key)
        verdict = backup_core.verify_backup(temp_path)
        verdict["encrypted"] = True
        return verdict
    except EncryptedBackupError as exc:
        return {"ok": False, "problems": [str(exc)], "files": 0, "attachments": 0, "encrypted": True}
    except Exception as exc:
        return {"ok": False, "problems": ["ساختار رمزگذاری فایل معتبر نیست ({}).".format(exc.__class__.__name__)],
                "files": 0, "attachments": 0, "encrypted": True}
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def prepare_encrypted_restore(path, data_dir, password=None, recovery_key=None, safety_backup_path=None):
    """Authenticate encrypted data, verify its ZIP manifest, then stage restore as the core does."""
    temp_path = None
    try:
        temp_path = _decrypt_to_temp_zip(path, password=password, recovery_key=recovery_key)
        verdict = backup_core.verify_backup(temp_path)
        if not verdict.get("ok"):
            raise EncryptedBackupError("نسخهٔ پشتیبان سالم نیست: " + "; ".join(verdict.get("problems", [])))
        return backup_core.prepare_restore(temp_path, data_dir, safety_backup_path=safety_backup_path)
    except EncryptedBackupError:
        raise
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
