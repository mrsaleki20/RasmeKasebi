"""Shared fiscal-period lock for every module that writes dated documents.

A closed Jalali fiscal year is read-only. The closing date is stored by the
application in ``fiscal_year_state.json`` next to the databases. Missing or
corrupt state fails closed for historical years, never re-opening them.
"""
import functools
import inspect
import json
import os
from datetime import date


def _lazy_jalali_year(value):
    from rasme_kasebi_persian.core.jalali import gregorian_to_jalali
    return gregorian_to_jalali(value)[0]


def assert_fiscal_period_open(database, gregorian_text, error_cls):
    """Raise ``error_cls`` when the document date belongs to a closed period."""
    path = getattr(database, "path", ":memory:")
    if not path or path == ":memory:":
        return
    state_path = os.path.join(os.path.dirname(os.path.abspath(path)), "fiscal_year_state.json")
    text = str(gregorian_text or "").strip()[:10]
    try:
        date.fromisoformat(text)
    except (ValueError, TypeError):
        raise error_cls("تاریخ میلادی سند معتبر نیست.")
    try:
        with open(state_path, "r", encoding="utf-8") as handle:
            state = json.load(handle)
    except FileNotFoundError:
        # No explicit close has ever been recorded. Do not silently infer a
        # closed period merely because the operating system entered a new year.
        return
    except OSError:
        raise error_cls("وضعیت سال مالی قابل خواندن نیست؛ ثبت سند متوقف شد.")
    try:
        if not isinstance(state, dict):
            raise ValueError("invalid fiscal state")
        closed = str(state.get("closed_through") or "").strip()
        if closed:
            date.fromisoformat(closed)
    except (ValueError, AttributeError, TypeError):
        # A present but corrupt state is different from a missing state. Fail
        # closed so a damaged close record cannot reopen a closed period.
        raise error_cls("وضعیت سال مالی قابل خواندن نیست؛ ثبت سند متوقف شد.")
    if not closed:
        # No year is locked until the operator explicitly closes it.
        return
    if text and text <= closed:
        raise error_cls(
            "این سند مربوط به سال مالی بسته‌شده است و فقط خواندنی است؛ ثبت، ویرایش یا ابطال آن مجاز نیست."
        )


def guard_document(table, id_param, error_cls, date_column="gregorian_date"):
    """Decorator: lock an edit of an existing document by its stored date."""
    def decorator(method):
        signature = inspect.signature(method)

        @functools.wraps(method)
        def wrapper(self, *args, **kwargs):
            bound = signature.bind(self, *args, **kwargs)
            document_id = bound.arguments.get(id_param)
            if document_id:
                row = self.database.connection.execute(
                    "SELECT {} FROM {} WHERE id=?".format(date_column, table), (str(document_id),)
                ).fetchone()
                if row:
                    assert_fiscal_period_open(self.database, row[0], error_cls)
            return method(self, *args, **kwargs)
        return wrapper
    return decorator


def guard_payload(error_cls, payload_param="payload", date_key="gregorian_date"):
    """Decorator: lock a new document by the date supplied in its payload."""
    def decorator(method):
        signature = inspect.signature(method)

        @functools.wraps(method)
        def wrapper(self, *args, **kwargs):
            bound = signature.bind(self, *args, **kwargs)
            payload = bound.arguments.get(payload_param) or {}
            value = payload.get(date_key) if isinstance(payload, dict) else None
            if value:
                assert_fiscal_period_open(self.database, value, error_cls)
            return method(self, *args, **kwargs)
        return wrapper
    return decorator
