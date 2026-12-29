"""Permission catalog and default roles for Rasme Kasebi.

The catalog is intentionally data-driven. It is stored in SQLite so custom roles
and per-user exceptions can be managed without changing application code.
"""
from collections import OrderedDict

# code: (module, action, Persian title)
PERMISSIONS = OrderedDict([
    ("dashboard.view", ("dashboard", "view", "مشاهده داشبورد")),
    ("users.view", ("users", "view", "مشاهده کاربران")),
    ("users.create", ("users", "create", "ایجاد کاربر")),
    ("users.edit", ("users", "edit", "ویرایش کاربر")),
    ("users.disable", ("users", "disable", "غیرفعال‌سازی کاربر")),
    ("users.assign_roles", ("users", "assign_roles", "تخصیص نقش به کاربر")),
    ("users.manage_permissions", ("users", "manage_permissions", "مدیریت دسترسی اختصاصی کاربر")),
    ("users.reset_password", ("users", "reset_password", "بازنشانی رمز کاربر")),
    ("roles.view", ("roles", "view", "مشاهده نقش‌ها")),
    ("roles.create", ("roles", "create", "ایجاد نقش")),
    ("roles.edit", ("roles", "edit", "ویرایش نقش و مجوزها")),
    ("roles.delete", ("roles", "delete", "حذف نقش سفارشی")),
    ("business_profile.view", ("business_profile", "view", "مشاهده اطلاعات کسب‌وکار")),
    ("business_profile.manage", ("business_profile", "manage", "مدیریت اطلاعات کسب‌وکار")),
    ("parties.view", ("parties", "view", "مشاهده اشخاص و طرف‌حساب‌ها")),
    ("parties.create", ("parties", "create", "ایجاد شخص و طرف‌حساب")),
    ("parties.edit", ("parties", "edit", "ویرایش اشخاص و طرف‌حساب‌ها")),
    ("parties.disable", ("parties", "disable", "غیرفعال‌سازی و فعال‌سازی اشخاص")),
    ("products.view", ("products", "view", "مشاهده کالاها")),
    ("products.create", ("products", "create", "ایجاد کالا")),
    ("products.edit", ("products", "edit", "ویرایش کالا")),
    ("warehouses.view", ("warehouses", "view", "مشاهده انبارها")),
    ("warehouses.manage", ("warehouses", "manage", "مدیریت انبارها")),
    ("consignments.view", ("consignments", "view", "مشاهده محموله‌های امانی")),
    ("consignments.create", ("consignments", "create", "ثبت محموله امانی")),
    ("consignments.edit", ("consignments", "edit", "ویرایش محموله امانی")),
    ("consignments.post", ("consignments", "post", "قطعی‌سازی رسید محموله")),
    ("consignments.cancel", ("consignments", "cancel", "ابطال رسید محموله")),
    ("consignments.return", ("consignments", "return", "ثبت عودت بار به صاحب بار")),
    ("inventory.view", ("inventory", "view", "مشاهده موجودی")),
    ("inventory.adjust", ("inventory", "adjust", "اصلاح موجودی")),
    ("purchases.view", ("purchases", "view", "مشاهده خریدها")),
    ("purchases.create", ("purchases", "create", "ثبت خرید")),
    ("purchases.edit", ("purchases", "edit", "ویرایش خرید پیش‌نویس")),
    ("purchases.post", ("purchases", "post", "قطعی‌سازی خرید")),
    ("purchases.return", ("purchases", "return", "ثبت برگشت از خرید")),
    ("sales.view", ("sales", "view", "مشاهده فروش‌ها")),
    ("sales.create", ("sales", "create", "ثبت فروش")),
    ("sales.edit", ("sales", "edit", "ویرایش فروش پیش‌نویس")),
    ("sales.post", ("sales", "post", "قطعی‌سازی فروش")),
    ("sales.override_below_contract_price", ("sales", "override_below_contract_price", "تأیید فروش زیر قیمت تضمینی صاحب بار و ثبت زیان")),
    ("sales.return", ("sales", "return", "ثبت برگشت از فروش")),
    ("consignments.contracts.manage", ("consignments", "contracts_manage", "ثبت قرارداد حق‌العمل برای بارهای قدیمی")),
    ("cashbank.view", ("cashbank", "view", "مشاهده صندوق و بانک")),
    ("cashbank.create", ("cashbank", "create", "ثبت دریافت و پرداخت")),
    ("cashbank.edit", ("cashbank", "edit", "ویرایش سند دریافت و پرداخت")),
    ("cashbank.post", ("cashbank", "post", "قطعی‌سازی دریافت و پرداخت")),
    ("accounting.view", ("accounting", "view", "مشاهده حسابداری")),
    ("accounting.create", ("accounting", "create", "ثبت سند حسابداری")),
    ("accounting.post", ("accounting", "post", "قطعی‌سازی سند حسابداری")),
    ("vat.view", ("vat", "view", "مشاهده گزارش مالیات بر ارزش افزوده")),
    ("reports.view", ("reports", "view", "مشاهده گزارش‌ها")),
    ("reports.export", ("reports", "export", "خروجی گرفتن از گزارش‌ها")),
    ("reports.print", ("reports", "print", "چاپ گزارش‌ها")),
    ("settings.view", ("settings", "view", "مشاهده تنظیمات")),
    ("settings.manage", ("settings", "manage", "مدیریت تنظیمات")),
    ("backup.create", ("backup", "create", "ایجاد پشتیبان")),
    ("backup.restore", ("backup", "restore", "بازیابی پشتیبان")),
    ("audit.view", ("audit", "view", "مشاهده سوابق فعالیت و امنیت")),
])

