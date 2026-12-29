"""سال مالی شمسی: تشخیص کبیسه، مرز سال و بستن دستی دورهٔ مالی.

سال مالی برنامه با سال شمسی یکی است: از ۱ فروردین تا ۲۹ اسفند، و در سال
کبیسه تا ۳۰ اسفند. وضعیت فقط در یک پروندهٔ کوچک کنار داده‌ها نگه‌داری می‌شود. بستن سال مالی
فقط با درخواست کاربر انجام می‌شود؛ دفتر کل در این برنامه پیوسته است و مانده‌ها
در گزارش‌های سال بعد نیز باقی می‌مانند، بدون ایجاد سند انتقال تکراری.
"""
import json
import os
from datetime import date

from rasme_kasebi_persian.core.jalali import (
    gregorian_to_jalali, jalali_to_gregorian, to_persian_digits,
)


STATE_FILE_NAME = "fiscal_year_state.json"


def is_jalali_leap_year(year):
    """سال شمسی کبیسه است اگر ۳۰ اسفند همان سال وجود داشته باشد."""
    try:
        jalali_to_gregorian(int(year), 12, 30)
        return True
    except ValueError:
        return False


def last_day_of_esfand(year):
    return 30 if is_jalali_leap_year(year) else 29


def fiscal_year_bounds(year):
    """بازهٔ میلادی سال مالی: (روز آغاز، روز پایان) هر دو شامل."""
    year = int(year)
    start = jalali_to_gregorian(year, 1, 1)
    end = jalali_to_gregorian(year, 12, last_day_of_esfand(year))
    return start, end


def fiscal_year_of(day):
    """سال مالی (سال شمسی) یک تاریخ میلادی."""
    return gregorian_to_jalali(day)[0]


def jalali_text_to_date(text):
    """تبدیل «۱۴۰۴/۰۱/۰۱» یا «1404-01-01» به تاریخ میلادی؛ در خطا None."""
    raw = str(text or "").strip()
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    raw = raw.translate(trans).replace("-", "/")
    parts = raw.split("/")
    try:
        year, month, day = (int(item) for item in parts)
        return jalali_to_gregorian(year, month, day)
    except (ValueError, TypeError):
        return None


class FiscalYearState(object):
    """وضعیت ذخیره‌شدهٔ سال مالی جاری و تاریخ بسته‌شدن دورهٔ قبل."""

    def __init__(self, data_directory):
        self.path = os.path.join(str(data_directory), STATE_FILE_NAME)

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        return {}

    def save(self, data):
        temp = self.path + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(temp, self.path)

    def check_rollover(self, today=None):
        """سازگاری با فراخوانی‌های قدیمی؛ شروع سال هیچ تغییری ثبت نمی‌کند."""
        return None

    def close_year(self, year):
        """بستن دستی سال مالی انتخاب‌شده؛ فقط با اقدام صریح کاربر."""
        year = int(year)
        current_year = fiscal_year_of(date.today())
        # A fiscal year can only be closed after its last day has passed.
        # Closing the current Jalali year would lock dates that still belong to
        # an active accounting period.
        if year < 1300 or year >= current_year:
            raise ValueError("فقط سال مالیِ پایان‌یافته قابل بستن است؛ سال جاری هنوز باز است.")
        closed_through = fiscal_year_bounds(year)[1]
        data = self.load()
        old_value = data.get("closed_through")
        try:
            old_date = date.fromisoformat(old_value) if old_value else None
        except ValueError:
            old_date = None
        if old_date and old_date > closed_through:
            raise ValueError("سال مالی انتخاب‌شده پیش از دوره‌ای است که قبلاً بسته شده؛ برای جلوگیری از بازگشایی دوره، عملیات لغو شد.")
        data["closed_through"] = closed_through.isoformat()
        data["closed_year"] = year
        data["current_year"] = max(int(data.get("current_year") or year + 1), year + 1)
        data["closed_at"] = date.today().isoformat()
        self.save(data)
        return {"closed_year": year, "closed_through": closed_through,
                "new_year": year + 1}

    def closed_through(self):
        value = self.load().get("closed_through")
        try:
            return date.fromisoformat(value) if value else None
        except ValueError:
            return None

    def is_date_closed(self, day):
        """اگر تاریخ در دورهٔ بسته‌شده باشد، سند آن فقط‌خواندنی است."""
        limit = self.closed_through()
        return bool(limit and day and day <= limit)


def rollover_message(info):
    year = to_persian_digits(str(info["new_year"]))
    previous = to_persian_digits(str(info["previous_year"]))
    return (
        "وارد سال مالی جدید ({}) شدیم.\n\n"
        "اسناد سال مالی {} و پیش از آن فقط خواندنی هستند و قابل ویرایش یا ابطال نیستند. "
        "مانده حساب‌ها به سال جدید منتقل شده است. برای دیدن اسناد سال قبل، "
        "برای دیدن اسناد سال قبل، بازهٔ تاریخ رو مشخص کن."
    ).format(year, previous)
