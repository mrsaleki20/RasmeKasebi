"""Shared, dependency-light paired report exports for register and detail screens."""
import tempfile
import uuid
import zipfile
from pathlib import Path
from tkinter import filedialog, messagebox


def export_table_to_excel(parent, title, headers, rows, palette, footer_text=""):
    """Save the exact table rows to a validated RTL XLSX workbook."""
    from rasme_kasebi_persian.ui.localized_excel import write_xlsx

    headers = tuple(headers or ())
    rows = [tuple(row) for row in (rows or ())]
    if not headers:
        raise ValueError("ستون‌های گزارش مشخص نشده‌اند.")
    path = filedialog.asksaveasfilename(
        parent=parent, defaultextension=".xlsx",
        filetypes=(("فایل اکسل", "*.xlsx"),),
        initialfile="{}.xlsx".format(str(title or "گزارش").replace("/", "-")),
    )
    if not path:
        return False
    try:
        write_xlsx(path, str(title or "گزارش"), headers, rows, palette, footer_text=footer_text)
        with zipfile.ZipFile(path, "r") as workbook:
            bad = workbook.testzip()
            if bad:
                raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad))
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        messagebox.showerror(str(title or "گزارش"), "ذخیره فایل اکسل ناموفق بود.\n{}".format(exc), parent=parent)
        return False
    messagebox.showinfo(str(title or "گزارش"), "فایل اکسل ذخیره شد.", parent=parent)
    return True


def print_table_report(parent, title, headers, rows, theme_name,
                       filter_summary="", prepared_by="", purpose="print"):
    """Prepare a branded report as browser preview or directly save it as PDF.

    Errors in HTML generation, temp-file setup, and PDF preparation are reported
    visibly instead of leaving a toolbar button apparently unresponsive.
    """
    from rasme_kasebi_persian.ui.operational_reports import build_operational_report_html
    from rasme_kasebi_persian.ui.local_printing import open_local_html_file

    try:
        headers = tuple(str(item) for item in (headers or ()))
        rows = [tuple(row) for row in (rows or ())]
        if not headers:
            raise ValueError("ستون‌های گزارش مشخص نشده‌اند.")
        header_pairs = tuple(("column_{}".format(index), label) for index, label in enumerate(headers))
        report_rows = [
            {"column_{}".format(index): (values[index] if index < len(values) else "")
             for index in range(len(headers))}
            for values in rows
        ]
        html_document = build_operational_report_html(
            str(title or "گزارش"), header_pairs, report_rows, theme_name,
            filter_summary=filter_summary, prepared_by=prepared_by,
        )
        if str(purpose or "print").lower() == "pdf":
            return save_html_report_as_pdf(
                parent, title, html_document,
                suggested_filename="{}.pdf".format(str(title or "گزارش").replace("/", "-")[:80]),
            )
        output_dir = Path(tempfile.gettempdir()) / "RasmeKasebi" / "reports"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / "report_{}.html".format(uuid.uuid4().hex)
        output_path.write_text(html_document, encoding="utf-8")
        opened = open_local_html_file(output_path)
        if opened is False:
            raise OSError("پنجره پیش‌نمایش باز نشد.")
        return True
    except Exception as exc:
        messagebox.showerror(
            str(title or "گزارش چاپی"),
            "آماده‌سازی گزارش یا خروجی PDF ناموفق بود.\n\nجزئیات: {}".format(str(exc)[:500]),
            parent=parent,
        )
        return False


def save_html_report_as_pdf(parent, title, html_document, suggested_filename="report.pdf"):
    """Show a real Save-As dialog and render the report to a validated PDF file.

    Unlike opening HTML in a browser, this action does not depend on the user
    noticing a new window or manually choosing a printer destination.
    """
    import os
    import re
    import tempfile
    from pathlib import Path

    from rasme_kasebi_persian.ui.local_printing import render_html_to_pdf

    raw_name = str(suggested_filename or "report.pdf").strip() or "report.pdf"
    if not raw_name.lower().endswith(".pdf"):
        raw_name += ".pdf"
    safe_name = re.sub(r'[\\/:*?"<>|]+', "_", raw_name).strip(" .") or "report.pdf"
    target = filedialog.asksaveasfilename(
        parent=parent, defaultextension=".pdf", initialfile=safe_name,
        filetypes=(("فایل PDF", "*.pdf"),),
        title="ذخیره صورتحساب به‌صورت PDF",
    )
    if not target:
        return False
    source_path = None
    target_path = None
    try:
        target_path = Path(target).expanduser().resolve()
        temp_root = Path(tempfile.gettempdir()) / "RasmeKasebi" / "pdf_source"
        temp_root.mkdir(parents=True, exist_ok=True)
        source_path = temp_root / ("report_{}.html".format(uuid.uuid4().hex))
        source_path.write_text(str(html_document or ""), encoding="utf-8")
        result = render_html_to_pdf(source_path, target_path)
        if not result or not target_path.is_file():
            raise RuntimeError("موتور تولید PDF فایل خروجی نساخت.")
        with target_path.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise RuntimeError("فایل خروجی ساختار PDF معتبر ندارد.")
        if target_path.stat().st_size < 500:
            raise RuntimeError("فایل PDF خروجی ناقص یا خالی است.")
    except Exception as exc:
        try:
            if target_path is not None and target_path.exists() and target_path.stat().st_size < 500:
                target_path.unlink()
        except OSError:
            pass
        messagebox.showerror(
            str(title or "خروجی PDF"),
            "ساخت فایل PDF ناموفق بود.\n\nجزئیات: {}".format(str(exc)[:500]),
            parent=parent,
        )
        return False
    finally:
        try:
            if source_path is not None:
                source_path.unlink()
        except OSError:
            pass
    messagebox.showinfo(
        str(title or "خروجی PDF"),
        "فایل PDF با موفقیت ذخیره شد:\n{}".format(str(target_path)),
        parent=parent,
    )
    return str(target_path)
