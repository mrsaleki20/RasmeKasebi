"""Offline semantic bank-statement classification and reconciliation suggestions.

This module is deliberately read-only with respect to accounting records. It
scores possible relations and stores only user-approved bank wording rules in
an atomic JSON file beside the application's attachment directory.
"""
from __future__ import absolute_import

import datetime
import difflib
import hashlib
import itertools
import json
import os
import re
import tempfile

from rasme_shared_core.persian_text import to_standard_digits, normalize_persian_display


BANK_OPERATION_TITLES = {
    "unknown": "نوع عملیات نامشخص",
    "cheque_collection": "وصول چک بانکی",
    "cheque_pass": "پاس چک پرداختی",
    "cheque_return": "برگشت چک",
    "bridge_transfer": "انتقال پل",
    "paya_transfer": "انتقال پایا",
    "satna_transfer": "انتقال ساتنا",
    "card_to_card": "انتقال کارت‌به‌کارت",
    "cash_deposit": "واریز نقدی",
    "cash_withdrawal": "برداشت نقدی",
    "bank_interest": "واریز سود بانکی",
    "bank_fee": "کارمزد بانکی",
    "pos_settlement": "تسویه کارت‌خوان",
    "gateway_settlement": "تسویه درگاه پرداخت",
    "bank_reversal": "برگشت یا اصلاح تراکنش",
    "bill_payment": "پرداخت قبض و خدمات",
    "internal_transfer": "انتقال بین حساب‌ها",
    "bank_transfer": "انتقال بانکی",
    "salary_deposit": "واریز حقوق و دستمزد",
    "government_deposit": "واریزهای دولتی و حمایتی",
    "loan_payment": "پرداخت اقساط تسهیلات",
    "direct_debit": "برداشت مستقیم",
    "account_restriction": "مسدودی یا رفع مسدودی وجه",
    "card_purchase": "خرید یا پرداخت کارتی",
    "term_deposit_operation": "عملیات سپرده مدت‌دار",
    "bank_cheque_special": "چک رمزدار و تضمینی",
    "government_payment": "پرداخت دولتی و مالیاتی",
    "wallet_transfer": "انتقال کیف پول",
    "currency_exchange": "عملیات خرید و فروش ارز",
    "international_transfer": "حواله بین‌المللی",
    "cheque_service": "خدمات بانکی چک",
    "insurance_payment": "پرداخت بیمه‌ای",
    "bank_internal_adjustment": "اصلاحات داخلی حساب بانکی",
    "declined_transaction": "تراکنش ناموفق یا لغوشده",
    "pos_service": "خدمات پایانه فروش و پذیرنده",
    "other_deposit": "سایر واریزها",
    "other_withdrawal": "سایر برداشت‌ها",
}

# Phrases are ordered by specificity at runtime. The user-requested aliases
# (including the non-literal bank wording) are explicit and permanent defaults.
_DEFAULT_ALIASES = {
    "cheque_return": (
        "چک برگشتی", "برگشت چک", "عودت چک", "عودت لاشه چک", "عدم وصول چک",
        "برگشت چک واگذاری", "چک عودتی", "برگشت چک دریافتی", "عدم کارسازی چک",
        "برگشت چک صیادی", "چک وصول نشده", "چک واگذار شده برگشتی",
    ),
    "bank_reversal": (
        "برگشت انتقال", "برگشت پایا", "برگشت ساتنا", "برگشت پل", "برگشت وجه",
        "عودت وجه", "برگشت حواله", "برگشت کارت به کارت", "برگشت کارت‌به‌کارت",
        "اصلاحیه تراکنش", "اصلاح تراکنش", "ابطال انتقال", "تراکنش برگشتی",
        "برگشت تراکنش", "مستردی وجه", "استرداد وجه", "استرداد تراکنش",
        "برگشت حواله بانکی", "برگشت حواله الکترونیکی", "برگشت انتقال وجه",
        "برگشت وجه پایانه فروش", "اصلاح سند بانکی", "اصلاح گردش حساب",
        "برگشت تراکنش شتابی", "برگشت تراکنش کارتخوان",
    ),
    "bank_interest": (
        "سود سپرده", "سود حساب", "واریز سود", "واریز سود بانکی", "سود بانکی",
        "سود علی الحساب", "سود علی‌الحساب", "سودعلی الحساب", "سودعلی‌الحساب",
        "مدیریت سود سپرده", "بهره سپرده", "بهره حساب", "سود روزشمار",
        "سود ماهانه سپرده", "سود سپرده کوتاه مدت",
        "سود سپرده بلند مدت", "سودعلی الحساب", "سودعلی‌الحساب", "علی الحساب سود",
        "علی‌الحساب سود", "واریز بهره حساب", "واریز سود سپرده", "پرداخت سود سپرده",
        "سود سپرده سرمایه گذاری", "سود سپرده سرمایه‌گذاری", "سود روزشمار حساب",
        "interest credit", "deposit interest", "account interest",
    ),
    "bank_fee": (
        "کارمزد انتقال", "کارمزد پایا", "کارمزد ساتنا", "کارمزد پل", "کارمزد بانکی",
        "هزینه خدمات بانکی", "کارمزد خدمات", "هزینه پیامک بانکی", "آبونمان خدمات بانکی",
        "هزینه صدور چک", "کارمزد صدور چک", "کارمزد برداشت", "کارمزد واریز",
        "هزینه خدمات", "هزینه ارسال پیامک", "کارمزد انتقال وجه کارت به کارت",
        "هزینه بانکی", "ثبت هزینه بانکی", "هزینه بانکی انتقال",
        "کارمزد ساتنا", "کارمزد پایا", "کارمزد پل", "کارمزد انتقال آنی",
        "کارمزد انتقال فوری", "هزینه انتقال وجه", "هزینه نگهداری حساب",
        "هزینه مدیریت حساب", "هزینه دفترچه حساب", "بهای خدمات بانکی",
        "هزینه خدمات بانکداری الکترونیک", "کارمزد خدمات الکترونیکی",
        "هزینه صدور گواهی بانکی", "هزینه صدور دسته چک", "کارمزد",
    ),
    "pos_settlement": (
        "تسویه شاپرک", "واریز شاپرک", "تسویه پذیرنده", "واریز پذیرنده",
        "تسویه پایانه فروش", "واریز پایانه فروش", "تسویه کارتخوان", "تسویه کارت خوان",
        "حساب تسویه پذیرنده", "تسویه ابزار پذیرش", "تسویه pos", "واریز pos",
        "psp settlement", "shaparak settlement", "merchant settlement", "pos settlement",
        "پذیرنده شاپرک", "واریز از شاپرک", "تسویه پایانه های فروش",
        "واریز کارتخوان", "واریز کارت خوان", "تسویه پوز", "واریز پوز",
        "تسویه شاپرکی", "واریز شاپرکی", "تسویه دستگاه پوز", "تسویه دستگاه کارتخوان",
        "تسویه دستگاه کارت خوان", "واریز از دستگاه کارتخوان", "واریز از دستگاه پوز",
        "تسویه پایانه فروشگاهی پذیرنده", "واریز شاپرک به حساب پذیرنده",
        "پرداخت الکترونیک پاسارگاد", "تسویه پرداخت نوین", "تسویه تجارت الکترونیک پارسیان",
        "خالص واریزی پذیرنده", "تسویه تراکنش های فروشگاهی", "تجمیع تراکنش کارتخوان",
        "تجمیع تراکنش های کارتخوان", "پایانه فروشگاهی", "تسویه شتابی پذیرنده",
        "تسویه پرداخت الکترونیک سامان", "تسویه به پرداخت ملت", "تسویه سداد",
        "تسویه آسان پرداخت", "تسویه ایران کیش", "تسویه فن آوا کارت",
        "واریز شرکت پرداخت الکترونیک", "واریز شرکت ارائه دهنده خدمات پرداخت",
        "تسویه شرکت پرداخت", "واریز پایانه فروشگاهی", "تسویه فروشگاه اینترنتی",
        "واریز به پرداخت ملت", "واریز پرداخت الکترونیک سامان", "واریز سداد",
        "واریز آسان پرداخت", "واریز ایران کیش", "واریز فن آوا کارت",
    ),
    "gateway_settlement": (
        "تسویه درگاه پرداخت", "واریز درگاه پرداخت", "تسویه درگاه اینترنتی",
        "واریز درگاه اینترنتی", "تسویه پرداخت الکترونیک", "تسویه پرداخت یار",
        "درگاه پرداخت اینترنتی", "ipg settlement", "gateway settlement", "پرداخت یار",
        "واریز پرداخت یار", "تسویه درگاه", "درگاه پرداخت اینترنتی",
        "تسویه پرداخت اینترنتی", "تسویه وب سرویس پرداخت", "واریز وب سرویس پرداخت",
        "تسویه تراکنش اینترنتی", "تسویه پذیرنده اینترنتی", "واریز از درگاه آنلاین",
    ),
    "cheque_collection": (
        "وصول چک واگذاری", "وصول چک بانکی", "واریز چک واگذاری", "واریز چک",
        "چک واگذاری", "وصول چک", "چک وصولی", "واریز چک دریافتی",
        "عملیات چکاوک", "سامانه چکاوک", "چکاوک", "کارسازی چک", "اعلام وصول چک",
        "چک الکترونیکی وصولی", "وصول چک واگذار شده", "تسویه چک دریافتی",
        "واریز چک صیادی", "چک خوابانده شده", "چک واگذار شده", "تسویه چک",
        "چک رمزدار وصولی", "وصول چک بین بانکی", "واریز بابت چک",
        "واریز چک دریافتی", "چک وصول شده", "چک واگذاری به بانک",
        "تسویه واگذاری چک", "پایاپای چک", "وصول چک واگذاری سامانه چکاوک",
        "چک دریافتی وصول شد", "اعلام وصول چک واگذاری",
    ),
    "cheque_pass": (
        "پاس شدن چک پرداختی", "پاس چک پرداختی", "پاس شدن چک", "پاس چک",
        "وصول چک پرداختی", "پرداخت چک", "برداشت بابت چک", "چک پرداختی",
        "برداشت چک", "چک صادره", "چک پرداختی وصول شد", "برداشت بابت چک صادره",
    ),
    "bridge_transfer": (
        "انتقال آنی", "واریز آنی", "انتقال لحظه ای", "انتقال لحظه‌ای", "پرداخت لحظه ای",
        "پرداخت لحظه‌ای", "انتقال پل", "پل آنی", "سامانه پل", "واریز پل", "برداشت پل",
        "انتقال وجه پل", "انتقال سریع پل", "سامانه انتقال لحظه ای پل",
        "انتقال از طریق پل", "واریز از طریق پل", "سامانه پرداخت لحظه ای",
        "انتقال بین بانکی آنی", "حواله آنی بین بانکی", "انتقال فوری بین بانکی",
        "انتقال سامانه پل", "تراکنش پل", "پرداخت پل", "حواله پل", "واریز از پل",
        "واریز انتقال آنی", "انتقال وجه پل آنی", "سامانه پل انتقال آنی",
        "انتقال آنی بین حساب بانکی", "حواله فوری پل",
    ),
    "paya_transfer": (
        "انتقال پایا", "واریز پایا", "برداشت پایا", "سامانه پایا", "حواله پایا",
        "پایا بین بانکی", "حواله پایا بین بانکی", "واریز گروهی پایا", "سامانه تبادل اطلاعات پرداخت بانکی",
        "paya", "ach transfer", "ach credit", "ach debit", "پایا",
        "واریز از طریق پایا", "واریز سامانه پایا", "انتقال وجه پایا",
        "حواله پایا انفرادی", "پرداخت پایا", "تراکنش پایا", "دستور پرداخت پایا",
    ),
    "satna_transfer": (
        "انتقال ساتنا", "واریز ساتنا", "برداشت ساتنا", "سامانه ساتنا", "حواله ساتنا",
        "ساتنا بین بانکی", "حواله ساتنا بین بانکی", "دستور پرداخت ساتنا",
        "satna", "rtgs transfer", "real time gross settlement", "ساتنا",
        "واریز از طریق ساتنا", "واریز سامانه ساتنا", "انتقال وجه ساتنا",
        "حواله ساتنا انفرادی", "پرداخت ساتنا", "تراکنش ساتنا", "دستور پرداخت بین بانکی ساتنا",
    ),
    "card_to_card": (
        "انتقال کارت به کارت", "انتقال کارت‌به‌کارت", "کارت به کارت", "کارت‌به‌کارت",
        "واریز کارت به کارت", "برداشت کارت به کارت", "انتقال از کارت",
        "card to card", "card2card", "کارت به کارت بین بانکی",
    ),
    # These four aliases are intentionally normalized to the exact user-chosen
    # business label, even where individual banks may consider them account transfers.
    "cash_deposit": (
        "سپرده به سپرده", "حساب به حساب", "حساب به کارت", "حساب به شبا",
        "واریز نقدی", "وجه نقد واریزی", "واریز از طریق شعبه", "واریز شعبه",
        "واریز نقدی شعبه", "فیش واریزی", "واریز وجه نقد", "سپرده به حساب",
        "سپرده به کارت", "سپرده به شبا", "حساب به سپرده", "واریز از حساب به حساب",
        "واریز از حساب به کارت", "واریز از حساب به شبا", "انتقال سپرده به سپرده",
        "branch cash deposit", "cash deposit", "نقدی به حساب", "واریز وجه به حساب",
        "واریز نقدی به سپرده", "فیش نقدی", "واریز به حساب از طریق شعبه",
        "سپرده گذاری نقدی", "سپرده‌گذاری نقدی", "واریز به سپرده از شعبه",
        "فیش نقدی واریز", "فیش بانکی واریز", "سپرده نقدی",
    ),
    "cash_withdrawal": (
        "برداشت نقدی", "برداشت وجه نقد", "برداشت از شعبه", "برداشت شعبه",
        "دریافت وجه نقد", "برداشت خودپرداز", "خودپرداز", "atm withdrawal",
        "برداشت از کارت", "برداشت وجه",
    ),
    "bill_payment": (
        "پرداخت قبض", "پرداخت قبوض", "قبض خدماتی", "پرداخت برق", "پرداخت آب",
        "پرداخت گاز", "پرداخت تلفن", "پرداخت خلافی", "خدمات الکترونیک دولت",
    ),
    "internal_transfer": (
        "انتقال بین حساب های خود", "انتقال داخلی", "انتقال وجه داخلی",
        "جابجایی بین حساب ها",
        "انتقال بین حساب های متعلق به مشتری", "انتقال بین سپرده های خود",
        "انتقال داخلی سپرده", "انتقال بین سپرده های مشتری", "جابجایی وجه بین حسابها",
        "جابجایی وجه بین حساب ها", "انتقال بین حساب های خود مشتری",
    ),
    "bank_transfer": (
        "انتقال وجه", "حواله بانکی", "انتقال بانکی", "واریز بین بانکی",
        "انتقال بین بانکی", "واریز به حساب", "حواله داخلی", "انتقال درون بانکی",
        "انتقال درون بانکی", "انتقال بین حساب", "واریز به سپرده", "واریز به شبا",
        "واریز شناسه دار", "واریز شناسه‌دار", "انتقال شناسه دار", "انتقال شناسه‌دار",
        "دستور پرداخت انفرادی", "دستور پرداخت گروهی", "حواله گروهی", "حواله دسته ای",
        "حواله دسته‌ای", "حواله الکترونیکی", "انتقال الکترونیکی وجه", "انتقال وجه شتابی",
        "تراکنش شتابی", "شتاب", "سحاب", "انتقال مستمر سپرده", "انتقال مستمر",
        "انتقال سپرده", "انتقال از حساب", "انتقال به حساب", "حواله از حساب",
        "واریز از حساب", "انتقال وجه از موبایل بانک", "انتقال وجه از اینترنت بانک",
        "انتقال از همراه بانک", "انتقال از موبایل بانک", "انتقال اینترنتی",
        "انتقال وجه اینترنتی", "انتقال وجوه", "حواله الکترونیکی بانکی",
        "انتقال وجه از طریق مدرن", "انتقال وجه موبایلت", "انتقال وجه موبايلت",
        "انتقال موبایلت", "انتقال از خودپرداز", "انتقال از طریق خودپرداز",
        "انتقال موبایلی", "حواله همراه بانک", "انتقال وجه همراه بانک",
        "همراه بانک انتقال وجه",
    ),
    "salary_deposit": (
        "واریز حقوق", "حقوق و دستمزد", "واریز دستمزد", "پرداخت حقوق", "حقوق کارکنان",
        "حقوق پرسنل", "واریز کارانه", "واریز مزایا", "پرداخت مستمری", "واریز مستمری",
    ),
    "government_deposit": (
        "واریز یارانه", "یارانه نقدی", "یارانه معیشتی", "کمک معیشتی", "واریز سهام عدالت",
        "سود سهام عدالت", "واریز حمایتی", "کمک دولتی", "واریز یارانه خانوار",
        "واریز کمک معیشتی", "واریز طرح حمایتی", "واریز سازمان هدفمندی",
        "واریز سازمان هدفمندسازی یارانه ها", "واریز از خزانه", "government payment",
    ),
    "loan_payment": (
        "قسط تسهیلات", "قسط وام", "پرداخت قسط", "برداشت قسط", "بازپرداخت تسهیلات",
        "بازپرداخت وام", "اقساط وام", "اقساط تسهیلات", "برداشت بابت تسهیلات",
    ),
    "direct_debit": (
        "برداشت مستقیم", "دستور برداشت", "برداشت خودکار", "برداشت دوره ای",
        "برداشت دوره‌ای", "برداشت بابت مجوز", "پرداخت خودکار", "برداشت با مجوز",
    ),
    "account_restriction": (
        "مسدودی وجه", "مسدود شدن وجه", "مسدودسازی وجه", "رفع مسدودی", "رفع انسداد",
        "آزادسازی وجه", "رفع مسدودی سپرده", "مبلغ مسدود شده", "وجه مسدود شده",
    ),
    "card_purchase": (
        "خرید اینترنتی", "خرید با کارت", "خرید کارتی", "خرید از پایانه فروش",
        "برداشت بابت خرید", "تراکنش خرید", "پرداخت کارتی", "خرید از درگاه",
        "خرید از پایانه", "خرید فروشگاهی", "خرید کالا و خدمات",
    ),
}

