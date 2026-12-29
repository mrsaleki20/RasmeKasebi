"""One-time verification for party mobile numbers.

Legacy modes can use local providers. ``fixed_provider=True`` locks sender choice to
ALMAS's Safir bot. ``direct_safir_sender=True`` is a temporary compatibility option
used in Stage247 while there is no deployed HTTPS gateway; it sends via Safir from
the desktop and verifies against a salted local OTP hash. That mode is less secure
than server-side generation/verification and should be removed after gateway rollout.
Compatible with Python 3.8 and the Windows 7 legacy build.
"""
import hashlib
import hmac
import json
import secrets
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone


class PhoneVerificationError(ValueError):
    """Persian, user-displayable phone-verification error."""


def _utc_now():
    return datetime.now(timezone.utc)


def _stamp(value=None):
    return (value or _utc_now()).isoformat(timespec="seconds")


def _parse_stamp(value):
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _normalize_iran_mobile(value):
    from .messaging import normalize_phone
    return normalize_phone(value)


def _hash_code(code, salt):
    return hashlib.pbkdf2_hmac("sha256", str(code).encode("ascii"), salt, 80000).hex()


class PhoneVerificationService(object):
    """Rate-limited OTP service backed by a small SQLite table set."""

    CODE_TTL_SECONDS = 300
    RESEND_COOLDOWN_SECONDS = 60
    MAX_SENDS_PER_HOUR = 5
    MAX_VERIFY_ATTEMPTS = 5
    REQUEST_TIMEOUT_SECONDS = 15

    def __init__(self, database_path, sender=None, code_factory=None, clock=None, opener=None,
                 fixed_provider=False, direct_safir_sender=False):
        self.database_path = str(database_path)
        self._sender = sender
        self._opener = opener or urllib.request.urlopen
        self._code_factory = code_factory or (lambda: "{:06d}".format(secrets.randbelow(1000000)))
        self._clock = clock or _utc_now
        # The user-facing UI can never switch providers; OTP always uses the fixed
        # Almas Safir bot. Direct mode is a temporary client-side compatibility path.
        self.fixed_provider = bool(fixed_provider)
        # Temporary Stage247 compatibility mode: the desktop sends through the fixed
        # ALMAS Safir bot directly and stores a salted OTP hash locally. The stronger
        # server-side mode remains available by leaving this flag False.
        self.direct_safir_sender = bool(direct_safir_sender)
        self._initialize()

    def _connect(self):
        conn = sqlite3.connect(self.database_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def _initialize(self):
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS phone_verification_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS phone_verification_challenges (
                    id TEXT PRIMARY KEY,
                    party_id TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    code_salt BLOB NOT NULL,
                    code_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    sent_at TEXT NOT NULL DEFAULT '',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL CHECK(status IN ('pending','verified','expired','locked','failed')),
                    verified_at TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT '',
                    provider TEXT NOT NULL DEFAULT 'kavenegar'
                );
                CREATE TABLE IF NOT EXISTS phone_verification_party_preferences (
                    party_id TEXT PRIMARY KEY,
                    delivery_channel TEXT NOT NULL CHECK(delivery_channel IN ('bale','kavenegar')),
                    updated_at TEXT NOT NULL,
                    updated_by TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_phone_otp_party_phone
                    ON phone_verification_challenges(party_id, phone, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_phone_otp_phone_time
                    ON phone_verification_challenges(phone, created_at DESC);
            """)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(phone_verification_challenges)").fetchall()}
            if "provider" not in columns:
                conn.execute("ALTER TABLE phone_verification_challenges ADD COLUMN provider TEXT NOT NULL DEFAULT 'kavenegar'")
            # Scrub expired OTP bodies on startup too. If the application was
            # closed while an OTP was queued, its plaintext must not survive
            # indefinitely in the durable outbox.
            now_text = _stamp(self._clock().astimezone(timezone.utc))
            conn.execute(
                "UPDATE phone_verification_challenges SET status='expired',code_salt=x'',code_hash='' "
                "WHERE status='pending' AND expires_at<=?", (now_text,),
            )
            has_outbox = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messaging_outbox'"
            ).fetchone()
            if has_outbox and self.fixed_provider:
                # Commercial builds must not deliver historical local/Bale OTP jobs.
                # Cancel them atomically and erase plaintext from the durable outbox.
                legacy_ids = [row["id"] for row in conn.execute(
                    "SELECT id FROM phone_verification_challenges WHERE provider<>'safir_gateway' "
                    "AND status IN ('pending','locked')"
                ).fetchall()]
                conn.execute(
                    "UPDATE phone_verification_challenges SET status='expired',code_salt=x'',code_hash='' "
                    "WHERE provider<>'safir_gateway' AND status IN ('pending','locked')"
                )
                for legacy_id in legacy_ids:
                    conn.execute(
                        "UPDATE messaging_outbox SET status='cancelled',message_text='',last_error=? "
                        "WHERE category='otp' AND related_ref=? AND status IN ('pending','awaiting')",
                        ("مسیر قدیمی OTP غیرفعال شد؛ رمز فقط از ربات ثابت گروه تجاری الماس از طریق سفیر ارسال می‌شود.", str(legacy_id)),
                    )
            if has_outbox:
                expired_rows = conn.execute(
                    "SELECT id,related_ref FROM messaging_outbox WHERE category='otp' AND status='pending' "
                    "AND retry_until<>'' AND retry_until<=?", (now_text,),
                ).fetchall()
                conn.execute(
                    "UPDATE messaging_outbox SET status='failed',message_text='',last_error=? "
                    "WHERE category='otp' AND status='pending' AND retry_until<>'' AND retry_until<=?",
                    ("مهلت رمز به پایان رسیده است؛ رمز ذخیره‌شده پاک شد.", now_text),
                )
                for expired in expired_rows:
                    conn.execute(
                        "UPDATE phone_verification_challenges SET status='expired' WHERE id=? "
                        "AND status='pending' AND sent_at=''", (str(expired["related_ref"] or ""),),
                    )

    def _get(self, conn, key, default=""):
        row = conn.execute(
            "SELECT setting_value FROM phone_verification_settings WHERE setting_key=?", (key,)
        ).fetchone()
        return row[0] if row else default

    def _set(self, conn, key, value):
        conn.execute(
            "INSERT INTO phone_verification_settings(setting_key,setting_value) VALUES(?,?) "
            "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",
            (key, str(value or "")),
        )

    def get_settings(self):
        if self.fixed_provider:
            from .safir_otp_gateway import SafirOtpGatewayClient
            client = SafirOtpGatewayClient()
            configured = client.is_configured()
            return {
                "enabled": True,
                "configured": configured,
                "provider": "safir_gateway",
                "central_gateway": not bool(getattr(client, "direct_mode", False)),
                "direct_safir": bool(getattr(client, "direct_mode", False)),
                "has_api_key": False,
                "api_key_hint": "",
                "template": "",
            }
        with self._connect() as conn:
            api_key = self._get(conn, "kavenegar_api_key")
            template = self._get(conn, "kavenegar_template")
            enabled = self._get(conn, "enabled", "0") == "1"
        return {
            "enabled": enabled,
            "configured": bool(api_key and template and enabled),
            "has_api_key": bool(api_key),
            "api_key_hint": ("****" + api_key[-4:]) if len(api_key) >= 4 else ("****" if api_key else ""),
            "template": template,
        }

    def get_editable_settings(self):
        """Return settings for the protected manager-only settings dialog."""
        with self._connect() as conn:
            return {
                "enabled": self._get(conn, "enabled", "0") == "1",
                "api_key": self._get(conn, "kavenegar_api_key"),
                "template": self._get(conn, "kavenegar_template"),
            }

    def save_settings(self, api_key, template, enabled=True):
        api_key = str(api_key or "").strip()
        template = str(template or "").strip()
        if enabled and not api_key:
            raise PhoneVerificationError("کلید API کاوه‌نگار را وارد کنید.")
        if enabled and not template:
            raise PhoneVerificationError("نام الگوی تأیید پیامک را وارد کنید.")
        if len(api_key) > 512 or len(template) > 100:
            raise PhoneVerificationError("طول کلید یا نام الگوی پیامک معتبر نیست.")
        with self._connect() as conn:
            self._set(conn, "kavenegar_api_key", api_key)
            self._set(conn, "kavenegar_template", template)
            self._set(conn, "enabled", "1" if enabled else "0")

    def _send_via_kavenegar(self, api_key, template, phone, code):
        url = "https://api.kavenegar.com/v1/{}/verify/lookup.json".format(
            urllib.parse.quote(api_key, safe="")
        )
        # Kavenegar accepts the Iranian mobile format with the leading zero.
        params = urllib.parse.urlencode({
            "receptor": "0" + phone,
            "token": code,
            "template": template,
        })
        request = urllib.request.Request(
            url + "?" + params,
            headers={"Accept": "application/json", "User-Agent": "RasmeKasebi-PhoneVerify/1.0"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.REQUEST_TIMEOUT_SECONDS) as response:
                payload = json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            # Never include the request URL or API key in the displayed error.
            detail = ""
            try:
                body = json.loads(exc.read().decode("utf-8") or "{}")
                detail = ((body.get("return") or {}).get("message") or "")
            except Exception:
                pass
            raise PhoneVerificationError(
                "درگاه پیامک درخواست را نپذیرفت{}".format("؛ " + str(detail)[:180] if detail else "؛ کد HTTP {}".format(exc.code))
            )
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            safe_error = str(exc).replace(api_key, "[کلید API]").replace(code, "[رمز]")
            raise PhoneVerificationError("ارتباط با درگاه پیامک برقرار نشد: {}".format(safe_error[:180]))
        result = payload.get("return") or {}
        if int(result.get("status") or 0) != 200:
            raise PhoneVerificationError(
                "درگاه پیامک ارسال رمز را تأیید نکرد: {}".format(str(result.get("message") or "پاسخ نامعتبر")[:180])
            )
        return payload

    def get_party_delivery_channel(self, party_id):
        """Return the sender. Commercial builds use the fixed central Safir gateway."""
        party_id = str(party_id or "").strip()
        if self.fixed_provider:
            return "safir_gateway"
        if not party_id:
            return "bale"
        with self._connect() as conn:
            row = conn.execute(
                "SELECT delivery_channel FROM phone_verification_party_preferences WHERE party_id=?",
                (party_id,),
            ).fetchone()
        channel = str(row[0]) if row else "bale"
        return channel if channel in ("bale", "kavenegar") else "bale"

    def set_party_delivery_channel(self, party_id, channel, actor=""):
        """Legacy setting helper; fixed-provider builds cannot persist a sender change."""
        party_id = str(party_id or "").strip()
        channel = str(channel or "").strip().lower()
        if not party_id:
            raise PhoneVerificationError("ابتدا اطلاعات طرف حساب را ذخیره کنید.")
        if self.fixed_provider:
            # Invalidate outstanding codes issued by legacy channels and cancel any
            # corresponding durable local-Bale jobs. Nothing can fall back to those routes.
            with self._connect() as conn:
                legacy_ids = [row["id"] for row in conn.execute(
                    "SELECT id FROM phone_verification_challenges WHERE party_id=? "
                    "AND status IN ('pending','locked') AND provider<>'safir_gateway'", (party_id,),
                ).fetchall()]
                conn.execute(
                    "UPDATE phone_verification_challenges SET status='expired',code_salt=x'',code_hash='' "
                    "WHERE party_id=? AND status IN ('pending','locked') AND provider<>'safir_gateway'", (party_id,),
                )
                has_outbox = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messaging_outbox'"
                ).fetchone()
                if has_outbox:
                    for legacy_id in legacy_ids:
                        conn.execute(
                            "UPDATE messaging_outbox SET status='cancelled',message_text='',last_error=? "
                            "WHERE category='otp' AND related_ref=? AND status IN ('pending','awaiting')",
                            ("مسیر قدیمی OTP غیرفعال شد؛ رمز فقط از ربات ثابت گروه تجاری الماس از طریق سفیر ارسال می‌شود.", str(legacy_id)),
                        )
            return "safir_gateway"
        if channel not in ("bale", "kavenegar"):
            raise PhoneVerificationError("روش ارسال رمز معتبر نیست.")
        with self._connect() as conn:
            previous = conn.execute(
                "SELECT delivery_channel FROM phone_verification_party_preferences WHERE party_id=?",
                (party_id,),
            ).fetchone()
            previous_channel = str(previous[0]) if previous else "bale"
            if previous_channel != channel:
                # A code issued through the prior route must not remain usable
                # after the operator switches this party to the other channel.
                # Cancel unsent Bale OTP queue rows too, otherwise a queued retry
                # could send via Bale after SMS was selected for the party.
                has_outbox = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messaging_outbox'"
                ).fetchone()
                if previous_channel == "bale" and has_outbox:
                    pending_bale = conn.execute(
                        "SELECT id FROM phone_verification_challenges WHERE party_id=? "
                        "AND provider='bale' AND status='pending' AND sent_at=''", (party_id,),
                    ).fetchall()
                    for challenge in pending_bale:
                        conn.execute(
                            "UPDATE messaging_outbox SET status='cancelled',message_text='',last_error=? "
                            "WHERE category='otp' AND related_ref=? AND status IN ('pending','awaiting')",
                            ("روش ارسال شخص تغییر کرد؛ تلاش بله لغو شد.", str(challenge[0])),
                        )
                conn.execute(
                    "UPDATE phone_verification_challenges SET status='expired',code_salt=x'',code_hash='' "
                    "WHERE party_id=? AND status='pending'", (party_id,),
                )
            conn.execute(
                "INSERT INTO phone_verification_party_preferences(party_id,delivery_channel,updated_at,updated_by) "
                "VALUES(?,?,?,?) ON CONFLICT(party_id) DO UPDATE SET "
                "delivery_channel=excluded.delivery_channel,updated_at=excluded.updated_at,updated_by=excluded.updated_by",
                (party_id, channel, _stamp(self._clock().astimezone(timezone.utc)), str(actor or "")),
            )
        return channel

    def send_code(self, party_id, phone_value, actor="", provider="kavenegar", provider_settings=None,
                  provider_sender=None):
        party_id = str(party_id or "").strip()
        phone = _normalize_iran_mobile(phone_value)
        if not party_id:
            raise PhoneVerificationError("ابتدا اطلاعات طرف حساب را ذخیره کنید.")
        if not phone:
            raise PhoneVerificationError("شماره موبایل معتبر ایران وارد کنید.")
        provider = str(provider or "").strip().lower()
        allowed_providers = ("safir_gateway",) if self.fixed_provider else ("kavenegar", "bale")
        if provider not in allowed_providers:
            raise PhoneVerificationError(
                "مسیر ارسال رمز در رسم کاسبی ثابت است و قابل تغییر از پروندهٔ اشخاص نیست."
                if self.fixed_provider else "روش ارسال رمز معتبر نیست."
            )
        # In commercial fixed-provider mode, no per-party value or settings payload
        # can switch the sender. The service boundary rejects alternate senders.
        selected_provider = self.get_party_delivery_channel(party_id)
        if provider != selected_provider:
            raise PhoneVerificationError("مسیر ارسال رمز در این نسخه ثابت است و درخواست پذیرفته نشد.")
        if provider in ("bale", "safir_gateway") and not callable(provider_sender):
            raise PhoneVerificationError("درگاه مرکزی ارسال رمز در دسترس نیست.")
        now = self._clock().astimezone(timezone.utc)
        now_text = _stamp(now)
        with self._connect() as conn:
            api_key = self._get(conn, "kavenegar_api_key")
            template = self._get(conn, "kavenegar_template")
            enabled = self._get(conn, "enabled", "0") == "1"
            if provider == "kavenegar" and not (enabled and api_key and template):
                raise PhoneVerificationError(
                    "ارسال رمز از مسیر کاوه‌نگار آماده نیست؛ مدیر باید کلید API و الگوی تأیید حساب خود را در تنظیمات ثبت کند."
                )
            recent = conn.execute(
                "SELECT created_at,sent_at FROM phone_verification_challenges "
                "WHERE party_id=? AND phone=? ORDER BY created_at DESC LIMIT 1",
                (party_id, phone),
            ).fetchone()
            if recent:
                last_attempt = recent["sent_at"] or recent["created_at"]
                elapsed = (now - _parse_stamp(last_attempt)).total_seconds()
                if elapsed < self.RESEND_COOLDOWN_SECONDS:
                    remaining = max(1, int(self.RESEND_COOLDOWN_SECONDS - elapsed))
                    raise PhoneVerificationError("برای ارسال دوباره رمز، {} ثانیه صبر کنید.".format(remaining))
            hour_ago = _stamp(now - timedelta(hours=1))
            sends = conn.execute(
                "SELECT COUNT(*) FROM phone_verification_challenges WHERE phone=? AND created_at>=?",
                (phone, hour_ago),
            ).fetchone()[0]
            if int(sends) >= self.MAX_SENDS_PER_HOUR:
                raise PhoneVerificationError("سقف ارسال رمز برای این شماره در یک ساعت پر شده است؛ بعداً دوباره تلاش کنید.")

        if provider == "safir_gateway" and not self.direct_safir_sender:
            # In central-server mode the actual OTP exists only on the ALMAS server.
            # This placeholder must never be accepted by local verification.
            code = secrets.token_hex(16)
        else:
            code = str(self._code_factory())
            if len(code) != 6 or not code.isdigit():
                raise PhoneVerificationError("تولید رمز تأیید ناموفق بود.")
        salt = secrets.token_bytes(16)
        challenge_id = uuid.uuid4().hex
        expires_at = _stamp(now + timedelta(seconds=self.CODE_TTL_SECONDS))
        with self._connect() as conn:
            conn.execute(
                "UPDATE phone_verification_challenges SET status='expired',code_salt=x'',code_hash='' "
                "WHERE party_id=? AND status='pending'", (party_id,),
            )
            conn.execute(
                "INSERT INTO phone_verification_challenges(id,party_id,phone,code_salt,code_hash,created_at,expires_at,status,created_by,provider) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (challenge_id, party_id, phone, salt, _hash_code(code, salt), now_text,
                 expires_at, "pending", str(actor or ""), provider),
            )
        delivery_result = None
        try:
            if provider == "safir_gateway":
                if self.direct_safir_sender:
                    # Temporary Stage247 mode: send the same code whose salted hash
                    # was stored locally through the fixed Safir API.
                    delivery_result = provider_sender(
                        party_id, phone, code, challenge_id, str(actor or ""),
                    )
                else:
                    # Secure central mode sends only phone and challenge ID; the
                    # server generates and validates the real OTP.
                    delivery_result = provider_sender(
                        party_id, phone, challenge_id, str(actor or ""),
                    )
            elif provider == "bale":
                # Legacy queue behavior is retained only for older non-commercial use.
                delivery_result = provider_sender(
                    party_id, phone, code, challenge_id, str(actor or ""),
                )
            elif self._sender is not None:
                self._sender("0" + phone, code, template)
            else:
                self._send_via_kavenegar(api_key, template, phone, code)
        except Exception as exc:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE phone_verification_challenges SET status='failed',code_salt=x'',code_hash='' WHERE id=?", (challenge_id,)
                )
            if isinstance(exc, PhoneVerificationError):
                raise
            safe_error = str(exc)
            if api_key:
                safe_error = safe_error.replace(api_key, "[کلید API]")
            safe_error = safe_error.replace(code, "[رمز]")
            route = "سفیر بله و ربات مرکزی گروه تجاری الماس" if provider == "safir_gateway" else ("بله" if provider == "bale" else "پیامک")
            raise PhoneVerificationError("ارسال رمز از مسیر {} ناموفق بود: {}".format(route, safe_error[:180]))
        if provider == "bale" and isinstance(delivery_result, dict) and delivery_result.get("status") == "queued":
            return {
                "challenge_id": challenge_id,
                "phone": phone,
                "expires_in": self.CODE_TTL_SECONDS,
                "resend_after": self.RESEND_COOLDOWN_SECONDS,
                "provider": provider,
                "status": "queued",
                "next_attempt_at": delivery_result.get("next_attempt_at") or "",
            }
        sent_at = _stamp(self._clock().astimezone(timezone.utc))
        with self._connect() as conn:
            conn.execute(
                "UPDATE phone_verification_challenges SET sent_at=? WHERE id=? AND status='pending'",
                (sent_at, challenge_id),
            )
        return {
            "challenge_id": challenge_id,
            "phone": phone,
            "expires_in": self.CODE_TTL_SECONDS,
            "resend_after": self.RESEND_COOLDOWN_SECONDS,
            "provider": provider,
            "status": "sent",
        }

    def update_queued_delivery(self, challenge_id, status, sent_at=""):
        """Called by the Bale outbox when a queued OTP is sent or expires/fails."""
        challenge_id = str(challenge_id or "").strip()
        if not challenge_id:
            return False
        status = str(status or "").strip().lower()
        with self._connect() as conn:
            if status == "sent" and sent_at:
                conn.execute(
                    "UPDATE phone_verification_challenges SET sent_at=? WHERE id=? AND provider='bale' "
                    "AND status='pending' AND sent_at=''",
                    (str(sent_at), challenge_id),
                )
            elif status in ("failed", "cancelled"):
                conn.execute(
                    "UPDATE phone_verification_challenges SET status='failed' WHERE id=? AND provider='bale' "
                    "AND status='pending' AND sent_at=''", (challenge_id,),
                )
            elif status == "expired":
                conn.execute(
                    "UPDATE phone_verification_challenges SET status='expired' WHERE id=? AND provider='bale' "
                    "AND status='pending' AND sent_at=''", (challenge_id,),
                )
            else:
                return False
        return True

    def latest_verified_challenge_id(self, party_id, phone_value):
        """Return the central gateway request id for the exact saved and verified phone."""
        party_id = str(party_id or "").strip()
        phone = _normalize_iran_mobile(phone_value)
        if not party_id or not phone:
            return ""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM phone_verification_challenges WHERE party_id=? AND phone=? "
                "AND provider='safir_gateway' AND status='verified' AND verified_at<>'' "
                "ORDER BY created_at DESC LIMIT 1",
                (party_id, phone),
            ).fetchone()
        return str(row["id"] or "") if row else ""

    def verify_code(self, party_id, phone_value, code_value, provider_verifier=None):
        party_id = str(party_id or "").strip()
        phone = _normalize_iran_mobile(phone_value)
        code = "".join(ch for ch in str(code_value or "") if ch.isdigit())
        # Persian and Arabic-Indic numerals are normalized before this method
        # by the UI and again here for direct service callers.
        from .persian_text import to_standard_digits
        code = to_standard_digits(code)
        if not party_id or not phone:
            raise PhoneVerificationError("طرف حساب و شماره موبایل معتبر مشخص نشده‌اند.")
        if len(code) != 6 or not code.isdigit():
            raise PhoneVerificationError("رمز یک‌بارمصرف باید ۶ رقم باشد.")
        now = self._clock().astimezone(timezone.utc)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM phone_verification_challenges WHERE party_id=? AND phone=? "
                "AND status IN ('pending','locked') AND sent_at<>'' ORDER BY created_at DESC LIMIT 1",
                (party_id, phone),
            ).fetchone()
            if row is None:
                conn.rollback()
                raise PhoneVerificationError("رمز فعالی برای این شماره پیدا نشد؛ ابتدا رمز جدید درخواست کنید.")
            if row["status"] == "locked" or int(row["attempts"]) >= self.MAX_VERIFY_ATTEMPTS:
                conn.rollback()
                raise PhoneVerificationError("تعداد تلاش‌های واردکردن رمز بیش از حد مجاز است؛ رمز جدید درخواست کنید.")
            if now > _parse_stamp(row["expires_at"]):
                conn.execute(
                    "UPDATE phone_verification_challenges SET status='expired',code_salt=x'',code_hash='' WHERE id=?",
                    (row["id"],),
                )
                conn.commit()
                raise PhoneVerificationError("اعتبار رمز پایان یافته است؛ رمز جدید درخواست کنید.")
            if int(row["attempts"]) >= self.MAX_VERIFY_ATTEMPTS:
                conn.execute("UPDATE phone_verification_challenges SET status='locked' WHERE id=?", (row["id"],))
                conn.commit()
                raise PhoneVerificationError("تعداد تلاش‌های واردکردن رمز بیش از حد مجاز است؛ رمز جدید درخواست کنید.")
            if str(row["provider"] or "") == "safir_gateway" and not self.direct_safir_sender:
                # In server mode a central challenge is never verified against a
                # desktop placeholder hash. A remote verifier is mandatory. Commit
                # the SQLite lock before the HTTPS round trip.
                if not self.fixed_provider or not callable(provider_verifier):
                    conn.rollback()
                    raise PhoneVerificationError(
                        "اعتبارسنجی این رمز فقط از طریق درگاه مرکزی سفیر انجام می‌شود."
                    )
                challenge_id = str(row["id"])
                current_attempts = int(row["attempts"] or 0)
                conn.commit()
                try:
                    remote_result = provider_verifier(phone, code, challenge_id) or {}
                except Exception as exc:
                    attempts = current_attempts + 1
                    new_status = "locked" if attempts >= self.MAX_VERIFY_ATTEMPTS else "pending"
                    with self._connect() as update_conn:
                        update_conn.execute(
                            "UPDATE phone_verification_challenges SET attempts=?,status=? "
                            "WHERE id=? AND status='pending'",
                            (attempts, new_status, challenge_id),
                        )
                    if isinstance(exc, PhoneVerificationError):
                        raise
                    safe_message = str(exc or "اعتبارسنجی مرکزی ناموفق بود.")
                    raise PhoneVerificationError(safe_message[:220])
                verified_at = str(remote_result.get("verified_at") or _stamp(now))
                with self._connect() as update_conn:
                    update_conn.execute(
                        "UPDATE phone_verification_challenges SET status='verified',verified_at=?,"
                        "code_salt=x'',code_hash='',attempts=? WHERE id=? AND status='pending'",
                        (verified_at, current_attempts, challenge_id),
                    )
                return {"party_id": party_id, "phone": phone, "verified_at": verified_at}
            expected = str(row["code_hash"])
            actual = _hash_code(code, row["code_salt"])
            if not hmac.compare_digest(expected, actual):
                attempts = int(row["attempts"]) + 1
                status = "locked" if attempts >= self.MAX_VERIFY_ATTEMPTS else "pending"
                conn.execute(
                    "UPDATE phone_verification_challenges SET attempts=?,status=? WHERE id=?",
                    (attempts, status, row["id"]),
                )
                conn.commit()
                remaining = max(0, self.MAX_VERIFY_ATTEMPTS - attempts)
                raise PhoneVerificationError(
                    "رمز واردشده صحیح نیست؛ {} فرصت باقی مانده است.".format(remaining)
                )
            verified_at = _stamp(now)
            conn.execute(
                "UPDATE phone_verification_challenges SET status='verified',verified_at=? WHERE id=?",
                (verified_at, row["id"]),
            )
            conn.commit()
        return {"party_id": party_id, "phone": phone, "verified_at": verified_at}
