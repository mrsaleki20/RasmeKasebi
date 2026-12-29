"""Current Iranian bank choices for the Persian desktop edition.

Merged or dissolved names are deliberately excluded from new account setup.
The stored bank name is a stable Persian display label.
"""
from rasme_shared_core.persian_text import normalize_persian_letters


IRANIAN_BANKS = (
    "بانک سپه",
    "بانک ملی ایران",
    "بانک کشاورزی",
    "بانک مسکن",
    "بانک صنعت و معدن",
    "بانک توسعه صادرات ایران",
    "پست بانک ایران",
    "بانک توسعه تعاون",
    "بانک صادرات ایران",
    "بانک رفاه کارگران",
    "بانک تجارت",
    "بانک ملت",
    "بانک سینا",
    "بانک کارآفرین",
    "بانک سامان",
    "بانک اقتصاد نوین",
    "بانک پارسیان",
    "بانک پاسارگاد",
    "بانک سرمایه",
    "بانک شهر",
    "بانک دی",
    "بانک گردشگری",
    "بانک ایران زمین",
    "بانک خاورمیانه",
    "بانک قرض‌الحسنه مهر ایران",
    "بانک قرض‌الحسنه رسالت",
    "رد بانک",
    "بلو بانک",
)


def search_iranian_banks(query):
    q = normalize_persian_letters(query).strip()
    if not q:
        return list(IRANIAN_BANKS)
    return [name for name in IRANIAN_BANKS if q in normalize_persian_letters(name)]


def validate_bank_name(name, administrator_added=()):
    value = str(name or "").strip()
    allowed = set(IRANIAN_BANKS) | set(str(x).strip() for x in administrator_added)
    if value not in allowed:
        raise ValueError("فقط بانک‌های فعال ایرانیِ موجود در فهرست قابل انتخاب هستند.")
    return value
