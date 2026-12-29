"""Portable password hashing compatible with the Python 3.8 Windows target."""
import base64
import hashlib
import hmac
import os
import unicodedata

ALGORITHM = "pbkdf2_sha256"
DEFAULT_ITERATIONS = 600000
SALT_BYTES = 16
HASH_BYTES = 32
MIN_PASSWORD_LENGTH = 6
MAX_PASSWORD_LENGTH = 128
MAX_PASSWORD_UTF8_BYTES = 512


class PasswordPolicyError(ValueError):
    pass


def normalize_password(password):
    if not isinstance(password, str):
        raise PasswordPolicyError("رمز عبور باید متن باشد.")
    return unicodedata.normalize("NFC", password)


def validate_password(password, username=None):
    value = normalize_password(password)
    if len(value) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            "رمز عبور باید حداقل ۶ نویسه داشته باشد؛ استفاده از رمز طولانی‌تر و غیرقابل‌حدس توصیه می‌شود."
        )
    if len(value) > MAX_PASSWORD_LENGTH or len(value.encode("utf-8")) > MAX_PASSWORD_UTF8_BYTES:
        raise PasswordPolicyError("طول رمز عبور بیش از حد مجاز است.")
    if not value.strip():
        raise PasswordPolicyError("رمز عبور نمی‌تواند فقط شامل فاصله باشد.")
    if username and value.casefold() == str(username).casefold():
        raise PasswordPolicyError("رمز عبور نباید با نام کاربری یکسان باشد.")
    return value


def hash_password(password, iterations=DEFAULT_ITERATIONS, salt=None):
    value = normalize_password(password)
    if salt is None:
        salt = os.urandom(SALT_BYTES)
    if not isinstance(salt, bytes) or len(salt) < SALT_BYTES:
        raise ValueError("نمک رمز عبور نامعتبر است.")
    digest = hashlib.pbkdf2_hmac(
        "sha256", value.encode("utf-8"), salt, int(iterations), dklen=HASH_BYTES
    )
    salt_text = base64.urlsafe_b64encode(salt).decode("ascii").rstrip("=")
    digest_text = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return "{0}${1}${2}${3}".format(ALGORITHM, int(iterations), salt_text, digest_text)


def verify_password(password, encoded_hash):
    try:
        algorithm, iterations_text, salt_text, digest_text = encoded_hash.split("$", 3)
        iterations = int(iterations_text)
        if algorithm != ALGORITHM or iterations < 100000 or iterations > 2000000:
            return False
        salt = base64.urlsafe_b64decode(salt_text + "=" * (-len(salt_text) % 4))
        expected = base64.urlsafe_b64decode(digest_text + "=" * (-len(digest_text) % 4))
        value = normalize_password(password)
        actual = hashlib.pbkdf2_hmac("sha256", value.encode("utf-8"), salt, iterations, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except (AttributeError, TypeError, ValueError, UnicodeError):
        return False


def hash_recovery_code(code, salt):
    """Fast SHA-256 is appropriate here because codes have high random entropy."""
    normalized = "".join(str(code).upper().split()).replace("-", "")
    return hashlib.sha256(salt + normalized.encode("ascii")).hexdigest()