# Categories that can describe the same broad bank-transfer family. A strict
# contradiction (e.g. bank interest vs. a payment voucher) is never suggested.
_COMPATIBLE_FAMILIES = {
    "transfer": {"bridge_transfer", "paya_transfer", "satna_transfer", "card_to_card",
                  "cash_deposit", "cash_withdrawal", "bank_transfer", "internal_transfer"},
    "cheque": {"cheque_collection", "cheque_pass", "cheque_return"},
    "settlement": {"pos_settlement", "gateway_settlement"},
}

_STOP_WORDS = set((
    "به", "از", "در", "برای", "بابت", "شماره", "حساب", "بانک", "بانکی", "مبلغ",
    "تراکنش", "عملیات", "واریز", "برداشت", "وجه", "انتقال", "شرح", "تاریخ", "با",
    "شده", "شد", "گردش", "حواله", "رسید", "شبا", "ریال", "تومان", "و", "یا",
    "پایا", "ساتنا", "پل", "شتاب", "شاپرک", "پوز", "کارتخوان", "کارت", "درگاه",
))

# Hard limit for combinatorial group search. Above this, require manual review
# instead of silently ignoring rows and claiming a unique combination.
_MAX_GROUP_CANDIDATES = 12


def _normalize(value):
    value = normalize_persian_display(to_standard_digits(str(value or ""))).casefold()
    value = value.replace("ي", "ی").replace("ك", "ک").replace("ۀ", "ه")
    value = value.replace("ـ", "")
    value = re.sub(r"[\u064b-\u065f\u0670]", "", value)
    value = value.replace("\u200c", " ")
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    value = re.sub(r"\s+", " ", value).strip()
    return value


# The full reviewed catalogue is bundled in Python source, not loaded from a
# temporary or user-editable document. It is active for every bank/account.
from rasme_kasebi_persian.core.bank_reconciliation_default_patterns import (
    DEFAULT_PATTERN_GROUPS, DEFAULT_AMBIGUOUS_PHRASES, DEFAULT_IDENTIFIER_GROUPS,
)


def _merge_default_catalog_aliases():
    """Merge catalog phrases without overriding existing user-approved mappings."""
    assigned = {}
    for code, phrases in _DEFAULT_ALIASES.items():
        for phrase in phrases:
            key = _normalize(phrase)
            if key and key not in assigned:
                assigned[key] = code
    for group in DEFAULT_PATTERN_GROUPS:
        code = str(group.get("operation_code") or "unknown")
        if code == "unknown" or code not in BANK_OPERATION_TITLES:
            continue
        merged = list(_DEFAULT_ALIASES.get(code, ()))
        for phrase in group.get("phrases", ()):
            value = str(phrase or "").strip()
            key = _normalize(value)
            # Very short/general labels belong to the ambiguous list, not a
            # high-confidence classifier. Existing explicit mappings stay first.
            if not key or len(key.replace(" ", "")) < 4:
                continue
            if key in assigned:
                continue
            merged.append(value)
            assigned[key] = code
        _DEFAULT_ALIASES[code] = tuple(merged)


_merge_default_catalog_aliases()

# Cross-category phrases are shown to the user but deliberately remain
# ambiguous unless a longer, more specific phrase appears in the narration.
_DEFAULT_AMBIGUOUS_EXTRA = ("پرداخت اینترنتی",)
_DEFAULT_ALIAS_OVERRIDES = {
    "حق بیمه": "insurance_payment",
    "پرداخت حق بیمه": "insurance_payment",
    "تراکنش ناموفق": "declined_transaction",
    "انتقال بین سپرده ها": "cash_deposit",
    "آزادسازی سپرده": "account_restriction",
}

for _ambiguous_phrase in _DEFAULT_AMBIGUOUS_EXTRA:
    _ambiguous_key = _normalize(_ambiguous_phrase)
    for _alias_code, _alias_phrases in list(_DEFAULT_ALIASES.items()):
        _DEFAULT_ALIASES[_alias_code] = tuple(
            phrase for phrase in _alias_phrases if _normalize(phrase) != _ambiguous_key
        )
for _override_phrase, _override_code in _DEFAULT_ALIAS_OVERRIDES.items():
    _override_key = _normalize(_override_phrase)
    for _alias_code, _alias_phrases in list(_DEFAULT_ALIASES.items()):
        _DEFAULT_ALIASES[_alias_code] = tuple(
            phrase for phrase in _alias_phrases if _normalize(phrase) != _override_key
        )
    _DEFAULT_ALIASES[_override_code] = tuple(list(_DEFAULT_ALIASES.get(_override_code, ())) + [_override_phrase])


def get_default_bank_reconciliation_rules(include_identifiers=True):
    """Return the read-only, built-in phrase catalogue for the management UI."""
    result = []
    seen = set()
    normalized_alias_map = {}
    for alias_code, alias_phrases in _DEFAULT_ALIASES.items():
        for alias_phrase in alias_phrases:
            normalized_alias_map.setdefault(_normalize(alias_phrase), alias_code)
    extra_ambiguous = set(_normalize(value) for value in _DEFAULT_AMBIGUOUS_EXTRA)
    for group in DEFAULT_PATTERN_GROUPS:
        group_code = str(group.get("operation_code") or "unknown")
        for index, phrase in enumerate(group.get("phrases", ())):
            normalized_phrase = _normalize(phrase)
            key = (normalized_phrase, str(phrase))
            if not normalized_phrase or key in seen:
                continue
            seen.add(key)
            is_ambiguous = normalized_phrase in extra_ambiguous
            code = "unknown" if is_ambiguous else normalized_alias_map.get(normalized_phrase, group_code)
            title = BANK_OPERATION_TITLES.get(code, BANK_OPERATION_TITLES["unknown"])
            result.append({
                "id": "default-op-{}-{}".format(group.get("number"), index),
                "group_title": str(group.get("group_title") or "الگوی بانکی"),
                "phrase": str(phrase), "operation_code": code,
                "operation_title": title, "is_default": True,
                "ambiguous": is_ambiguous,
                "scope_title": "پیش‌فرض مشترک همه بانک‌ها و حساب‌ها",
            })
    for index, phrase in enumerate(DEFAULT_AMBIGUOUS_PHRASES + _DEFAULT_AMBIGUOUS_EXTRA):
        result.append({
            "id": "default-ambiguous-{}".format(index),
            "group_title": "عبارت عمومی و مبهم — نیازمند بررسی",
            "phrase": str(phrase), "operation_code": "unknown",
            "operation_title": BANK_OPERATION_TITLES["unknown"],
            "is_default": True, "ambiguous": True,
            "scope_title": "عمداً بدون تشخیص قطعی",
        })
    if include_identifiers:
        for group in DEFAULT_IDENTIFIER_GROUPS:
            for index, phrase in enumerate(group.get("phrases", ())):
                result.append({
                    "id": "default-id-{}-{}".format(group.get("number"), index),
                    "group_title": str(group.get("group_title") or "شناسه قابل استخراج"),
                    "phrase": str(phrase), "operation_code": "identifier",
                    "operation_title": "کلیدواژه استخراج شناسه",
                    "is_default": True, "identifier_pattern": True,
                    "scope_title": "برای استخراج شماره و شناسه؛ نه تعیین نوع عملیات",
                })
    return result


