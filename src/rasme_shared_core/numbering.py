"""Automatic Jalali-date-based numbering for business records.

Numbers are issued by the application, never typed by an operator. The shared
sequence table is stored in the catalog database so later workflow services
(consignment, purchase, sale and general documents) can reuse this service.
"""
from datetime import date, datetime

from .persian_text import to_persian_digits, to_standard_digits


DOCUMENT_PREFIXES = {
    "product": "KAL",
    "warehouse": "ANB",
    "consignment": "BAR",
    "consignment_return": "BHB",
    "purchase_invoice": "FKH",
    "sales_invoice": "FFR",
    "purchase_proforma": "PFK",
    "sales_proforma": "PFS",
    "purchase_return": "BKH",
    "sales_return": "BFR",
    "sales_delivery": "HTH",
    "document": "SAN",
}


def gregorian_to_jalali_parts(value):
    """Return (year, month, day) for a Gregorian date without UI dependencies."""
    if isinstance(value, datetime):
        value = value.date()
    if not isinstance(value, date):
        raise TypeError("تاریخ شماره‌گذاری باید یک تاریخ معتبر باشد.")
    gy, gm, gd = value.year, value.month, value.day
    month_offsets = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)
    if gy > 1600:
        jy = 979
        gy -= 1600
    else:
        jy = 0
        gy -= 621
    gy2 = gy + 1 if gm > 2 else gy
    days = (365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100
            + (gy2 + 399) // 400 - 80 + gd + month_offsets[gm - 1])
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


def jalali_date_key(value=None):
    """Format a Gregorian date as the stable Jalali YYYYMMDD sequence key.

    This pure helper deliberately does not depend on a numbering-service
    instance or dictionary-backed adapters. It is shared by UI validation and
    the persistent sequence allocator.
    """
    value = value or datetime.now().astimezone().date()
    year, month, day = gregorian_to_jalali_parts(value)
    return "{:04d}{:02d}{:02d}".format(year, month, day)


def normalize_party_code(value):
    """Normalize a party's optional custom code for document-number generation."""
    code = to_standard_digits(str(value or "")).strip()
    if not code:
        return ""
    if not code.isdigit() or len(code) > 12:
        raise ValueError("کد اختصاصی طرف‌حساب باید فقط شامل حداکثر ۱۲ رقم باشد.")
    return code


def document_number_prefix(document_type, on_date=None, party_code=None):
    """Return the canonical prefix for a document, including its party code when set."""
    if document_type not in DOCUMENT_PREFIXES:
        raise ValueError("نوع شماره‌گذاری تعریف نشده است: {}".format(document_type))
    date_key = jalali_date_key(on_date)
    code = normalize_party_code(party_code)
    if code:
        return "{}-{}-{}-".format(DOCUMENT_PREFIXES[document_type], date_key, code)
    return "{}-{}-".format(DOCUMENT_PREFIXES[document_type], date_key)


def document_number_matches(value, document_type, on_date=None, party_code=None):
    """Strictly match a canonical number for a date and optional party code."""
    candidate = str(value or "").strip()
    prefix = document_number_prefix(document_type, on_date=on_date, party_code=party_code)
    suffix = candidate[len(prefix):] if candidate.startswith(prefix) else ""
    return bool(suffix.isdigit() and len(suffix) >= 4)


def next_number_for_party(numbering_service, document_type, party_code=None, on_date=None):
    """Compatibility helper for numbering adapters with or without party support."""
    code = normalize_party_code(party_code)
    allocator = getattr(numbering_service, "next_number_for_party", None)
    if callable(allocator):
        return allocator(document_type, party_code=code, on_date=on_date)
    candidate = numbering_service.next_number(document_type, on_date=on_date)
    if code:
        date_key = jalali_date_key(on_date)
        legacy_prefix = "{}-{}-".format(DOCUMENT_PREFIXES[document_type], date_key)
        raw = str(candidate or "")
        suffix = raw[len(legacy_prefix):] if raw.startswith(legacy_prefix) else ""
        if suffix.isdigit() and len(suffix) >= 4:
            return "{}-{}-{}-{}".format(DOCUMENT_PREFIXES[document_type], date_key, code, suffix)
    return candidate


def advance_sequence_for_party(numbering_service, document_type, party_code=None, on_date=None, minimum_value=0):
    """Advance the correct party-specific sequence when supported by the adapter."""
    code = normalize_party_code(party_code)
    method = getattr(numbering_service, "advance_to_at_least_for_party", None)
    if callable(method):
        return method(document_type, party_code=code, on_date=on_date, minimum_value=minimum_value)
    generic = getattr(numbering_service, "advance_to_at_least", None)
    if callable(generic):
        try:
            return generic(document_type, on_date=on_date, minimum_value=minimum_value, party_code=code)
        except TypeError:
            return generic(document_type, on_date=on_date, minimum_value=minimum_value)
    return None


class DocumentNumberingService(object):
    """Allocates unique, daily-resetting identifiers in a caller's SQLite DB."""

    def __init__(self, database):
        self.database = database
        with self.database.transaction() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS document_number_sequences (
                    document_type TEXT NOT NULL,
                    jalali_date TEXT NOT NULL,
                    last_value INTEGER NOT NULL CHECK(last_value >= 0),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(document_type, jalali_date)
                )"""
            )

    @staticmethod
    def _date_key(value=None):
        return jalali_date_key(value)

    @staticmethod
    def _sequence_type(document_type, party_code=None):
        code = normalize_party_code(party_code)
        return "{}_party_{}".format(document_type, code) if code else document_type

    def allocate_in_transaction(self, conn, document_type, on_date=None, party_code=None):
        """Allocate within the caller's transaction alongside its new record.

        Party-coded documents have independent daily counters, so each party's
        first document on a date can end in 0001 without colliding with another
        party's document.
        """
        if document_type not in DOCUMENT_PREFIXES:
            raise ValueError("نوع شماره‌گذاری تعریف نشده است: {}".format(document_type))
        code = normalize_party_code(party_code)
        sequence_type = self._sequence_type(document_type, code)
        jalali_date = self._date_key(on_date)
        row = conn.execute(
            "SELECT last_value FROM document_number_sequences WHERE document_type=? AND jalali_date=?",
            (sequence_type, jalali_date),
        ).fetchone()
        next_value = (int(row[0]) if row else 0) + 1
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        conn.execute(
            """INSERT INTO document_number_sequences(document_type,jalali_date,last_value,updated_at)
               VALUES(?,?,?,?)
               ON CONFLICT(document_type,jalali_date) DO UPDATE SET
               last_value=excluded.last_value, updated_at=excluded.updated_at""",
            (sequence_type, jalali_date, next_value, now),
        )
        if code:
            return "{}-{}-{}-{:04d}".format(DOCUMENT_PREFIXES[document_type], jalali_date, code, next_value)
        return "{}-{}-{:04d}".format(DOCUMENT_PREFIXES[document_type], jalali_date, next_value)

    def advance_to_at_least(self, document_type, on_date=None, minimum_value=0, party_code=None):
        """Synchronize a sequence with an observed maximum from a legacy ledger.

        Operational ledgers may be restored independently from the catalog
        database that stores counters. A caller can safely advance (never
        rewind) the counter to the greatest already-used suffix before asking
        for the next number.
        """
        if document_type not in DOCUMENT_PREFIXES:
            raise ValueError("نوع شماره‌گذاری تعریف نشده است: {}".format(document_type))
        sequence_type = self._sequence_type(document_type, party_code)
        minimum_value = int(minimum_value or 0)
        if minimum_value < 0:
            raise ValueError("مقدار شمارنده نمی‌تواند منفی باشد.")
        jalali_date = self._date_key(on_date)
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.database.transaction() as conn:
            row = conn.execute(
                "SELECT last_value FROM document_number_sequences WHERE document_type=? AND jalali_date=?",
                (sequence_type, jalali_date),
            ).fetchone()
            current_value = int(row[0]) if row else 0
            target_value = max(current_value, minimum_value)
            conn.execute(
                """INSERT INTO document_number_sequences(document_type,jalali_date,last_value,updated_at)
                   VALUES(?,?,?,?)
                   ON CONFLICT(document_type,jalali_date) DO UPDATE SET
                   last_value=CASE WHEN document_number_sequences.last_value < excluded.last_value
                                   THEN excluded.last_value ELSE document_number_sequences.last_value END,
                   updated_at=excluded.updated_at""",
                (sequence_type, jalali_date, target_value, now),
            )
            return target_value

    def next_number(self, document_type, on_date=None):
        """Convenience allocator for legacy/non-party-specific document workflows."""
        with self.database.transaction() as conn:
            return self.allocate_in_transaction(conn, document_type, on_date=on_date)

    def next_number_for_party(self, document_type, party_code=None, on_date=None):
        """Allocate a number containing the selected party's optional custom code."""
        with self.database.transaction() as conn:
            return self.allocate_in_transaction(
                conn, document_type, on_date=on_date, party_code=party_code,
            )

    def advance_to_at_least_for_party(self, document_type, party_code=None, on_date=None, minimum_value=0):
        """Synchronize a party-specific counter with its already-issued documents."""
        return self.advance_to_at_least(
            document_type, on_date=on_date, minimum_value=minimum_value, party_code=party_code,
        )

    @staticmethod
    def display_number(value):
        """Display a generated code with Persian digits while storing ASCII."""
        return to_persian_digits(str(value or ""))
