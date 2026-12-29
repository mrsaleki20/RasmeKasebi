"""Application startup, authentication, session and screen orchestration."""
import os
import sys
import time
import sqlite3
import traceback
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tkinter import messagebox

from rasme_kasebi_persian import __version__
from rasme_kasebi_persian.ui.auth_screens import (
    ChangePasswordScreen, InitialOwnerSetupScreen, LoginScreen,
    LoginBackupRestoreScreen, RecoveryCodesScreen, RecoveryScreen,
)
from rasme_kasebi_persian.ui.main_window import RasmeKasebiWindow
from rasme_kasebi_persian.ui.business_profile_screen import BusinessProfileScreen
from rasme_kasebi_persian.ui.financial_setup_screen import FinancialSetupScreen
from rasme_kasebi_persian.ui.login_preferences import LoginPreferences
from rasme_kasebi_persian.ui.print_preferences import configure_print_settings_store
from rasme_kasebi_persian.ui.persian_input import install_global_persian_input
from rasme_kasebi_persian.ui.rtl_layout import install_global_rtl_layout
from rasme_kasebi_persian.ui.kodkhoda_layout import install_global_mousewheel_scrolling
from rasme_kasebi_persian.ui.ui_standard import install_ui_standard
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.consignment_dashboard_data import ConsignmentDashboardDataSource
from rasme_shared_core.business_profile_store import BusinessProfileDatabase, BusinessProfileService
from rasme_shared_core.financial_setup import FinancialSetupDatabase, FinancialSetupService
from rasme_shared_core.accounting import AccountingDatabase, AccountingService
from rasme_shared_core.cheques import ChequeDatabase, ChequeService
from rasme_shared_core.parties import PartyDatabase, PartyService
from rasme_shared_core.catalogs import CatalogDatabase, CatalogService
from rasme_shared_core.consignments import ConsignmentDatabase, ConsignmentService
from rasme_shared_core.inventory import InventoryDatabase, InventoryService
from rasme_shared_core.purchases import PurchaseDatabase, PurchaseService
from rasme_shared_core.sales import SalesDatabase, SalesService
from rasme_shared_core.sample_dispatch import SampleDispatchService
from rasme_shared_core.search_trace import trace
from rasme_shared_core.automatic_backup import AutomaticBackupManager
from rasme_shared_core.audit_trail import AuditTrailService
from rasme_shared_core.diagnostics import configure_diagnostics, install_tk_diagnostics, log_event
from rasme_shared_core.persian_text import to_persian_digits
from rasme_shared_core.identity import IdentityDatabase, IdentityService
from rasme_shared_core.identity.permissions import ALL_PERMISSION_CODES
from rasme_shared_core.identity.service import AuthenticationError
from rasme_shared_core.licensing import (
    DeviceIdentity, LicenseService, LicenseStore, ModuleAccessPolicy,
    ModuleGatedServiceProxy,
)
from rasme_kasebi_persian.feature_flags import BALE_TEST_ACCESS_ENABLED
from rasme_kasebi_persian.build_policy import (
    BUILD_CHANNEL, PRODUCT_ID, LICENSE_ENFORCEMENT_ENABLED, LICENSE_PUBLIC_KEY,
    DEVELOPMENT_INDEPENDENT_MODULES_OPEN, DEVELOPMENT_TEST_MODULES,
    DEVELOPMENT_UI_PREVIEW_ALL_MODULES, DEVELOPMENT_ALL_MODULES_OPEN,
    DEVELOPMENT_OWNER_FULL_ACCESS, DEVELOPMENT_BALE_LIVE_TEST,
)


SESSION_MONITOR_MS = 5000
ACTIVITY_THROTTLE_SECONDS = 20


def _open_readonly_sqlite_connection(database):
    """Open a separate read-only SQLite connection for UI dependency checks."""
    path = getattr(database, "path", None)
    if not path or str(path) == ":memory:":
        return None
    try:
        uri = Path(os.path.abspath(str(path))).as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=20, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA busy_timeout=20000")
        return connection
    except (OSError, sqlite3.Error, ValueError):
        return None


def _startup_diagnostic_path():
    """Return the same log destination used by the Windows launcher."""
    configured = os.environ.get("RASME_STARTUP_LOG")
    if configured:
        return configured
    temp_dir = os.environ.get("TEMP") or os.environ.get("TMP") or os.getcwd()
    return os.path.join(temp_dir, "RasmeKasebi_Startup_Diagnostics.txt")


def _append_startup_diagnostic(message):
    """Append a safe technical diagnostic without recording business data."""
    path = _startup_diagnostic_path()
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n[ApplicationController] {}\n".format(message))
        return path
    except Exception:
        fallback = os.path.join(os.getcwd(), "STARTUP_DIAGNOSTICS.txt")
        try:
            with open(fallback, "a", encoding="utf-8") as handle:
                handle.write("\n[ApplicationController] {}\n".format(message))
            return fallback
        except Exception:
            return ""


def initialize_optional_cheque_services(database_path, now_text=None):
    """Initialize the cheque register without making it a hard app-startup dependency.

    If the cheque database is locked, damaged, inaccessible, or has a newer
    schema, preserve it untouched and return an unavailable service state.
    Cash/bank and non-cheque parts of the application can then still open.
    """
    database = None
    try:
        database = ChequeDatabase(database_path)
        database.initialize(now_text or IdentityService._timestamp())
        return database, ChequeService(database), ""
    except Exception:
        detail = traceback.format_exc()
        if database is not None:
            try:
                database.close()
            except Exception:
                pass
        return None, None, detail


def seed_packaged_clean_databases(data_directory, package_root=None):
    """Install bundled empty databases on a genuinely fresh first run.

    Existing user databases are never overwritten. The seed databases live in
    the extracted application folder under CLEAN_DATABASE and are copied only
    when the destination has no SQLite database files at all.
    """
    data_path = Path(data_directory)
    data_path.mkdir(parents=True, exist_ok=True)

    # Be deliberately conservative: any recognizable SQLite database, WAL/SHM
    # sidecar, or known application database filename means this is NOT a fresh
    # profile. Never seed a clean set into a partially populated user directory.
    database_patterns = ("*.sqlite3", "*.sqlite", "*.db", "*-wal", "*-shm")
    existing = []
    for pattern in database_patterns:
        existing.extend(path for path in data_path.glob(pattern) if path.is_file())
    known_database_names = (
        "identity", "accounting", "business", "catalogs", "cheques",
        "consignments", "finance", "inventory", "messaging", "parties",
        "purchases", "sales", "attachments",
    )
    existing_names = {path.name.lower() for path in existing}
    for name in known_database_names:
        for suffix in ("", ".sqlite3", ".sqlite", ".db", "-wal", "-shm"):
            candidate = name + suffix
            if candidate.lower() in existing_names:
                break
            candidate_path = data_path / candidate
            if candidate_path.is_file():
                existing.append(candidate_path)
                existing_names.add(candidate.lower())
                break
    if existing:
        return {"seeded": False, "count": 0, "reason": "existing_databases", "existing_count": len(existing)}

    if package_root is None:
        # app_controller.py -> application -> rasme_kasebi_persian -> src -> app root
        package_root = Path(__file__).resolve().parents[3]
    seed_directory = Path(package_root) / "CLEAN_DATABASE"
    if not seed_directory.is_dir():
        return {"seeded": False, "count": 0, "reason": "seed_directory_missing"}

    seed_files = sorted(path for path in seed_directory.glob("*.sqlite3") if path.is_file())
    if not seed_files:
        return {"seeded": False, "count": 0, "reason": "seed_files_missing"}

    staging = Path(tempfile.mkdtemp(prefix=".rasme-clean-db-seed-", dir=str(data_path)))
    copied = []
    try:
        # Stage every file before publishing any of them, so a copy/read error
        # cannot leave a half-copied set as the apparent first-run database.
        for source in seed_files:
            target = staging / source.name
            shutil.copy2(str(source), str(target))
            copied.append(target)
        for staged in copied:
            destination = data_path / staged.name
            try:
                # A hard-link publishes the fully copied SQLite file atomically
                # and fails rather than replacing a file created by another run.
                os.link(str(staged), str(destination))
            except FileExistsError:
                continue
            except OSError:
                # Some Windows volumes (for example FAT variants) do not support
                # hard links; use exclusive creation so an existing file is never
                # truncated or overwritten.
                try:
                    with open(str(destination), "xb") as target, open(str(staged), "rb") as source:
                        shutil.copyfileobj(source, target)
                except FileExistsError:
                    continue
    finally:
        shutil.rmtree(str(staging), ignore_errors=True)

    installed = sum(1 for source in seed_files if (data_path / source.name).is_file())
    return {"seeded": installed > 0, "count": installed, "reason": "installed"}