def _family(code):
    for name, members in _COMPATIBLE_FAMILIES.items():
        if code in members:
            return name
    return code or "unknown"


def _bank_narration(row):
    row = dict(row or {})
    pieces = []
    for key in ("bank_operation", "operation_text", "transaction_type_text", "description", "narration"):
        value = str(row.get(key) or "").strip()
        if value and value not in pieces:
            pieces.append(value)
    return " / ".join(pieces)


def _is_specific_operation(result):
    result = dict(result or {})
    return str(result.get("code") or "unknown") not in (
        "unknown", "other_deposit", "other_withdrawal", "identifier")


def _fuzzy_phrase_similarity(text, phrase):
    """Return a conservative similarity for a phrase inside a longer narration.

    Only relatively long, distinctive patterns are eligible. This prevents a
    short generic word such as «واریز» or «چک» from being guessed from unrelated
    narration. Token windows also tolerate bank-added identifiers and minor
    spelling/spacing variations.
    """
    normalized_text = _normalize(text)
    normalized_phrase = _normalize(phrase)
    compact_phrase = normalized_phrase.replace(" ", "")
    if len(compact_phrase) < 7 or not normalized_text:
        return 0.0
    text_tokens = normalized_text.split()
    phrase_tokens = normalized_phrase.split()
    if not phrase_tokens:
        return 0.0
    if len(phrase_tokens) == 1 and len(compact_phrase) < 9:
        return 0.0

    token_counts = sorted(set((max(1, len(phrase_tokens) - 1),
                               len(phrase_tokens), len(phrase_tokens) + 1)))
    best = 0.0
    for count in token_counts:
        if count > len(text_tokens):
            continue
        for start in range(0, len(text_tokens) - count + 1):
            window = " ".join(text_tokens[start:start + count])
            compact_window = window.replace(" ", "")
            # Avoid comparing an alias against a much longer/free-text fragment.
            if abs(len(compact_window) - len(compact_phrase)) > max(4, int(len(compact_phrase) * 0.28)):
                continue
            ratio = difflib.SequenceMatcher(None, normalized_phrase, window).ratio()
            compact_ratio = difflib.SequenceMatcher(None, compact_phrase, compact_window).ratio()
            best = max(best, ratio, compact_ratio)
            if best >= 0.999:
                return 1.0
    return best


def _best_fuzzy_bank_pattern(description, custom_rules=None):
    candidates = []
    for rule in custom_rules or ():
        code = str(rule.get("operation_code") or "")
        phrase = str(rule.get("phrase") or "").strip()
        if phrase and code in BANK_OPERATION_TITLES and code != "unknown":
            candidates.append((code, phrase, "قاعدهٔ اختصاصی تأییدشده"))
    for code, phrases in _DEFAULT_ALIASES.items():
        for phrase in phrases:
            candidates.append((code, str(phrase), "فرهنگ واژگان بانکی"))

    best_by_code = {}
    for code, phrase, source in candidates:
        similarity = _fuzzy_phrase_similarity(description, phrase)
        minimum = 0.91 if len(_normalize(phrase).replace(" ", "")) < 12 else 0.87
        if similarity < minimum:
            continue
        previous = best_by_code.get(code)
        if previous is None or similarity > previous["similarity"]:
            best_by_code[code] = {
                "code": code, "phrase": phrase, "source": source,
                "similarity": similarity,
            }
    ranked = sorted(best_by_code.values(), key=lambda item: item["similarity"], reverse=True)
    if not ranked:
        return None
    if len(ranked) > 1 and ranked[0]["similarity"] - ranked[1]["similarity"] < 0.035:
        return {"ambiguous": True, "candidates": ranked[:4]}
    return ranked[0]


def _classify_bank_row(row, direction="", custom_rules=None):
    row = dict(row or {})
    narration = _bank_narration(row)
    operation_text = str(row.get("bank_operation") or row.get("operation_text") or "").strip()
    description_text = str(row.get("description") or row.get("narration") or "").strip()

    # Classify both columns independently. A real semantic conflict is safer to
    # surface for review than to silently let one column override the other.
    operation_result = classify_bank_operation(operation_text, direction, custom_rules, allow_fuzzy=True) if operation_text else None
    description_result = classify_bank_operation(description_text, direction, custom_rules, allow_fuzzy=True) if description_text else None
    operation_specific = _is_specific_operation(operation_result)
    description_specific = _is_specific_operation(description_result)
    if (operation_specific and description_specific and
            operation_result.get("code") != description_result.get("code")):
        operation_code = str(operation_result.get("code") or "")
        description_code = str(description_result.get("code") or "")
        transfer_codes = _COMPATIBLE_FAMILIES.get("transfer", set())
        # «انتقال بانکی» is a broad label. When the other column supplies a
        # more specific rail/type (internal transfer, Paya, Satna, Bridge, etc.)
        # preserve the specific type rather than treating the two as conflict.
        generic_transfer_codes = {"bank_transfer", "cash_deposit"}
        if operation_code in generic_transfer_codes and description_code in transfer_codes - generic_transfer_codes:
            return description_result
        if description_code in generic_transfer_codes and operation_code in transfer_codes - generic_transfer_codes:
            return operation_result
        candidates = [operation_result, description_result]
        phrase_text = " / ".join(str(item.get("matched_phrase") or "").strip()
                                 for item in candidates if item.get("matched_phrase"))
        return {
            "code": "unknown", "title": BANK_OPERATION_TITLES["unknown"],
            "matched_phrase": phrase_text, "confidence": 0,
            "source": "تعارض بین ستون عملیات و شرح بانک",
            "candidate_operations": [
                {"code": item.get("code"), "title": item.get("title"),
                 "matched_phrase": item.get("matched_phrase"), "source": item.get("source")}
                for item in candidates
            ],
        }

    if operation_specific and description_specific:
        operation_rank = (len(_normalize(operation_result.get("matched_phrase") or "")),
                          int(operation_result.get("confidence") or 0))
        description_rank = (len(_normalize(description_result.get("matched_phrase") or "")),
                            int(description_result.get("confidence") or 0))
        return description_result if description_rank > operation_rank else operation_result
    if operation_specific:
        return operation_result
    if description_specific:
        return description_result

    # Combined scan also supports banks that put the operation words in only
    # one loosely-labelled column, or split it between «عملیات» and «شرح».
    combined_result = classify_bank_operation(narration, direction, custom_rules, allow_fuzzy=True)
    if _is_specific_operation(combined_result):
        return combined_result

    fuzzy_result = _best_fuzzy_bank_pattern(narration, custom_rules)
    if fuzzy_result and fuzzy_result.get("ambiguous"):
        options = fuzzy_result.get("candidates") or []
        return {
            "code": "unknown", "title": BANK_OPERATION_TITLES["unknown"],
            "matched_phrase": " / ".join(str(item.get("phrase") or "") for item in options),
            "confidence": 0, "source": "چند الگوی نزدیک؛ نیازمند بررسی",
            "candidate_operations": [
                {"code": item.get("code"), "title": BANK_OPERATION_TITLES.get(item.get("code"), "نوع نامشخص"),
                 "matched_phrase": item.get("phrase"),
                 "similarity": round(float(item.get("similarity") or 0) * 100)}
                for item in options
            ],
        }
    if fuzzy_result:
        code = fuzzy_result["code"]
        return {
            "code": code, "title": BANK_OPERATION_TITLES[code],
            "matched_phrase": fuzzy_result["phrase"],
            "confidence": int(round(float(fuzzy_result["similarity"]) * 100)),
            "source": "الگوی نزدیک از {} — تطبیق نوشتاری تقریبی".format(fuzzy_result["source"]),
            "similarity": round(float(fuzzy_result["similarity"]), 4),
        }
    return combined_result


def classify_bank_operation(description, direction="", custom_rules=None, allow_fuzzy=False):
    """Classify a Persian/English bank narration and preserve its detected phrase.

    Exact catalogue/custom matches are checked first. If none exists, only a
    distinctive, high-similarity phrase may be recognized approximately.
    """
    normalized = _normalize(description)
    if not normalized:
        return {"code": "unknown", "title": BANK_OPERATION_TITLES["unknown"],
                "matched_phrase": "", "confidence": 0, "source": "نامشخص"}

    rules = sorted(list(custom_rules or ()),
                   key=lambda item: len(_normalize(item.get("phrase"))), reverse=True)
    for rule in rules:
        phrase = _normalize(rule.get("phrase"))
        code = str(rule.get("operation_code") or "")
        if phrase and code in BANK_OPERATION_TITLES and phrase in normalized:
            return {"code": code, "title": BANK_OPERATION_TITLES[code],
                    "matched_phrase": str(rule.get("phrase") or ""),
                    "confidence": 100, "source": "قاعدهٔ اختصاصی تأییدشده"}

    aliases = []
    for code, phrases in _DEFAULT_ALIASES.items():
        for phrase in phrases:
            aliases.append((_normalize(phrase), phrase, code))
    aliases.sort(key=lambda item: len(item[0]), reverse=True)
    exact_result = None
    for normalized_phrase, original_phrase, code in aliases:
        if normalized_phrase and normalized_phrase in normalized:
            exact_result = {"code": code, "title": BANK_OPERATION_TITLES[code],
                            "matched_phrase": original_phrase,
                            "confidence": 96 if len(normalized_phrase) >= 9 else 90,
                            "source": "فرهنگ واژگان بانکی"}
            break

    fuzzy_result = _best_fuzzy_bank_pattern(description, custom_rules) if allow_fuzzy else None
    if exact_result:
        # Prefer a longer, high-confidence near-match from the same semantic
        # category over a short exact substring. Example: a minor typo in
        # «وصول چک واگذاری» should not reduce the detected pattern to «وصول چک».
        if (fuzzy_result and not fuzzy_result.get("ambiguous")
                and fuzzy_result.get("code") == exact_result.get("code")
                and len(_normalize(fuzzy_result.get("phrase") or "")) >
                    len(_normalize(exact_result.get("matched_phrase") or ""))):
            code = fuzzy_result["code"]
            return {"code": code, "title": BANK_OPERATION_TITLES[code],
                    "matched_phrase": fuzzy_result["phrase"],
                    "confidence": int(round(float(fuzzy_result["similarity"]) * 100)),
                    "source": "الگوی نزدیک از {} — تطبیق نوشتاری تقریبی".format(fuzzy_result["source"]),
                    "similarity": round(float(fuzzy_result["similarity"]), 4)}
        return exact_result
    if fuzzy_result and fuzzy_result.get("ambiguous"):
        options = fuzzy_result.get("candidates") or []
        return {"code": "unknown", "title": BANK_OPERATION_TITLES["unknown"],
                "matched_phrase": " / ".join(str(item.get("phrase") or "") for item in options),
                "confidence": 0, "source": "چند الگوی نزدیک؛ نیازمند بررسی",
                "candidate_operations": [
                    {"code": item.get("code"), "title": BANK_OPERATION_TITLES.get(item.get("code"), "نوع نامشخص"),
                     "matched_phrase": item.get("phrase"),
                     "similarity": round(float(item.get("similarity") or 0) * 100)}
                    for item in options
                ]}
    if fuzzy_result:
        code = fuzzy_result["code"]
        return {"code": code, "title": BANK_OPERATION_TITLES[code],
                "matched_phrase": fuzzy_result["phrase"],
                "confidence": int(round(float(fuzzy_result["similarity"]) * 100)),
                "source": "الگوی نزدیک از {} — تطبیق نوشتاری تقریبی".format(fuzzy_result["source"]),
                "similarity": round(float(fuzzy_result["similarity"]), 4)}

    if direction == "inflow":
        return {"code": "other_deposit", "title": BANK_OPERATION_TITLES["other_deposit"],
                "matched_phrase": "", "confidence": 0, "source": "جهت گردش"}
    if direction == "outflow":
        return {"code": "other_withdrawal", "title": BANK_OPERATION_TITLES["other_withdrawal"],
                "matched_phrase": "", "confidence": 0, "source": "جهت گردش"}
    return {"code": "unknown", "title": BANK_OPERATION_TITLES["unknown"],
            "matched_phrase": "", "confidence": 0, "source": "نامشخص"}



