"""Safe local-only adapter for the isolated Bale settings UI preview.

This adapter is created only by the ordinary Stage395 development-preview launcher.
It uses the separate DEV_TEST_DATA_STAGE395 database and delegates an explicit
allow-list of local database methods. A user-confirmed getMe check may persist a
validated token and bot identity in that isolated development database so the
connection state survives page changes; the UI never displays the full token.
Polling, message sending, and outbox processing remain blocked in ordinary preview.
The explicit RUN_RASME_BALE_LIVE_TEST launcher does not use this adapter; it has a
separate exact-profile/build-policy guard. This adapter must never be used by commercial builds.
"""

from rasme_shared_core.messaging import MessagingError, default_bale_sender


class DevelopmentBalePreviewOperationBlocked(RuntimeError):
    """Raised when a preview screen attempts a real Bale/network operation."""


class BaleSettingsDevelopmentPreviewService(object):
    """Expose local Bale UI/settings data while keeping external operations off."""

    is_development_preview = True

    _LOCAL_METHODS = frozenset((
        "get_settings",
        "get_event_flags", "set_event_flag",
        "get_approval_settings", "save_approval_settings",
        "list_approvals", "list_approval_followups", "list_approval_revisions",
        "list_approval_notifications",
        "get_customer_report_settings", "save_customer_report_settings",
        "list_customer_report_requests",
        "list_recipients", "add_recipient", "update_recipient",
        "set_recipient_active", "delete_recipient",
        "list_contacts", "set_contact_party", "unlink_contact",
        "list_outbox", "cancel", "retry", "enqueue", "enqueue_for_parties",
        "list_document_log",
    ))

    def __init__(self, service):
        self._service = service

    @staticmethod
    def _blocked(name):
        def call(*_args, **_kwargs):
            raise DevelopmentBalePreviewOperationBlocked(
                "این عملیات در پیش‌نمایش توسعه‌ای بله غیرفعال است؛ "
                "اتصال اینترنتی، همگام‌سازی و ارسال پیام انجام نمی‌شود."
            )
        call.__name__ = str(name or "blocked_bale_operation")
        return call

    def save_settings(self, enabled, token=None, allow_insecure_tls=None,
                      validated_bot_id=None, validated_bot_username=None):
        """Save non-secret local settings only; token entry is validated via getMe."""
        if token is not None and str(token).strip():
            raise DevelopmentBalePreviewOperationBlocked(
                "در پیش‌نمایش توسعه‌ای، توکن بله ذخیره یا آزمایش نمی‌شود. "
                "برای امنیت، از توکن واقعی استفاده نکنید."
            )
        return self._service.save_settings(
            enabled, token=None, allow_insecure_tls=allow_insecure_tls,
        )

    def test_connection(self, token_override=None, enabled=None, allow_insecure_tls=None):
        """Validate the bot and persist successful credentials only in the isolated dev DB.

        The wrapper is selected only when the explicit development-preview flag and
        exact DEV_TEST_DATA_STAGE395 profile are active. The underlying service saves
        a candidate only after getMe returns a valid bot identity. No message is sent.
        """
        candidate = str(token_override or "").strip()
        if candidate and (len(candidate) < 8 or any(char.isspace() for char in candidate)):
            raise MessagingError("فرمت توکن معتبر نیست؛ توکن را دقیقاً از بله کپی کنید.")
        if not candidate:
            settings = self._service.get_settings()
            if not settings.get("has_token"):
                raise MessagingError("توکنی در پروفایل آزمایشی ثبت نشده است؛ ابتدا توکن آزمایشی را وارد کنید.")
        return self._service.test_connection(
            token_override=candidate or None,
            enabled=enabled,
            allow_insecure_tls=allow_insecure_tls,
        )

    def test_connection_once(self, token_override=None, allow_insecure_tls=False):
        """Perform one getMe request without saving the supplied token or any result."""
        candidate = str(token_override or "").strip()
        if not candidate:
            raise MessagingError("ابتدا توکن آزمایشی ربات را وارد کنید.")
        if len(candidate) < 8 or any(char.isspace() for char in candidate):
            raise MessagingError("فرمت توکن معتبر نیست؛ توکن را دقیقاً از بله کپی کنید.")
        # Deliberately use the transport directly: BaleMessagingService.test_connection
        # validates and saves replacement tokens, which is not allowed in preview.
        result = default_bale_sender(
            candidate, "getMe", {}, allow_insecure=bool(allow_insecure_tls),
        ) or {}
        if not isinstance(result, dict) or not result.get("id"):
            raise MessagingError("پاسخ آزمایش اتصال ربات معتبر نیست؛ توکن ذخیره نشد.")
        username = str(result.get("username") or "").strip()
        return ("@" + username) if username else str(result.get("first_name") or "ربات")

    def clear_token(self):
        """Clear only the token/settings in the isolated test database."""
        return self._service.clear_token()

    def __getattr__(self, name):
        # Only the explicit local allow-list is delegated to the real service.
        if name in self._LOCAL_METHODS:
            return getattr(self._service, name)
        underlying = getattr(self._service, name, None)
        if callable(underlying):
            return self._blocked(name)
        if name == "database_path":
            return getattr(self._service, name)
        raise AttributeError(name)