def default_identity_database_path():
    """Return a per-user writable data path, outside the program directory.

    RASME_KASEBI_DATA_DIR is an explicit profile override for isolated testing
    and support sessions.  All application databases and profile files are
    stored beside identity.sqlite3, so setting this variable redirects the
    complete data profile without moving or touching the normal user profile.
    """
    isolated_data_directory = str(os.environ.get("RASME_KASEBI_DATA_DIR") or "").strip()
    if isolated_data_directory:
        return str((Path(isolated_data_directory).expanduser().resolve()) / "identity.sqlite3")
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if not base:
            base = str(Path.home() / "AppData" / "Local")
        return str(Path(base) / "ALMAS GROUP" / "Rasme Kasebi" / "data" / "identity.sqlite3")
    base = os.environ.get("XDG_DATA_HOME")
    if base:
        root = Path(base)
    else:
        root = Path.home() / ".local" / "share"
    return str(root / "rasme-kasebi" / "identity.sqlite3")


def maximize_root_window(root):
    """Open the application maximized; keep centered child screens within it."""
    try:
        root.state("zoomed")
        root.update_idletasks()
        if root.winfo_width() > 1:
            return
    except Exception:
        pass
    try:
        root.attributes("-zoomed", True)
        root.update_idletasks()
        if root.winfo_width() > 1:
            return
    except Exception:
        pass
    try:
        root.update_idletasks()
        sw = max(960, int(root.winfo_screenwidth()))
        sh = max(700, int(root.winfo_screenheight()))
        root.geometry("{}x{}+0+0".format(sw, sh))
    except Exception:
        root.geometry("1280x800+0+0")


