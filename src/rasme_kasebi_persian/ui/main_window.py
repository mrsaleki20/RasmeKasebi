"""Persian Tkinter desktop shell for Rasme Kasebi.

Dashboard content is supplied through a data-source boundary. Until the new
database and application services are connected, the default source is empty
and no fabricated business figures or records are displayed.
"""
import tkinter as tk
from tkinter import ttk, messagebox
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from datetime import date, datetime
import time
import threading
import traceback

from rasme_kasebi_persian.core.jalali import (
    format_jalali, format_local_jalali_datetime, to_persian_digits,
)
from rasme_kasebi_persian.feature_flags import BALE_TEST_ACCESS_ENABLED, INQUIRY_MENU_ENABLED
from rasme_kasebi_persian.build_policy import (
    IDENTITY_SETTINGS_DEVELOPMENT_PREVIEW, identity_settings_page_access,
    DEVELOPMENT_UI_PREVIEW_ALL_MODULES, DEVELOPMENT_BALE_LIVE_TEST,
)
from rasme_kasebi_persian.ui.dashboard_data import EmptyDashboardDataSource
from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.menu_positioning import place_toplevel_popup
from rasme_kasebi_persian.ui.financial_accounts_report import FinancialAccountTurnoverReportFrame
from rasme_kasebi_persian.ui.bank_operations_screen import BankOperationsFrame
from rasme_kasebi_persian.ui.operational_reports import OperationalReportFrame
from rasme_kasebi_persian.ui.customer_ranking_screen import CustomerRankingFrame
from rasme_kasebi_persian.ui.customer_bale_module import CustomerBaleModuleFrame
from rasme_kasebi_persian.ui.customer_club_screen import CustomerClubFrame
from rasme_kasebi_persian.ui.language_style import (
    LanguageStyleStore, install_messagebox_translation, set_language_style,
)
from rasme_kasebi_persian.ui.party_management_screen import PartyManagementFrame
from rasme_kasebi_persian.ui.consignment_screen import ConsignmentManagementFrame, ConsignmentReceiptView
from rasme_kasebi_persian.ui.consignment_return_screen import ConsignmentReturnFrame
from rasme_kasebi_persian.ui.persian_input import install_global_persian_input
from rasme_kasebi_persian.ui.rtl_layout import apply_rtl_widget_tree, install_global_rtl_layout
from rasme_kasebi_persian.ui.kodkhoda_layout import configure_kodkhoda_treeview, configure_kodkhoda_tree_rows, insert_kodkhoda_row, theme_colors, build_rtl_caption_button, button_contrast_foreground
from rasme_kasebi_persian.ui.ui_standard import (
    install_ui_standard, configure_ui_standard_styles, apply_ui_standard_tree,
)
from rasme_kasebi_persian.ui.catalog_management_screen import CatalogManagementFrame
from rasme_kasebi_persian.ui.backup_screen import BackupFrame
from rasme_kasebi_persian.ui.bale_screens import BaleSettingsFrame, OutboxFrame, SendLogFrame
from rasme_kasebi_persian.ui.bale_management_reports_screen import BaleManagementReportsFrame
from rasme_kasebi_persian.ui.bale_operator_inbox import BaleOperatorInboxDialog
from rasme_kasebi_persian.application.bale_operator_inbox_aggregate import BaleOperatorInboxAggregateService
from rasme_kasebi_persian.ui.users_screen import UsersManagementFrame
from rasme_kasebi_persian.ui.system_settings_screen import SystemSettingsFrame
from rasme_kasebi_persian.ui.about_screen import AboutFrame
from rasme_kasebi_persian.ui.help_center import HelpCenterFrame
from rasme_kasebi_persian.ui.party_ledger_screen import PartyLedgerFrame, LEDGER_KINDS
from rasme_kasebi_persian.ui.ledger_reports_screen import LedgerReportFrame, REPORT_KINDS
from rasme_kasebi_persian.ui.inventory_screen import InventoryManagementFrame
from rasme_kasebi_persian.ui.inventory_valuation_screen import InventoryValuationSettingsFrame
from rasme_kasebi_persian.ui.purchase_screen import PurchaseManagementFrame
from rasme_kasebi_persian.ui.sales_screen import (
    SalesCommissionReportWindow, SalesManagementFrame, SalesProformaManagementFrame,
    SalesDeliveryManagementFrame, SalesDeliveryTrackingFrame,
)
from rasme_kasebi_persian.ui.sample_dispatch_screen import SampleDispatchFrame
from rasme_kasebi_persian.ui.vat_settings_screen import VatSettingsFrame
from rasme_kasebi_persian.ui.print_settings_screen import PrintSettingsFrame
from rasme_kasebi_persian.ui.bulk_import_settings_screen import BulkImportSettingsFrame
from rasme_kasebi_persian.ui.dashboard_settings_screen import DashboardSettingsFrame
from rasme_kasebi_persian.ui.session_settings_screen import SessionSettingsFrame
from rasme_kasebi_persian.ui.dashboard_preferences import DashboardPreferencesStore, DASHBOARD_DEFAULTS
from rasme_kasebi_persian.ui.financial_transactions_screen import FinancialTransactionFrame
from rasme_kasebi_persian.ui.broker_commission_screen import BrokerCommissionManagementFrame
from rasme_kasebi_persian.ui.cheque_management_screen import ChequeManagementFrame
from rasme_kasebi_persian.ui.cheque_inquiry_screen import ChequeInquiryFrame
from rasme_kasebi_persian.ui.accounting_documents_screen import (
    AccountingDocumentsFrame, InvoiceFinancialHistoryFrame,
)
from rasme_kasebi_persian.ui.wait_dialog import DelayedWaitDialog
from rasme_kasebi_persian.ui.audit_helpers import record_ui_audit
from rasme_kasebi_persian.ui.font_preferences import FontPreferencesStore, DEFAULT_FONT_SIZE
from rasme_kasebi_persian.ui.font_settings_screen import FontSettingsFrame
from rasme_shared_core.persian_text import (
    normalize_persian_display, rtl_text_run, rtl_money_text, to_standard_digits,
)
from rasme_shared_core.cheque_alerts import (
    ChequeAlertPreferencesStore, ChequeAlertService,
    normalize_cheque_alert_preferences, list_startup_due_cheques,
)
from rasme_shared_core.financial_setup import CURRENCY_TITLES
from rasme_shared_core.diagnostics import diagnostic_timed, log_event
from rasme_shared_core.attachments import AttachmentService


def _record_outbox_delivery_safely(auto_notifier, result):
    """Record optional customer-club diagnostics without breaking delivery work.

    This is a best-effort diagnostic hook: older service instances may not expose
    it, and diagnostic persistence must not break the outbox or retry loop.
    """
    recorder = getattr(auto_notifier, "record_outbox_delivery", None) if auto_notifier is not None else None
    if not callable(recorder):
        return False
    try:
        recorder(result)
        return True
    except Exception:
        return False


APP_LANGUAGE_CODE = "fa"
APP_LANGUAGE_NAME = "فارسی"
DEFAULT_THEME_NAME = "ذغالی و طلایی"

# Page-owned view objects must be released when their content frame is replaced.
# Keeping these references alive retains stale widget trees/data and can leave
# delayed callbacks running after the user has left a screen.
_PAGE_VIEW_ATTRIBUTES = (
    "report_view", "customer_ranking_view", "customer_bale_view", "customer_club_view", "session_settings_view", "print_settings_view", "broker_commission_view",
    "dashboard_settings_view", "bulk_import_view", "bank_operations_view",
    "financial_transaction_view", "cheque_view", "accounting_documents_view",
    "invoice_financial_history_view", "vat_settings_view", "party_view",
    "ledger_view", "ledger_report_view", "bale_view", "bale_management_reports_view", "about_view",
    "users_view", "backup_view", "inventory_view", "purchase_view",
    "sales_view", "sales_delivery_view", "sales_delivery_tracking_view", "sample_dispatch_view",
    "consignment_return_view", "consignment_view", "catalog_view", "font_settings_view", "help_center_view",
)



THEMES = {
    "آبی سرمه‌ای و فیروزه‌ای": {
        "navy": "#102B40", "navy_2": "#1A405A", "accent": "#0C9D96",
        "accent_soft": "#D2EFEB", "bg": "#E7EEF5", "card": "#F6F9FC",
        "text": "#172B3A", "muted": "#536C7F", "border": "#587F9D",
        "active": "#CDE9E5", "success": "#20845C", "warning": "#B7791F",
        "danger": "#D94B4B", "blue": "#356F9A", "orange": "#F2A43A",
        # Dedicated dashboard palette; the established form and print palettes remain untouched.
        "dash_bg": "#EFF3F8", "dash_card": "#FFFFFF",
        "dash_grid": "#D6E0E9", "dash_row_alt": "#F5F8FB",
        "dash_navy": "#14334F", "dash_green": "#0EAA7C",
        "dash_blue": "#3789E5", "dash_orange": "#F5AC3B",
        "dash_chart_top": "#08B79B", "dash_chart_bottom": "#75BCE0",
        "dash_muted": "#6C8095", "dash_text": "#172E46",
    },
    "آبی آسمانی و سفید": {
        "navy": "#17679D", "navy_2": "#2B86BD", "accent": "#55B8E8",
        "accent_soft": "#E1F3FC", "bg": "#F0F8FE", "card": "#FFFFFF",
        "text": "#183447", "muted": "#68869A", "border": "#9BCBE7",
        "active": "#D8F0FB", "success": "#25845D", "warning": "#B7791F",
        "danger": "#D94B4B", "blue": "#3487D8", "orange": "#F2A43A",
    },
    "ذغالی و طلایی": {
        "navy": "#292D32", "navy_2": "#3B4148", "accent": "#D8B64C",
        "accent_soft": "#F6F0D9", "bg": "#F2F2F0", "card": "#FFFFFF",
        "text": "#262B30", "muted": "#747A80", "border": "#A99A68",
        "active": "#F7F0D8", "success": "#287C58", "warning": "#AD771C",
        "danger": "#C84B43", "blue": "#557D9B", "orange": "#C18A2C",
    },
}


def resolve_shell_theme_colors(theme_name=None):
    """Merge shell and shared-widget palettes so every UI receives both key sets."""
    selected = theme_name if theme_name in THEMES else DEFAULT_THEME_NAME
    resolved = theme_colors(selected)
    # The shell uses legacy names (bg/card/active), while reusable widgets use
    # background/surface/input/button/navigation. Keep both sets in one palette.
    resolved.update(THEMES[selected])
    resolved.setdefault("navigation", resolved.get("navy_2", resolved["navy"]))
    resolved.setdefault("primary", resolved["accent"])
    return resolved


# صفحه‌های مستقل و مرکز راهنمایی و پشتیبانی از زیرمنوی یکپارچهٔ «تنظیمات» باز می‌شوند.
# محتوای راهنما برای همهٔ کاربران واردشده قابل دسترسی باقی می‌ماند.
SETTINGS_DIRECT_PAGES = ["مدیریت مجوزها", "درباره نرم‌افزار", "مرکز راهنمایی و پشتیبانی"]
SETTINGS_MENU_PAGES = ["تنظیمات سیستم"] + SETTINGS_DIRECT_PAGES
SYSTEM_SETTINGS_CHILD_PAGES = [
    "کاربران و سطح دسترسی", "خدمات تأیید شماره و احراز هویت",
    "تنظیمات نشست", "پشتیبان‌گیری", "ورود گروهی اطلاعات", "تنظیمات چاپ",
    "مدیریت داشبورد", "پوسته ظاهری", "تنظیم فونت و اندازه نوشته",
]

# منوهای اصلی مطابق چیدمان تأییدشده؛ ترتیب سایر منوها بدون تغییر نگه داشته شده است.
# نام‌های نمایشی جدید به مسیرهای داخلی موجود نگاشت می‌شوند تا داده و مجوزها حفظ شوند.
MENUS = [
    ("صفحه اصلی", []),
    ("اطلاعات پایه", ["مشخصات بنگاه", "صندوق‌ها و حساب‌های بانکی", "اشخاص و طرف‌حساب‌ها", "استعلامات آنلاین", "گروه کالاها", "مدیریت کالاها", "واحدهای اندازه‌گیری", "انبارها"]),
    ("محموله‌ها", ["ثبت محموله جدید", "فهرست محموله‌ها", "ثبت و فهرست عودت بار"]),
    ("خرید", ["فاکتور خرید", "برگشت از خرید", "فهرست خریدها"]),
    ("فروش", ["فاکتور فروش", "ارسال نمونه کالا", "پیش‌فاکتور فروش", "برگشت از فروش", "فهرست فاکتورهای فروش", "حواله‌های تحویل", "پیگیری وضعیت تحویل کالا"]),
    ("امور مالی", ["دریافت", "پرداخت", "سایر هزینه‌ها", "عملیات چک", "عملیات بانک", "گردش مالی فاکتورها", "اسناد حسابداری", "دفتر حساب خریدار", "حساب صاحبان بار", "حساب تأمین‌کنندگان", "مدیریت واسطه‌گر و پورسانت"]),
    ("مالیات", ["گزارش فصلی مالیات بر ارزش افزوده", "تنظیمات مالیاتی"]),
    ("ارتباطات", ["تنظیمات پیام‌رسان بله", "صف پیام‌های خروجی", "گزارش ارسال‌ها", "گزارش مدیریتی بله"]),
    ("باشگاه مشتریان", ["نمای کلی باشگاه مشتریان", "رتبه‌بندی و عملکرد مشتریان"]),
    ("گزارش‌ها", [
        "گزارش محموله‌ها و صاحبان بار", "گزارش موجودی انبار", "گزارش ورود و خروج کالا",
        "گزارش خرید و فروش", "گزارش عودت‌ها", "گزارش حواله‌های تحویل", "گزارش گردش کالا",
        "گزارش صورتحساب اشخاص", "گزارش اسناد دریافتی و پرداختی", "گزارش تراز سود و زیان",
        "گزارش تراز کل",
        # گزارش صندوق و بانک در یک صفحهٔ جامع گردش و موجودی ادغام شده است.
        "گزارش گردش صندوق و حساب‌های بانکی", "دفتر حق‌العمل و عملکرد صاحبان بار",
    ]),
    # مرکز تنظیمات سیستم از زیرمنوی «تنظیمات» باز می‌شود؛ دکمهٔ مستقل ندارد.
    ("تنظیمات", SETTINGS_MENU_PAGES),
]

MENU_PAGE_ALIASES = {
    "نمای کلی باشگاه مشتریان": "باشگاه مشتریان",
    "مرکز راهنمای الماس": "مرکز راهنمایی و پشتیبانی",
    # نام قبلی برای لینک‌ها و تنظیمات قدیمی همچنان به صفحه مستقل استعلامات آنلاین می‌رسد.
    "استعلام‌های چک صیادی": "استعلامات آنلاین",
    # مسیرهای قدیمی فهرست و خلاصه صندوق/بانک به گزارش جامع گردش هدایت می‌شوند.
    "گزارش صندوق‌ها و حساب‌های بانکی": "گزارش گردش صندوق و حساب‌های بانکی",
    "فهرست صندوق‌ها و حساب‌های بانکی": "گزارش گردش صندوق و حساب‌های بانکی",
    "خلاصه وضعیت صندوق‌ها و بانک‌ها": "گزارش گردش صندوق و حساب‌های بانکی",
    # نگاشت مسیرهای قدیمی فقط برای سازگاری؛ این گزارش‌ها در منو نمایش داده نمی‌شوند.
    "گزارش بانک": "گزارش گردش صندوق و حساب‌های بانکی",
    "گزارش تراز کالاها": "گزارش موجودی انبار",
    "ثبت محموله جدید": "ثبت محموله امانی",
    "ثبت و فهرست عودت بار": "عودت بار",
    "فهرست فاکتورهای فروش": "فهرست فروش‌ها",
    "پیش‌فاکتور خرید": "فهرست خریدها",
    "حواله‌های تحویل": "حواله تحویل",
    "موجودی انبار": "موجودی کلی انبار",
    "مجوز و فعال‌سازی": "مدیریت مجوزها",
    "درباره نرم‌افزار": "درباره برنامه",
}

# گزارش‌هایی که در این نسخه صفحه/خروجی واقعی دارند به ماژول اجرایی مربوط متصل‌اند.
REPORT_PAGE_ROUTES = {
    "گزارش موجودی انبار": ("موجودی کلی انبار", "inventory_reports"),
    "گزارش ورود و خروج کالا": ("موجودی کلی انبار", "inventory_documents"),
    "گزارش گردش کالا": ("موجودی کلی انبار", "inventory_history"),
}

OPERATIONAL_REPORT_PAGES = {
    "گزارش محموله‌ها و صاحبان بار": "گزارش محموله‌ها و صاحبان بار",
    "گزارش عودت‌ها": "گزارش عودت‌ها",
    "گزارش حواله‌های تحویل": "گزارش حواله‌های تحویل",
    "گزارش خرید و فروش": "گزارش خرید و فروش",
}

LEDGER_PAGE_KINDS = {item["page"]: key for key, item in LEDGER_KINDS.items()}
LEDGER_REPORT_PAGE_KINDS = {item["page"]: key for key, item in REPORT_KINDS.items()}
BALE_PAGE_CLASSES = {
    "تنظیمات پیام‌رسان بله": BaleSettingsFrame, "صف پیام‌های خروجی": OutboxFrame,
    "گزارش ارسال‌ها": SendLogFrame,
}

REPORT_PAGES_NOT_READY = set()

PAGE_DESCRIPTIONS = {
    "مرکز راهنمایی و پشتیبانی": "آموزش مرحله‌به‌مرحله، پاسخ پرسش‌های پرتکرار و راه‌های ارتباط با پشتیبانی؛ بخش آموزش و جست‌وجو بدون اینترنت در دسترس است.",
    "داشبورد": "خلاصه مدیریتی فروش، موجودی، محموله‌ها، مطالبات و بدهی‌ها بر اساس اطلاعات ثبت‌شده در نرم‌افزار.",
    "فاکتور خرید": "ثبت فاکتور خرید قطعی و پیش‌نویس؛ خرید متعلق به فروشگاه است و پس از قطعی‌سازی به‌عنوان منبع مستقل وارد موجودی می‌شود.",
    "ارسال نمونه کالا": "ثبت ارسال نمونه بدون مبلغ و مالیات؛ مقدار نمونه از محموله یا منبع موجودی انتخاب‌شده کسر می‌شود و سابقه‌اش توی ریز حساب‌وکتاب مشتری و صاحب جنس باقی می‌مونه.",
    "فهرست خریدها": "جست‌وجو و پیگیری فاکتورهای خرید، وضعیت قطعی‌سازی و ثبت در موجودی؛ همراه با چاپ و اکسل.",
    "برگشت از خرید": "ثبت برگشت کامل یا جزئی از فاکتور خرید قطعی، با کنترل مقدار قابل برگشت، اصلاح موجودی و محاسبه اعتبار تأمین‌کننده.",
    "فاکتور فروش": "ثبت فروش با بسته‌بندی دلخواه، قیمت هر بسته، وزن خالص و تخصیص به چند صاحب بار/علامت بار.",
    "پیش‌فاکتور فروش": "ثبت پیشنهاد فروش؛ بدون کسر موجودی یا ایجاد طلب قطعی و قابل تبدیل به فاکتور فروش.",
    "برگشت از فروش": "ثبت برگشت کامل یا جزئی بر اساس فاکتور اصلی، تعیین وضعیت کالا و اصلاح حساب خریدار و مالیات.",
    "برگشت از خرید": "ثبت برگشت کالا به فروشنده و اصلاح موجودی خرید، حساب تأمین‌کننده و اعتبار مالیاتی خرید.",
    "گزارش فصلی مالیات بر ارزش افزوده": "جمع‌بندی داخلی فاکتورهای قطعی خرید، فروش و اسناد برگشت در فصل شمسی؛ بدون اتصال یا ارسال به سامانه مؤدیان.",
    "دریافت": "ثبت دریافت ترکیبی از طرف حساب؛ امکان تفکیک مبلغ بین نقد موجود در صندوق، واریز به حساب بانکی و چک جدید یا چک ثبت‌شده قبلی.",
    "پرداخت": "ثبت پرداخت ترکیبی به طرف حساب؛ امکان تفکیک مبلغ بین نقد صندوق، انتقال بانکی و چک پرداختی یا واگذاری چک دریافتی ثبت‌شده.",
    "سایر هزینه‌ها": "ثبت یکپارچه هزینه‌های متفرقه و جاری با انتخاب سرفصل هزینه، صندوق یا حساب بانکی، چک پرداختی، تاریخ، شرح و مدارک مستند؛ هر ثبت در دفترکل نیز سند متوازن دارد.",
    "عملیات چک": "دفتر جست‌وجو و مدیریت چک‌های دریافتی و پرداختی؛ شامل برگشت، وصول نقدی، خواباندن به حساب بانکی، تأیید دستی پاس‌شدن، اصلاح کنترل‌شده و مشاهده سوابق چک‌های برگشتی.",
    "استعلامات آنلاین": "دسترسی یکپارچه به احراز هویت و تطبیق اطلاعات، استعلامات چک و خدمات بانکی و اعتبارسنجی. مواردی که مشخصات رسمی API آن‌ها تأیید نشده، تا تکمیل بررسی غیرفعال می‌مانند.",
    "عملیات بانک": "ثبت انتقال داخلی بین حساب‌های بانکی تعریف‌شده یا ثبت انتقال بانکی انجام‌شده به اشخاص؛ با کنترل موجودی حساب مبدأ و ثبت سند متوازن در دفترکل.",
    "گزارش گردش صندوق و حساب‌های بانکی": "گردش ورودی و خروجی هر صندوق و حساب بانکی بر اساس اسناد قطعی دفترکل؛ همراه با مانده ابتدای دوره، مانده پس از هر عملیات و مانده پایان دوره.",
    "دفتر حق‌العمل و عملکرد صاحبان بار": "دفتر ثبت‌شده و قابل‌ردیابی فروش هر محموله امانی؛ شامل صاحب بار، علامت بار، شماره محموله، فاکتور، مشتری، مقدار فروش، مانده موجودی، قیمت فروش، حق‌العمل و طلب صاحب بار. این دفتر تعهدات محاسبه‌شده را نشان می‌دهد و جایگزین ثبت پرداخت و تسویه در امور مالی نیست.",
    "اسناد حسابداری": "ثبت و پیگیری اسناد تعدیلی و توضیح اختلافات مالی؛ هر سند با ردیف‌های بدهکار و بستانکار متوازن و اگه لازم شد متصل به فاکتور، طرف حساب یا محموله ثبت می‌شود. این بخش جایگزین دریافت یا پرداخت واقعی وجه نیست.",
    "گردش مالی فاکتورها": "مشاهده زنجیره کامل مالی هر فاکتور، از ثبت اولیه تا دریافت‌ها، پرداخت‌ها، تخصیص پیش‌پرداخت، برگشت، اسناد تعدیلی و مانده تسویه؛ شامل فاکتورهای باز و تسویه‌شده.",
    "گروه کالاها": "تعریف گروه‌ها و زیرگروه‌های کالا برای سامان‌دهی فهرست کالاها.",
    "مدیریت کالاها": "ثبت کالا، تعیین واحد پایهٔ موجودی و معرفی واحدهای ورود و فروش.",
    "واحدهای اندازه‌گیری": "مدیریت واحدهای وزن، تعداد و واحدهای سفارشی مورد استفاده در کالاها.",
    "انبارها": "تعریف انبارهای کسب‌وکار و مدیریت وضعیت هر انبار.",
    "موجودی کلی انبار": "نمایش موجودی خریداری‌شده متعلق به فروشگاه و موجودی امانی صاحبان بار به‌صورت منابع مستقل؛ همراه با فیلتر انبار، تأمین‌کننده/صاحب بار و سوابق گردش.",
    "گزارش محموله‌ها و صاحبان بار": "فهرست ردیف‌به‌ردیف محموله‌های ثبت‌شده به تفکیک صاحب بار، انبار، کالا، علامت بار، وضعیت و مقدار تحویلی؛ با فیلتر، چاپ و اکسل.",
    "گزارش موجودی انبار": "خروجی موجودی امانی، خریداری‌شده و تجمیعی از صفحه عملیاتی موجودی انبار.",
    "گزارش ورود و خروج کالا": "فهرست اسناد گردش و ورود و خروج موجودی از صفحه انبار.",
    "گزارش خرید و فروش": "گزارش ردیفی فاکتورهای خرید و فروش؛ همراه با جست‌وجو، فیلتر نوع عملیات و وضعیت، بازه تاریخ شمسی، مقدار، قیمت، تخفیف، مالیات، مبلغ سند، چاپ و اکسل. مبلغ نهایی فاکتور در هر ردیف کالا تکرار می‌شود و جمع مبالغ از اسناد یکتا محاسبه می‌شود.",
    "گزارش عودت‌ها": "گزارش ردیف‌به‌ردیف عودت بار امانی، برگشت از خرید و برگشت از فروش؛ همراه با سند مرجع، علت، مقدار و وضعیت.",
    "گزارش حواله‌های تحویل": "گزارش حواله‌های قطعی تحویل به تفکیک مشتری، فاکتور، تحویل‌گیرنده، انبار، کالا و مقدار تحویل‌شده.",
    "گزارش گردش کالا": "کارت گردش کالای انتخاب‌شده در صفحه موجودی انبار.",
    "گزارش صورتحساب اشخاص": "صورتحساب یکپارچه اشخاص؛ در نسخه فعلی گزارش مستقل ندارد.",
    "گزارش اسناد دریافتی و پرداختی": "گزارش یکپارچه چک‌های دریافتی و پرداختی با فیلتر نوع و وضعیت، چاپ و مشاهده سوابق و منشأ سند.",
    "گزارش تراز سود و زیان": "گزارش محاسبه‌شده سود و زیان؛ در نسخه فعلی خروجی مستقل تأییدشده ندارد.",
    "گزارش تراز کل": "گزارش تراز کل حساب‌ها؛ در نسخه فعلی صفحه چاپ و گزارش مستقل آماده نیست.",
    "تنظیمات پیام‌رسان بله": "تنظیم ربات داخلی اپراتورها و صف پیام‌های سازمانی.",
    "گزارش مدیریتی بله": "تهیه و ارسال خلاصهٔ مدیریتی فروش، خرید، انبار، محموله‌ها، مالی و فعالیت ثبت‌شدهٔ کارکنان؛ نیازمند مجوز مستقل گزارش مدیریتی بله و مجوز پیام‌رسان بله.",
    "ربات مشتریان بله": "ماژول مستقل ربات اختصاصی هر کسب‌وکار برای ارتباط با مشتریان و باشگاه مشتریان.",
    "ثبت محموله امانی": "ثبت صاحب بار، علامت بار، کالا، تعداد بسته، وزن ناخالص، ظرف و وزن خالص؛ همین فرم رسید دریافت بار را نیز صادر می‌کند.",
    "عودت بار": "ثبت برگشت کامل یا جزئی محموله به صاحب بار؛ همراه با علت هر قلم، مقدار با واحد اصلی، زمان، بسته‌بندی و اصلاح دفتر موجودی.",
    "حواله تحویل": "صدور حوالهٔ تحویل کالا به خریدار از روی فاکتور فروش؛ با ثبت تحویل جزئی یا کامل و مشخص‌بودن رسید محموله‌ای که هر مقدار از آن برداشت شده است.",
    "پیگیری وضعیت تحویل کالا": "پیگیری وضعیت تحویل فاکتورهای قطعی فروش؛ شامل تحویل‌نشده، تحویل بخشی و تحویل کامل، همراه با امکان صدور حواله برای فاکتور انتخابی.",
    "ورود گروهی اطلاعات": "دریافت قالب اکسل، بررسی ردیف‌ها و ثبت گروهی اشخاص، طرف‌حساب‌ها و کالاها.",
    "پشتیبان‌گیری": "تهیه و بررسی نسخهٔ پشتیبان، بازیابی اطلاعات و مدارک، و انتخاب مسیر دلخواه ذخیره‌سازی.",
    "تنظیمات نشست": "تنظیم شخصی قفل خودکار نشست برای حساب کاربری فعلی؛ انتخاب بازه ۱ تا ۱۲۰ دقیقه و درخواست مجدد رمز عبور پس از عدم فعالیت.",
    "تنظیمات چاپ": "انتخاب دائمی اندازه کاغذ، جهت صفحه، حاشیه‌ها و اجزای سربرگ و پانوشت برای همه اسناد چاپی.",
    "مدیریت داشبورد": "انتخاب شخصی کارت‌ها، نمودارها، هشدارها، فعالیت‌ها، محموله‌ها و میانبرهایی که در صفحه اصلی نمایش داده می‌شوند.",
    "انبارها و حساب‌های بانکی": "نمایش صندوق‌ها و حساب‌های بانکی، افزودن حساب‌های تازه و مشاهده مانده‌های افتتاحیه.",
}

PAGE_PERMISSION_REQUIREMENTS = {
    "داشبورد": ("dashboard.view",),
    "مشخصات بنگاه": ("business_profile.view", "business_profile.manage"),
    "اشخاص و طرف‌حساب‌ها": ("parties.view",),
    "کالاها و گروه کالا": ("products.view",),
    "واحدهای اندازه‌گیری": ("products.view",),
    "انبارها و حساب‌های بانکی": ("warehouses.view", "cashbank.view"),
    "صندوق‌ها و حساب‌های بانکی": ("cashbank.view",),
    "گروه کالاها": ("products.view",),
    "مدیریت کالاها": ("products.view",),
    "واحدهای اندازه‌گیری": ("products.view",),
    "انبارها": ("warehouses.view",),
    "ثبت محموله امانی": ("consignments.create",),
    "فهرست محموله‌ها": ("consignments.view",),
    "عودت بار": ("consignments.view", "consignments.return"),
    "موجودی کلی انبار": ("inventory.view",),
    "فاکتور خرید": ("purchases.view", "purchases.create"),
    "برگشت از خرید": ("purchases.return",),
    "فهرست خریدها": ("purchases.view",),
    "پیش‌فاکتور فروش": ("sales.view", "sales.create"),
    "فاکتور فروش": ("sales.view", "sales.create"),
    "ارسال نمونه کالا": ("sales.view", "sales.create"),
    "برگشت از فروش": ("sales.return",),
    "حواله تحویل": ("sales.view", "sales.post"),
    "پیگیری وضعیت تحویل کالا": ("sales.view",),
    "فهرست فروش‌ها": ("sales.view",),
    "دریافت": ("cashbank.view", "cashbank.create"),
    "پرداخت": ("cashbank.view", "cashbank.create"),
    "سایر هزینه‌ها": ("cashbank.view", "cashbank.create"),
    "عملیات چک": ("cashbank.view", "cashbank.create"),
    "استعلامات آنلاین": ("parties.view",),
    "عملیات بانک": ("cashbank.view",),
    "گزارش بانک": ("reports.view", "cashbank.view"),
    "گزارش مدیریتی بله": ("reports.view",),
    "دریافت وجه": ("cashbank.view", "cashbank.create"),
    "پرداخت وجه": ("cashbank.view", "cashbank.create"),
    "اسناد حسابداری": ("accounting.view", "accounting.create", "accounting.post"),
    "گردش مالی فاکتورها": ("accounting.view", "cashbank.view"),
    "دفتر حساب خریدار": ("accounting.view", "cashbank.view"),
    "حساب صاحبان بار": ("accounting.view",),
    "حساب تأمین‌کنندگان": ("accounting.view",),
    "مدیریت واسطه‌گر و پورسانت": ("sales.view", "accounting.view"),
    "گزارش فصلی مالیات بر ارزش افزوده": ("vat.view",),
    "تنظیمات مالیاتی": ("vat.view", "settings.view", "settings.manage"),
    "خدمات تأیید شماره و احراز هویت": ("settings.manage",),
    "تنظیمات نشست": ("dashboard.view",),
    "تنظیمات چاپ": ("settings.view", "settings.manage"),
    # Dashboard preferences are personal presentation choices; dashboard viewers may edit their own view.
    "مدیریت داشبورد": ("dashboard.view",),
    "مدیریت مجوزها": ("settings.manage",),
    "مجوز و فعال‌سازی": ("settings.manage",),
    "ورود گروهی اطلاعات": ("settings.manage",),
    # Bale pages are visible to read-only settings/report users and to managers;
    # actual queue mutation buttons remain restricted to settings.manage.
    "تنظیمات پیام‌رسان بله": ("settings.view", "settings.manage"),
    "ربات مشتریان بله": ("settings.view", "settings.manage"),
    "صف پیام‌های خروجی": ("settings.view", "settings.manage"),
    "گزارش ارسال‌ها": ("reports.view", "settings.view", "settings.manage"),
    "گزارش فروش": ("reports.view",),
    "گزارش خرید": ("reports.view",),
    "گزارش موجودی": ("reports.view",),
    "گزارش محموله‌ها": ("reports.view",),
    "گزارش مالی": ("reports.view", "accounting.view"),
    "فهرست صندوق‌ها و حساب‌های بانکی": ("reports.view", "cashbank.view"),
    "گزارش گردش صندوق و حساب‌های بانکی": ("reports.view", "cashbank.view"),
    "خلاصه وضعیت صندوق‌ها و بانک‌ها": ("reports.view", "cashbank.view"),
    "دفتر حق‌العمل و عملکرد صاحبان بار": ("reports.view", "sales.view"),
    "رتبه‌بندی و عملکرد مشتریان": ("reports.view", "sales.view"),
    "باشگاه مشتریان": ("sales.view",),
    "گزارش محموله‌ها و صاحبان بار": ("reports.view", "consignments.view"),
    "گزارش موجودی انبار": ("reports.view", "inventory.view"),
    "گزارش ورود و خروج کالا": ("reports.view", "inventory.view"),
    "گزارش خرید و فروش": ("reports.view", "purchases.view", "sales.view"),
    "گزارش عودت‌ها": ("reports.view", "consignments.view", "purchases.view", "sales.view"),
    "گزارش حواله‌های تحویل": ("reports.view", "sales.view"),
    "گزارش گردش کالا": ("reports.view", "inventory.view"),
    "گزارش صورتحساب اشخاص": ("reports.view", "parties.view"),
    "گزارش اسناد دریافتی و پرداختی": ("reports.view", "cashbank.view"),
    "گزارش بانک": ("reports.view", "cashbank.view"),
    "گزارش تراز سود و زیان": ("reports.view", "accounting.view"),
    "گزارش تراز کل": ("reports.view", "accounting.view"),
    "گزارش تراز کالاها": ("reports.view", "inventory.view"),
    "کاربران و سطح دسترسی": ("users.view", "roles.view"),
    "پشتیبان‌گیری": ("backup.create", "backup.restore"),
    # Appearance is a user-level preference, not an administrative action.
    "پوسته ظاهری": ("dashboard.view",),
    "تنظیم فونت و اندازه نوشته": ("dashboard.view",),
    "درباره برنامه": ("dashboard.view",),
    "تنظیمات سیستم": ("settings.manage",),
    "روش ارزش‌گذاری موجودی": ("settings.manage",),
}


