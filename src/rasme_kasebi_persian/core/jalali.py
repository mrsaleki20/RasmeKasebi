"""Small, dependency-free Jalali/Gregorian conversion helpers for Python 3.8."""
from datetime import date, datetime

JALALI_MONTHS_FA = (
    "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
)

def jalali_to_gregorian(jy, jm, jd):
    if not 1 <= jm <= 12:
        raise ValueError("ماه شمسی معتبر نیست.")
    if jd < 1 or jd > jalali_month_length(jy, jm):
        raise ValueError("روز شمسی معتبر نیست.")
    jy += 1595
    days = (-355668 + (365 * jy) + ((jy // 33) * 8)
            + (((jy % 33) + 3) // 4) + jd)
    if jm < 7:
        days += (jm - 1) * 31
    else:
        days += ((jm - 7) * 30) + 186
    gy = 400 * (days // 146097)
    days %= 146097
    if days > 36524:
        gy += 100 * ((days - 1) // 36524)
        days = (days - 1) % 36524
        if days >= 365:
            days += 1
    gy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        gy += (days - 1) // 365
        days = (days - 1) % 365
    gd = days + 1
    month_days = (31, 28 + (1 if _is_gregorian_leap(gy) else 0), 31, 30, 31, 30,
                  31, 31, 30, 31, 30, 31)
    gm = 1
    for length in month_days:
        if gd <= length:
            break
        gd -= length
        gm += 1
    return date(gy, gm, gd)


def gregorian_to_jalali(value):
    if not isinstance(value, date):
        raise TypeError("تاریخ باید از نوع تاریخ معتبر باشد.")
    gy, gm, gd = value.year, value.month, value.day
    g_days_in_month = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)
    if gy > 1600:
        jy = 979
        gy -= 1600
    else:
        jy = 0
        gy -= 621
    gy2 = gy + 1 if gm > 2 else gy
    days = (365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100
            + (gy2 + 399) // 400 - 80 + gd + g_days_in_month[gm - 1])
    jy += 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + days // 31
        jd = 1 + days % 31
    else:
        jm = 7 + (days - 186) // 30
        jd = 1 + (days - 186) % 30
    return jy, jm, jd


def jalali_month_length(year, month):
    if month < 1 or month > 12:
        raise ValueError("ماه شمسی معتبر نیست.")
    if month <= 6:
        return 31
    if month <= 11:
        return 30
    # Esfand is 30 days when the next Nowruz is 366 days away.
    start = jalali_to_gregorian_unchecked(year, 1, 1)
    next_start = jalali_to_gregorian_unchecked(year + 1, 1, 1)
    return 30 if (next_start - start).days == 366 else 29


def jalali_to_gregorian_unchecked(jy, jm, jd):
    """Internal conversion without calling month_length (prevents recursion)."""
    jy += 1595
    days = (-355668 + (365 * jy) + ((jy // 33) * 8)
            + (((jy % 33) + 3) // 4) + jd)
    if jm < 7:
        days += (jm - 1) * 31
    else:
        days += ((jm - 7) * 30) + 186
    gy = 400 * (days // 146097)
    days %= 146097
    if days > 36524:
        gy += 100 * ((days - 1) // 36524)
        days = (days - 1) % 36524
        if days >= 365:
            days += 1
    gy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        gy += (days - 1) // 365
        days = (days - 1) % 365
    gd = days + 1
    month_days = (31, 28 + (1 if _is_gregorian_leap(gy) else 0), 31, 30, 31, 30,
                  31, 31, 30, 31, 30, 31)
    gm = 1
    for length in month_days:
        if gd <= length:
            break
        gd -= length
        gm += 1
    return date(gy, gm, gd)


def _is_gregorian_leap(year):
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def format_jalali(value, persian_digits=True):
    year, month, day = gregorian_to_jalali(value)
    result = "%04d/%02d/%02d" % (year, month, day)
    return to_persian_digits(result) if persian_digits else result


def to_persian_digits(value):
    from rasme_shared_core.persian_text import to_persian_digits as convert
    return convert(value)


def format_local_jalali_datetime(value, include_seconds=False, date_only=False):
    """Format an ISO timestamp in local time with a Jalali date.

    Stored timestamps with ``Z`` or an explicit UTC offset are converted to the
    computer's local timezone before the Jalali date is derived. Legacy naive
    timestamps remain local wall-clock values for backward compatibility.
    Date-only values stay date-only unless a caller explicitly requests only
    the date in any case.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        stamp = datetime.fromisoformat(normalized)
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone()
        result = format_jalali(stamp.date(), persian_digits=True)
        if not date_only and ("T" in text or " " in text):
            pattern = "%H:%M:%S" if include_seconds else "%H:%M"
            result += "  " + to_persian_digits(stamp.strftime(pattern))
        return result
    except (TypeError, ValueError, OverflowError):
        return to_persian_digits(text)