class ApplicationController(object):
    """Coordinates first-run owner setup, login, recovery and the desktop shell."""

    def __init__(self, root, font_family="Vazirmatn", database_path=None,
                 password_iterations=None, dashboard_data_source=None):
        self.root = root
        install_global_rtl_layout(self.root)
        self.font_family = font_family
        raw_database_path = str(database_path or default_identity_database_path())
        # Normalize caller-supplied profile paths once. A relative path otherwise
        # points to a different database if Windows starts the program from a
        # different working directory (shortcut vs. command prompt).
        self.database_path = (raw_database_path if raw_database_path == ":memory:"
                              else str(Path(raw_database_path).expanduser().resolve()))
        self.dashboard_data_source = dashboard_data_source
        self.data_directory = str(Path(self.database_path).parent)
        # A transfer lock is terminal for this machine. Check it before opening
        # business databases, applying pending restore jobs, or showing setup/login
        # screens. A damaged/unreadable state is fail-closed as well.
        try:
            from rasme_shared_core.license_transfer import read_transfer_state
            startup_transfer_state = read_transfer_state(self.data_directory)
        except Exception as exc:
            startup_transfer_state = {"transfer_id": "نامشخص", "error": type(exc).__name__}
        if startup_transfer_state:
            try:
                messagebox.showwarning(
                    "این نصب برای انتقال قفل شده است",
                    "این رایانه قبلاً وارد فرایند انتقال مجوز شده یا وضعیت امنیتی آن قابل تأیید نیست. "
                    "برای جلوگیری از استفاده از مجوز قبلی، هیچ بخش برنامه باز نمی‌شود.\n\n"
                    "شناسهٔ پیگیری: {}\n\nبرای ادامه، باید مجوز جایگزین روی رایانهٔ مقصد صادر و نصب شود. "
                    "نسخهٔ پشتیبان حسابداری همچنان جداگانه و روی رایانهٔ دارای مجوز قابل بازیابی است.".format(
                        startup_transfer_state.get("transfer_id", "—")
                    ),
                    parent=self.root,
                )
            finally:
                try:
                    self.root.after(50, self.root.destroy)
                except Exception:
                    try:
                        self.root.destroy()
                    except Exception:
                        pass
            self._closed = True
            return
        diagnostic_path = configure_diagnostics(self.data_directory)
        install_tk_diagnostics(self.root, self.data_directory)
        log_event("application", "profile_diagnostics_ready", source="application_controller")
        _append_startup_diagnostic("Application-wide diagnostic log: {}".format(
            diagnostic_path or "unavailable"))
        # A verified restore is applied before any SQLite service opens its files.
        # The user explicitly confirms restoration from the backup screen; the
        # running process then exits, and the next launch performs the swap.
        from rasme_shared_core import backup as backup_core
        try:
            self.restore_result = backup_core.apply_pending_restore(self.data_directory)
            if self.restore_result.get("restored"):
                messagebox.showinfo(
                    "بازیابی اطلاعات انجام شد",
                    "اطلاعات با موفقیت بازیابی شد.\n"
                    "پایگاه‌های داده: {}\nفایل‌های ضمیمه: {}\n\n"
                    "نسخهٔ احتیاطی اطلاعات قبلی در مسیر زیر نگهداری شده است:\n{}".format(
                        to_persian_digits(self.restore_result.get("databases", 0)),
                        to_persian_digits(self.restore_result.get("attachments", 0)),
                        self.restore_result.get("safety_backup", "ثبت نشده")),
                    parent=self.root,
                )
        except Exception as exc:
            self.restore_result = {"restored": False, "error": str(exc)}
            messagebox.showerror(
                "بازیابی اطلاعات کامل نشد",
                "برنامه نتوانست نسخهٔ پشتیبان آماده‌شده را بازیابی کند.\n"
                "نسخهٔ قبلی حفظ شده است؛ پیش از ادامه، پوشهٔ پشتیبان را بررسی کنید.\n\n{}".format(exc),
                parent=self.root,
            )
        # A clean first install is ready to run immediately: copy the bundled
        # schema-only databases into the per-user data folder. Never touch an
        # existing database set, and do not seed while a restore is in error.
        if not self.restore_result.get("error"):
            try:
                seed_result = seed_packaged_clean_databases(self.data_directory)
                if seed_result.get("seeded"):
                    _append_startup_diagnostic(
                        "Installed {} bundled clean database files for first run.".format(
                            seed_result.get("count", 0))
                    )
            except Exception:
                _append_startup_diagnostic(
                    "Bundled clean database seeding failed; existing data was not intentionally replaced.\n{}".format(
                        traceback.format_exc())
                )
                raise
        configure_print_settings_store(self.data_directory)
        self.device_fingerprint = DeviceIdentity.fingerprint(PRODUCT_ID)
        runtime_license_public_key = LICENSE_PUBLIC_KEY
        # Commercial builds pin the issuer's public-only key ring inside the
        # packaged application. The release builder creates this file from
        # the issuer manager's local public_keyring.json; operators never
        # install or select key rings on customer computers. The legacy key
        # remains available for older PKCS#1 licenses.
        try:
            from rasme_kasebi_persian.issuer_trust import LICENSE_PUBLIC_KEYRING
            if isinstance(LICENSE_PUBLIC_KEYRING, dict) and LICENSE_PUBLIC_KEYRING.get("keys"):
                runtime_license_public_key = dict(LICENSE_PUBLIC_KEYRING)
                runtime_license_public_key["legacy_public_key"] = LICENSE_PUBLIC_KEY
        except Exception as exc:
            _append_startup_diagnostic(
                "Embedded ALMAS issuer trust ring unavailable: {}".format(type(exc).__name__)
            )
        if BUILD_CHANNEL == "development":
            # In local developer runs only, pair the issuer's active public key
            # ring with its ALMAS1 tokens. Commercial builds must pin the trust
            # key in build_policy.py during release packaging.
            try:
                from rasme_shared_core.issuer_key_bridge import resolve_license_public_key
                runtime_license_public_key = resolve_license_public_key(
                    LICENSE_PUBLIC_KEY, BUILD_CHANNEL, diagnostic=_append_startup_diagnostic
                )
            except Exception as exc:
                _append_startup_diagnostic(
                    "ALMAS issuer-key bridge could not be loaded: {}".format(type(exc).__name__)
                )
        self.license_service = LicenseService(
            PRODUCT_ID, self.device_fingerprint,
            LicenseStore(str(Path(self.data_directory) / "product_license.json")),
            public_key=runtime_license_public_key,
            enforcement_enabled=LICENSE_ENFORCEMENT_ENABLED,
            development_independent_modules_open=DEVELOPMENT_INDEPENDENT_MODULES_OPEN,
        )
        self.module_access_policy = ModuleAccessPolicy(
            self.license_service,
            enforcement_enabled=LICENSE_ENFORCEMENT_ENABLED,
            development_independent_modules_open=DEVELOPMENT_INDEPENDENT_MODULES_OPEN,
            # All product entitlement gates (including independently sold add-ons)
            # open only in the exact isolated full-access developer profile. Provider
            # credentials and external-network live-test policy remain independent.
            strict_signed_modules=(
                () if DEVELOPMENT_ALL_MODULES_OPEN else
                ("almas_connect", "bale", "identity_verification", "customer_club", "bale_management_reports")
            ),
            development_test_modules=DEVELOPMENT_TEST_MODULES,
            development_ui_preview_all_modules=DEVELOPMENT_UI_PREVIEW_ALL_MODULES,
            development_live_bale_test=DEVELOPMENT_BALE_LIVE_TEST,
        )
        self.login_preferences = LoginPreferences(
            Path(self.database_path).with_name("login_preferences.json")
        )
        self.database = IdentityDatabase(self.database_path)
        self.database.initialize(IdentityService._timestamp())
        # Keep identity credentials separate from the business profile and future
        # operational ledgers. Both files live in the same per-user data folder.
        profile_path = str(Path(self.database_path).with_name("business.sqlite3"))
        self.business_database = BusinessProfileDatabase(profile_path)
        self.business_database.initialize(IdentityService._timestamp())
        self.business_profile_service = BusinessProfileService(
            self.business_database, data_directory=str(Path(profile_path).parent)
        )
        finance_path = str(Path(self.database_path).with_name("finance.sqlite3"))
        self.financial_database = FinancialSetupDatabase(finance_path)
        self.financial_database.initialize(IdentityService._timestamp())
        self.financial_setup_service = FinancialSetupService(self.financial_database)
        parties_path = str(Path(self.database_path).with_name("parties.sqlite3"))
        self.party_database = PartyDatabase(parties_path)
        self.party_database.initialize(IdentityService._timestamp())
        self.party_service_core = PartyService(self.party_database)
        accounting_path = str(Path(self.database_path).with_name("accounting.sqlite3"))
        self.accounting_database = AccountingDatabase(accounting_path)
        self.accounting_database.initialize(IdentityService._timestamp())
        self.accounting_service_core = AccountingService(
            self.accounting_database, party_service=self.party_service_core,
            financial_setup_service=self.financial_setup_service,
        )
        self.accounting_service = ModuleGatedServiceProxy(
            self.accounting_service_core, "finance", self.module_access_policy,
        )
        cheques_path = str(Path(self.database_path).with_name("cheques.sqlite3"))
        (self.cheque_database, self.cheque_service,
         self.cheque_startup_error) = initialize_optional_cheque_services(cheques_path)
        self.cheque_startup_log_path = ""
        if self.cheque_startup_error:
            self.cheque_startup_log_path = _append_startup_diagnostic(
                "Cheque registry unavailable; the existing cheque database was not deleted or rebuilt.\n{}".format(
                    self.cheque_startup_error)
            )
        # Register existing cash/bank accounts in the chart and import their
        # immutable opening balances once. Stable source keys make startup repeatable.
        try:
            self.accounting_sync_error = ""
            self.accounting_service_core.sync_financial_setup_accounts(
                self.financial_setup_service.get_accounts(active_only=True), "system",
            )
        except Exception as exc:
            self.accounting_sync_error = str(exc)
            messagebox.showwarning(
                "همگام‌سازی دفترکل",
                "ثبت مانده افتتاحیه در دفترکل کامل نشد. سایر بخش‌های برنامه باز می‌شوند؛ "
                "برنامه در اجرای بعدی دوباره تلاش خواهد کرد.\n\n{}".format(exc),
                parent=self.root,
            )
        catalogs_path = str(Path(self.database_path).with_name("catalogs.sqlite3"))
        self.catalog_database = CatalogDatabase(catalogs_path)
        self.catalog_database.initialize(IdentityService._timestamp())
        self.catalog_service_core = CatalogService(self.catalog_database)
        inventory_path = str(Path(self.database_path).with_name("inventory.sqlite3"))
        self.inventory_database = InventoryDatabase(inventory_path)
        self.inventory_database.initialize(IdentityService._timestamp())
        self.inventory_service_core = InventoryService(
            self.inventory_database, self.catalog_service_core.numbering,
        )
        # Share the immutable inventory valuation ledger with accounting sync.
        self.accounting_service_core.inventory_valuation_service = self.inventory_service_core
        consignments_path = str(Path(self.database_path).with_name("consignments.sqlite3"))
        self.consignment_database = ConsignmentDatabase(consignments_path)
        self.consignment_database.initialize(IdentityService._timestamp())
        self.consignment_service_core = ConsignmentService(
            self.consignment_database, self.party_service_core, self.catalog_service_core,
            self.catalog_service_core.numbering, inventory_service=self.inventory_service_core,
        )
        # One shared numbering service is reused by future consignment, purchase,
        # sale and document workflows; operators never assign document numbers.
        self.numbering_service = self.catalog_service_core.numbering
        purchases_path = str(Path(self.database_path).with_name("purchases.sqlite3"))
        self.purchase_database = PurchaseDatabase(purchases_path)
        self.purchase_database.initialize(IdentityService._timestamp())
        # Inventory was created earlier because the consignment service needs it.
        # Inject the already-initialized purchase database now; valuation repair
        # reads confirmed purchase lines and shop-borne freight from this store.
        self.inventory_service_core.purchase_database = self.purchase_database
        # Enrich legacy inventory sources with their original source-document
        # dates once, so reports and source pickers can sort all origins by the
        # same newest-first date/time rule without changing stock snapshots.
        self.inventory_service_core.refresh_source_document_dates(
            self.consignment_database, self.purchase_database,
        )
        self.purchase_service_core = PurchaseService(
            self.purchase_database, self.party_service_core, self.catalog_service_core,
            self.inventory_service_core, self.numbering_service, self.financial_setup_service,
        )
        # مرحله دهم: دفتر فروش مستقل؛ از همان اشخاص، کالاها، انبار و شماره‌گذاری
        # استفاده می‌کند اما اسناد و outbox فروش در پایگاه جداگانه نگهداری می‌شوند.
        sales_path = str(Path(self.database_path).with_name("sales.sqlite3"))
        self.sales_database = SalesDatabase(sales_path)
        self.sales_database.initialize(IdentityService._timestamp())
        self.sales_service_core = SalesService(
            self.sales_database, self.party_service_core, self.catalog_service_core,
            self.inventory_service_core, self.numbering_service, self.financial_setup_service,
        )
        # Invoice removal is coordinated with the independent accounting and consignment
        # ledgers; these are core services, not module-gated UI proxies.
        self.purchase_service_core.accounting_service = self.accounting_service_core
        self.sales_service_core.accounting_service = self.accounting_service_core
        self.sales_service_core.consignment_service = self.consignment_service_core
        # Sample dispatch records live beside sales documents, but use their own
        # non-financial tables and a retry-safe inventory outbox.
        self.sample_dispatch_service = SampleDispatchService(
            self.sales_database, self.party_service_core, self.catalog_service_core,
            self.inventory_service_core,
        )
        self.sample_dispatch_service.initialize()
        self.accounting_service_core.sample_dispatch_service = self.sample_dispatch_service
        # UI-facing services enforce product entitlements on every public method.
        # Internal service composition stays on the raw core objects so service
        # workflows remain atomic and don't depend on UI navigation state.
        self.party_service = ModuleGatedServiceProxy(
            self.party_service_core, "catalog", self.module_access_policy,
        )
        self.catalog_service = ModuleGatedServiceProxy(
            self.catalog_service_core, "catalog", self.module_access_policy,
        )
        self.inventory_service = ModuleGatedServiceProxy(
            self.inventory_service_core, "inventory", self.module_access_policy,
        )
        self.consignment_service = ModuleGatedServiceProxy(
            self.consignment_service_core, "consignment", self.module_access_policy,
        )
        self.purchase_service = ModuleGatedServiceProxy(
            self.purchase_service_core, "purchases", self.module_access_policy,
        )
        self.sales_service = ModuleGatedServiceProxy(
            self.sales_service_core, "sales", self.module_access_policy,
        )
        if password_iterations is None:
            self.identity_service = IdentityService(self.database)
        else:
            self.identity_service = IdentityService(self.database, password_iterations=password_iterations)
        # Receipt/payment lifecycle operations verify the actual active system-owner
        # identity in the identity database, never a UI-only permission flag.
        self.accounting_service_core.identity_service = self.identity_service

        self.bale_settings_preview_service = None
        try:
            from rasme_shared_core.messaging import BaleMessagingService
            messaging_core = BaleMessagingService(Path(self.database_path).parent / "messaging.sqlite3")
            # In isolated development preview expose only local settings methods
            # to the real Bale settings UI. External operations remain gated.
            if DEVELOPMENT_UI_PREVIEW_ALL_MODULES and not DEVELOPMENT_BALE_LIVE_TEST:
                from rasme_kasebi_persian.application.bale_settings_preview import (
                    BaleSettingsDevelopmentPreviewService,
                )
                self.bale_settings_preview_service = BaleSettingsDevelopmentPreviewService(messaging_core)
            # Record only the profile path and row count (never tokens or phone
            # numbers) so support can distinguish a lost binding from launching
            # a different Windows profile/database after an application update.
            try:
                _append_startup_diagnostic(
                    "Bale messaging database: {}; saved contacts: {}".format(
                        messaging_core.database_path, len(messaging_core.list_contacts()))
                )
            except Exception:
                pass
            # Every public Bale operation requires the separately signed Bale
            # entitlement. The proxy remains dynamic so activation/expiry takes
            # effect without restarting the application.
            self.messaging_service = (
                messaging_core if BALE_TEST_ACCESS_ENABLED else
                ModuleGatedServiceProxy(messaging_core, ("bale",), self.module_access_policy)
            )
        except Exception:
            # پیام‌رسان اختیاری است؛ هر مشکلی در آن نباید مانع باز شدن نرم‌افزار شود.
            self.messaging_service = None
            self.bale_settings_preview_service = None
        try:
            from rasme_shared_core.phone_verification import PhoneVerificationService
            # OTP is an independent core feature; it uses the same local messaging
            # database for provider settings and expiring challenge records.
            self.phone_verification_service = PhoneVerificationService(
                Path(self.database_path).parent / "messaging.sqlite3",
                fixed_provider=True,
                direct_safir_sender=False,
            )
        except Exception:
            self.phone_verification_service = None
            _append_startup_diagnostic("Phone OTP service initialization failed; number verification is unavailable.\n{}".format(traceback.format_exc()))
        try:
            from rasme_shared_core.identity_verification import IdentityVerificationService
            self.identity_verification_service = IdentityVerificationService(
                Path(self.database_path).parent / "messaging.sqlite3",
                module_access_policy=self.module_access_policy,
            )
        except Exception:
            self.identity_verification_service = None
            _append_startup_diagnostic("Optional identity-verification module initialization failed.\n{}".format(traceback.format_exc()))
        self.customer_club_bot_runtime = None
        try:
            from rasme_kasebi_persian.application.customer_club_bot_runtime import CustomerClubBotRuntime
            self.customer_club_bot_runtime = CustomerClubBotRuntime(
                self.data_directory, self.module_access_policy,
            )
        except Exception:
            # This is an optional paid module; it must not block opening the desktop app.
            self.customer_club_bot_runtime = None
            _append_startup_diagnostic(
                "Customer-club bot runtime initialization failed; its separate bot remains unavailable.\n{}".format(
                    traceback.format_exc())
            )
        # The GUI polls the independent club bot as well as retrying its outbox.
        # Attach the read-only self-service handler here too, not only in the
        # headless worker; otherwise customers linking while the desktop app is
        # open receive the generic welcome but never see their menu buttons.
        # Keep the sending runtime available even if a report-reader dependency
        # fails to initialize; the reason is recorded without exposing secrets.
        if self.customer_club_bot_runtime is not None:
            try:
                self.customer_club_bot_runtime.attach_self_service(
                    self.party_service_core, self.sales_service_core,
                    accounting_service=self.accounting_service_core,
                    inventory_service=self.inventory_service_core,
                    consignment_service=self.consignment_service_core,
                    purchase_service=self.purchase_service_core,
                    actor_user_id=str((self.session or {}).get("user_id") or "system"),
                )
                _append_startup_diagnostic(
                    "Customer-club self-service menu handler attached to desktop runtime."
                )
            except Exception:
                _append_startup_diagnostic(
                    "Customer-club self-service menu handler initialization failed; customer menu may be unavailable.\n{}".format(
                        traceback.format_exc()
                    )
                )

        self.notification_bot_broker_service = None
        if self.messaging_service is not None:
            try:
                from rasme_kasebi_persian.application.customer_club_broker_notifications import (
                    NotificationBotBrokerNotificationService,
                )
                self.notification_bot_broker_service = NotificationBotBrokerNotificationService(
                    self.data_directory, self.sales_service_core, self.party_service_core,
                    self.messaging_service,
                )
            except Exception:
                self.notification_bot_broker_service = None
                _append_startup_diagnostic(
                    "Broker notification-bot dispatcher initialization failed; its durable queue is preserved.\n{}".format(
                        traceback.format_exc())
                )

        self.event_notifier = None
        self.customer_report_service = None
        if self.messaging_service is not None:
            try:
                from rasme_kasebi_persian.application.customer_reports import BaleCustomerReportsService
                self.customer_report_service = BaleCustomerReportsService(
                    messaging_core, self.party_service_core, self.accounting_service_core,
                    inventory_service=self.inventory_service_core,
                    consignment_service=self.consignment_service_core,
                    sales_service=self.sales_service_core,
                    purchase_service=self.purchase_service_core,
                )
            except Exception:
                self.customer_report_service = None
                try:
                    messaging_core.set_customer_report_handler(None)
                except Exception:
                    pass
                _append_startup_diagnostic(
                    "Bale customer-report service initialization failed; customer report menus are unavailable until repaired.\n{}".format(
                        traceback.format_exc())
                )
            try:
                from rasme_kasebi_persian.application.event_notifications import EventNotifier
                self.event_notifier = EventNotifier(
                    self.messaging_service, self.party_service_core,
                    is_enabled=lambda: (
                        BALE_TEST_ACCESS_ENABLED or self.module_access_policy.allows_purchased_module(
                            "bale", "write"
                        )
                    ),
                    customer_report_service=self.customer_report_service,
                )
                self.event_notifier.install(
                    self.consignment_service_core, self.sales_service_core,
                    self.purchase_service_core, self.accounting_service_core,
                    cheque_service=self.cheque_service,
                    sample_dispatch_service=self.sample_dispatch_service,
                )
                self.event_notifier.start_approval_polling(interval_seconds=20)
            except Exception:
                self.event_notifier = None

        # ردپای سراسری عملیات: دفتر جداگانه، فقط افزایشی و با زنجیرهٔ هش.
        # اگر فایل ممیزی موقتاً قابل دسترسی نباشد، اجرای سایر بخش‌ها متوقف نمی‌شود؛
        # خطا در گزارش راه‌اندازی ثبت می‌شود تا مدیر بتواند آن را پیگیری کند.
        self.audit_trail_service = None
        try:
            self.audit_trail_service = AuditTrailService(self.data_directory)
            def _current_audit_actor():
                active = getattr(self, "session", None) or {}
                actor_id = str(active.get("user_id") or "system")
                actor_name = (active.get("display_name") or active.get("username")
                              or ("راه‌اندازی/سیستم" if not active else "کاربر نامشخص"))
                return actor_id, str(actor_name)

            auditable_services = (
                self.identity_service, self.business_profile_service, self.financial_setup_service,
                self.party_service_core, self.accounting_service_core, self.cheque_service,
                self.catalog_service_core, self.numbering_service, self.inventory_service_core,
                self.consignment_service_core, self.purchase_service_core, self.sales_service_core,
                self.sample_dispatch_service, getattr(self, "messaging_service", None),
                getattr(self, "phone_verification_service", None),
                getattr(self, "identity_verification_service", None),
                # Also wrap database-level mutators for UI flows that use a database
                # object directly. When called from a wrapped service, nested logging
                # is suppressed so the operation is not recorded twice.
                self.database, self.business_database, self.financial_database, self.party_database,
                self.accounting_database, self.cheque_database, self.catalog_database,
                self.inventory_database, self.consignment_database, self.purchase_database,
                self.sales_database,
            )
            wrapped_methods = 0
            for service in auditable_services:
                wrapped_methods += self.audit_trail_service.instrument_service(service, _current_audit_actor)
            _append_startup_diagnostic(
                "Audit trail initialized: {} service mutation methods instrumented.".format(wrapped_methods)
            )
        except Exception:
            self.audit_trail_service = None
            _append_startup_diagnostic("Audit trail initialization failed; mutation history is unavailable.\n{}".format(traceback.format_exc()))

        # The management-report add-on uses the existing business Bale bot and
        # the role-gated application services. It never binds to the fixed Almas
        # support bot, OTP gateway, or customer-club bot runtime.
        self.bale_management_reports_service = None
        try:
            if self.messaging_service is not None:
                from rasme_kasebi_persian.application.bale_management_reports import (
                    BaleManagementReportsService,
                )
                self.bale_management_reports_service = BaleManagementReportsService(
                    messaging_service=self.messaging_service,
                    module_access_policy=self.module_access_policy,
                    data_directory=self.data_directory,
                    sales_service=self.sales_service,
                    purchase_service=self.purchase_service,
                    inventory_service=self.inventory_service,
                    consignment_service=self.consignment_service,
                    accounting_service=self.accounting_service,
                    audit_trail_service=self.audit_trail_service,
                    party_service=self.party_service,
                )
        except Exception:
            self.bale_management_reports_service = None
            _append_startup_diagnostic(
                "Bale management-report service initialization failed; other Bale features remain available.\n{}".format(
                    traceback.format_exc())
            )

        self.screen = None
        self.main_window = None
        self._manual_lock_window = None
        self._manual_lock_screen = None
        self.active_theme_name = "ذغالی و طلایی"
        self.session = None
        self._startup_cheque_due_alert_pending = False
        self.is_locked = False
        self.last_activity = None
        self.session_policy = None
        self.pending_codes_display = False
        self._monitor_job = None
        self._closed = False
        # The report is now embedded in the main window; keep this empty list
        # only for orderly shutdown compatibility with any future detached reports.
        self.report_windows = []

        self.root.title("رسم کاسبی")
        self.root.configure(bg="#F2F6FA")
        try:
            self.root.minsize(960, 680)
        except Exception:
            pass
        maximize_root_window(self.root)
        self.root.protocol("WM_DELETE_WINDOW", self.close_application)
        self._automatic_backup_manager = AutomaticBackupManager(self.data_directory, __version__)
        self._automatic_backup_job = None
        self._schedule_automatic_backup_check()
        install_global_persian_input(self.root)
        self.root.bind_all("<KeyPress>", self._on_user_activity, add="+")
        self.root.bind_all("<ButtonPress>", self._on_user_activity, add="+")
        self.root.bind_all("<MouseWheel>", self._on_user_activity, add="+")
        # One shared pointer-aware dispatcher makes every scrollable form,
        # including future screens, usable with the mouse wheel by default.
        install_global_mousewheel_scrolling(self.root)
        # One visual standard is installed before login/initial setup so the
        # same typography, controls and field borders carry through every page.
        install_ui_standard(self.root, self.font_family, self.active_theme_name)

        if self.identity_service.initial_setup_required():
            self.show_initial_owner_setup()
        else:
            self.show_login()
        self._schedule_monitor()
        if self.cheque_startup_error:
            # Show the warning after the first screen is drawn, without blocking
            # the rest of application initialization or silently losing cheque data.
            try:
                self.root.after(900, self._show_cheque_startup_warning)
            except Exception:
                pass

    def _show_cheque_startup_warning(self):
        if not self.cheque_startup_error:
            return
        message = (
            "دفتر چک در این اجرا در دسترس قرار نگرفت.\n\n"
            "برای محافظت از سوابق، هیچ اطلاعاتی حذف یا بازسازی نشده است.\n"
            "سایر بخش‌های برنامه قابل استفاده هستند؛ اما عملیات چک و افزودن/انتخاب چک در دریافت و پرداخت "
            "تا رفع مشکل موقتاً غیرفعال خواهد بود.\n\n"
            "لطفاً فایل گزارش فنی زیر را برای بررسی ارسال کنید:\n{}"
        ).format(self.cheque_startup_log_path or _startup_diagnostic_path())
        try:
            messagebox.showwarning("دفتر چک موقتاً در دسترس نیست", message, parent=self.root)
        except Exception:
            _append_startup_diagnostic("Could not display cheque warning dialog.")

    def _clear_current_view(self):
        self._close_manual_lock_overlay()
        try:
            self.root.unbind("<Return>")
        except Exception:
            pass
        if self.main_window is not None:
            try:
                self.main_window.dispose()
            except Exception:
                pass
            self.main_window = None
        if self.screen is not None:
            try:
                self.screen.destroy()
            except Exception:
                pass
            self.screen = None
        for child in list(self.root.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass

    def show_initial_owner_setup(self):
        self._clear_current_view()
        self.pending_codes_display = False
        self.screen = InitialOwnerSetupScreen(
            self.root, self.identity_service, self._on_initial_owner_created,
            font_family=self.font_family,
        )

    def _on_initial_owner_created(self, result):
        self._show_recovery_codes(
            result.get("recovery_codes", []),
            heading="کدهای بازیابی مدیر اصلی",
            notice="این کدها تنها راه بازیابی آفلاین حساب مدیر اصلی در این مرحله هستند.",
        )

    def _show_recovery_codes(self, codes, heading, notice=""):
        self._clear_current_view()
        self.pending_codes_display = True
        self.screen = RecoveryCodesScreen(
            self.root, codes, self._on_recovery_codes_acknowledged,
            font_family=self.font_family, heading=heading, notice=notice,
        )

    def _on_recovery_codes_acknowledged(self):
        self.pending_codes_display = False
        self.show_login("کدهای بازیابی ذخیره شدند. اکنون با نام کاربری و رمز عبور وارد شوید.")

    def show_login(self, notice=""):
        self._startup_cheque_due_alert_pending = False
        self._clear_current_view()
        self.pending_codes_display = False
        self.session = None
        self.is_locked = False
        self.last_activity = None
        self.screen = LoginScreen(
            self.root, self.identity_service, self._on_authenticated,
            self.show_recovery, font_family=self.font_family, notice=notice,
            login_preferences=self.login_preferences,
            on_restore_backup=self.show_login_backup_restore,
        )

    def show_login_backup_restore(self):
        """Open the dedicated pre-login data restore page."""
        self._clear_current_view()
        self.screen = LoginBackupRestoreScreen(
            self.root, self.data_directory, self.show_login,
            font_family=self.font_family,
        )

    def show_recovery(self):
        self._clear_current_view()
        self.screen = RecoveryScreen(
            self.root, self.identity_service, self._on_recovered,
            self._back_to_login, font_family=self.font_family,
        )

    def _back_to_login(self):
        self.show_login()

    def _on_recovered(self, result):
        self._show_recovery_codes(
            result.get("recovery_codes", []),
            heading="کدهای تازهٔ بازیابی",
            notice="رمز تغییر کرد و تمام کدهای قبلی باطل شدند. کدهای تازه را ذخیره کنید.",
        )

    @staticmethod
    def _apply_development_owner_access(session):
        """Grant temporary local UI/RBAC access to the system owner in development.

        Only the in-memory session dictionary is changed; role definitions, user
        permissions, product entitlements, and database records are not modified.
        Strict signed add-ons continue to be gated by ModuleAccessPolicy.
        """
        normalized = dict(session or {})
        if DEVELOPMENT_OWNER_FULL_ACCESS and bool(normalized.get("is_system_owner")):
            normalized["permissions"] = tuple(ALL_PERMISSION_CODES)
            normalized["development_owner_access_override"] = True
        else:
            normalized["development_owner_access_override"] = False
        return normalized

    def _on_authenticated(self, session):
        original_permission_count = len((session or {}).get("permissions", ()) or ())
        session = self._apply_development_owner_access(session)
        self.session = session
        if self.audit_trail_service is not None:
            try:
                self.audit_trail_service.record_event(
                    session.get("user_id", "unknown"),
                    session.get("display_name") or session.get("username") or "کاربر",
                    "کاربران و نشست‌ها", "ورود موفق", "نشست", session.get("user_id", ""),
                    summary={"permission_count": original_permission_count,
                             "development_owner_access_override": bool(session.get("development_owner_access_override")),
                             "must_change_password": bool(session.get("must_change_password"))},
                    outcome="موفق",
                )
            except Exception:
                _append_startup_diagnostic("Could not append successful login event to audit trail.")
        self._startup_cheque_due_alert_pending = True
        self.is_locked = False
        self.last_activity = datetime.now(timezone.utc)
        self.session_policy = self.identity_service.get_runtime_session_policy(session.get("user_id"))
        if session.get("must_change_password"):
            self._show_change_password()
        elif self.business_profile_service.get_profile() is None:
            if "business_profile.manage" in set(session.get("permissions", ())):
                self._show_business_profile_setup()
            else:
                self._drop_session(revoke=True)
                self.show_login("پرونده کسب‌وکار هنوز تکمیل نشده است؛ مدیر اصلی باید وارد شود.")
        elif not self.financial_setup_service.is_setup_complete():
            if "settings.manage" in set(session.get("permissions", ())):
                self._show_financial_setup(edit_mode=False, theme_name=self.active_theme_name)
            else:
                self._drop_session(revoke=True)
                self.show_login("تنظیمات مالی اولیه هنوز تکمیل نشده است؛ مدیر دارای دسترسی مدیریت باید وارد شود.")
        else:
            self._show_main_window()

    def _show_business_profile_setup(self, edit_mode=False):
        self._clear_current_view()
        current_profile = self.business_profile_service.get_profile()
        self.screen = BusinessProfileScreen(
            self.root, self.business_profile_service,
            actor_user_id=self.session.get("user_id"),
            on_saved=(self._on_business_profile_updated if edit_mode else self._on_business_profile_saved),
            font_family=self.font_family,
            initial_profile=current_profile,
            edit_mode=edit_mode,
            on_cancel=(self._show_main_window if edit_mode else None),
            theme_name=self.active_theme_name,
        )

    def _on_business_profile_saved(self, _profile):
        self._show_financial_setup(edit_mode=False, theme_name=self.active_theme_name)

    def _on_business_profile_updated(self, _profile):
        self._show_main_window()

    def _show_financial_setup(self, edit_mode=False, view_only=False, theme_name=None):
        if theme_name:
            self.active_theme_name = theme_name
        permissions = set(self.session.get("permissions", ())) if self.session else set()
        can_manage = "settings.manage" in permissions
        if not can_manage and not view_only:
            messagebox.showwarning(
                "عدم دسترسی", "برای مدیریت واحد پول، صندوق‌ها و حساب‌های بانکی مجوز لازم را ندارید.",
                parent=self.root,
            )
            if edit_mode:
                self._show_main_window()
            return
        self._clear_current_view()
        self.screen = FinancialSetupScreen(
            self.root, self.financial_setup_service,
            actor_user_id=self.session.get("user_id") if self.session else "",
            on_saved=self._on_financial_setup_saved,
            font_family=self.font_family,
            initial_configuration=self.financial_setup_service.get_configuration() or {},
            edit_mode=edit_mode,
            view_only=view_only or not can_manage,
            on_cancel=(lambda: self._show_main_window(self.active_theme_name) if edit_mode or view_only else None),
            theme_name=self.active_theme_name,
        )

    def _on_financial_setup_saved(self, _configuration):
        # Keep the GL chart and its opening-balance journals synchronized when
        # the administrator adds a cashbox or bank account after first setup.
        actor_user_id = str((self.session or {}).get("user_id") or "system")
        try:
            self.accounting_service_core.sync_financial_setup_accounts(
                self.financial_setup_service.get_accounts(active_only=True), actor_user_id,
            )
        except Exception as exc:
            messagebox.showerror(
                "همگام‌سازی دفترکل",
                "تنظیمات صندوق و بانک ذخیره شد، اما همگام‌سازی دفترکل کامل نشد. "
                "برنامه در اجرای بعدی دوباره تلاش می‌کند.\n\n{}".format(exc),
                parent=self.root,
            )
        self._show_main_window(self.active_theme_name)

    def _manage_financial_accounts(self, theme_name=None):
        if theme_name:
            self.active_theme_name = theme_name
        if not self.session:
            self.show_login("برای مشاهده حساب‌ها دوباره وارد شوید.")
            return
        permissions = set(self.session.get("permissions", ()))
        if not self.financial_setup_service.is_setup_complete():
            if "settings.manage" in permissions:
                self._show_financial_setup(edit_mode=False)
            else:
                messagebox.showwarning("تنظیمات تکمیل نشده", "مدیر اصلی باید تنظیمات مالی اولیه را تکمیل کند.", parent=self.root)
            return
        self._show_financial_setup(
            edit_mode=True, view_only=("settings.manage" not in permissions),
            theme_name=self.active_theme_name,
        )

    def _edit_business_profile(self):
        if not self.session or "business_profile.manage" not in set(self.session.get("permissions", ())):
            messagebox.showwarning("عدم دسترسی", "مجوز ویرایش مشخصات کسب‌وکار را ندارید.", parent=self.root)
            return
        self._show_business_profile_setup(edit_mode=True)

    def _show_change_password(self):
        self._clear_current_view()
        self.screen = ChangePasswordScreen(
            self.root, self.identity_service, self.session,
            self._on_password_changed, font_family=self.font_family,
        )

    def _on_password_changed(self):
        self._drop_session(revoke=False)
        self.show_login("رمز عبور تغییر کرد. لطفاً با رمز جدید دوباره وارد شوید.")

    def _resolve_actor_display_name(self, user_id):
        """Resolve an immutable ledger actor ID to a human-readable user label."""
        value = str(user_id or "").strip()
        if not value or value.lower() == "system":
            return (self.session or {}).get("display_name", "کاربر")
        try:
            with self.database.read() as conn:
                row = conn.execute(
                    "SELECT display_name, username FROM users WHERE id=?", (value,),
                ).fetchone()
            if row:
                return row["display_name"] or row["username"] or value
        except Exception:
            pass
        return value

    def _show_main_window(self, theme_name=None):
        # A transferred installation is not allowed to enter the business workspace.
        # This check happens before dashboard/services/pages are constructed.
        try:
            license_state = self.license_service.evaluate(refresh=True) if self.license_service else None
            if license_state and license_state.status in ("transfer_locked", "transfer_state_error"):
                self._clear_current_view()
                details = "\n".join(license_state.errors or ("این نصب برای انتقال قفل شده است.",))
                messagebox.showwarning(
                    "این رایانه برای انتقال قفل شده است",
                    details + "\n\nبرای ادامهٔ کار باید مجوز جایگزین روی رایانهٔ مقصد صادر و نصب شود. "
                    "نسخهٔ پشتیبان اطلاعات حسابداری را می‌توان روی رایانهٔ دیگری که مجوز معتبر دارد بازیابی کرد.",
                    parent=self.root,
                )
                self.root.after(50, self.root.destroy)
                return
        except Exception:
            # LicenseService itself returns a fail-closed transfer_state_error.
            # If startup checking fails unexpectedly, do not open the business UI.
            self._clear_current_view()
            messagebox.showerror(
                "بررسی قفل انتقال ناموفق بود",
                "وضعیت امنیتی مجوز قابل بررسی نیست؛ برای جلوگیری از استفادهٔ ناخواسته، برنامه بسته می‌شود.",
                parent=self.root,
            )
            self.root.after(50, self.root.destroy)
            return
        if theme_name:
            self.active_theme_name = theme_name
        # Child frames are hosted by Tk's root. Give dependency guards separate
        # read-only connections; never expose the live writable inventory/sales
        # connections through the root. Ledger revisions remain service-only.
        for attribute in ("_rasme_inventory_read_connection", "_rasme_sales_read_connection"):
            previous = getattr(self.root, attribute, None)
            if previous is not None:
                try:
                    previous.close()
                except Exception:
                    pass
        self.root._rasme_inventory_read_connection = _open_readonly_sqlite_connection(self.inventory_database)
        self.root._rasme_sales_read_connection = _open_readonly_sqlite_connection(self.sales_database)
        self.root._rasme_accounting_revision_service = self.accounting_service_core
        self._clear_current_view()
        dashboard_source = self.dashboard_data_source
        if dashboard_source is None:
            dashboard_permissions = set(self.session.get("permissions", ()))
            can_view_consignment = (
                "consignments.view" in dashboard_permissions
                and self.module_access_policy.allows_purchased_module("consignment", "view")
            )
            can_view_inventory = (
                "inventory.view" in dashboard_permissions
                and self.module_access_policy.allows_purchased_module("inventory", "view")
            )
            can_view_sales = (
                "sales.view" in dashboard_permissions
                and self.module_access_policy.allows_purchased_module("sales", "view")
            )
            can_view_purchases = (
                "purchases.view" in dashboard_permissions
                and self.module_access_policy.allows_purchased_module("purchases", "view")
            )
            can_view_finance = (
                bool({"accounting.view", "cashbank.view", "cashbank.create"} & dashboard_permissions)
                and self.module_access_policy.allows_purchased_module("finance", "view")
            )
            can_view_commission = (
                bool({"sales.view", "reports.view"} & dashboard_permissions)
                and self.module_access_policy.allows_purchased_module("commission", "view")
            )
            can_view_cash_transactions = (
                bool({"cashbank.view", "cashbank.create"} & dashboard_permissions)
                and self.module_access_policy.allows_purchased_module("finance", "view")
            )
            dashboard_source = ConsignmentDashboardDataSource(
                self.consignment_service_core if can_view_consignment else None,
                can_view=can_view_consignment,
                inventory_service=self.inventory_service_core,
                can_view_inventory=can_view_inventory,
                actor_user_id=self.session.get("user_id", "system"),
                sales_service=self.sales_service_core if (can_view_sales or can_view_commission) else None,
                can_view_sales=can_view_sales,
                purchase_service=self.purchase_service_core if can_view_purchases else None,
                can_view_purchases=can_view_purchases,
                catalog_service=self.catalog_service_core,
                accounting_service=self.accounting_service_core if can_view_finance else None,
                accounting_sync_service=self.accounting_service_core if can_view_finance else None,
                can_view_finance=can_view_finance,
                can_view_commission=can_view_commission,
                can_view_cash_transactions=can_view_cash_transactions,
                financial_setup_service=self.financial_setup_service,
            )
        self.main_window = RasmeKasebiWindow(
            self.root,
            font_family=self.font_family,
            dashboard_data_source=dashboard_source,
            current_user_name=self.session.get("display_name", "کاربر"),
            current_user_login=self.session.get("username", ""),
            on_logout=self.logout,
            on_lock=self.lock_current_session,
            permissions=self.session.get("permissions", ()),
            business_profile_service=self.business_profile_service,
            on_edit_business_profile=self._edit_business_profile,
            on_manage_financial_accounts=self._manage_financial_accounts,
            current_user_id=self.session.get("user_id"),
            user_display_name_resolver=self._resolve_actor_display_name,
            financial_setup_service=self.financial_setup_service,
            party_service=self.party_service,
            catalog_service=self.catalog_service,
            consignment_service=self.consignment_service,
            inventory_service=self.inventory_service,
            purchase_service=self.purchase_service,
            sales_service=self.sales_service,
            sample_dispatch_service=self.sample_dispatch_service,
            accounting_service=self.accounting_service,
            cheque_service=self.cheque_service,
            accounting_sync_service=self.accounting_service_core,
            consignment_database=self.consignment_database,
            data_directory=str(Path(self.database_path).parent),
            initial_theme_name=self.active_theme_name,
            on_theme_changed=self._on_theme_changed,
            module_access_policy=self.module_access_policy,
            license_service=self.license_service,
            device_fingerprint=self.device_fingerprint,
            cheque_unavailable_log_path=self.cheque_startup_log_path,
            identity_service=self.identity_service,
            messaging_service=self.messaging_service,
            phone_verification_service=self.phone_verification_service,
            identity_verification_service=self.identity_verification_service,
            event_notifier=self.event_notifier,
            on_license_changed=self._on_license_changed,
            on_session_policy_changed=self._on_session_policy_changed,
            show_startup_cheque_due_alert=self._startup_cheque_due_alert_pending,
            audit_trail_service=self.audit_trail_service,
            is_main_owner=bool(self.session.get("is_system_owner", False)),
            customer_club_bot_runtime=self.customer_club_bot_runtime,
            notification_bot_broker_service=self.notification_bot_broker_service,
            bale_settings_preview_service=self.bale_settings_preview_service,
            bale_management_reports_service=self.bale_management_reports_service,
        )
        self._startup_cheque_due_alert_pending = False
        self.root.title("رسم کاسبی")
        maximize_root_window(self.root)

    def _on_session_policy_changed(self, policy=None):
        """Refresh the active runtime policy immediately after the user saves it."""
        if policy is None and self.session:
            policy = self.identity_service.get_runtime_session_policy(self.session.get("user_id"))
        if policy:
            self.session_policy = dict(policy)
            self.last_activity = datetime.now(timezone.utc)
        return self.session_policy

    def _on_license_changed(self):
        # LicenseService refreshes its verified bundle during installation.
        # All gated service proxies and event notifications observe this shared policy.
        try:
            self.license_service.evaluate(refresh=True)
        except Exception:
            pass

    def _on_theme_changed(self, theme_name):
        self.active_theme_name = theme_name

    def logout(self):
        self._close_manual_lock_overlay()
        self._drop_session(revoke=True)
        self.show_login("از حساب کاربری خارج شدید.")

    def _close_manual_lock_overlay(self):
        screen = getattr(self, "_manual_lock_screen", None)
        window = getattr(self, "_manual_lock_window", None)
        self._manual_lock_screen = None
        self._manual_lock_window = None
        if screen is not None:
            try:
                screen.destroy()
            except Exception:
                pass
        if window is not None:
            try:
                window.grab_release()
            except Exception:
                pass
            try:
                window.destroy()
            except Exception:
                pass

    def lock_current_session(self):
        """Lock the existing workspace without destroying/rebuilding its widgets."""
        if not self.session or not self.main_window or self.is_locked or self._closed:
            return False
        import tkinter as tk
        try:
            self.root.update_idletasks()
            x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
            width = max(800, self.root.winfo_width())
            height = max(600, self.root.winfo_height())
            overlay = tk.Toplevel(self.root)
            overlay.overrideredirect(True)
            overlay.configure(bg="#102B40")
            overlay.geometry("{}x{}+{}+{}".format(width, height, x, y))
            try:
                overlay.attributes("-topmost", True)
            except Exception:
                pass
            overlay.transient(self.root)
            self._manual_lock_window = overlay
            self._manual_lock_screen = LockedSessionScreen(
                overlay,
                display_name=(self.session or {}).get("display_name", "کاربر"),
                on_unlock=self._unlock_manual_session,
                on_switch_account=self._logout_from_manual_lock,
                font_family=self.font_family,
            )
            self.is_locked = True
            overlay.deiconify()
            overlay.lift()
            overlay.grab_set()
            try:
                overlay.focus_force()
            except Exception:
                pass
            return True
        except Exception as exc:
            self._close_manual_lock_overlay()
            self.is_locked = False
            try:
                messagebox.showerror("قفل نشست", "قفل‌کردن صفحه انجام نشد.\n{}".format(exc), parent=self.root)
            except Exception:
                pass
            return False

    def _logout_from_manual_lock(self):
        self._close_manual_lock_overlay()
        self.is_locked = False
        self.logout()

    def _unlock_manual_session(self, password):
        if not self.session:
            self._close_manual_lock_overlay()
            self._drop_session(revoke=True)
            self.show_login("نشست معتبر نیست؛ دوباره وارد شوید.")
            return
        try:
            updated = self.identity_service.unlock_session(
                self.session.get("session_token"), password,
                device_id=self._device_id(),
            )
        except Exception as exc:
            if isinstance(exc, AuthenticationError) and "نشست معتبر نیست" in str(exc):
                self._close_manual_lock_overlay()
                self._drop_session(revoke=True)
                self.show_login("اعتبار نشست پایان یافته است؛ دوباره وارد شوید.")
            elif self._manual_lock_screen is not None:
                self._manual_lock_screen.set_error(str(exc))
            return
        updated["session_token"] = self.session.get("session_token")
        updated["expires_at"] = self.session.get("expires_at")
        self.session = self._apply_development_owner_access(updated)
        self.is_locked = False
        self.last_activity = datetime.now(timezone.utc)
        self._close_manual_lock_overlay()
        if updated.get("must_change_password"):
            self._clear_current_view()
            self._show_change_password()
            return True
        # Deliberately keep self.main_window and its current page/widgets intact.
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except Exception:
            pass
        return True

    def _drop_session(self, revoke=True):
        self._close_manual_lock_overlay()
        ending_session = getattr(self, "session", None)
        if ending_session and self.audit_trail_service is not None:
            try:
                self.audit_trail_service.record_event(
                    ending_session.get("user_id", "unknown"),
                    ending_session.get("display_name") or ending_session.get("username") or "کاربر",
                    "کاربران و نشست‌ها", "پایان نشست", "نشست", ending_session.get("user_id", ""),
                    summary={"revoke": bool(revoke)}, outcome="ثبت شد",
                )
            except Exception:
                _append_startup_diagnostic("Could not append session-end event to audit trail.")
        for report in list(self.report_windows):
            try:
                report.close()
            except Exception:
                pass
        if self.session and revoke:
            try:
                self.identity_service.logout(self.session.get("session_token"))
            except Exception:
                pass
        self.session = None
        self.is_locked = False
        self.last_activity = None
        self.session_policy = None

    def _show_locked_session(self, locked_session):
        if self.is_locked or not self.session:
            return
        self.is_locked = True
        self._clear_current_view()
        self.screen = LockedSessionScreen(
            self.root,
            display_name=locked_session.get("display_name") or self.session.get("display_name", "کاربر"),
            on_unlock=self._unlock_session,
            on_switch_account=self.logout,
            font_family=self.font_family,
        )

    def _unlock_session(self, password):
        if not self.session:
            self.show_login("نشست معتبر نیست؛ دوباره وارد شوید.")
            return
        try:
            updated = self.identity_service.unlock_session(
                self.session.get("session_token"), password,
                device_id=self._device_id(),
            )
        except Exception as exc:
            if isinstance(exc, AuthenticationError) and "نشست معتبر نیست" in str(exc):
                self._drop_session(revoke=True)
                self.show_login("اعتبار نشست پایان یافته است؛ دوباره وارد شوید.")
            elif self.screen is not None and hasattr(self.screen, "set_error"):
                self.screen.set_error(str(exc))
            return
        updated["session_token"] = self.session.get("session_token")
        updated["expires_at"] = self.session.get("expires_at")
        self.session = self._apply_development_owner_access(updated)
        self.is_locked = False
        self.last_activity = datetime.now(timezone.utc)
        if self.session.get("must_change_password"):
            self._show_change_password()
        else:
            self._show_main_window()

    @staticmethod
    def _device_id():
        import platform
        return platform.node()[:120]

    def _on_user_activity(self, _event=None):
        if not self.session or self.is_locked or self._closed:
            return
        now = datetime.now(timezone.utc)
        # Every key press and mouse move reaches this handler. Checking and
        # WRITING the session row each time slows typing on older machines, so
        # the session is refreshed at most once per ACTIVITY_THROTTLE_SECONDS.
        previous = getattr(self, "last_activity", None)
        if previous is not None:
            try:
                if 0 <= (now - previous).total_seconds() < ACTIVITY_THROTTLE_SECONDS:
                    return
            except TypeError:
                pass
        _t0 = time.time()
        try:
            resolved = self.identity_service.resolve_session(self.session.get("session_token"), now=now)
            trace("[session] resolve_session took {:.0f} ms".format((time.time() - _t0) * 1000))
        except Exception:
            resolved = None
        if resolved is None:
            self._drop_session(revoke=False)
            self.show_login("نشست معتبر نیست یا زمان آن به پایان رسیده است. دوباره وارد شوید.")
            return
        if resolved.get("is_locked"):
            self._show_locked_session(resolved)
            return
        self.last_activity = now

    def _schedule_monitor(self):
        if self._closed:
            return
        self._monitor_job = self.root.after(SESSION_MONITOR_MS, self._monitor_session)

    def _monitor_session(self):
        self._monitor_job = None
        if self._closed:
            return
        if self.session and not self.is_locked:
            now = datetime.now(timezone.utc)
            try:
                expires = IdentityService._parse_timestamp(self.session.get("expires_at"))
            except Exception:
                expires = now
            if now >= expires:
                self._drop_session(revoke=True)
                self.show_login("اعتبار ۱۲ ساعتهٔ نشست پایان یافت. دوباره وارد شوید.")
            elif self.session_policy and self.session_policy.get("idle_lock_enabled"):
                timeout = int(self.session_policy.get("idle_timeout_minutes", 30))
                if self.last_activity and now - self.last_activity >= timedelta(minutes=timeout):
                    # Add one second so a timer firing exactly at the boundary
                    # is treated as idle by the core's timestamp comparison.
                    check_at = self.last_activity + timedelta(minutes=timeout, seconds=1)
                    try:
                        resolved = self.identity_service.resolve_session(
                            self.session.get("session_token"), now=check_at
                        )
                    except Exception:
                        resolved = None
                    if resolved is None:
                        self._drop_session(revoke=False)
                        self.show_login("اعتبار نشست پایان یافته است. دوباره وارد شوید.")
                    elif resolved.get("is_locked"):
                        self._show_locked_session(resolved)
        self._schedule_monitor()

    def _schedule_automatic_backup_check(self):
        try:
            if self._closed:
                return
            self._automatic_backup_job = self.root.after(30000, self._check_automatic_backup)
        except Exception:
            self._automatic_backup_job = None

    def _check_automatic_backup(self):
        self._automatic_backup_job = None
        try:
            result = self._automatic_backup_manager.run_scheduled_if_due()
            if result:
                _append_startup_diagnostic("Automatic backup created: {}".format(os.path.basename(result)))
        except Exception:
            _append_startup_diagnostic("Automatic backup failed\\n{}".format(traceback.format_exc()))
        finally:
            self._schedule_automatic_backup_check()

    def close_application(self):
        self._close_manual_lock_overlay()
        if self._closed:
            return
        if self.pending_codes_display:
            confirmed = ask_yes_no(
                "کدهای بازیابی ذخیره نشده‌اند",
                "کدهای بازیابی فقط همین‌جا نمایش داده می‌شن. اگه ذخیره‌شون نکرده باشی و رمزت رو فراموش کنی، ممکنه نتونی حسابت رو بازیابی کنی.\n\nبا وجود این هشدار، از برنامه خارج می‌شی؟",
                parent=self.root,
            )
            if not confirmed:
                return
        # Create the requested exit backup before closing database connections.
        # SQLite's online-backup API supports open databases, but running here
        # also ensures the latest committed data is captured before shutdown.
        try:
            backup_path = self._automatic_backup_manager.backup_on_exit()
            if backup_path:
                _append_startup_diagnostic(
                    "Exit backup created: {}".format(os.path.basename(backup_path))
                )
        except Exception:
            _append_startup_diagnostic(
                "Exit backup failed\n{}".format(traceback.format_exc())
            )
            try:
                messagebox.showwarning(
                    "پشتیبان‌گیری انجام نشد",
                    "نسخهٔ پشتیبان هنگام خروج ساخته نشد. برنامه بسته می‌شود؛ لطفاً گزارش فنی را بررسی کنید.",
                    parent=self.root,
                )
            except Exception:
                pass
        self._closed = True
        if self.event_notifier is not None:
            try:
                self.event_notifier.stop_approval_polling()
            except Exception:
                pass
        if self._monitor_job is not None:
            try:
                self.root.after_cancel(self._monitor_job)
            except Exception:
                pass
        self._drop_session(revoke=True)
        for attribute in ("_rasme_inventory_read_connection", "_rasme_sales_read_connection"):
            connection = getattr(self.root, attribute, None)
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
        if self.main_window is not None:
            try:
                self.main_window.dispose()
            except Exception:
                pass
        try:
            self.database.close()
        except Exception:
            pass
        try:
            self.business_database.close()
        except Exception:
            pass
        try:
            self.financial_database.close()
        except Exception:
            pass
        try:
            self.party_database.close()
        except Exception:
            pass
        try:
            self.accounting_database.close()
        except Exception:
            pass
        try:
            if self.cheque_database is not None:
                self.cheque_database.close()
        except Exception:
            pass
        try:
            self.catalog_database.close()
        except Exception:
            pass
        try:
            self.consignment_database.close()
        except Exception:
            pass
        try:
            self.inventory_database.close()
        except Exception:
            pass
        try:
            self.sales_database.close()
        except Exception:
            pass
        try:
            self.purchase_database.close()
        except Exception:
            pass
        self.root.destroy()


class LockedSessionScreen(object):
    """Full-window lock view shown after configured idle time."""

    def __init__(self, root, display_name, on_unlock, on_switch_account, font_family="Vazirmatn"):
        from rasme_kasebi_persian.ui.auth_screens import AuthScreen
        self.root = root
        self.display_name = display_name
        self.on_unlock = on_unlock
        self.on_switch_account = on_switch_account
        self.base = AuthScreen(root, font_family)
        self.base.card.configure(width=500, height=500)
        self.base._title("نشست شما قفل شده است", "برای ادامهٔ کار رمز عبور همین حساب را وارد کنید.")
        import tkinter as tk
        tk.Label(
            self.base.card, text=display_name, font=(font_family, 11, "bold"),
            bg=self.base.colors["card"], fg=self.base.colors["navy"], anchor="center",
        ).pack(fill="x", padx=30, pady=(8, 6))
        self.password = self.base._field(self.base.card, "رمز عبور", show="●", pady=(12, 0))
        self.show_var = tk.BooleanVar(value=False)
        from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
        show_row, _show_check, _show_label = build_rtl_checkbox(
            self.base.card, "نمایش رمز عبور", self.show_var, font_family,
            bg=self.base.colors["card"], fg=self.base.colors["muted"],
            selectcolor=self.base.colors["card"],
            command=lambda: self.password.configure(show="" if self.show_var.get() else "●"),
            font_size=8, padx=2,
        )
        show_row.pack(anchor="e", padx=32, pady=(5, 0))
        self.base._error_label(self.base.card)
        self.base._button(self.base.card, "بازگشایی نشست", self._submit).pack(fill="x", padx=32, pady=(13, 7))
        tk.Button(
            self.base.card, text="خروج و ورود با حساب دیگر", command=self.on_switch_account,
            font=(font_family, 8), bg=self.base.colors["card"], fg=self.base.colors["navy_2"],
            activebackground=self.base.colors["card"], relief="flat", bd=0, cursor="hand2",
        ).pack(pady=(4, 10))
        self.password.focus_set()
        self.root.bind("<Return>", self._submit_event)

    def set_error(self, message):
        self.base.set_error(message)

    def _submit_event(self, _event=None):
        self._submit()
        return "break"

    def _submit(self):
        self.on_unlock(self.password.get())

    def destroy(self):
        self.root.unbind("<Return>")
        self.base.destroy()