def find_statement_transactions_by_amount(bank_rows, amount_minor, operation_filter=None,
                                           custom_rules=None, tolerance_percent=0):
    """Return exact and optionally near bank rows for one normalized amount.

    Close amounts are candidates for user review only, never automatic matches.
    tolerance_percent is a relative distance from the requested amount; zero
    preserves the previous exact-only behavior.
    """
    target = int(amount_minor or 0)
    if target <= 0:
        raise ValueError("مبلغ جست‌وجو باید بزرگ‌تر از صفر باشد.")
    try:
        tolerance = float(to_standard_digits(str(tolerance_percent)).replace("٪", "").replace("%", "") or 0)
    except (TypeError, ValueError):
        raise ValueError("محدوده اختلاف مبلغ معتبر نیست.")
    if tolerance < 0 or tolerance > 100:
        raise ValueError("محدوده اختلاف باید بین صفر تا ۱۰۰ درصد باشد.")
    selected = dict(operation_filter or {"kind": "all"})
    kind = str(selected.get("kind") or "all")
    if kind not in ("all", "direction", "code"):
        raise ValueError("نوع فیلتر عملیات بانکی معتبر نیست.")
    if kind == "direction" and selected.get("direction") not in ("inflow", "outflow"):
        raise ValueError("جهت گردش انتخاب‌شده معتبر نیست.")
    if kind == "code" and str(selected.get("code") or "") not in BANK_OPERATION_TITLES:
        raise ValueError("الگوی عملیات بانکی انتخاب‌شده معتبر نیست.")

    max_difference = int(round(target * tolerance / 100.0))
    matches = []
    for original in bank_rows or ():
        row = dict(original or {})
        if row.get("amount_unit_conversion_error"):
            continue
        try:
            row_amount = abs(int(row.get("amount_minor") or 0))
        except (TypeError, ValueError):
            continue
        if row_amount <= 0:
            continue
        difference = row_amount - target
        absolute_difference = abs(difference)
        if absolute_difference > max_difference:
            continue
        direction = str(row.get("direction") or "")
        if kind == "direction" and direction != selected.get("direction"):
            continue
        narration = " ".join(str(row.get(key) or "") for key in (
            "operation_text", "bank_operation", "description"))
        operation = classify_bank_operation(narration, direction, custom_rules, allow_fuzzy=True)
        if kind == "code" and str(operation.get("code") or "unknown") != str(selected.get("code")):
            continue
        row["operation"] = operation
        row["operation_code"] = str(operation.get("code") or "unknown")
        row["operation_title"] = str(operation.get("title") or BANK_OPERATION_TITLES["unknown"])
        row["requested_amount_minor"] = target
        row["amount_difference_minor"] = difference
        row["amount_difference_percent"] = round(absolute_difference * 100.0 / target, 3)
        row["amount_match_kind"] = "exact" if absolute_difference == 0 else "near"
        matches.append(row)
    matches.sort(key=lambda item: (
        0 if item.get("amount_match_kind") == "exact" else 1,
        abs(int(item.get("amount_difference_minor") or 0)),
        str(item.get("date") or ""),
    ))
    return matches


def _number_tokens(value):
    text = _normalize(value)
    tokens = re.findall(r"(?<!\d)\d{3,}(?!\d)", text)
    # Dates and common account-tail snippets are weak identifiers; discard full
    # 8-digit date-like tokens and retain only meaningful reference candidates.
    return set(token for token in tokens if not re.match(r"^(13|14|19|20)\d{6}$", token))


