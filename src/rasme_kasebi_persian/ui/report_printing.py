"""چاپ یا ذخیرهٔ PDF گزارش‌های جدولی با همان قالب یکپارچهٔ چاپ برنامه.

همهٔ گزارش‌های جدولی صفحه‌های جدید از همین ماژول استفاده می‌کنند تا کادربندی،
رنگ‌ها، سربرگ و پاورقی چاپی دقیقاً مثل گزارش‌های عملیاتی باشد. پنجرهٔ چاپ
مرورگر هم هم‌زمان امکان «چاپ» و «ذخیره به‌صورت PDF» را می‌دهد.
"""
import re
import tempfile
from pathlib import Path
from tkinter import messagebox

from rasme_kasebi_persian.ui.local_printing import open_local_html_file
from rasme_kasebi_persian.ui.operational_reports import build_operational_report_html


def _safe_key(text):
    cleaned = re.sub(r"[^0-9A-Za-z_]+", "_", str(text or "report")).strip("_")
    return cleaned or "report"


def print_table_report(parent, title, columns, rows, theme_name, filter_summary="", prepared_by="",
                       file_key="report"):
    """columns = [(key, عنوان ستون)] به ترتیب نمایش از راست؛ rows = فهرست dict."""
    headers = [(key, label) for key, label in columns]
    document = build_operational_report_html(
        title, headers, rows, theme_name, filter_summary=filter_summary, prepared_by=prepared_by)
    try:
        report_dir = Path(tempfile.gettempdir()) / "RasmeKasebi" / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        report_path = report_dir / "report_{}.html".format(_safe_key(file_key))
        report_path.write_text(document, encoding="utf-8")
        open_local_html_file(report_path)
    except (OSError, ValueError) as exc:
        messagebox.showerror(title, "ساخت یا بازکردن گزارش ناموفق بود.\n{}".format(exc), parent=parent)
        return None
    return str(report_path)