ALL_PERMISSION_CODES = tuple(PERMISSIONS.keys())

OWNER_PERMISSIONS = ALL_PERMISSION_CODES

MANAGER_PERMISSIONS = tuple(
    code for code in ALL_PERMISSION_CODES
    if code not in (
        "users.manage_permissions", "roles.create", "roles.edit", "roles.delete",
        "backup.restore",
    )
)

ROLE_DEFINITIONS = OrderedDict([
    ("owner", {
        "name": "مدیر اصلی",
        "description": "مالک اصلی سامانه با اختیار کامل؛ این نقش قابل حذف یا واگذاری عادی نیست.",
        "permissions": OWNER_PERMISSIONS,
    }),
    ("manager", {
        "name": "مدیر مجموعه",
        "description": "مدیریت عملیات مجموعه با محدودیت‌های امنیتی مدیر اصلی.",
        "permissions": MANAGER_PERMISSIONS,
    }),
    ("accountant", {
        "name": "حسابدار",
        "description": "دسترسی به امور مالی، خرید، گزارش‌ها و گردش حساب‌ها.",
        "permissions": (
            "dashboard.view", "business_profile.view", "parties.view", "parties.create", "parties.edit", "products.view",
            "warehouses.view", "inventory.view", "purchases.view", "purchases.create",
            "purchases.edit", "purchases.post", "purchases.return", "sales.view",
            "cashbank.view", "cashbank.create", "cashbank.edit", "cashbank.post",
            "accounting.view", "accounting.create", "accounting.post", "vat.view",
            "reports.view", "reports.export", "reports.print", "audit.view",
        ),
    }),
    ("sales", {
        "name": "مسئول فروش",
        "description": "ثبت و پیگیری فروش و مشتریان.",
        "permissions": (
            "dashboard.view", "parties.view", "parties.create", "parties.edit",
            "products.view", "warehouses.view", "inventory.view", "sales.view",
            "sales.create", "sales.edit", "sales.post", "sales.return",
            "reports.view", "reports.print",
        ),
    }),
    ("purchasing", {
        "name": "مسئول خرید",
        "description": "ثبت و پیگیری خرید و تأمین‌کنندگان.",
        "permissions": (
            "dashboard.view", "parties.view", "parties.create", "parties.edit",
            "products.view", "warehouses.view", "inventory.view", "purchases.view",
            "purchases.create", "purchases.edit", "purchases.post", "purchases.return",
            "reports.view", "reports.print",
        ),
    }),
    ("warehouse", {
        "name": "انباردار",
        "description": "دسترسی به محموله‌ها، انبارها و گردش موجودی.",
        "permissions": (
            "dashboard.view", "products.view", "warehouses.view", "consignments.view",
            "consignments.create", "consignments.edit", "consignments.post", "consignments.return",
            "inventory.view", "inventory.adjust", "reports.view",
        ),
    }),
    ("viewer", {
        "name": "مشاهده‌گر",
        "description": "فقط مشاهده اطلاعات مجاز و بدون امکان ثبت یا تغییر.",
        "permissions": (
            "dashboard.view", "business_profile.view", "parties.view", "products.view",
            "warehouses.view", "consignments.view", "inventory.view", "purchases.view",
            "sales.view", "reports.view",
        ),
    }),
])
