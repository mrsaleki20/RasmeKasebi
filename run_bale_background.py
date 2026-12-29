# -*- coding: utf-8 -*-
"""Headless Bale customer-report worker for Rasme Kasebi.

Runs in the logged-in Windows user's session so it can use the same local profile
and signed license as the desktop application. It does not open a Tk window.
"""
from __future__ import print_function

import logging
from logging.handlers import RotatingFileHandler
import os
import re
from pathlib import Path
import signal
import sys
import time
import traceback

ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

STOP = False


def _enable_explicit_developer_live_test():
    """Permit live bot traffic only for the exact isolated profile in a development build."""
    args = list(sys.argv[1:])
    if "--developer-live-bots" not in args:
        return
    try:
        profile_index = args.index("--profile-dir") + 1
        requested_profile = Path(args[profile_index]).expanduser().resolve()
    except (ValueError, IndexError):
        raise SystemExit("--developer-live-bots requires --profile-dir DEV_TEST_DATA_STAGE395")
    expected_profile = (ROOT / "DEV_TEST_DATA_STAGE395").resolve()
    if os.path.normcase(str(requested_profile)) != os.path.normcase(str(expected_profile)):
        raise SystemExit("Developer live-bot traffic is permitted only for this project's DEV_TEST_DATA_STAGE395 profile")
    os.environ["RASME_KASEBI_DATA_DIR"] = str(expected_profile)
    os.environ["RASME_BACKGROUND_ALLOW_PROFILE_OVERRIDE"] = "1"
    os.environ["RASME_DEVELOPMENT_UI_PREVIEW_ALL_MODULES"] = "1"
    os.environ["RASME_DEVELOPMENT_BALE_LIVE_TEST"] = "1"
    try:
        from rasme_kasebi_persian.build_policy import (
            BUILD_CHANNEL, DEVELOPMENT_UI_PREVIEW_ALL_MODULES, DEVELOPMENT_BALE_LIVE_TEST,
        )
    except Exception as exc:
        raise SystemExit("Could not load live-test build policy: {}".format(type(exc).__name__))
    if BUILD_CHANNEL != "development" or not DEVELOPMENT_UI_PREVIEW_ALL_MODULES or not DEVELOPMENT_BALE_LIVE_TEST:
        raise SystemExit("Live bot test refused: this is not the isolated development build/profile")


# Parse the opt-in before any build-policy constants are imported by worker code.
_enable_explicit_developer_live_test()


def _data_directory():
    # The standard desktop launcher deliberately clears RASME_KASEBI_DATA_DIR
    # so the released application always uses the per-user production profile.
    # A scheduled task can inherit a stale user environment override, though;
    # only permit that override for explicit, isolated support/test launches.
    explicit = str(os.environ.get("RASME_KASEBI_DATA_DIR") or "").strip()
    allow_override = str(os.environ.get("RASME_BACKGROUND_ALLOW_PROFILE_OVERRIDE") or "").strip() == "1"
    if explicit and allow_override:
        return Path(explicit).expanduser().resolve()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if not base:
            base = str(Path.home() / "AppData" / "Local")
        return Path(base) / "ALMAS GROUP" / "Rasme Kasebi" / "data"
    base = os.environ.get("XDG_DATA_HOME")
    return (Path(base) if base else Path.home() / ".local" / "share") / "rasme-kasebi"


def _distribution_version():
    """Read the packaged source version without consulting user data."""
    try:
        value = (ROOT / "VERSION.txt").read_text(encoding="utf-8").strip()
        return value or "unknown"
    except Exception:
        return "unknown"


def _requested_task_version():
    """Read the optional scheduler version marker used to refresh old tasks."""
    try:
        args = list(sys.argv[1:])
        for index, value in enumerate(args[:-1]):
            if value == "--worker-version":
                return str(args[index + 1] or "unknown")
    except Exception:
        pass
    return "unspecified"