def _reversal_identifier_tokens(row):
    """Return strong narration identifiers suitable for reversal linking.

    Short numeric fragments (such as Persian fiscal years) and the movement
    amount itself are not transaction identities.  Reversal linking may use a
    dedicated exact bank reference, or a long narration identifier that is not
    merely a rendering of the same amount in either rial/toman unit.
    """
    row = dict(row or {})
    try:
        amount = abs(int(row.get("amount_minor") or 0))
    except (TypeError, ValueError):
        amount = 0
    amount_values = {amount} if amount else set()
    if amount:
        # Bank descriptions sometimes print the raw amount in the other common
        # rial/toman unit than the normalized amount stored on the row.
        amount_values.add(amount * 10)
        if amount % 10 == 0:
            amount_values.add(amount // 10)
    amount_tokens = set()
    for value in amount_values:
        amount_tokens.update(_number_tokens(str(value)))
    return {
        token for token in _number_tokens(_bank_narration(row))
        if len(token) >= 6 and token not in amount_tokens
    }


def _party_names(row):
    names = []
    for key in ("party_name_snapshot", "party_name", "party", "counterparty", "counterparty_name",
                "customer_name", "supplier_name", "payee_name", "payer_name", "person_name_snapshot"):
        value = str(row.get(key) or "").strip()
        if value and value not in names:
            names.append(value)
    for key in ("party_names", "known_party_names"):
        for value in row.get(key) or ():
            value = str(value or "").strip()
            if value and value not in names:
                names.append(value)
    for line in row.get("counterpart_lines") or ():
        value = str(line.get("party_name_snapshot") or "").strip()
        if value and value not in names:
            names.append(value)
    for collection in (row.get("allocations") or (), row.get("owner_allocations") or ()):
        for item in collection:
            value = str(item.get("party_name_snapshot") or "").strip()
            if value and value not in names:
                names.append(value)
    return names


def _row_text(row):
    parts = []
    for key in ("description", "bank_operation", "operation_text", "line_description", "journal_description", "reconciliation_description",
                "reference", "reference_no", "bank_reference", "bank_reference_snapshot",
                "tracking_number", "trace_number", "cheque_number", "cheque_no", "document_no",
                "transaction_no", "source_document_no_snapshot", "method_code",
                "transaction_type", "source_type", "operation_text", "search_text",
                "customer_name", "supplier_name", "payee_name", "payer_name"):
        value = row.get(key)
        if value:
            parts.append(str(value))
    for key in ("component_types", "bank_aliases", "known_party_names"):
        parts.extend(str(value) for value in row.get(key) or () if value)
    for line in row.get("counterpart_lines") or ():
        for key in ("line_description", "party_name_snapshot"):
            if line.get(key):
                parts.append(str(line[key]))
    for group in (row.get("allocations") or (), row.get("owner_allocations") or ()):
        for item in group:
            for key in ("document_no_snapshot", "source_document_no_snapshot", "invoice_no_snapshot",
                        "party_name_snapshot"):
                if item.get(key):
                    parts.append(str(item[key]))
    return " / ".join(parts)


def classify_ledger_operation(row):
    row = dict(row or {})
    text = _row_text(row)
    components = [dict(item or {}) for item in row.get("components") or ()]
    component_types = set(str(value) for value in row.get("component_types") or ())
    for item in components:
        component_types.add(str(item.get("component_type") or ""))
    source_type = str(row.get("source_type") or "")
    source_module = str(row.get("source_module") or "")
    method = str(row.get("method_code") or "")

    # A receipt/payment may be split between bank, cash and cheque. The
    # account-statement row represents only the journal line for the selected
    # ledger account, while the parent voucher contains every tender component.
    # Scope the classification to the component linked to this exact ledger
    # account; otherwise a cheque component elsewhere in the same voucher would
    # incorrectly hide a legitimate bank-transfer component (or vice versa).
    ledger_account_id = str(row.get("ledger_account_id") or "").strip()
    if components and ledger_account_id:
        account_components = [item for item in components
                              if str(item.get("ledger_account_id") or "").strip() == ledger_account_id]
        if account_components:
            scoped_types = set(str(item.get("component_type") or "") for item in account_components)
            if len(scoped_types) > 1:
                return {"code": "unknown", "title": BANK_OPERATION_TITLES["unknown"],
                        "matched_phrase": "", "confidence": 0,
                        "source": "چند جزء مالی به یک حساب دفترکل متصل‌اند؛ نوع عملیات نیازمند بررسی است"}
            component_types = scoped_types
            if len(scoped_types) == 1:
                scoped_type = next(iter(scoped_types))
                method = scoped_type
        # When no component maps to this ledger account, keep the full voucher
        # context and fail conservatively below rather than infer a component.

    classified = classify_bank_operation(text, row.get("direction"))

    # A cheque component inside an ordinary receipt/payment only records how
    # that voucher was funded. It is NOT evidence that the cheque has already
    # been collected or passed by the bank. Only lifecycle journals are bank
    # settlement events and may match a bank «وصول/پاس» narration.
    if source_type in ("cheque_bank_collection", "cheque_cash_collection"):
        code = "cheque_collection"
    elif source_type == "cheque_issued_pass":
        code = "cheque_pass"
    elif source_type in ("cheque_return_received", "cheque_return_issued") or source_type.startswith("cheque_return_"):
        code = "cheque_return"
    elif (component_types.intersection({"cheque_received", "cheque_issued"}) or
          method in ("cheque", "cheque_received", "cheque_issued")):
        return {"code": "unknown", "title": BANK_OPERATION_TITLES["unknown"],
                "matched_phrase": "", "confidence": 0,
                "source": "ثبت اولیه چک در سند دریافت/پرداخت؛ هنوز رویداد وصول یا پاس بانکی نیست"}
    elif source_module == "cheques":
        return {"code": "unknown", "title": BANK_OPERATION_TITLES["unknown"],
                "matched_phrase": "", "confidence": 0,
                "source": "ثبت یا سابقه چک؛ نه رویداد قطعی وصول/پاس بانکی"}
    elif classified.get("code") in ("bank_fee", "bank_interest", "salary_deposit", "government_deposit",
                                     "loan_payment", "direct_debit", "account_restriction", "card_purchase",
                                     "pos_settlement", "gateway_settlement", "insurance_payment",
                                     "government_payment", "bank_internal_adjustment", "declined_transaction"):
        code = classified["code"]
    elif (component_types.intersection({"card_terminal", "pos", "pos_terminal", "card_pos"}) or
          method in ("card_terminal", "pos", "pos_terminal", "card_pos")):
        code = "pos_settlement"
    elif (component_types.intersection({"online_gateway", "payment_gateway", "internet_gateway", "ipg"}) or
          method in ("online_gateway", "payment_gateway", "internet_gateway", "ipg", "gateway")):
        code = "gateway_settlement"
    elif method == "bank_transfer" or "bank_transfer" in component_types:
        # The source voucher often records the bank channel generically. Keep
        # this generic category so a specific bank wording (Paya/Bridge/Satna)
        # can match it only when date, amount and direction are exact.
        code = "bank_transfer"
    else:
        code = classified["code"]
        if code in ("other_deposit", "other_withdrawal", "unknown"):
            code = "unknown"
    return {"code": code, "title": BANK_OPERATION_TITLES.get(code, BANK_OPERATION_TITLES["unknown"]),
            "matched_phrase": str(classified.get("matched_phrase") or ""),
            "confidence": int(classified.get("confidence") or (0 if code == "unknown" else 80)),
            "source": "اطلاعات سند نرم‌افزار" if code != "unknown" else str(classified.get("source") or "نامشخص")}


def _exact_date_key(value):
    value = str(value or "").strip()
    if not value:
        return ""
    try:
        return datetime.date.fromisoformat(value[:10]).isoformat()
    except (TypeError, ValueError):
        return ""


def _has_recognized_bank_pattern(operation):
    operation = dict(operation or {})
    code = str(operation.get("code") or "unknown")
    source = str(operation.get("source") or "")
    return (code not in ("unknown", "other_deposit", "other_withdrawal", "bank_reversal")
            and ("فرهنگ واژگان بانکی" in source or "قاعدهٔ اختصاصی تأییدشده" in source
                 or source.startswith("الگوی نزدیک از ")))


def _exact_operation_compatible(bank_operation, ledger_operation):
    """Strict operation compatibility for exact-date bank-pattern matching.

    Cheque lifecycle events and settlement types require the same operation.
    A generic «bank transfer» voucher can match a more specific transfer rail
    (Paya/Bridge/Satna/Card-to-card) because the accounting form may not store
    the rail, but two different specific rails are never interchangeable.
    """
    bank_code = str((bank_operation or {}).get("code") or "unknown")
    ledger_code = str((ledger_operation or {}).get("code") or "unknown")
    if bank_code == ledger_code and bank_code not in ("unknown", "other_deposit", "other_withdrawal"):
        return True
    transfer_codes = _COMPATIBLE_FAMILIES.get("transfer", set())
    if bank_code == "bank_transfer" and ledger_code in transfer_codes:
        return True
    if ledger_code == "bank_transfer" and bank_code in transfer_codes:
        return True
    return False


def _exact_pattern_candidates(bank, ledgers, candidates_by_anchor=None):
    """Return exact ledger candidates, using a pre-built anchor index when available.

    The optional index keeps the public helper backward-compatible while avoiding
    a full ledger scan for every bank row in normal reconciliation runs.
    """
    bank_date = _exact_date_key(bank.get("date"))
    bank_amount = int(bank.get("amount_minor") or 0)
    bank_direction = str(bank.get("direction") or "")
    if not bank_date or bank_amount <= 0 or bank_direction not in ("inflow", "outflow"):
        return []
    if candidates_by_anchor is not None:
        return list(candidates_by_anchor.get((bank_date, bank_amount, bank_direction), ()))
    candidates = []
    for index, ledger in enumerate(ledgers):
        if (int(ledger.get("amount_minor") or 0) != bank_amount or
                str(ledger.get("direction") or "") != bank_direction or
                _exact_date_key(ledger.get("date")) != bank_date):
            continue
        candidates.append(index)
    return candidates


def _date_gap(bank, ledger):
    try:
        first = datetime.date.fromisoformat(str(bank.get("date") or "")[:10])
        second = datetime.date.fromisoformat(str(ledger.get("date") or "")[:10])
        return abs((first - second).days)
    except (TypeError, ValueError):
        return 9999


def _nearby_date_indexes(index, prefix, date_value, radius):
    """Return input-ordered row indexes within a bounded calendar-day window."""
    date_key = _exact_date_key(date_value)
    if not date_key:
        return []
    try:
        center = datetime.date.fromisoformat(date_key)
    except (TypeError, ValueError):
        return []
    candidates = []
    for day_gap in range(-int(radius), int(radius) + 1):
        day_key = (center + datetime.timedelta(days=day_gap)).isoformat()
        candidates.extend(index.get(tuple(prefix) + (day_key,), ()))
    return sorted(candidates)


def _is_on_or_before(first, second):
    try:
        first_date = datetime.date.fromisoformat(str(first.get("date") or "")[:10])
        second_date = datetime.date.fromisoformat(str(second.get("date") or "")[:10])
        return first_date <= second_date
    except (TypeError, ValueError):
        return False


def _score_pair(bank, ledger):
    bank_amount = int(bank.get("amount_minor") or 0)
    ledger_amount = int(ledger.get("amount_minor") or 0)
    if bank_amount <= 0 or bank_amount != ledger_amount:
        return None

    bank_direction = str(bank.get("direction") or "")
    ledger_direction = str(ledger.get("direction") or "")
    bank_op = bank.get("operation") or classify_bank_operation(bank.get("description"), bank_direction)
    ledger_op = ledger.get("operation") or classify_ledger_operation(ledger)
    bank_code, ledger_code = bank_op.get("code", "unknown"), ledger_op.get("code", "unknown")
    is_reversal = bank_code in ("bank_reversal", "cheque_return")
    if bank_direction != ledger_direction and not is_reversal:
        return None
    if bank_direction != ledger_direction and is_reversal and bank_amount != ledger_amount:
        return None

    gap = _date_gap(bank, ledger)
    if gap > (10 if is_reversal else 7):
        return None

    score = 25  # exact amount
    reasons = ["مبلغ دقیقاً برابر"]
    if bank_direction == ledger_direction:
        score += 16
        reasons.append("جهت گردش یکسان")
    else:
        score += 5
        reasons.append("جهت معکوس سازگار با برگشت/اصلاحیه؛ نیازمند کنترل")

    if gap == 0:
        score += 12
        reasons.append("تاریخ یکسان")
    elif gap <= 1:
        score += 10
        reasons.append("اختلاف تاریخ یک روز")
    elif gap <= 3:
        score += 7
        reasons.append("اختلاف تاریخ حداکثر سه روز")
    elif gap <= 7:
        score += 4
        reasons.append("اختلاف تاریخ تا هفت روز")
    else:
        score += 2
        reasons.append("اختلاف تاریخ تا ده روز")

    bank_family, ledger_family = _family(bank_code), _family(ledger_code)
    strict_conflict = False
    if bank_code not in ("unknown", "other_deposit", "other_withdrawal") and ledger_code not in ("unknown", "other_deposit", "other_withdrawal"):
        if bank_code == ledger_code:
            score += 22
            reasons.append("نوع عملیات یکسان: {}".format(bank_op.get("title")))
        elif bank_family == ledger_family and bank_family in ("transfer", "cheque", "settlement"):
            score += 12
            reasons.append("هر دو در گروه بانکی مشابه قرار دارند")
        elif is_reversal:
            score += 8
            reasons.append("نوع عملیات با سناریوی برگشت سازگار است")
        else:
            score -= 28 if bank_code in ("bank_fee", "bank_interest", "pos_settlement",
                                         "gateway_settlement", "salary_deposit", "government_deposit",
                                         "loan_payment", "direct_debit", "account_restriction", "card_purchase") else 10
            strict_conflict = True
            reasons.append("نوع عملیات بانک با ماهیت سند نرم‌افزار متفاوت است؛ پیشنهاد خودکار مجاز نیست")
    elif bank_code != "unknown" and ledger_code == "unknown":
        score += 3
        reasons.append("نوع عملیات بانک شناسایی شد؛ نوع سند نرم‌افزار نامشخص است")

    bank_ref = _normalize(bank.get("reference") or "")
    ledger_ref = _normalize(ledger.get("reference") or ledger.get("reference_no") or "")
    if bank_ref and ledger_ref and bank_ref == ledger_ref:
        score += 14
        reasons.append("شماره پیگیری/مرجع یکسان")
    elif bank_ref and ledger_ref and (bank_ref in ledger_ref or ledger_ref in bank_ref):
        score += 10
        reasons.append("شماره پیگیری/مرجع مشابه")
    elif bank_ref and ledger_ref:
        score -= 2

    bank_ids = _number_tokens(_bank_narration(bank)) | _number_tokens(bank.get("reference"))
    ledger_ids = _number_tokens(_row_text(ledger))
    common_ids = bank_ids.intersection(ledger_ids)
    if common_ids:
        score += min(20, 10 + 3 * (len(common_ids) - 1))
        reasons.append("شناسه یا شماره مشترک: {}".format("، ".join(sorted(common_ids)[:4])))

    bank_text = _normalize(_bank_narration(bank))
    matched_parties = []
    for party in _party_names(ledger):
        name = _normalize(party)
        if len(name) >= 3 and name in bank_text:
            matched_parties.append(party)
    if matched_parties:
        score += 8
        reasons.append("نام طرف حساب در شرح بانک دیده شد")

    bank_words = set(bank_text.split()) - _STOP_WORDS
    ledger_words = set(_normalize(_row_text(ledger)).split()) - _STOP_WORDS
    overlap = bank_words.intersection(ledger_words)
    if overlap:
        score += min(6, len(overlap) * 2)
        reasons.append("واژگان مشترک شرح: {}".format("، ".join(sorted(overlap)[:3])))

    if strict_conflict:
        reasons.append("وجود تعارض نوع عملیات؛ فقط بررسی دستی با شناسهٔ معتبر ممکن است")
    score = max(0, min(100, score))
    semantic_match = (bank_code == ledger_code and bank_code not in ("unknown", "other_deposit", "other_withdrawal"))
    semantic_family_match = (bank_family == ledger_family and bank_family in ("transfer", "cheque"))
    reference_match = bool(bank_ref and ledger_ref and bank_ref == ledger_ref)
    corroborated = bool(reference_match or common_ids or semantic_match or semantic_family_match or matched_parties)
    if not corroborated:
        reasons.append("تاریخ، مبلغ و جهت به‌تنهایی برای پیشنهاد قطعی کافی نیست؛ شرح یا شناسهٔ مشترک لازم است")
    return {"score": score, "reasons": reasons, "operation": bank_op,
            "ledger_operation": ledger_op, "date_gap": gap,
            "common_identifiers": sorted(common_ids),
            "matched_parties": matched_parties,
            "reference_match": reference_match,
            "semantic_match": semantic_match or semantic_family_match,
            "strict_conflict": strict_conflict,
            "corroborated": corroborated}


def _result_with_suggestion(bank, ledger, detail, status="suggested"):
    return {
        "status": status, "bank": bank, "ledger": ledger,
        "candidate_count": 1, "match_score": int(detail["score"]),
        "match_reason": list(detail["reasons"]),
        "operation": dict(detail["operation"]),
    }


def _duplicate_signatures(bank_rows):
    groups = {}
    for index, row in enumerate(bank_rows):
        reference = _normalize(row.get("reference"))
        description = _normalize(_bank_narration(row))
        # Prefer a real bank reference; otherwise require the complete narration
        # as well as date, amount and direction to call two rows duplicates.
        signature = (str(row.get("date") or ""), int(row.get("amount_minor") or 0),
                     str(row.get("direction") or ""),
                     ("ref", reference) if reference else ("desc", description))
        if signature[-1][1]:
            groups.setdefault(signature, []).append(index)
    return [items for items in groups.values() if len(items) > 1]


def _group_matches(bank_rows, ledger_rows, used_banks, used_ledgers):
    """Return conservative group suggestions and explicit ambiguity details."""
    groups = []
    ambiguous_banks = {}
    free_banks = [i for i in range(len(bank_rows)) if i not in used_banks]
    free_ledgers = [i for i in range(len(ledger_rows)) if i not in used_ledgers]

    def mark_ambiguous(bank_indexes, candidate_count, reason):
        for bank_index in bank_indexes:
            current = ambiguous_banks.get(bank_index)
            if current is None:
                ambiguous_banks[bank_index] = {
                    "candidate_count": int(candidate_count or 0),
                    "match_reason": [str(reason)],
                }
                continue
            current["candidate_count"] = max(
                int(current.get("candidate_count") or 0), int(candidate_count or 0)
            )
            if str(reason) not in current["match_reason"]:
                current["match_reason"].append(str(reason))

    # Index eligible rows once. The previous nested loops repeatedly walked the
    # complete opposite-side statement even when direction, operation or date
    # made a row ineligible. Keep original input order via sorted index lists.
    ledgers_by_direction_operation_date = {}
    for li in free_ledgers:
        ledger = ledger_rows[li]
        ledger_op = ledger.get("operation") or classify_ledger_operation(ledger)
        date_key = _exact_date_key(ledger.get("date"))
        if not date_key:
            continue
        key = (str(ledger.get("direction") or ""),
               str(ledger_op.get("code") or "unknown"), date_key)
        ledgers_by_direction_operation_date.setdefault(key, []).append(li)

    banks_by_direction_date = {}
    for bi in free_banks:
        bank = bank_rows[bi]
        date_key = _exact_date_key(bank.get("date"))
        if not date_key:
            continue
        key = (str(bank.get("direction") or ""), date_key)
        banks_by_direction_date.setdefault(key, []).append(bi)

    def nearby_indexes(index, prefix, date_value, radius):
        date_key = _exact_date_key(date_value)
        if not date_key:
            return []
        try:
            center = datetime.date.fromisoformat(date_key)
        except (TypeError, ValueError):
            return []
        candidates = []
        for day_gap in range(-radius, radius + 1):
            day_key = (center + datetime.timedelta(days=day_gap)).isoformat()
            candidates.extend(index.get(tuple(prefix) + (day_key,), ()))
        return sorted(candidates)

    # One bank settlement against several terminal/receipt entries.
    for bi in free_banks:
        bank = bank_rows[bi]
        op = bank.get("operation") or classify_bank_operation(bank.get("description"), bank.get("direction"))
        if op.get("code") not in ("pos_settlement", "gateway_settlement") or bank.get("direction") != "inflow":
            continue
        expected_code = str(op.get("code") or "unknown")
        eligible = nearby_indexes(
            ledgers_by_direction_operation_date, ("inflow", expected_code), bank.get("date"), 3
        )
        if len(eligible) > _MAX_GROUP_CANDIDATES:
            mark_ambiguous(
                (bi,), len(eligible),
                "تعداد ردیف‌های نامزد تسویه از سقف بررسی خودکار بیشتر است؛ انتخاب دستی لازم است",
            )
            continue
        eligible.sort(key=lambda li: _date_gap(bank, ledger_rows[li]))
        found = []
        for size in range(2, min(5, len(eligible)) + 1):
            for combo in itertools.combinations(eligible, size):
                if sum(int(ledger_rows[li].get("amount_minor") or 0) for li in combo) == int(bank.get("amount_minor") or 0):
                    dates = [str(ledger_rows[li].get("date") or "")[:10] for li in combo]
                    try:
                        span = (max(datetime.date.fromisoformat(value) for value in dates) -
                                min(datetime.date.fromisoformat(value) for value in dates)).days
                    except (TypeError, ValueError):
                        span = 9999
                    if span <= 3:
                        found.append(combo)
                    if len(found) > 1:
                        break
            if len(found) > 1:
                break
        if len(found) == 1:
            combo = found[0]
            groups.append({"bank_indexes": [bi], "ledger_indexes": list(combo),
                           "score": 88, "reason": ["مبلغ تسویه دقیقاً برابر مجموع {} ردیف کارت‌خوان/درگاه است".format(len(combo)),
                                                     "نیازمند تأیید ارتباط ردیف‌های تجمیعی"]})
        elif len(found) > 1:
            mark_ambiguous(
                (bi,), len(eligible),
                "چند ترکیب ممکن برای تسویه تجمیعی پیدا شد؛ انتخاب دستی لازم است",
            )

    # Several bank transfers may settle a single receipt/payment voucher in parts.
    for li in free_ledgers:
        if li in used_ledgers:
            continue
        ledger = ledger_rows[li]
        ledger_operation = ledger.get("operation") or classify_ledger_operation(ledger)
        ledger_family = _family(ledger_operation.get("code", "unknown"))
        if ledger_family not in ("transfer", "cheque"):
            continue
        eligible = []
        indexed_banks = nearby_indexes(
            banks_by_direction_date, (str(ledger.get("direction") or ""),), ledger.get("date"), 10
        )
        ledger_amount = int(ledger.get("amount_minor") or 0)
        for bi in indexed_banks:
            if bi in used_banks or bi in ambiguous_banks:
                continue
            bank = bank_rows[bi]
            if int(bank.get("amount_minor") or 0) <= 0 or int(bank.get("amount_minor") or 0) >= ledger_amount:
                continue
            bank_operation = bank.get("operation") or _classify_bank_row(
                bank, bank.get("direction"))
            if _family(bank_operation.get("code", "unknown")) != ledger_family:
                continue
            eligible.append(bi)
        eligible.sort(key=lambda bi: _date_gap(bank_rows[bi], ledger))
        if len(eligible) > _MAX_GROUP_CANDIDATES:
            mark_ambiguous(
                eligible, len(eligible),
                "تعداد گردش‌های بانکی نامزد از سقف بررسی خودکار بیشتر است؛ انتخاب دستی لازم است",
            )
            continue
        found = []
        for size in range(2, min(4, len(eligible)) + 1):
            for combo in itertools.combinations(eligible, size):
                if sum(int(bank_rows[bi].get("amount_minor") or 0) for bi in combo) == int(ledger.get("amount_minor") or 0):
                    # Require at least one shared reference/person signal or
                    # a narrow time span; do not aggregate arbitrary movements.
                    texts = [_normalize(_bank_narration(bank_rows[bi])) for bi in combo]
                    common_tokens = set(texts[0].split()) if texts else set()
                    for value in texts[1:]:
                        common_tokens.intersection_update(value.split())
                    common_tokens -= _STOP_WORDS
                    refs = [_normalize(bank_rows[bi].get("reference")) for bi in combo]
                    shared_ref = bool(refs and refs[0] and all(value == refs[0] for value in refs))
                    parties = [_normalize(name) for name in _party_names(ledger) if len(_normalize(name)) >= 3]
                    shared_party = bool(parties and all(any(name in text for name in parties) for text in texts))
                    # Do not group unrelated same-day payments merely because
                    # their amounts happen to add up: require a common reference,
                    # at least two meaningful narration terms, or the same known party.
                    operation_codes = [
                        (bank_rows[bi].get("operation") or _classify_bank_row(
                            bank_rows[bi], bank_rows[bi].get("direction"))).get("code", "unknown")
                        for bi in combo
                    ]
                    families = set(_family(code) for code in operation_codes)
                    compatible_operations = (len(families) == 1 and
                                             ledger_family in families)
                    dates = [str(bank_rows[bi].get("date") or "")[:10] for bi in combo]
                    try:
                        span = (max(datetime.date.fromisoformat(value) for value in dates) -
                                min(datetime.date.fromisoformat(value) for value in dates)).days
                    except (TypeError, ValueError):
                        span = 9999
                    if (shared_ref or len(common_tokens) >= 2 or shared_party) and compatible_operations and span <= 10:
                        found.append(combo)
                        if len(found) > 1:
                            break
            if len(found) > 1:
                break
        if len(found) == 1:
            combo = found[0]
            groups.append({"bank_indexes": list(combo), "ledger_indexes": [li],
                           "score": 82, "reason": ["مجموع چند گردش بانک دقیقاً برابر مبلغ سند است",
                                                     "احتمال پرداخت/وصول چندمرحله‌ای؛ نیازمند تأیید"]})
        elif len(found) > 1:
            involved_banks = set(index for combo in found for index in combo)
            mark_ambiguous(
                involved_banks, len(eligible),
                "چند ترکیب پرداخت چندمرحله‌ای برای یک سند ممکن است؛ انتخاب دستی لازم است",
            )

    return groups, ambiguous_banks


def reconcile_statement_smart(bank_rows, ledger_rows, custom_rules=None):
    """Create explainable, user-confirmable suggestions without posting journals."""
    banks = [dict(item) for item in bank_rows or ()]
    ledgers = [dict(item) for item in ledger_rows or ()]
    for bank in banks:
        bank["operation"] = _classify_bank_row(bank, bank.get("direction"), custom_rules)
    for ledger in ledgers:
        ledger["operation"] = classify_ledger_operation(ledger)

    # Exact anchors are the dominant lookup in bank reconciliation. Prepare
    # O(n) indexes once, then inspect only rows sharing amount/direction/date.
    ledgers_by_anchor = {}
    ledgers_by_amount_direction_date = {}
    for li, ledger in enumerate(ledgers):
        amount = int(ledger.get("amount_minor") or 0)
        direction = str(ledger.get("direction") or "")
        if amount <= 0:
            continue
        date_key = _exact_date_key(ledger.get("date"))
        if date_key:
            ledgers_by_anchor.setdefault((date_key, amount, direction), []).append(li)
            ledgers_by_amount_direction_date.setdefault((amount, direction, date_key), []).append(li)

    banks_by_amount_direction_date = {}
    for bi, bank in enumerate(banks):
        amount = int(bank.get("amount_minor") or 0)
        direction = str(bank.get("direction") or "")
        date_key = _exact_date_key(bank.get("date"))
        if amount > 0 and date_key:
            banks_by_amount_direction_date.setdefault((amount, direction, date_key), []).append(bi)

    results = []
    used_banks, used_ledgers = set(), set()
    for bi, bank in enumerate(banks):
        if bank.get("amount_unit_conversion_error"):
            results.append({"status": "review", "bank": bank, "ledger": None,
                            "candidate_count": 0,
                            "operation": bank.get("operation") or {},
                            "match_reason": [str(bank.get("amount_conversion_explanation") or
                                                  "واحد مبلغ با واحد نرم‌افزار دقیقاً قابل تبدیل نیست؛ بررسی دستی لازم است.")]})
            used_banks.add(bi)

    duplicate_groups = _duplicate_signatures(banks)
    duplicate_indexes = set(index for group in duplicate_groups for index in group)
    # A returned/adjusted movement is checked against opposite-direction source
    # activity and must remain a review suggestion, never a silent match.
    for bi, bank in enumerate(banks):
        if bi in used_banks or bi not in duplicate_indexes:
            continue
        siblings = next(group for group in duplicate_groups if bi in group)
        results.append({"status": "duplicate_review", "bank": bank, "ledger": None,
                        "candidate_count": len(siblings), "match_reason": ["ردیف تکراری با تاریخ، مبلغ، جهت و مرجع/شرح یکسان در فایل بانک"]})
        used_banks.add(bi)

    # Pattern-led matching is deliberately stricter than the legacy scoring
    # path: when the bank narration identifies a known operation (including a
    # high-confidence near-spelling), the software must have the exact same
    # date, exact amount, same debit/credit direction and compatible operation.
    # This prevents a same-amount receipt or cheque from a neighbouring date or
    # a different cheque lifecycle stage being presented as a match.
    pattern_rows = {}
    deferred_pattern_rows = set()
    exact_ledger_claims = {}
    for bi, bank in enumerate(banks):
        if bi in used_banks:
            continue
        bank_operation = dict(bank.get("operation") or {})
        operation_source = str(bank_operation.get("source") or "")
        if operation_source.startswith("تعارض بین ستون عملیات و شرح بانک") or operation_source.startswith("چند الگوی نزدیک"):
            results.append({
                "status": "review", "bank": bank, "ledger": None,
                "candidate_count": 0, "operation": bank_operation,
                "match_reason": ["تعارض بین ستون عملیات و شرح بانک یا چند الگوی نوشتاری نزدیک وجود دارد؛ نوع عملیات باید بررسی شود."],
            })
            used_banks.add(bi)
            continue
        if not _has_recognized_bank_pattern(bank_operation):
            continue
        anchor_indexes = _exact_pattern_candidates(bank, ledgers, ledgers_by_anchor)
        compatible_indexes = []
        for li in anchor_indexes:
            ledger_operation = ledgers[li].get("operation") or classify_ledger_operation(ledgers[li])
            if _exact_operation_compatible(bank_operation, ledger_operation):
                compatible_indexes.append(li)
                exact_ledger_claims.setdefault(li, []).append(bi)
        pattern_rows[bi] = {"anchor_indexes": anchor_indexes,
                            "compatible_indexes": compatible_indexes}

    for bi, candidate_info in pattern_rows.items():
        if bi in used_banks:
            continue
        bank = banks[bi]
        bank_operation = dict(bank.get("operation") or {})
        anchor_indexes = candidate_info["anchor_indexes"]
        compatible_indexes = candidate_info["compatible_indexes"]
        reasons = ["تاریخ دقیقاً یکسان است", "مبلغ دقیقاً برابر است", "جهت واریز/برداشت یکسان است"]
        if bank_operation.get("matched_phrase"):
            reasons.append("الگوی بانکی «{}» در شرح یا ستون عملیات شناسایی شد".format(
                bank_operation.get("matched_phrase")))
        if str(bank_operation.get("source") or "").startswith("الگوی نزدیک از "):
            reasons.append("عبارت بانک با شباهت نوشتاری بالا به الگوی پیش‌فرض نزدیک بود؛ شناسه‌های مالی همچنان دقیق کنترل شدند")
        if len(compatible_indexes) == 1:
            li = compatible_indexes[0]
            competing_banks = exact_ledger_claims.get(li, [])
            if len(competing_banks) == 1:
                ledger = ledgers[li]
                ledger_operation = ledger.get("operation") or classify_ledger_operation(ledger)
                reasons.append("نوع عملیات نرم‌افزار با الگوی بانکی سازگار است: {}".format(
                    ledger_operation.get("title") or "نوع عملیات ثبت‌شده"))
                bank_text = _normalize(_bank_narration(bank))
                if any(len(_normalize(name)) >= 3 and _normalize(name) in bank_text
                       for name in _party_names(ledger)):
                    reasons.append("نام طرف حساب در شرح بانک نیز دیده شد")
                bank_reference = _normalize(bank.get("reference") or "")
                ledger_reference = _normalize(ledger.get("reference") or ledger.get("reference_no") or "")
                if bank_reference and ledger_reference and bank_reference == ledger_reference:
                    reasons.append("شماره پیگیری/مرجع دقیقاً یکسان است")
                shared_ids = _number_tokens(_bank_narration(bank)) & _number_tokens(_row_text(ledger))
                if shared_ids:
                    reasons.append("شماره یا شناسه مشترک: {}".format("، ".join(sorted(shared_ids)[:4])))
                results.append({
                    "status": "suggested", "bank": bank, "ledger": ledger,
                    "candidate_count": 1, "match_score": 100,
                    "match_reason": reasons,
                    "operation": bank_operation,
                    "match_kind": "exact_bank_pattern_date_amount_direction_operation",
                    "exact_anchor_match": True,
                })
                used_banks.add(bi)
                used_ledgers.add(li)
            else:
                competing = [ledgers[index] for index in compatible_indexes]
                results.append({
                    "status": "review", "bank": bank, "ledger": None,
                    "candidate_count": len(competing),
                    "candidates": [{"ledger": item, "score": 100,
                                    "reason": ["تاریخ، مبلغ، جهت و نوع عملیات دقیقاً سازگار است، اما چند ردیف بانک مدعی همین سند هستند"]}
                                   for item in competing],
                    "match_score": 100, "match_reason": reasons + [
                        "یک سند در نرم‌افزار با بیش از یک گردش بانک شرایط دقیق دارد؛ انتخاب دستی لازم است"],
                    "operation": bank_operation,
                    "match_kind": "ambiguous_exact_pattern",
                })
                used_banks.add(bi)
        elif len(compatible_indexes) > 1:
            results.append({
                "status": "review", "bank": bank, "ledger": None,
                "candidate_count": len(compatible_indexes),
                "candidates": [{"ledger": ledgers[li], "score": 100,
                                "reason": ["تاریخ، مبلغ و جهت دقیق‌اند و نوع عملیات با الگوی بانک سازگار است"]}
                               for li in compatible_indexes[:10]],
                "match_score": 100,
                "match_reason": reasons + ["چند سند با مشخصات کاملاً یکسان پیدا شد؛ طرف حساب/شماره سند باید کنترل شود"],
                "operation": bank_operation,
                "match_kind": "ambiguous_exact_pattern",
            })
            used_banks.add(bi)
        elif anchor_indexes:
            mismatches = [ledgers[li] for li in anchor_indexes]
            results.append({
                "status": "review", "bank": bank, "ledger": None,
                "candidate_count": len(mismatches),
                "candidates": [{"ledger": item, "score": 0,
                                "reason": ["تعارض نوع عملیات؛ تاریخ، مبلغ و جهت برابرند اما نوع عملیات ثبت‌شده متفاوت است"]}
                               for item in mismatches[:10]],
                "match_score": 0,
                "match_reason": reasons + ["تعارض نوع عملیات: سند هم‌تاریخ و هم‌مبلغ پیدا شد، اما ماهیت عملیات ثبت‌شده با الگوی بانک سازگار نیست؛ تطبیق انجام نشد"],
                "operation": bank_operation,
                "match_kind": "exact_anchor_operation_conflict",
            })
            used_banks.add(bi)
        else:
            # Give the existing conservative multi-row settlement/split-payment
            # matcher a chance. A single-row match with a different date is
            # suppressed below; group proposals remain separately labelled and
            # require user confirmation.
            deferred_pattern_rows.add(bi)

    # Legacy explainable scoring remains available only for unclassified or
    # intentionally ambiguous/generic narration. Recognized bank patterns are
    # governed by the exact-anchor pass above and cannot fall back to date gaps.
    scores = {}
    for bi, bank in enumerate(banks):
        if bi in used_banks:
            continue
        bank_op = bank.get("operation") or {}
        if bi in pattern_rows or bi in deferred_pattern_rows:
            continue
        if bank_op.get("code") in ("bank_reversal", "cheque_return"):
            # A returned bank movement is related to its original bank movement,
            # not to an arbitrary ordinary receipt/payment of the same amount.
            continue
        # _score_pair requires the exact amount and, for this non-reversal
        # path, the same direction. Avoid evaluating unrelated ledger rows.
        amount = int(bank.get("amount_minor") or 0)
        direction = str(bank.get("direction") or "")
        candidate_indexes = _nearby_date_indexes(
            ledgers_by_amount_direction_date, (amount, direction), bank.get("date"), 7
        )
        for li in candidate_indexes:
            if li in used_ledgers:
                continue
            detail = _score_pair(bank, ledgers[li])
            if detail:
                scores[(bi, li)] = detail

    bank_ranked = {}
    ledger_ranked = {}
    for (bi, li), detail in scores.items():
        bank_ranked.setdefault(bi, []).append((detail["score"], li, detail))
        ledger_ranked.setdefault(li, []).append((detail["score"], bi, detail))
    for values in bank_ranked.values():
        values.sort(key=lambda item: item[0], reverse=True)
    for values in ledger_ranked.values():
        values.sort(key=lambda item: item[0], reverse=True)

    for bi in sorted(bank_ranked):
        if bi in used_banks or bi in pattern_rows:
            continue
        ranked = bank_ranked[bi]
        qualifying = [item for item in ranked if item[0] >= 48]
        if not qualifying:
            # Surface exact amount/date/direction candidates with a known
            # operation conflict as manual review instead of hiding them among
            # unrelated bank-only and ledger-only rows.
            conflicts = [item for item in ranked if item[2].get("strict_conflict")]
            if conflicts:
                conflicts.sort(key=lambda item: item[0], reverse=True)
                best_conflict = conflicts[0][2]
                results.append({"status": "review", "bank": banks[bi], "ledger": None,
                                "candidate_count": len(conflicts),
                                "candidates": [{"ledger": ledgers[item[1]], "score": item[0],
                                                "reason": item[2]["reasons"]} for item in conflicts[:5]],
                                "match_score": best_conflict["score"],
                                "match_reason": best_conflict["reasons"],
                                "operation": dict(best_conflict["operation"])})
                used_banks.add(bi)
            continue
        best_score, li, detail = qualifying[0]
        second_score = qualifying[1][0] if len(qualifying) > 1 else -1
        ledger_best = ledger_ranked.get(li, [])
        reciprocal = bool(ledger_best and ledger_best[0][1] == bi)
        ledger_second = ledger_best[1][0] if len(ledger_best) > 1 else -1
        unique = (best_score - second_score >= 10 and best_score - ledger_second >= 10)
        if (unique and reciprocal and best_score >= 65 and detail.get("corroborated")
                and not detail.get("strict_conflict")):
            status = "suggested"
            results.append(_result_with_suggestion(banks[bi], ledgers[li], detail, status=status))
            used_banks.add(bi); used_ledgers.add(li)
        elif best_score >= 40:
            results.append({"status": "review", "bank": banks[bi], "ledger": None,
                            "candidate_count": len(qualifying),
                            "candidates": [{"ledger": ledgers[item[1]], "score": item[0],
                                            "reason": item[2]["reasons"]} for item in qualifying[:5]],
                            "match_score": best_score,
                            "match_reason": detail["reasons"],
                            "operation": dict(detail["operation"])})
            used_banks.add(bi)

    # Link a bank reversal to the original opposite-direction bank movement even
    # when that original movement has already consumed its matching ledger row.
    for bi, bank in enumerate(banks):
        if bi in used_banks:
            continue
        operation = bank.get("operation") or {}
        if operation.get("code") not in ("bank_reversal", "cheque_return"):
            continue
        related = []
        amount = int(bank.get("amount_minor") or 0)
        opposite_direction = "outflow" if str(bank.get("direction") or "") == "inflow" else "inflow"
        original_indexes = _nearby_date_indexes(
            banks_by_amount_direction_date, (amount, opposite_direction), bank.get("date"), 10
        )
        for oi in original_indexes:
            if oi == bi:
                continue
            original = banks[oi]
            original_operation = original.get("operation") or _classify_bank_row(
                original, original.get("direction"))
            if original_operation.get("code") in ("bank_reversal", "cheque_return") or not _is_on_or_before(original, bank):
                continue
            if _date_gap(bank, original) > 10:
                continue
            same_reference = bool(_normalize(bank.get("reference")) and
                                  _normalize(bank.get("reference")) == _normalize(original.get("reference")))
            # Narration numbers are weaker than a dedicated reference field.
            # Ignore short fragments (e.g. «۱۴۰۵») and amount renderings so
            # common fiscal years or copied amount text cannot link unrelated
            # opposite-direction transfers as a refund.
            shared_numbers = (_reversal_identifier_tokens(bank) &
                              _reversal_identifier_tokens(original))
            if same_reference or shared_numbers:
                related.append((10 if same_reference else 7, oi, original, shared_numbers))
        related.sort(key=lambda item: item[0], reverse=True)
        if related and (len(related) == 1 or related[0][0] - related[1][0] >= 3):
            _strength, original_index, original, shared_numbers = related[0]
            results.append({"status": "reversal_suggested", "bank": bank, "ledger": None,
                            "related_bank": original, "match_score": 72 if _strength == 10 else 62,
                            "operation": operation,
                            "match_reason": ["مبلغ با گردش اصلی برابر و جهت گردش معکوس است",
                                             "شماره پیگیری یا شناسه مشترک پیدا شد",
                                             "رابطه برگشت نیازمند تأیید کاربر است"]})
            used_banks.add(bi)
        elif operation.get("code") in ("bank_reversal", "cheque_return"):
            results.append({"status": "review", "bank": bank, "ledger": None,
                            "candidate_count": len(related), "operation": operation,
                            "match_reason": ["شرح برگشت یا اصلاح تراکنش شناسایی شد، اما گردش اولیه با شناسهٔ قابل اتکا پیدا نشد؛ بررسی دستی لازم است"]})
            used_banks.add(bi)

    group_suggestions, ambiguous_group_banks = _group_matches(banks, ledgers, used_banks, used_ledgers)
    for bi, ambiguity in sorted(ambiguous_group_banks.items()):
        if bi not in used_banks:
            results.append({"status": "review", "bank": banks[bi], "ledger": None,
                            "candidate_count": int(ambiguity.get("candidate_count") or 0),
                            "match_reason": list(ambiguity.get("match_reason") or
                                                 ["ترکیب گروهی یکتا قابل تأیید نیست؛ انتخاب دستی لازم است"])})
            used_banks.add(bi)
    conflicting_group_ids = set()
    for first_index, first in enumerate(group_suggestions):
        for second_index in range(first_index + 1, len(group_suggestions)):
            second = group_suggestions[second_index]
            bank_overlap = set(first["bank_indexes"]).intersection(second["bank_indexes"])
            ledger_overlap = set(first["ledger_indexes"]).intersection(second["ledger_indexes"])
            if bank_overlap or ledger_overlap:
                conflicting_group_ids.update((first_index, second_index))
    conflicted_bank_indexes = set()
    for group_index in conflicting_group_ids:
        conflicted_bank_indexes.update(group_suggestions[group_index]["bank_indexes"])
    for bi in sorted(conflicted_bank_indexes):
        if bi not in used_banks:
            results.append({"status": "review", "bank": banks[bi], "ledger": None,
                            "candidate_count": 2,
                            "match_reason": ["چند ترکیب تجمیعی ممکن وجود دارد؛ انتخاب دستی لازم است"]})
            used_banks.add(bi)
    for group_index, group in enumerate(group_suggestions):
        if group_index in conflicting_group_ids:
            continue
        if any(index in used_banks for index in group["bank_indexes"]) or any(index in used_ledgers for index in group["ledger_indexes"]):
            continue
        bank_group = [banks[index] for index in group["bank_indexes"]]
        ledger_group = [ledgers[index] for index in group["ledger_indexes"]]
        bank_total = sum(int(item.get("amount_minor") or 0) for item in bank_group)
        ledger_total = sum(int(item.get("amount_minor") or 0) for item in ledger_group)
        results.append({
            "status": "group_suggested", "bank": bank_group[0], "ledger": ledger_group[0],
            "bank_rows": bank_group, "ledger_rows": ledger_group,
            "amount_minor": bank_total if bank_total == ledger_total else 0,
            "match_score": group["score"], "match_reason": group["reason"],
            "operation": bank_group[0].get("operation") or {},
            "candidate_count": len(ledger_group) + len(bank_group),
            "match_kind": "grouped_settlement_or_split_payment",
        })
        used_banks.update(group["bank_indexes"]); used_ledgers.update(group["ledger_indexes"])

    # Pattern-recognized rows not covered by an exact single-row match or a
    # dedicated group proposal remain explicitly unresolved. Nearby same-amount
    # rows may be displayed as context but can never be treated as a match.
    for bi in sorted(deferred_pattern_rows):
        if bi in used_banks:
            continue
        bank = banks[bi]
        nearby = []
        amount = int(bank.get("amount_minor") or 0)
        direction = str(bank.get("direction") or "")
        nearby_indexes = _nearby_date_indexes(
            ledgers_by_amount_direction_date, (amount, direction), bank.get("date"), 10
        )
        for li in nearby_indexes:
            nearby.append(ledgers[li])
        results.append({
            "status": "review" if nearby else "bank_only",
            "bank": bank, "ledger": None,
            "candidate_count": len(nearby),
            "candidates": [{"ledger": item, "score": 0,
                            "reason": ["مبلغ و جهت برابرند، اما تطبیق دقیق تک‌ردیفی حاصل نشد؛ تطبیق گروهی نیز تأیید نشد"]}
                           for item in nearby[:10]],
            "operation": bank.get("operation") or {},
            "match_kind": "no_exact_pattern_match",
            "match_reason": ["الگوی بانکی «{}» شناسایی شد، اما سندی با تاریخ دقیق، مبلغ دقیق، جهت یکسان و نوع عملیات سازگار پیدا نشد.".format(
                (bank.get("operation") or {}).get("title") or "نامشخص")],
        })
        used_banks.add(bi)

    for bi, bank in enumerate(banks):
        if bi not in used_banks:
            results.append({"status": "bank_only", "bank": bank, "ledger": None,
                            "operation": bank.get("operation") or {}})
    for li, ledger in enumerate(ledgers):
        if li not in used_ledgers:
            results.append({"status": "ledger_only", "bank": None, "ledger": ledger,
                            "operation": ledger.get("operation") or {}})
    return results



def find_cross_account_candidates(bank_rows, ledger_rows, selected_account_id="",
                                  max_date_gap=None, limit_per_bank=4):
    """Find read-only evidence that a bank movement may have been booked to another account.

    Exact amount and direction are sufficient to surface a review candidate.
    Date distance, shared references/identifiers, and narration overlap only
    strengthen or weaken its evidence score; they are not hard requirements.
    Results are review hints only and can never become an automatic suggestion.

    ``max_date_gap`` is an optional compatibility/safety filter for callers
    that explicitly need a bounded date window.  The bank reconciliation UI
    leaves it unset so a same-amount record in another account is not hidden
    merely because its posting date differs.
    """
    selected_id = str(selected_account_id or "")
    index = {}
    for ledger in ledger_rows or ():
        row = dict(ledger or {})
        account_id = str(row.get("financial_account_id") or row.get("ledger_account_id") or "")
        if not account_id or account_id == selected_id:
            continue
        amount = int(row.get("amount_minor") or 0)
        direction = str(row.get("direction") or "")
        if amount <= 0 or direction not in ("inflow", "outflow"):
            continue
        index.setdefault((amount, direction), []).append(row)

    results = {}
    for bank_index, bank_value in enumerate(bank_rows or ()):
        bank = dict(bank_value or {})
        if bank.get("amount_unit_conversion_error"):
            continue
        amount = int(bank.get("amount_minor") or 0)
        direction = str(bank.get("direction") or "")
        if amount <= 0 or direction not in ("inflow", "outflow"):
            continue
        bank_reference = _normalize(bank.get("reference"))
        bank_numbers = _number_tokens(_bank_narration(bank))
        bank_text = set(_normalize(_bank_narration(bank)).split())
        ranked = []
        for candidate in index.get((amount, direction), ()):
            gap = _date_gap(bank, candidate)
            if max_date_gap is not None and gap > int(max_date_gap):
                continue
            candidate_reference = _normalize(candidate.get("reference"))
            candidate_numbers = _number_tokens(_row_text(candidate))
            shared_numbers = bank_numbers.intersection(candidate_numbers)
            same_reference = bool(bank_reference and candidate_reference and
                                  bank_reference == candidate_reference)
            candidate_text = set(_normalize(_row_text(candidate)).split())
            shared_words = {word for word in bank_text.intersection(candidate_text)
                            if len(word) >= 4 and not word.isdigit()}
            # Amount and direction form the minimum discovery key.  Calendar
            # proximity contributes up to 30 points but never suppresses a
            # same-value candidate from another account.
            score = 30 + max(0, 30 - min(gap, 30)) if gap < 9999 else 30
            reasons = ["مبلغ و جهت گردش با سند حساب دیگر برابر است"]
            if gap == 0:
                reasons.append("تاریخ گردش با سند حساب دیگر یکسان است")
            elif gap < 9999:
                reasons.append("فاصله تاریخ گردش و سند {} روز است".format(gap))
            else:
                reasons.append("تاریخ دو ردیف برای مقایسه در دسترس نبود")
            evidence_level = "amount_direction"
            if same_reference:
                score += 25
                reasons.append("شماره پیگیری یکسان است")
                evidence_level = "strong"
            elif shared_numbers:
                score += 18
                reasons.append("شناسه عددی مشترک در شرح پیدا شد")
                evidence_level = "strong"
            elif len(shared_words) >= 2:
                score += min(12, len(shared_words) * 4)
                reasons.append("بخشی از شرح دو تراکنش مشابه است")
                evidence_level = "supporting"
            elif len(shared_words) == 1:
                score += 2
                reasons.append("یک واژه مشترک در شرح دیده شد؛ شاهد ضعیف")
                evidence_level = "supporting_weak"
            reasons.append("این سابقه فقط برای بررسی نمایش داده می‌شود؛ تطبیق قطعی یا جابه‌جایی سند انجام نمی‌شود")
            ranked.append((min(99, score), gap, candidate, reasons, evidence_level))
        ranked.sort(key=lambda item: (item[0], -item[1]), reverse=True)
        if ranked:
            results[bank_index] = [{
                "ledger": dict(item[2]), "match_score": int(item[0]),
                "evidence_score": int(item[0]), "evidence_level": str(item[4]),
                "date_gap": int(item[1]), "match_reason": list(item[3]),
                "account_title": str(item[2].get("financial_account_title") or "حساب دیگر"),
            } for item in ranked[:max(1, int(limit_per_bank))]]
    return results

def approve_reconciliation_suggestion(results, result_index, reviewer_id=""):
    """Confirm one suggested relation in the reconciliation session only."""
    rows = [dict(item) for item in results or ()]
    try:
        item = dict(rows[int(result_index)])
    except (IndexError, TypeError, ValueError):
        raise ValueError("یک پیشنهاد معتبر برای تأیید انتخاب کنید.")
    if item.get("status") not in ("suggested", "group_suggested", "reversal_suggested"):
        raise ValueError("ردیف انتخاب‌شده پیشنهاد قابل تأیید نیست.")
    item["status"] = ("reversal_link_confirmed" if item.get("status") == "reversal_suggested"
                      and not item.get("ledger") and not item.get("ledger_rows") else "matched_manual")
    item["confirmed_at"] = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    item["confirmed_by"] = str(reviewer_id or "")
    item["confirmation_kind"] = "تأیید پیشنهاد هوشمند"
    rows[int(result_index)] = item
    return rows


def _rules_path(database_path, data_directory=None):
    """Resolve a persistent per-install path, even when SQLite uses :memory:.

    The UI passes ApplicationController.data_directory explicitly. A real,
    persistent database path remains a backward-compatible fallback for API
    callers and tests. OS temporary directories are never used as storage.
    """
    root = str(data_directory or "").strip()
    if root:
        root = os.path.abspath(os.path.expanduser(root))
    else:
        database_path = str(database_path or "")
        if not database_path or database_path == ":memory:" or database_path.startswith("file::memory:"):
            return ""
        root = os.path.dirname(os.path.abspath(database_path))
    if not root:
        return ""
    directory = os.path.join(root, "attachments")
    return os.path.join(directory, "bank_reconciliation_rules.json")


def _load_rules_file(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and isinstance(data.get("rules"), list):
            return data
    except (OSError, ValueError, TypeError):
        pass
    return {"version": 1, "rules": []}


def _save_rules_file(path, data):
    if not path:
        raise ValueError("مسیر دائمی ذخیره‌سازی الگوهای بانکی مشخص نیست؛ مسیر پوشهٔ اطلاعات برنامه باید به این بخش داده شود.")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".bank-rules-", suffix=".tmp", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush(); os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def _bank_key(bank_name):
    return _normalize(bank_name)


def load_bank_reconciliation_rules(database_path, bank_name, account_number="", data_directory=None):
    path = _rules_path(database_path, data_directory=data_directory)
    if not path or not os.path.exists(path):
        return []
    data = _load_rules_file(path)
    bank_key = _bank_key(bank_name)
    account_key = re.sub(r"\D", "", to_standard_digits(str(account_number or "")))
    result = []
    for rule in data.get("rules", []):
        if _bank_key(rule.get("bank_name")) != bank_key:
            continue
        scoped = re.sub(r"\D", "", to_standard_digits(str(rule.get("account_number") or "")))
        if scoped and scoped != account_key:
            continue
        result.append(dict(rule))
    return result


def save_bank_reconciliation_rule(database_path, bank_name, account_number, phrase, operation_code,
                                  rule_id="", data_directory=None):
    phrase = normalize_persian_display(str(phrase or "")).strip()
    bank_name = normalize_persian_display(str(bank_name or "")).strip()
    operation_code = str(operation_code or "")
    if not bank_name:
        raise ValueError("نام بانک برای ثبت الگوی اختصاصی مشخص نیست.")
    if len(_normalize(phrase)) < 3:
        raise ValueError("عبارت بانکی باید حداقل سه نویسهٔ معنادار داشته باشد.")
    if operation_code not in BANK_OPERATION_TITLES or operation_code == "unknown":
        raise ValueError("نوع عملیات انتخاب‌شده معتبر نیست.")
    path = _rules_path(database_path, data_directory=data_directory)
    data = _load_rules_file(path)
    bank_key = _bank_key(bank_name)
    account_key = re.sub(r"\D", "", to_standard_digits(str(account_number or "")))
    clean_account = str(account_number or "").strip()
    existing = list(data.get("rules") or [])
    identifier = str(rule_id or "").strip()
    if not identifier:
        digest = hashlib.sha256((bank_key + "|" + account_key + "|" + _normalize(phrase)).encode("utf-8")).hexdigest()[:20]
        identifier = digest
    new_rule = {"id": identifier, "bank_name": bank_name, "account_number": clean_account,
                "phrase": phrase, "operation_code": operation_code}
    replaced = False
    for index, item in enumerate(existing):
        if str(item.get("id") or "") == identifier:
            existing[index] = new_rule; replaced = True; break
    if not replaced:
        existing.append(new_rule)
    # Avoid duplicate phrase/category entries in the same bank/account scope.
    deduped = []
    seen = set()
    for item in existing:
        key = (_bank_key(item.get("bank_name")),
               re.sub(r"\D", "", to_standard_digits(str(item.get("account_number") or ""))),
               _normalize(item.get("phrase")))
        if key in seen and str(item.get("id") or "") != identifier:
            continue
        seen.add(key); deduped.append(item)
    data["rules"] = deduped
    _save_rules_file(path, data)
    return new_rule


def delete_bank_reconciliation_rule(database_path, rule_id, data_directory=None):
    path = _rules_path(database_path, data_directory=data_directory)
    if not path or not os.path.exists(path):
        return False
    data = _load_rules_file(path)
    before = len(data.get("rules") or [])
    data["rules"] = [item for item in data.get("rules", []) if str(item.get("id") or "") != str(rule_id or "")]
    if len(data["rules"]) == before:
        return False
    _save_rules_file(path, data)
    return True
