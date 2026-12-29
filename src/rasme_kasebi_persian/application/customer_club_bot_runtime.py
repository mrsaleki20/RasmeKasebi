# -*- coding: utf-8 -*-
"""Independent runtime for the customer-club Bale bot.

The bot has its own protected token file and messaging SQLite store; it never
reuses the notification bot's contacts, invitation codes, queue or update cursor.
"""
import os
from pathlib import Path

from rasme_shared_core.messaging import BaleMessagingService
from rasme_shared_core.licensing import ModuleGatedServiceProxy
from rasme_kasebi_persian.ui.customer_bale_module import CustomerBaleBotConfigStore


class CustomerClubBotRuntime(object):
    """Keep the customer-club bot distinct and dynamically license-gated."""

    def __init__(self, data_directory, module_access_policy, sender=None):
        self.data_directory = os.path.abspath(str(data_directory or "")) if data_directory else ""
        self.module_access_policy = module_access_policy
        self.config_store = CustomerBaleBotConfigStore(self.data_directory)
        database_path = str(Path(self.data_directory) / "customer_club_messaging.sqlite3")
        self.core_service = BaleMessagingService(
            database_path, sender=sender, external_token_provider=self._active_token,
            customer_club_mode=True,
        )
        self.broker_notification_service = None
        self.messaging_service = ModuleGatedServiceProxy(
            self.core_service, "customer_club", module_access_policy,
        )
        self.refresh_config()

    def _allowed(self, action="view"):
        policy = self.module_access_policy
        if policy is None:
            return False
        try:
            return bool(policy.allows_purchased_module("customer_club", action))
        except Exception:
            return False

    def _load_settings(self):
        try:
            return dict(self.config_store.load() or {})
        except Exception:
            return {"enabled": False, "bot_token": "", "bot_username": "", "bot_name": "", "bot_id": ""}

    def _active_token(self):
        settings = self._load_settings()
        token = str(settings.get("bot_token") or "").strip()
        username = str(settings.get("bot_username") or "").strip().lstrip("@")
        bot_id = str(settings.get("bot_id") or "").strip()
        if not (settings.get("enabled") and token and bot_id and username and self._allowed("write")):
            return ""
        return token

    def public_settings(self):
        """Settings suitable for UI display; the actual token is never returned."""
        settings = self._load_settings()
        token = str(settings.get("bot_token") or "").strip()
        username = str(settings.get("bot_username") or "").strip().lstrip("@")
        bot_id = str(settings.get("bot_id") or "").strip()
        licensed = self._allowed("view")
        write_allowed = self._allowed("write")
        active = bool(
            licensed and write_allowed and settings.get("enabled")
            and token and bot_id and username
        )
        return {
            "enabled": bool(settings.get("enabled")),
            "has_token": bool(token),
            "bot_username": username if bot_id else "",
            "bot_name": str(settings.get("bot_name") or "") if bot_id else "",
            "bot_id": bot_id,
            "licensed": bool(licensed),
            "write_allowed": bool(write_allowed),
            "active": bool(active),
        }

    def refresh_config(self):
        """Publish non-secret bot identity and active state to its private store."""
        settings = self._load_settings()
        token = str(settings.get("bot_token") or "").strip()
        bot_id = str(settings.get("bot_id") or "").strip()
        username = str(settings.get("bot_username") or "").strip().lstrip("@")
        ready = bool(settings.get("enabled") and token and bot_id and username)
        self.core_service.configure_external_bot(ready, bot_id=bot_id, bot_username=username)
        self.refresh_message_settings()
        return self.public_settings()

    def refresh_message_settings(self):
        """Apply manager-editable first-link welcome copy only to the club bot.

        With the extended welcome disabled, retain a short connection confirmation
        so a customer is never left unsure whether phone verification succeeded.
        The notification bot uses its own messaging service and is not affected.
        """
        from rasme_shared_core.customer_club_auto_messages import CustomerClubAutoMessagesStore

        try:
            settings = CustomerClubAutoMessagesStore(self.data_directory).load()
            welcome = dict(
                settings.get("system_messages", {}).get("welcome_after_link", {}) or {}
            )
            if welcome.get("enabled"):
                self.core_service.invite_linked_text = str(welcome.get("message_template") or "").strip()
            else:
                self.core_service.invite_linked_text = (
                    "اتصال حساب باشگاه مشتریان با موفقیت انجام شد."
                )
            return True
        except Exception:
            # Keep the built-in club welcome if settings are malformed/unreadable.
            return False


    def process_broker_notifications(self, limit=50):
        service = getattr(self, "broker_notification_service", None)
        if service is None:
            return {"queued": 0, "pending": 0, "skipped": 0, "errors": 0}
        return service.process_pending(limit=limit)

    def attach_self_service(self, party_service, sales_service, install_invoice_hook=True,
                            accounting_service=None, inventory_service=None,
                            consignment_service=None, purchase_service=None, actor_user_id="system"):
        """Attach self-service and manager-controlled goal notices to this bot.

        ``install_invoice_hook`` is disabled in the headless read-only worker,
        which uses the same service for periodic scans but should not wrap an
        invoice API that it never calls.
        """
        from rasme_kasebi_persian.application.customer_club_self_service import CustomerClubSelfService
        from rasme_kasebi_persian.application.customer_club_goal_notifications import (
            CustomerClubGoalNotificationService,
        )
        # The report handler must be created against this bot's own messaging DB.
        # Never borrow the notification bot's handler/contacts/update cursor.
        report_handler = None
        try:
            from rasme_kasebi_persian.application.customer_reports import BaleCustomerReportsService
            report_handler = BaleCustomerReportsService(
                self.core_service, party_service, accounting_service,
                inventory_service=inventory_service, consignment_service=consignment_service,
                sales_service=sales_service, purchase_service=purchase_service,
                storage_directory=Path(self.data_directory) / "exports" / "bale_club_reports",
            )
        except Exception:
            # Keep the customer-club self-service path usable if optional report
            # readers are unavailable. A report request will be rejected clearly.
            report_handler = None
        handler = CustomerClubSelfService(
            self.data_directory, self.core_service, party_service, sales_service,
            report_handler=report_handler, accounting_service=accounting_service,
            actor_user_id=actor_user_id,
        )
        self.core_service.set_customer_report_handler(handler)
        self.self_service_handler = handler
        self.customer_reports_service = report_handler
        # Goal messages use this bot's independent licensed outbox. Invoice
        # confirmation remains the authoritative trigger in the desktop app;
        # the same service is also scanned periodically by the headless worker.
        self.goal_notification_service = CustomerClubGoalNotificationService(
            self.data_directory, self.messaging_service, party_service, sales_service,
        )
        from rasme_kasebi_persian.application.customer_club_auto_notifications import (
            CustomerClubAutoNotificationService,
        )
        self.auto_messages_service = CustomerClubAutoNotificationService(
            self.data_directory, self.messaging_service, party_service, sales_service,
        )
        from rasme_kasebi_persian.application.customer_club_broker_notifications import (
            CustomerClubBrokerNotificationService,
        )
        self.broker_notification_service = CustomerClubBrokerNotificationService(
            self.data_directory, sales_service, party_service, self.core_service,
        )
        if install_invoice_hook:
            self.goal_notification_service.install(sales_service)
        return handler