def _configure_logging(data_dir):
    log_dir = data_dir / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "bale_background.log"
    except Exception:
        log_path = Path(os.environ.get("TEMP") or os.getcwd()) / "RasmeKasebi_Bale_Background.log"
    logger = logging.getLogger("rasme.bale.background")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        try:
            handler = RotatingFileHandler(str(log_path), maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        except TypeError:  # Python 3.8 supports encoding; keep a safe fallback for unusual builds.
            handler = RotatingFileHandler(str(log_path), maxBytes=1_000_000, backupCount=3)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    logger.info("Worker started; package_version=%s; task_version=%s; python=%s; executable=%s",
                _distribution_version(), _requested_task_version(), sys.version.split()[0], sys.executable)
    logger.info("Worker paths: script_root=%s; cwd=%s; effective_data_profile=%s",
                ROOT, os.getcwd(), data_dir)
    env_profile = str(os.environ.get("RASME_KASEBI_DATA_DIR") or "").strip()
    if env_profile and str(Path(env_profile).expanduser().resolve()) != str(data_dir.resolve()):
        logger.warning("Ignored inherited RASME_KASEBI_DATA_DIR override because it may differ from the desktop production profile")
    return logger


def _record_club_delivery_diagnostics(logger, auto_notifier, result):
    """Record outbox diagnostics when the loaded service supports the hook.

    Diagnostic persistence must never interrupt the independent delivery worker.
    This also protects installations where an older module copy is still loaded.
    """
    recorder = getattr(auto_notifier, "record_outbox_delivery", None) if auto_notifier is not None else None
    if not callable(recorder):
        logger.debug("Customer-club outbox diagnostics hook unavailable; delivery processing continues")
        return False
    try:
        recorder(result)
        return True
    except Exception as exc:
        logger.debug("Customer-club outbox diagnostics skipped (%s)", type(exc).__name__)
        return False


def _license_policy(data_dir):
    from rasme_shared_core.licensing import DeviceIdentity, LicenseService, LicenseStore, ModuleAccessPolicy
    from rasme_kasebi_persian.build_policy import (
        BUILD_CHANNEL, PRODUCT_ID, LICENSE_ENFORCEMENT_ENABLED, LICENSE_PUBLIC_KEY,
        DEVELOPMENT_INDEPENDENT_MODULES_OPEN, DEVELOPMENT_TEST_MODULES,
        DEVELOPMENT_BALE_LIVE_TEST,
    )
    device = DeviceIdentity.fingerprint(PRODUCT_ID)
    runtime_public_key = LICENSE_PUBLIC_KEY
    if BUILD_CHANNEL == "development":
        try:
            from rasme_shared_core.issuer_key_bridge import resolve_license_public_key
            runtime_public_key = resolve_license_public_key(LICENSE_PUBLIC_KEY, BUILD_CHANNEL)
        except Exception:
            pass
    service = LicenseService(
        PRODUCT_ID, device, LicenseStore(str(data_dir / "product_license.json")),
        public_key=runtime_public_key,
        enforcement_enabled=LICENSE_ENFORCEMENT_ENABLED,
        development_independent_modules_open=DEVELOPMENT_INDEPENDENT_MODULES_OPEN,
    )
    return ModuleAccessPolicy(
        service, enforcement_enabled=LICENSE_ENFORCEMENT_ENABLED,
        development_independent_modules_open=DEVELOPMENT_INDEPENDENT_MODULES_OPEN,
        strict_signed_modules=("almas_connect", "bale", "identity_verification", "cheque_inquiry", "customer_club"),
        # Match the desktop policy: the local-module whitelist is limited by
        # build_policy.py. Explicit live-test access is separate and isolated.
        development_test_modules=DEVELOPMENT_TEST_MODULES,
        development_live_bale_test=DEVELOPMENT_BALE_LIVE_TEST,
    )


def _build_runtime(data_dir, logger):
    """Open the same local ledgers used by the desktop UI; never seed or replace data."""
    from rasme_shared_core.identity import IdentityService
    from rasme_shared_core.financial_setup import FinancialSetupDatabase, FinancialSetupService
    from rasme_shared_core.accounting import AccountingDatabase, AccountingService
    from rasme_shared_core.parties import PartyDatabase, PartyService
    from rasme_shared_core.catalogs import CatalogDatabase, CatalogService
    from rasme_shared_core.inventory import InventoryDatabase, InventoryService
    from rasme_shared_core.consignments import ConsignmentDatabase, ConsignmentService
    from rasme_shared_core.purchases import PurchaseDatabase, PurchaseService
    from rasme_shared_core.sales import SalesDatabase, SalesService
    from rasme_shared_core.messaging import BaleMessagingService
    from rasme_kasebi_persian.application.customer_reports import BaleCustomerReportsService

    now = IdentityService._timestamp()
    finance_db = FinancialSetupDatabase(str(data_dir / "finance.sqlite3"))
    finance_db.initialize(now)
    finance_service = FinancialSetupService(finance_db)

    party_db = PartyDatabase(str(data_dir / "parties.sqlite3"))
    party_db.initialize(now)
    party_service = PartyService(party_db)

    accounting_db = AccountingDatabase(str(data_dir / "accounting.sqlite3"))
    accounting_db.initialize(now)
    accounting_service = AccountingService(
        accounting_db, party_service=party_service, financial_setup_service=finance_service,
    )

    catalog_db = CatalogDatabase(str(data_dir / "catalogs.sqlite3"))
    catalog_db.initialize(now)
    catalog_service = CatalogService(catalog_db)

    inventory_db = InventoryDatabase(str(data_dir / "inventory.sqlite3"))
    inventory_db.initialize(now)
    inventory_service = InventoryService(inventory_db, catalog_service.numbering)

    consignment_db = ConsignmentDatabase(str(data_dir / "consignments.sqlite3"))
    consignment_db.initialize(now)
    consignment_service = ConsignmentService(
        consignment_db, party_service, catalog_service, catalog_service.numbering,
        inventory_service=inventory_service,
    )

    purchase_db = PurchaseDatabase(str(data_dir / "purchases.sqlite3"))
    purchase_db.initialize(now)
    purchase_service = PurchaseService(
        purchase_db, party_service, catalog_service, inventory_service,
        catalog_service.numbering, finance_service,
    )

    sales_db = SalesDatabase(str(data_dir / "sales.sqlite3"))
    sales_db.initialize(now)
    sales_service = SalesService(
        sales_db, party_service, catalog_service, inventory_service,
        catalog_service.numbering, finance_service,
    )

    messaging = BaleMessagingService(str(data_dir / "messaging.sqlite3"))
    reports = BaleCustomerReportsService(
        messaging, party_service, accounting_service,
        inventory_service=inventory_service,
        consignment_service=consignment_service,
        sales_service=sales_service,
        purchase_service=purchase_service,
        storage_directory=data_dir / "exports" / "bale_reports",
    )
    from rasme_kasebi_persian.application.customer_club_broker_notifications import (
        NotificationBotBrokerNotificationService,
    )
    messaging.broker_notification_service = NotificationBotBrokerNotificationService(
        str(data_dir), sales_service, party_service, messaging,
    )
    # The cheque register is optional in older profiles. Never create an empty
    # cheque database from the worker; attach reminder scheduling only when the
    # desktop application has already initialized the real store.
    cheque_db = None
    cheque_path = data_dir / "cheques.sqlite3"
    if cheque_path.is_file():
        try:
            from rasme_shared_core.cheques import ChequeDatabase, ChequeService
            from rasme_kasebi_persian.application.event_notifications import ChequeDueReminderService
            cheque_db = ChequeDatabase(str(cheque_path))
            cheque_db.initialize(now)
            cheque_service = ChequeService(cheque_db)
            messaging.cheque_due_reminder_service = ChequeDueReminderService(
                messaging, party_service, cheque_service,
            )
            # Keep a closeable handle with this runtime so it can be released
            # cleanly if the signed Bale entitlement is suspended.
            messaging.cheque_due_reminder_database = cheque_db
            logger.info("Incoming-cheque due reminder service initialized; schedule=5/3/1 days at 08:00 local time")
        except Exception as exc:
            if cheque_db is not None:
                try:
                    cheque_db.close()
                except Exception:
                    pass
            logger.warning("Cheque reminder service unavailable; notification bot remains usable (%s): %s",
                           type(exc).__name__, _safe_error_summary(exc))
    else:
        logger.info("Cheque reminder service not attached because cheques.sqlite3 is not initialized in this profile")
    logger.info("Headless notification-bot message/report and broker-notification services initialized")
    return messaging, reports


def _build_customer_club_runtime(data_dir, logger, policy, sender=None):
    """Build the independently licensed club-bot sender for background retries.

    This runtime reads its own protected bot token and SQLite outbox. It never
    reuses the notification bot's token, contacts, update cursor, or queue.
    """
    from rasme_kasebi_persian.application.customer_club_bot_runtime import CustomerClubBotRuntime
    runtime = CustomerClubBotRuntime(str(data_dir), policy, sender=sender)
    logger.info("Independent customer-club bot runtime initialized; token values are never logged")
    return runtime


def _build_customer_club_read_services(data_dir, logger):
    """Build isolated readers and the accounting writer needed for club rewards/reports.

    Only already-required profile stores are opened and initialized; this function
    never seeds/overwrites operational records. Each service is wired to the same
    profile DBs as the desktop app, but the club bot still keeps its own messaging DB.
    """
    from rasme_shared_core.identity import IdentityService
    from rasme_shared_core.financial_setup import FinancialSetupDatabase, FinancialSetupService
    from rasme_shared_core.accounting import AccountingDatabase, AccountingService
    from rasme_shared_core.parties import PartyDatabase, PartyService
    from rasme_shared_core.catalogs import CatalogDatabase, CatalogService
    from rasme_shared_core.inventory import InventoryDatabase, InventoryService
    from rasme_shared_core.consignments import ConsignmentDatabase, ConsignmentService
    from rasme_shared_core.purchases import PurchaseDatabase, PurchaseService
    from rasme_shared_core.sales import SalesDatabase, SalesService

    now = IdentityService._timestamp()
    finance_db = FinancialSetupDatabase(str(data_dir / "finance.sqlite3"))
    finance_db.initialize(now)
    finance_service = FinancialSetupService(finance_db)

    party_db = PartyDatabase(str(data_dir / "parties.sqlite3"))
    party_db.initialize(now)
    party_service = PartyService(party_db)

    accounting_db = AccountingDatabase(str(data_dir / "accounting.sqlite3"))
    accounting_db.initialize(now)
    accounting_service = AccountingService(
        accounting_db, party_service=party_service, financial_setup_service=finance_service,
    )

    catalog_db = CatalogDatabase(str(data_dir / "catalogs.sqlite3"))
    catalog_db.initialize(now)
    catalog_service = CatalogService(catalog_db)

    inventory_db = InventoryDatabase(str(data_dir / "inventory.sqlite3"))
    inventory_db.initialize(now)
    inventory_service = InventoryService(inventory_db, catalog_service.numbering)

    consignment_db = ConsignmentDatabase(str(data_dir / "consignments.sqlite3"))
    consignment_db.initialize(now)
    consignment_service = ConsignmentService(
        consignment_db, party_service, catalog_service, catalog_service.numbering,
        inventory_service=inventory_service,
    )

    purchase_db = PurchaseDatabase(str(data_dir / "purchases.sqlite3"))
    purchase_db.initialize(now)
    purchase_service = PurchaseService(
        purchase_db, party_service, catalog_service, inventory_service,
        catalog_service.numbering, finance_service,
    )

    sales_db = SalesDatabase(str(data_dir / "sales.sqlite3"))
    sales_db.initialize(now)
    sales_service = SalesService(
        sales_db, party_service, catalog_service, inventory_service,
        catalog_service.numbering, finance_service,
    )
    logger.info("Customer-club self-service and reports readers initialized; purchase-credit rewards have accounting writer")
    return party_service, sales_service, accounting_service, inventory_service, consignment_service, purchase_service


def _required_database_names():
    """Return only core profile stores needed before any paid bot is activated.

    Each messaging database belongs to its own independently licensed module.
    Missing/unpurchased bot storage must never block the other bot from starting
    when its own signed entitlement arrives; the corresponding runtime creates
    its store only when that module is licensed and initialized.
    """
    return (
        "identity.sqlite3", "finance.sqlite3", "parties.sqlite3", "accounting.sqlite3",
        "catalogs.sqlite3", "inventory.sqlite3", "consignments.sqlite3",
        "purchases.sqlite3", "sales.sqlite3",
    )


def _all_required_databases_exist(data_dir):
    # Don't create a new empty data profile from the background task.
    return all((data_dir / name).is_file() for name in _required_database_names())


def _log_profile_diagnostics(data_dir, logger):
    """Log safe profile/path diagnostics; never print tokens or user message bodies."""
    try:
        if os.name == "nt":
            base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
            if not base:
                base = str(Path.home() / "AppData" / "Local")
            desktop_profile = (Path(base) / "ALMAS GROUP" / "Rasme Kasebi" / "data").resolve()
        else:
            base = os.environ.get("XDG_DATA_HOME")
            desktop_profile = ((Path(base) if base else Path.home() / ".local" / "share") / "rasme-kasebi").resolve()
        logger.info("Desktop default profile=%s; background profile=%s; paths_match=%s",
                    desktop_profile, data_dir.resolve(), desktop_profile == data_dir.resolve())
        missing = [name for name in _required_database_names() if not (data_dir / name).is_file()]
        if missing:
            logger.warning("Required profile databases are missing: %s", ", ".join(missing))
        else:
            sizes = []
            for name in _required_database_names():
                try:
                    sizes.append("{}:{} bytes".format(name, (data_dir / name).stat().st_size))
                except OSError:
                    sizes.append("{}:stat-unavailable".format(name))
            logger.info("Required core profile databases present: %s", "; ".join(sizes))
            optional_stores = []
            for name in ("messaging.sqlite3", "customer_club_messaging.sqlite3"):
                path = data_dir / name
                try:
                    optional_stores.append("{}:{}".format(name, "present" if path.is_file() else "not-created-yet"))
                except OSError:
                    optional_stores.append("{}:unavailable".format(name))
            logger.info("Independent optional bot stores: %s; a missing store does not block the other licensed bot",
                        "; ".join(optional_stores))
    except Exception as exc:
        logger.warning("Profile diagnostics failed (%s): %s", type(exc).__name__, _safe_error_summary(exc))


def _set_stop(*_args):
    global STOP
    STOP = True


def _safe_error_summary(exc):
    """Keep diagnostics useful without writing tokens, phone numbers, or message bodies."""
    message = str(exc or type(exc).__name__)
    message = re.sub(r"\b\d{5,}:[A-Za-z0-9_-]{20,}\b", "[token-redacted]", message)
    message = re.sub(r"(?<!\d)\+?\d[\d\s().-]{7,}\d(?!\d)", "[number-redacted]", message)
    message = " ".join(message.split())
    return (message or type(exc).__name__)[:240]


def _refresh_customer_club_runtime(runtime):
    """Refresh the club bot config saved by the desktop UI into its worker DB.

    Unlike the notification bot, the customer-club bot keeps its protected token
    in a separate per-user JSON settings file. If the manager enables/replaces
    the club bot after this worker has started, `public_settings()` alone is not
    enough: the messaging DB's enabled flag and bot identity would stay stale.
    Re-publish the validated configuration before polling/sending.
    """
    settings = runtime.refresh_config() or {}
    core_service = getattr(runtime, "core_service", None)
    enabled_check = getattr(core_service, "is_sending_enabled", None)
    service_enabled = bool(enabled_check()) if callable(enabled_check) else False
    return dict(settings), service_enabled


def _close_notification_runtime(runtime, logger=None):
    """Close optional read handles owned by one notification runtime."""
    try:
        messaging = runtime[0] if runtime else None
        database = getattr(messaging, "cheque_due_reminder_database", None) if messaging else None
        if database is not None:
            database.close()
            messaging.cheque_due_reminder_database = None
            messaging.cheque_due_reminder_service = None
    except Exception as exc:
        if logger is not None:
            logger.debug("Optional cheque reminder database close failed (%s)", type(exc).__name__)


def main():
    data_dir = _data_directory()
    try:
        from rasme_shared_core.diagnostics import install_process_diagnostics
        diagnostic_path = install_process_diagnostics(str(data_dir))
    except Exception:
        diagnostic_path = ""
    logger = _configure_logging(data_dir)
    if diagnostic_path:
        logger.info("Application-wide background diagnostic log: %s", diagnostic_path)
    _log_profile_diagnostics(data_dir, logger)
    try:
        signal.signal(signal.SIGINT, _set_stop)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _set_stop)
    except Exception:
        pass

    runtime = None
    club_runtime = None
    club_party_service = None
    club_sales_service = None
    club_accounting_service = None
    club_inventory_service = None
    club_consignment_service = None
    club_purchase_service = None
    worker_lock = None
    last_state = None
    last_state_log = 0
    last_poll_error = None
    last_poll_error_log = 0
    last_club_poll = 0
    last_club_poll_error = None
    last_club_poll_error_log = 0
    # The notification bot stores its settings in messaging.sqlite3, while the
    # independently licensed club bot stores its protected token and enabled
    # switch in customer_bale_bot.json. The latter must be re-published to the
    # club messaging store after the desktop UI changes it, even when the UI is
    # closed. Refresh periodically rather than relying only on worker startup.
    last_club_config_refresh = 0
    last_club_config_refresh_error = None
    last_club_config_refresh_error_log = 0
    last_club_runtime_state = None
    last_outbox_scan = 0
    last_schedule_scan = 0
    last_club_goal_notification_scan = 0
    last_heartbeat = 0
    last_blocked_log = 0

    try:
        while not STOP:
            try:
                if not _all_required_databases_exist(data_dir):
                    now = time.time()
                    if now - last_state_log > 300:
                        missing = [name for name in _required_database_names() if not (data_dir / name).is_file()]
                        logger.info("Waiting for the initialized desktop profile; path=%s; missing_databases=%s",
                                    data_dir, ", ".join(missing) or "unknown")
                        last_state_log = now
                    time.sleep(15)
                    continue

                # One headless worker owns both independently licensed bot queues.
                if worker_lock is None:
                    from rasme_shared_core.messaging import _acquire_process_file_lock
                    worker_lock = _acquire_process_file_lock(str(data_dir / "bale_background_worker.lock"))
                    if worker_lock is None:
                        logger.info("Another Bale background worker already owns this profile; duplicate process will exit")
                        # A live worker owns this profile. Exit instead of leaving a second
                        # Python process waiting indefinitely (notably when a Startup
                        # fallback and an app-launch attempt happen in the same session).
                        return 0
                    logger.info("Background worker acquired the single-instance lock")

                policy = _license_policy(data_dir)
                bale_allowed = bool(policy.allows_purchased_module("bale", "write"))
                club_allowed = bool(policy.allows_purchased_module("customer_club", "write"))
                if not bale_allowed and runtime is not None:
                    _close_notification_runtime(runtime, logger)
                    runtime = None
                    logger.info("Notification-bot services suspended because its signed module entitlement is not active; stored settings and queue are preserved")
                if not club_allowed and club_runtime is not None:
                    club_runtime = None
                    club_party_service = None
                    club_sales_service = None
                    club_accounting_service = None
                    club_inventory_service = None
                    club_consignment_service = None
                    club_purchase_service = None
                    logger.info("Customer-club services suspended because its signed module entitlement is not active; stored settings and queue are preserved")

                if not bale_allowed and not club_allowed:
                    runtime = None
                    club_runtime = None
                    club_party_service = None
                    club_sales_service = None
                    club_accounting_service = None
                    club_inventory_service = None
                    club_consignment_service = None
                    club_purchase_service = None
                    now = time.time()
                    if now - last_blocked_log >= 60 or last_state != (False, False, False, False, False, False):
                        logger.info("Background service supervisor is installed and waiting for signed module entitlements; both bots remain inactive until individually licensed")
                        last_blocked_log = now
                        last_state = (False, False, False, False, False, False)
                    # No reinstall or manual restart is needed after a license is received.
                    # Re-evaluate the signed grants quickly while no module is licensed.
                    time.sleep(5)
                    continue

                if bale_allowed and runtime is None:
                    logger.info("Initializing notification-bot services against profile=%s; messaging_db=%s",
                                data_dir, data_dir / "messaging.sqlite3")
                    runtime = _build_runtime(data_dir, logger)
                if club_allowed and club_runtime is None:
                    logger.info("Initializing customer-club outbox worker against profile=%s; messaging_db=%s",
                                data_dir, data_dir / "customer_club_messaging.sqlite3")
                    club_runtime = _build_customer_club_runtime(data_dir, logger, policy)
                    (club_party_service, club_sales_service, club_accounting_service,
                     club_inventory_service, club_consignment_service,
                     club_purchase_service) = _build_customer_club_read_services(data_dir, logger)
                    club_runtime.attach_self_service(
                        club_party_service, club_sales_service, install_invoice_hook=False,
                        accounting_service=club_accounting_service,
                        inventory_service=club_inventory_service,
                        consignment_service=club_consignment_service,
                        purchase_service=club_purchase_service,
                        actor_user_id="system",
                    )
                    logger.info("Customer-club incoming menu handler attached to the independent bot")

                messaging, reports = runtime if runtime is not None else (None, None)
                sender_enabled = False
                token_configured = False
                customer_reports_enabled = False
                if bale_allowed and messaging is not None:
                    try:
                        public_settings = messaging.get_settings()
                        sender_enabled = bool(public_settings.get("enabled"))
                        token_configured = bool(public_settings.get("has_token"))
                        customer_reports_enabled = bool(messaging.has_customer_reports_enabled())
                    except Exception as exc:
                        logger.warning("Notification-bot settings unavailable (%s): %s",
                                       type(exc).__name__, _safe_error_summary(exc))

                club_active = False
                club_core_sending_enabled = False
                if club_allowed and club_runtime is not None:
                    try:
                        # Read the profile config each cycle, but only write it to the
                        # messaging DB when public settings or the internal enabled
                        # switch changed, or as a 30-second heartbeat. This catches
                        # UI-side changes while avoiding unnecessary SQLite writes.
                        club_public_settings = club_runtime.public_settings()
                        club_core_sending_enabled = bool(
                            club_runtime.core_service.is_sending_enabled()
                        )
                        observed_club_state = (
                            bool(club_public_settings.get("licensed")),
                            bool(club_public_settings.get("enabled")),
                            bool(club_public_settings.get("has_token")),
                            bool(club_public_settings.get("active")),
                            club_core_sending_enabled,
                            str(club_public_settings.get("bot_id") or ""),
                            str(club_public_settings.get("bot_username") or ""),
                        )
                        refresh_now = time.monotonic()
                        if (observed_club_state != last_club_runtime_state
                                or refresh_now - last_club_config_refresh >= 30):
                            refreshed_settings, refreshed_sender_enabled = _refresh_customer_club_runtime(
                                club_runtime
                            )
                            last_club_config_refresh_error = None
                            last_club_config_refresh = refresh_now
                            club_public_settings = club_runtime.public_settings()
                            club_core_sending_enabled = bool(refreshed_sender_enabled)
                            club_active = bool(club_public_settings.get("active"))
                            refreshed_club_state = (
                                bool(club_public_settings.get("licensed")),
                                bool(club_public_settings.get("enabled")),
                                bool(club_public_settings.get("has_token")),
                                club_active,
                                club_core_sending_enabled,
                                str(club_public_settings.get("bot_id") or ""),
                                str(club_public_settings.get("bot_username") or ""),
                            )
                            if refreshed_club_state != last_club_runtime_state:
                                logger.info(
                                    "Customer-club runtime configuration refreshed: licensed=%s settings_enabled=%s token_configured=%s bot_active=%s outbox_enabled=%s",
                                    refreshed_club_state[0], refreshed_club_state[1],
                                    refreshed_club_state[2], refreshed_club_state[3],
                                    refreshed_club_state[4],
                                )
                            last_club_runtime_state = refreshed_club_state
                        else:
                            club_active = bool(club_public_settings.get("active"))
                        if club_active and not club_core_sending_enabled:
                            logger.warning(
                                "Customer-club bot is configured as active but its outbox service is not enabled; runtime configuration will be refreshed automatically"
                            )
                    except Exception as exc:
                        error_summary = _safe_error_summary(exc)
                        error_key = type(exc).__name__ + ":" + error_summary
                        refresh_error_now = time.monotonic()
                        if (error_key != last_club_config_refresh_error
                                or refresh_error_now - last_club_config_refresh_error_log >= 60):
                            logger.warning("Customer-club runtime configuration unavailable (%s): %s",
                                           type(exc).__name__, error_summary)
                            last_club_config_refresh_error = error_key
                            last_club_config_refresh_error_log = refresh_error_now

                state = (bale_allowed, sender_enabled, token_configured, customer_reports_enabled,
                         club_allowed, club_active)
                now = time.time()
                if state != last_state:
                    logger.info(
                        "Background readiness changed: notification_license=%s notification_sender_enabled=%s notification_token_configured=%s scheduled_reports=%s customer_club_license=%s customer_club_bot_active=%s",
                        "active" if bale_allowed else "inactive", sender_enabled, token_configured,
                        customer_reports_enabled, "active" if club_allowed else "inactive", club_active,
                    )
                    last_state = state
                    last_state_log = now

                # Poll the notification bot's input stream with its own cursor.
                # The customer-club stream is polled separately below.
                if bale_allowed and messaging is not None and sender_enabled and token_configured:
                    try:
                        result = messaging.sync_updates()
                        last_poll_error = None
                        if result.get("updates_seen"):
                            logger.info("Incoming notification-bot updates processed: %s", result.get("updates_seen"))
                    except Exception as exc:
                        error_summary = _safe_error_summary(exc)
                        error_key = type(exc).__name__ + ":" + error_summary
                        now = time.time()
                        if error_key != last_poll_error or now - last_poll_error_log >= 60:
                            logger.warning("Notification-bot incoming polling unavailable (%s): %s",
                                           type(exc).__name__, error_summary)
                            if type(exc).__name__ == "MessagingWebhookConflict":
                                logger.warning("The notification bot has an active webhook but this installation uses polling. Remove the webhook from settings without dropping pending updates.")
                            last_poll_error = error_key
                            last_poll_error_log = now
                elif bale_allowed and (not sender_enabled or not token_configured):
                    if now - last_blocked_log >= 60:
                        logger.info("Notification-bot polling is paused by settings: sender_enabled=%s token_configured=%s; customer-club queue remains independent", sender_enabled, token_configured)
                        last_blocked_log = now

                # The customer-club bot has a separate token, database, cursor and
                # getUpdates stream. Keep inbound self-service alive when the desktop
                # application is closed; never remove a webhook automatically.
                if (club_allowed and club_active and club_runtime is not None
                        and policy.allows_purchased_module("customer_club", "write")
                        and now - last_club_poll >= 3):
                    last_club_poll = now
                    try:
                        club_result = club_runtime.core_service.sync_updates()
                        last_club_poll_error = None
                        if club_result.get("updates_seen"):
                            logger.info("Incoming customer-club updates processed: %s",
                                        club_result.get("updates_seen"))
                    except Exception as exc:
                        error_summary = _safe_error_summary(exc)
                        error_key = type(exc).__name__ + ":" + error_summary
                        now = time.time()
                        if error_key != last_club_poll_error or now - last_club_poll_error_log >= 60:
                            logger.warning("Customer-club incoming polling unavailable (%s): %s",
                                           type(exc).__name__, error_summary)
                            if type(exc).__name__ == "MessagingWebhookConflict":
                                logger.warning("The customer-club bot has an active webhook while this installation uses polling; no webhook was removed automatically.")
                            last_club_poll_error = error_key
                            last_club_poll_error_log = now

                # Process each bot's outbox independently, only under that bot's own
                # signed license and active settings. Cross-process SQLite locks keep
                # the GUI worker and this headless worker from sending duplicates.
                now = time.time()
                if now - last_outbox_scan >= 5:
                    last_outbox_scan = now
                    if bale_allowed and messaging is not None:
                        try:
                            if messaging.is_sending_enabled():
                                broker_dispatcher = getattr(messaging, "broker_notification_service", None)
                                if broker_dispatcher is not None:
                                    broker_result = broker_dispatcher.process_pending(limit=50)
                                    if broker_result.get("queued"):
                                        logger.info("Notification-bot broker notices: newly_queued=%s",
                                                    broker_result.get("queued", 0))
                                delivery = messaging.process_outbox(limit=20, sync_updates=False)
                                if delivery.get("sent") or delivery.get("failed") or delivery.get("retried"):
                                    logger.info("Notification-bot outbox pass: sent=%s failed=%s retried=%s",
                                                delivery.get("sent", 0), delivery.get("failed", 0),
                                                delivery.get("retried", 0))
                        except Exception as exc:
                            error_summary = _safe_error_summary(exc)
                            if now - last_state_log >= 60:
                                logger.warning("Notification-bot outbox pass deferred (%s): %s",
                                               type(exc).__name__, error_summary)
                                last_state_log = now
                    if club_allowed and club_runtime is not None:
                        try:
                            club_service = club_runtime.messaging_service
                            if club_service.is_sending_enabled():
                                delivery = club_service.process_outbox(limit=20, sync_updates=False)
                                auto_notifier = getattr(club_runtime, "auto_messages_service", None)
                                _record_club_delivery_diagnostics(logger, auto_notifier, delivery)
                                if delivery.get("sent") or delivery.get("failed") or delivery.get("retried"):
                                    logger.info("Customer-club outbox pass: sent=%s failed=%s retried=%s",
                                                delivery.get("sent", 0), delivery.get("failed", 0),
                                                delivery.get("retried", 0))
                            elif club_active:
                                logger.warning(
                                    "Customer-club bot is configured as active but its outbox service is not enabled; runtime configuration will be refreshed automatically"
                                )
                        except Exception as exc:
                            auto_notifier = getattr(club_runtime, "auto_messages_service", None) if club_runtime else None
                            _record_club_delivery_diagnostics(logger, auto_notifier, {"worker_error": True})
                            error_summary = _safe_error_summary(exc)
                            if now - last_state_log >= 60:
                                logger.warning("Customer-club outbox pass deferred (%s): %s",
                                               type(exc).__name__, error_summary)
                                last_state_log = now

                if now - last_schedule_scan >= 60:
                    last_schedule_scan = now
                    if bale_allowed and messaging is not None:
                        try:
                            if messaging.is_sending_enabled() and policy.allows_purchased_module("bale", "write"):
                                if reports is not None:
                                    reports.process_due_schedules()
                                cheque_reminders = getattr(messaging, "cheque_due_reminder_service", None)
                                if cheque_reminders is not None:
                                    reminder_result = cheque_reminders.process_due()
                                    if reminder_result.get("queued") or reminder_result.get("errors"):
                                        logger.info(
                                            "Incoming-cheque reminder scan: status=%s queued=%s already_queued=%s not_linked=%s skipped=%s errors=%s error_kind=%s",
                                            reminder_result.get("status", "unknown"),
                                            reminder_result.get("queued", 0),
                                            reminder_result.get("already_queued", 0),
                                            reminder_result.get("not_linked", 0),
                                            reminder_result.get("skipped", 0),
                                            reminder_result.get("errors", 0),
                                            reminder_result.get("error_kind", ""),
                                        )
                        except Exception as exc:
                            logger.warning("Notification-bot scheduled report/cheque reminder scan deferred (%s): %s",
                                           type(exc).__name__, _safe_error_summary(exc))

                # Customer-club goal notices are independently controlled by the
                # manager and processed only under the club module's own licence.
                # This periodic pass supports goal completion/re-link cases even
                # when no new invoice is confirmed during that minute.
                if (now - last_club_goal_notification_scan >= 60 and club_allowed
                        and club_active and club_runtime is not None
                        and policy.allows_purchased_module("customer_club", "write")):
                    last_club_goal_notification_scan = now
                    try:
                        goal_notifier = getattr(club_runtime, "goal_notification_service", None)
                        if goal_notifier is not None:
                            goal_result = goal_notifier.process_due_notifications()
                            if goal_result.get("queued"):
                                logger.info(
                                    "Customer-club goal notification scan: newly_queued=%s",
                                    goal_result.get("queued", 0),
                                )
                        auto_notifier = getattr(club_runtime, "auto_messages_service", None)
                        if auto_notifier is not None:
                            auto_result = auto_notifier.process_due_notifications()
                            if auto_result.get("queued"):
                                logger.info(
                                    "Customer-club automatic event messages: newly_queued=%s",
                                    auto_result.get("queued", 0),
                                )
                        broker_notifier = getattr(club_runtime, "broker_notification_service", None)
                        if broker_notifier is not None:
                            broker_result = broker_notifier.process_pending(limit=50)
                            if broker_result.get("queued"):
                                logger.info(
                                    "Customer-club broker commission notifications: newly_queued=%s",
                                    broker_result.get("queued", 0),
                                )
                    except Exception as exc:
                        logger.warning("Customer-club goal notification scan deferred (%s): %s",
                                       type(exc).__name__, _safe_error_summary(exc))

                if now - last_heartbeat >= 300:
                    logger.info("Background heartbeat: notification_license=%s sender_enabled=%s token_configured=%s customer_club_license=%s customer_club_bot_active=%s",
                                bool(bale_allowed), sender_enabled, token_configured,
                                bool(club_allowed), club_active)
                    last_heartbeat = now
                time.sleep(1)
            except KeyboardInterrupt:
                break
            except Exception as exc:
                logger.error("Worker cycle failed (%s); retrying safely: %s",
                             type(exc).__name__, _safe_error_summary(exc))
                logger.debug("Worker traceback:\n%s", traceback.format_exc())
                time.sleep(10)
    finally:
        if runtime is not None:
            _close_notification_runtime(runtime, logger)
        if worker_lock is not None:
            try:
                from rasme_shared_core.messaging import _release_process_file_lock
                _release_process_file_lock(worker_lock)
            except Exception:
                pass
        logger.info("Worker stopped")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