_JALALI_MONTH_SHORT = {
    1: "فرو", 2: "ارد", 3: "خرد", 4: "تیر", 5: "مرد", 6: "شهر",
    7: "مهر", 8: "آبا", 9: "آذر", 10: "دی", 11: "بهم", 12: "اسف",
}


def _short_jalali_chart_label(value):
    """Return a compact, unambiguous day/month label for a 7-day chart."""
    parts = str(value or "").replace("-", "/").split("/")
    if len(parts) == 3:
        try:
            month = int(parts[1])
            day = to_persian_digits(str(parts[2]).zfill(2))
            month_name = _JALALI_MONTH_SHORT.get(month)
            if month_name:
                return "{} {}".format(day, month_name)
        except (TypeError, ValueError):
            pass
    return normalize_persian_display(value or "")


def dashboard_activity_display_text(value):
    """Compatibility renderer for activities from older data providers."""
    return rtl_text_run(value)


class RasmeKasebiWindow:
    def __init__(self, root, font_family="Vazirmatn", dashboard_data_source=None,
                 current_user_name="کاربر", on_logout=None, on_lock=None, permissions=(),
                 business_profile_service=None, on_edit_business_profile=None,
                 on_manage_financial_accounts=None, current_user_id=None,
                 financial_setup_service=None, on_show_financial_accounts_report=None, initial_theme_name=None,
                 on_theme_changed=None, party_service=None, catalog_service=None,
                 consignment_service=None, inventory_service=None, purchase_service=None,
                 sales_service=None, sample_dispatch_service=None, accounting_service=None, accounting_sync_service=None, consignment_database=None, data_directory=None,
                 user_display_name_resolver=None, module_access_policy=None, license_service=None, device_fingerprint="",
                 cheque_service=None, cheque_unavailable_log_path="", identity_service=None,
                 show_startup_cheque_due_alert=False, messaging_service=None, event_notifier=None,
                 on_license_changed=None, on_session_policy_changed=None,
                 phone_verification_service=None, identity_verification_service=None,
                 audit_trail_service=None, is_main_owner=False,
                 customer_club_bot_runtime=None, notification_bot_broker_service=None,
                 bale_settings_preview_service=None, current_user_login="",
                 bale_management_reports_service=None):
        self.root = root
        # Navigation callbacks can be scheduled while the window is still being
        # assembled. Initialize history before any widget or callback can use it.
        self._page_history = []
        self._page_save_callback = None
        self._page_save_enabled = False
        self.root._rasme_main_window_controller = self
        self.data_directory = data_directory
        self.current_user_id = current_user_id
        self.language_style_store = LanguageStyleStore(data_directory, current_user_id)
        self.language_style = self.language_style_store.load()
        set_language_style(self.language_style)
        self.root._rasme_language_style = self.language_style
        install_messagebox_translation()
        install_global_rtl_layout(self.root)
        self.language_code = APP_LANGUAGE_CODE
        install_global_persian_input(self.root)
        self.font_family = font_family
        self.current_user_name = normalize_persian_display(current_user_name or "کاربر")
        self.current_user_login = str(current_user_login or "").strip()
        self.on_logout = on_logout
        self.on_lock = on_lock
        self.permissions = set(permissions or ())
        self.is_main_owner = bool(is_main_owner)
        self.business_profile_service = business_profile_service
        self.on_edit_business_profile = on_edit_business_profile
        self.on_manage_financial_accounts = on_manage_financial_accounts
        self.on_show_financial_accounts_report = on_show_financial_accounts_report
        self.financial_setup_service = financial_setup_service
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.consignment_service = consignment_service
        self.inventory_service = inventory_service
        self.purchase_service = purchase_service
        self.sales_service = sales_service
        self.sample_dispatch_service = sample_dispatch_service
        self.accounting_service = accounting_service
        self.cheque_service = cheque_service
        self.identity_service = identity_service
        self.cheque_unavailable_log_path = str(cheque_unavailable_log_path or "")
        self.show_startup_cheque_due_alert = bool(show_startup_cheque_due_alert)
        self.messaging_service = messaging_service
        self.bale_settings_preview_service = bale_settings_preview_service
        self.bale_management_reports_service = bale_management_reports_service
        self.customer_club_bot_runtime = customer_club_bot_runtime
        self.notification_bot_broker_service = notification_bot_broker_service
        self._bale_outbox_job = None
        self._bale_retry_tick_count = 0
        self._bale_retry_worker_guard = threading.Lock()
        self._club_goal_notification_last_scan = 0.0
        self._bale_inbox_job = None
        self._bale_inbox_poll_guard = threading.Lock()
        self._bale_management_reports_job = None
        self._bale_management_reports_guard = threading.Lock()
        self._bale_management_reports_stopped = False
        self._bale_operator_dialog = None
        self.bale_inbox_button = None
        self.phone_verification_service = phone_verification_service
        self.identity_verification_service = identity_verification_service
        self.audit_trail_service = audit_trail_service
        self.root._rasme_audit_trail_service = audit_trail_service
        self.root._rasme_current_user_id = str(current_user_id or "unknown")
        self.root._rasme_current_user_name = self.current_user_name
        self.event_notifier = event_notifier
        if self.messaging_service is not None:
            self.root._rasme_approval_stamp_lookup = self._lookup_digital_approval_for_print
        self._startup_cheque_due_alert_shown = False
        self._startup_cheque_due_alert_job = None
        self.accounting_sync_service = accounting_sync_service
        self.consignment_database = consignment_database
        self.data_directory = data_directory
        self.font_preferences_store = (FontPreferencesStore(self.data_directory, current_user_id)
                                       if self.data_directory else None)
        font_preferences = (self.font_preferences_store.load(fallback_family=font_family)
                            if self.font_preferences_store is not None
                            else {"font_family": font_family, "font_size": DEFAULT_FONT_SIZE})
        self.font_family = font_preferences["font_family"]
        self.font_size = int(font_preferences["font_size"])
        self.root._rasme_ui_font_family = self.font_family
        self.root._rasme_ui_font_size = self.font_size
        self.attachment_service = None
        if self.data_directory:
            try:
                self.attachment_service = AttachmentService(self.data_directory)
                self.root._rasme_attachment_service = self.attachment_service
                if self.audit_trail_service is not None:
                    def _current_ui_audit_actor():
                        return (getattr(self.root, "_rasme_current_user_id", "unknown"),
                                getattr(self.root, "_rasme_current_user_name", "کاربر نامشخص"))
                    self.audit_trail_service.instrument_service(self.attachment_service, _current_ui_audit_actor)
            except Exception as attachment_error:
                self.root._rasme_attachment_service = None
                try:
                    messagebox.showwarning("فایل‌های ضمیمه",
                        "زیرساخت فایل‌های ضمیمه فعال نشد؛ سایر بخش‌های برنامه باز می‌شوند.\n{}".format(attachment_error),
                        parent=self.root)
                except Exception:
                    pass
        self.user_display_name_resolver = user_display_name_resolver
        # Shared read-only resolver used by all printable record metadata.
        self.root._rasme_user_display_name_resolver = user_display_name_resolver
        self.module_access_policy = module_access_policy
        self.license_service = license_service
        self.on_license_changed = on_license_changed
        self.on_session_policy_changed = on_session_policy_changed
        self.device_fingerprint = str(device_fingerprint or "")
        self.report_view = None
        self.on_theme_changed = on_theme_changed
        self.current_user_id = current_user_id
        self.root._rasme_financial_context = {
            "accounting_service": self.accounting_service,
            "accounting_sync_service": self.accounting_sync_service,
            "financial_setup_service": self.financial_setup_service,
            "party_service": self.party_service,
            "sales_service": self.sales_service,
            "purchase_service": self.purchase_service,
            "consignment_service": self.consignment_service,
            "cheque_service": self.cheque_service,
            "current_user_id": self.current_user_id,
            "permissions": self.permissions,
            "font_family": self.font_family,
            "theme_name": getattr(self, "theme_name", DEFAULT_THEME_NAME),
        }
        self.dashboard_preferences_store = (
            DashboardPreferencesStore(self.data_directory, self.current_user_id)
            if self.data_directory else None
        )
        self.dashboard_preferences = (
            self.dashboard_preferences_store.load()
            if self.dashboard_preferences_store is not None else dict(DASHBOARD_DEFAULTS)
        )
        self.cheque_alert_preferences_store = (
            ChequeAlertPreferencesStore(self.data_directory, self.current_user_id)
            if self.data_directory else None
        )
        self.cheque_alert_preferences = (
            self.cheque_alert_preferences_store.load()
            if self.cheque_alert_preferences_store is not None
            else normalize_cheque_alert_preferences()
        )
        self.cheque_alert_service = None
        cheque_database = getattr(self.cheque_service, "database", None)
        if cheque_database is not None:
            try:
                self.cheque_alert_service = ChequeAlertService(self.cheque_service)
            except Exception:
                # Reminder failures must not prevent the authoritative app from opening.
                self.cheque_alert_service = None
        self._cheque_alert_cache = []
        self._cheque_alert_signature = ()
        self._cheque_alert_job = None
        self._pending_dashboard_cheque_id = ""
        self.theme_name = initial_theme_name if initial_theme_name in THEMES else DEFAULT_THEME_NAME
        self.root._rasme_financial_context["theme_name"] = self.theme_name
        self.root._rasme_theme_name = self.theme_name
        self.colors = resolve_shell_theme_colors(self.theme_name)
        self.root._rasme_ui_palette = self.colors
        install_ui_standard(self.root, self.font_family, self.theme_name)
        self.current_page = "داشبورد"
        # All menu-driven navigation passes through one event-queue. Dispatch at
        # the next zero-delay Tk turn, coalesce duplicate requests, and avoid
        # an idle-only wait that can feel like a second page opening on slower PCs.
        self._input_actions_in_progress = set()
        self._pending_navigation_request = None
        self._pending_navigation_job = None
        self._navigation_in_progress = False
        self._active_navigation_key = None
        self._navigation_timings_ms = []
        self._navigation_last_duration_ms = 0.0
        self._navigation_runtime_ready = False
        self._navigation_wait_dialog = None
        self._navigation_worker = None
        # Guard page construction itself, not just menu callback dispatch.
        # Some Tk dialogs/widgets enter nested event loops; a second click can
        # otherwise re-enter show_page while the first page is only half built.
        self._page_build_in_progress = False
        self._page_build_target = None
        self._deferred_navigation_request = None
        self.menu_buttons = []
        self._active_dropdown = None
        self._clock_job = None
        self._lock_tooltip = None
        self._lock_tooltip_job = None
        self._last_date_text = ""
        self._last_minute_text = ""
        self._photo_refs = {}
        # The database/service layer can be connected here later. The default
        # is deliberately empty: the UI must never invent financial figures.
        self.dashboard_data_source = dashboard_data_source or EmptyDashboardDataSource()
        self.root.option_add("*Font", (self.font_family, self.font_size))
        self.root.option_add("*TCombobox*Listbox.font", (self.font_family, self.font_size))
        self.root.option_add("*TCombobox*Listbox.justify", "right")
        self.root.title("رسم کاسبی")
        self.root.geometry("1280x720")
        # Main shell minimums must never exceed the connected monitor.  The
        # page frames themselves already expand/contract with the shell.
        try:
            screen_width = int(self.root.winfo_screenwidth())
            screen_height = int(self.root.winfo_screenheight())
            self.root.minsize(
                max(360, min(1040, screen_width - 32)),
                max(300, min(640, screen_height - 88)),
            )
        except Exception:
            self.root.minsize(360, 300)
        self._center_window()
        self._build()
        # A click elsewhere dismisses an open menu. The ``all`` bindtag sees
        # clicks on child widgets created both before and after the shell; the
        # handler ignores clicks inside its own popup and menu headings.
        self._root_click_binding_id = self.root.bind_all(
            "<Button-1>", self._on_root_pointer_press, add="+"
        )
        self.show_page("داشبورد")
        self._tick_clock()
        self._schedule_bale_outbox_retry(4000)
        self._schedule_bale_operator_inbox(1800)
        self._schedule_bale_management_reports(12000)
        # Subsequent page construction runs through the delayed-wait dispatcher.
        self._navigation_runtime_ready = True
        self._schedule_cheque_alert_refresh()
        if self.show_startup_cheque_due_alert:
            # Run after the authenticated shell is laid out and maximized by its controller.
            self._startup_cheque_due_alert_job = self.root.after(450, self._show_startup_cheque_due_alert)
        self._schedule_cheque_digest(20000)
        # A transfer lock is terminal for this installation. Do not construct
        # an accessible business workspace on subsequent launches.
        try:
            self.root.after(250, self._enforce_persisted_transfer_lock)
        except Exception:
            pass

    def _enforce_persisted_transfer_lock(self):
        """Exit before allowing navigation when this installation was transferred."""
        try:
            from rasme_shared_core.license_transfer import read_transfer_state
            state = read_transfer_state(getattr(self, "data_directory", None))
        except Exception as exc:
            state = {"transfer_id": "نامشخص", "error": type(exc).__name__}
        if not state:
            return
        try:
            self.root.withdraw()
        except Exception:
            pass
        try:
            messagebox.showwarning(
                "این نصب برای انتقال قفل شده است",
                "مجوز این رایانه قبلاً برای انتقال مصرف شده است و این نصب قابل استفاده نیست.\n\n"
                "شناسهٔ پیگیری: {}\n\n"
                "برای ادامهٔ کار باید مجوز جدید روی رایانهٔ مقصد صادر شود. نسخهٔ پشتیبان اطلاعات حسابداری را می‌توان روی رایانهٔ دیگری که مجوز معتبر دارد بازیابی کرد.".format(
                    state.get("transfer_id", "—")
                ),
                parent=self.root,
            )
        finally:
            try:
                self.root.destroy()
            except Exception:
                pass

    def _schedule_cheque_digest(self, delay_ms):
        """خلاصهٔ سررسید چک‌ها حداکثر روزی یک‌بار ساخته می‌شود؛ بررسی هر چند ساعت تکرار می‌شود."""
        if self.event_notifier is None or self.cheque_service is None:
            return

        def run():
            try:
                self.event_notifier.run_due_digest(self.cheque_service)
            except Exception:
                pass
            try:
                self.root.after(3 * 3600 * 1000, run)
            except Exception:
                pass
        try:
            self.root.after(delay_ms, run)
        except Exception:
            pass

    def _lookup_digital_approval_for_print(self, document_type, document):
        """Lookup a Bale acknowledgement for the exact, currently printed revision."""
        if self.messaging_service is None or not document or not document.get("id"):
            return None
        try:
            from rasme_kasebi_persian.application.event_notifications import _approval_snapshot
            from rasme_kasebi_persian.ui.users_screen import _persian_datetime
            _snapshot, digest = _approval_snapshot(document_type, document)
            rows = self.messaging_service.list_approvals(
                document_type=document_type, document_id=document.get("id"), document_hash=digest, limit=20,
            )
            accepted = next((row for row in rows if row.get("status") == "accepted"), None)
            if not accepted:
                return None
            approval_id = str(accepted.get("id") or "")
            return {
                "status": "accepted",
                "display_id": "RK-ACK-{}".format(approval_id[:16].upper()),
                "party_name": accepted.get("party_name") or "",
                "callback_user_name": accepted.get("callback_user_name") or "",
                "responded_at": accepted.get("responded_at") or "",
                "responded_at_display": _persian_datetime(accepted.get("responded_at")),
                "document_no": accepted.get("document_no") or document.get("document_no") or "",
                "document_hash": digest,
            }
        except Exception:
            # Printing must remain available when the optional Bale module is locked.
            return None

    def _center_window(self):
        """Open the main shell maximized; first-run/auth cards stay centered inside it."""
        try:
            self.root.state("zoomed")
            self.root.update_idletasks()
            return
        except tk.TclError:
            pass
        try:
            self.root.attributes("-zoomed", True)
            self.root.update_idletasks()
            return
        except tk.TclError:
            pass
        try:
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            self.root.geometry("{}x{}+0+0".format(sw, sh))
        except tk.TclError:
            self.root.geometry("1280x800+0+0")

    def _build(self):
        self.root.configure(bg=self.colors["bg"])
        # The old tall header has been removed from the visual layout.  The
        # menu now occupies the first row of the application, with the compact
        # identity controls directly to its LEFT.  In RTL reading order, from
        # the menu towards the far left, the sequence is: time, date, user,
        # logout.  Logout is therefore the leftmost item in this strip.
        self.header = tk.Frame(self.root, bg=self.colors["navy"], height=0)
        self.header.pack_propagate(False)

        self.nav_host = tk.Frame(
            self.root, bg=self.colors["navy_2"],
            height=UI_METRICS["main_menu_height"],
        )
        self.nav_host.pack(side="top", fill="x")
        self.nav_host.pack_propagate(False)

        self.identity = tk.Frame(
            self.nav_host, bg=self.colors["navy"],
            width=UI_METRICS.get("nav_identity_width", 494),
            height=UI_METRICS["main_menu_height"],
        )
        self.identity.pack(side="left", fill="y", padx=(3, 0))
        self.identity.pack_propagate(False)
        self.identity_top = tk.Frame(
            self.identity, bg=self.colors["navy"],
            width=UI_METRICS.get("nav_identity_width", 494),
            height=UI_METRICS["main_menu_height"],
        )
        self.identity_top.pack(fill="both", expand=True)
        self.identity_top.pack_propagate(False)
        # Compatibility alias retained for clock-update logic and tests.
        self.clock_row = self.identity_top

        # نشانگر تاریخ به دو برچسب جدا تقسیم شده تا ترتیب بصری RTL قطعی باشد:
        # عنوان «تاریخ» در سمت راست و عددهای تاریخ بلافاصله در سمت چپ آن قرار می‌گیرند.
        self.date_var = tk.StringVar(value="")
        self.date_box = tk.Frame(self.identity_top, bg=self.colors["navy"], width=144, height=UI_METRICS["main_menu_height"])
        self.date_box.grid(row=0, column=3, sticky="nsew", padx=1, pady=0)
        self.date_box.grid_propagate(False)
        self.date_caption = tk.Label(
            self.date_box, text="تاریخ", font=(self.font_family, 9),
            bg=self.colors["navy"], fg="#E6EEF5", anchor="e", justify="right",
            bd=0, highlightthickness=0,
        )
        self.date_caption.pack(side="right", padx=(0, 3))
        self.date_label = tk.Label(
            self.date_box, textvariable=self.date_var, width=11,
            font=(self.font_family, 9), bg=self.colors["navy"],
            fg="#E6EEF5", anchor="e", justify="right", bd=0, highlightthickness=0,
        )
        self.date_label.pack(side="right", padx=(0, 4))

        self.time_box = tk.Frame(self.identity_top, bg=self.colors["navy"], width=120, height=UI_METRICS["main_menu_height"])
        self.time_box.grid(row=0, column=4, sticky="nsew", padx=1, pady=0)
        self.time_box.grid_propagate(False)
        self.time_caption = tk.Label(
            self.time_box, text="ساعت", font=(self.font_family, 9),
            bg=self.colors["navy"], fg="#E6EEF5", anchor="e", justify="right", bd=0,
            highlightthickness=0,
        )
        # Pack from the right so the Persian caption is rightmost and the
        # hour/minute value is immediately to its left (RTL reading order).
        self.time_caption.pack(side="right", padx=(0, 3))
        self.minute_var = tk.StringVar(value="۰۰:۰۰")
        self.minute_label = tk.Label(
            self.time_box, textvariable=self.minute_var, width=5,
            font=(self.font_family, 9), bg=self.colors["navy"],
            fg="#E6EEF5", anchor="e", justify="right", bd=0, highlightthickness=0,
        )
        self.minute_label.pack(side="right", padx=(0, 4))

        self.user_box = tk.Frame(self.identity_top, bg=self.colors["navy"], width=122, height=UI_METRICS["main_menu_height"])
        self.user_box.grid(row=0, column=2, sticky="nsew", padx=1, pady=0)
        self.user_box.grid_propagate(False)
        self.user_label = tk.Label(
            self.user_box, text=self.current_user_name, width=11,
            font=(self.font_family, 8, "bold"), bg=self.colors["navy"],
            fg="#FFFFFF", anchor="center", justify="center",
        )
        self.user_label.pack(fill="both", expand=True, padx=4)

        if self.on_lock is not None:
            # A small vector-drawn padlock is more legible than an emoji glyph,
            # whose appearance varies by Windows font and emoji support.
            self.lock_button = tk.Canvas(
                self.identity_top, width=38, height=UI_METRICS["main_menu_height"],
                bg=self.colors["navy_2"], highlightthickness=0, bd=0,
                cursor="hand2", takefocus=1,
            )
            self.lock_button.grid(row=0, column=0, sticky="nsew", padx=(2, 1), pady=3)
            self._paint_lock_button(self.colors["navy_2"])
            self.lock_button.bind("<Button-1>", self._activate_lock_button)
            self.lock_button.bind("<Return>", self._activate_lock_button)
            self.lock_button.bind("<space>", self._activate_lock_button)
            self.lock_button.bind("<Enter>", self._schedule_lock_tooltip)
            self.lock_button.bind("<Leave>", self._hide_lock_tooltip)
            self.lock_button.bind("<FocusIn>", self._schedule_lock_tooltip)
            self.lock_button.bind("<FocusOut>", self._hide_lock_tooltip)
        else:
            self.lock_placeholder = tk.Frame(self.identity_top, bg=self.colors["navy"], width=38)
            self.lock_placeholder.grid(row=0, column=0, sticky="nsew")
        if self.on_logout is not None:
            self.logout_button = tk.Button(
                self.identity_top, text="خروج", command=self.on_logout,
                font=(self.font_family, 9, "bold"), bg=self.colors["danger"], fg="#FFFFFF",
                activebackground=self.colors["navy_2"], activeforeground="#FFFFFF",
                relief="flat", bd=0, padx=5, pady=1, width=7,
                cursor="hand2", takefocus=1,
            )
            self.logout_button.grid(row=0, column=1, sticky="nsew", padx=(2, 1), pady=3)
        else:
            self.logout_placeholder = tk.Frame(self.identity_top, bg=self.colors["navy"], width=82)
            self.logout_placeholder.grid(row=0, column=1, sticky="nsew")

        for column, width in enumerate((38, 82, 122, 144, 120)):
            self.identity_top.grid_columnconfigure(column, minsize=width, weight=0)
        self.identity_top.grid_rowconfigure(0, minsize=UI_METRICS["main_menu_height"])

        self._build_horizontal_menus()

        self.page_header = tk.Frame(self.root, bg=self.colors["bg"], height=UI_METRICS["page_header_height"])
        self.page_header.pack(fill="x", padx=12, pady=(4, 1))
        self.page_header.pack_propagate(False)
        self.page_header_actions = tk.Frame(self.page_header, bg=self.colors["bg"])
        self.page_header_actions.pack(side="left", fill="y", padx=(2, 0), pady=2)
        self.context_help_button = tk.Button(
            self.page_header_actions, text="راهنمای این بخش", command=self._open_context_help,
            font=(self.font_family, 8, "bold"), bg=self.colors["button"], fg=self.colors["button_text"],
            activebackground=self.colors["accent_soft"], activeforeground=self.colors["text"],
            relief="flat", bd=0, padx=9, pady=4, cursor="hand2",
        )
        self.context_help_button.pack(fill="y")
        self.page_title = tk.Label(self.page_header, text="", font=(self.font_family, 13, "bold"),
                                   bg=self.colors["bg"], fg=self.colors["text"], anchor="e", justify="right")
        self.page_title.pack(anchor="e")
        self.page_desc = tk.Label(self.page_header, text="", font=(self.font_family, 9, "bold"),
                                  bg=self.colors["bg"], fg=self.colors["text"], anchor="e", justify="right")
        self.page_desc.pack(anchor="e", pady=(0, 0))
        # توضیح صفحه‌ها بلند است؛ بدون شکستن خط، انتهای جمله در پنجره‌های کوچک بریده می‌شد.
        self.page_header.bind(
            "<Configure>",
            lambda event: self.page_desc.configure(wraplength=max(320, int(event.width) - 40)),
            add="+",
        )

        # Keep a permanent viewport and swap complete page containers inside
        # it.  Pages are built in a hidden-behind staging frame so the user never
        # sees an empty content area while the previous page is destroyed and
        # the next page is still constructing its controls.
        self.content_host = tk.Frame(self.root, bg=self.colors["bg"])
        self.content = self.content_host
        self._active_page_container = None
        self._staging_page_container = None

        self.status = tk.Frame(self.root, bg=self.colors["navy"], height=27)
        self.status.pack(side="bottom", fill="x")
        self.status.pack_propagate(False)
        self.status_text = tk.Label(
            self.status,
            text="داشبورد بر اساس اطلاعات ثبت‌شدهٔ نرم‌افزار به‌روزرسانی می‌شود",
            font=(self.font_family, 8), bg=self.colors["navy"], fg="#E6EEF5", anchor="e",
        )
        self.status_text.pack(side="right", padx=14, fill="y")

        # No global page-level Back/Save buttons: navigation belongs to the
        # main menu and each form owns its own explicit save/cancel actions.
        self.content_host.pack(fill="both", expand=True, padx=UI_METRICS["main_content_padx"], pady=UI_METRICS["main_content_pady"])

    def _paint_lock_button(self, background):
        """Draw a recognizable closed-padlock icon independent of emoji fonts."""
        canvas = getattr(self, "lock_button", None)
        if canvas is None:
            return
        try:
            canvas.configure(bg=background)
            canvas.delete("lock-icon")
            white = "#FFFFFF"
            # Rounded shackle, followed by a solid body and a dark keyhole.
            canvas.create_line(
                12, 16, 12, 12, 13, 9, 15, 7, 18, 6,
                20, 6, 23, 7, 25, 9, 26, 12, 26, 16,
                smooth=True, splinesteps=16, fill=white, width=2.4,
                capstyle=tk.ROUND, joinstyle=tk.ROUND, tags="lock-icon",
            )
            canvas.create_rectangle(
                9, 14, 29, 29, fill=white, outline=white,
                width=1, tags="lock-icon",
            )
            canvas.create_oval(
                17, 18, 21, 22, fill=background, outline=background,
                tags="lock-icon",
            )
            canvas.create_line(
                19, 21, 19, 25, fill=background, width=2,
                capstyle=tk.ROUND, tags="lock-icon",
            )
        except tk.TclError:
            pass

    def _activate_lock_button(self, _event=None):
        """Activate the manual session lock by mouse or keyboard."""
        self._hide_lock_tooltip()
        if self.on_lock is not None:
            self.on_lock()
        return "break"

    def _schedule_lock_tooltip(self, _event=None):
        self._hide_lock_tooltip()
        self._paint_lock_button(self.colors["accent"])
        try:
            self._lock_tooltip_job = self.root.after(450, self._show_lock_tooltip)
        except tk.TclError:
            self._lock_tooltip_job = None

    def _show_lock_tooltip(self):
        self._lock_tooltip_job = None
        widget = getattr(self, "lock_button", None)
        if widget is None:
            return
        try:
            if not widget.winfo_exists():
                return
            tooltip = tk.Toplevel(self.root)
            tooltip.wm_overrideredirect(True)
            tooltip.configure(bg=self.colors["navy"])
            tk.Label(
                tooltip, text="قفل نشست",
                font=(self.font_family, 8), bg=self.colors["navy"],
                fg="#FFFFFF", padx=8, pady=4, bd=0,
            ).pack()
            tooltip.update_idletasks()
            x = widget.winfo_rootx() + max(0, (widget.winfo_width() - tooltip.winfo_width()) // 2)
            y = widget.winfo_rooty() + widget.winfo_height() + 2
            tooltip.geometry("+{}+{}".format(x, y))
            self._lock_tooltip = tooltip
        except tk.TclError:
            self._lock_tooltip = None

    def _hide_lock_tooltip(self, _event=None):
        job = getattr(self, "_lock_tooltip_job", None)
        self._lock_tooltip_job = None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass
        tooltip = getattr(self, "_lock_tooltip", None)
        self._lock_tooltip = None
        if tooltip is not None:
            try:
                tooltip.destroy()
            except tk.TclError:
                pass
        if getattr(self, "lock_button", None) is not None:
            try:
                self._paint_lock_button(self.colors["navy_2"])
            except (tk.TclError, AttributeError):
                pass

    def _refresh_page_navigation_state(self):
        # Kept as a compatibility hook; the shared footer controls were removed.
        return None

    def set_page_save_action(self, callback=None, enabled=True):
        # Form pages own their save actions; no application-wide save button exists.
        self._page_save_callback = None
        self._page_save_enabled = False
        return None

    def save_current_page(self):
        return False

    def go_back(self):
        history = getattr(self, "_page_history", None)
        if not isinstance(history, list):
            history = []
            self._page_history = history
        if history:
            previous = history.pop()
            self.show_page(previous, remember=False)
        elif self.current_page != "داشبورد":
            self.show_page("داشبورد", remember=False)
        else:
            return False
        return True

    def _on_vat_settings_saved(self):
        """Refresh VAT-dependent menu entries after global tax setting changes."""
        self._build_horizontal_menus()

    def _build_horizontal_menus(self):
        self._close_dropdown_menu(restore_focus=False)
        # Keep the persistent identity strip on the LEFT intact when menus
        # are rebuilt after theme/permission changes.  Only menu buttons are
        # replaced here.
        for old_button in tuple(self.menu_buttons):
            try:
                old_button.destroy()
            except tk.TclError:
                pass
        self.menu_buttons = []
        self.bale_inbox_button = None
        for title, items in MENUS:
            if title == "صفحه اصلی":
                if not self._can_open_page("داشبورد"):
                    continue
                visible_items = ()
                direct_command = lambda: self._request_navigation(
                    "داشبورد", callback=lambda: self.show_page("داشبورد"),
                    request_key=("menu-home", "داشبورد"),
                )
            else:
                vat_enabled_getter = getattr(self.financial_setup_service, "get_vat_enabled", None)
                vat_enabled = bool(vat_enabled_getter()) if callable(vat_enabled_getter) else True
                visible_items = [
                    item for item in items
                    if self._can_open_page(item)
                    and (DEVELOPMENT_UI_PREVIEW_ALL_MODULES or vat_enabled
                         or item != "گزارش فصلی مالیات بر ارزش افزوده")
                ]
                if not visible_items:
                    continue
                direct_command = None
            button = tk.Button(
                self.nav_host, text=title,
                font=(self.font_family, 9, "bold"),
                bg=self.colors["navy_2"], fg="#FFFFFF",
                activebackground=self.colors["accent"], activeforeground="#FFFFFF",
                relief="flat", bd=0, padx=7, pady=3, cursor="hand2",
                takefocus=0,
            )
            if direct_command is not None:
                button.configure(command=direct_command)
            else:
                button.configure(command=lambda b=button, entries=tuple(visible_items), key=title: self._run_input_action(
                    ("menu-heading", key), lambda: self._show_dropdown_menu(b, entries),
                ))
            button.pack(side="right", fill="y")
            button._dropdown_items = tuple(visible_items)
            button.bind("<Enter>", lambda _e, b=button: b.configure(bg=self.colors["accent"]))
            button.bind("<Leave>", lambda _e, b=button: b.configure(bg=self.colors["navy_2"]))
            self.menu_buttons.append(button)
        # Keep a one-click inbox entry visible on every page for users allowed
        # to administer the Bale module. Closing the popup does not resolve any
        # message; the badge remains until the inbox row is answered.
        if self._can_access_bale_operator_inbox():
            # Use the active theme's deep navigation color for a reliably
            # readable white label; the previous fixed blue/gold combinations
            # produced low contrast in several themes.
            inbox_bg = self.colors.get("navy", "#17324D")
            # A soft theme accent makes hover/active states distinct without
            # sacrificing contrast on the light sky/white and gold themes.
            inbox_hover = self.colors.get("accent_soft", inbox_bg)
            inbox_active = inbox_hover
            inbox_text = "#FFFFFF"
            inbox_hover_text = self.colors.get("text", "#172B3A")
            inbox_active_text = self.colors.get("text", "#172B3A")
            inbox_button = tk.Button(
                self.nav_host, text="✉ پیام‌های بله", command=self._open_bale_operator_inbox,
                font=(self.font_family, 9, "bold"), bg=inbox_bg, fg=inbox_text,
                activebackground=inbox_active, activeforeground=inbox_active_text,
                relief="raised", bd=1, padx=10, pady=4, cursor="hand2", takefocus=1,
                highlightthickness=1, highlightbackground=self.colors.get("border", inbox_bg),
                highlightcolor=self.colors.get("border", inbox_bg),
            )
            inbox_button.pack(side="left", fill="y", padx=(3, 5), pady=1)
            inbox_button.bind("<Enter>", lambda _e, b=inbox_button, c=inbox_hover, fg=inbox_hover_text: b.configure(bg=c, fg=fg))
            inbox_button.bind("<Leave>", lambda _e, b=inbox_button, c=inbox_bg: b.configure(bg=c, fg="#FFFFFF"))
            self.bale_inbox_button = inbox_button
            self.menu_buttons.append(inbox_button)

    def _close_dropdown_menu(self, focus_target=None, restore_focus=True):
        popup = self._active_dropdown
        self._active_dropdown = None
        if popup is not None:
            if getattr(self, "dashboard_cash_menu", None) is popup:
                self.dashboard_cash_menu = None
            # If focus has already moved to an editable field, preserve THAT
            # field.  Otherwise restore the widget that was focused before the
            # menu opened.  This avoids sending keyboard input to the root or a
            # destroyed borderless popup on Windows/Tk.
            if focus_target is None:
                try:
                    current_focus = self.root.focus_get()
                except tk.TclError:
                    current_focus = None
                if self._is_editable_text_widget(current_focus):
                    focus_target = current_focus
            if focus_target is None:
                focus_target = getattr(popup, "_rasme_return_focus", None)
            pending_focus_job = getattr(popup, "_rasme_focusout_job", None)
            if pending_focus_job:
                try:
                    self.root.after_cancel(pending_focus_job)
                except tk.TclError:
                    pass
                popup._rasme_focusout_job = None
            try:
                popup.grab_release()
            except tk.TclError:
                pass
            try:
                popup.destroy()
            except tk.TclError:
                pass
            if restore_focus:
                try:
                    self.root.after_idle(self._restore_keyboard_focus, focus_target)
                except tk.TclError:
                    pass

    @classmethod
    def _is_editable_text_widget(cls, widget):
        if widget is None:
            return False
        try:
            if widget.winfo_class() not in cls._TEXT_CLASSES:
                return False
            return str(widget.cget("state")) not in ("disabled", "readonly")
        except (tk.TclError, AttributeError):
            return False

    def _restore_keyboard_focus(self, target=None):
        """Give the keyboard back to a surviving editable control or the shell."""
        try:
            if not self.root.winfo_exists():
                return
            widget = target
            if widget is not None:
                try:
                    if not widget.winfo_exists() or not widget.winfo_ismapped():
                        widget = None
                except tk.TclError:
                    widget = None
            if widget is None:
                try:
                    candidate_path = self.root.focus_lastfor()
                    candidate = self.root.nametowidget(candidate_path) if candidate_path else None
                    widget = candidate if candidate is not None and candidate.winfo_exists() else self.root
                except (tk.TclError, KeyError, AttributeError):
                    widget = self.root
            widget.focus_force()
        except Exception:  # TclError, or KeyError for unmapped widget names
            pass

    _TEXT_CLASSES = ("TEntry", "Entry", "Text", "TCombobox", "TSpinbox", "Spinbox")

    def _ensure_text_focus(self, event):
        """A click on a text field must really move keyboard focus to it."""
        widget = getattr(event, "widget", None)
        try:
            if widget is None or widget.winfo_class() not in self._TEXT_CLASSES:
                return
            if str(widget.cget("state")) in ("disabled", "readonly"):
                return
            self.root.after_idle(self._restore_keyboard_focus, widget)
        except Exception:
            pass

    def _on_root_pointer_press(self, event):
        """Dismiss an open menu when the user clicks elsewhere in the main window."""
        self._ensure_text_focus(event)
        popup = self._active_dropdown
        if popup is None:
            return
        widget = getattr(event, "widget", None)
        if widget is None:
            self._close_dropdown_menu()
            return
        try:
            # Clicks inside the dropdown belong to the dropdown itself.
            if widget.winfo_toplevel() is popup:
                return
        except tk.TclError:
            self._close_dropdown_menu()
            return
        # Menu headings handle their own clicks: same heading toggles closed,
        # a different heading replaces the currently open dropdown.
        if any(widget is button for button in self.menu_buttons):
            return
        target = widget if self._is_editable_text_widget(widget) else None
        self._close_dropdown_menu(focus_target=target)

    def _open_context_help(self):
        """Open the offline guide for the page currently displayed."""
        current = getattr(self, "current_page", "داشبورد") or "داشبورد"
        self._help_origin_page = current
        self.show_page("مرکز راهنمایی و پشتیبانی")

    def _open_help_target(self, page):
        """Open the exact module/report linked by a guide, including report shortcuts."""
        if page in REPORT_PAGE_ROUTES or page in OPERATIONAL_REPORT_PAGES:
            opened = self._open_dropdown_page(page)
            if not opened:
                messagebox.showinfo(
                    "بخش مرتبط",
                    "این بخش در دسترس فعلی شما باز نشد. ممکن است به سطح دسترسی یا مجوز نیاز داشته باشد؛ با مدیر اصلی هماهنگ کنید.",
                    parent=self.root,
                )
            return opened
        return self.show_page(page)

    def _show_dropdown_menu(self, anchor_button, items):
        """Open or toggle a custom right-aligned dropdown."""
        if self._active_dropdown is not None:
            current_anchor = getattr(self._active_dropdown, "_rasme_anchor_button", None)
            if current_anchor is anchor_button:
                self._close_dropdown_menu()
                return None
            self._close_dropdown_menu(restore_focus=False)
        popup = tk.Toplevel(self.root)
        popup.withdraw()
        popup.overrideredirect(True)
        # Do not mark an override-redirect popup transient: on Windows Tk this
        # can let the window manager reposition it relative to the parent.
        popup.configure(bg=self.colors["border"])
        popup._rasme_anchor_button = anchor_button
        try:
            popup._rasme_return_focus = self.root.focus_get()
        except tk.TclError:
            popup._rasme_return_focus = None
        self._active_dropdown = popup

        outer = tk.Frame(
            popup, bg=self.colors["border"], highlightthickness=1,
            highlightbackground=self.colors["border"], bd=0,
        )
        outer.pack(fill="both", expand=True)
        content = tk.Frame(outer, bg=self.colors["card"], bd=0)
        content.pack(fill="both", expand=True, padx=1, pady=1)
        item_buttons = []
        item_rows = []
        for item in items:
            # Build each row from a full-width frame and a naturally-sized label
            # packed against the RIGHT edge.  This avoids relying on the native
            # Button text-layout implementation, which can ignore RTL anchoring
            # on some Windows/Tk combinations.
            item_row = tk.Frame(
                content, bg=self.colors["card"], bd=0,
                highlightthickness=0, cursor="hand2", height=38,
            )
            item_row.pack(fill="x", expand=True)
            item_row.pack_propagate(False)

            item_label = tk.Label(
                item_row, text=normalize_persian_display(item),
                anchor="e", justify="right", font=(self.font_family, 9),
                bg=self.colors["card"], fg=self.colors["text"],
                padx=0, pady=0, bd=0, cursor="hand2", takefocus=1,
            )
            # The label keeps its natural text width and is physically packed
            # from the right; the remaining blank area stays on its LEFT.
            item_label.pack(side="right", anchor="e", padx=(8, 14), pady=7)

            activate = lambda _event=None, page=item: self._activate_dropdown_item(page)
            item_row.bind("<Button-1>", activate)
            item_label.bind("<Button-1>", activate)
            item_label.bind("<Return>", activate)
            item_label.bind("<space>", activate)

            def on_enter(_event, row=item_row, label=item_label):
                row.configure(bg=self.colors["accent_soft"])
                label.configure(bg=self.colors["accent_soft"])

            def on_leave(_event, row=item_row, label=item_label):
                row.configure(bg=self.colors["card"])
                label.configure(bg=self.colors["card"])

            item_row.bind("<Enter>", on_enter)
            item_row.bind("<Leave>", on_leave)
            item_buttons.append(item_label)
            item_rows.append(item_row)

        popup.bind("<Escape>", lambda _event: self._close_dropdown_menu())
        popup.bind("<FocusOut>", lambda _event, win=popup: self._schedule_dropdown_dismiss(win), add="+")
        popup.bind("<Destroy>", lambda event, win=popup: self._cleanup_dropdown_popup_job(event, win), add="+")
        popup.update_idletasks()
        requested_width = max(
            anchor_button.winfo_width(),
            max((label.winfo_reqwidth() + 30 for label in item_buttons), default=220),
            220,
        )
        requested_height = sum(row.winfo_reqheight() for row in item_rows) + 4
        place_toplevel_popup(
            popup, anchor_button, requested_width, requested_height, align="right",
        )
        popup.lift(self.root)
        try:
            popup.focus_force()
        except tk.TclError:
            pass
        popup._menu_item_buttons = item_buttons  # Labels, kept for UI inspection/tests.
        popup._menu_item_rows = item_rows
        return popup

    def _cleanup_dropdown_popup_job(self, event, popup):
        """Cancel delayed focus work even when Tk destroys a popup indirectly."""
        if getattr(event, "widget", None) is not popup:
            return
        job = getattr(popup, "_rasme_focusout_job", None)
        if job:
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass
        popup._rasme_focusout_job = None

    def _schedule_dropdown_dismiss(self, popup):
        """Schedule focus-loss dismissal once and cancel it when the popup closes."""
        if popup is not self._active_dropdown:
            return
        existing = getattr(popup, "_rasme_focusout_job", None)
        if existing:
            try:
                self.root.after_cancel(existing)
            except tk.TclError:
                pass
        try:
            popup._rasme_focusout_job = self.root.after(
                120, self._dismiss_dropdown_if_unfocused, popup,
            )
        except tk.TclError:
            popup._rasme_focusout_job = None

    def _dismiss_dropdown_if_unfocused(self, popup):
        if popup is not self._active_dropdown:
            return
        popup._rasme_focusout_job = None
        try:
            focused = self.root.focus_get()
            if focused is None or focused.winfo_toplevel() is not popup:
                self._close_dropdown_menu()
        except tk.TclError:
            self._close_dropdown_menu()

    def _open_dropdown_page(self, page):
        self._close_dropdown_menu(restore_focus=False)
        if page in REPORT_PAGE_ROUTES or page in OPERATIONAL_REPORT_PAGES:
            if not self._can_open_page(page):
                return False
        if page in REPORT_PAGE_ROUTES:
            target_page, action_name = REPORT_PAGE_ROUTES[page]
            # Preserve a source row already selected on the inventory page.
            # When arriving from elsewhere, present a source picker instead of
            # silently returning because the newly-created table has no selection.
            existing_view = getattr(self, "inventory_view", None)
            already_on_inventory = self.current_page == target_page and existing_view is not None
            if action_name == "inventory_history" and already_on_inventory:
                if existing_view.tree.selection():
                    existing_view.show_history()
                else:
                    existing_view.open_history_source_picker()
                return True
            self.show_page(target_page)
            if self.current_page != target_page:
                return False
            if action_name == "inventory_reports":
                view = getattr(self, "inventory_view", None)
                if view is not None:
                    view.open_reports_dialog()
            elif action_name == "inventory_documents":
                view = getattr(self, "inventory_view", None)
                if view is not None:
                    view.show_documents()
            elif action_name == "inventory_history":
                view = getattr(self, "inventory_view", None)
                if view is not None:
                    view.open_history_source_picker()
            return True
        self.show_page(page)
        return True

    def _apply_language_style(self, style):
        """Apply a saved UI language style without touching business data."""
        self.language_style = set_language_style(style)
        self.root._rasme_language_style = self.language_style
        try:
            apply_rtl_widget_tree(self.root)
        except Exception:
            # Saving the preference must remain successful even if a stale widget
            # was destroyed during a concurrent page transition.
            pass
        return self.language_style

    def _can_open_page(self, page):
        page = MENU_PAGE_ALIASES.get(page, page)
        # Help and support material is intentionally available to every signed-in user,
        # independent of commercial module entitlements or a specific business role.
        if page == "مرکز راهنمایی و پشتیبانی":
            return True
        # In commercial builds, the inquiry page is gated by its independent
        # signed cheque_inquiry entitlement below. Development preview bypasses
        # only that commercial entitlement check; employee RBAC still applies.
        # The operation-trace report UI is retired; keep audit recording in the
        # service layer, but do not expose this report through direct navigation.
        if page == "گزارش ردپای عملیات":
            return False
        # Inventory valuation is a system-level policy page. Once the employee
        # has system-settings permission, a separate commercial-module page gate
        # must not disable its button or prevent opening it.
        if page == "روش ارزش‌گذاری موجودی":
            return "settings.manage" in self.permissions
        if page == "گزارش فصلی مالیات بر ارزش افزوده":
            vat_enabled_getter = getattr(self.financial_setup_service, "get_vat_enabled", None)
            if (not DEVELOPMENT_UI_PREVIEW_ALL_MODULES
                    and callable(vat_enabled_getter) and not vat_enabled_getter()):
                return False
        # Commercial module entitlement is independent from employee RBAC.
        # A menu is visible only when BOTH layers permit the destination.
        module_policy = getattr(self, "module_access_policy", None)
        is_bale_test_page = BALE_TEST_ACCESS_ENABLED and page in BALE_PAGE_CLASSES
        # Development-only UI preview for inquiries bypasses the commercial
        # entitlement check, while the independent employee RBAC check below
        # remains in force and all API operations stay disabled.
        is_inquiry_preview_page = INQUIRY_MENU_ENABLED and page == "استعلامات آنلاین"
        if page == "استعلامات آنلاین" and not is_inquiry_preview_page and module_policy is None:
            return False
        # Development-only exception for the configuration page, not for the
        # identity_verification module itself. RBAC is still checked below.
        is_identity_settings_preview_page = (
            IDENTITY_SETTINGS_DEVELOPMENT_PREVIEW
            and page == "خدمات تأیید شماره و احراز هویت"
        )
        if (module_policy is not None and not is_bale_test_page
                and not is_identity_settings_preview_page and not is_inquiry_preview_page):
            if not module_policy.allows_page(page, action="view"):
                return False
        if page in ("انبارها", "انبارها و حساب‌های بانکی"):
            if page == "انبارها":
                return "warehouses.view" in self.permissions or "warehouses.manage" in self.permissions
            return bool({"cashbank.view", "settings.manage"} & self.permissions)
        if page == "صندوق‌ها و حساب‌های بانکی":
            return "cashbank.view" in self.permissions or "settings.manage" in self.permissions
        if page in ("گزارش گردش صندوق و حساب‌های بانکی", "گزارش بانک"):
            return {"reports.view", "cashbank.view"}.issubset(self.permissions)
        if page == "عملیات بانک":
            # View-only bank users may review cheque lifecycle by account;
            # the transfer form is only rendered for users with create rights.
            return "cashbank.view" in self.permissions
        if page == "رتبه‌بندی و عملکرد مشتریان" or page in REPORT_PAGE_ROUTES or page in OPERATIONAL_REPORT_PAGES:
            required = PAGE_PERMISSION_REQUIREMENTS.get(page, ())
            return bool(required) and all(code in self.permissions for code in required)
        required = PAGE_PERMISSION_REQUIREMENTS.get(page, ("dashboard.view",))
        return any(code in self.permissions for code in required)

    def _run_input_action(self, action_key, callback, duplicate_window=None):
        """Prevent re-entrant execution without blocking legitimate later clicks.

        A wall-clock debounce caused fast but intentional navigation to be
        ignored. Duplicate page requests are now handled by the shared
        navigation queue and the current-page guard in ``show_page``.
        ``duplicate_window`` remains accepted for compatibility with callers.
        """
        in_progress = getattr(self, "_input_actions_in_progress", None)
        if in_progress is None:
            in_progress = set()
            self._input_actions_in_progress = in_progress
        if action_key in in_progress:
            return True
        in_progress.add(action_key)
        try:
            return callback()
        finally:
            in_progress.discard(action_key)

    @staticmethod
    def _navigation_semantic_key(page):
        """Identify a destination independently of the button/menu that invoked it."""
        normalized = MENU_PAGE_ALIASES.get(page, page)
        if normalized == "صفحه اصلی":
            normalized = "داشبورد"
        route = REPORT_PAGE_ROUTES.get(normalized)
        if route:
            # Keep distinct report actions on the same host page distinguishable,
            # while coalescing duplicate activations of the same action.
            return ("navigation", route[0], route[1])
        return ("navigation", normalized)

    def _request_navigation(self, page, callback=None, request_key=None):
        """Queue menu/shortcut navigation and coalesce by actual destination.

        The source-specific request_key is retained for diagnostics/compatibility,
        but it must not permit two independent callbacks to rebuild the same page.
        """
        normalized = MENU_PAGE_ALIASES.get(page, page)
        if normalized == "صفحه اصلی":
            normalized = "داشبورد"
        key = self._navigation_semantic_key(normalized)
        pending = getattr(self, "_pending_navigation_request", None)
        if pending is not None and pending.get("key") == key:
            return "break"
        if (self._navigation_in_progress
                and getattr(self, "_active_navigation_key", None) == key):
            return "break"
        deferred = getattr(self, "_deferred_navigation_request", None)
        if deferred is not None and deferred.get("key") == key:
            return "break"

        self._close_dropdown_menu(restore_focus=False)
        self._pending_navigation_request = {
            "key": key,
            "source_key": request_key,
            "page": normalized,
            "callback": callback or (lambda target=normalized: self.show_page(target)),
        }
        if getattr(self, "_pending_navigation_job", None) is None:
            # Dispatch after the current input event has finished.  Do not
            # replace the page title, change the cursor, or force an idle paint
            # here: those intermediate UI updates looked like a page closing
            # before it opened and added avoidable work on slower machines.
            self._pending_navigation_job = self.root.after(
                0, self._dispatch_pending_navigation
            )
        return "break"

    def _dispatch_pending_navigation(self):
        """Build Tk widgets on the Tk main thread and safely drain queued routes.

        Tkinter widgets must only be created, queried, or destroyed on the main
        thread. The former implementation called ``show_page`` in a worker
        thread; on Windows this fails with ``RuntimeError: main thread is not
        in main loop`` (or a TclError) before many register screens can render.
        Slow service/data work should be moved to worker-side read tasks, not the
        widget-construction callback itself.
        """
        self._pending_navigation_job = None
        request = getattr(self, "_pending_navigation_request", None)
        self._pending_navigation_request = None
        if request is None:
            return
        if getattr(self, "_page_build_in_progress", False) or getattr(self, "_navigation_in_progress", False):
            # Keep the newest destination and release it after the active build finishes.
            self._deferred_navigation_request = request
            return

        self._navigation_in_progress = True
        self._active_navigation_key = request.get("key")
        started = time.perf_counter()
        wait = None
        succeeded = True
        error = None
        error_tb = None
        runtime_ready = getattr(self, "_navigation_runtime_ready", False)
        try:
            # The wait indicator is only a convenience. Some Windows/Tk builds
            # can reject a transient Toplevel (focus/desktop/session issues); that
            # must never prevent the requested form from being constructed or
            # leave _navigation_in_progress stuck True for every later click.
            try:
                wait = DelayedWaitDialog(
                    self.root,
                    title="در حال باز کردن صفحه",
                    message="صفحهٔ «{}» در حال آماده‌سازی است.".format(request.get("page", "")),
                    delay_ms=0,
                    modal=False,
                )
                self._navigation_wait_dialog = wait
                wait.show()
                self.root.update_idletasks()
            except Exception:
                if self._navigation_wait_dialog is wait:
                    self._navigation_wait_dialog = None
                try:
                    if wait is not None:
                        wait.close()
                except Exception:
                    pass
                wait = None

            # The queued callback normally calls show_page again. Temporarily
            # bypass queue admission for this one dispatched request, otherwise
            # it would enqueue itself indefinitely on the main thread.
            self._navigation_runtime_ready = False
            request["callback"]()
        except BaseException as exc:
            succeeded = False
            error = exc
            error_tb = exc.__traceback__
        finally:
            self._navigation_runtime_ready = runtime_ready
            duration_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
            if self._navigation_wait_dialog is wait:
                self._navigation_wait_dialog = None
            try:
                if wait is not None:
                    wait.close()
            except Exception:
                pass
            self._navigation_worker = None
            self._navigation_last_duration_ms = duration_ms
            timings = getattr(self, "_navigation_timings_ms", None)
            if timings is None:
                timings = []
                self._navigation_timings_ms = timings
            timings.append({"page": request.get("page", ""), "duration_ms": duration_ms,
                            "success": bool(succeeded),
                            "error": ("{}: {}".format(type(error).__name__, error)[:240] if error else "")})
            del timings[:-30]
            self._navigation_in_progress = False
            self._active_navigation_key = None

        if not succeeded:
            try:
                self.page_title.configure(text=str(self.current_page))
                self.page_desc.configure(text=PAGE_DESCRIPTIONS.get(self.current_page, ""))
            except (tk.TclError, AttributeError):
                pass
            traceback.print_exception(type(error), error, error_tb)
            try:
                messagebox.showerror(
                    "باز کردن صفحه",
                    "صفحهٔ «{}» باز نشد.\nخطا: {}: {}".format(
                        request.get("page", ""), type(error).__name__, str(error)[:450]),
                    parent=self.root,
                )
            except tk.TclError:
                pass

        # Any request queued during a nested Tk event loop is handled after the
        # current build completes. Preserve the existing newest-request policy.
        if (getattr(self, "_pending_navigation_request", None) is not None
                and getattr(self, "_pending_navigation_job", None) is None):
            self._pending_navigation_job = self.root.after(0, self._dispatch_pending_navigation)
        elif (getattr(self, "_deferred_navigation_request", None) is not None
                and getattr(self, "_pending_navigation_job", None) is None):
            deferred = self._deferred_navigation_request
            self._deferred_navigation_request = None
            if self._pending_navigation_request is None:
                self._pending_navigation_request = deferred
            self._pending_navigation_job = self.root.after(0, self._dispatch_pending_navigation)

    def _activate_dropdown_item(self, page):
        self._request_navigation(
            page, callback=lambda target=page: self._open_dropdown_page(target),
            request_key=("menu-item", page),
        )
        return "break"

    def _edit_cash_transaction_from_accounting_documents(self, transaction_id, transaction_type):
        """Open the canonical receive/payment editor for a selected ledger voucher."""
        transaction_type = str(transaction_type or "").strip().lower()
        if transaction_type not in ("receipt", "payment"):
            messagebox.showwarning(
                "ویرایش دریافت / پرداخت", "نوع عملیات برای ویرایش مشخص نیست.", parent=self.root,
            )
            return False
        self._pending_accounting_cash_edit = {
            "transaction_id": str(transaction_id or ""),
            "transaction_type": transaction_type,
        }
        return self.show_page("دریافت" if transaction_type == "receipt" else "پرداخت")

    def show_page(self, page, remember=True, force=False):
        """Build a page once at a time; defer other destinations until it completes."""
        # Be resilient to legacy/partially initialized window instances and older
        # overlays that may have omitted the history initialization.
        if not isinstance(getattr(self, "_page_history", None), list):
            self._page_history = []
        if (getattr(self, "_navigation_runtime_ready", False)
                and threading.current_thread() is threading.main_thread()):
            self._request_navigation(
                page,
                callback=lambda target=page, keep=remember, forced=force: self.show_page(
                    target, remember=keep, force=forced
                ),
                request_key=("direct-show-page", page),
            )
            return True
        page = MENU_PAGE_ALIASES.get(page, page)
        if page == "صفحه اصلی":
            page = "داشبورد"
        if page == "مرکز راهنمایی و پشتیبانی" and getattr(self, "current_page", None) != page:
            self._help_origin_page = getattr(self, "current_page", "داشبورد") or "داشبورد"
        if getattr(self, "_page_build_in_progress", False):
            active = getattr(self, "_page_build_target", None)
            if page == active:
                return True
            # A different destination selected during a nested Tk event loop is
            # retained and opened after the current constructor returns.
            self._deferred_navigation_request = {
                "key": self._navigation_semantic_key(page),
                "page": page,
                "callback": lambda target=page, keep=remember: self.show_page(target, remember=keep),
            }
            return False
        if (not force and page == getattr(self, "current_page", None)
                and bool(self.content.winfo_children())):
            self._close_dropdown_menu(restore_focus=False)
            return True
        self._page_build_in_progress = True
        self._page_build_target = page
        try:
            return self._show_page_impl(page, remember=remember, force=force)
        finally:
            self._page_build_in_progress = False
            self._page_build_target = None
            deferred = getattr(self, "_deferred_navigation_request", None)
            if deferred is not None:
                self._deferred_navigation_request = None
                # A newer queued menu request wins over a deferred direct call.
                pending = getattr(self, "_pending_navigation_request", None)
                if pending is None:
                    self._pending_navigation_request = deferred
                if getattr(self, "_pending_navigation_job", None) is None:
                    try:
                        self._pending_navigation_job = self.root.after(
                            0, self._dispatch_pending_navigation,
                        )
                    except tk.TclError:
                        self._pending_navigation_request = None

    @diagnostic_timed("ui_navigation", "build_page", threshold_ms=250)
    def _show_page_impl(self, page, remember=True, force=False):
        """Render off-screen-behind and atomically swap the visible page.

        Earlier versions destroyed every widget in the visible content frame
        before constructing the destination.  On slower Windows 7 machines,
        or on heavier forms, that leaves a visible empty interval and looks
        like the page closes and reopens.  The staging container keeps the old
        page visible until the new page has completed construction.
        """
        page = MENU_PAGE_ALIASES.get(page, page)
        if page == "صفحه اصلی":
            page = "داشبورد"
        log_event("ui_navigation", "page_build_target", page=page)

        old_container = getattr(self, "_active_page_container", None)
        if old_container is None:
            # Compatibility for the first page render and older test fixtures.
            candidate = getattr(self, "content", None)
            if candidate is not getattr(self, "content_host", None):
                old_container = candidate

        if (not force and page == getattr(self, "current_page", None)
                and old_container is not None):
            try:
                if old_container.winfo_exists() and old_container.winfo_children():
                    self._close_dropdown_menu(restore_focus=False)
                    return True
            except tk.TclError:
                pass

        host = getattr(self, "content_host", None)
        if host is None:
            # Compatibility fallback for a partially constructed shell.
            return self._render_page_contents(page, remember=remember, force=force)

        previous_content = self.content
        previous_page = self.current_page
        previous_title = self.page_title.cget("text")
        previous_desc = self.page_desc.cget("text")
        previous_header_manager = self.page_header.winfo_manager()
        previous_history_length = len(self._page_history)
        previous_views = self._capture_page_views()

        staging = tk.Frame(host, bg=self.colors["bg"], bd=0, highlightthickness=0)
        # IMPORTANT: placing a newly-created frame at (0, 0) maps and raises
        # it immediately.  Lowering it afterwards is too late: Tk can paint
        # its still-empty background over the old page for one frame, which
        # is exactly the close/open flash reported by the user.  Keep the
        # staging frame fully outside the host viewport while constructing it.
        try:
            offscreen_x = max(
                1, int(host.winfo_width()), int(host.winfo_reqwidth())
            ) + 2
        except (tk.TclError, TypeError, ValueError):
            offscreen_x = 100000
        staging.place(x=offscreen_x, y=0, relwidth=1, relheight=1)
        self._staging_page_container = staging
        try:
            if page in SYSTEM_SETTINGS_CHILD_PAGES:
                # Reserve a real footer area rather than overlaying the page's
                # controls. Every child page opened from the system-settings hub
                # has a visible route back to that hub.
                footer = tk.Frame(staging, bg=self.colors["bg"], height=42)
                footer.pack(side="bottom", fill="x", padx=10, pady=(2, 5))
                footer.pack_propagate(False)
                back_button = tk.Button(
                    footer, text="بازگشت به تنظیمات سیستم",
                    command=lambda: self.show_page("تنظیمات سیستم"),
                    font=(self.font_family, 9, "bold"),
                    bg=self.colors["navy_2"], fg="#FFFFFF",
                    activebackground=self.colors["accent"], activeforeground="#FFFFFF",
                    relief="flat", bd=0, padx=14, pady=4, cursor="hand2",
                )
                back_button.pack(side="right", padx=4, pady=3)
                page_body = tk.Frame(staging, bg=self.colors["bg"], bd=0, highlightthickness=0)
                page_body.pack(side="top", fill="both", expand=True)
                self.content = page_body
            else:
                self.content = staging
            result = self._render_page_contents(page, remember=remember, force=force)
            # Some routes intentionally leave the main window and replace the
            # whole application shell (for example, opening the standalone
            # business-profile editor). In that case the host destroys this
            # temporary staging frame while the renderer is still returning.
            # Do not try to move or raise a widget that no longer exists.
            if not staging.winfo_exists():
                self._staging_page_container = None
                try:
                    host_still_exists = bool(host.winfo_exists())
                    old_page_still_exists = bool(
                        previous_content is not None and previous_content.winfo_exists()
                    )
                except tk.TclError:
                    host_still_exists = False
                    old_page_still_exists = False
                if host_still_exists and old_page_still_exists:
                    # A local staging abort (rather than a full shell change)
                    # should leave the old page state untouched.
                    self.content = previous_content
                    self.current_page = previous_page
                    del self._page_history[previous_history_length:]
                    self.page_title.configure(text=previous_title)
                    self.page_desc.configure(text=previous_desc)
                return result
            staging.update_idletasks()
        except Exception:
            # Dispose only objects created by the failed staging render. The
            # visible page's view objects are restored unchanged.
            failed_views = self._capture_page_views()
            previous_ids = {id(view) for view in previous_views.values() if view is not None}
            self._dispose_page_view_objects(
                view for view in failed_views.values()
                if view is not None and id(view) not in previous_ids
            )
            self.content = previous_content
            self._staging_page_container = None
            try:
                staging.destroy()
            except tk.TclError:
                pass
            self.current_page = previous_page
            del self._page_history[previous_history_length:]
            self.page_title.configure(text=previous_title)
            self.page_desc.configure(text=previous_desc)
            if previous_header_manager == "pack" and not self.page_header.winfo_manager():
                self.page_header.pack(fill="x", padx=12, pady=(4, 1), before=host)
            elif previous_header_manager != "pack" and self.page_header.winfo_manager():
                self.page_header.pack_forget()
            for name, view in previous_views.items():
                setattr(self, name, view)
            raise

        # Commit in one geometry/stacking transition.  Until this line the
        # staging page is mapped outside the visible viewport, so it cannot
        # cover even one paint frame of the old page.  Move it into the host
        # and raise it only after every child has been constructed.
        staging.place_configure(x=0, y=0, relwidth=1, relheight=1)
        staging.lift()
        self._apply_page_header_visibility(page, host)
        if result is False:
            self.page_title.configure(text="عدم دسترسی")
            self.page_desc.configure(text="این حساب مجوز مشاهده این بخش را ندارد.")
        else:
            self.page_title.configure(text=page)
            self.page_desc.configure(text=PAGE_DESCRIPTIONS.get(page, "بخش عملیاتی رسم کاسبی."))

        previous_view_ids = {id(view) for view in previous_views.values() if view is not None}
        new_view_ids = {
            id(view) for view in self._capture_page_views().values()
            if view is not None and id(view) not in previous_view_ids
        }
        # Any previous page controller not explicitly recreated by the new
        # renderer belongs to the old page, even if its attribute was left
        # untouched. Dispose it so stale timers and cached rows cannot linger.
        old_views_to_dispose = [
            view for view in previous_views.values()
            if view is not None and id(view) not in new_view_ids
        ]
        self._dispose_page_view_objects(old_views_to_dispose)
        for name, view in previous_views.items():
            # Drop stale references even for lightweight view objects without
            # a dispose method. The widget tree is destroyed immediately below.
            if view is not None and getattr(self, name, None) is view:
                setattr(self, name, None)

        if old_container is not None and old_container is not staging:
            try:
                old_container.destroy()
            except tk.TclError:
                pass
        self._active_page_container = staging
        self._staging_page_container = None
        self.content = staging
        return result

    def _capture_page_views(self):
        """Return the currently attached page-view references (not dialogs)."""
        return {name: getattr(self, name, None) for name in _PAGE_VIEW_ATTRIBUTES}

    @staticmethod
    def _dispose_page_view_objects(views):
        """Dispose page controllers once, without destroying shared app services."""
        seen = set()
        for view in views:
            if view is None or id(view) in seen:
                continue
            seen.add(id(view))
            cleanup = getattr(view, "dispose", None)
            if callable(cleanup):
                try:
                    cleanup()
                except Exception:
                    # Teardown must not prevent the new page from becoming
                    # usable; widget destruction below remains authoritative.
                    pass

    def _apply_page_header_visibility(self, page, content_host):
        """Apply the page-header rule only when the new page is ready to show."""
        headerless_pages = (
            "داشبورد", "عملیات بانک", "گزارش بانک", "گزارش گردش صندوق و حساب‌های بانکی",
            "گزارش محموله‌ها و صاحبان بار", "گزارش عودت‌ها", "گزارش حواله‌های تحویل",
            "اشخاص و طرف‌حساب‌ها", "گروه کالاها", "مدیریت کالاها", "واحدهای اندازه‌گیری",
            "انبارها", "پشتیبان‌گیری", "کاربران و سطح دسترسی", "درباره برنامه",
            "دفتر حساب خریدار", "حساب صاحبان بار", "حساب تأمین‌کنندگان",
            "گزارش صورتحساب اشخاص", "گزارش تراز سود و زیان", "گزارش تراز کل",
            "ورود گروهی اطلاعات", "ثبت محموله امانی", "فهرست محموله‌ها", "عودت بار",
            "فاکتور خرید", "برگشت از خرید", "فهرست خریدها",
            "تنظیمات مالیاتی", "مرکز راهنمایی و پشتیبانی", "گزارش مدیریتی بله",
        )
        if page in headerless_pages:
            if self.page_header.winfo_manager():
                self.page_header.pack_forget()
        elif not self.page_header.winfo_manager():
            self.page_header.pack(fill="x", padx=12, pady=(4, 1), before=content_host)

    def _render_page_contents(self, page, remember=True, force=False):
        # This fallback renderer may be called when the permanent page host is not
        # available yet, so never assume the history list was created elsewhere.
        if not isinstance(getattr(self, "_page_history", None), list):
            self._page_history = []
        # Menu labels may be more user-friendly than legacy internal route names.
        page = MENU_PAGE_ALIASES.get(page, page)
        # The main menu is a direct shortcut to the dashboard, never a dropdown.
        if page == "صفحه اصلی":
            page = "داشبورد"
        # A duplicate click on the page already being displayed must not tear
        # down its widgets and rebuild them.  That was the visible close/reopen
        # flicker reported when a slow page build left a second click queued.
        if (not force and page == getattr(self, "current_page", None)
                and bool(self.content.winfo_children())):
            self._close_dropdown_menu(restore_focus=False)
            return True
        # Any page navigation closes a menu that may still be open.
        # The old page's focus must not be restored while widgets are replaced.
        self._close_dropdown_menu(restore_focus=False)
        if remember and page != self.current_page:
            if self.current_page:
                self._page_history.append(self.current_page)
        self.set_page_save_action(None, enabled=False)
        self._refresh_page_navigation_state()
        if not self._can_open_page(page):
            for child in self.content.winfo_children():
                child.destroy()
            panel = tk.Frame(self.content, bg=self.colors["card"],
                             highlightbackground=self.colors["border"], highlightthickness=1)
            panel.pack(fill="both", expand=True, padx=4, pady=4)
            tk.Label(panel, text="دسترسی به این بخش برای حساب شما تعریف نشده است.",
                     font=(self.font_family, 12, "bold"), bg=self.colors["card"],
                     fg=self.colors["danger"], anchor="center").pack(fill="both", expand=True)
            apply_ui_standard_tree(self.content, self.font_family, self.theme_name)
            return False
        self.current_page = page
        for child in self.content.winfo_children():
            child.destroy()
        self.report_view = None
        if page == "داشبورد":
            self._show_dashboard()
        elif page == "مدیریت مجوزها":
            self._show_license_activation()
        elif page == "تنظیمات سیستم":
            self.system_settings_view = SystemSettingsFrame(
                self.content, self.show_page, self._can_open_page,
                self.font_family, self.theme_name,
                self._close_fiscal_year_manually if self._can_open_page("مدیریت مجوزها") else None,
                data_directory=self.data_directory, user_id=self.current_user_id,
                on_language_style_changed=self._apply_language_style,
            )
        elif page == "روش ارزش‌گذاری موجودی":
            self.inventory_valuation_view = InventoryValuationSettingsFrame(
                self.content, self.inventory_service, self.font_family, self.theme_name, self.root._rasme_current_user_id,
            )
        elif page == "تنظیم فونت و اندازه نوشته":
            self.font_settings_view = FontSettingsFrame(
                self.content, self.data_directory, self.current_user_id,
                self.font_family, self.font_size, self.theme_name,
                on_saved=self._apply_font_preferences,
            )
        elif page == "خدمات تأیید شماره و احراز هویت":
            self._show_identity_verification_settings()
        elif page == "پوسته ظاهری":
            self._show_theme_settings()
        elif page == "تنظیمات نشست":
            if self.identity_service is not None and self.current_user_id:
                self.session_settings_view = SessionSettingsFrame(
                    self.content, self.identity_service, self.current_user_id,
                    self.font_family, self.theme_name,
                    on_saved=self.on_session_policy_changed,
                    on_cancel=self.go_back,
                )
            else:
                self._show_module_landing(page)
        elif page == "تنظیمات چاپ":
            self.print_settings_view = PrintSettingsFrame(
                self.content, self.font_family, self.theme_name, self.permissions,
            )
        elif page == "مدیریت داشبورد":
            self.dashboard_settings_view = DashboardSettingsFrame(
                self.content, self.font_family, self.theme_name,
                preferences=self.dashboard_preferences,
                on_save=self._save_dashboard_preferences,
                on_cancel=lambda: self.show_page("داشبورد"),
                cheque_alert_preferences=self.cheque_alert_preferences,
            )
        elif page == "ورود گروهی اطلاعات":
            if self.party_service is not None and self.catalog_service is not None:
                self.bulk_import_view = BulkImportSettingsFrame(
                    self.content, self.party_service, self.catalog_service,
                    self.current_user_id, self.permissions, self.font_family, self.theme_name,
                )
            else:
                self._show_module_landing(page)
        elif page == "مشخصات بنگاه":
            if "business_profile.manage" in self.permissions and self.on_edit_business_profile:
                self.on_edit_business_profile()
            else:
                self._show_business_profile_readonly()
        elif page in ("صندوق‌ها و حساب‌های بانکی", "انبارها و حساب‌های بانکی"):
            if self.on_manage_financial_accounts:
                try:
                    self.on_manage_financial_accounts(self.theme_name)
                except TypeError:
                    self.on_manage_financial_accounts()
            else:
                self._show_module_landing(page)
        elif page == "عملیات بانک":
            if (self.accounting_service is not None and self.financial_setup_service is not None
                    and self.party_service is not None):
                self.bank_operations_view = BankOperationsFrame(
                    self.content, self.accounting_service, self.financial_setup_service,
                    self.party_service, self.current_user_id, self.permissions,
                    self.font_family, self.theme_name, on_close=self.go_back,
                    on_success=lambda _result: self.show_page("گزارش گردش صندوق و حساب‌های بانکی"),
                    cheque_service=self.cheque_service,
                    on_open_receipt=lambda: self.show_page("دریافت"),
                    on_open_bank_expense=lambda: self.show_page("سایر هزینه‌ها"),
                    data_directory=self.data_directory,
                    module_access_policy=self.module_access_policy,
                )
            else:
                self._show_module_landing(page)
        elif page == "گزارش بانک":
            # Compatibility branch for callers which have not resolved aliases.
            self.show_page("گزارش گردش صندوق و حساب‌های بانکی")
        elif page == "گزارش گردش صندوق و حساب‌های بانکی":
            if self.financial_setup_service is not None and self.accounting_service is not None:
                self.report_view = FinancialAccountTurnoverReportFrame(
                    self.content, self.financial_setup_service, self.accounting_service,
                    self.font_family, self.theme_name,
                    on_close=lambda: self.show_page("داشبورد"),
                    user_display_name_resolver=self.user_display_name_resolver,
                    current_user_name=self.current_user_name,
                )
            else:
                self._show_module_landing(page)
        elif page in ("دریافت", "پرداخت", "دریافت وجه", "پرداخت وجه", "سایر هزینه‌ها"):
            try:
                self.root.state("zoomed")
            except Exception:
                pass
            if (self.accounting_service is not None and self.financial_setup_service is not None
                    and self.party_service is not None and self.sales_service is not None
                    and self.purchase_service is not None):
                transaction_kind = "receipt" if page in ("دریافت", "دریافت وجه") else "payment"
                pending_edit = getattr(self, "_pending_accounting_cash_edit", None)
                initial_lifecycle_transaction_id = ""
                if pending_edit and pending_edit.get("transaction_type") == transaction_kind:
                    initial_lifecycle_transaction_id = str(pending_edit.get("transaction_id") or "")
                    self._pending_accounting_cash_edit = None
                self.financial_transaction_view = FinancialTransactionFrame(
                    self.content, self.accounting_service, self.financial_setup_service,
                    self.party_service, self.sales_service, self.purchase_service,
                    transaction_kind,
                    self.current_user_id, self.permissions, self.font_family,
                    self.theme_name, on_close=self.go_back,
                    on_success=lambda _result: self.show_page("داشبورد"),
                    accounting_sync_service=self.accounting_sync_service,
                    cheque_service=self.cheque_service,
                    initial_target="هزینه دیگر" if page == "سایر هزینه‌ها" else None,
                    fixed_target=(page == "سایر هزینه‌ها"),
                    consignment_service=self.consignment_service,
                    initial_lifecycle_transaction_id=initial_lifecycle_transaction_id,
                )
            else:
                self._show_module_landing(page)
        elif page == "استعلامات آنلاین":
            self.cheque_inquiry_view = ChequeInquiryFrame(
                self.content, self.data_directory, self.font_family, self.theme_name,
            )
        elif page == "عملیات چک":
            if self.cheque_service is not None and self.accounting_service is not None and self.financial_setup_service is not None:
                self.cheque_view = ChequeManagementFrame(
                    self.content, self.cheque_service, self.party_service,
                    self.financial_setup_service, self.current_user_id,
                    self.permissions, self.font_family, self.theme_name,
                    screen_title="عملیات چک", read_only=False, operations_mode=True,
                    accounting_service=self.accounting_service,
                    initial_cheque_id=getattr(self, "_pending_dashboard_cheque_id", ""),
                    cheque_alert_preferences=self._combined_cheque_alert_preferences(),
                )
                self._pending_dashboard_cheque_id = ""
            else:
                self._show_cheque_unavailable(page)
        elif page == "گزارش اسناد دریافتی و پرداختی":
            if self.cheque_service is not None:
                initial_direction, initial_status, screen_title, read_only = (
                    "", "", "گزارش اسناد دریافتی و پرداختی", True
                )
                self.cheque_view = ChequeManagementFrame(
                    self.content, self.cheque_service, self.party_service,
                    self.financial_setup_service, self.current_user_id,
                    self.permissions, self.font_family, self.theme_name,
                    initial_direction=initial_direction, initial_status=initial_status,
                    screen_title=screen_title, read_only=read_only,
                    accounting_service=self.accounting_service,
                    cheque_alert_preferences=self._combined_cheque_alert_preferences(),
                )
            else:
                self._show_cheque_unavailable(page)
        elif page == "اسناد حسابداری":
            if self.accounting_service is not None and self.party_service is not None:
                self.accounting_documents_view = AccountingDocumentsFrame(
                    self.content, self.accounting_service, self.party_service,
                    self.sales_service, self.purchase_service, self.consignment_service,
                    self.current_user_id, self.permissions, self.font_family,
                    self.theme_name, on_close=self.go_back,
                    on_edit_cash_transaction=self._edit_cash_transaction_from_accounting_documents,
                    data_directory=self.data_directory, is_main_owner=self.is_main_owner,
                )
            else:
                self._show_module_landing(page)
        elif page == "گردش مالی فاکتورها":
            if (self.accounting_service is not None and self.sales_service is not None
                    and self.purchase_service is not None):
                self.invoice_financial_history_view = InvoiceFinancialHistoryFrame(
                    self.content, self.accounting_service, self.sales_service, self.purchase_service,
                    self.current_user_id, self.font_family, self.theme_name,
                    on_close=self.go_back, accounting_sync_service=self.accounting_sync_service,
                )
            else:
                self._show_module_landing(page)
        elif page == "دفتر حق‌العمل و عملکرد صاحبان بار":
            if self.sales_service is not None:
                self.report_view = SalesCommissionReportWindow(
                    self.content, self.sales_service, self.font_family, self.theme_name,
                    embedded=True, on_close=self.go_back, consignment_service=self.consignment_service,
                )
            else:
                self._show_module_landing(page)
        elif page == "مدیریت واسطه‌گر و پورسانت":
            if (self.sales_service is not None and self.party_service is not None
                    and self.accounting_service is not None and self.financial_setup_service is not None):
                bale_licensed = False
                try:
                    from rasme_kasebi_persian.feature_flags import BALE_TEST_ACCESS_ENABLED
                    bale_licensed = bool(BALE_TEST_ACCESS_ENABLED)
                    if self.module_access_policy is not None:
                        bale_licensed = bale_licensed or bool(
                            self.module_access_policy.allows_purchased_module("bale", "view")
                        )
                except Exception:
                    bale_licensed = False
                self.broker_commission_view = BrokerCommissionManagementFrame(
                    self.content, self.sales_service, self.party_service,
                    self.accounting_service, self.financial_setup_service,
                    self.current_user_id, self.permissions, self.font_family,
                    self.theme_name, on_close=self.go_back,
                    customer_club_bot_runtime=getattr(self, "customer_club_bot_runtime", None),
                    notification_bot_broker_service=getattr(self, "notification_bot_broker_service", None),
                    notification_messaging_service=self.messaging_service,
                    data_directory=self.data_directory,
                    actor_name=getattr(self, "current_user_name", self.current_user_id),
                    bale_module_licensed=bale_licensed,
                    bale_ui_preview_enabled=DEVELOPMENT_UI_PREVIEW_ALL_MODULES,
                )
            else:
                self._show_module_landing(page)
        elif page == "تنظیمات مالیاتی":
            if self.financial_setup_service is not None:
                self.vat_settings_view = VatSettingsFrame(
                    self.content, self.financial_setup_service, self.current_user_id,
                    self.permissions, self.font_family, self.theme_name,
                    on_saved=self._on_vat_settings_saved,
                )
            else:
                self._show_module_landing(page)
        elif page == "اشخاص و طرف‌حساب‌ها":
            if self.party_service is not None:
                self.party_view = PartyManagementFrame(
                    self.content, self.party_service, self.current_user_id,
                    self.permissions, self.font_family, self.theme_name,
                    on_close=self.go_back, messaging_service=self.messaging_service,
                    phone_verification_service=self.phone_verification_service,
                    identity_verification_service=self.identity_verification_service,
                    module_access_policy=self.module_access_policy,
                    customer_club_bot_runtime=self.customer_club_bot_runtime,
                )
            else:
                self._show_module_landing(page)
        elif page in LEDGER_PAGE_KINDS:
            if (self.party_service is not None and self.accounting_service is not None
                    and self.financial_setup_service is not None):
                self.ledger_view = PartyLedgerFrame(
                    self.content, LEDGER_PAGE_KINDS[page], self.party_service, self.accounting_service,
                    self.financial_setup_service, self.font_family, self.theme_name,
                    sales_service=self.sales_service, purchase_service=self.purchase_service,
                    consignment_service=self.consignment_service,
                    accounting_sync_service=self.accounting_sync_service,
                    current_user_id=self.current_user_id,
                )
            else:
                self._show_module_landing(page)
        elif page in LEDGER_REPORT_PAGE_KINDS:
            if self.accounting_service is not None and self.financial_setup_service is not None:
                self.ledger_report_view = LedgerReportFrame(
                    self.content, LEDGER_REPORT_PAGE_KINDS[page], self.accounting_service,
                    self.financial_setup_service, self.font_family, self.theme_name,
                    on_close=lambda: self.show_page("داشبورد"),
                )
            else:
                self._show_module_landing(page)
        elif page == "ربات مشتریان بله":
            self.customer_bale_view = CustomerBaleModuleFrame(
                self.content, self.data_directory, self.font_family, self.theme_name,
                on_back=lambda: self.show_page("باشگاه مشتریان"),
                runtime=self.customer_club_bot_runtime,
            )
        elif page == "گزارش مدیریتی بله":
            if self.bale_management_reports_service is not None:
                self.bale_management_reports_view = BaleManagementReportsFrame(
                    self.content, self.bale_management_reports_service,
                    self.permissions, self.font_family, self.theme_name,
                    actor_name=self.current_user_name, actor_user_id=self.current_user_id,
                )
            else:
                self._show_module_landing(page)
        elif page in BALE_PAGE_CLASSES:
            bale_ui_service = (
                self.bale_settings_preview_service
                if self.bale_settings_preview_service is not None else self.messaging_service
            )
            if bale_ui_service is not None:
                page_class = BALE_PAGE_CLASSES[page]
                common_kwargs = {
                    "actor_name": self.current_user_name,
                    "party_service": self.party_service,
                }
                if page == "تنظیمات پیام‌رسان بله":
                    # Only the settings hub consumes document services. Outbox and
                    # send-log screens have narrower constructors; passing all
                    # services to them raised TypeError and made both menu pages fail.
                    common_kwargs.update({
                        "accounting_service": self.accounting_service,
                        "financial_setup_service": self.financial_setup_service,
                        "purchase_service": self.purchase_service,
                        "consignment_service": self.consignment_service,
                        "sales_service": self.sales_service,
                    })
                try:
                    self.bale_view = page_class(
                        self.content, bale_ui_service, self.permissions,
                        self.font_family, self.theme_name, **common_kwargs,
                    )
                except Exception as exc:
                    try:
                        messagebox.showerror(
                            "بخش پیام‌رسان بله",
                            "بازکردن صفحهٔ «{}» ناموفق بود.\nجزئیات خطا: {}".format(
                                page, str(exc)[:500]),
                            parent=self.root,
                        )
                    except tk.TclError:
                        pass
                    self._show_module_landing(page)
            else:
                self._show_module_landing(page)
        elif page == "مرکز راهنمایی و پشتیبانی":
            help_origin = getattr(self, "_help_origin_page", "") or ""
            self.help_center_view = HelpCenterFrame(
                self.content, self.font_family, self.theme_name,
                initial_topic=help_origin if help_origin and help_origin != "مرکز راهنمایی و پشتیبانی" else None,
                on_open_page=self._open_help_target,
                on_open_about=lambda: self.show_page("درباره برنامه"),
                data_directory=self.data_directory,
                current_page=help_origin or "داشبورد",
            )
        elif page == "درباره برنامه":
            self.about_view = AboutFrame(
                self.content, self.license_service, self.data_directory, self.device_fingerprint,
                self.font_family, self.theme_name,
                business_profile_service=self.business_profile_service,
                current_user_name=self.current_user_name,
                current_user_login=self.current_user_login,
            )
        elif page == "کاربران و سطح دسترسی":
            if self.identity_service is not None and self.current_user_id:
                self.users_view = UsersManagementFrame(
                    self.content, self.identity_service, self.current_user_id,
                    self.permissions, self.font_family, self.theme_name,
                )
            else:
                self._show_module_landing(page)
        elif page == "پشتیبان‌گیری":
            if self.data_directory:
                self.backup_view = BackupFrame(
                    self.content, self.data_directory, self.permissions,
                    self.font_family, self.theme_name,
                    is_main_owner=self.is_main_owner,
                )
            else:
                self._show_module_landing(page)
        elif page == "موجودی کلی انبار":
            if self.inventory_service is not None and self.catalog_service is not None:
                self.inventory_view = InventoryManagementFrame(
                    self.content, self.inventory_service, self.consignment_database,
                    self.catalog_service, self.current_user_id, self.permissions,
                    self.font_family, self.theme_name, on_close=self.go_back,
                    current_user_name=self.current_user_name,
                    user_display_name_resolver=self.user_display_name_resolver,
                    sales_service=self.sales_service,
                    financial_setup_service=self.financial_setup_service,
                )
            else:
                self._show_module_landing(page)
        elif page in ("فاکتور خرید", "برگشت از خرید", "فهرست خریدها"):
            if self.purchase_service is not None and self.party_service is not None and self.catalog_service is not None:
                self.purchase_view = PurchaseManagementFrame(
                    self.content, self.purchase_service, self.party_service, self.catalog_service,
                    self.financial_setup_service, self.current_user_id, self.permissions, page,
                    self.font_family, self.theme_name, on_close=self.go_back,
                    accounting_service=self.accounting_service, sales_service=self.sales_service,
                    data_directory=self.data_directory, is_main_owner=self.is_main_owner,
                )
            else:
                self._show_module_landing(page)
        elif page == "پیش‌فاکتور فروش":
            if self.sales_service is not None and self.party_service is not None and self.catalog_service is not None:
                self.sales_view = SalesProformaManagementFrame(
                    self.content, self.sales_service, self.party_service, self.catalog_service,
                    self.financial_setup_service, self.current_user_id, self.permissions,
                    self.font_family, self.theme_name, on_close=self.go_back,
                )
            else:
                self._show_module_landing(page)
        elif page in ("فاکتور فروش", "فهرست فروش‌ها", "برگشت از فروش"):
            if self.sales_service is not None and self.party_service is not None and self.catalog_service is not None:
                self.sales_view = SalesManagementFrame(
                    self.content, self.sales_service, self.party_service, self.catalog_service,
                    self.financial_setup_service, self.current_user_id, self.permissions, page,
                    self.font_family, self.theme_name, on_close=self.go_back,
                    accounting_service=self.accounting_service, purchase_service=self.purchase_service,
                    data_directory=self.data_directory, is_main_owner=self.is_main_owner,
                )
            else:
                self._show_module_landing(page)
        elif page == "ارسال نمونه کالا":
            if (self.sample_dispatch_service is not None and self.party_service is not None
                    and self.catalog_service is not None and self.inventory_service is not None):
                self.sample_dispatch_view = SampleDispatchFrame(
                    self.content, self.sample_dispatch_service, self.party_service,
                    self.catalog_service, self.inventory_service, self.current_user_id,
                    self.current_user_name, self.permissions, self.font_family, self.theme_name,
                )
            else:
                self._show_module_landing(page)
        elif page == "حواله تحویل":
            if self.sales_service is not None:
                pending_invoice_id = str(getattr(self, "_pending_sales_delivery_invoice_id", "") or "")
                self._pending_sales_delivery_invoice_id = ""
                self.sales_delivery_view = SalesDeliveryManagementFrame(
                    self.content, self.sales_service, self.current_user_id, self.permissions,
                    self.font_family, self.theme_name, on_close=self.go_back,
                    initial_invoice_id=pending_invoice_id,
                )
            else:
                self._show_module_landing(page)
        elif page == "پیگیری وضعیت تحویل کالا":
            if self.sales_service is not None:
                self.sales_delivery_tracking_view = SalesDeliveryTrackingFrame(
                    self.content, self.sales_service, self.current_user_id, self.permissions,
                    self.font_family, self.theme_name,
                )
            else:
                self._show_module_landing(page)
        elif page == "عودت بار":
            if self.consignment_service is not None:
                self.consignment_return_view = ConsignmentReturnFrame(
                    self.content, self.consignment_service, self.current_user_id, self.permissions,
                    self.font_family, self.theme_name, catalog_service=self.catalog_service,
                )
            else:
                self._show_module_landing(page)
        elif page in ("ثبت محموله امانی", "فهرست محموله‌ها"):
            if self.consignment_service is not None and self.party_service is not None and self.catalog_service is not None:
                self.consignment_view = ConsignmentManagementFrame(
                    self.content, self.consignment_service, self.party_service, self.catalog_service,
                    self.current_user_id, self.permissions, page, self.font_family, self.theme_name,
                    financial_setup_service=self.financial_setup_service,
                )
            else:
                self._show_module_landing(page)
        elif page in ("گروه کالاها", "مدیریت کالاها", "واحدهای اندازه‌گیری", "انبارها"):
            if self.catalog_service is not None:
                self.catalog_view = CatalogManagementFrame(
                    self.content, self.catalog_service, page, self.current_user_id,
                    self.permissions, self.font_family, self.theme_name,
                )
            else:
                self._show_module_landing(page)
        elif page == "باشگاه مشتریان":
            self.customer_club_view = CustomerClubFrame(
                self.content,
                lambda: self.show_page("رتبه‌بندی و عملکرد مشتریان"),
                lambda: self.show_page("ربات مشتریان بله"),
                self.font_family, self.theme_name,
                can_open_ranking=self._can_open_page("رتبه‌بندی و عملکرد مشتریان"),
                can_open_bale=self._can_open_page("ربات مشتریان بله"),
                sales_service=self.sales_service,
                catalog_service=self.catalog_service,
                data_directory=self.data_directory,
                can_configure_points=("settings.manage" in self.permissions or self.is_main_owner),
                actor_name=self.current_user_name,
                customer_club_bot_runtime=self.customer_club_bot_runtime,
            )
        elif page == "رتبه‌بندی و عملکرد مشتریان":
            if self.sales_service is not None:
                self.customer_ranking_view = CustomerRankingFrame(
                    self.content, self.sales_service, self.font_family, self.theme_name,
                    on_back=lambda: self.show_page("باشگاه مشتریان"),
                )
            else:
                self._show_module_landing(page)
        elif page in OPERATIONAL_REPORT_PAGES:
            report_title = OPERATIONAL_REPORT_PAGES[page]
            required_service_missing = (
                (report_title == "گزارش محموله‌ها و صاحبان بار" and self.consignment_service is None)
                or (report_title == "گزارش عودت‌ها" and not any((self.consignment_service, self.purchase_service, self.sales_service)))
                or (report_title == "گزارش حواله‌های تحویل" and self.sales_service is None)
                or (report_title == "گزارش خرید و فروش" and (self.purchase_service is None or self.sales_service is None))
            )
            if required_service_missing:
                self._show_module_landing(page)
            else:
                self.report_view = OperationalReportFrame(
                    self.content, report_title,
                    consignment_service=self.consignment_service,
                    purchase_service=self.purchase_service,
                    sales_service=self.sales_service,
                    font_family=self.font_family,
                    theme_name=self.theme_name,
                    current_user_name=self.current_user_name,
                    accounting_service=self.accounting_service,
                    user_display_name_resolver=self.user_display_name_resolver,
                    financial_setup_service=self.financial_setup_service,
                )
        elif page in REPORT_PAGES_NOT_READY:
            self._show_report_not_ready(page)
        else:
            self._show_module_landing(page)

        # Every existing page is normalized at the shared navigation boundary;
        # the global Map hook handles controls created later in dialogs/tables.
        apply_ui_standard_tree(self.content, self.font_family, self.theme_name)

    def _apply_font_preferences(self, family, size):
        """Persist and apply the current user's font preference across existing and future pages."""
        from rasme_kasebi_persian.ui.font_preferences import normalize_font_preferences
        values = normalize_font_preferences({"font_family": family, "font_size": size},
                                            fallback_family=self.font_family)
        try:
            if self.font_preferences_store is not None:
                self.font_preferences_store.save(values)
        except Exception as exc:
            record_ui_audit(self.root, "ظاهر نرم‌افزار", "ذخیره فونت و اندازه نوشته", "تنظیمات", "font_preferences",
                            {"font_family": values["font_family"], "font_size": values["font_size"],
                             "error_type": exc.__class__.__name__}, "ناموفق: " + exc.__class__.__name__)
            raise
        old_family = self.font_family
        old_size = getattr(self, "font_size", DEFAULT_FONT_SIZE)
        self.font_family = values["font_family"]
        self.font_size = values["font_size"]
        self.root._rasme_ui_font_family = self.font_family
        self.root._rasme_ui_font_size = self.font_size
        self.root.option_add("*Font", (self.font_family, self.font_size))
        self.root.option_add("*TCombobox*Listbox.font", (self.font_family, self.font_size))
        if isinstance(getattr(self.root, "_rasme_financial_context", None), dict):
            self.root._rasme_financial_context["font_family"] = self.font_family
        configure_ui_standard_styles(self.root, self.font_family, self.theme_name)
        apply_ui_standard_tree(self.root, self.font_family, self.theme_name)
        record_ui_audit(self.root, "ظاهر نرم‌افزار", "تغییر فونت و اندازه نوشته", "تنظیمات", "font_preferences",
                        {"previous_font_family": old_family, "previous_font_size": old_size,
                         "font_family": self.font_family, "font_size": self.font_size})
        return values

    def _save_dashboard_preferences(self, values, cheque_alert_values=None):
        """Persist this user's dashboard layout and cheque follow-up preferences."""
        from rasme_kasebi_persian.ui.dashboard_preferences import normalize_dashboard_preferences
        try:
            normalized = normalize_dashboard_preferences(values)
            if self.dashboard_preferences_store is not None:
                normalized = self.dashboard_preferences_store.save(normalized)
            self.dashboard_preferences = normalized
            if cheque_alert_values is not None:
                alert_values = normalize_cheque_alert_preferences(cheque_alert_values)
                if self.cheque_alert_preferences_store is not None:
                    alert_values = self.cheque_alert_preferences_store.save(alert_values)
                self.cheque_alert_preferences = alert_values
            self._refresh_cheque_alert_cache()
        except Exception as exc:
            record_ui_audit(self.root, "نمایش و میزکار", "ذخیره تنظیمات میزکار", "تنظیمات", "dashboard_preferences",
                            {"error_type": exc.__class__.__name__}, "ناموفق: " + exc.__class__.__name__)
            raise
        record_ui_audit(self.root, "نمایش و میزکار", "ذخیره تنظیمات میزکار", "تنظیمات", "dashboard_preferences",
                        {"preference_count": len(normalized or {}),
                         "cheque_alert_preferences_updated": cheque_alert_values is not None})
        return normalized

    def _combined_cheque_alert_preferences(self):
        """Combine dashboard visibility switches with per-user reminder windows."""
        from rasme_shared_core.cheque_alerts import CHEQUE_ALERT_DEFAULTS
        combined = dict(getattr(self, "cheque_alert_preferences", {}) or {})
        dashboard = getattr(self, "dashboard_preferences", {}) or {}
        for key in CHEQUE_ALERT_DEFAULTS:
            if key.startswith("alert_"):
                combined[key] = dashboard.get(key, combined.get(key, True))
        return normalize_cheque_alert_preferences(combined)

    def _refresh_cheque_alert_cache(self):
        service = getattr(self, "cheque_alert_service", None)
        if service is None:
            self._cheque_alert_cache = []
            self._cheque_alert_signature = ()
            return []
        try:
            items = service.evaluate(
                self.current_user_id,
                preferences=self._combined_cheque_alert_preferences(),
            )
        except Exception:
            items = []
        self._cheque_alert_cache = list(items or [])
        self._cheque_alert_signature = tuple(
            (item.get("id"), item.get("delivery_status"), item.get("read_at"), item.get("status"))
            for item in self._cheque_alert_cache
        )
        return self._cheque_alert_cache

    def _schedule_cheque_alert_refresh(self):
        """Refresh due reminders once per minute, not on the one-second clock."""
        if getattr(self, "_cheque_alert_job", None):
            try:
                self.root.after_cancel(self._cheque_alert_job)
            except tk.TclError:
                pass
            self._cheque_alert_job = None
        if getattr(self, "cheque_alert_service", None) is None:
            return

        def refresh():
            self._cheque_alert_job = None
            previous = self._cheque_alert_signature
            self._refresh_cheque_alert_cache()
            if self._cheque_alert_signature != previous and self.current_page == "داشبورد":
                self._show_dashboard()
            self._cheque_alert_job = self.root.after(60000, refresh)

        self._cheque_alert_job = self.root.after(60000, refresh)

    def _show_startup_cheque_due_alert(self):
        """Show a blocking, read-only reminder after a successful login."""
        self._startup_cheque_due_alert_job = None
        if self._startup_cheque_due_alert_shown:
            return
        self._startup_cheque_due_alert_shown = True
        if getattr(self, "cheque_service", None) is None or not self._can_open_page("عملیات چک"):
            return
        try:
            items = list_startup_due_cheques(
                self.cheque_service, preferences=self._combined_cheque_alert_preferences()
            )
        except Exception:
            # Reminder failures must never prevent the authenticated application from opening.
            return
        if not items:
            return

        dialog = tk.Toplevel(self.root)
        self._startup_cheque_due_dialog = dialog
        dialog.title("هشدار سررسید چک‌ها")
        try:
            screen_width = int(self.root.winfo_screenwidth())
            screen_height = int(self.root.winfo_screenheight())
        except Exception:
            screen_width, screen_height = 1280, 800
        width = max(500, min(800, screen_width - 80))
        height = max(360, min(510, screen_height - 140))
        # Center over the application window so the reminder appears on the
        # same monitor as the user's active session (including multi-monitor setups).
        try:
            self.root.update_idletasks()
            root_x = int(self.root.winfo_rootx())
            root_y = int(self.root.winfo_rooty())
            root_width = max(1, int(self.root.winfo_width()))
            root_height = max(1, int(self.root.winfo_height()))
            x = root_x + (root_width - width) // 2
            y = root_y + (root_height - height) // 2
            x = max(0, min(x, max(0, screen_width - width)))
            y = max(0, min(y, max(0, screen_height - height)))
        except Exception:
            x = max(0, (screen_width - width) // 2)
            y = max(0, (screen_height - height) // 2)
        dialog.geometry("{}x{}+{}+{}".format(width, height, x, y))
        dialog.minsize(min(500, width), min(340, height))
        dialog.transient(self.root)
        dialog.configure(bg=self._dash_color("bg", self.colors["bg"]))

        shell = tk.Frame(dialog, bg=self._dash_color("bg", self.colors["bg"]))
        shell.pack(fill="both", expand=True, padx=16, pady=14)
        heading = tk.Frame(shell, bg=self._dash_color("bg", self.colors["bg"]))
        heading.pack(fill="x", pady=(0, 9))
        tk.Label(
            heading, text="چک‌های سررسیدگذشته، سررسید امروز و روزهای آینده",
            font=(self.font_family, 14, "bold"),
            bg=self._dash_color("bg", self.colors["bg"]),
            fg=self._dash_color("text"), anchor="e", justify="right",
        ).pack(fill="x")
        overdue_count = sum(1 for item in items if int(item.get("remaining_days", 0)) < 0)
        clearing_count = sum(1 for item in items if item.get("alert_category") == "cheque_received_in_clearing")
        count_parts = ["{} چک نیازمند توجه است".format(to_persian_digits(len(items)))]
        if overdue_count:
            count_parts.append("{} مورد سررسیدگذشته".format(to_persian_digits(overdue_count)))
        if clearing_count:
            count_parts.append("{} مورد در جریان وصول".format(to_persian_digits(clearing_count)))
        count_text = "؛ ".join(count_parts)
        tk.Label(
            heading, text=count_text, font=(self.font_family, 9),
            bg=self._dash_color("bg", self.colors["bg"]),
            fg=self._dash_color("muted"), anchor="e", justify="right",
        ).pack(fill="x", pady=(3, 0))

        body = tk.Frame(shell, bg=self._dash_color("card"),
                        highlightbackground=self._dash_color("grid"), highlightthickness=1)
        body.pack(fill="both", expand=True)
        canvas = tk.Canvas(body, bg=self._dash_color("card"), highlightthickness=0)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="left", fill="y")
        canvas.pack(side="right", fill="both", expand=True)
        rows_host = tk.Frame(canvas, bg=self._dash_color("card"))
        rows_window = canvas.create_window((0, 0), window=rows_host, anchor="nw")
        rows_host.bind(
            "<Configure>",
            lambda _event: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind(
            "<Configure>",
            lambda event: canvas.itemconfigure(rows_window, width=event.width),
        )

        for index, item in enumerate(items):
            card = tk.Frame(
                rows_host, bg=self._dash_color("card"),
                highlightbackground=self._dash_color("grid"), highlightthickness=1,
            )
            card.pack(fill="x", padx=9, pady=(8 if index == 0 else 4, 2))
            top = tk.Frame(card, bg=self._dash_color("card"))
            top.pack(fill="x", padx=10, pady=(7, 2))
            cheque_number = normalize_persian_display(
                item.get("cheque_number") or "—", convert_digits=False
            )
            title = "{}، شماره {}".format(item.get("direction_title") or "چک", cheque_number)
            tk.Label(
                top, text=rtl_text_run(title), font=(self.font_family, 10, "bold"),
                bg=self._dash_color("card"), fg=self._dash_color("text"),
                anchor="e", justify="right",
            ).pack(side="right", fill="x", expand=True)
            remaining = int(item.get("remaining_days", 0))
            if remaining < 0:
                due_label = "{} روز از سررسید گذشته".format(to_persian_digits(abs(remaining)))
            elif remaining == 0:
                due_label = "سررسید امروز"
            elif remaining == 1:
                due_label = "فردا"
            else:
                due_label = "{} روز دیگر".format(to_persian_digits(remaining))
            due_text = "{} | {}".format(
                self._cheque_alert_jalali_date(item.get("due_date")), due_label
            )
            tk.Label(
                top, text=rtl_text_run(due_text), font=(self.font_family, 9, "bold"),
                bg=self._dash_color("card"), fg=self._dashboard_tone("warning"),
                anchor="w", justify="left",
            ).pack(side="left", padx=(5, 0))

            meta = tk.Frame(card, bg=self._dash_color("card"))
            meta.pack(fill="x", padx=10, pady=(2, 8))
            party = normalize_persian_display(item.get("party_name_snapshot") or "—")
            bank = normalize_persian_display(item.get("bank_name") or "—")
            status = normalize_persian_display(item.get("status_title") or "—")
            currency_code = str(item.get("currency_code") or "IRT").upper()
            currency_title = CURRENCY_TITLES.get(currency_code, currency_code)
            try:
                amount_value = int(item.get("amount_minor") or 0)
            except (TypeError, ValueError):
                amount_value = 0
            amount_text = rtl_money_text(
                to_persian_digits("{:,}".format(amount_value).replace(",", "٬")),
                currency_title,
            )
            meta_fields = (
                ("طرف حساب", party), ("بانک", bank),
                ("وضعیت", status), ("مبلغ", amount_text),
            )
            for column, (caption, value) in enumerate(meta_fields):
                field = tk.Frame(meta, bg=self._dash_color("card"))
                field.grid(row=0, column=3 - column, sticky="ew", padx=5)
                meta.grid_columnconfigure(column, weight=1, uniform="startup_cheque_fields")
                tk.Label(
                    field, text=caption, font=(self.font_family, 8),
                    bg=self._dash_color("card"), fg=self._dash_color("muted"), anchor="e",
                ).pack(fill="x")
                tk.Label(
                    field, text=rtl_text_run(value), font=(self.font_family, 9, "bold"),
                    bg=self._dash_color("card"), fg=self._dash_color("text"),
                    anchor="e", justify="right",
                ).pack(fill="x")

            self._bind_dashboard_action(
                card, lambda cheque=item: self._open_startup_cheque_from_alert(dialog, cheque)
            )

        footer = tk.Frame(shell, bg=self._dash_color("bg", self.colors["bg"]))
        footer.pack(fill="x", pady=(10, 0))
        tk.Label(
            footer, text="پس از بستن این هشدار، صفحهٔ اصلی در دسترس خواهد بود.",
            font=(self.font_family, 8), bg=self._dash_color("bg", self.colors["bg"]),
            fg=self._dash_color("muted"), anchor="e",
        ).pack(side="right", fill="x", expand=True, padx=(0, 8))
        tk.Button(
            footer, text="ادامه و ورود به صفحهٔ اصلی",
            command=dialog.destroy, font=(self.font_family, 9, "bold"),
            bg=self._dash_color("navy"), fg="#FFFFFF", activebackground=self._dash_color("navy"),
            activeforeground="#FFFFFF", relief="flat", bd=0, padx=15, pady=7,
        ).pack(side="left")
        try:
            dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
            dialog.grab_set()
            dialog.lift()
            dialog.focus_force()
        except tk.TclError:
            pass

    def _open_startup_cheque_from_alert(self, dialog, item):
        cheque_id = str((item or {}).get("id") or "")
        if not cheque_id or not self._can_open_page("عملیات چک"):
            return False
        self._pending_dashboard_cheque_id = cheque_id
        try:
            dialog.grab_release()
            dialog.destroy()
        except tk.TclError:
            pass
        self.show_page("عملیات چک")
        return True

    def _open_dashboard_cheque(self, item):
        cheque_id = str((item or {}).get("cheque_id") or "")
        if not cheque_id or not self._can_open_page("عملیات چک"):
            return False
        self._pending_dashboard_cheque_id = cheque_id
        self.show_page("عملیات چک")
        return True

    def _bind_dashboard_action(self, widget, callback):
        """Make a dashboard card/row and all its noninteractive children clickable."""
        if widget is None or not callable(callback):
            return
        try:
            widget.configure(cursor="hand2")
        except (tk.TclError, TypeError):
            pass

        def invoke(_event=None):
            callback()
            return "break"

        try:
            widget.bind("<Button-1>", invoke, add="+")
        except (tk.TclError, TypeError):
            pass
        try:
            children = widget.winfo_children()
        except (tk.TclError, AttributeError):
            children = ()
        for child in children:
            self._bind_dashboard_action(child, callback)

    def _open_dashboard_target(self, page, status_filter="", filters=None):
        """Navigate to an authorized screen and apply the block's data filters."""
        if not page or not self._can_open_page(page):
            return False
        self.show_page(page)
        if self.current_page != page:
            return False
        filters = dict(filters or {})
        status_filter = status_filter or filters.get("status", "")
        search_query = str(filters.get("search") or "")
        if page == "فهرست محموله‌ها":
            view = getattr(self, "consignment_view", None)
            if view is not None:
                if status_filter and hasattr(view, "status_var"):
                    view.status_var.set(status_filter)
                if search_query and hasattr(view, "search_var"):
                    view.search_var.set(search_query)
                if status_filter or search_query:
                    view.refresh()
        elif page in ("فهرست فروش‌ها", "برگشت از فروش"):
            view = getattr(self, "sales_view", None)
            if view is not None:
                if status_filter and hasattr(view, "status_var"):
                    view.status_var.set(status_filter)
                if search_query and hasattr(view, "search_var"):
                    view.search_var.set(search_query)
                if status_filter or search_query:
                    view.refresh()
        elif page in ("فهرست خریدها", "برگشت از خرید"):
            view = getattr(self, "purchase_view", None)
            if view is not None:
                if status_filter and hasattr(view, "status_var"):
                    view.status_var.set(status_filter)
                if search_query and hasattr(view, "search_var"):
                    view.search_var.set(search_query)
                if status_filter or search_query:
                    view.refresh()
        source_type = filters.get("source_type", "")
        if page == "موجودی کلی انبار":
            view = getattr(self, "inventory_view", None)
            if view is not None:
                if source_type and hasattr(view, "source_type_var"):
                    view.source_type_var.set(source_type)
                stock_state = filters.get("stock_state", "")
                if stock_state and hasattr(view, "stock_state_var"):
                    view.stock_state_var.set(stock_state)
                if source_type or stock_state:
                    view._update_filter_summary()
                    view.refresh()
        return True

    def _open_dashboard_activity(self, activity):
        target_page = getattr(activity, "target_page", "")
        target_id = getattr(activity, "target_id", "")
        if target_page == "فهرست محموله‌ها" and target_id:
            return self._open_dashboard_consignment_by_id(target_id)
        return self._open_dashboard_target(
            target_page, filters=getattr(activity, "target_filters", {})
        )

    def _dash_color(self, key, fallback=None):
        """Return a reference-dashboard color, with active-theme fallback."""
        colors = getattr(self, "colors", None) or THEMES.get(
            getattr(self, "theme_name", DEFAULT_THEME_NAME),
            THEMES[DEFAULT_THEME_NAME],
        )
        if fallback is None:
            fallback = colors.get("card", "#FFFFFF")
        return colors.get("dash_" + key, colors.get(key, fallback))

    @staticmethod
    def _mix_dashboard_color(first, second, fraction):
        """Blend two #RRGGBB colors; fraction=0 returns first, 1 returns second."""
        try:
            a = tuple(int(first[index:index + 2], 16) for index in (1, 3, 5))
            b = tuple(int(second[index:index + 2], 16) for index in (1, 3, 5))
            values = tuple(int(round(x + (y - x) * max(0.0, min(1.0, fraction)))) for x, y in zip(a, b))
            return "#{:02X}{:02X}{:02X}".format(*values)
        except (TypeError, ValueError):
            return first

    def _dashboard_icon(self, parent, name, color=None, size=26, background=None):
        """Draw a small resolution-independent dashboard pictogram with Tk Canvas.

        Canvas line art is used instead of emoji or external icon fonts so the
        icons remain available on the project's older Windows 7 installations.
        """
        color = color or self._dash_color("navy", "#14334F")
        background = background or self._dash_color("card", "#FFFFFF")
        canvas = tk.Canvas(
            parent, width=size, height=size, bg=background,
            highlightthickness=0, bd=0, takefocus=0,
        )
        scale = float(size) / 24.0
        width = max(1.5, size / 13.0)

        def xy(value):
            return value * scale

        def line(points, smooth=False):
            coords = [xy(value) for value in points]
            canvas.create_line(
                *coords, fill=color, width=width, capstyle=tk.ROUND,
                joinstyle=tk.ROUND, smooth=smooth,
            )

        def oval(box, fill="", outline=None, line_width=None):
            coords = [xy(value) for value in box]
            canvas.create_oval(
                *coords, fill=fill, outline=outline or color,
                width=line_width or width,
            )

        def rect(box, fill="", outline=None):
            canvas.create_rectangle(
                *[xy(value) for value in box], fill=fill,
                outline=outline or color, width=width,
            )

        if name in ("cart", "sales"):
            line((2, 4, 5, 4, 7, 15, 19, 15))
            line((7, 8, 21, 8, 18, 14, 8, 14))
            oval((8, 18, 11, 21), fill=background)
            oval((16, 18, 19, 21), fill=background)
        elif name in ("box", "package", "consignment"):
            line((3, 8, 12, 3, 21, 8, 12, 13, 3, 8))
            line((3, 8, 3, 18, 12, 23, 12, 13))
            line((21, 8, 21, 18, 12, 23))
            line((12, 3, 12, 13))
        elif name in ("users", "people", "owner"):
            oval((8, 3, 15, 10), fill="")
            oval((1, 7, 7, 13), fill="")
            line((5, 21, 5, 19, 7, 15, 11, 13, 15, 15, 17, 19, 17, 21))
            line((1, 20, 1, 18, 3, 15, 6, 14))
            line((18, 14, 21, 15, 23, 18, 23, 20))
        elif name in ("percent", "commission"):
            oval((3, 3, 9, 9), fill="")
            oval((15, 15, 21, 21), fill="")
            line((6, 19, 18, 5))
        elif name in ("handshake", "payables"):
            line((2, 9, 7, 5, 11, 8, 14, 6, 22, 11))
            line((2, 9, 7, 15, 10, 12, 14, 16, 17, 13, 20, 15, 22, 12))
            line((7, 15, 10, 18, 12, 16))
            line((14, 16, 16, 18, 18, 16))
        elif name in ("bell", "alert"):
            line((5, 17, 6, 15, 6, 10, 8, 6, 12, 4, 16, 6, 18, 10, 18, 15, 20, 17, 5, 17))
            line((10, 20, 12, 21, 14, 20))
            if name == "alert":
                line((12, 8, 12, 13))
                oval((11.3, 15.2, 12.7, 16.6), fill=color, outline=color, line_width=1)
        elif name in ("clock", "activity"):
            oval((3, 3, 21, 21), fill="")
            line((12, 6, 12, 12, 17, 15))
            if name == "activity":
                line((5, 13, 8, 13, 10, 9, 13, 16, 15, 12, 19, 12))
        elif name in ("user", "person"):
            oval((8, 3, 16, 11), fill="")
            line((4, 21, 4, 18, 6, 14, 9, 12, 15, 12, 18, 14, 20, 18, 20, 21))
        elif name in ("truck", "delivery"):
            rect((2, 7, 14, 17))
            line((14, 10, 19, 10, 22, 14, 22, 17, 14, 17))
            oval((5, 16, 9, 20), fill=background)
            oval((17, 16, 21, 20), fill=background)
        elif name in ("warehouse", "inventory"):
            line((2, 10, 12, 3, 22, 10))
            line((4, 9, 4, 21, 20, 21, 20, 9))
            rect((9, 13, 15, 21))
            line((6, 12, 8, 12))
        elif name == "calendar":
            rect((3, 5, 21, 21))
            line((3, 9, 21, 9))
            line((8, 2, 8, 7))
            line((16, 2, 16, 7))
            line((7, 13, 7, 13.1, 7.5, 13.1))
            line((12, 13, 12, 13.1, 12.5, 13.1))
            line((16, 17, 16, 17.1, 16.5, 17.1))
        elif name == "check":
            oval((2, 2, 22, 22), fill=color, outline=color)
            canvas.create_line(
                *[xy(value) for value in (6, 12, 10, 16, 18, 8)],
                fill="#FFFFFF", width=width, capstyle=tk.ROUND, joinstyle=tk.ROUND,
            )
        elif name in ("chart", "reports"):
            line((3, 21, 21, 21))
            rect((5, 12, 8, 20), fill=color, outline=color)
            rect((11, 8, 14, 20), fill=color, outline=color)
            rect((17, 4, 20, 20), fill=color, outline=color)
        else:
            oval((4, 4, 20, 20), fill="")
            line((8, 12, 11, 15, 17, 8))
        return canvas

    def _make_panel(self, parent, title, subtitle=None, on_click=None, icon=None):
        panel = tk.Frame(
            parent, bg=self._dash_color("card"),
            highlightbackground=self._dash_color("grid", self.colors["border"]),
            highlightthickness=1,
        )
        heading = tk.Frame(panel, bg=self._dash_color("card"))
        heading.pack(fill="x", padx=10, pady=(7, 5))
        title_label = tk.Label(
            heading, text=title, font=(self.font_family, 11, "bold"),
            bg=self._dash_color("card"), fg=self._dash_color("text"), anchor="e", justify="right", wraplength=520,
        )
        title_label.pack(side="right", fill="x", expand=True)
        if subtitle:
            tk.Label(
                heading, text=subtitle, font=(self.font_family, 8),
                bg=self._dash_color("card"), fg=self._dash_color("muted"),
                anchor="e", justify="right",
            ).pack(side="left")
        tk.Frame(panel, bg=self._dash_color("grid"), height=1).pack(fill="x", padx=9)
        if on_click:
            self._bind_dashboard_action(heading, on_click)
        return panel


    def _render_dashboard_activity_content(self, parent, activity):
        """Render an activity from independent text fields, never a mixed sentence.

        Persian title/field labels, Persian values, and Latin document references
        each receive their own Tk label.  A document number is therefore never
        embedded in Persian prose, and inventory direction is a word rather than
        a signed numeric string.
        """
        display_title = str(getattr(activity, "display_title", "") or "").strip()
        display_fields = tuple(getattr(activity, "display_fields", ()) or ())
        if not display_title or not display_fields:
            # Compatibility with external/older dashboard data providers.
            label = tk.Label(
                parent, text=dashboard_activity_display_text(activity.description),
                font=(self.font_family, 8), bg=self._dash_color("card"),
                fg=self._dash_color("text", self.colors["text"]), anchor="e", justify="right", wraplength=480,
            )
            label._rasme_rtl_text_locked = True
            label.grid(row=0, column=0, rowspan=2, sticky="ew", padx=(2, 6))
            label.bind(
                "<Configure>",
                lambda event, widget=label: widget.configure(
                    wraplength=max(160, event.width - 6)
                ),
                add="+",
            )
            return label

        parent.grid_columnconfigure(0, weight=1)
        title = tk.Label(
            parent, text=normalize_persian_display(display_title),
            font=(self.font_family, 8, "bold"), bg=self._dash_color("card"),
            fg=self._dash_color("text", self.colors["text"]), anchor="e", justify="right",
        )
        title._rasme_rtl_text_locked = True
        title.grid(row=0, column=0, sticky="e", padx=(2, 6), pady=(0, 1))

        meta = tk.Frame(parent, bg=self._dash_color("card"))
        meta.grid(row=1, column=0, sticky="e", padx=(2, 6))
        field_count = len(display_fields)
        for index, field in enumerate(display_fields):
            # Input fields are ordered right-to-left by the data adapter. Grid
            # uses physical left-to-right columns, so reverse the column index.
            column = field_count - index - 1
            group = tk.Frame(meta, bg=self._dash_color("card"))
            group.grid(row=0, column=column, sticky="e", padx=(4, 0))
            group.grid_columnconfigure(0, weight=0)
            group.grid_columnconfigure(1, weight=0)

            field_label = tk.Label(
                group, text=normalize_persian_display(getattr(field, "label", "")),
                font=(self.font_family, 7), bg=self._dash_color("card"),
                fg=self._dash_color("muted"), anchor="e", justify="right",
            )
            field_label._rasme_rtl_text_locked = True
            field_label.grid(row=0, column=1, sticky="e")

            direction = str(getattr(field, "direction", "rtl") or "rtl").lower()
            raw_value = str(getattr(field, "value", "") or "")
            if direction == "ltr":
                # The reference contains Latin letters/digits only.  It remains
                # isolated as its own left-to-right label with no bidi controls.
                display_value = raw_value
                value_anchor = "w"
                value_justify = "left"
                value_font = ("Arial", 7)
            else:
                display_value = normalize_persian_display(raw_value)
                value_anchor = "e"
                value_justify = "right"
                value_font = (self.font_family, 7)
            tone = str(getattr(field, "tone", "normal") or "normal")
            value_color = (
                self._dash_color("danger", self.colors["danger"]) if tone == "danger" else
                self._dash_color("green", self.colors["success"]) if tone == "success" else
                self._dash_color("text", self.colors["text"])
            )
            value_label = tk.Label(
                group, text=display_value, font=value_font,
                bg=self._dash_color("card"), fg=value_color,
                anchor=value_anchor, justify=value_justify,
            )
            value_label._rasme_rtl_text_locked = True
            value_label.grid(row=0, column=0, sticky="w" if direction == "ltr" else "e")
        return meta


    def _show_dashboard(self):
        """Render the reference dashboard using typed activity fields and per-user preferences."""
        self._refresh_cheque_alert_cache()
        cheque_alert_items = list(self._cheque_alert_cache[:4])
        snapshot = self.dashboard_data_source.get_dashboard_snapshot()
        self._dashboard_snapshot = snapshot
        prefs = dict(DASHBOARD_DEFAULTS)
        prefs.update(getattr(self, "dashboard_preferences", {}) or {})
        dashboard_bg = self._dash_color("bg", self.colors["bg"])
        dashboard_card = self._dash_color("card", self.colors["card"])
        try:
            self.content.configure(bg=dashboard_bg)
        except (tk.TclError, AttributeError):
            pass

        # Clear all per-render references so hidden widgets cannot retain stale controls.
        self.sales_canvas = None
        self.stock_canvas = None
        self.recent_consignment_tree = None
        self.recent_consignment_display = None
        self.dashboard_quick_actions_host = None
        self.dashboard_quick_action_buttons = {}
        self.dashboard_cash_menu = None
        self.dashboard_alert_rows = []
        self.dashboard_cheque_alert_rows = []
        self.dashboard_activity_rows = []
        self.dashboard_cheque_row = None
        self.dashboard_activity_panel = None
        self.dashboard_consignments_panel = None
        self.dashboard_sales_panel = None
        self.dashboard_stock_panel = None

        metric_definitions = [
            ("today_sales", "فروش امروز", "success"),
            ("consignor_payables", "طلب صاحبان بار", "danger"),
            ("customer_receivables", "مطالبات خریداران", "warning"),
            ("commission_income", "درآمد حق‌العمل ماه جاری", "accent"),
            ("supplier_payables", "بدهی تأمین‌کنندگان", "warning"),
        ]
        metric_definitions = [item for item in metric_definitions if prefs.get("metric_" + item[0], True)]
        self.dashboard_metric_cards = {}
        # Notes are intentionally omitted from the compact home-screen cards.
        self.dashboard_metric_notes = {}
        self.dashboard_metric_values = {}
        if metric_definitions:
            metric_row = tk.Frame(self.content, bg=dashboard_bg, height=80)
            metric_row.pack(fill="x", pady=(0, 6))
            metric_row.pack_propagate(False)
            metric_row.grid_rowconfigure(0, weight=1)
            for column_index in range(len(metric_definitions)):
                metric_row.grid_columnconfigure(column_index, weight=1, uniform="dashboard_metric_cards")
            for metric_index, (key, title_text, tone) in enumerate(metric_definitions):
                card = tk.Frame(
                    metric_row, bg=dashboard_card,
                    highlightbackground=self._dash_color("grid", self.colors["border"]),
                    highlightthickness=1,
                )
                card.grid(row=0, column=len(metric_definitions) - metric_index - 1,
                          sticky="nsew", padx=3)
                self.dashboard_metric_cards[key] = card
                tone_color = self._dashboard_tone(tone)
                tk.Frame(card, bg=tone_color, height=2).pack(fill="x", side="top")
                title_label = tk.Label(
                    card, text=rtl_text_run(title_text),
                    font=(self.font_family, 8, "bold"), bg=dashboard_card,
                    fg=self._dash_color("muted"), anchor="center", justify="center",
                    height=1, wraplength=230,
                )
                title_label.pack(fill="x", padx=5, pady=(3, 0))
                metric = snapshot.metrics.get(key)
                value_text = normalize_persian_display(metric.value) if metric and metric.value else "—"
                value_length = len(value_text)
                value_font_size = (
                    19 if value_length <= 7 else 18 if value_length <= 9
                    else 16 if value_length <= 12 else 14 if value_length <= 15 else 13
                )
                value_label = tk.Label(
                    card, text=rtl_text_run(value_text),
                    font=(self.font_family, value_font_size, "bold"),
                    bg=dashboard_card, fg=tone_color, anchor="center", justify="center",
                )
                value_label.pack(fill="both", expand=True, padx=4, pady=(0, 4))
                self.dashboard_metric_values[key] = value_label
                target_page = getattr(metric, "target_page", "") if metric else ""
                if target_page and self._can_open_page(target_page):
                    self._bind_dashboard_action(
                        card, lambda target=target_page, metric_item=metric: self._open_dashboard_target(
                            target, filters=getattr(metric_item, "target_filters", {})
                        )
                    )

        if prefs.get("widget_quick_actions", True):
            self._build_dashboard_quick_actions()

        visible_alerts = tuple(
            item for item in snapshot.alerts
            if prefs.get("alert_" + getattr(item, "category", "other"), True)
        )

        # Cheque follow-up spans the full width so all four cheque cards remain legible.
        # Operational alerts are shown in the lower analytics row, where they have
        # their own full-height panel without reducing the cheque cards' width.
        self.dashboard_cheque_panel = None
        self.dashboard_generic_alert_panel = None
        self.dashboard_alert_canvas = None
        self.dashboard_alert_scrollbar = None
        self.dashboard_alert_list = None
        self.dashboard_cheque_row = None
        if prefs.get("widget_alerts", True):
            cheque_panel = self._make_panel(
                self.content, "پیگیری چک‌ها",
                on_click=(lambda: self.show_page("عملیات چک"))
                if self._can_open_page("عملیات چک") else None,
            )
            # Keep the cheque cards visually compact. Unclear lower fragments
            # are removed from the card renderer instead of being clipped.
            cheque_panel.configure(height=118)
            cheque_panel.pack_propagate(False)
            cheque_panel.pack(fill="x", pady=(0, 5))
            self.dashboard_cheque_panel = cheque_panel
            self.dashboard_cheque_row = cheque_panel
            cheque_body = tk.Frame(cheque_panel, bg=dashboard_card)
            cheque_body.pack(fill="both", expand=True, padx=5, pady=(0, 2))
            cheque_body.grid_rowconfigure(0, weight=0)
            if cheque_alert_items:
                for index in range(len(cheque_alert_items)):
                    cheque_body.grid_columnconfigure(index, weight=1, uniform="dashboard_cheque_cards")
                for index, cheque_item in enumerate(cheque_alert_items):
                    cheque_slot = tk.Frame(
                        cheque_body, bg=dashboard_card, height=66,
                        highlightbackground=self._dash_color("grid", self.colors["border"]),
                        highlightthickness=1,
                    )
                    cheque_slot.grid_propagate(False)
                    cheque_slot.grid(row=0, column=len(cheque_alert_items) - index - 1,
                                     sticky="new", padx=2, pady=(1, 3))
                    alert_row = self._add_cheque_alert_row(cheque_slot, cheque_item)
                    self.dashboard_cheque_alert_rows.append(alert_row)
            else:
                empty_text = (
                    "اطلاعات پیگیری چک در دسترس نیست"
                    if getattr(self, "cheque_alert_service", None) is None
                    else "چک نیازمند پیگیری فعالی وجود ندارد"
                )
                tk.Label(
                    cheque_body, text=empty_text, font=(self.font_family, 9),
                    bg=dashboard_card, fg=self._dash_color("muted"), anchor="center",
                ).pack(fill="both", expand=True, pady=3)

        # Allocate space from the real dashboard viewport, not the physical monitor.
        # On Windows the taskbar and title/menu chrome reduce the usable content area.
        try:
            self.content.update_idletasks()
            dashboard_height = int(self.content.winfo_height())
        except (tk.TclError, AttributeError, TypeError, ValueError):
            dashboard_height = 0
        if dashboard_height <= 1:
            dashboard_height = max(560, int(self.root.winfo_height() or 720) - 72)
        if prefs.get("widget_activities", True) or prefs.get("widget_recent_consignments", True):
            focus_row_height = max(194, min(204, int(dashboard_height * 0.31)))
            focus_row = tk.Frame(self.content, bg=dashboard_bg, height=focus_row_height)
            focus_row.pack(fill="both", expand=False, pady=(0, 6))
            focus_row.pack_propagate(False)

            if prefs.get("widget_activities", True):
                activity_panel = self._make_panel(focus_row, "آخرین فعالیت‌ها")
                activity_panel.pack(side="left", fill="both", expand=True, padx=(0, 4))
                self.dashboard_activity_panel = activity_panel
                activity_preference_by_category = {
                    "consignment": "activity_consignments", "sales": "activity_sales",
                    "sales_return": "activity_sales_returns", "purchase": "activity_purchases",
                    "purchase_return": "activity_purchase_returns", "inventory": "activity_inventory",
                    "cash": "activity_cash",
                }
                visible_activities = tuple(
                    item for item in snapshot.activities
                    if prefs.get(activity_preference_by_category.get(getattr(item, "category", "other"), "activity_other"), True)
                )[:4]
                self.dashboard_visible_activities = visible_activities
                if visible_activities:
                    for item in visible_activities:
                        line = tk.Frame(activity_panel, bg=dashboard_card)
                        line.pack(fill="x", padx=8, pady=0)
                        line.grid_rowconfigure(0, minsize=12)
                        line.grid_rowconfigure(1, minsize=10)
                        line.grid_columnconfigure(2, weight=1)
                        line.grid_columnconfigure(1, minsize=4)
                        line.grid_columnconfigure(0, minsize=58)
                        time_label = tk.Label(
                            line, text=normalize_persian_display(item.time_text),
                            font=(self.font_family, 7), bg=dashboard_card,
                            fg=self._dash_color("muted"), anchor="w", width=7,
                        )
                        time_label.grid(row=0, column=0, rowspan=2, sticky="w", padx=(4, 0))
                        tone_bar = tk.Frame(
                            line, bg=self._dashboard_tone(item.tone), width=2, height=21,
                        )
                        tone_bar.grid(row=0, column=1, rowspan=2, sticky="ns", padx=(5, 5), pady=1)
                        tone_bar.grid_propagate(False)
                        content = tk.Frame(line, bg=dashboard_card)
                        content.grid(row=0, column=2, rowspan=2, sticky="ew", padx=(2, 4))
                        self._render_dashboard_activity_content(content, item)
                        activity_target = getattr(item, "target_page", "")
                        if activity_target and self._can_open_page(activity_target):
                            self._bind_dashboard_action(
                                line, lambda activity=item: self._open_dashboard_activity(activity)
                            )
                        self.dashboard_activity_rows.append(line)
                        tk.Frame(activity_panel, bg=self._dash_color("grid"), height=1).pack(fill="x", padx=10)
                else:
                    self._empty_panel_message(activity_panel)

            if prefs.get("widget_recent_consignments", True):
                consign_panel = self._make_panel(
                    focus_row, "محموله‌های اخیر",
                    on_click=(lambda: self._open_dashboard_target("فهرست محموله‌ها"))
                    if self._can_open_page("فهرست محموله‌ها") else None,
                )
                consign_panel.pack(side="right", fill="both", expand=True, padx=(4, 0))
                self.dashboard_consignments_panel = consign_panel
                self._build_recent_table(consign_panel, snapshot.consignments[:3])

        # Sales, inventory and operational alerts share a dedicated lower row.
        # Weighted columns (5:3:2) give the sales and stock charts enough width
        # while keeping a permanently visible alert panel at the same height.
        secondary_keys = ("widget_alerts", "widget_stock_chart", "widget_sales_chart")
        if any(prefs.get(key, True) for key in secondary_keys):
            # Reserve enough vertical room for complete multi-line alert text.
            secondary_height = max(204, min(250, int(dashboard_height * 0.35)))
            secondary = tk.Frame(self.content, bg=dashboard_bg, height=secondary_height)
            secondary.pack(fill="both", expand=True, pady=(0, 1))
            secondary.pack_propagate(False)
            sales_visible = bool(prefs.get("widget_sales_chart", True))
            stock_visible = bool(prefs.get("widget_stock_chart", True))
            alerts_visible = bool(prefs.get("widget_alerts", True))
            if sales_visible and stock_visible and alerts_visible:
                # Give operational-alert sentences enough horizontal room to
                # remain readable without squeezing the stock legend or chart.
                secondary.grid_columnconfigure(0, weight=4, uniform="dashboard_analytics")
                secondary.grid_columnconfigure(1, weight=3, uniform="dashboard_analytics")
                secondary.grid_columnconfigure(2, weight=3, uniform="dashboard_analytics")
            else:
                secondary.grid_columnconfigure(0, weight=1)
                secondary.grid_columnconfigure(1, weight=1 if stock_visible else 0)
                secondary.grid_columnconfigure(2, weight=1 if alerts_visible else 0)
            secondary.grid_rowconfigure(0, weight=1)

            if sales_visible:
                sales_currency_title = getattr(snapshot, "currency_title", "")
                sales_subtitle = ("۷ روز اخیر | {}".format(sales_currency_title)
                                  if sales_currency_title else "۷ روز اخیر")
                sales_panel = self._make_panel(
                    secondary, "روند فروش", subtitle=sales_subtitle,
                    on_click=(lambda: self._open_dashboard_target("فهرست فروش‌ها"))
                    if self._can_open_page("فهرست فروش‌ها") else None,
                )
                sales_span = 3 if not stock_visible and not alerts_visible else (2 if not stock_visible else 1)
                sales_panel.grid(
                    row=0, column=0, columnspan=sales_span,
                    sticky="nsew", padx=(0, 4) if (stock_visible or alerts_visible) else 0,
                )
                self.dashboard_sales_panel = sales_panel
                self.sales_canvas = tk.Canvas(
                    sales_panel, bg=dashboard_card, highlightthickness=0,
                    height=max(128, secondary_height - 48),
                )
                self.sales_canvas.pack(fill="both", expand=True, padx=8, pady=(0, 6))
                self.sales_canvas.bind("<Configure>", lambda _e: self._draw_sales_chart())

            if stock_visible:
                stock_panel = self._make_panel(
                    secondary, "وضعیت موجودی کالاها",
                    on_click=(lambda: self._open_dashboard_target("موجودی کلی انبار"))
                    if self._can_open_page("موجودی کلی انبار") else None,
                )
                stock_column = 1 if sales_visible else 0
                stock_span = 2 if not alerts_visible and sales_visible else (3 if not sales_visible and not alerts_visible else 1)
                stock_panel.grid(
                    row=0, column=stock_column, columnspan=stock_span,
                    sticky="nsew", padx=(4, 4) if sales_visible and alerts_visible else ((4, 0) if sales_visible else 0),
                )
                self.dashboard_stock_panel = stock_panel
                stock_body = tk.Frame(stock_panel, bg=dashboard_card)
                stock_body.pack(fill="both", expand=True, padx=8, pady=(0, 6))
                self.stock_canvas = tk.Canvas(
                    stock_body, bg=dashboard_card, highlightthickness=0,
                    width=156, height=max(128, secondary_height - 54),
                )
                self.stock_canvas.pack(side="right", fill="both", expand=True)
                stock_legend = tk.Frame(stock_body, bg=dashboard_card)
                stock_legend.pack(side="right", fill="both", expand=True, padx=(6, 4))
                segment_preference_by_label = {
                    "امانی و قابل برداشت": "stock_seg_consigned_available",
                    "خرید فروشگاه و قابل برداشت": "stock_seg_store_available",
                    "قرنطینه": "stock_seg_quarantine",
                    "ضایعات": "stock_seg_waste",
                }
                visible_stock_segments = tuple(
                    segment for segment in snapshot.stock_breakdown
                    if prefs.get(segment_preference_by_label.get(segment.label, "stock_seg_unknown"), True)
                )
                self._visible_stock_segments = visible_stock_segments
                if visible_stock_segments:
                    for segment in visible_stock_segments:
                        segment_target = getattr(segment, "target_page", "") or "موجودی کلی انبار"
                        segment_action = (
                            lambda target=segment_target, segment_item=segment: self._open_dashboard_target(
                                target, filters=getattr(segment_item, "target_filters", {})
                            )
                        ) if self._can_open_page(segment_target) else None
                        self._legend_row(
                            stock_legend, normalize_persian_display(segment.label),
                            normalize_persian_display(segment.display_value),
                            self._dashboard_tone(segment.tone), on_click=segment_action,
                        )
                else:
                    self._empty_panel_message(stock_legend, "اطلاعات موجودی برای نمایش ثبت نشده است.")
                self.stock_canvas.bind("<Configure>", lambda _e: self._draw_stock_chart())
            else:
                self._visible_stock_segments = ()

            if alerts_visible:
                alert_subtitle = (
                    "{} مورد فعال".format(to_persian_digits(len(visible_alerts)))
                    if visible_alerts else "بدون هشدار فعال"
                )
                generic_panel = self._make_panel(
                    secondary, "هشدارها و اطلاعیه‌ها", subtitle=alert_subtitle,
                )
                alert_column = 2 if sales_visible and stock_visible else (1 if sales_visible or stock_visible else 0)
                generic_panel.grid(
                    row=0, column=alert_column, sticky="nsew",
                    padx=(4, 0) if alert_column else 0,
                )
                self.dashboard_generic_alert_panel = generic_panel
                # The alert card is intentionally scrollable: every alert keeps
                # its complete sentence, even when several long warnings are
                # active at once. A scrollbar is shown only when needed.
                alert_viewport = tk.Frame(generic_panel, bg=dashboard_card)
                alert_viewport.pack(fill="both", expand=True, padx=4, pady=(2, 3))
                alert_canvas = tk.Canvas(
                    alert_viewport, bg=dashboard_card, highlightthickness=0,
                    borderwidth=0, yscrollincrement=18,
                )
                alert_scrollbar = tk.Scrollbar(
                    alert_viewport, orient="vertical", command=alert_canvas.yview,
                    width=8, borderwidth=0, highlightthickness=0,
                )
                alert_canvas.configure(yscrollcommand=alert_scrollbar.set)
                alert_canvas.pack(side="right", fill="both", expand=True)
                alert_inner = tk.Frame(alert_canvas, bg=dashboard_card)
                alert_window = alert_canvas.create_window(
                    (0, 0), window=alert_inner, anchor="nw", tags=("alert_inner",),
                )
                self.dashboard_alert_canvas = alert_canvas
                self.dashboard_alert_scrollbar = alert_scrollbar
                self.dashboard_alert_list = alert_inner

                def _sync_alert_scroll_region(_event=None):
                    try:
                        alert_canvas.update_idletasks()
                        alert_inner.update_idletasks()
                        viewport_height = int(alert_canvas.winfo_height())
                        if viewport_height <= 2:
                            return
                        needs_scroll = alert_inner.winfo_reqheight() > viewport_height + 2
                        if needs_scroll and not alert_scrollbar.winfo_manager():
                            alert_scrollbar.pack(side="left", fill="y", before=alert_canvas)
                        elif not needs_scroll and alert_scrollbar.winfo_manager():
                            alert_scrollbar.pack_forget()
                        alert_canvas.update_idletasks()
                        alert_canvas.itemconfigure(alert_window, width=max(1, alert_canvas.winfo_width()))
                        alert_canvas.configure(scrollregion=alert_canvas.bbox("all"))
                    except tk.TclError:
                        return

                alert_inner.bind("<Configure>", lambda _e: alert_canvas.after_idle(_sync_alert_scroll_region), add="+")
                alert_canvas.bind("<Configure>", lambda _e: alert_canvas.after_idle(_sync_alert_scroll_region), add="+")
                alert_viewport.bind("<Map>", lambda _e: alert_canvas.after_idle(_sync_alert_scroll_region), add="+")

                def _scroll_dashboard_alerts(event):
                    if getattr(event, "num", None) == 4:
                        direction = -1
                    elif getattr(event, "num", None) == 5:
                        direction = 1
                    else:
                        delta = int(getattr(event, "delta", 0) or 0)
                        direction = -1 if delta > 0 else (1 if delta < 0 else 0)
                    if direction:
                        alert_canvas.yview_scroll(direction, "units")
                    return "break"

                for target in (alert_canvas, alert_inner):
                    target.bind("<MouseWheel>", _scroll_dashboard_alerts, add="+")
                    target.bind("<Button-4>", _scroll_dashboard_alerts, add="+")
                    target.bind("<Button-5>", _scroll_dashboard_alerts, add="+")

                if visible_alerts:
                    for item in visible_alerts:
                        severity_color = self._dashboard_tone(item.severity)
                        alert_action = None
                        if item.target_page and self._can_open_page(item.target_page):
                            alert_action = lambda alert=item: self._open_dashboard_target(
                                alert.target_page, status_filter=getattr(alert, "target_status", ""),
                                filters=getattr(alert, "target_filters", {}),
                            )
                        alert_row = self._add_dashboard_alert_compact(
                            alert_inner, normalize_persian_display(item.title),
                            normalize_persian_display(item.occurred_at), severity_color,
                            on_click=alert_action,
                        )
                        self.dashboard_alert_rows.append(alert_row)
                else:
                    self._empty_panel_message(
                        alert_inner,
                        "موردی برای پیگیری ثبت نشده است؛ پیش‌نویس تأییدنشده یا موجودی غیرعادی فعال نیست.",
                    )
                alert_canvas.after_idle(_sync_alert_scroll_region)

        # The persistent application status bar already carries this note; do not
        # reserve a second line for the same text on the dashboard.
        if self.sales_canvas is not None:
            self._draw_sales_chart()
        if self.stock_canvas is not None:
            self._draw_stock_chart()


    def _build_dashboard_quick_actions(self):
        """Show selected compact shortcuts with Stage22 styling and RevP preferences."""
        prefs = dict(DASHBOARD_DEFAULTS)
        prefs.update(getattr(self, "dashboard_preferences", {}) or {})
        actions = (
            ("consignment", "ثبت محموله جدید", "ثبت محموله امانی", "consignments.create", "action_consignment"),
            ("purchase", "ثبت خرید", "فاکتور خرید", "purchases.create", "action_purchase"),
            ("sales", "ثبت فروش", "فاکتور فروش", "sales.create", "action_sales"),
        )
        available_actions = [
            item for item in actions
            if prefs.get(item[4], True) and item[3] in self.permissions and self._can_open_page(item[2])
        ]
        cash_pages = (("دریافت", "cashbank.create"), ("پرداخت", "cashbank.create"))
        available_cash_pages = [
            page for page, permission in cash_pages
            if prefs.get("action_cash", True) and permission in self.permissions and self._can_open_page(page)
        ]
        if not available_actions and not available_cash_pages:
            self.dashboard_quick_actions_host = None
            self.dashboard_quick_action_buttons = {}
            self.dashboard_cash_menu = None
            self.dashboard_cash_menu_items = ()
            return
        host = tk.Frame(self.content, bg=self._dash_color("bg", self.colors["bg"]), height=36)
        host.pack(fill="x", pady=(0, 6))
        host.pack_propagate(False)
        self.dashboard_quick_actions_host = host
        tk.Label(
            host, text="عملیات پرکاربرد", bg=self._dash_color("bg", self.colors["bg"]),
            fg=self._dash_color("text"), font=(self.font_family, 9, "bold"), anchor="e",
        ).pack(side="right", padx=(0, 7), pady=2)
        self.dashboard_quick_action_buttons = {}
        button_options = {
            "font": (self.font_family, 8, "bold"),
            "bg": self._mix_dashboard_color(self._dash_color("green"), self._dash_color("card"), 0.87),
            "fg": self._dash_color("text"),
            "activebackground": self._dash_color("accent"),
            "activeforeground": "#FFFFFF",
            "relief": "solid", "bd": 1,
            "highlightthickness": 1,
            "highlightbackground": self._dash_color("grid", self.colors["border"]),
            "padx": 12, "pady": 4, "cursor": "hand2",
        }
        for key, label, page, permission, _preference_key in available_actions:
            button = tk.Button(
                host, text=label,
                command=lambda target=page, action_key=key: self._request_navigation(
                    target, callback=lambda destination=target: self.show_page(destination),
                    request_key=("dashboard-quick", action_key),
                ), **button_options
            )
            button.pack(side="right", padx=3, pady=2)
            self.dashboard_quick_action_buttons[key] = button
        self.dashboard_cash_menu_items = tuple(available_cash_pages)
        if available_cash_pages:
            cash_button = tk.Button(
                host, text="دریافت و پرداخت  ▾",
                font=button_options["font"], bg=button_options["bg"], fg=button_options["fg"],
                activebackground=button_options["activebackground"], activeforeground=button_options["activeforeground"],
                relief="solid", bd=1, highlightthickness=1,
                highlightbackground=button_options["highlightbackground"], padx=12, pady=4,
                cursor="hand2", takefocus=1,
            )
            def open_cash_menu(_event=None, anchor=cash_button, entries=tuple(available_cash_pages)):
                # Reuse the same measured, RTL-aligned Toplevel popup as the
                # horizontal navigation menus. Native tk.Menu placement is
                # inconsistent on some Windows/Tk builds and was the remaining
                # source of the dashboard menu appearing near screen center.
                self.dashboard_cash_menu = self._show_dropdown_menu(anchor, entries)
                return "break"

            cash_button.configure(command=open_cash_menu)
            cash_button.bind("<space>", open_cash_menu)
            cash_button.bind("<Return>", open_cash_menu)
            cash_button.bind("<Down>", open_cash_menu)
            cash_button.pack(side="right", padx=3, pady=2)
            self.dashboard_quick_action_buttons["cash"] = cash_button
            self.dashboard_cash_menu = None
        else:
            self.dashboard_cash_menu = None


    def _dashboard_tone(self, tone):
        """Resolve a data-source tone to the navy/emerald dashboard palette."""
        tone_keys = {
            "accent": "accent", "success": "green", "warning": "orange",
            "danger": "danger", "blue": "blue", "orange": "orange",
        }
        key = tone_keys.get(tone, "green")
        colors = getattr(self, "colors", None) or THEMES.get(
            getattr(self, "theme_name", DEFAULT_THEME_NAME),
            THEMES[DEFAULT_THEME_NAME],
        )
        fallback = colors.get(key, colors.get("accent", "#0C9D96"))
        return self._dash_color(key, fallback)


    def _empty_panel_message(self, parent, text="اطلاعاتی برای نمایش ثبت نشده است"):
        tk.Label(
            parent, text=text,
            font=(self.font_family, 9), bg=self._dash_color("card"),
            fg=self._dash_color("muted"), anchor="center", justify="center",
        ).pack(fill="both", expand=True, padx=8, pady=8)


    def _legend_row(self, parent, title, value, color, on_click=None):
        row = tk.Frame(parent, bg=self._dash_color("card"))
        row.pack(fill="x", pady=5)
        tk.Label(
            row, text=title, font=(self.font_family, 9, "bold"),
            bg=self._dash_color("card"), fg=self._dash_color("text"),
            anchor="e",
        ).pack(side="right", fill="x", expand=True)
        tk.Label(
            row, text=value, font=(self.font_family, 9, "bold"),
            bg=self._dash_color("card"), fg=self._dash_color("text"), anchor="e",
        ).pack(side="left", padx=3)
        if on_click:
            self._bind_dashboard_action(row, on_click)
        return row


    def _add_cheque_alert_row(self, parent, item):
        """Render only the cheque identity, amount and status; omit clipped footer fragments."""
        card_bg = self._dash_color("card")
        row = tk.Frame(parent, bg=card_bg)
        row.pack(fill="both", expand=True, padx=4, pady=(0, 1))

        top = tk.Frame(row, bg=card_bg)
        top.pack(fill="x", padx=2, pady=(0, 0))
        title = normalize_persian_display(item.get("title") or "پیگیری چک")
        title_label = tk.Label(
            top, text=rtl_text_run(title), font=(self.font_family, 8, "bold"),
            bg=card_bg, fg=self._dash_color("text"), anchor="e", justify="right",
        )
        title_label.pack(side="right", fill="x", expand=True, padx=(0, 4))
        cheque_number = normalize_persian_display(item.get("cheque_number") or "—", convert_digits=False)
        due_text = self._cheque_alert_jalali_date(item.get("due_date"))
        tk.Label(
            top, text=rtl_text_run("{} | {}".format(cheque_number, due_text)),
            font=(self.font_family, 6),
            bg=card_bg, fg=self._dash_color("muted"), anchor="center",
        ).pack(side="left", padx=3)

        currency_code = str(item.get("currency_code") or "IRT").upper()
        currency_title = CURRENCY_TITLES.get(currency_code, currency_code)
        try:
            amount_number = int(item.get("amount_minor") or 0)
        except (TypeError, ValueError, OverflowError):
            amount_number = 0
        amount_text = rtl_money_text(
            to_persian_digits("{:,}".format(amount_number).replace(",", "٬")), currency_title
        )
        amount_line = tk.Frame(row, bg=card_bg)
        amount_line.pack(fill="x", padx=5, pady=(0, 1))
        tk.Label(
            amount_line, text="مبلغ چک", font=(self.font_family, 7),
            bg=card_bg, fg=self._dash_color("muted"), anchor="e",
        ).pack(side="right", padx=(0, 4))
        amount_label = tk.Label(
            amount_line, text=amount_text, font=(self.font_family, 10, "bold"),
            bg=card_bg, fg=self._dashboard_tone("warning"), anchor="e", justify="right",
        )
        amount_label.pack(side="right", fill="x", expand=True)
        amount_label._rasme_money_label = True
        status_text = normalize_persian_display(item.get("status_title") or "—")
        status_label = tk.Label(
            amount_line, text=rtl_text_run(status_text),
            font=(self.font_family, 6), bg=card_bg,
            fg=self._dash_color("muted"), anchor="w", justify="left",
        )
        status_label.pack(side="left", fill="x", expand=True, padx=(2, 4))

        # Party/bank metadata used to occupy a tiny final row and appeared as
        # illegible fragments at the card's lower edge on some display scales.
        # Keep these details in the full cheque operation page, not this summary.

        if self._can_open_page("عملیات چک"):
            self._bind_dashboard_action(row, lambda alert=item: self._open_dashboard_cheque(alert))
        return row

    @staticmethod
    def _cheque_alert_jalali_date(value):
        try:
            return format_jalali(date.fromisoformat(str(value or "")), persian_digits=True)
        except (TypeError, ValueError):
            return "—"

    def _add_dashboard_alert_compact(self, parent, text, time_text, color, on_click=None):
        """Show the complete alert sentence above its secondary detail, using full row width."""
        card_bg = self._dash_color("card")
        row = tk.Frame(parent, bg=card_bg)
        row.pack(fill="x", padx=5, pady=(2, 4))
        marker = tk.Frame(row, bg=color, width=3)
        marker.pack(side="right", fill="y", padx=(0, 6), pady=2)

        content = tk.Frame(row, bg=card_bg)
        content.pack(side="right", fill="x", expand=True, padx=(2, 4))
        title_label = tk.Label(
            content, text=rtl_text_run(str(text or "").strip()),
            font=(self.font_family, 9, "bold"), bg=card_bg,
            fg=self._dash_color("text"), anchor="e", justify="right",
            wraplength=220, padx=3, pady=3,
        )
        title_label.pack(fill="x", expand=True)

        detail = str(time_text or "").strip()
        detail_label = None
        if detail and detail not in ("نیازمند بررسی", "—"):
            detail_label = tk.Label(
                content, text=rtl_text_run(detail), font=(self.font_family, 6),
                bg=card_bg, fg=self._dash_color("muted"), anchor="e", justify="right",
            )
            detail_label.pack(fill="x", padx=2, pady=(0, 2))

        def resize_text(event=None):
            # Measure the actual title container, not the wider parent. This matters
            # because the old side-by-side timestamp consumed part of the text width.
            width = int(getattr(event, "width", 0) or content.winfo_width() or 0)
            if width > 1:
                title_label.configure(wraplength=max(150, width - 14))

        content.bind("<Configure>", resize_text, add="+")
        row.bind("<Configure>", lambda _event: content.after_idle(
            lambda: resize_text(type("WidthEvent", (), {"width": content.winfo_width()})())
        ), add="+")
        content.after_idle(lambda: resize_text(type("WidthEvent", (), {"width": content.winfo_width()})()))
        if on_click:
            self._bind_dashboard_action(row, on_click)
        row._rasme_alert_title_label = title_label
        row._rasme_alert_detail_label = detail_label
        return row


    def _add_alert(self, parent, text, time_text, color, on_click=None):
        """Render a compact RTL alert row without decorative icons."""
        row = tk.Frame(parent, bg=self._dash_color("card"))
        row.pack(fill="x", padx=9, pady=0)
        row.grid_columnconfigure(1, weight=1)
        row.grid_columnconfigure(0, minsize=66)
        time_label = tk.Label(
            row, text=rtl_text_run(time_text), font=(self.font_family, 8),
            bg=self._dash_color("card"), fg=self._dash_color("muted"),
            anchor="w", justify="left",
        )
        time_label.grid(row=0, column=0, sticky="w", padx=(5, 2), pady=8)
        description = tk.Label(
            row, text=rtl_text_run(text), font=(self.font_family, 9, "bold"),
            bg=self._dash_color("card"), fg=self._dash_color("text"),
            anchor="e", justify="right", wraplength=330,
        )
        description.grid(row=0, column=1, sticky="ew", padx=4, pady=7)
        tk.Frame(parent, bg=self._dash_color("grid"), height=1).pack(fill="x", padx=10)
        if on_click:
            self._bind_dashboard_action(row, on_click)
        return row


    def _consignment_status_style(self, status):
        """Map operational shipment states to the screenshot's semantic badges."""
        value = str(status or "").strip()
        if value in ("تأییدشده", "تاییدشده", "موجود", "موجود در انبار") or "قابل برداشت" in value:
            tone, label = "green", "موجود در انبار"
        elif "در حال فروش" in value or value == "فروش":
            tone, label = "blue", "در حال فروش"
        elif "تمام" in value or "تسویه" in value or "اتمام" in value:
            tone, label = "muted", "تمام‌شده"
        elif "در انتظار تحویل" in value or value in ("پیش‌نویس", "در انتظار"):
            tone, label = "orange", "در انتظار تحویل"
        elif "لغو" in value or "ابطال" in value:
            tone, label = "muted", "لغوشده"
        elif "انبار" in value or "موجود" in value:
            tone, label = "green", value
        elif not value:
            tone, label = "muted", "—"
        else:
            tone, label = "accent", value
        palette_key = {"green": "green", "blue": "blue", "orange": "orange", "muted": "muted", "accent": "accent"}[tone]
        active_colors = getattr(self, "colors", None) or THEMES[DEFAULT_THEME_NAME]
        text_color = self._dash_color(palette_key, active_colors.get("muted", "#536C7F"))
        soft_color = self._mix_dashboard_color(text_color, self._dash_color("card"), 0.88)
        return label, text_color, soft_color


    def _build_recent_table(self, parent, rows=()):
        """Show at most three compact shipment cards, visually aligned with the activity feed.

        A hidden native Treeview remains the source of selection/record identity so
        existing keyboard, double-click and receipt-opening behavior is preserved.
        Per-user visible-column preferences still determine which metadata is shown.
        """
        prefs = dict(DASHBOARD_DEFAULTS)
        prefs.update(getattr(self, "dashboard_preferences", {}) or {})
        all_columns = ("date", "status", "weight", "owner", "product", "number")
        columns = tuple(col for col in all_columns if prefs.get("recent_col_" + col, True))
        if not columns:
            self.recent_consignment_tree = None
            self.recent_consignment_display = None
            self.recent_consignment_visible_rows = []
            empty_label = tk.Label(
                parent,
                text="هیچ ستونی برای نمایش انتخاب نشده است؛ از بخش مدیریت داشبورد ستون‌های دلخواه را فعال کنید.",
                font=(self.font_family, 8), bg=self._dash_color("card"),
                fg=self._dash_color("muted"), anchor="center", justify="center", wraplength=520,
            )
            empty_label.pack(fill="both", expand=True, padx=10, pady=12)
            return None

        style_name, _ = configure_kodkhoda_treeview(
            self.root, self.font_family, self.theme_name, style_prefix="Rasme",
        )
        tree = ttk.Treeview(parent, columns=columns, show="headings", style=style_name,
                            height=3, selectmode="browse")
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        self.recent_consignment_tree = tree
        headers = {
            "date": "تاریخ ورود", "status": "وضعیت", "weight": "وزن خالص",
            "owner": "صاحب بار", "product": "کالا", "number": "شماره محموله",
        }
        for col in columns:
            tree.heading(col, text=headers[col], anchor="e")
            tree.column(col, width=100, minwidth=54, anchor="e", stretch=True)
        # The hidden native model retains the exact shipment IDs used by the
        # dashboard's existing selection and open-record callback.
        tree.place(x=-1400, y=-1400, width=1, height=1)

        table = tk.Frame(parent, bg=self._dash_color("card"))
        table.pack(fill="both", expand=True, padx=8, pady=(6, 8))
        self.recent_consignment_display = table
        self.recent_consignment_visible_rows = []
        visible_rows = tuple(rows or ())[:3]

        if not visible_rows:
            tk.Label(
                table, text="محموله‌ای برای نمایش ثبت نشده است",
                font=(self.font_family, 9), bg=self._dash_color("card"),
                fg=self._dash_color("muted"), anchor="center",
            ).pack(fill="both", expand=True, pady=14)
            tree.bind("<Double-1>", self._open_dashboard_consignment, add="+")
            return tree

        def bind_tree(widget, callback):
            widget.bind("<Double-Button-1>", callback, add="+")
            for child in widget.winfo_children():
                bind_tree(child, callback)

        for idx, item in enumerate(visible_rows):
            raw_values = {
                "date": normalize_persian_display(item.date),
                "status": normalize_persian_display(item.status),
                "weight": normalize_persian_display(item.net_weight),
                "owner": normalize_persian_display(item.owner),
                "product": normalize_persian_display(item.product),
                "number": normalize_persian_display(item.number),
            }
            raw_values["weight"] = "\u200f" + raw_values["weight"] if raw_values["weight"] not in ("", "—") else raw_values["weight"]
            status_label, status_fg, status_bg = self._consignment_status_style(raw_values["status"])
            tree_values = [status_label if col == "status" else raw_values[col] for col in columns]
            iid = str(getattr(item, "consignment_id", "") or "recent-{}".format(idx))
            status_tag = "recent_status_{}".format(idx)
            tree.tag_configure(status_tag, foreground=status_fg, background=status_bg)
            insert_kodkhoda_row(tree, "", "end", iid=iid, values=tuple(tree_values), tags=(status_tag,))

            row_bg = self._dash_color("card") if idx % 2 == 0 else self._dash_color("row_alt")
            row_frame = tk.Frame(
                table, bg=row_bg, highlightbackground=self._dash_color("grid"),
                highlightthickness=1, bd=0,
            )
            row_frame.configure(height=44)
            row_frame.pack(fill="x", pady=(0, 2))
            row_frame.pack_propagate(False)
            tone = self._dashboard_tone("success" if status_label in ("فعال", "تأییدشده", "تکمیل‌شده") else "warning")
            tk.Frame(row_frame, bg=tone, width=3).pack(side="right", fill="y")
            content = tk.Frame(row_frame, bg=row_bg)
            content.pack(side="right", fill="both", expand=True, padx=7, pady=2)
            top_line = tk.Frame(content, bg=row_bg)
            top_line.pack(fill="x")

            title_key = next((key for key in ("product", "owner", "status", "date") if key in columns), None)
            title_text = raw_values.get(title_key, "محموله") if title_key else "محموله"
            title_label = tk.Label(
                top_line, text=rtl_text_run(title_text or "محموله"),
                font=(self.font_family, 8, "bold"), bg=row_bg,
                fg=self._dash_color("text"), anchor="e", justify="right",
            )
            title_label.pack(side="right", fill="x", expand=True)
            if "number" in columns:
                number_label = tk.Label(
                    top_line, text=to_standard_digits(str(raw_values["number"] or "—")),
                    font=(self.font_family, 8, "bold"), bg=row_bg,
                    fg=self._dash_color("muted"), anchor="w", justify="left",
                )
                number_label.pack(side="left", padx=(2, 0))
            if "status" in columns:
                status_badge = tk.Label(
                    top_line, text=status_label, font=(self.font_family, 7, "bold"),
                    bg=status_bg, fg=status_fg, anchor="center", padx=6, pady=1,
                )
                status_badge.pack(side="left", padx=(5, 0))

            meta_keys = [key for key in ("date", "owner", "weight", "product")
                         if key in columns and key != title_key]
            meta_parts = []
            for key in meta_keys:
                value = status_label if key == "status" else raw_values[key]
                if value not in (None, "", "—"):
                    meta_parts.append("{} {}".format(headers[key], value))
            if "number" in columns and "product" not in columns and "owner" not in columns:
                meta_parts.append("{} {}".format(headers["number"], raw_values["number"]))
            if meta_parts:
                meta_label = tk.Label(
                    content, text=rtl_text_run("  |  ".join(meta_parts)),
                    font=(self.font_family, 7), bg=row_bg,
                    fg=self._dash_color("muted"), anchor="e", justify="right",
                )
                meta_label.pack(fill="x", pady=(1, 0))

            def open_row(_event=None, record_id=iid):
                try:
                    tree.selection_set(record_id)
                    tree.focus(record_id)
                except tk.TclError:
                    pass
                return self._open_dashboard_consignment()

            bind_tree(row_frame, open_row)
            self.recent_consignment_visible_rows.append(row_frame)

        tree.bind("<Double-1>", self._open_dashboard_consignment, add="+")
        return tree


    def _open_dashboard_consignment(self, _event=None):
        """Open the selected receipt directly from the dashboard when permitted."""
        if not self.consignment_service or "consignments.view" not in self.permissions:
            return
        tree = getattr(self, "recent_consignment_tree", None)
        if tree is None:
            return
        selection = tree.selection()
        if not selection:
            return
        consignment_id = selection[0]
        if str(consignment_id).startswith("recent-"):
            return
        return self._open_dashboard_consignment_by_id(consignment_id)

    def _open_dashboard_consignment_by_id(self, consignment_id):
        """Open the exact receipt referenced by a dashboard record."""
        if not self.consignment_service or "consignments.view" not in self.permissions:
            return False
        item = self.consignment_service.get(consignment_id)
        if not item:
            return False
        settings = (
            self.financial_setup_service.get_settings()
            if self.financial_setup_service is not None else None
        ) or {}
        base_currency = str(settings.get("base_currency") or "")
        currency_title = CURRENCY_TITLES.get(base_currency, "")
        ConsignmentReceiptView(
            self.root, item, self.font_family, self.theme_name,
            base_currency_title=currency_title,
            base_currency_code=base_currency,
        )
        return True

    def _draw_sales_chart(self):
        canvas = getattr(self, "sales_canvas", None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete("all")
        width = max(220, canvas.winfo_width())
        height = max(110, canvas.winfo_height())
        snapshot = getattr(self, "_dashboard_snapshot", None)
        points = snapshot.sales_points if snapshot is not None else ()
        if not points:
            canvas.create_text(
                width / 2, height / 2, text="اطلاعات فروش برای نمایش موجود نیست",
                fill=self._dash_color("muted"), font=(self.font_family, 9), anchor="center",
            )
            return
        left, right, top, bottom = 54, width - 12, 16, height - 38
        chart_h = max(40, bottom - top)
        chart_w = max(100, right - left)
        numeric_values = [float(point.value) for point in points]
        max_value = max([0.0] + numeric_values)
        min_value = min([0.0] + numeric_values)
        value_span = max(1.0, max_value - min_value)
        zero_y = top + (max_value / value_span) * chart_h
        grid_color = self._dash_color("grid", self.colors["border"])
        axis_color = self._dash_color("muted", self.colors["muted"])
        for idx in range(4):
            fraction = idx / 3.0
            y = top + fraction * chart_h
            tick = max_value - fraction * value_span
            canvas.create_line(left, y, right, y, fill=grid_color, width=1)
            canvas.create_text(
                left - 8, y, text=to_persian_digits("{:,.0f}".format(tick)), anchor="e",
                fill=axis_color, font=(self.font_family, 8),
            )
        canvas.create_line(left, top, left, bottom, fill=axis_color, width=1)
        canvas.create_line(left, bottom, right, bottom, fill=axis_color, width=1)
        step = chart_w / len(points)
        bar_w = max(12, step * 0.56)
        bar_top = self._dash_color("chart_top", self._dash_color("accent"))
        bar_bottom = self._dash_color("chart_bottom", self._dash_color("blue"))
        for idx, point in enumerate(points):
            x = left + (idx + 0.5) * step
            y_value = top + ((max_value - float(point.value)) / value_span) * chart_h
            tag = "sales-point-{}".format(idx)
            top_y, bottom_y = min(zero_y, y_value), max(zero_y, y_value)
            if float(point.value) >= 0:
                # Tk Canvas has no native gradients; narrow horizontal strips
                # provide a smooth teal-to-blue fill without external assets.
                strip_count = max(8, min(28, int(max(1, bottom_y - top_y))))
                for strip in range(strip_count):
                    fraction = strip / float(max(1, strip_count - 1))
                    strip_color = self._mix_dashboard_color(bar_top, bar_bottom, fraction)
                    y1 = top_y + (bottom_y - top_y) * strip / strip_count
                    y2 = top_y + (bottom_y - top_y) * (strip + 1) / strip_count + 0.6
                    canvas.create_rectangle(
                        x - bar_w / 2, y1, x + bar_w / 2, y2,
                        fill=strip_color, outline="", tags=(tag,),
                    )
            else:
                canvas.create_rectangle(
                    x - bar_w / 2, top_y, x + bar_w / 2, bottom_y,
                    fill=self.colors["danger"], outline="", tags=(tag,),
                )
            if float(point.value) != 0:
                label_y = y_value - 10 if point.value >= 0 else y_value + 10
                canvas.create_text(
                    x, label_y, text=to_persian_digits("{:,.0f}".format(point.value)),
                    fill=self._dash_color("text"), font=(self.font_family, 9, "bold"), tags=(tag,),
                )
            short_date = _short_jalali_chart_label(point.label)
            canvas.create_text(
                x, height - 13, text=rtl_text_run(short_date),
                fill=self._dash_color("text"), font=(self.font_family, 9), tags=(tag,),
            )
            if point.target_page and self._can_open_page(point.target_page):
                canvas.tag_bind(tag, "<Button-1>", lambda _event, item=point: (
                    self._open_dashboard_target(item.target_page, filters=getattr(item, "target_filters", {})),
                    "break",
                )[1])
                canvas.tag_bind(tag, "<Enter>", lambda _event: canvas.configure(cursor="hand2"))
                canvas.tag_bind(tag, "<Leave>", lambda _event: canvas.configure(cursor=""))


    def _draw_stock_chart(self):
        canvas = getattr(self, "stock_canvas", None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete("all")
        w, h = max(110, canvas.winfo_width()), max(110, canvas.winfo_height())
        snapshot = getattr(self, "_dashboard_snapshot", None)
        segments = getattr(self, "_visible_stock_segments", None)
        if segments is None:
            segments = snapshot.stock_breakdown if snapshot is not None else ()
        if not segments:
            canvas.create_text(w / 2, h / 2, text="بدون داده", fill=self._dash_color("muted"),
                               font=(self.font_family, 9), anchor="center")
            return
        total = sum(max(0.0, float(item.value)) for item in segments)
        if total <= 0:
            canvas.create_text(w / 2, h / 2, text="بدون داده", fill=self._dash_color("muted"),
                               font=(self.font_family, 9), anchor="center")
            return
        size = min(w, h) - 18
        x0, y0 = (w - size) / 2, (h - size) / 2
        start = 90
        for index, segment in enumerate(segments):
            value = max(0.0, float(segment.value))
            extent = (value / total) * 360.0
            tag = "stock-segment-{}".format(index)
            canvas.create_arc(x0, y0, x0 + size, y0 + size, start=start, extent=-extent,
                              style="pieslice", fill=self._dashboard_tone(segment.tone),
                              outline=self._dash_color("card"), width=2, tags=(tag,))
            if segment.target_page and self._can_open_page(segment.target_page):
                canvas.tag_bind(tag, "<Button-1>", lambda _event, item=segment: (
                    self._open_dashboard_target(item.target_page, filters=getattr(item, "target_filters", {})),
                    "break",
                )[1])
                canvas.tag_bind(tag, "<Enter>", lambda _event: canvas.configure(cursor="hand2"))
                canvas.tag_bind(tag, "<Leave>", lambda _event: canvas.configure(cursor=""))
            start -= extent
        hole = size * 0.55
        hx, hy = (w - hole) / 2, (h - hole) / 2
        canvas.create_oval(hx, hy, hx + hole, hy + hole, fill=self._dash_color("card"), outline=self._dash_color("card"))
        canvas.create_text(w / 2, h / 2, text="{}\nردیف".format(to_persian_digits("{:,.0f}".format(total))),
                           fill=self._dash_color("text"), font=(self.font_family, 11, "bold"), justify="center")


    def _show_license_activation(self):
        import tkinter.messagebox as messagebox
        from tkinter import ttk, messagebox
        from rasme_shared_core.licensing import MODULE_CATALOG

        panel = tk.Frame(self.content, bg=self.colors["card"], padx=20, pady=14)
        panel.pack(fill="both", expand=True, padx=8, pady=8)
        tk.Label(panel, text="مدیریت مجوزهای رسم کاسبی و قابلیت‌های افزوده",
                 font=(self.font_family, 16, "bold"), bg=self.colors["card"],
                 fg=self.colors["text"], anchor="e").pack(fill="x", pady=(0, 6))
        tk.Label(panel,
                 text="مجوز پایه رسم کاسبی و مجوزهای افزایشی را جداگانه نصب و پیگیری کنید. "
                      "هر کد فقط برای همین محصول و شناسه دستگاه معتبر است.",
                 font=(self.font_family, 10), bg=self.colors["card"], fg=self.colors["muted"],
                 anchor="e", justify="right", wraplength=900).pack(fill="x", pady=(0, 8))

        # نوار عملیات به پایین پنجره سنجاق می‌شود تا در نمایشگرهای کوتاه
        # زیر محتوای فرم یا خارج از محدوده دید قرار نگیرد.
        action_footer = tk.Frame(
            panel, bg=self.colors["card"],
            highlightbackground=self.colors.get("border", "#C8D0D8"),
            highlightthickness=1,
        )
        action_footer.pack(side="bottom", fill="x", pady=(8, 0))
        action_footer._rasme_license_action_footer = True
        tk.Frame(action_footer, bg=self.colors.get("border", "#C8D0D8"),
                 height=1).pack(fill="x", pady=(0, 6))
        tk.Label(
            action_footer,
            text="عملیات ثبت و به‌روزرسانی مجوز همیشه در پایین این پنجره در دسترس است.",
            font=(self.font_family, 8), bg=self.colors["card"], fg=self.colors["muted"],
            anchor="e", justify="right",
        ).pack(fill="x", padx=8, pady=(0, 4))
        buttons = tk.Frame(action_footer, bg=self.colors["card"])
        buttons.pack(fill="x", padx=6, pady=(0, 6))

        # بدنه جداگانه و قابل پیمایش است؛ نوار عملیات بالا/پایین نمی‌رود.
        scroll_host = tk.Frame(panel, bg=self.colors["card"])
        scroll_host.pack(fill="both", expand=True)
        body_canvas = tk.Canvas(
            scroll_host, bg=self.colors["card"], highlightthickness=0,
            borderwidth=0, yscrollincrement=24,
        )
        body_scrollbar = tk.Scrollbar(
            scroll_host, orient="vertical", command=body_canvas.yview,
        )
        body_canvas.configure(yscrollcommand=body_scrollbar.set)
        body_canvas.pack(side="right", fill="both", expand=True)
        body_scrollbar.pack(side="left", fill="y")
        body = tk.Frame(body_canvas, bg=self.colors["card"])
        body_window = body_canvas.create_window((0, 0), window=body, anchor="nw")

        def _sync_license_scroll_region(_event=None):
            body_canvas.configure(scrollregion=body_canvas.bbox("all"))

        def _fit_license_body_width(event):
            body_canvas.itemconfigure(body_window, width=max(1, event.width))

        body.bind("<Configure>", _sync_license_scroll_region, add="+")
        body_canvas.bind("<Configure>", _fit_license_body_width, add="+")

        def _license_mousewheel(event):
            try:
                delta = int(event.delta)
                if delta:
                    body_canvas.yview_scroll(-1 if delta > 0 else 1, "units")
            except (AttributeError, TypeError, tk.TclError):
                pass
            return "break"

        def _license_mousewheel_up(_event):
            body_canvas.yview_scroll(-1, "units")
            return "break"

        def _license_mousewheel_down(_event):
            body_canvas.yview_scroll(1, "units")
            return "break"

        for _widget in (body_canvas, body):
            _widget.bind("<MouseWheel>", _license_mousewheel, add="+")
            _widget.bind("<Button-4>", _license_mousewheel_up, add="+")
            _widget.bind("<Button-5>", _license_mousewheel_down, add="+")

        device_var = tk.StringVar(value=self.device_fingerprint)
        device_entry = ttk.Entry(body, textvariable=device_var, justify="left", state="readonly")
        device_entry.pack(fill="x", pady=4)

        def copy_device():
            self.root.clipboard_clear()
            self.root.clipboard_append(self.device_fingerprint)
            messagebox.showinfo("شناسه دستگاه", "شناسه دستگاه کپی شد.", parent=self.root)

        device_actions = tk.Frame(body, bg=self.colors["card"])
        device_actions.pack(fill="x", pady=4)
        build_rtl_caption_button(device_actions, "کپی شناسه دستگاه", copy_device,
                                 self.font_family, 9, bg="#285FA8", hover_bg="#3476C4",
                                 active_bg="#1D477E").pack(side="right", padx=(0, 6))

        def create_activation_request_file():
            from tkinter import filedialog, simpledialog
            from rasme_kasebi_persian import __version__
            from rasme_kasebi_persian.build_policy import PRODUCT_ID
            from rasme_shared_core.license_requests import save_activation_request
            from rasme_shared_core.device_binding import build_bound_activation_request

            stage = "آماده‌سازی اطلاعات درخواست"
            try:
                profile = self.business_profile_service.get_profile() if self.business_profile_service else None
                business_name = (profile or {}).get("business_name", "") if isinstance(profile, dict) else ""
                # A first activation may be requested before the business profile
                # wizard has completed. Ask for the minimum issuer-required field.
                if not str(business_name or "").strip():
                    business_name = simpledialog.askstring(
                        "نام بنگاه برای فعال‌سازی",
                        "برای ساخت درخواست مجوز، نام بنگاه یا فروشگاه را وارد کن:",
                        parent=self.root,
                    )
                    if not str(business_name or "").strip():
                        return
                stage = "ساخت و امضای هویت این رایانه"
                request = build_bound_activation_request(
                    PRODUCT_ID,
                    self.device_fingerprint,
                    data_directory=self.data_directory,
                    business_name=business_name,
                    organization_id=(profile or {}).get("organization_id") if isinstance(profile, dict) else None,
                    app_version=__version__,
                )
                suggested_name = "RasmeKasebi_Activation_Request_{}.almasreq".format(
                    self.device_fingerprint[:10]
                )
                stage = "انتخاب محل ذخیرهٔ فایل درخواست"
                path = filedialog.asksaveasfilename(
                    parent=self.root,
                    title="ذخیره فایل درخواست مجوز",
                    initialfile=suggested_name,
                    defaultextension=".almasreq",
                    filetypes=[
                        ("فایل درخواست مجوز گروه تجاری الماس", "*.almasreq"),
                        ("فایل درخواست", "*.json"),
                        ("همه فایل‌ها", "*.*"),
                    ],
                )
                if not path:
                    return
                stage = "اعتبارسنجی و ذخیرهٔ فایل درخواست امضاشده"
                saved_path = save_activation_request(request, path)
                messagebox.showinfo(
                    "ساخت فایل درخواست موفق",
                    "فایل درخواست مجوز امضاشده با موفقیت ساخته شد.\n\n"
                    "این فایل شامل اطلاعات مجوز و هویت رمزنگاری‌شدهٔ همین رایانه است؛ هیچ دیتابیس یا بک‌آپی در آن نیست.\n\n"
                    "فایل را بدون تغییر برای واحد صدور مجوز گروه تجاری الماس ارسال کن:\n{}\n\n"
                    "پس از دریافت مجوز، آن را از همین صفحه بارگذاری کن.".format(saved_path),
                    parent=self.root,
                )
            except Exception as exc:
                messagebox.showerror(
                    "ساخت فایل درخواست ناموفق",
                    "فایل درخواست مجوز ساخته نشد.\n\nمرحله: {}\nعلت: {}".format(stage, exc),
                    parent=self.root,
                )

        build_rtl_caption_button(device_actions, "ساخت فایل درخواست مجوز",
                                 create_activation_request_file, self.font_family, 9,
                                 bg="#187A57", hover_bg="#21966B", active_bg="#126344").pack(side="right", padx=6)

        def transfer_license_to_new_computer():
            from tkinter import filedialog
            from rasme_kasebi_persian import __version__
            from rasme_kasebi_persian.build_policy import PRODUCT_ID
            from rasme_shared_core.license_transfer import (
                create_transfer_package, inspect_transfer_target_request, read_transfer_state,
            )

            if not self.data_directory or not self.license_service:
                messagebox.showerror(
                    "انتقال مجوز در دسترس نیست",
                    "مسیر اطلاعات یا سرویس مجوز پیدا نشد؛ انتقال انجام نشد.", parent=self.root,
                )
                return
            try:
                if read_transfer_state(self.data_directory):
                    messagebox.showinfo(
                        "این نصب قفل انتقال است",
                        "مجوز این رایانه قبلاً برای انتقال قفل شده است. این نصب تا دریافت مجوز جایگزین روی رایانهٔ مقصد قابل استفاده نیست.",
                        parent=self.root,
                    )
                    return
                base_payload = self.license_service.installed_base_payload()
            except Exception as exc:
                messagebox.showerror("بررسی مجوز ناموفق", "مجوز پایه قابل بررسی نیست؛ انتقال انجام نشد.\n{}".format(exc), parent=self.root)
                return
            if not base_payload:
                messagebox.showwarning("مجوز پایه لازم است", "برای انتقال، ابتدا یک مجوز پایهٔ معتبر روی همین رایانه نصب کن.", parent=self.root)
                return

            # Select and verify the new computer BEFORE the destructive action.
            # This lets the user see which signed device request is being moved to.
            target_request_path = filedialog.askopenfilename(
                parent=self.root,
                title="انتخاب درخواست امضاشدهٔ رایانهٔ جدید",
                filetypes=[
                    ("درخواست مجوز رایانهٔ جدید", "*.almasreq"),
                    ("فایل‌های درخواست", "*.json"),
                    ("همه فایل‌ها", "*.*"),
                ],
            )
            if not target_request_path:
                return
            try:
                target_info = inspect_transfer_target_request(target_request_path, PRODUCT_ID)
            except Exception as exc:
                messagebox.showerror(
                    "درخواست رایانهٔ جدید معتبر نیست",
                    "امضای درخواست یا مشخصات دستگاه مقصد تأیید نشد؛ هیچ انتقالی انجام نشد.\n\n{}".format(exc),
                    parent=self.root,
                )
                return

            target_label = (target_info.get("device_label") or target_info.get("business_name")
                            or ("رایانه با شناسهٔ …{}".format(target_info["device_id"][-8:])))
            suggested = "RasmeKasebi_Transfer_{}.almasxfer".format(self.device_fingerprint[:10])
            output_path = filedialog.asksaveasfilename(
                parent=self.root,
                title="ذخیره پروندهٔ نهایی انتقال مجوز",
                initialfile=suggested,
                defaultextension=".almasxfer",
                filetypes=[("پروندهٔ انتقال مجوز", "*.almasxfer")],
            )
            if not output_path:
                return

            confirmed = messagebox.askyesno(
                "تأیید نهایی انتقال مجوز",
                "دستگاه مقصد شناسایی شد:\n{}\nشناسه دستگاه: …{}\n\n"
                "با تأیید انتقال، این رایانه بلافاصله قفل می‌شود و همهٔ منوها و بخش‌های رسم کاسبی از دسترس خارج می‌شوند؛ حتی پس از اجرای دوباره.\n\n"
                "قفل فقط پس از ساخت و تأیید پروندهٔ امضاشده ثبت می‌شود. هیچ پایگاه داده، نسخهٔ پشتیبان یا توکن پیام‌رسان به پروندهٔ انتقال اضافه نمی‌شود.\n\n"
                "آیا انتقال به همین رایانهٔ مقصد را انجام می‌دهی؟".format(
                    target_label, target_info["device_id"][-8:]
                ),
                parent=self.root,
            )
            if not confirmed:
                return

            try:
                result = create_transfer_package(
                    self.data_directory, target_request_path, output_path, base_payload,
                    PRODUCT_ID, self.device_fingerprint, app_version=__version__,
                )
            except Exception as exc:
                # After any ambiguous lock-write/readback failure, do not let
                # the user continue working on a machine that may already be locked.
                try:
                    observed_state = read_transfer_state(self.data_directory)
                    state_uncertain = False
                except Exception:
                    observed_state = None
                    state_uncertain = True
                if observed_state or state_uncertain:
                    messagebox.showerror(
                        "وضعیت قفل انتقال نامشخص است؛ برنامه بسته می‌شود",
                        "به‌دلیل خطا در تأیید وضعیت قفل، برای جلوگیری از استفادهٔ دوباره، این برنامه بسته می‌شود.\n\n"
                        "هیچ پروندهٔ انتقالی را ارسال نکن تا وضعیت بررسی شود.\n\n{}".format(exc),
                        parent=self.root,
                    )
                    try:
                        self.root.destroy()
                    except Exception:
                        pass
                    return
                messagebox.showerror(
                    "انتقال مجوز انجام نشد",
                    "قفل انتقال ثبت نشده است؛ این نصب همچنان فعال می‌ماند. پروندهٔ خروجی ناموفق قابل استفاده نیست و نباید ارسال شود.\n\n{}".format(exc),
                    parent=self.root,
                )
                return

            transfer_link = "https://ble.ir/almas_servicebot?start=lt_{}".format(result["transfer_id"])
            messagebox.showinfo(
                "انتقال مجوز ثبت شد؛ این رایانه قفل شد",
                "دستگاه مقصد: {}\n\nپروندهٔ انتقال امضاشده ساخته و قفل این رایانه با موفقیت ثبت شد.\n\n"
                "شناسهٔ پیگیری: {}\n\nفقط همین یک فایل را برای گروه تجاری الماس ارسال کن:\n{}\n\n"
                "پس از تأیید و صدور مجوز جدید برای رایانهٔ مقصد، این رایانه همچنان قفل می‌ماند. هیچ نسخهٔ پشتیبان یا اطلاعات حسابداری در پرونده وجود ندارد.\n\n"
                "این رایانه اکنون از استفاده خارج می‌شود.".format(
                    target_label, result["transfer_id"], result["manifest_path"]
                ),
                parent=self.root,
            )
            # The persistent lock is already committed. Close the current live
            # workspace now as well; the startup guard will reject every later
            # launch. Never leave the transferred source window usable.
            try:
                self.root.destroy()
            except Exception:
                pass
            try:
                import webbrowser
                webbrowser.open(transfer_link, new=2)
            except Exception:
                pass
            try:
                self.root.after(150, self.root.destroy)
            except Exception:
                try:
                    self.root.destroy()
                except Exception:
                    pass

        build_rtl_caption_button(
            device_actions, "انتقال مجوز به رایانه دیگر", transfer_license_to_new_computer,
            self.font_family, 9, bg="#9A5A12", hover_bg="#B96E19", active_bg="#77430D",
        ).pack(side="right", padx=6)
        tk.Label(
            body,
            text="برای دریافت مجوز، فایل درخواست را بسازید و برای شرکت ارسال کنید؛ کپی شناسه دستگاه فقط روش جایگزین است.",
            font=(self.font_family, 9), bg=self.colors["card"], fg=self.colors["muted"],
            anchor="e", justify="right", wraplength=900,
        ).pack(fill="x", pady=(0, 4))

        status_frame = tk.LabelFrame(body, text="وضعیت مجوزهای نصب‌شده",
                                     bg=self.colors["card"], fg=self.colors["text"],
                                     font=(self.font_family, 10, "bold"), padx=10, pady=8)
        status_frame.pack(fill="x", pady=(8, 8))
        status_text = tk.StringVar(value="")
        status_label = tk.Label(status_frame, textvariable=status_text,
                                bg=self.colors["card"], fg=self.colors["text"],
                                font=(self.font_family, 9), anchor="e", justify="right")
        status_label.pack(fill="x")

        def state_caption(value):
            return {"active": "فعال", "readonly": "فقط مشاهده", "disabled": "فعال نشده"}.get(value, value)

        def refresh_status():
            if self.license_service is None:
                status_text.set("سرویس اعتبارسنجی مجوز در دسترس نیست.")
                return
            try:
                evaluation = self.license_service.evaluate(refresh=True)
                status_labels = {
                    "active": "فعال",
                    "development_unlocked": "حالت توسعه؛ افزونه‌های پولی برای آزمون باز هستند",
                    "unlicensed": "مجوز پایه نصب نشده",
                    "expired_locked": "مجوز منقضی؛ ماژول‌ها قفل هستند",
                    "partially_expired_locked": "بخشی از مجوزها منقضی؛ ماژول‌های مربوط قفل هستند",
                    "expired_read_only": "منقضی؛ فقط مشاهده",
                    "partially_expired_read_only": "بخشی از مجوزها منقضی؛ فقط مشاهده",
                    "clock_rollback_locked": "ساعت رایانه عقب رفته؛ ماژول‌های تجاری قفل هستند",
                    "clock_state_error": "خطای ثبت وضعیت ساعت؛ ماژول‌های تجاری قفل هستند",
                    "invalid": "نامعتبر",
                    "configuration_error": "پیکربندی اعتبارسنجی ناقص است",
                    "transfer_locked": "انتقال مجوز تأیید شده؛ این رایانه قفل است",
                    "transfer_state_error": "خطای وضعیت انتقال؛ عملیات تغییردهنده قفل است",
                }
                lines = ["وضعیت بسته مجوز  {}".format(
                    status_labels.get(evaluation.status, "نامشخص")
                )]
                try:
                    base = self.license_service.installed_base_payload()
                except Exception:
                    base = None
                if base:
                    lines.append("شناسه بنگاه  {}".format(base.get("organization_id", "-")))
                    lines.append("نوع مجوز پایه  {}".format({
                        "perpetual": "دائمی", "subscription": "اشتراکی", "trial": "آزمایشی"
                    }.get(base.get("license_type"), base.get("license_type", "-"))))
                    lines.append("تاریخ و ساعت صدور: {}".format(
                        format_local_jalali_datetime(base.get("issued_at")) or "—"))
                    lines.append("تاریخ و ساعت شروع اعتبار: {}".format(
                        format_local_jalali_datetime(base.get("not_before")) or "—"))
                    lines.append("تاریخ و ساعت پایان اعتبار: {}".format(
                        format_local_jalali_datetime(base.get("expires_at")) or "بدون تاریخ انقضا"))
                    try:
                        from rasme_shared_core.licensing import MODULE_CATALOG
                        addon_payloads = [
                            item for item in self.license_service.installed_license_payloads()
                            if item.get("license_type") == "addon"]
                    except Exception:
                        addon_payloads = []
                    for addon in addon_payloads:
                        titles = "، ".join(
                            (MODULE_CATALOG.get(code) or {}).get("title", code)
                            for code in addon.get("modules", ()))
                        lines.append("افزونهٔ افزایشی  {}".format(titles or "-"))
                        lines.append("تاریخ و ساعت پایان اعتبار این افزونه: {}".format(
                            format_local_jalali_datetime(addon.get("expires_at"))
                            or "بدون تاریخ انقضا"))
                elif evaluation.status == "development_unlocked":
                    lines.append("برای آزمایش افزونه‌های تجاری، نصب مجوز پایه لازم نیست")
                else:
                    lines.append("مجوز پایه  نصب نشده")
                if (self.module_access_policy is not None
                        and self.module_access_policy.allows_purchased_module("bale", "view")):
                    lines.append("قابلیت ارتباطی افزوده  فعال")
                from rasme_kasebi_persian.core.jalali import to_persian_digits
                lines.append("تعداد کدهای نصب‌شده: {}".format(
                    to_persian_digits(len(self.license_service.store.read_tokens()))))
                if evaluation.errors:
                    lines.extend(evaluation.errors)
                # Keep Persian captions first and isolate numeric/date/version runs
                # at the display boundary so Windows/Tk bidi does not reorder them.
                from rasme_shared_core.persian_text import rtl_isolated_text_run
                status_text.set("\n".join("\u202b{}\u202c".format(rtl_isolated_text_run(line)) for line in lines))
            except Exception as exc:
                status_text.set("خواندن وضعیت مجوزها ناموفق بود. {}".format(exc))

        refresh_status()
        activation = tk.LabelFrame(body, text="ثبت کد مجوز یا افزونهٔ افزایشی",
                                   bg=self.colors["card"], fg=self.colors["text"],
                                   font=(self.font_family, 10, "bold"), padx=10, pady=8)
        activation.pack(fill="x", pady=6)
        tk.Label(activation, text="کد امضاشده دریافتی از گروه تجاری الماس",
                 font=(self.font_family, 10, "bold"), bg=self.colors["card"],
                 fg=self.colors["text"], anchor="e").pack(fill="x", pady=(0, 4))
        token_box = tk.Text(activation, height=3, wrap="word", font=(self.font_family, 9), undo=True)
        token_box.pack(fill="x", pady=4)

        def after_license_change():
            if callable(self.on_license_changed):
                try:
                    self.on_license_changed()
                except Exception:
                    pass
            self._build_horizontal_menus()
            refresh_status()

        def install():
            token_text = token_box.get("1.0", "end").strip()
            token = next((line.strip() for line in token_text.splitlines() if line.strip()), "")
            if not token:
                messagebox.showwarning("کد مجوز", "کد مجوز را وارد کنید.", parent=self.root)
                return
            if self.license_service is None:
                messagebox.showerror("فعال‌سازی در دسترس نیست", "سرویس مجوز در این نسخه پیکربندی نشده است.", parent=self.root)
                return
            try:
                result = self.license_service.install_token(token)
                token_box.delete("1.0", "end")
                after_license_change()
                messagebox.showinfo("ثبت مجوز موفق", "کد با موفقیت اعتبارسنجی و نصب شد. وضعیت بسته: {}".format(result.status), parent=self.root)
            except Exception as exc:
                messagebox.showerror("ثبت مجوز ناموفق", str(exc), parent=self.root)

        def load_token_file():
            from tkinter import filedialog
            path = filedialog.askopenfilename(
                parent=self.root, title="انتخاب فایل مجوز یا کد فعال‌سازی",
                filetypes=[("فایل مجوز گروه تجاری الماس", "*.lic *.txt *.almaslic"),
                           ("همه فایل‌ها", "*.*")],
            )
            if not path:
                return
            try:
                with open(path, "r", encoding="utf-8") as stream:
                    token = next((line.strip() for line in stream if line.strip()), "")
                if not token:
                    raise ValueError("فایل انتخاب‌شده کد مجوز ندارد.")
                token_box.delete("1.0", "end")
                token_box.insert("1.0", token)
                install()
            except Exception as exc:
                messagebox.showerror("بارگذاری فایل ناموفق", str(exc), parent=self.root)

        def load_transfer_install_package():
            """Install the ready-to-use development transfer package in one selection."""
            from tkinter import filedialog
            if self.license_service is None:
                messagebox.showerror(
                    "فعال‌سازی در دسترس نیست",
                    "سرویس مجوز در این نسخه پیکربندی نشده است.", parent=self.root
                )
                return
            path = filedialog.askopenfilename(
                parent=self.root, title="انتخاب بستهٔ آمادهٔ نصب مجوز انتقال",
                filetypes=[("بستهٔ نصب انتقال الماس", "*.zip"), ("همه فایل‌ها", "*.*")],
            )
            if not path:
                return
            try:
                from rasme_kasebi_persian.build_policy import (
                    BUILD_CHANNEL, LICENSE_PUBLIC_KEY, PRODUCT_ID,
                )
                from rasme_shared_core.transfer_install_package import install_transfer_install_package
                result = install_transfer_install_package(
                    path, self.license_service, BUILD_CHANNEL, LICENSE_PUBLIC_KEY,
                    PRODUCT_ID, self.device_fingerprint,
                )
                after_license_change()
                messagebox.showinfo(
                    "نصب بستهٔ انتقال موفق",
                    "مجوز رایانهٔ مقصد با موفقیت اعتبارسنجی و نصب شد.\n\n"
                    "شناسهٔ کلید صادرکننده: {key_id}\n"
                    "تعداد کلیدهای عمومی: {count}\n\n"
                    "این بسته از حلقهٔ عمومی خام استفاده می‌کند و فقط برای نسخهٔ توسعه‌ای است.\n"
                    "نسخهٔ تجاری باید کلید صادرکنندهٔ مورداعتماد را در زمان ساخت تثبیت کند.".format(
                        key_id=result["active_key_id"], count=result["key_count"]
                    ), parent=self.root,
                )
            except Exception as exc:
                messagebox.showerror("نصب بستهٔ انتقال ناموفق", str(exc), parent=self.root)

        build_rtl_caption_button(buttons, "نصب بسته آماده انتقال", load_transfer_install_package,
                                 self.font_family, 9, bg="#8A5A10", hover_bg="#A66F16",
                                 active_bg="#70480D").pack(side="right", padx=4)
        build_rtl_caption_button(buttons, "بارگذاری و ثبت فایل مجوز", load_token_file,
                                 self.font_family, 9, bg="#187A57", hover_bg="#21966B",
                                 active_bg="#126344").pack(side="right", padx=4)
        build_rtl_caption_button(buttons, "ثبت و اعتبارسنجی کد", install,
                                 self.font_family, 9, bg="#285FA8", hover_bg="#3476C4",
                                 active_bg="#1D477E").pack(side="right", padx=4)
        build_rtl_caption_button(buttons, "به‌روزرسانی وضعیت", refresh_status,
                                 self.font_family, 9, bg="#596579", hover_bg="#6D7B91",
                                 active_bg="#414B5B").pack(side="right", padx=4)

        tk.Label(body,
                 text="برای فعال‌سازی قابلیت‌های افزوده، ابتدا مجوز پایه رسم کاسبی و سپس کدهای مجوز مستقل مربوط را نصب کنید. "
                      "قابلیت‌هایی که مجوز معتبر ندارند، در رابط برنامه و لایهٔ سرویس در دسترس نخواهند بود. "
                      "مجوز دائمی آفلاین است و برای کار روزمره به اینترنت نیاز ندارد.",
                 font=(self.font_family, 9), bg=self.colors["card"], fg=self.colors["muted"],
                 anchor="e", justify="right", wraplength=900).pack(fill="x", pady=(8, 4))
        body_canvas.update_idletasks()
        _sync_license_scroll_region()

    def _close_fiscal_year_manually(self):
        """بستن سال مالی تنها با تأیید صریح کاربر از تنظیمات سیستم."""
        from tkinter import messagebox, simpledialog
        from datetime import date
        from rasme_kasebi_persian.core.fiscal_year import FiscalYearState, fiscal_year_of
        from rasme_kasebi_persian.core.jalali import to_persian_digits
        if not self.data_directory:
            messagebox.showerror("سال مالی", "مسیر اطلاعات برنامه مشخص نیست.", parent=self.root)
            return
        current_year = fiscal_year_of(date.today())
        suggested_year = current_year - 1
        year = simpledialog.askinteger(
            "بستن سال مالی", "شماره سال مالی شمسی که حساب‌وکتاب آن تمام شده است:",
            initialvalue=suggested_year, minvalue=1300, maxvalue=1600, parent=self.root)
        if year is None:
            return
        warning = ("با بستن سال مالی {}، اسناد تا پایان آن سال فقط‌خواندنی می‌شوند. "
                   "این عملیات را فقط پس از پایان بررسی حساب‌ها انجام دهید.\n\nآیا ادامه می‌دهید؟").format(
                       to_persian_digits(str(year)))
        if not ask_yes_no("تأیید بستن سال مالی", warning, parent=self.root):
            return
        try:
            result = FiscalYearState(self.data_directory).close_year(year)
        except Exception as exc:
            messagebox.showerror("بستن سال مالی", str(exc), parent=self.root)
            return
        messagebox.showinfo(
            "سال مالی بسته شد",
            "سال مالی {} تا تاریخ {} بسته شد.\nسال مالی بعدی: {}".format(
                to_persian_digits(str(result["closed_year"])),
                to_persian_digits(result["closed_through"].isoformat()),
                to_persian_digits(str(result["new_year"]))), parent=self.root)

    def _show_theme_settings(self):
        panel = tk.Frame(self.content, bg=self.colors["card"], highlightbackground=self.colors["border"], highlightthickness=1)
        panel.pack(fill="both", expand=True, padx=4, pady=4)
        tk.Label(panel, text="انتخاب پوستهٔ ظاهری", font=(self.font_family, 14, "bold"),
                 bg=self.colors["card"], fg=self.colors["text"], anchor="e").pack(fill="x", padx=20, pady=(20, 5))
        tk.Label(panel, text="رنگ رابط، سربرگ و نشان رسم کاسبی با انتخاب هر پوسته هماهنگ می‌شود.",
                 font=(self.font_family, 9), bg=self.colors["card"], fg=self.colors["muted"], anchor="e").pack(fill="x", padx=20)
        choices = tk.Frame(panel, bg=self.colors["card"])
        choices.pack(fill="x", padx=14, pady=24)
        for name, colors in THEMES.items():
            selected = name == self.theme_name
            tile = tk.Frame(choices, bg=self.colors["card"], highlightbackground=(colors["accent"] if selected else self.colors["border"]),
                            highlightthickness=(2 if selected else 1))
            tile.pack(side="right", fill="both", expand=True, padx=6)
            tk.Label(tile, text=name, font=(self.font_family, 10, "bold"), bg=self.colors["card"],
                     fg=self.colors["text"], anchor="e").pack(fill="x", padx=12, pady=(14, 8))
            swatches = tk.Frame(tile, bg=self.colors["card"])
            swatches.pack(fill="x", padx=10, pady=4)
            for color in (colors["navy"], colors["navy_2"], colors["accent"], colors["bg"]):
                tk.Frame(swatches, bg=color, height=24, highlightbackground=colors["border"], highlightthickness=1).pack(side="right", fill="x", expand=True, padx=2)
            btn = tk.Button(tile, text=("پوستهٔ فعال" if selected else "انتخاب این پوسته"),
                            command=lambda n=name: self.set_theme(n), font=(self.font_family, 9, "bold"),
                            bg=(colors["accent"] if not selected else colors["navy"]),
                            fg=(button_contrast_foreground(colors["accent"], dark=colors["navy"])
                                if not selected else "#FFFFFF"),
                            activebackground=colors["navy_2"], activeforeground="#FFFFFF",
                            relief="flat", bd=0, padx=8, pady=4, cursor="hand2")
            btn.pack(fill="x", padx=12, pady=(10, 14))
        note = tk.Label(panel, text="انتخاب پوسته فقط ظاهر برنامه را تغییر می‌دهد و روی اطلاعات یا محاسبات مالی اثر ندارد.",
                        font=(self.font_family, 9), bg=self.colors["accent_soft"], fg=self.colors["text"], anchor="e")
        note.pack(fill="x", padx=18, pady=(0, 18), ipady=10)


    def _show_business_profile_readonly(self):
        profile = self.business_profile_service.get_profile() if self.business_profile_service else None
        if not profile:
            self._show_module_landing("مشخصات بنگاه")
            return
        panel = self._make_panel(self.content, "مشخصات ثبت‌شده کسب‌وکار")
        panel.pack(fill="both", expand=True, padx=4, pady=4)
        fields = [
            ("نام تجاری", profile.get("business_name", "")),
            ("نوع مؤدی", profile.get("taxpayer_type", "")),
            ("نام رسمی / نام مؤدی", profile.get("legal_name", "")),
            ("کد ملی / شناسه ملی", profile.get("national_or_company_id", "")),
            ("کد اقتصادی", profile.get("economic_code", "")),
            ("تلفن اصلی", profile.get("phone_primary", "")),
            ("شهر", profile.get("city", "")),
            ("نشانی", profile.get("address", "")),
        ]
        grid = tk.Frame(panel, bg=self.colors["card"])
        grid.pack(fill="x", padx=14, pady=10)
        fields = [
            (label, normalize_persian_display(value, convert_digits=label not in ("رایانامه", "وبگاه")))
            for label, value in fields
        ]
        for index, (label, value) in enumerate(fields):
            row, col = divmod(index, 2)
            cell = tk.Frame(grid, bg=self.colors["card"])
            cell.grid(row=row, column=1-col, sticky="ew", padx=7, pady=5)
            grid.grid_columnconfigure(0, weight=1)
            grid.grid_columnconfigure(1, weight=1)
            tk.Label(cell, text=label, font=(self.font_family, 8, "bold"),
                     bg=self.colors["card"], fg=self.colors["muted"], anchor="e").pack(fill="x")
            tk.Label(cell, text=value, font=(self.font_family, 9),
                     bg=self.colors["card"], fg=self.colors["text"], anchor="e",
                     justify="right", wraplength=420).pack(fill="x", pady=(2, 0))
        tk.Label(panel, text="برای تغییر اطلاعات، مدیر اصلی باید وارد شود.",
                 font=(self.font_family, 8), bg=self.colors["accent_soft"],
                 fg=self.colors["navy"], anchor="e").pack(fill="x", padx=14, pady=12, ipady=8)

    def _show_report_not_ready(self, page):
        """Explain report readiness honestly instead of opening an empty mock page."""
        panel = tk.Frame(
            self.content, bg=self.colors["card"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        panel.pack(fill="both", expand=True, padx=4, pady=4)
        tk.Label(
            panel, text=page, font=(self.font_family, 14, "bold"),
            bg=self.colors["card"], fg=self.colors["text"], anchor="e",
        ).pack(fill="x", padx=20, pady=(24, 10))
        tk.Label(
            panel,
            text="این عنوان در ساختار گزارش‌های برنامه ثبت شده است، اما در نسخه فعلی هنوز گزارش مستقلِ متصل به داده‌های قطعی، محاسبات و خروجی چاپی/اکسل برای آن تکمیل نشده است.",
            font=(self.font_family, 10), bg=self.colors["card"],
            fg=self.colors["muted"], anchor="e", justify="right",
            wraplength=900,
        ).pack(fill="x", padx=20, pady=4)
        tk.Label(
            panel,
            text="برای جلوگیری از نمایش اطلاعات ناقص یا ساختگی، در حال حاضر عدد یا نتیجه‌ای در این صفحه ارائه نمی‌شود.",
            font=(self.font_family, 9, "bold"), bg=self.colors["accent_soft"],
            fg=self.colors["navy"], anchor="e", justify="right", wraplength=900,
        ).pack(fill="x", padx=20, pady=(14, 8), ipady=9)
        actions = tk.Frame(panel, bg=self.colors["card"])
        actions.pack(fill="x", padx=20, pady=10)
        tk.Button(
            actions, text="بازگشت به داشبورد",
            command=lambda: self._request_navigation(
                "داشبورد", callback=lambda: self.show_page("داشبورد"),
                request_key=("back-dashboard", self.current_page),
            ),
            font=(self.font_family, 9, "bold"), bg=self.colors["navy_2"],
            fg="#FFFFFF", relief="flat", padx=12, pady=5,
        ).pack(side="right")

    def _show_cheque_unavailable(self, page):
        """Explain why cheque actions are disabled without mislabeling the module as unfinished."""
        panel = tk.Frame(self.content, bg=self.colors["card"],
                         highlightbackground=self.colors["border"], highlightthickness=1)
        panel.pack(fill="both", expand=True, padx=4, pady=4)
        tk.Label(panel, text=page, font=(self.font_family, 14, "bold"),
                 bg=self.colors["card"], fg=self.colors["text"], anchor="e").pack(
                     fill="x", padx=20, pady=(22, 10))
        warning_background = self.colors.get("warning_soft", self.colors.get("accent_soft", self.colors["card"]))
        tk.Label(panel, text="دفتر چک در این اجرا در دسترس نیست.",
                 font=(self.font_family, 11, "bold"), bg=warning_background,
                 fg=self.colors["warning"], anchor="e", justify="right", wraplength=900).pack(
                     fill="x", padx=20, pady=5, ipady=9)
        tk.Label(panel,
                 text="برای جلوگیری از آسیب به سوابق، هیچ رکوردی حذف یا بازسازی نشده است. سایر بخش‌های برنامه فعال هستند؛ پس از بررسی گزارش فنی، عملیات چک دوباره فعال می‌شود.",
                 font=(self.font_family, 10), bg=self.colors["card"], fg=self.colors["text"],
                 anchor="e", justify="right", wraplength=900).pack(fill="x", padx=20, pady=8)
        if self.cheque_unavailable_log_path:
            tk.Label(panel, text="گزارش فنی: {}".format(self.cheque_unavailable_log_path),
                     font=(self.font_family, 8), bg=self.colors["card"], fg=self.colors["muted"],
                     anchor="e", justify="right", wraplength=900).pack(fill="x", padx=20, pady=4)
        tk.Button(panel, text="بازگشت به داشبورد",
                  command=lambda: self._request_navigation(
                      "داشبورد", callback=lambda: self.show_page("داشبورد"),
                      request_key=("back-dashboard", self.current_page),
                  ),
                  font=(self.font_family, 9, "bold"), bg=self.colors["navy_2"], fg="#FFFFFF",
                  relief="flat", padx=12, pady=5).pack(side="bottom", anchor="e", padx=20, pady=18)


    def _show_identity_verification_settings(self):
        """Dedicated application-Settings page for the optional identity add-on."""
        from rasme_kasebi_persian.ui.kodkhoda_layout import (
            build_kodkhoda_section, build_kodkhoda_button, build_rtl_field_caption,
        )
        from rasme_shared_core.persian_text import rtl_text_run

        panel = tk.Frame(
            self.content, bg=self.colors["card"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        panel.pack(fill="both", expand=True, padx=8, pady=8)
        tk.Label(
            panel, text=rtl_text_run("خدمات تأیید شماره و احراز هویت"),
            font=(self.font_family, 15, "bold"), bg=self.colors["card"],
            fg=self.colors["text"], anchor="e", justify="right",
        ).pack(fill="x", padx=20, pady=(20, 8))
        tk.Label(
            panel,
            text=rtl_text_run(
        "استعلام شاهکار و استعلام اطلاعات هویتی. تنظیم و فعال‌سازی فقط از همین بخش تنظیمات نرم‌افزار انجام می‌شود."
            ),
            font=(self.font_family, 9), bg=self.colors["card"],
            fg=self.colors["muted"], anchor="e", justify="right", wraplength=900,
        ).pack(fill="x", padx=20, pady=(0, 14))

        licensed = False
        try:
            licensed = bool(
                self.module_access_policy is not None
                and self.module_access_policy.allows_purchased_module("identity_verification", "view")
            )
        except Exception:
            licensed = False
        # Development-only preview opens configuration, but deliberately does
        # not change ModuleAccessPolicy or grant the operational add-on.
        settings_access = identity_settings_page_access(licensed)
        settings_preview = bool(settings_access and not licensed)

        settings = {}
        phone_settings = {}
        service_available = self.identity_verification_service is not None
        if settings_access and service_available:
            try:
                settings = self.identity_verification_service.get_settings()
                if self.phone_verification_service is not None:
                    phone_settings = self.phone_verification_service.get_settings()
            except Exception as exc:
                service_available = False
                load_error = str(exc)
        else:
            load_error = ""

        status_section = build_kodkhoda_section(
            panel, "وضعیت و دسترسی سرویس‌ها", self.font_family, self.theme_name, padx=14, pady=5,
        )
        status_body = status_section.content
        status_body.grid_columnconfigure(0, weight=1)
        status_body.grid_columnconfigure(1, weight=0)

        def add_status_row(row_index, title, value, value_color=None):
            row = tk.Frame(status_body, bg=self.colors["card"])
            row.grid(row=row_index, column=0, columnspan=2, sticky="ew", padx=7, pady=3)
            row.grid_columnconfigure(0, weight=1)
            value_label = tk.Label(
                row, text=rtl_text_run(value), font=(self.font_family, 9, "bold"),
                bg=self.colors["card"], fg=value_color or self.colors["text"],
                anchor="e", justify="right",
            )
            value_label.grid(row=0, column=0, sticky="e", padx=5, pady=2)
            build_rtl_field_caption(
                row, title, self.font_family, 9, self.colors["card"],
                self.colors["text"], bold=True,
            ).grid(row=0, column=1, sticky="e", padx=8, pady=2)

        if not settings_access:
            add_status_row(0, "مجوز افزونه", "فعال نیست", self.colors["warning"])
            add_status_row(1, "وضعیت افزونه", "غیرقابل استفاده تا زمان نصب مجوز", self.colors["muted"])
            for i, method in enumerate(("استعلام شاهکار", "استعلام اطلاعات هویتی"), start=2):
                add_status_row(i, method, "قفل — نیازمند مجوز افزایشی", self.colors["muted"])
            build_kodkhoda_button(
                panel, "رفتن به مدیریت مجوزها",
                lambda: self.show_page("مدیریت مجوزها"),
                self.font_family, self.theme_name, primary=True,
            ).pack(anchor="e", padx=20, pady=14)
            return

        if not service_available:
            if settings_preview:
                add_status_row(
                    0, "وضعیت دسترسی",
                    "پیش‌نمایش تنظیمات توسعه؛ مجوز عملیاتی افزونه صادر نشده",
                    self.colors["warning"],
                )
            else:
                add_status_row(0, "مجوز افزونه", "فعال است", self.colors["success"])
            add_status_row(1, "وضعیت سرویس", "در دسترس نیست", self.colors["danger"])
            tk.Label(
                status_body, text=rtl_text_run("سرویس تنظیمات در شروع برنامه بارگذاری نشده است. " + load_error),
                font=(self.font_family, 9), bg=self.colors["card"], fg=self.colors["danger"],
                anchor="e", justify="right", wraplength=850,
            ).grid(row=2, column=0, columnspan=2, sticky="ew", padx=10, pady=6)
            return

        module_on = bool(settings.get("module_enabled"))
        module_state = "فعال" if module_on else "خاموش"
        test_only_access = bool(
            self.module_access_policy is not None
            and "identity_verification" in getattr(
                self.module_access_policy, "development_test_modules", ()
            )
        )
        if settings_preview:
            add_status_row(
                0, "وضعیت دسترسی",
                "پیش‌نمایش تنظیمات در نسخهٔ توسعه؛ مجوز عملیاتی افزونه صادر نشده",
                self.colors["warning"],
            )
            display_module_state = (
                "تنظیمات فعال؛ اجرای استعلام همچنان نیازمند مجوز افزونه است"
                if module_on else "خاموش"
            )
        else:
            add_status_row(
                0, "مجوز افزونه",
                "دسترسی آزمایشی محلی؛ مجوز تجاری نصب نشده" if test_only_access else "فعال و معتبر",
                self.colors["warning"] if test_only_access else self.colors["success"],
            )
            display_module_state = module_state
        add_status_row(1, "وضعیت افزونه", display_module_state,
                       self.colors["warning"] if settings_preview else (
                           self.colors["success"] if module_on else self.colors["warning"]
                       ))
        next_row = 2
        shahkar_on = bool(settings.get("shahkar_enabled") and module_on)
        person_on = bool(settings.get("person_info_enabled") and module_on)
        zohal_ready = bool(settings.get("zohal_configured"))
        if settings_preview:
            shahkar_state = (
                "تنظیم شده؛ اجرای استعلام نیازمند مجوز افزونه است"
                if shahkar_on and zohal_ready else (
                    "فعال در تنظیمات؛ اتصال سامانهٔ استعلام باید تکمیل شود و اجرای استعلام مجوز می‌خواهد"
                    if shahkar_on else "غیرفعال"
                )
            )
            person_state = (
                "تنظیم شده؛ اجرای استعلام نیازمند مجوز افزونه است"
                if person_on and zohal_ready else (
                    "فعال در تنظیمات؛ اتصال سامانهٔ استعلام باید تکمیل شود و اجرای استعلام مجوز می‌خواهد"
                    if person_on else "غیرفعال"
                )
            )
        else:
            shahkar_state = "فعال و آماده" if shahkar_on and zohal_ready else (
                "فعال، نیازمند تکمیل اتصال سامانهٔ استعلام" if shahkar_on else "غیرفعال"
            )
            person_state = "فعال و آماده" if person_on and zohal_ready else (
                "فعال، نیازمند تکمیل اتصال سامانهٔ استعلام" if person_on else "غیرفعال"
            )
        add_status_row(next_row, "استعلام شاهکار", shahkar_state,
                       self.colors["success"] if shahkar_on and zohal_ready else self.colors["muted"])
        add_status_row(next_row + 1, "استعلام اطلاعات هویتی", person_state,
                       self.colors["success"] if person_on and zohal_ready else self.colors["muted"])

        build_kodkhoda_button(
            panel, "باز کردن تنظیمات افزونه",
            command=self._open_identity_verification_settings_dialog,
            font_family=self.font_family, theme_name=self.theme_name, primary=True,
        ).pack(anchor="e", padx=20, pady=14)

    def _open_identity_verification_settings_dialog(self):
        if "settings.manage" not in self.permissions:
            from tkinter import messagebox
            messagebox.showwarning("عدم دسترسی", "برای تغییر تنظیمات این افزونه، مجوز مدیریت تنظیمات لازم است.", parent=self.root)
            return
        if self.identity_verification_service is None:
            from tkinter import messagebox
            messagebox.showerror("تنظیمات افزونه", "سرویس تنظیمات افزونه در دسترس نیست.", parent=self.root)
            return
        try:
            from rasme_kasebi_persian.ui.identity_verification_settings import IdentityVerificationSettingsDialog
            bale_licensed = False
            try:
                from rasme_kasebi_persian.feature_flags import BALE_TEST_ACCESS_ENABLED
                bale_licensed = bool(BALE_TEST_ACCESS_ENABLED)
                if self.module_access_policy is not None:
                    bale_licensed = bale_licensed or bool(
                        self.module_access_policy.allows_purchased_module("bale", "view")
                    )
            except Exception:
                bale_licensed = False
            IdentityVerificationSettingsDialog(
                self.root, self.identity_verification_service, self.phone_verification_service,
                self.font_family, self.theme_name, actor_user_id=self.current_user_id,
                on_saved=lambda: self.show_page("خدمات تأیید شماره و احراز هویت"),
                bale_module_licensed=bale_licensed,
            )
        except Exception as exc:
            from tkinter import messagebox
            messagebox.showerror("تنظیمات افزونه", "باز کردن تنظیمات ناموفق بود: {}".format(exc), parent=self.root)

    def _show_module_landing(self, page):
        panel = tk.Frame(self.content, bg=self.colors["card"], highlightbackground=self.colors["border"], highlightthickness=1)
        panel.pack(fill="both", expand=True, padx=4, pady=4)
        tk.Label(panel, text=page, font=(self.font_family, 14, "bold"), bg=self.colors["card"],
                 fg=self.colors["text"], anchor="e").pack(fill="x", padx=20, pady=(22, 8))
        description = PAGE_DESCRIPTIONS.get(page, "این افزونه در معماری محصول تعریف شده است.")
        tk.Label(panel, text=description, font=(self.font_family, 10), bg=self.colors["card"],
                 fg=self.colors["muted"], anchor="e", justify="right", wraplength=900).pack(fill="x", padx=20)
        tk.Label(panel, text="وضعیت صفحهٔ نمونه؛ اتصال عملیات، دیتابیس و گزارش این بخش هنوز در شاخهٔ جدید تکمیل نشده است.",
                 font=(self.font_family, 9, "bold"), bg=self.colors["card"], fg=self.colors["warning"],
                 anchor="e", justify="right").pack(fill="x", padx=20, pady=(18, 4))
        # Document branding convention: the company mark and product mark are
        # supplied as separate high-resolution source assets for final forms/PDFs.
        logo_strip = tk.Frame(panel, bg=self.colors["card"])
        logo_strip.pack(side="bottom", anchor="e", padx=18, pady=18)
        tk.Label(logo_strip, text="نشان‌های رسمی برای سربرگ اسناد و گزارش‌ها در منابع برنامه تعبیه شده‌اند.",
                 font=(self.font_family, 8), bg=self.colors["card"], fg=self.colors["muted"], anchor="e").pack(side="right", padx=10)

    def set_theme(self, name):
        if name not in THEMES:
            return
        current = self.current_page
        self.theme_name = name
        self.root._rasme_theme_name = name
        if hasattr(self.root, "_rasme_financial_context"):
            self.root._rasme_financial_context["theme_name"] = name
        self.colors = resolve_shell_theme_colors(name)
        self.root._rasme_ui_palette = self.colors
        configure_ui_standard_styles(self.root, self.font_family, name)
        if self.on_theme_changed:
            try:
                self.on_theme_changed(name)
            except Exception:
                pass
        self.root.configure(bg=self.colors["bg"])
        self.header.configure(bg=self.colors["navy"])
        self.identity.configure(bg=self.colors["navy"])
        self.identity_top.configure(bg=self.colors["navy"])
        self.clock_row.configure(bg=self.colors["navy"])
        self.date_box.configure(bg=self.colors["navy"])
        self.date_caption.configure(bg=self.colors["navy"], fg="#E6EEF5")
        self.user_box.configure(bg=self.colors["navy"])
        self.user_label.configure(bg=self.colors["navy"])
        self.date_label.configure(bg=self.colors["navy"], fg="#E6EEF5")
        self.time_box.configure(bg=self.colors["navy"])
        self.time_caption.configure(bg=self.colors["navy"], fg="#E6EEF5")
        self.minute_label.configure(bg=self.colors["navy"], fg="#E6EEF5")
        if hasattr(self, "logout_button"):
            self.logout_button.configure(bg=self.colors["danger"], activebackground=self.colors["navy_2"],
                                         fg="#FFFFFF", activeforeground="#FFFFFF")
        if hasattr(self, "context_help_button"):
            self.context_help_button.configure(
                bg=self.colors["button"], fg=self.colors["button_text"],
                activebackground=self.colors["accent_soft"], activeforeground=self.colors["text"],
            )
        self.nav_host.configure(bg=self.colors["navy_2"])
        self.page_header.configure(bg=self.colors["bg"])
        self.page_title.configure(bg=self.colors["bg"], fg=self.colors["text"])
        self.page_desc.configure(bg=self.colors["bg"], fg=self.colors["text"],
                                 font=(self.font_family, 9, "bold"))
        self.content.configure(bg=self.colors["bg"])
        self.status.configure(bg=self.colors["navy"])
        self.status_text.configure(bg=self.colors["navy"])
        self._build_horizontal_menus()
        self.show_page(current, force=True)

    def _tick_clock(self):
        """Update only the changing time segments inside fixed-width containers."""
        now = datetime.now()
        # عنوان «تاریخ» در date_caption جداست تا در فونت‌ها/رندرهای مختلف
        # ویندوز، پس از عددها جابه‌جا نشود؛ این متغیر فقط عددهای تاریخ را نگه می‌دارد.
        date_text = format_jalali(now.date(), persian_digits=True)
        minute_text = to_persian_digits(now.strftime("%H:%M"))
        if date_text != self._last_date_text:
            self.date_var.set(date_text)
            self._last_date_text = date_text
        if minute_text != self._last_minute_text:
            self.minute_var.set(minute_text)
            self._last_minute_text = minute_text
        # No seconds are shown or polled; refresh at the next minute boundary.
        delay_to_next_minute_ms = (60 - now.second) * 1000 - now.microsecond // 1000
        self._clock_job = self.root.after(max(100, delay_to_next_minute_ms), self._tick_clock)

    def _schedule_bale_outbox_retry(self, delay_ms=10000):
        """Periodically process due Bale messages without blocking Tk's UI thread.

        Contact updates and operator inbox updates are polled about every twenty
        seconds; retryable outgoing messages are checked every ten seconds. Access still goes
        through the service proxy, so a missing/expired add-on entitlement is
        never bypassed by the background worker.
        """
        club_runtime = getattr(self, "customer_club_bot_runtime", None)
        club_service = getattr(club_runtime, "messaging_service", None) if club_runtime is not None else None
        if self.messaging_service is None and club_service is None:
            return

        def tick():
            self._bale_outbox_job = None
            service = self.messaging_service
            if (service is not None or club_service is not None) and self._bale_retry_worker_guard.acquire(False):
                self._bale_retry_tick_count += 1
                should_sync = self._bale_retry_tick_count % 2 == 0

                def worker():
                    try:
                        if service is not None and service.is_sending_enabled():
                            broker_dispatcher = getattr(self, "notification_bot_broker_service", None)
                            if broker_dispatcher is not None:
                                try:
                                    broker_dispatcher.process_pending(limit=50)
                                except Exception:
                                    # Broker notifications are independent, optional and retryable.
                                    pass
                            result = service.process_outbox(limit=20, sync_updates=should_sync) or {}
                            mismatch_details = list(result.get("link_mismatch_details") or [])
                            mismatch_count = int(result.get("link_mismatch") or 0)
                            if mismatch_count:
                                lines = [
                                    "درخواست اتصال ربات برای {} پرونده رد شد؛ شمارهٔ ارسال‌شده با شمارهٔ پرونده مطابقت نداشت و هیچ اتصالی انجام نشد.".format(
                                        to_persian_digits(mismatch_count)),
                                    "شمارهٔ ثبت‌شدهٔ پرونده را بررسی کنید و پس از اصلاح، دعوت تازه بفرستید.",
                                ]
                                for detail in mismatch_details[:5]:
                                    label = str(detail.get("party_name") or "طرف حساب")
                                    expected = str(detail.get("expected_phone_masked") or "—")
                                    provided = str(detail.get("provided_phone_masked") or "—")
                                    lines.append("• {} | شمارهٔ پرونده: {} | شمارهٔ ارسالی: {}".format(
                                        label, expected, provided))
                                if mismatch_count > len(mismatch_details):
                                    lines.append("موارد باقی‌مانده نیز در سوابق دعوت بله ثبت شده‌اند.")

                                def show_mismatch_notice(message="\n".join(lines)):
                                    try:
                                        messagebox.showwarning(
                                            "مغایرت شماره در اتصال ربات بله", message, parent=self.root,
                                        )
                                    except tk.TclError:
                                        pass
                                try:
                                    self.root.after(0, show_mismatch_notice)
                                except tk.TclError:
                                    pass
                    except Exception:
                        # The durable queue retains the last error; this worker
                        # is best effort and must never close or freeze the app.
                        pass
                    finally:
                        try:
                            runtime = getattr(self, "customer_club_bot_runtime", None)
                            club_service = getattr(runtime, "messaging_service", None) if runtime is not None else None
                            if club_service is not None:
                                # Sending queued messages is gated by this bot's current
                                # licence/settings; the read-only event scan still runs so
                                # diagnostics can show when sending is paused, and event
                                # baselines remain current without creating outbound messages.
                                try:
                                    if club_service.is_sending_enabled():
                                        delivery = club_service.process_outbox(limit=10, sync_updates=should_sync) or {}
                                        auto_notifier = getattr(runtime, "auto_messages_service", None)
                                        if auto_notifier is not None:
                                            _record_outbox_delivery_safely(auto_notifier, delivery)
                                except Exception:
                                    # Record only a fixed safe error state; no exception text,
                                    # message body or recipient data enters the diagnostics file.
                                    try:
                                        auto_notifier = getattr(runtime, "auto_messages_service", None)
                                        if auto_notifier is not None:
                                            _record_outbox_delivery_safely(auto_notifier, {"worker_error": True})
                                    except Exception:
                                        pass
                                    # A delivery failure must not suppress the diagnostic scan.
                                    pass
                                try:
                                    now_mono = time.monotonic()
                                    if now_mono - self._club_goal_notification_last_scan >= 60:
                                        self._club_goal_notification_last_scan = now_mono
                                        goal_notifier = getattr(runtime, "goal_notification_service", None)
                                        if goal_notifier is not None:
                                            goal_notifier.process_due_notifications()
                                        auto_notifier = getattr(runtime, "auto_messages_service", None)
                                        if auto_notifier is not None:
                                            auto_notifier.process_due_notifications()
                                        broker_notifier = getattr(runtime, "broker_notification_service", None)
                                        if broker_notifier is not None:
                                            broker_notifier.process_pending(limit=50)
                                except Exception:
                                    # Diagnostics are best-effort; do not interrupt the other bot.
                                    pass
                        finally:
                            try:
                                self._bale_retry_worker_guard.release()
                            except RuntimeError:
                                pass

                threading.Thread(target=worker, daemon=True, name="RasmeBaleOutboxRetry").start()
            try:
                self._bale_outbox_job = self.root.after(10000, tick)
            except tk.TclError:
                self._bale_outbox_job = None

        try:
            self._bale_outbox_job = self.root.after(max(500, int(delay_ms)), tick)
        except tk.TclError:
            self._bale_outbox_job = None

    def _bale_operator_inbox_sources(self):
        """Return bot services with a valid commercial grant or isolated development live-test grant."""
        notification_service = None
        club_service = None
        policy = getattr(self, "module_access_policy", None)
        try:
            if self.messaging_service is not None:
                notification_allowed = (
                    policy is None or BALE_TEST_ACCESS_ENABLED
                    or bool(policy.allows_purchased_module("bale", "view"))
                )
                if notification_allowed:
                    notification_service = self.messaging_service
        except Exception:
            notification_service = None
        try:
            runtime = getattr(self, "customer_club_bot_runtime", None)
            candidate = getattr(runtime, "messaging_service", None) if runtime is not None else None
            club_allowed = bool(
                candidate is not None and policy is not None
                and policy.allows_purchased_module("customer_club", "view")
            )
            if club_allowed:
                club_service = candidate
        except Exception:
            club_service = None
        return notification_service, club_service

    def _can_access_bale_operator_inbox(self):
        """Gate the inbox by settings RBAC and either an add-on or isolated UI preview.

        In the isolated development preview, the inbox surface remains visible for
        UI review even if neither bot has an entitlement. The preview branch does
        not create a service, grant send permissions, or change commercial gating.
        """
        # The all-modules preview is enabled only by the explicit isolated
        # development launcher and exact test-data directory. In that mode the
        # inbox is a read-only UI surface when no licensed bot service exists;
        # commercial builds never take this branch.
        if DEVELOPMENT_UI_PREVIEW_ALL_MODULES:
            return True
        if not (set(self.permissions) & {"settings.view", "settings.manage"}):
            return False
        notification_service, club_service = self._bale_operator_inbox_sources()
        return bool(notification_service is not None or club_service is not None)

    @staticmethod
    def _bale_operator_inbox_read_only_preview():
        """Ordinary isolated UI preview is read-only; explicit live test is separate."""
        return bool(DEVELOPMENT_UI_PREVIEW_ALL_MODULES and not DEVELOPMENT_BALE_LIVE_TEST)

    def _get_bale_operator_inbox_service(self):
        notification_service, club_service = self._bale_operator_inbox_sources()
        aggregate = BaleOperatorInboxAggregateService(
            notification_service=notification_service,
            customer_club_service=club_service,
        )
        return aggregate if aggregate.available else None

    def _open_bale_operator_inbox(self):
        """Open the combined incoming-message inbox without leaving the current page."""
        if not self._can_access_bale_operator_inbox():
            return False
        service = self._get_bale_operator_inbox_service()
        has_settings_rbac = bool(set(self.permissions) & {"settings.view", "settings.manage"})
        preview_only = bool(
            self._bale_operator_inbox_read_only_preview()
            or (DEVELOPMENT_UI_PREVIEW_ALL_MODULES and not has_settings_rbac)
        )
        if preview_only:
            # Ordinary isolated preview is deliberately detached from both bot
            # services. Real inbox access is available only through the explicit
            # live-test launcher or a licensed commercial installation.
            service = BaleOperatorInboxAggregateService()
        if service is None:
            return False
        dialog = self._bale_operator_dialog
        if dialog is not None and dialog.is_open():
            dialog.service = service
            setter = getattr(dialog, "set_read_only_preview", None)
            if callable(setter):
                setter(preview_only)
            else:
                dialog.refresh()
            try:
                dialog.window.deiconify()
                dialog.window.lift()
                dialog.window.focus_force()
            except tk.TclError:
                pass
            return True
        try:
            dialog = BaleOperatorInboxDialog(
                self.root, service, font_family=self.font_family,
                actor_name=self.current_user_name, colors=self.colors,
                on_close=self._on_bale_operator_dialog_closed,
                read_only_preview=preview_only,
            )
            self._bale_operator_dialog = dialog
            pending = service.list_operator_inbox(status="needs_reply", limit=500)
            ids = [row.get("id") for row in pending if row.get("id")]
            if ids and not preview_only:
                service.mark_operator_inbox_notified(ids)
            self._update_bale_inbox_button(len(pending))
            return True
        except Exception as exc:
            try:
                messagebox.showwarning("پیام‌های بله", "بازکردن صندوق پیام‌ها ناموفق بود: {}".format(str(exc)[:300]),
                                       parent=self.root)
            except tk.TclError:
                pass
            return False

    def _on_bale_operator_dialog_closed(self, dialog):
        if self._bale_operator_dialog is dialog:
            self._bale_operator_dialog = None

    def _update_bale_inbox_button(self, pending_count):
        button = getattr(self, "bale_inbox_button", None)
        if button is None:
            return
        try:
            count = max(0, int(pending_count))
            label = "✉ پیام‌های بله" if count == 0 else "✉ پیام‌های بله ({})".format(to_persian_digits(count))
            button.configure(text=label)
        except (tk.TclError, TypeError, ValueError):
            pass

    def _schedule_bale_operator_inbox(self, delay_ms=2500):
        """Poll durable messages from both licensed bots and alert the operator."""
        # The regular development preview is UI-only. Polling, acknowledgements
        # and replies belong exclusively to the explicit live-test profile or a
        # licensed commercial build.
        if self._bale_operator_inbox_read_only_preview():
            return
        # Schedule even if neither add-on is licensed yet. The permission is
        # rechecked each tick so a newly activated signed entitlement can make
        # the inbox available without restarting the desktop app.
        if not (set(self.permissions) & {"settings.view", "settings.manage"}):
            return

        def tick():
            self._bale_inbox_job = None
            service = self._get_bale_operator_inbox_service() if self._can_access_bale_operator_inbox() else None
            if service is None or not self._bale_inbox_poll_guard.acquire(False):
                try:
                    self._bale_inbox_job = self.root.after(2500, tick)
                except tk.TclError:
                    self._bale_inbox_job = None
                return

            def worker():
                rows = []
                error = ""
                try:
                    rows = service.list_operator_inbox(status="needs_reply", limit=500) or []
                except Exception as exc:
                    error = str(exc)

                def apply_result():
                    try:
                        if error:
                            # Routine module/database failures remain in the explicit inbox view.
                            return
                        pending = [row for row in rows if row.get("status") == "needs_reply"]
                        unnotified = [row for row in pending if not str(row.get("popup_notified_at") or "").strip()]
                        self._update_bale_inbox_button(len(pending))
                        dialog = self._bale_operator_dialog
                        if unnotified:
                            newest_id = str(unnotified[0].get("id") or "")
                            if dialog is None or not dialog.is_open():
                                dialog = BaleOperatorInboxDialog(
                                    self.root, service, font_family=self.font_family,
                                    actor_name=self.current_user_name, colors=self.colors,
                                    on_close=self._on_bale_operator_dialog_closed,
                                    read_only_preview=False,
                                )
                                self._bale_operator_dialog = dialog
                            else:
                                # Licenses can change while the desktop stays open;
                                # refresh the open dialog against the currently licensed sources
                                # before acknowledging new items from that source.
                                dialog.service = service
                            dialog.refresh(new_item_id=newest_id)
                            try:
                                dialog.window.deiconify()
                                dialog.window.lift()
                                dialog.window.bell()
                            except tk.TclError:
                                pass
                            ids = [row.get("id") for row in unnotified if row.get("id")]
                            if ids:
                                try:
                                    service.mark_operator_inbox_notified(ids)
                                except Exception:
                                    pass
                        elif dialog is not None and dialog.is_open():
                            dialog.service = service
                            dialog.refresh()
                    except Exception:
                        # Pop-up errors must not take down navigation or other work.
                        pass
                    finally:
                        try:
                            self._bale_inbox_poll_guard.release()
                        except RuntimeError:
                            pass
                        try:
                            self._bale_inbox_job = self.root.after(2500, tick)
                        except tk.TclError:
                            self._bale_inbox_job = None
                try:
                    self.root.after(0, apply_result)
                except tk.TclError:
                    try:
                        self._bale_inbox_poll_guard.release()
                    except RuntimeError:
                        pass

            threading.Thread(target=worker, daemon=True, name="RasmeBaleOperatorInboxPoll").start()

        try:
            self._bale_inbox_job = self.root.after(max(500, int(delay_ms)), tick)
        except tk.TclError:
            self._bale_inbox_job = None

    def _schedule_bale_management_reports(self, delay_ms=60000):
        """Queue due manager summaries off the UI thread, only for report managers.

        The service revalidates both signed module grants on every call. The
        schedule is local and is processed while the application is open; a
        due window missed while closed is checked once after the next launch.
        """
        if self.bale_management_reports_service is None or getattr(self, "_bale_management_reports_stopped", False):
            return
        if not {"reports.view", "settings.manage"}.issubset(self.permissions):
            return

        def tick():
            self._bale_management_reports_job = None
            if getattr(self, "_bale_management_reports_stopped", False):
                return
            service = self.bale_management_reports_service
            if (service is not None and
                    {"reports.view", "settings.manage"}.issubset(self.permissions) and
                    self._bale_management_reports_guard.acquire(False)):
                def worker():
                    try:
                        service.run_due_schedule(
                            permissions=self.permissions, actor=self.current_user_name,
                        )
                    except Exception:
                        # Expired/missing add-on grants and ordinary delivery
                        # errors must never interrupt the desktop event loop.
                        pass
                    finally:
                        try:
                            self._bale_management_reports_guard.release()
                        except RuntimeError:
                            pass
                        if not getattr(self, "_bale_management_reports_stopped", False):
                            try:
                                self.root.after(0, self._schedule_bale_management_reports, 60000)
                            except tk.TclError:
                                pass
                threading.Thread(
                    target=worker, daemon=True, name="RasmeBaleManagementReportSchedule",
                ).start()
            else:
                try:
                    self._bale_management_reports_job = self.root.after(60000, tick)
                except tk.TclError:
                    self._bale_management_reports_job = None

        try:
            self._bale_management_reports_job = self.root.after(max(1000, int(delay_ms)), tick)
        except tk.TclError:
            self._bale_management_reports_job = None

    def dispose(self):
        """Stop scheduled UI work without destroying the shared application root."""
        self._bale_management_reports_stopped = True
        if getattr(self, "_bale_management_reports_job", None):
            try:
                self.root.after_cancel(self._bale_management_reports_job)
            except tk.TclError:
                pass
            self._bale_management_reports_job = None
        if getattr(self, "_bale_outbox_job", None):
            try:
                self.root.after_cancel(self._bale_outbox_job)
            except tk.TclError:
                pass
            self._bale_outbox_job = None
        if getattr(self, "_bale_inbox_job", None):
            try:
                self.root.after_cancel(self._bale_inbox_job)
            except tk.TclError:
                pass
            self._bale_inbox_job = None
        inbox_dialog = getattr(self, "_bale_operator_dialog", None)
        if inbox_dialog is not None:
            try:
                inbox_dialog.close()
            except Exception:
                pass
            self._bale_operator_dialog = None
        self._hide_lock_tooltip()
        self._close_dropdown_menu(restore_focus=False)
        if getattr(self, "_pending_navigation_job", None) is not None:
            try:
                self.root.after_cancel(self._pending_navigation_job)
            except tk.TclError:
                pass
            self._pending_navigation_job = None
            self._pending_navigation_request = None
        if self._clock_job:
            try:
                self.root.after_cancel(self._clock_job)
            except tk.TclError:
                pass
            self._clock_job = None
        if getattr(self, "_cheque_alert_job", None):
            try:
                self.root.after_cancel(self._cheque_alert_job)
            except tk.TclError:
                pass
            self._cheque_alert_job = None
        if getattr(self, "_startup_cheque_due_alert_job", None):
            try:
                self.root.after_cancel(self._startup_cheque_due_alert_job)
            except tk.TclError:
                pass
            self._startup_cheque_due_alert_job = None
        startup_dialog = getattr(self, "_startup_cheque_due_dialog", None)
        if startup_dialog is not None:
            try:
                startup_dialog.grab_release()
                startup_dialog.destroy()
            except tk.TclError:
                pass
            self._startup_cheque_due_dialog = None
        self._last_date_text = ""
        self._last_minute_text = ""
        page_views = self._capture_page_views()
        self._dispose_page_view_objects(page_views.values())
        for name, view in page_views.items():
            if getattr(self, name, None) is view:
                setattr(self, name, None)
        binding_id = getattr(self, "_root_click_binding_id", None)
        if binding_id:
            try:
                self.root._unbind(("bind", "all", "<Button-1>"), binding_id)
            except tk.TclError:
                pass
            self._root_click_binding_id = None

    def close(self):
        self.dispose()
        self.root.destroy()
