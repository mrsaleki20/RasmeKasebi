"""صفحه‌های پیام‌رسان بله: تنظیمات، صف پیام‌های خروجی و گزارش ارسال‌ها.

همهٔ منطق در BaleMessagingService است؛ این ماژول فقط رابط کاربری است. ارسال و آزمایش
اتصال در رشتهٔ جداگانه اجرا می‌شود تا قطع بودن اینترنت پنجرهٔ برنامه را قفل نکند.
"""
import threading
import os
import json
import tkinter as tk
import zipfile
import tempfile
import uuid
import traceback
import time
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from rasme_kasebi_persian.application.event_notifications import EVENTS, compose_cheque_due_reminder
from rasme_kasebi_persian.build_policy import BUILD_CHANNEL, DEVELOPMENT_BALE_LIVE_TEST
from rasme_kasebi_persian.core.jalali import format_jalali, jalali_to_gregorian, to_persian_digits
from rasme_kasebi_persian.ui.activity_feed import build_activity_feed
from rasme_kasebi_persian.ui.date_field import build_jalali_date_input
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.wait_dialog import show_centered_success
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, build_kodkhoda_header, build_kodkhoda_section,
    build_rtl_field_caption, build_rtl_caption_button,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows, insert_kodkhoda_row,
)
from rasme_kasebi_persian.ui.party_ledger_screen import (
    parse_jalali_date, statement_vat_minor, collect_party_performance_adjustments,
    _adjustment_display_rank, newest_first_statement_rows, side_label,
)
from rasme_kasebi_persian.ui.operational_reports import build_operational_report_html
from rasme_kasebi_persian.ui.purchase_printing import build_purchase_invoice_html
from rasme_kasebi_persian.ui.consignment_printing import build_receipt_html
from rasme_kasebi_persian.ui.approval_printing import get_current_digital_approval
from rasme_kasebi_persian.ui.local_printing import render_html_to_pdf
from rasme_shared_core.financial_setup import CURRENCY_TITLES
from rasme_shared_core.accounting import calculate_party_running_balances
from rasme_kasebi_persian.ui.report_printing import print_table_report
from rasme_kasebi_persian.ui.users_screen import _Dialog, _persian_datetime, UsersManagementFrame
from rasme_shared_core.messaging import (
    MessagingError, MessagingWebhookConflict, STATUS_PENDING, STATUS_AWAITING, STATUS_SENT, STATUS_FAILED, STATUS_CANCELLED,
    normalize_phone,
)
from rasme_shared_core.persian_text import (
    normalize_persian_display, rtl_isolated_text_run, rtl_money_text,
    bind_stable_persian_input, normalize_persian_input_letters, strip_bidi_format_controls,
)
from rasme_shared_core.print_footer import FOOTER_TEXT
from rasme_kasebi_persian.ui.localized_excel import write_xlsx

STATUS_TITLES = {STATUS_PENDING: "در انتظار", STATUS_AWAITING: "در انتظار اتصال شخص", STATUS_SENT: "ارسال‌شده",
                 STATUS_FAILED: "ناموفق", STATUS_CANCELLED: "لغوشده"}
STATUS_TONES = {STATUS_PENDING: "info", STATUS_AWAITING: "warning", STATUS_SENT: "success", STATUS_FAILED: "danger",
                STATUS_CANCELLED: "warning"}
CATEGORY_TITLES = {"manual": "دستی", "test": "آزمایشی"}


def _bale_report_storage_directory():
    """Return persistent Bale report storage within the active data profile."""
    isolated_data_directory = str(os.environ.get("RASME_KASEBI_DATA_DIR") or "").strip()
    if isolated_data_directory:
        return Path(isolated_data_directory).expanduser().resolve() / "exports" / "bale_reports"
    data_root = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share"))
    return data_root / "ALMAS GROUP" / "Rasme Kasebi" / "data" / "exports" / "bale_reports"


def _write_bale_ui_diagnostic(context, exc_type=None, exc=None, tb=None):
    """Write local technical errors so a Windows GUI failure is diagnosable."""
    try:
        log_dir = _bale_report_storage_directory().parent.parent / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "bale_ui_errors.log"
        with log_path.open("a", encoding="utf-8") as stream:
            from datetime import datetime
            stream.write("\n[{}] {}\n".format(datetime.now().isoformat(timespec="seconds"), context))
            if exc is not None:
                kind = exc_type or type(exc)
                stream.write("".join(traceback.format_exception(kind, exc, tb or getattr(exc, "__traceback__", None))))
            else:
                stream.write("خطای رابط بدون جزئیات است.\n")
            stream.write("-" * 72 + "\n")
    except Exception:
        # Diagnostics must never cause or deepen a UI failure.
        pass


def _install_bale_callback_diagnostics(root):
    """Record uncaught Tk callback exceptions before delegating to Tk's handler."""
    if getattr(root, "_bale_callback_diagnostics_installed", False):
        return
    original = getattr(root, "report_callback_exception", None)
    def report_callback_exception(exc_type, exc, tb):
        _write_bale_ui_diagnostic("Tk callback", exc_type, exc, tb)
        if callable(original):
            try:
                original(exc_type, exc, tb)
            except Exception:
                pass
    try:
        root.report_callback_exception = report_callback_exception
        root._bale_callback_diagnostics_installed = True
    except Exception:
        pass


def run_async(widget, work, done, on_progress=None):
    """work در رشتهٔ پس‌زمینه اجرا می‌شود و done(value, error) در رشتهٔ رابط کاربری صدا زده می‌شود."""
    result = {}

    def report_progress(message):
        # رشتهٔ پس‌زمینه فقط متن را در یک ظرف مشترک قرار می‌دهد؛ تغییر Tk
        # منحصراً در poll و رشتهٔ رابط کاربری انجام می‌شود.
        result["progress"] = str(message or "")

    def target():
        try:
            result["value"] = work(report_progress) if on_progress else work()
        except Exception as exc:  # نتیجه به رابط کاربری برمی‌شود.
            result["error"] = exc

    worker = threading.Thread(target=target, daemon=True)
    worker.start()

    last_progress = {"value": None}

    def poll():
        try:
            if not widget.winfo_exists():
                return
            current_progress = result.get("progress")
            if on_progress and current_progress and current_progress != last_progress["value"]:
                last_progress["value"] = current_progress
                on_progress(current_progress)
            if worker.is_alive():
                widget.after(150, poll)
                return
        except tk.TclError:
            return
        done(result.get("value"), result.get("error"))

    widget.after(150, poll)


def short_text(value, limit=70):
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _build_rtl_checkbox(parent, text, variable, font_family, colors, command=None, font_size=10):
    """Render a Persian checkbox with its indicator before the sentence (right side)."""
    row = tk.Frame(parent, bg=colors["surface"])
    row.pack(fill="x", padx=6, pady=(4, 2), anchor="e")
    check = tk.Checkbutton(
        row, text="", variable=variable, command=command, bg=colors["surface"],
        fg=colors["text"], font=(font_family, font_size),
        selectcolor=colors["surface"], activebackground=colors["surface"],
        padx=2, width=2, anchor="e",
    )
    check.pack(side="right", anchor="e")
    label = tk.Label(
        row, text=rtl_isolated_text_run(text), bg=colors["surface"], fg=colors["text"],
        font=(font_family, font_size), anchor="e", justify="right", wraplength=900,
    )
    label.pack(side="right", fill="x", expand=True, padx=(0, 5))
    label.bind("<Button-1>", lambda _event: check.invoke())
    return row, check


def _build_bale_entry(parent, textvariable, font_family, colors, justify="right", show="", width=None,
                      persian_input=False, convert_digits=True):
    """Consistent framed input; prose fields use the stable Persian input contract.

    Credentials and numeric chat identifiers stay byte-for-byte/API-safe unless
    the caller explicitly requests Persian prose normalization.
    """
    shell = tk.Frame(
        parent, bg=colors["surface"], highlightthickness=1,
        highlightbackground=colors["border"], highlightcolor=colors["accent"],
    )
    entry_options = {
        "textvariable": textvariable, "justify": justify, "show": show or "",
        "style": "RasmeBale.TEntry", "takefocus": True,
    }
    if width is not None:
        entry_options["width"] = int(width)
    entry = ttk.Entry(shell, **entry_options)
    entry.pack(fill="x", padx=8, pady=7)
    if persian_input:
        bind_stable_persian_input(entry, convert_digits=convert_digits, normalize_letters=True)
        # Avoid a second whole-buffer normalization from the global handler;
        # the stable binder owns this input's focus/paste commit behavior.
        entry._rasme_skip_global_persian_normalization = True
    return shell, entry



def _is_isolated_bale_live_test_allowed():
    """The build policy verifies the exact isolated profile and opt-in flag."""
    return BUILD_CHANNEL == "development" and bool(DEVELOPMENT_BALE_LIVE_TEST)


def _mask_bale_phone(phone):
    """Mask a verified phone for a safe test-recipient picker."""
    normalized = normalize_phone(phone)
    if len(normalized) == 10 and normalized.startswith("9"):
        normalized = "0" + normalized
    if len(normalized) >= 8:
        return to_persian_digits(normalized[:4] + "••••" + normalized[-4:])
    return "شمارهٔ ثبت‌شده"


def _verified_cheque_test_targets(messaging_service, party_service):
    """Return only party contacts whose phone is verified against the party file.

    Chat IDs are deliberately never exposed in labels or returned target data.
    A party with a stale, unbound, or mismatched phone is not a test recipient.
    """
    if messaging_service is None or party_service is None:
        return []
    contacts = messaging_service.list_contacts()
    targets = {}
    for contact in contacts:
        party_id = str(contact.get("party_id") or "").strip()
        chat_id = str(contact.get("chat_id") or "").strip()
        contact_phone = normalize_phone(contact.get("phone"))
        if not (party_id and chat_id and contact_phone):
            continue
        party = party_service.get_party(party_id)
        if not party:
            continue
        party_phone = normalize_phone(party.get("mobile"))
        if not party_phone or party_phone != contact_phone:
            continue
        name = normalize_persian_display(
            party.get("display_name") or contact.get("display_name") or "طرف حساب"
        ).strip()
        label = "{} — {}".format(name or "طرف حساب", _mask_bale_phone(party_phone))
        targets[party_id] = {
            "party_id": party_id,
            "label": label,
            "display_name": name or "طرف حساب",
            "phone_masked": _mask_bale_phone(party_phone),
        }
    return sorted(targets.values(), key=lambda item: (item["display_name"], item["party_id"]))

def _render_bale_message_preview_image(value, width, font_path, background, foreground):
    """Render a shaped RTL message image, preferring RAQM with a bidi fallback.

    Some Windows Pillow wheels are built without RAQM. In that case the
    application's existing arabic-reshaper/python-bidi dependencies provide
    the glyph shaping and visual ordering before Pillow draws the result.
    Stored data remains ordinary logical Unicode in either path.
    """
    from PIL import Image, ImageDraw, ImageFont, features

    try:
        use_raqm = bool(features.check("raqm"))
    except Exception:
        use_raqm = False

    width = max(340, int(width or 600))
    scale = 2
    canvas_width = width * scale
    padding = 22 * scale
    content_width = max(250 * scale, canvas_width - (padding * 2))
    font_size = 14 * scale

    if use_raqm:
        try:
            layout = getattr(ImageFont, "Layout", None)
            if layout is None or not hasattr(layout, "RAQM"):
                raise AttributeError("Pillow does not expose the RAQM layout enum")
            font = ImageFont.truetype(str(font_path), font_size, layout_engine=layout.RAQM)
        except Exception:
            # RAQM may be reported by the build but unavailable for this font
            # or Pillow version. Fall back to the explicit bidi pipeline.
            use_raqm = False
            font = ImageFont.truetype(str(font_path), font_size)
    else:
        font = ImageFont.truetype(str(font_path), font_size)

    visualize = lambda text: str(text)
    if not use_raqm:
        try:
            import arabic_reshaper
            from bidi.algorithm import get_display
        except Exception as exc:
            raise RuntimeError(
                "نمایش فارسی بدون RAQM به بسته‌های arabic-reshaper و python-bidi نیاز دارد."
            ) from exc

        def visualize(text):
            return get_display(arabic_reshaper.reshape(str(text)), base_dir="R")

    placeholder = "پیام را در کادر ورود بنویس یا بچسبان؛ پیش‌نمایش خوانای آن اینجا نمایش داده می‌شود."
    logical = strip_bidi_format_controls(normalize_persian_input_letters(str(value or "")))
    logical = logical if logical.strip() else placeholder
    measure_image = Image.new("RGB", (canvas_width, 32), background)
    measure = ImageDraw.Draw(measure_image)

    def measure_text(text):
        if use_raqm:
            return measure.textlength(text, font=font, direction="rtl", language="fa")
        return measure.textlength(visualize(text), font=font)

    def wrap_paragraph(paragraph):
        words = str(paragraph).split()
        if not words:
            return [""]
        result, current = [], ""
        for word in words:
            candidate = (current + " " + word).strip()
            if current and measure_text(candidate) > content_width:
                result.append(current)
                current = word
            else:
                current = candidate
            # Break exceptionally long URLs or unspaced text without losing any
            # character; measure the logical source after applying the selected
            # shaping path so both RAQM and bidi fallback wrap consistently.
            if not current and word:
                current = word
            while current and measure_text(current) > content_width and len(current) > 1:
                split_at = len(current) - 1
                while split_at > 1 and measure_text(current[:split_at]) > content_width:
                    split_at -= 1
                result.append(current[:split_at])
                current = current[split_at:]
        if current:
            result.append(current)
        return result

    lines = []
    for paragraph in logical.splitlines() or [logical]:
        lines.extend(wrap_paragraph(paragraph))
    rendered = "\n".join(line if use_raqm else visualize(line) for line in lines)
    spacing = 7 * scale
    shape_options = {"direction": "rtl", "language": "fa"} if use_raqm else {}
    bbox = measure.multiline_textbbox(
        (0, 0), rendered, font=font, spacing=spacing, align="right", **shape_options
    )
    text_width = max(1, int(bbox[2] - bbox[0]))
    text_height = max(font_size, int(bbox[3] - bbox[1]))
    image = Image.new(
        "RGB", (max(canvas_width, text_width + padding * 2), text_height + padding * 2),
        background,
    )
    draw = ImageDraw.Draw(image)
    x = image.width - padding - bbox[2]
    y = padding - bbox[1]
    draw.multiline_text(
        (x, y), rendered, font=font, fill=foreground, spacing=spacing,
        align="right", **shape_options
    )
    target_width = max(1, image.width // scale)
    target_height = max(1, image.height // scale)
    resampling = getattr(Image, "Resampling", Image)
    lanczos = getattr(resampling, "LANCZOS", getattr(Image, "LANCZOS", 1))
    return image.resize((target_width, target_height), lanczos)


def _build_bale_message_editor(parent, font_family, colors, height=6, width=48):
    """Build a stable logical text input with a large, image-rendered RTL preview."""
    shell = tk.Frame(
        parent, bg=colors["surface"], highlightthickness=1,
        highlightbackground=colors["border"], highlightcolor=colors["accent"],
    )
    header = tk.Frame(shell, bg=colors["surface"])
    header.pack(fill="x", padx=9, pady=(8, 3))
    tk.Label(
        header, text="نوشتن و ویرایش پیام",
        bg=colors["surface"], fg=colors["text"], font=(font_family, 9, "bold"), anchor="e",
    ).pack(side="right")
    tk.Label(
        header, text="متن اصلی به همان ترتیب استاندارد ذخیره و ارسال می‌شود",
        bg=colors["surface"], fg=colors["muted"], font=(font_family, 8), anchor="w",
    ).pack(side="left")

    toolbar = tk.Frame(shell, bg=colors["surface"])
    toolbar.pack(fill="x", padx=7, pady=(2, 4))
    input_head = tk.Frame(shell, bg=colors["surface"])
    input_head.pack(fill="x", padx=10, pady=(0, 2))
    tk.Label(
        input_head, text="کادر ورود متن (تایپ یا چسباندن متن اصلی)",
        bg=colors["surface"], fg=colors["text"], font=(font_family, 8, "bold"), anchor="e",
    ).pack(side="right")
    input_body = tk.Frame(shell, bg=colors["surface"])
    input_body.pack(fill="x", padx=7, pady=(0, 5))
    input_scroll = ttk.Scrollbar(input_body, orient="vertical")
    input_height = min(4, max(3, int(height or 6) // 2))
    editor = tk.Text(
        input_body, height=input_height, width=width, wrap="word", undo=True, autoseparators=True,
        maxundo=-1, exportselection=False, font=(font_family, 10),
        bg=colors.get("input", colors["surface"]), fg=colors["text"],
        insertbackground=colors["text"], insertwidth=2,
        selectbackground=colors["accent_soft"], selectforeground=colors["text"],
        relief="flat", bd=0, highlightthickness=0, padx=13, pady=8,
        yscrollcommand=input_scroll.set, takefocus=True,
    )
    input_scroll.configure(command=editor.yview)
    input_scroll.pack(side="right", fill="y")
    editor.pack(side="left", fill="x", expand=True)
    editor.tag_configure(
        "rasme_bale_rtl", justify="right", lmargin1=10, lmargin2=10,
        rmargin=10, spacing1=4, spacing3=4,
    )

    preview_frame = tk.Frame(
        shell, bg=colors["surface"], highlightthickness=1,
        highlightbackground=colors["accent_soft"],
    )
    preview_frame.pack(fill="both", expand=True, padx=7, pady=(2, 7))
    preview_head = tk.Frame(preview_frame, bg=colors["surface"])
    preview_head.pack(fill="x", padx=9, pady=(6, 2))
    tk.Label(
        preview_head, text="پیش‌نمایش واقعی و خوانای پیام برای گیرنده",
        bg=colors["surface"], fg=colors["text"], font=(font_family, 9, "bold"), anchor="e",
    ).pack(side="right")
    preview_state_var = tk.StringVar(master=parent, value="در حال آماده‌سازی")
    tk.Label(
        preview_head, textvariable=preview_state_var,
        bg=colors["surface"], fg=colors["muted"], font=(font_family, 8), anchor="w",
    ).pack(side="left")
    preview_body = tk.Frame(preview_frame, bg=colors.get("input", colors["surface"]))
    preview_body.pack(fill="both", expand=True, padx=7, pady=(0, 7))
    preview_scroll = ttk.Scrollbar(preview_body, orient="vertical")
    preview_canvas = tk.Canvas(
        preview_body, bg=colors.get("input", colors["surface"]), highlightthickness=0,
        borderwidth=0, yscrollincrement=24,
    )
    preview_scroll.configure(command=preview_canvas.yview)
    preview_canvas.configure(yscrollcommand=preview_scroll.set)
    preview_scroll.pack(side="right", fill="y")
    preview_canvas.pack(side="left", fill="both", expand=True)
    tk.Label(
        shell,
        text=("متن را در کادر کوچک بالا وارد کن؛ کادر بزرگ پایین با موتور شکل‌دهی متن، ترتیب فارسی، "
              "اعداد و عبارت‌های ترکیبی را همان‌طور که گیرنده می‌بیند نمایش می‌دهد."),
        bg=colors["surface"], fg=colors["muted"], font=(font_family, 8),
        anchor="e", justify="right", wraplength=920,
    ).pack(fill="x", padx=10, pady=(0, 6))

    from rasme_kasebi_persian.ui.font_asset import resolve_vazirmatn_font_path

    font_path = resolve_vazirmatn_font_path()
    preview_state = {"image": None, "job": None}
    preview_var = tk.StringVar(master=parent, value="")

    def update_preview():
        preview_state["job"] = None
        try:
            logical = editor.get("1.0", "end-1c")
            preview_var.set(logical)
            viewport_width = max(360, preview_canvas.winfo_width() - 18)
            from PIL import ImageTk
            image = _render_bale_message_preview_image(
                logical, viewport_width, font_path,
                colors.get("input", colors["surface"]), colors["text"],
            )
            photo = ImageTk.PhotoImage(image, master=preview_canvas)
            preview_canvas.delete("all")
            preview_canvas.create_image(2, 2, anchor="nw", image=photo)
            preview_canvas._rasme_bale_photo = photo
            preview_canvas.configure(scrollregion=(0, 0, image.width + 4, image.height + 4))
            preview_state_var.set("پیش‌نمایش فارسی آماده است")
            preview_canvas.yview_moveto(0.0)
        except Exception as exc:
            preview_canvas.delete("all")
            preview_canvas.create_text(
                12, 12, anchor="nw", text="Persian text preview is unavailable. Check Pillow RAQM and Vazirmatn font installation.",
                fill=colors["muted"], width=max(260, preview_canvas.winfo_width() - 30),
                font=(font_family, 9),
            )
            preview_canvas.configure(scrollregion=preview_canvas.bbox("all") or (0, 0, 400, 80))
            preview_state_var.set("موتور نمایش فارسی آماده نیست؛ وابستگی یا قلم را بررسی کن")
            _write_bale_ui_diagnostic("پیش‌نمایش متن فارسی بله", type(exc), exc, exc.__traceback__)

    def schedule_preview(_event=None):
        try:
            if preview_state["job"] is not None:
                editor.after_cancel(preview_state["job"])
            preview_state["job"] = editor.after(180, update_preview)
        except tk.TclError:
            preview_state["job"] = None

    def apply_rtl(_event=None):
        try:
            editor.tag_add("rasme_bale_rtl", "1.0", "end")
            if editor.edit_modified():
                editor.edit_modified(False)
            schedule_preview()
        except tk.TclError:
            pass

    def copy_selection(_event=None):
        try:
            selected = editor.get("sel.first", "sel.last")
            editor.clipboard_clear()
            editor.clipboard_append(selected)
            editor.update_idletasks()
        except tk.TclError:
            pass
        return "break"

    def copy_all():
        try:
            editor.clipboard_clear()
            editor.clipboard_append(editor.get("1.0", "end-1c"))
            editor.update_idletasks()
        except tk.TclError:
            pass
        return "break"

    def cut(_event=None):
        if str(editor.cget("state")) == "disabled":
            return "break"
        copy_selection()
        try:
            editor.delete("sel.first", "sel.last")
            apply_rtl()
        except tk.TclError:
            pass
        return "break"

    def paste(_event=None):
        if str(editor.cget("state")) == "disabled":
            return "break"
        try:
            value = str(editor.clipboard_get() or "")
            value = strip_bidi_format_controls(normalize_persian_input_letters(to_persian_digits(value)))
            if value:
                if editor.tag_ranges("sel"):
                    editor.delete("sel.first", "sel.last")
                editor.insert("insert", value)
                apply_rtl()
        except tk.TclError:
            pass
        return "break"

    def select_all(_event=None):
        editor.tag_add("sel", "1.0", "end-1c")
        editor.mark_set("insert", "end-1c")
        editor.see("insert")
        editor.focus_set()
        return "break"

    def clear_text():
        if str(editor.cget("state")) == "disabled":
            return
        editor.delete("1.0", "end")
        editor.edit_modified(False)
        update_preview()
        editor.focus_set()

    def toolbar_button(label, command):
        button = tk.Button(
            toolbar, text=label, command=command, bg=colors.get("input", colors["surface"]),
            fg=colors["text"], activebackground=colors["accent_soft"],
            activeforeground=colors["text"], font=(font_family, 8),
            relief="flat", bd=0, padx=10, pady=4, cursor="hand2",
            highlightthickness=0,
        )
        button.pack(side="right", padx=(0, 5))
        return button

    toolbar_button("انتخاب همه", select_all)
    toolbar_button("چسباندن", paste)
    toolbar_button("کپی متن کامل", copy_all)
    toolbar_button("پاک کردن", clear_text)

    menu = tk.Menu(editor, tearoff=False)
    menu.add_command(label="برش", command=cut)
    menu.add_command(label="کپی انتخاب", command=copy_selection)
    menu.add_command(label="کپی متن کامل", command=copy_all)
    menu.add_command(label="چسباندن", command=paste)
    menu.add_separator()
    menu.add_command(label="انتخاب همه", command=select_all)

    def show_menu(event):
        try:
            editor.focus_set()
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass
        return "break"

    bind_stable_persian_input(editor, convert_digits=True, normalize_letters=True)
    editor._rasme_skip_global_persian_normalization = True
    editor.bind("<<Modified>>", apply_rtl, add="+")
    editor.edit_modified(False)
    apply_rtl()
    for sequence in ("<Control-v>", "<Control-V>", "<Shift-Insert>"):
        editor.bind(sequence, paste, add="+")
    for sequence in ("<Control-c>", "<Control-C>", "<Control-Insert>", "<<Copy>>"):
        editor.bind(sequence, copy_selection, add="+")
    for sequence in ("<Control-x>", "<Control-X>", "<<Cut>>"):
        editor.bind(sequence, cut, add="+")
    for sequence in ("<Control-a>", "<Control-A>"):
        editor.bind(sequence, select_all, add="+")
    editor.bind("<Button-3>", show_menu, add="+")
    preview_canvas.bind("<Configure>", schedule_preview, add="+")

    def focus_in(_event=None):
        try:
            shell.configure(highlightbackground=colors["accent"], highlightcolor=colors["accent"])
        except tk.TclError:
            pass

    def focus_out(_event=None):
        try:
            shell.configure(highlightbackground=colors["border"], highlightcolor=colors["accent"])
        except tk.TclError:
            pass

    editor.bind("<FocusIn>", focus_in, add="+")
    editor.bind("<FocusOut>", focus_out, add="+")
    editor._rasme_bale_context_menu = menu
    editor._rasme_bale_input_shell = shell
    editor._rasme_bale_scrollbar = input_scroll
    editor._rasme_bale_preview_scrollbar = preview_scroll
    editor._rasme_bale_preview_var = preview_var
    editor._rasme_bale_preview_state_var = preview_state_var
    editor._rasme_bale_preview_label = preview_canvas
    editor._rasme_bale_update_preview = update_preview
    editor._rasme_bale_preview_job = preview_state
    update_preview()
    return shell, editor


class _BaleBase(object):
    def __init__(self, parent, service, permissions, font_family, theme_name, title, actor_name="",
                 party_service=None):
        self.party_service = party_service
        self.service = service
        self.is_development_preview = bool(getattr(service, "is_development_preview", False))
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.actor_name = actor_name
        self.colors = theme_colors(theme_name)
        self.root = parent.winfo_toplevel()
        try:
            input_style = ttk.Style(self.root)
            input_style.configure(
                "RasmeBale.TEntry", font=(self.font_family, 10), padding=(10, 8),
                fieldbackground=self.colors.get("input", self.colors["surface"]),
                foreground=self.colors["text"],
            )
            input_style.configure(
                "RasmeBale.TCombobox", font=(self.font_family, 9), padding=(8, 6),
                fieldbackground=self.colors.get("input", self.colors["surface"]),
                foreground=self.colors["text"],
            )
        except tk.TclError:
            pass
        _install_bale_callback_diagnostics(self.root)
        # تمام محتوای صفحه در یک قاب اسکرول‌پذیر قرار می‌گیرد؛ بنابراین در
        # نمایشگرهای کوتاه یا با DPI بالا، تنظیمات و بخش‌های پایین صفحه پنهان نمی‌مانند.
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self.frame.grid_rowconfigure(0, weight=1)
        self.frame.grid_columnconfigure(0, weight=1)
        self.page_canvas = tk.Canvas(
            self.frame, bg=self.colors["background"], highlightthickness=0,
            borderwidth=0, xscrollincrement=24, yscrollincrement=24,
        )
        self.page_vscroll = ttk.Scrollbar(
            self.frame, orient="vertical", command=self.page_canvas.yview,
        )
        self.page_hscroll = ttk.Scrollbar(
            self.frame, orient="horizontal", command=self.page_canvas.xview,
        )
        # The content is kept at viewport width and tables resize their columns,
        # so horizontal scrolling is neither needed nor allowed to shift the page.
        self.page_canvas.configure(yscrollcommand=self.page_vscroll.set)
        self.page_canvas.grid(row=0, column=0, sticky="nsew")
        self.page_vscroll.grid(row=0, column=1, sticky="ns")
        self.content = tk.Frame(self.page_canvas, bg=self.colors["background"])
        self._page_canvas_window = self.page_canvas.create_window(
            (0, 0), window=self.content, anchor="nw",
        )
        self.content.bind("<Configure>", self._sync_page_scrollregion, add="+")
        self.page_canvas.bind("<Configure>", self._resize_page_content, add="+")
        build_kodkhoda_header(self.content, title, font_family, theme_name, height=72)
        self.status_var = tk.StringVar(value="")

    def _sync_page_scrollregion(self, _event=None):
        try:
            self.page_canvas.configure(scrollregion=self.page_canvas.bbox("all"))
        except tk.TclError:
            pass

    def _resize_page_content(self, event):
        try:
            # صفحهٔ تنظیمات باید هم‌عرض viewport بماند. عرض درخواستی جدول‌ها
            # نباید Canvas را از پنجره عریض‌تر کند؛ این حالت باعث می‌شد همهٔ
            # صفحه به یک سمت برود و بخش «گیرندگان» و ستون‌های جدول بریده شوند.
            viewport_width = max(1, int(event.width))
            self.page_canvas.itemconfigure(self._page_canvas_window, width=viewport_width)
            self._sync_page_scrollregion()
        except (tk.TclError, TypeError, ValueError):
            pass

    def can_manage(self):
        return "settings.manage" in self.permissions

    def _status_line(self):
        tk.Label(self.content, textvariable=self.status_var, font=(self.font_family, 8), anchor="e",
                 bg=self.colors["background"], fg=self.colors["muted"]).pack(fill="x", padx=10, pady=(0, 4))

    def _button(self, bar, title, command, manage=False, neutral=False):
        options = {"bg": "#6B7280", "hover_bg": "#7B8492", "active_bg": "#4B5563"} if neutral else \
            {"bg": self.colors["accent"]}
        button = build_rtl_caption_button(bar, title, command, self.font_family, 9, **options)
        button.pack(side="right", padx=(0, 6))
        if manage and not self.can_manage():
            UsersManagementFrame._disable_button(button)
        preview_blocked_actions = {
            # A user-confirmed one-shot getMe check is safe in the isolated preview;
            # the adapter never persists its token. All messaging operations stay blocked.
            "sync_contacts", "send_approval_correction",
            "send_selected_report", "send_queue",
        }
        if self.is_development_preview and getattr(command, "__name__", "") in preview_blocked_actions:
            # build_rtl_caption_button is a custom Tk frame with its own enabled
            # flag and keyboard bindings; update both its internal state and its
            # visible colors in addition to unbinding mouse callbacks.
            state = getattr(button, "_rasme_button_state", None)
            if isinstance(state, dict):
                state["enabled"] = False
                state["pressed"] = False
            disabled_bg = self.colors.get("row_alt", self.colors["surface"])
            disabled_fg = self.colors["muted"]
            pending = [button]
            while pending:
                widget = pending.pop()
                pending.extend(widget.winfo_children())
                try:
                    widget.configure(bg=disabled_bg)
                except tk.TclError:
                    pass
                try:
                    widget.configure(fg=disabled_fg)
                except tk.TclError:
                    pass
            try:
                button.configure(cursor="arrow")
            except tk.TclError:
                pass
            UsersManagementFrame._disable_button(button)
        return button

    def _bar(self, parent=None):
        bar = tk.Frame(parent or self.content, bg=self.colors["background"])
        bar.pack(fill="x", padx=8, pady=(6, 2))
        return bar

    @staticmethod
    def _wrapped_heading(text, max_chars):
        """Wrap a table heading at word boundaries for compact, scrollbar-free tables."""
        words = str(text or "").split()
        if not words:
            return ""
        lines = []
        current = ""
        for word in words:
            candidate = (current + " " + word).strip()
            if current and len(candidate) > max(6, int(max_chars)):
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)
        return "\n".join(lines)

    def _table(self, parent, columns, prefix, height=9):
        """Build a fully ruled RTL table that fits the viewport without horizontal scrolling."""
        style_name, colors = configure_kodkhoda_treeview(
            self.root, self.font_family, self.theme_name, style_prefix=prefix,
        )
        host = tk.Frame(parent, bg=colors.get("border", self.colors["border"]),
                        highlightbackground=colors.get("border", self.colors["border"]),
                        highlightthickness=1, bd=1, relief="solid")
        host.pack(fill="both", expand=True, padx=1, pady=1)
        keys = tuple(key for key, _title, _width in columns)
        tree = ttk.Treeview(
            host, columns=keys, displaycolumns=keys, show="headings", style=style_name,
            height=height, selectmode="extended",
        )
        try:
            tree.column("#0", width=0, minwidth=0, stretch=False)
        except tk.TclError:
            pass
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        # Slightly stronger separators make the full horizontal/vertical grid
        # visible in the digital-approval log on classic Windows themes too.
        grid_state = getattr(tree, "_kodkhoda_grid_state", None)
        if isinstance(grid_state, dict):
            grid_state["color"] = colors.get("border", colors.get("grid", self.colors["border"]))
            # Strengthen only the ordinary Bale settings tables. The customer-
            # report access/history table retains its previously approved grid.
            if prefix != "BaleCustomerReports":
                grid_state["line_width"] = 2
                refresh = getattr(tree, "_kodkhoda_gridlines_refresh", None)
                if callable(refresh):
                    tree.after_idle(refresh)
        preferred_widths = {}
        original_headings = {}
        # Give important text columns a proportionate share of the viewport.
        # The customer-report history table is deliberately excluded: its layout
        # has already been approved and must remain unchanged.
        layout_weights = {
            "BaleContacts": {"linked": 1.05, "name": 1.12, "phone": 0.95, "party": 1.28},
            "BaleRecipients": {"chat": 1.00, "status": 0.72, "name": 1.38},
            "BaleApprovals": {"time": 1.02, "status": 0.82, "party": 1.00,
                              "document": 1.42, "type": 0.94, "note": 1.32, "id": 0.84},
            "BaleOutbox": {"error": 1.22, "attempts": 0.52, "category": 0.68,
                           "text": 1.40, "status": 0.70, "recipient": 1.00, "time": 0.88},
            "BaleSendLog": {"error": 1.22, "text": 1.48, "category": 0.72,
                            "status": 0.82, "recipient": 1.00, "time": 0.92},
        }
        weights = layout_weights.get(prefix, {}) if prefix != "BaleCustomerReports" else {}
        for key, title, width in columns:
            # Preferred width is a proportional weight, not a fixed width; all
            # columns still fit the viewport and no horizontal bar is created.
            estimated = min(360, max(90, len(str(title)) * 11 + 24))
            preferred = max(int(width), estimated)
            preferred_widths[key] = int(round(preferred * float(weights.get(key, 1.0))))
            original_headings[key] = str(title)
            tree.heading(key, text=title, anchor="e")
            tree.column(key, width=preferred, minwidth=36, anchor="e", stretch=True)

        vertical = ttk.Scrollbar(host, orient="vertical", command=tree.yview)
        host.grid_rowconfigure(0, weight=1)
        host.grid_columnconfigure(1, weight=1)
        vertical.grid(row=0, column=0, sticky="ns")
        tree.grid(row=0, column=1, sticky="nsew")
        # No horizontal scrollbar: columns and headings resize to the viewport.
        tree.configure(yscrollcommand=vertical.set, show="headings", displaycolumns=keys)

        def _resize_approved_customer_table():
            """Keep the approved customer-report table layout unchanged."""
            try:
                available = max(1, int(tree.winfo_width()) - 4)
                ordered = list(preferred_widths)
                if not ordered:
                    return
                base = min(72, max(28, available // len(ordered)))
                base = min(base, max(1, available // len(ordered)))
                extra = max(0, available - base * len(ordered))
                total_weight = float(sum(preferred_widths.values()) or 1)
                widths = [base + int(extra * preferred_widths[key] / total_weight) for key in ordered]
                leftover = available - sum(widths)
                for idx in range(max(0, leftover)):
                    widths[idx % len(widths)] += 1
                excess = sum(widths) - available
                if excess > 0:
                    for idx in sorted(range(len(widths)), key=lambda i: widths[i], reverse=True):
                        trim = min(excess, max(0, widths[idx] - 1))
                        widths[idx] -= trim
                        excess -= trim
                        if excess <= 0:
                            break
                for key, width in zip(ordered, widths):
                    tree.column(key, width=max(1, int(width)), minwidth=1, anchor="e", stretch=False)
                    chars = max(5, int((width - 14) / 7))
                    tree.heading(key, text=self._wrapped_heading(original_headings[key], chars), anchor="e")
                tree.column("#0", width=0, minwidth=0, stretch=False)
                refresh = getattr(tree, "_kodkhoda_gridlines_refresh", None)
                if callable(refresh):
                    refresh()
            except (tk.TclError, TypeError, ValueError, ZeroDivisionError):
                return

        def resize_columns(_event=None):
            """Fit ordinary settings tables exactly to the visible tree width.

            On older Tk/Windows builds, a Treeview column with stretch enabled
            can absorb the remaining width and create a large blank region in the
            middle of the table.  Recalculate *all* widths together, and pin each
            column's minimum to its computed width for this layout pass.
            """
            if prefix == "BaleCustomerReports":
                # The user-approved customer access/report table is deliberately
                # preserved; do not alter its sizing policy in this patch.
                _resize_approved_customer_table()
                return
            try:
                ordered = list(preferred_widths)
                if not ordered:
                    return
                widget_width = int(tree.winfo_width())
                if widget_width < 100:
                    # Early geometry events on classic Windows often report 1px.
                    # Later scheduled passes will run after Tk settles geometry.
                    return
                available = max(len(ordered), widget_width - 4)
                # Use deliberate, modest ratios. Documents and explanatory text
                # get extra space; IDs/status labels are kept readable but do not
                # swallow the width intended for the other columns.
                table_weights = {
                    "BaleContacts": {"linked": 0.92, "name": 1.08, "phone": 0.98, "party": 1.22},
                    "BaleRecipients": {"chat": 1.00, "status": 0.82, "name": 1.20},
                    "BaleApprovals": {"time": 1.08, "status": 0.82, "party": 1.12,
                                      "document": 1.28, "type": 1.00, "note": 1.28, "id": 1.05},
                    "BaleOutbox": {"error": 1.18, "attempts": 0.66, "category": 0.78,
                                   "text": 1.28, "status": 0.82, "recipient": 1.02, "time": 0.98},
                    "BaleSendLog": {"error": 1.18, "text": 1.48, "category": 0.74,
                                    "status": 0.82, "recipient": 1.00, "time": 0.96},
                }
                weights = table_weights.get(prefix, {})
                # Normalize a small baseline from each column's requested size,
                # then apply explicit key weights. This preserves proportions on
                # both 1024px and 1366px legacy monitors.
                requested = [max(70, min(260, int(columns[i][2]))) for i in range(len(ordered))]
                raw = [max(1.0, requested[i] * float(weights.get(key, 1.0)))
                       for i, key in enumerate(ordered)]
                total_weight = float(sum(raw) or 1.0)
                widths = [int(available * weight / total_weight) for weight in raw]
                # Distribute every rounding pixel so the visible columns occupy
                # the full viewport with neither a blank tail nor hidden overflow.
                leftover = available - sum(widths)
                order_by_fraction = sorted(
                    range(len(raw)),
                    key=lambda i: ((available * raw[i] / total_weight) - widths[i]),
                    reverse=True,
                )
                for idx in range(max(0, leftover)):
                    widths[order_by_fraction[idx % len(order_by_fraction)]] += 1
                if leftover < 0:
                    for idx in sorted(range(len(widths)), key=lambda i: widths[i], reverse=True):
                        trim = min(-leftover, max(0, widths[idx] - 24))
                        widths[idx] -= trim
                        leftover += trim
                        if leftover >= 0:
                            break
                for key, width in zip(ordered, widths):
                    width = max(24, int(width))
                    # Use the same computed width as minwidth and disable stretch:
                    # this prevents classic Tk from expanding a single column.
                    tree.column(key, width=width, minwidth=width, anchor="e", stretch=False)
                    chars = max(5, int((width - 18) / 8))
                    tree.heading(key, text=self._wrapped_heading(original_headings[key], chars), anchor="e")
                tree.column("#0", width=0, minwidth=0, stretch=False)
                tree.configure(displaycolumns=ordered)
                tree._bale_layout_diagnostics = {
                    "prefix": prefix,
                    "widget_width": widget_width,
                    "available_width": available,
                    "column_width_sum": sum(int(tree.column(key, "width")) for key in ordered),
                    "columns": {key: int(tree.column(key, "width")) for key in ordered},
                }
                refresh = getattr(tree, "_kodkhoda_gridlines_refresh", None)
                if callable(refresh):
                    refresh()
            except (tk.TclError, TypeError, ValueError, ZeroDivisionError, IndexError):
                return

        tree.bind("<Configure>", resize_columns, add="+")
        delayed_resize_jobs = set()

        def _schedule_delayed_resize(delay_ms):
            token = [None]
            def _run_delayed():
                if token[0] is not None:
                    delayed_resize_jobs.discard(token[0])
                try:
                    if tree.winfo_exists():
                        resize_columns()
                except tk.TclError:
                    return
            token[0] = tree.after(delay_ms, _run_delayed)
            delayed_resize_jobs.add(token[0])

        def _cancel_delayed_resize(event):
            if getattr(event, "widget", None) is not tree:
                return
            # The callbacks belong to Tcl's interpreter, not the widget; cancel
            # them explicitly when navigating away from a settings page.
            for job_id in tuple(delayed_resize_jobs):
                try:
                    tree.after_cancel(job_id)
                except tk.TclError:
                    pass
                delayed_resize_jobs.discard(job_id)

        if prefix != "BaleCustomerReports":
            # Respond to the host as well: on Windows 7/Tk 8.6 the child Treeview can
            # retain an old column width when its enclosing canvas page changes size.
            host.bind("<Configure>", resize_columns, add="+")
            tree.bind("<Destroy>", _cancel_delayed_resize, add="+")
        tree.after_idle(resize_columns)
        if prefix != "BaleCustomerReports":
            # A pair of delayed passes runs after DPI/theme/parent geometry is
            # settled. It is intentionally not used for the approved customer table.
            _schedule_delayed_resize(120)
            _schedule_delayed_resize(420)
        return tree

    def _error(self, title, exc):
        messagebox.showerror(title, str(exc), parent=self.frame)


# ----------------------------------------------------------------- تنظیمات
class BaleSettingsFrame(_BaleBase):
    def __init__(self, parent, service, permissions, font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", actor_name="", party_service=None,
                 accounting_service=None, financial_setup_service=None, purchase_service=None,
                 consignment_service=None, sales_service=None):
        _BaleBase.__init__(self, parent, service, permissions, font_family, theme_name,
                           "تنظیمات پیام‌رسان بله", actor_name, party_service)
        self.accounting_service = accounting_service
        self.financial_setup_service = financial_setup_service
        vat_enabled_getter = getattr(financial_setup_service, "get_vat_enabled", None)
        self.vat_enabled = bool(vat_enabled_getter()) if callable(vat_enabled_getter) else True
        self.purchase_service = purchase_service
        self.consignment_service = consignment_service
        self.sales_service = sales_service
        self._report_send_busy = False
        self.insecure_var = tk.BooleanVar(master=self.frame, value=False)
        self.enabled_var = tk.BooleanVar(master=self.frame, value=False)
        self.reveal_token_var = tk.BooleanVar(master=self.frame, value=False)
        self.token_var = tk.StringVar(master=self.frame)
        self.token_info_var = tk.StringVar(master=self.frame, value="")

        # Keep the settings landing page light: each settings area now has a
        # dedicated page and a consistent footer back to this hub.
        self._settings_root = self.content
        if self.is_development_preview:
            tk.Label(
                self._settings_root,
                text=("پیش‌نمایش توسعه‌ای بله: تنظیمات محلی روی دیتابیس آزمایشی است؛ "
                      "آزمایش اتصال، همگام‌سازی و ارسال واقعی پیام غیرفعال است."),
                font=(self.font_family, 9, "bold"), anchor="e", justify="right",
                bg=self.colors["accent_soft"], fg=self.colors["text"],
                padx=8, pady=6, wraplength=950,
            ).pack(fill="x", padx=8, pady=(4, 2))
        self.pages_host = tk.Frame(self._settings_root, bg=self.colors["background"])
        self.pages_host.pack(fill="both", expand=True, padx=8, pady=(2, 0))
        page_specs = (
            ("home", "تنظیمات بله"),
            ("connection", "اتصال ربات"),
            ("contacts", "کاربران متصل"),
            ("recipients", "گیرندگان پیشرفته"),
            ("events", "پیام‌های خودکار رویدادها"),
            ("approvals", "تأیید دیجیتال اسناد"),
            ("report_delivery", "ارسال گزارش و صورتحساب"),
            ("customer_reports", "دسترسی مشتری به گزارش‌ها"),
        )
        self.page_titles = dict(page_specs)
        self.page_frames = {
            key: tk.Frame(self.pages_host, bg=self.colors["background"])
            for key, _title in page_specs
        }
        self.recipient_tab_frames = {key: self.page_frames[key]
                                     for key in ("contacts", "recipients", "events", "approvals")}
        self.recipients_notebook = self.pages_host  # compatibility alias; pages are no longer nested tabs
        self.recipient_tab_buttons = {}
        self.active_recipient_tab = "contacts"
        self.current_page_key = "home"
        self._build_home_navigation(self.page_frames["home"])

        original_content = self.content
        builders = (
            ("connection", self._build_connection),
            ("contacts", self._build_contacts_page),
            ("recipients", self._build_advanced_recipients_page),
            ("events", self._build_events_page),
            ("approvals", self._build_approvals_page),
            ("report_delivery", self._build_report_delivery),
            ("customer_reports", self._build_customer_reports),
        )
        for key, builder in builders:
            page = self.page_frames[key]
            self.content = page
            builder()
            self._add_page_footer(page)
        self.content = original_content
        self._select_recipient_tab = self._open_recipient_page
        self._status_line()
        self.reload()
        self._show_page("home")

    def _build_home_navigation(self, parent):
        tk.Label(
            parent,
            text="برای مرتب‌ماندن صفحه، هر قابلیت بله از اینجا در صفحهٔ مستقل خودش باز می‌شود.",
            bg=self.colors["background"], fg=self.colors["muted"],
            font=(self.font_family, 10), anchor="e", justify="right", wraplength=950,
        ).pack(fill="x", padx=8, pady=(7, 12))
        grid = tk.Frame(parent, bg=self.colors["background"])
        grid.pack(fill="both", expand=True, padx=3, pady=3)
        specs = (
            ("connection", "اتصال ربات", "توکن ربات، ذخیره تنظیمات و آزمایش اتصال"),
            ("contacts", "کاربران متصل", "نمایش شماره‌ها، پرونده‌های متصل و بررسی اتصال"),
            ("recipients", "گیرندگان پیشرفته", "مدیریت شناسه‌های گفت‌وگو"),
            ("events", "پیام‌های خودکار رویدادها", "انتخاب رویدادهایی که پیام خودکار می‌فرستند"),
            ("approvals", "تأیید دیجیتال اسناد", "تنظیم و پیگیری پاسخ مشتری به اسناد"),
            ("report_delivery", "ارسال گزارش و صورتحساب", "ساخت و ارسال گزارش یا PDF برای طرف‌حساب"),
            ("customer_reports", "دسترسی مشتری به گزارش‌ها", "تعیین نقش‌ها و گزارش‌های مجاز مشتریان"),
        )
        for col in (0, 1):
            grid.grid_columnconfigure(col, weight=1, uniform="bale-settings")
        for row in range((len(specs) + 1) // 2):
            grid.grid_rowconfigure(row, weight=1, uniform="bale-settings-rows")
        for index, (key, title, description) in enumerate(specs):
            # RTL order: first item lands in the right column.
            row, col = divmod(index, 2)
            col = 1 - col
            tile = tk.Frame(grid, bg=self.colors["surface"],
                            highlightbackground=self.colors["border"], highlightthickness=1)
            tile.grid(row=row, column=col, sticky="nsew", padx=5, pady=5)
            btn = tk.Button(
                tile, text="{}\n{}".format(title, description),
                command=lambda page_key=key: self._show_page(page_key),
                bg=self.colors["surface"], fg=self.colors["text"],
                activebackground=self.colors["accent_soft"], activeforeground=self.colors["text"],
                font=(self.font_family, 10, "bold"), anchor="e", justify="right",
                wraplength=470, padx=15, pady=14, bd=0, relief="flat", cursor="hand2",
                highlightthickness=0,
            )
            btn.pack(fill="both", expand=True, padx=2, pady=2)

    def _show_page(self, key):
        if key not in self.page_frames:
            key = "home"
        for page in self.page_frames.values():
            page.pack_forget()
        self.page_frames[key].pack(fill="both", expand=True)
        self.current_page_key = key
        if key in self.recipient_tab_frames:
            self.active_recipient_tab = key
        self._settings_root.after_idle(self._sync_page_scrollregion)

    def _open_recipient_page(self, key):
        if key in self.recipient_tab_frames:
            self._show_page(key)

    def _add_page_footer(self, page):
        footer = tk.Frame(page, bg=self.colors["background"])
        footer.pack(side="bottom", fill="x", padx=8, pady=(5, 6))
        tk.Frame(footer, bg=self.colors["border"], height=1).pack(fill="x", pady=(0, 5))
        button = build_rtl_caption_button(
            footer, "بازگشت به تنظیمات بله", lambda: self._show_page("home"),
            self.font_family, 9, bg=self.colors["accent"],
        )
        button.pack(side="right", padx=2, pady=1)

    def _build_connection(self):
        section = build_kodkhoda_section(self.content, "اتصال ربات", self.font_family, self.theme_name, padx=8, pady=4)
        self.enabled_row, self.enabled_check = _build_rtl_checkbox(
            section.content, "فعال‌سازی ارسال پیام به بله، اگه لازم شد",
            self.enabled_var, self.font_family, self.colors,
        )
        build_rtl_field_caption(section.content, "توکن ربات", self.font_family, 9, self.colors["surface"],
                                self.colors["text"], bold=True).pack(fill="x", anchor="e", padx=6)
        token_row = tk.Frame(section.content, bg=self.colors["surface"])
        token_row.pack(fill="x", padx=6, pady=(2, 4))
        self.token_entry_shell, self.token_entry = _build_bale_entry(
            token_row, self.token_var, self.font_family, self.colors, justify="left", show="•",
        )
        self.token_entry_shell.pack(fill="x")
        self._install_token_clipboard_support()
        self.reveal_token_row, self.reveal_token_check = _build_rtl_checkbox(
            section.content, "نمایش موقت توکن هنگام جایگزینی",
            self.reveal_token_var, self.font_family, self.colors, font_size=9,
        )
        self.reveal_token_var.trace_add("write", self._toggle_token_visibility)
        self.insecure_row, self.insecure_check = _build_rtl_checkbox(
            section.content,
            "اتصال با گواهی تأییدنشده؛ فقط اگه خطای گواهی امنیتی پیش اومده و کاهش امنیت رو می‌پذیری، این گزینه رو فعال کن.",
            self.insecure_var, self.font_family, self.colors, font_size=9,
        )
        tk.Label(section.content, textvariable=self.token_info_var, font=(self.font_family, 8), anchor="e",
                 bg=self.colors["surface"], fg=self.colors["muted"]).pack(fill="x", padx=6, pady=(2, 0))
        tk.Label(section.content,
                 text="برای این نصب، توکن ربات را از بله کپی و اینجا وارد کنید؛ برای جایگزینی، توکن جدید را بچسبانید و ذخیره کنید. توکن ذخیره‌شده نمایش داده نمی‌شود و با تغییر ربات، اتصال شماره‌ها باید دوباره برقرار شود.",
                 font=(self.font_family, 8), anchor="e", justify="right", wraplength=900,
                 bg=self.colors["surface"], fg=self.colors["muted"]).pack(fill="x", padx=6, pady=(0, 4))

        tk.Label(section.content,
                 text="ارسال رمز تأیید و دعوت اولیه فقط از مسیر مرکزی گروه تجاری الماس انجام می‌شود؛ کلید سفیر در تنظیمات این کسب‌وکار وارد یا تغییر داده نمی‌شود.",
                 font=(self.font_family, 8), anchor="e", justify="right", wraplength=900,
                 bg=self.colors["surface"], fg=self.colors["muted"]).pack(fill="x", padx=6, pady=(0, 4))

        bar = self._bar(section.content)
        bar.configure(bg=self.colors["surface"])
        self._button(bar, "ذخیره تنظیمات", self.save, manage=True)
        self.test_connection_button = self._button(bar, "آزمایش اتصال", self.test_connection, manage=True)
        self._button(bar, "حذف توکن", self.clear_token, manage=True, neutral=True)
        if not self.can_manage():
            # Inputs are read-only in practice as well as having disabled save
            # buttons; merely lacking a button must not leave editable secrets.
            for entry in (self.token_entry,):
                try:
                    entry.configure(state="disabled")
                except tk.TclError:
                    pass
            for control in (self.enabled_check, self.reveal_token_check,
                            self.insecure_check):
                try:
                    control.configure(state="disabled")
                except tk.TclError:
                    pass

    def _install_token_clipboard_support(self):
        """Install explicit clipboard shortcuts/context menu for the secret Entry.

        Some global RTL/input bindings can run before ttk's class bindings. These
        widget-local handlers make clipboard actions deterministic and return
        ``break`` so that Tk does not paste/copy the same content twice. The
        token is never written to logs or status messages.
        """
        entry = self.token_entry
        self.token_context_menu = tk.Menu(entry, tearoff=False)
        self.token_context_menu.add_command(label="برش", command=self._cut_token_selection)
        self.token_context_menu.add_command(label="کپی", command=self._copy_token_selection)
        self.token_context_menu.add_command(label="چسباندن", command=self._paste_token_clipboard)
        self.token_context_menu.add_separator()
        self.token_context_menu.add_command(label="انتخاب همه", command=self._select_all_token)

        for sequence in ("<Control-v>", "<Control-V>", "<Shift-Insert>", "<<Paste>>"):
            entry.bind(sequence, self._paste_token_clipboard, add="+")
        for sequence in ("<Control-c>", "<Control-C>", "<Control-Insert>", "<<Copy>>"):
            entry.bind(sequence, self._copy_token_selection, add="+")
        for sequence in ("<Control-x>", "<Control-X>", "<<Cut>>"):
            entry.bind(sequence, self._cut_token_selection, add="+")
        for sequence in ("<Control-a>", "<Control-A>"):
            entry.bind(sequence, self._select_all_token, add="+")
        entry.bind("<Button-3>", self._show_token_context_menu, add="+")

    def _token_entry_editable(self):
        try:
            return bool(self.can_manage()) and str(self.token_entry.cget("state")) not in ("disabled", "readonly")
        except (AttributeError, tk.TclError):
            return False

    def _copy_token_selection(self, _event=None):
        if not self.can_manage():
            return "break"
        entry = self.token_entry
        try:
            if not entry.selection_present():
                self.status_var.set("ابتدا بخشی از توکن را انتخاب کنید.")
                return "break"
            start = int(entry.index("sel.first"))
            end = int(entry.index("sel.last"))
            selected = str(entry.get())[start:end]
            entry.clipboard_clear()
            entry.clipboard_append(selected)
            entry.update_idletasks()
            self.status_var.set("متن انتخاب‌شده کپی شد.")
        except tk.TclError:
            self.status_var.set("دسترسی به کلیپ‌بورد ممکن نیست.")
        return "break"

    def _cut_token_selection(self, _event=None):
        if not self._token_entry_editable():
            return "break"
        entry = self.token_entry
        try:
            if not entry.selection_present():
                self.status_var.set("ابتدا بخشی از توکن را انتخاب کنید.")
                return "break"
            start = int(entry.index("sel.first"))
            end = int(entry.index("sel.last"))
            selected = str(entry.get())[start:end]
            entry.clipboard_clear()
            entry.clipboard_append(selected)
            entry.delete("sel.first", "sel.last")
            entry.update_idletasks()
            self.status_var.set("متن انتخاب‌شده بریده شد.")
        except tk.TclError:
            self.status_var.set("برش متن انتخاب‌شده انجام نشد.")
        return "break"

    def _paste_token_clipboard(self, _event=None):
        if not self._token_entry_editable():
            return "break"
        entry = self.token_entry
        try:
            value = str(entry.clipboard_get() or "").strip()
        except tk.TclError:
            self.status_var.set("کلیپ‌بورد خالی است یا متن قابل دسترسی نیست.")
            return "break"
        if not value:
            self.status_var.set("متنی برای چسباندن وجود ندارد.")
            return "break"
        # A bot token is a single-line secret; reject accidental multi-line
        # copies instead of silently joining distinct text into a new token.
        if "\n" in value or "\r" in value:
            self.status_var.set("لطفاً فقط خود توکن را در یک خط کپی کنید.")
            return "break"
        try:
            if entry.selection_present():
                entry.delete("sel.first", "sel.last")
            entry.insert(tk.INSERT, value)
            entry.focus_set()
            entry.icursor(tk.END)
            self.status_var.set("توکن در کادر وارد شد؛ برای اعمال تغییرات «ذخیره تنظیمات» را بزنید.")
        except tk.TclError:
            self.status_var.set("چسباندن متن در کادر توکن انجام نشد.")
        return "break"

    def _select_all_token(self, _event=None):
        try:
            self.token_entry.focus_set()
            self.token_entry.selection_range(0, tk.END)
            self.token_entry.icursor(tk.END)
        except tk.TclError:
            pass
        return "break"

    def _show_token_context_menu(self, event):
        try:
            self.token_context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                self.token_context_menu.grab_release()
            except tk.TclError:
                pass
        return "break"

    def _toggle_token_visibility(self, *_args):
        try:
            self.token_entry.configure(show="" if self.reveal_token_var.get() else "•")
        except (AttributeError, tk.TclError):
            pass

    def _build_contacts_page(self):
        section = build_kodkhoda_section(self.content, "کاربران متصل", self.font_family, self.theme_name,
                                         padx=8, pady=4)
        section.pack_configure(fill="both", expand=True)
        bar = self._bar(section.content)
        bar.configure(bg=self.colors["surface"])
        self._button(bar, "بررسی اتصال کاربران", self.sync_contacts, manage=True)
        self._button(bar, "دریافت شماره‌های جدید", self.sync_contacts, manage=True)
        self._button(bar, "تأیید اتصال به پرونده شخص", self.bind_contact_to_party, manage=True)
        self._button(bar, "حذف اتصال", self.unlink_contact, manage=True, neutral=True)
        self.contact_summary_var = tk.StringVar(master=self.frame, value="فهرست اتصال هنوز بارگذاری نشده است.")
        tk.Label(
            section.content, textvariable=self.contact_summary_var,
            font=(self.font_family, 8), anchor="e", justify="right",
            bg=self.colors["surface"], fg=self.colors["muted"], wraplength=950,
        ).pack(fill="x", padx=7, pady=(2, 4))
        self.contacts_hint = tk.Label(section.content, text="", font=(self.font_family, 8), anchor="e",
                                      justify="right", wraplength=950, bg=self.colors["surface"],
                                      fg=self.colors["muted"])
        self.contacts_hint.pack(fill="x", padx=6, pady=(2, 4))
        self.contacts_tree = self._table(section.content, (
            ("linked", "تاریخ اتصال", 150), ("name", "نام در بله", 200),
            ("phone", "شمارهٔ موبایل", 150), ("party", "پروندهٔ متصل", 220),
        ), "BaleContacts", height=12)

    def _build_advanced_recipients_page(self):
        section = build_kodkhoda_section(self.content, "گیرندگان پیشرفته", self.font_family, self.theme_name,
                                         padx=8, pady=4)
        section.pack_configure(fill="both", expand=True)
        tk.Label(
            section.content,
            text="این فهرست برای مدیریت دستی شناسهٔ گفت‌وگو است. اتصال معمول مشتریان از مسیر «کاربران متصل» و دعوت تأییدشده انجام می‌شود.",
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=950,
            bg=self.colors["surface"], fg=self.colors["muted"],
        ).pack(fill="x", padx=7, pady=(4, 5))
        bar = self._bar(section.content)
        bar.configure(bg=self.colors["surface"])
        self._button(bar, "گیرندهٔ جدید", self.add_recipient, manage=True)
        self._button(bar, "ویرایش", self.edit_recipient, manage=True)
        self._button(bar, "فعال یا غیرفعال‌سازی", self.toggle_recipient, manage=True)
        self._button(bar, "حذف", self.delete_recipient, manage=True, neutral=True)
        self.tree = self._table(section.content, (
            ("chat", "شناسهٔ گفت‌وگو", 160), ("status", "وضعیت", 90), ("name", "نام گیرنده", 260),
        ), "BaleRecipients", height=12)

    def _build_events_page(self):
        section = build_kodkhoda_section(self.content, "پیام‌های خودکار رویدادها", self.font_family,
                                         self.theme_name, padx=8, pady=4)
        section.pack_configure(fill="both", expand=True)
        self._build_events(section.content)

    def _build_approvals_page(self):
        section = build_kodkhoda_section(self.content, "تأیید دیجیتال اسناد", self.font_family,
                                         self.theme_name, padx=8, pady=4)
        section.pack_configure(fill="both", expand=True)
        self._build_digital_approvals(section.content)

    def _build_events(self, parent):
        tk.Label(parent, text="با فعال بودن هر مورد، پس از ثبت موفق آن رویداد، پیام جزئیات سند برای شخص مربوط به شمارهٔ "
                              "ثبت‌شده در اطلاعات پایه ارسال می‌شود. شخصی که هنوز شمارهٔ خود را به ربات نداده، در صف "
                              "«در انتظار اتصال شخص» می‌ماند و پس از اتصال ارسال می‌شود.",
                 font=(self.font_family, 8), anchor="e", justify="right", wraplength=900,
                 bg=self.colors["surface"], fg=self.colors["muted"]).pack(fill="x", padx=6, pady=(6, 4))
        self.event_vars = {}
        flags = self.service.get_event_flags(list(EVENTS))
        for event, (title, audience) in EVENTS.items():
            variable = tk.BooleanVar(value=flags.get(event, False))
            self.event_vars[event] = variable
            row = tk.Frame(parent, bg=self.colors["surface"])
            row.pack(fill="x", padx=10, pady=1, anchor="e")
            # The indicator is on the far right; the isolated label sits to its left.
            check = tk.Checkbutton(
                row, text="", variable=variable,
                command=lambda name=event: self._toggle_event(name), bg=self.colors["surface"],
                fg=self.colors["text"], font=(self.font_family, 10), selectcolor=self.colors["surface"],
                activebackground=self.colors["surface"], anchor="e", padx=2, width=2,
            )
            # Pack the indicator first so it remains at the far right edge in RTL.
            check.pack(side="right")
            label = tk.Label(
                row, text=rtl_isolated_text_run("{} (برای {})".format(title, audience)),
                bg=self.colors["surface"], fg=self.colors["text"],
                font=(self.font_family, 10), anchor="e", justify="right",
            )
            label.pack(side="right", fill="x", expand=True, padx=(0, 6))
            label.bind("<Button-1>", lambda _event, check_widget=check: check_widget.invoke())
            if not self.can_manage():
                check.configure(state="disabled")

        # A real send test is exposed only in the explicit isolated live-test
        # build. It never appears in ordinary preview or commercial customer UI.
        if _is_isolated_bale_live_test_allowed():
            self._build_cheque_reminder_test_panel(parent)

    def _build_cheque_reminder_test_panel(self, parent):
        panel = tk.Frame(
            parent, bg=self.colors["surface"], highlightbackground=self.colors["accent"],
            highlightthickness=1,
        )
        panel.pack(fill="x", padx=8, pady=(10, 7))
        tk.Label(
            panel, text="آزمایش ارسال یادآوری سررسید چک (فقط توسعه)",
            bg=self.colors["surface"], fg=self.colors["text"],
            font=(self.font_family, 10, "bold"), anchor="e",
        ).pack(fill="x", padx=10, pady=(8, 2))
        tk.Label(
            panel,
            text=("این آزمایش یک پیام واقعی بله با اطلاعات چک ساختگی، فقط به حساب خودت می‌فرستد. "
                  "گیرنده باید قبلاً از مسیر دعوت امن به پروندهٔ خودت متصل و شماره‌اش در همان پرونده تأیید شده باشد. "
                  "شناسهٔ گفتگو را لازم نیست دستی پیدا یا وارد کنی؛ ربات اطلاع‌رسانی فرستنده است، نه ربات باشگاه."),
            bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=880,
        ).pack(fill="x", padx=10, pady=(0, 7))

        self._cheque_test_target_by_label = {}
        self._cheque_test_send_busy = False
        self._cheque_test_pending_outbox_id = ""
        self.cheque_test_recipient_var = tk.StringVar(master=self.frame, value="")
        self.cheque_test_offset_var = tk.StringVar(master=self.frame, value="۵ روز مانده")
        row = tk.Frame(panel, bg=self.colors["surface"])
        row.pack(fill="x", padx=10, pady=(0, 5))
        tk.Label(row, text="گیرندهٔ آزمایشی", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9, "bold"), anchor="e").pack(side="right", padx=(8, 4))
        self.cheque_test_recipient_combo = ttk.Combobox(
            row, textvariable=self.cheque_test_recipient_var, state="readonly", justify="right",
            values=(), font=(self.font_family, 9), style="RasmeBale.TCombobox",
        )
        self.cheque_test_recipient_combo.pack(side="right", fill="x", expand=True, padx=(0, 8))
        tk.Label(row, text="بازه", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9, "bold"), anchor="e").pack(side="right", padx=(8, 4))
        offset_combo = ttk.Combobox(
            row, textvariable=self.cheque_test_offset_var, state="readonly", justify="right",
            values=("۵ روز مانده", "۳ روز مانده", "۱ روز مانده"),
            width=14, font=(self.font_family, 9), style="RasmeBale.TCombobox",
        )
        offset_combo.pack(side="right", padx=(8, 0))
        self.cheque_test_bot_status_var = tk.StringVar(master=self.frame, value="وضعیت ربات اطلاع‌رسانی: در حال بررسی")
        tk.Label(
            panel, textvariable=self.cheque_test_bot_status_var, bg=self.colors["surface"],
            fg=self.colors["muted"], font=(self.font_family, 8, "bold"), anchor="e", justify="right",
        ).pack(fill="x", padx=10, pady=(0, 5))
        actions = tk.Frame(panel, bg=self.colors["surface"])
        actions.pack(fill="x", padx=10, pady=(2, 5))
        refresh_button = self._button(actions, "بازخوانی کاربران متصل", self.refresh_cheque_test_targets,
                                      manage=True, neutral=True)
        self.cheque_test_send_button = self._button(
            actions, "ارسال آزمایشی یادآوری", self.send_test_cheque_reminder, manage=True,
        )
        self.cheque_test_check_button = self._button(
            actions, "بررسی وضعیت پیام", self.check_cheque_test_send_status, manage=True, neutral=True,
        )
        guide_button = self._button(
            actions, "راهنمای اتصال حساب خودم", self.show_cheque_test_connection_guide,
            manage=True, neutral=True,
        )
        UsersManagementFrame._disable_button(self.cheque_test_check_button)
        self.cheque_test_help_var = tk.StringVar(master=self.frame, value="")
        tk.Label(
            panel, textvariable=self.cheque_test_help_var, bg=self.colors["surface"],
            fg=self.colors["muted"], font=(self.font_family, 8), anchor="e", justify="right",
            wraplength=900,
        ).pack(fill="x", padx=10, pady=(0, 8))
        if not self.can_manage():
            UsersManagementFrame._disable_button(self.cheque_test_send_button)
            UsersManagementFrame._disable_button(self.cheque_test_check_button)
            UsersManagementFrame._disable_button(refresh_button)
        self.refresh_cheque_test_targets()

    def show_cheque_test_connection_guide(self):
        """Show the exact safe steps to bind the developer's own private chat."""
        try:
            settings = self.service.get_settings() or {}
        except Exception:
            settings = {}
        username = str(settings.get("bot_username") or "").strip().lstrip("@")
        bot_line = "نام کاربری ربات اطلاع‌رسانی: @{}\n\n".format(username) if username else (
            "نام کاربری ربات هنوز ثبت نشده؛ ابتدا اتصال ربات اطلاع‌رسانی را در همین صفحه تکمیل کن.\n\n"
        )
        guide = (
            bot_line +
            "۱) در «مدیریت اشخاص» یک پروندهٔ آزمایشی با شمارهٔ موبایل خودت باز کن؛ شماره باید با درگاه مرکزی سفیر گروه تجاری الماس تأیید شده باشد.\n"
            "۲) همان پرونده را ذخیره کن و دکمهٔ «دعوت به ربات اطلاع‌رسانی» را بزن. کد دعوت ۸ رقمی مخصوص همان پرونده صادر می‌شود؛ اگر ارسال خودکار دعوت انجام نشد، متن آمادهٔ دعوت در کلیپ‌بورد قرار می‌گیرد.\n"
            "۳) لینک ربات داخل دعوت را در برنامهٔ بله باز کن، «شروع» را بزن و کد ۸ رقمی را در گفتگوی خصوصی ربات بفرست.\n"
            "۴) وقتی ربات درخواست کرد، فقط از دکمهٔ «اشتراک‌گذاری شمارهٔ من» استفاده کن و شمارهٔ خودت را به‌عنوان مخاطب خودت بفرست.\n"
            "۵) به «تنظیمات پیام‌رسان بله ← کاربران متصل» برو و «بررسی اتصال کاربران» را اجرا کن.\n"
            "۶) به این بخش برگرد، «بازخوانی کاربران متصل» را بزن، شمارهٔ ماسک‌شدهٔ خودت را انتخاب کن و پیام آزمایشی را بفرست.\n\n"
            "شناسهٔ گفتگو را دستی وارد نکن. این تست از توکن ربات اطلاع‌رسانی استفاده می‌کند؛ توکن باشگاه و توکن مرکزی OTP در ارسال پیام آزمایشی استفاده نمی‌شوند."
        )
        messagebox.showinfo("راهنمای اتصال حساب آزمایشی", guide, parent=self.frame)

    def refresh_cheque_test_targets(self):
        """Reload only verified, party-bound private contacts; never show chat IDs."""
        if not hasattr(self, "cheque_test_recipient_combo"):
            return
        try:
            settings = self.service.get_settings() or {}
            sending_enabled = bool(self.service.is_sending_enabled())
            username = str(settings.get("bot_username") or "").strip().lstrip("@")
            bot_name = "@{}".format(username) if username else "نامشخص"
            bot_state = "فعال و دارای توکن" if sending_enabled else (
                "غیرفعال یا فاقد توکن معتبر"
            )
            self.cheque_test_bot_status_var.set(
                "ربات فرستنده: {}  |  وضعیت: {}  |  فرستنده فقط ربات اطلاع‌رسانی است".format(bot_name, bot_state)
            )
            targets = _verified_cheque_test_targets(self.service, self.party_service)
        except Exception as exc:
            self._cheque_test_target_by_label = {}
            self.cheque_test_recipient_combo.configure(values=())
            self.cheque_test_recipient_var.set("")
            self.cheque_test_help_var.set("فهرست کاربران متصل خوانده نشد: {}".format(short_text(exc, 180)))
            if self.can_manage():
                self.cheque_test_send_button.set_enabled(False)
            _write_bale_ui_diagnostic("بازخوانی گیرندگان آزمایش یادآوری چک", type(exc), exc, exc.__traceback__)
            return
        mapping = {}
        values = []
        for target in targets:
            label = target["label"]
            if label in mapping:
                label = "{} — {}".format(label, to_persian_digits(str(len(values) + 1)))
            mapping[label] = target["party_id"]
            values.append(label)
        self._cheque_test_target_by_label = mapping
        self.cheque_test_recipient_combo.configure(values=values)
        # Never preselect a party. The developer must explicitly choose their own account.
        self.cheque_test_recipient_var.set("")
        if targets:
            if sending_enabled:
                self.cheque_test_help_var.set(
                    "{} حساب متصل با شمارهٔ منطبق پیدا شد. فقط حساب خودت را انتخاب کن؛ "
                    "شماره به‌صورت ماسک‌شده نمایش داده می‌شود. برای ارسال، حساب شخصی خودت باید در بله گفتگوی خصوصی ربات را شروع کرده باشد.".format(
                        to_persian_digits(len(targets)))
                )
            else:
                self.cheque_test_help_var.set(
                    "حساب متصل پیدا شد، اما ربات اطلاع‌رسانی هنوز آمادهٔ ارسال نیست. در صفحهٔ اتصال، "
                    "توکن ربات اطلاع‌رسانی را بررسی و اتصال را تأیید کن؛ توکن ربات باشگاه جایگزین آن نیست."
                )
            if self.can_manage():
                self.cheque_test_send_button.set_enabled(sending_enabled)
        else:
            self.cheque_test_help_var.set(
                "هنوز حساب آزمایشیِ متصل پیدا نشده است. برای راه‌اندازی فقط حساب خودت را متصل کن: "
                "۱) در مدیریت اشخاص، پرونده‌ای با شمارهٔ موبایل خودت باز کن و در صورت نیاز شماره را با رمز مرکزی سفیر تأیید کن. "
                "۲) دکمهٔ «دعوت به ربات اطلاع‌رسانی» را بزن. ۳) لینک ربات را در بله باز کن، «شروع» را بزن و کد دعوت ۸ رقمی را بفرست. "
                "۴) دکمهٔ «اشتراک‌گذاری شمارهٔ من» را بزن. ۵) در تنظیمات بله ← کاربران متصل، «بررسی اتصال کاربران» را اجرا کن؛ "
                "سپس این فهرست را بازخوانی کن. فقط پرونده‌ای نمایش داده می‌شود که شمارهٔ تأییدشده و گفت‌وگوی خصوصی آن دقیقاً با هم منطبق باشند. "
                "شناسهٔ گفتگو را دستی وارد نکن."
            )
            if self.can_manage():
                self.cheque_test_send_button.set_enabled(False)

    def send_test_cheque_reminder(self):
        """Send a synthetic cheque reminder only to a selected, verified test party."""
        if not _is_isolated_bale_live_test_allowed():
            messagebox.showwarning("آزمایش یادآوری چک", "ارسال آزمایشی فقط در اجرای زندهٔ ایزولهٔ توسعه فعال است.",
                                   parent=self.frame)
            return
        if not self.can_manage():
            return
        try:
            if not self.service.is_sending_enabled():
                messagebox.showwarning(
                    "آزمایش یادآوری چک",
                    "ربات اطلاع‌رسانی آمادهٔ ارسال نیست. در صفحهٔ «اتصال ربات» فعال‌بودن ماژول، توکن معتبر و نتیجهٔ آزمایش اتصال را بررسی کن. توکن ربات باشگاه یا توکن مرکزی سفیر برای این ارسال استفاده نمی‌شود.",
                    parent=self.frame,
                )
                self.refresh_cheque_test_targets()
                return
        except Exception as exc:
            self._error("بررسی آمادگی ربات اطلاع‌رسانی", exc)
            return
        if getattr(self, "_cheque_test_send_busy", False):
            messagebox.showinfo(
                "آزمایش یادآوری چک",
                "پیام آزمایشی قبلی هنوز تعیین تکلیف نشده است؛ ابتدا «بررسی وضعیت پیام» را بزن.",
                parent=self.frame,
            )
            return
        label = str(self.cheque_test_recipient_var.get() or "") if hasattr(self, "cheque_test_recipient_var") else ""
        party_id = getattr(self, "_cheque_test_target_by_label", {}).get(label, "")
        if not party_id:
            messagebox.showinfo("آزمایش یادآوری چک", "ابتدا حساب آزمایشی خودت را از فهرست کاربران متصل انتخاب کن.",
                                parent=self.frame)
            return
        settings = self.service.get_settings()
        if not settings.get("enabled") or not settings.get("has_token"):
            messagebox.showwarning(
                "آزمایش یادآوری چک",
                "ربات اطلاع‌رسانی فعال نیست یا توکن آن ذخیره نشده است. ابتدا اتصال همین ربات را بررسی کن.",
                parent=self.frame,
            )
            return
        if self.party_service is None:
            messagebox.showwarning("آزمایش یادآوری چک", "سرویس اطلاعات طرف‌حساب در دسترس نیست.", parent=self.frame)
            return
        party = self.party_service.get_party(party_id)
        if not party:
            messagebox.showwarning("آزمایش یادآوری چک", "پروندهٔ انتخاب‌شده دیگر وجود ندارد؛ فهرست را بازخوانی کن.",
                                   parent=self.frame)
            self.refresh_cheque_test_targets()
            return
        if normalize_phone(party.get("mobile")) == "":
            messagebox.showwarning("آزمایش یادآوری چک", "برای این طرف‌حساب شمارهٔ موبایل معتبری ثبت نشده است.",
                                   parent=self.frame)
            return
        if not self.service.is_party_phone_linked(party_id, party.get("mobile")):
            messagebox.showwarning(
                "آزمایش یادآوری چک",
                "اتصال این شماره به همین پرونده معتبر نیست یا تغییر کرده است. فهرست را بازخوانی و اتصال را دوباره بررسی کن.",
                parent=self.frame,
            )
            self.refresh_cheque_test_targets()
            return

        offsets = {"۵ روز مانده": 5, "۳ روز مانده": 3, "۱ روز مانده": 1}
        offset = offsets.get(str(self.cheque_test_offset_var.get() or ""))
        if offset not in (5, 3, 1):
            messagebox.showwarning("آزمایش یادآوری چک", "یکی از بازه‌های ۵، ۳ یا ۱ روز را انتخاب کن.", parent=self.frame)
            return
        from datetime import date, timedelta
        due = date.today() + timedelta(days=offset)
        sample = {
            "id": "DEVELOPMENT-TEST-CHEQUE", "direction": "received", "status": "received",
            "cheque_number": "آزمایشی-۰۰۱", "bank_name": "ملت", "amount_minor": 125000000,
            "currency_code": "IRT", "due_date": due.isoformat(),
            "party_name_snapshot": party.get("display_name") or "گیرندهٔ آزمایشی",
        }
        message_text = compose_cheque_due_reminder(
            sample, offset, party_name=party.get("display_name") or "گیرندهٔ آزمایشی", is_test=True,
        )
        masked_phone = _mask_bale_phone(party.get("mobile"))
        if not ask_yes_no(
            "ارسال واقعی پیام آزمایشی",
            "پیام واقعی بله با اطلاعات چک ساختگی به این حساب ارسال می‌شود:\n\n{}\nشماره: {}\n\n"
            "فقط در صورتی ادامه بده که این حساب متعلق به خودت باشد.".format(
                party.get("display_name") or "طرف‌حساب آزمایشی", masked_phone),
            parent=self.frame,
        ):
            return

        event_key = "dev-cheque-reminder-test:{}:{}".format(party_id, uuid.uuid4().hex)
        try:
            queued = self.service.enqueue_for_linked_party_once(
                party, event_key, message_text, category="test", actor=self.actor_name,
            )
        except Exception as exc:
            self._error("ثبت پیام آزمایشی یادآوری چک", exc)
            return
        if not queued.get("queued") or not queued.get("outbox_id"):
            if queued.get("status") == "not_linked":
                messagebox.showwarning(
                    "آزمایش یادآوری چک",
                    "اتصال تأییدشده برای این شماره پیدا نشد. در گفت‌وگوی خصوصی ربات، Start و فرایند اتصال شماره را کامل کن.",
                    parent=self.frame,
                )
                self.refresh_cheque_test_targets()
            else:
                messagebox.showwarning("آزمایش یادآوری چک", "پیام در صف قرار نگرفت: {}".format(
                    queued.get("status") or "وضعیت نامشخص"), parent=self.frame)
            return

        outbox_id = str(queued["outbox_id"])
        self._cheque_test_send_busy = True
        self._cheque_test_pending_outbox_id = outbox_id
        self.status_var.set("پیام آزمایشی در صف قرار گرفت؛ در حال ارسال از ربات اطلاع‌رسانی...")
        self.cheque_test_send_button.set_enabled(False)
        self.cheque_test_check_button.set_enabled(True)

        def work():
            deadline = time.monotonic() + 35.0
            last_result = {}
            last_item = {}
            while time.monotonic() < deadline:
                # The shared headless worker may own the outbox file lock. A busy
                # result is not a send failure; let that worker finish the same item.
                last_result = dict(self.service.process_outbox(
                    item_ids=[outbox_id], sync_updates=False,
                ) or {})
                rows = self.service.list_outbox(limit=500)
                last_item = dict(next((row for row in rows if str(row.get("id") or "") == outbox_id), {}) or {})
                status = str(last_item.get("status") or "")
                if status in (STATUS_SENT, STATUS_FAILED, STATUS_CANCELLED):
                    return {"result": last_result, "item": last_item, "timed_out": False}
                time.sleep(0.8)
            return {"result": last_result, "item": last_item, "timed_out": True}

        def done(value, error):
            if error:
                self._cheque_test_send_busy = False
                self._cheque_test_pending_outbox_id = ""
                try:
                    self.cheque_test_send_button.set_enabled(bool(self.can_manage()))
                    self.cheque_test_check_button.set_enabled(False)
                except tk.TclError:
                    pass
                self.status_var.set("آزمایش ارسال ناموفق بود؛ جزئیات فنی ثبت شد.")
                self._error("ارسال آزمایشی یادآوری چک", error)
                return
            value = dict(value or {})
            result = dict(value.get("result") or {})
            item = dict(value.get("item") or {})
            status = str(item.get("status") or "")
            if status == STATUS_SENT or int(result.get("sent") or 0) > 0:
                self._cheque_test_send_busy = False
                self._cheque_test_pending_outbox_id = ""
                self.cheque_test_send_button.set_enabled(bool(self.can_manage()))
                self.cheque_test_check_button.set_enabled(False)
                detail = "پیام آزمایشی با موفقیت ارسال شد. صندوق بلهٔ حساب انتخاب‌شده را بررسی کن."
                self.status_var.set(detail)
                messagebox.showinfo("آزمایش یادآوری چک", detail, parent=self.frame)
            elif status in (STATUS_FAILED, STATUS_CANCELLED):
                self._cheque_test_send_busy = False
                self._cheque_test_pending_outbox_id = ""
                self.cheque_test_send_button.set_enabled(bool(self.can_manage()))
                self.cheque_test_check_button.set_enabled(False)
                error_text = short_text(item.get("last_error") or "پاسخ قطعی از بله دریافت نشد.", 220)
                detail = "ارسال آزمایشی ناموفق شد. وضعیت صف: {}\nعلت ثبت‌شده: {}".format(
                    STATUS_TITLES.get(status, status or "نامشخص"), error_text)
                self.status_var.set("ارسال آزمایشی ناموفق بود؛ علت در گزارش نمایش داده شد.")
                messagebox.showwarning("آزمایش یادآوری چک", detail, parent=self.frame)
            elif value.get("timed_out") or result.get("busy"):
                detail = ("پیام آزمایشی در صف ربات اطلاع‌رسانی باقی مانده است؛ Worker در این ۳۵ ثانیه فرصت آزاد پیدا نکرد. "
                          "برنامه را باز نگه دار و در «صف پیام‌های خروجی» وضعیت همین پیام را بررسی کن. "
                          "تا تعیین تکلیف این پیام، دوباره ارسال نزن.")
                self.status_var.set("پیام آزمایشی در صف است؛ هنوز ارسال آن تأیید نشده.")
                messagebox.showinfo("آزمایش یادآوری چک", detail, parent=self.frame)
            else:
                error_text = short_text(item.get("last_error") or "پاسخ قطعی از بله دریافت نشد.", 220)
                detail = "ارسال آزمایشی تأیید نشد. وضعیت صف: {}\nعلت ثبت‌شده: {}".format(
                    STATUS_TITLES.get(status, status or "نامشخص"), error_text)
                self._cheque_test_send_busy = False
                self._cheque_test_pending_outbox_id = ""
                self.cheque_test_send_button.set_enabled(bool(self.can_manage()))
                self.cheque_test_check_button.set_enabled(False)
                self.status_var.set("ارسال آزمایشی ناموفق بود؛ علت در گزارش نمایش داده شد.")
                messagebox.showwarning("آزمایش یادآوری چک", detail, parent=self.frame)

        run_async(self.frame, work, done)

    def check_cheque_test_send_status(self):
        """Refresh the exact test outbox item without creating another message."""
        outbox_id = str(getattr(self, "_cheque_test_pending_outbox_id", "") or "")
        if not outbox_id:
            self.status_var.set("پیام آزمایشیِ درانتظار برای بررسی وجود ندارد.")
            return
        try:
            rows = self.service.list_outbox(limit=500)
            item = next((row for row in rows if str(row.get("id") or "") == outbox_id), None)
        except Exception as exc:
            self._error("بررسی وضعیت پیام آزمایشی", exc)
            return
        if not item:
            self.status_var.set("رکورد پیام در صف پیدا نشد؛ گزارش خروجی را بررسی کن.")
            return
        status = str(item.get("status") or "")
        if status == STATUS_SENT:
            self._cheque_test_send_busy = False
            self._cheque_test_pending_outbox_id = ""
            self.cheque_test_send_button.set_enabled(bool(self.can_manage()))
            self.cheque_test_check_button.set_enabled(False)
            detail = "پیام آزمایشی ارسال شده است؛ صندوق بلهٔ حساب خودت را بررسی کن."
            self.status_var.set(detail)
            messagebox.showinfo("وضعیت پیام آزمایشی", detail, parent=self.frame)
        elif status in (STATUS_FAILED, STATUS_CANCELLED):
            self._cheque_test_send_busy = False
            self._cheque_test_pending_outbox_id = ""
            self.cheque_test_send_button.set_enabled(bool(self.can_manage()))
            self.cheque_test_check_button.set_enabled(False)
            detail = "ارسال پیام ناموفق شد: {}".format(short_text(item.get("last_error") or status, 220))
            self.status_var.set(detail)
            messagebox.showwarning("وضعیت پیام آزمایشی", detail, parent=self.frame)
        else:
            self.status_var.set("پیام هنوز در صف است؛ تا تعیین تکلیف، پیام آزمایشی دیگری نفرست.")

    def _toggle_event(self, event):
        self.service.set_event_flag(event, self.event_vars[event].get())
        self.status_var.set("تنظیم پیام خودکار ذخیره شد.")

    def _build_digital_approvals(self, parent):
        tk.Label(
            parent,
            text=("در این بخش، مشتری یا صاحب بار از طریق حساب بلهٔ متصل خود، نسخه مشخصی از سند را بررسی و "
                  "تأیید می‌کند یا مغایرت ثبت می‌کند. این تأییدیه جایگزین سند حسابداری، رسید بانکی یا امضای "
                  "الکترونیکی قانونی نیست و به‌تنهایی موجودی، بدهی یا وضعیت مالی را تغییر نمی‌دهد."),
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=950,
            bg=self.colors["surface"], fg=self.colors["muted"],
        ).pack(fill="x", padx=8, pady=(7, 5))
        self.approval_vars = {
            "enabled": tk.BooleanVar(value=False),
            "consignment_owner": tk.BooleanVar(value=False),
            "sales_invoice_customer": tk.BooleanVar(value=False),
            "sales_delivery_customer": tk.BooleanVar(value=False),
            "sales_proforma_customer": tk.BooleanVar(value=False),
        }
        _build_rtl_checkbox(parent, "فعال‌سازی سامانه تأیید دیجیتال", self.approval_vars["enabled"],
                            self.font_family, self.colors, font_size=10)
        tk.Label(parent, text="نوع تأییدیه‌هایی که برای اشخاص ارسال می‌شوند", bg=self.colors["surface"],
                 fg=self.colors["text"], font=(self.font_family, 9, "bold"), anchor="e").pack(
                     fill="x", padx=8, pady=(6, 2))
        approval_titles = (
            ("consignment_owner", "تأیید صاحب بار برای وزن، تعداد، بسته‌بندی و شرایط محموله"),
            ("sales_invoice_customer", "تأیید مشتری برای اقلام، مقدار، قیمت و شرایط فاکتور فروش"),
            ("sales_delivery_customer", "تأیید مشتری برای دریافت اقلام و مقدار تحویل‌شده در رسید تحویل"),
            ("sales_proforma_customer", "پذیرش مشتری برای اقلام، قیمت و شرایط پیش‌فاکتور فروش"),
        )
        for key, title in approval_titles:
            _build_rtl_checkbox(parent, title, self.approval_vars[key], self.font_family,
                                self.colors, font_size=9)
        actions = self._bar(parent)
        actions.configure(bg=self.colors["surface"])
        self._button(actions, "ذخیره تنظیمات تأیید", self.save_approval_settings, manage=True)
        self._button(actions, "ارسال پیام اصلاحی به مخاطب", self.send_approval_correction, manage=True)
        self._button(actions, "جزئیات سابقه انتخاب‌شده", self.show_approval_detail, manage=True, neutral=True)
        self._button(actions, "به‌روزرسانی سوابق", self.reload_approval_history, neutral=True)
        self.approval_hint_var = tk.StringVar(master=self.frame, value="")
        tk.Label(parent, textvariable=self.approval_hint_var, bg=self.colors["surface"],
                 fg=self.colors["muted"], font=(self.font_family, 8), anchor="e", justify="right").pack(
                     fill="x", padx=8, pady=(2, 5))
        self.approvals_tree = self._table(parent, (
            ("time", "زمان درخواست / پاسخ", 155), ("status", "نتیجه", 120),
            ("party", "شخص", 160), ("document", "سند", 255),
            ("type", "نوع تأیید", 160), ("note", "خلاصه مغایرت", 245),
            ("id", "شناسه تأیید", 190),
        ), "BaleApprovals", height=5)
        self.approvals_tree.bind("<Double-1>", self.show_approval_detail)
        self.approval_history_by_id = {}

    def save_approval_settings(self):
        if not self.can_manage():
            return
        values = {key: bool(var.get()) for key, var in self.approval_vars.items()}
        if values["enabled"] and not any(values[key] for key in values if key != "enabled"):
            messagebox.showinfo("تأیید دیجیتال", "حداقل یک نوع تأییدیه را انتخاب کنید.", parent=self.frame)
            return
        try:
            self.service.save_approval_settings(values)
        except Exception as exc:
            self._error("ذخیره تنظیمات تأیید دیجیتال", exc)
            return
        self.approval_hint_var.set("تنظیمات تأیید دیجیتال ذخیره شد. درخواست‌ها فقط برای نسخه مشخص سند معتبر هستند.")
        self.reload_approval_history()

    def reload_approval_history(self):
        if not hasattr(self, "approvals_tree"):
            return
        rows = self.service.list_approvals(limit=100)
        titles = {"consignment": "محموله / صاحب بار", "sales_invoice": "فاکتور فروش",
                  "sales_delivery": "رسید تحویل", "sales_proforma": "پیش‌فاکتور"}
        statuses = {"pending": "در انتظار پاسخ", "awaiting_contact": "در انتظار اتصال شخص",
                    "accepted": "تأییدشده", "awaiting_note": "در انتظار توضیح مغایرت",
                    "disputed": "مغایرت ثبت‌شده", "expired": "منقضی‌شده",
                    "send_failed": "ارسال ناموفق", "cancelled": "لغوشده"}
        self.approvals_tree.delete(*self.approvals_tree.get_children())
        self.approval_history_by_id = {str(row.get("id")): row for row in rows}
        for row in rows:
            response_time = row.get("responded_at") or row.get("sent_at") or row.get("created_at")
            document = rtl_isolated_text_run("{} / {}".format(
                titles.get(row.get("document_type"), row.get("document_type")),
                to_persian_digits(row.get("document_no") or "—")))
            # Isolate embedded prices, dates, and Latin tokens at display time.
            # This fixes mixed RTL/LTR ordering without changing the saved response.
            # Normalize digits before adding LRM boundaries. This order matters
            # in Classic Windows/Tk: later digit replacement inside a marked
            # run could make the mixed Persian-number sentence render out of order.
            note_text = to_persian_digits(short_text(row.get("response_note") or "—", 64))
            note = rtl_isolated_text_run(note_text)
            status_title = statuses.get(row.get("status"), row.get("status"))
            if row.get("request_kind") == "revision":
                status_title = "نسخه اصلاحی | {}".format(status_title)
            insert_kodkhoda_row(self.approvals_tree, "", "end", iid=row["id"], values=(
                rtl_isolated_text_run(_persian_datetime(response_time)),
                rtl_isolated_text_run(status_title),
                rtl_isolated_text_run(row.get("party_name") or "—"), document,
                rtl_isolated_text_run(titles.get(row.get("document_type"), "—")),
                note, row.get("id", "")[:16].upper()))
        if hasattr(self, "approval_hint_var"):
            self.approval_hint_var.set("تعداد سوابق تأیید دیجیتال: {}".format(to_persian_digits(len(rows))))

    def show_approval_detail(self, _event=None):
        """Show readable business details first; keep raw identifiers/JSON in a separate technical view."""
        if not self.can_manage():
            return
        selection = self.approvals_tree.selection() if hasattr(self, "approvals_tree") else ()
        if not selection:
            messagebox.showinfo("جزئیات تأیید دیجیتال", "ابتدا یک سابقه را انتخاب کنید.", parent=self.frame)
            return
        row = self.approval_history_by_id.get(str(selection[0]))
        if not row:
            self.reload_approval_history()
            return

        type_titles = {
            "consignment": "تأیید صاحب بار / محموله",
            "sales_invoice": "تأیید فاکتور فروش توسط مشتری",
            "sales_delivery": "تأیید دریافت کالا توسط مشتری",
            "sales_proforma": "پذیرش پیش‌فاکتور توسط مشتری",
        }
        status_titles = {
            "pending": "در انتظار پاسخ", "awaiting_contact": "در انتظار اتصال شخص",
            "accepted": "تأییدشده", "awaiting_note": "در انتظار توضیح مغایرت",
            "disputed": "مغایرت ثبت‌شده", "expired": "منقضی‌شده",
            "send_failed": "ارسال ناموفق", "cancelled": "لغوشده",
        }
        request_kind_title = "نسخه اصلاح‌شده" if row.get("request_kind") == "revision" else "درخواست اولیه"
        try:
            snapshot = row.get("document_snapshot") or {}
            if isinstance(snapshot, str):
                snapshot = json.loads(snapshot)
            snapshot_text = json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True, default=str)
        except Exception:
            snapshot_text = str(row.get("document_snapshot") or "—")

        try:
            followups = self.service.list_approval_followups(approval_id=row.get("id"), limit=50)
            revisions = self.service.list_approval_revisions(row.get("id"), limit=50)
            notifications = self.service.list_approval_notifications(approval_id=row.get("id"), limit=50)
        except Exception:
            followups, revisions, notifications = [], [], []

        # First view: explain what the customer did, without overwhelming the user with raw DB values.
        summary_lines = [
            "نوع تأیید: {}".format(type_titles.get(row.get("document_type"), row.get("document_type") or "—")),
            "وضعیت: {}".format(status_titles.get(row.get("status"), row.get("status") or "—")),
            "شماره سند: {}".format(row.get("document_no") or "—"),
            "شخص: {}".format(row.get("party_name") or "—"),
            "نام نمایشی حساب بله: {}".format(row.get("callback_user_name") or "—"),
            "زمان درخواست: {}".format(_persian_datetime(row.get("created_at"))),
            "زمان ارسال: {}".format(_persian_datetime(row.get("sent_at"))),
            "زمان پاسخ: {}".format(_persian_datetime(row.get("responded_at"))),
            "نوع درخواست: {}".format(request_kind_title),
            "", "متن درخواست ارسالی:", str(row.get("request_text") or "—"),
            "", "شرح مغایرت / پاسخ مشتری:", str(row.get("response_note") or "ثبت نشده"),
        ]
        summary_lines.append("\nپیام‌های اصلاحی و تکمیلی:")
        if followups:
            for item in reversed(followups):
                summary_lines.extend((
                    "زمان: {} | وضعیت ارسال: {}".format(
                        _persian_datetime(item.get("sent_at") or item.get("created_at")),
                        "ارسال‌شده" if item.get("status") == "sent" else item.get("status") or "—"),
                    str(item.get("message_text") or "—"),
                ))
        else:
            summary_lines.append("پیام اصلاحی جداگانه‌ای ثبت نشده است.")
        summary_lines.append("\nپیام‌های خودکار نتیجه:")
        if notifications:
            notice_titles = {
                "accepted": "اعلام ثبت تأیید مخاطب",
                "proforma_converted": "اعلام تبدیل پیش‌فاکتور و ثبت سفارش",
            }
            for item in reversed(notifications):
                summary_lines.extend((
                    "{} | {} | وضعیت ارسال: {}".format(
                        notice_titles.get(item.get("notification_kind"), "پیام خودکار"),
                        _persian_datetime(item.get("sent_at") or item.get("created_at")),
                        "ارسال‌شده" if item.get("status") == "sent" else item.get("status") or "—"),
                    str(item.get("message_text") or "—"),
                ))
        else:
            summary_lines.append("پیام خودکار نتیجه‌ای برای این سابقه ثبت نشده است.")
        summary_lines.append("\nنسخه‌های اصلاح‌شده یا درخواست‌های بعدی:")
        if revisions:
            for item in reversed(revisions):
                summary_lines.append("{} | {}".format(
                    item.get("document_no") or "—",
                    status_titles.get(item.get("status"), item.get("status") or "نامشخص")))
        else:
            summary_lines.append("نسخه اصلاح‌شده‌ای به این سابقه متصل نشده است.")

        dialog = _Dialog(self.frame, "جزئیات تأیید دیجیتال", self.font_family, self.theme_name, width=790)
        try:
            dialog.window.resizable(True, True)
            dialog.window.geometry("790x650")
        except Exception:
            pass
        text_host = tk.Frame(dialog.body, bg=self.colors["surface"])
        text_host.pack(fill="both", expand=True, pady=(4, 8))
        vertical = ttk.Scrollbar(text_host, orient="vertical")
        text = tk.Text(
            text_host, height=24, wrap="word", font=(self.font_family, 9),
            bg=self.colors["surface"], fg=self.colors["text"], relief="flat",
            highlightthickness=1, highlightbackground=self.colors["border"],
            yscrollcommand=vertical.set,
        )
        vertical.configure(command=text.yview)
        vertical.pack(side="left", fill="y")
        text.pack(side="right", fill="both", expand=True)
        # Apply the shared display-direction rule line by line after Persian
        # digit normalization. It affects rendering only; stored source records
        # and exports continue to use their original logical text.
        summary_display = "\n".join(
            rtl_isolated_text_run(to_persian_digits(line)) if line else ""
            for line in summary_lines
        )
        text.insert("1.0", summary_display)
        text.tag_configure("rtl", justify="right", lmargin1=6, lmargin2=6, rmargin=6, spacing1=2, spacing3=3)
        text.tag_add("rtl", "1.0", "end")
        text.configure(state="disabled")

        def show_technical_details():
            technical_lines = [
                "مشخصات فنی سابقه تأیید دیجیتال",
                "شناسه تأیید: RK-ACK-{}".format(str(row.get("id") or "")[:16].upper()),
                "شناسه داخلی رکورد: {}".format(row.get("id") or "—"),
                "شناسه شخص: {}".format(row.get("party_id") or "—"),
                "شناسه داخلی سند: {}".format(row.get("document_id") or "—"),
                "اثر انگشت نسخه (SHA-256): {}".format(row.get("document_hash") or "—"),
                "شناسه درخواست والد: {}".format(row.get("parent_approval_id") or "—"),
                "نوع درخواست در پایگاه داده: {}".format(row.get("request_kind") or "initial"),
                "وضعیت داخلی: {}".format(row.get("status") or "—"),
                "", "نسخه ساختاریافته سند (JSON):", snapshot_text,
            ]
            tech_dialog = _Dialog(dialog.window, "مشخصات فنی تأیید دیجیتال", self.font_family, self.theme_name, width=820)
            try:
                tech_dialog.window.resizable(True, True)
                tech_dialog.window.geometry("820x600")
            except Exception:
                pass
            tech_host = tk.Frame(tech_dialog.body, bg=self.colors["surface"])
            tech_host.pack(fill="both", expand=True, pady=(4, 8))
            tech_scroll = ttk.Scrollbar(tech_host, orient="vertical")
            tech_text = tk.Text(
                tech_host, height=24, wrap="word", font=(self.font_family, 9),
                bg=self.colors["surface"], fg=self.colors["text"], relief="flat",
                highlightthickness=1, highlightbackground=self.colors["border"],
                yscrollcommand=tech_scroll.set,
            )
            tech_scroll.configure(command=tech_text.yview)
            tech_scroll.pack(side="left", fill="y")
            tech_text.pack(side="right", fill="both", expand=True)
            json_start = technical_lines.index("نسخه ساختاریافته سند (JSON):")
            technical_display_lines = [
                rtl_isolated_text_run(to_persian_digits(line)) if line else ""
                for line in technical_lines[:json_start + 1]
            ] + technical_lines[json_start + 1:]
            tech_text.insert("1.0", "\n".join(technical_display_lines))
            tech_text.tag_configure("rtl", justify="right", lmargin1=6, lmargin2=6, rmargin=6)
            tech_text.tag_add("rtl", "1.0", "end")
            tech_text.configure(state="disabled")
            tech_dialog.buttons("بستن", tech_dialog.close)
            tech_dialog.show()

        dialog.buttons("نمایش مشخصات فنی", show_technical_details)
        dialog.show()

    def send_approval_correction(self):
        """Send a message to the same contact after an acceptance or a recorded dispute."""
        if not self.can_manage():
            return
        selection = self.approvals_tree.selection() if hasattr(self, "approvals_tree") else ()
        if not selection:
            messagebox.showinfo("پیام اصلاحی", "ابتدا سابقه تأیید یا مغایرت را انتخاب کنید.", parent=self.frame)
            return
        row = self.approval_history_by_id.get(str(selection[0]))
        if not row:
            self.reload_approval_history()
            return
        if row.get("status") not in ("accepted", "disputed"):
            messagebox.showinfo(
                "پیام اصلاحی", "پیام اصلاحی فقط پس از تأیید مخاطب یا ثبت مغایرت قابل ارسال است.",
                parent=self.frame,
            )
            return

        dialog = _Dialog(self.frame, "ارسال پیام اصلاحی به مخاطب", self.font_family, self.theme_name, width=720)
        tk.Label(
            dialog.body,
            text=("پیام به همان شخص و همان اتصال امن بله ارسال می‌شود. پیام تکمیلی، تأیید قبلی را تغییر نمی‌دهد. "
                  "اگر اطلاعات سند اصلاح شده است، نسخه فعلی سند را برای تأیید مجدد بفرستید؛ نسخه و پاسخ قبلی محفوظ می‌ماند."),
            bg=self.colors["surface"], fg=self.colors["muted"], font=(self.font_family, 9),
            anchor="e", justify="right", wraplength=680,
        ).pack(fill="x", pady=(0, 8))
        dialog.caption("متن پیام یا شرح اصلاح")
        message_editor_shell, message_box = _build_bale_message_editor(
            dialog.body, self.font_family, self.colors, height=9,
        )
        message_editor_shell.pack(fill="both", expand=True, pady=(0, 8))
        button_row = tk.Frame(dialog.window, bg=self.colors["surface"])
        button_row.pack(fill="x", padx=16, pady=(4, 14))

        def finish_send(kind):
            message_text = message_box.get("1.0", "end").strip()
            if not message_text:
                messagebox.showinfo("پیام اصلاحی", "متن پیام را وارد کنید.", parent=dialog.window)
                return
            try:
                if kind == "revision":
                    request_args = self._prepare_approval_revision(row, message_text)
                    work = lambda: self.service.send_approval_request(**request_args)
                else:
                    work = lambda: self.service.send_approval_followup(
                        row.get("id"), message_text, actor=self.actor_name, message_kind="correction")
            except Exception as exc:
                messagebox.showerror("آماده‌سازی پیام اصلاحی", str(exc), parent=dialog.window)
                return
            dialog.close()
            self.status_var.set("در حال ارسال پیام اصلاحی به مخاطب در بله...")

            def done(value, error):
                if error:
                    self.status_var.set("ارسال پیام اصلاحی ناموفق بود.")
                    self._error("ارسال پیام اصلاحی", error)
                    return
                self.reload_approval_history()
                if isinstance(value, dict) and value.get("request_kind") == "revision":
                    if value.get("status") == "accepted":
                        detail = "این نسخه اصلاح‌شده قبلاً برای مخاطب ارسال و تأیید شده است؛ درخواست تکراری ساخته نشد."
                    elif value.get("status") == "pending":
                        detail = "درخواست تأیید نسخه اصلاح‌شده برای همان مخاطب ارسال شد. پاسخ قبلی محفوظ است."
                    elif value.get("status") == "send_failed":
                        detail = "درخواست نسخه اصلاح‌شده ثبت شد، اما ارسال آن ناموفق بود. جزئیات را در سوابق بررسی کنید."
                    else:
                        detail = "درخواست نسخه اصلاح‌شده ثبت شد؛ وضعیت فعلی: {}".format(value.get("status") or "نامشخص")
                else:
                    detail = "پیام تکمیلی برای همان مخاطب ارسال شد؛ تأیید یا مغایرت قبلی تغییر نکرد."
                self.status_var.set(detail)
                messagebox.showinfo("پیام اصلاحی", detail, parent=self.frame)

            run_async(self.frame, work, done)

        build_rtl_caption_button(
            button_row, "ارسال پیام تکمیلی", lambda: finish_send("message"), self.font_family, 9,
            bg=self.colors["accent"],
        ).pack(side="right", padx=(0, 6))
        build_rtl_caption_button(
            button_row, "ارسال نسخه اصلاح‌شده و درخواست تأیید مجدد",
            lambda: finish_send("revision"), self.font_family, 9,
            bg="#0F766E",
        ).pack(side="right", padx=(0, 6))
        build_rtl_caption_button(
            button_row, "انصراف", dialog.close, self.font_family, 9,
            bg="#6B7280", hover_bg="#7B8492", active_bg="#4B5563",
        ).pack(side="right", padx=(0, 6))
        dialog.show()

    def _prepare_approval_revision(self, previous, correction_note):
        """Load the current authoritative record and create a fresh, hash-bound request."""
        document_type = str(previous.get("document_type") or "")
        document_id = str(previous.get("document_id") or "")
        service_map = {
            "consignment": (self.consignment_service, "get"),
            "sales_invoice": (self.sales_service, "get_invoice"),
            "sales_delivery": (self.sales_service, "get_delivery_note"),
            "sales_proforma": (self.sales_service, "get_proforma"),
        }
        service, method_name = service_map.get(document_type, (None, None))
        if service is None or not hasattr(service, method_name or ""):
            raise MessagingError("بازیابی نسخه فعلی این نوع سند برای درخواست تأیید مجدد ممکن نیست.")
        document = getattr(service, method_name)(document_id)
        if not document:
            raise MessagingError("سند اصلی پیدا نشد؛ نسخه اصلاح‌شده ارسال نشد.")
        inactive_statuses = ("لغوشده", "حذف‌شده", "پیش‌نویس", "تبدیل‌شده")
        if str(document.get("status") or "") in inactive_statuses:
            raise MessagingError("وضعیت فعلی سند برای درخواست تأیید مجدد معتبر نیست.")

        from rasme_kasebi_persian.application.event_notifications import (
            _approval_prompt, _approval_snapshot, compose_consignment_message,
            compose_sales_invoice_message, compose_sales_delivery_message, compose_sales_proforma_message,
        )
        snapshot, digest = _approval_snapshot(document_type, document)
        if digest == str(previous.get("document_hash") or ""):
            raise MessagingError(
                "اطلاعات سند هنوز نسبت به نسخه قبلی تغییر نکرده است. ابتدا سند را در مسیر مجاز اصلاح و ذخیره کنید؛ "
                "برای توضیح بدون تغییر سند از «ارسال پیام تکمیلی» استفاده کنید."
            )
        party_id = str(previous.get("party_id") or "")
        party = self.party_service.get_party(party_id) if self.party_service and party_id else None
        if not party:
            raise MessagingError("اطلاعات مخاطب مرتبط با سند پیدا نشد.")
        if normalize_phone(party.get("mobile")) != normalize_phone(previous.get("phone")):
            raise MessagingError("شماره ثبت‌شده مخاطب با شماره درخواست قبلی متفاوت است؛ ارسال به شماره جدید خودکار انجام نمی‌شود.")

        composers = {
            "consignment": (compose_consignment_message, "بازبینی نسخه اصلاح‌شده مشخصات محموله"),
            "sales_invoice": (compose_sales_invoice_message, "بازبینی نسخه اصلاح‌شده فاکتور فروش"),
            "sales_delivery": (compose_sales_delivery_message, "بازبینی نسخه اصلاح‌شده رسید تحویل"),
            "sales_proforma": (compose_sales_proforma_message, "بازبینی نسخه اصلاح‌شده پیش‌فاکتور فروش"),
        }
        composer, subject = composers[document_type]
        request_text = (
            "اصلاحیه نسبت به درخواست قبلی {}\n".format(str(previous.get("id") or "")[:12].upper())
            + "شرح اصلاح: {}\n\n".format(correction_note)
            + _approval_prompt(composer(document), subject)
        )
        return {
            "party": {
                "id": party_id,
                "display_name": party.get("display_name") or previous.get("party_name") or "طرف حساب",
                "mobile": party.get("mobile") or "",
            },
            "document_type": document_type,
            "document_id": document_id,
            "document_no": document.get("document_no") or previous.get("document_no") or "",
            "document_hash": digest,
            "document_snapshot": snapshot,
            "request_text": request_text,
            "actor": self.actor_name,
            "parent_approval_id": previous.get("id"),
        }

    def reload(self):
        settings = self.service.get_settings()
        self.enabled_var.set(settings["enabled"])
        self.insecure_var.set(settings["allow_insecure_tls"])
        self.bot_username = settings["bot_username"]
        self.token_info_var.set("توکن ثبت‌شده: {}".format(settings["token_hint"]) if settings["has_token"]
                                else "هنوز توکنی ثبت نشده است.")
        self.token_var.set("")
        self.reveal_token_var.set(False)
        self.tree.delete(*self.tree.get_children())
        self.recipients = self.service.list_recipients()
        bot = ("ربات شما در بله: @{}".format(self.bot_username) if self.bot_username
               else "برای دیدن نام ربات، «آزمایش اتصال» را بزنید.")
        self.contacts_hint.configure(text=(
            "دعوت امن: از پروندهٔ شخص «ارسال / کپی دعوت‌نامه» را بزنید؛ دعوت شامل توضیح کوتاه، لینک ربات و کد یک‌بارمصرف ۱۰ دقیقه‌ای است. "
            "مخاطب باید اول کد را داخل ربات بفرستد و بعد شمارهٔ همراه خودش را با دکمهٔ «اشتراک‌گذاری شمارهٔ من» ارسال کند. "
            "اگه شماره با شمارهٔ ثبت‌شده توی همون پرونده یکی باشه، اتصال خودکار انجام می‌شه؛ اگه یکی نباشه، اتصال رد می‌شه و به نرم‌افزار خبر داده می‌شه. "
            "شماره‌ای که بدون کد دعوت معتبر ارسال شود اتصال تازه‌ای ایجاد نمی‌کند. " + bot))
        self.contacts_tree.delete(*self.contacts_tree.get_children())
        self.contacts = self.service.list_contacts()
        bound_count = sum(1 for row in self.contacts if str(row.get("party_id") or "").strip())
        unbound_count = max(0, len(self.contacts) - bound_count)
        self.contact_summary_var.set(
            "شماره‌های ثبت‌شده در این نصب: {} | پیوندشده به پروندهٔ مشخص: {} | نیازمند تطبیق/تأیید پرونده: {} | "
            "اتصال‌ها در پایگاه داده ذخیره می‌شوند و با بستن نرم‌افزار نباید حذف شوند.".format(
                to_persian_digits(len(self.contacts)), to_persian_digits(bound_count),
                to_persian_digits(unbound_count))
        )
        for row in self.contacts:
            linked_party = self.party_service.get_party(row.get("party_id")) if row.get("party_id") and self.party_service else None
            binding_label = (linked_party.get("display_name") if linked_party else "در انتظار تأیید مدیر")
            insert_kodkhoda_row(self.contacts_tree, "", "end", iid=row["phone"], values=(
                _persian_datetime(row["linked_at"]), row["display_name"] or "-",
                "۰" + to_persian_digits(row["phone"]), binding_label))
        for row in self.recipients:
            insert_kodkhoda_row(self.tree, "", "end", iid=row["id"], values=(
                to_persian_digits(row["chat_id"]), "فعال" if row["is_active"] else "غیرفعال", row["display_name"]))
        approval_settings = self.service.get_approval_settings()
        for key, variable in getattr(self, "approval_vars", {}).items():
            variable.set(bool(approval_settings.get(key, False)))
        self.reload_approval_history()
        try:
            report_settings = self.service.get_customer_report_settings()
            for key, variable in getattr(self, "customer_report_vars", {}).items():
                variable.set(bool(report_settings.get(key, False)))
            self.reload_customer_report_history()
        except Exception:
            pass

    def _build_report_delivery(self):
        section = build_kodkhoda_section(
            self.content, "ارسال گزارش و صورتحساب", self.font_family, self.theme_name, padx=8, pady=4,
        )
        section.pack(fill="both", expand=True, padx=0, pady=2)
        body = section.content
        tk.Label(
            body,
            text="گزارش از اطلاعات ثبت‌شده و اسناد قطعی نرم‌افزار تهیه می‌شود و به شمارهٔ متصل همان شخص در بله ارسال خواهد شد.",
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=950,
            bg=self.colors["surface"], fg=self.colors["muted"],
        ).pack(fill="x", padx=7, pady=(5, 4))
        form = tk.Frame(body, bg=self.colors["surface"])
        form.pack(fill="x", padx=6, pady=3)
        self.report_type_var = tk.StringVar(master=self.frame, value="صورتحساب گردش شخص")
        self.report_party_var = tk.StringVar(master=self.frame, value="")
        self.report_document_var = tk.StringVar(master=self.frame, value="")
        self.report_from_var = tk.StringVar(master=self.frame, value="")
        self.report_to_var = tk.StringVar(master=self.frame, value="")
        self.report_party_labels = {}
        self.report_document_rows = {}
        fields = (
            ("نوع گزارش", lambda parent: ttk.Combobox(
                parent, textvariable=self.report_type_var, state="readonly", justify="right",
                values=("صورتحساب گردش شخص", "فهرست کالاهای فاکتور خرید", "گزارش محموله"),
                font=(self.font_family, 9), style="RasmeBale.TCombobox",
            )),
            ("طرف حساب", lambda parent: ttk.Combobox(
                parent, textvariable=self.report_party_var, state="readonly", justify="right",
                font=(self.font_family, 9), style="RasmeBale.TCombobox",
            )),
            ("فاکتور / محموله", lambda parent: ttk.Combobox(
                parent, textvariable=self.report_document_var, state="disabled", justify="right",
                font=(self.font_family, 9), style="RasmeBale.TCombobox",
            )),
            ("از تاریخ شمسی", None),
            ("تا تاریخ شمسی", None),
        )
        for index, (caption, factory) in enumerate(fields):
            column = index % 3
            row = index // 3
            cell = tk.Frame(form, bg=self.colors["surface"])
            cell.grid(row=row, column=2 - column, sticky="ew", padx=4, pady=3)
            if index in (3, 4):
                # ترتیب راست به چپ: عنوان تاریخ، کادر تاریخ، دکمه انتخاب.
                build_rtl_field_caption(cell, caption, self.font_family, 8, self.colors["surface"],
                                        self.colors["text"], bold=True).pack(side="right", padx=(0, 5))
                variable = self.report_from_var if index == 3 else self.report_to_var
                holder = build_jalali_date_input(cell, variable, self.font_family, self.theme_name,
                                                  width=11, clearable=True, bg=self.colors["surface"])
                holder.pack(side="right", padx=(0, 5))
                widget = holder.entry
            else:
                tk.Label(cell, text=caption, bg=self.colors["surface"], fg=self.colors["text"],
                         font=(self.font_family, 8, "bold"), anchor="e").pack(fill="x")
                widget = factory(cell)
                widget.pack(fill="x", ipady=2)
            form.grid_columnconfigure(2 - column, weight=1)
            if index == 0:
                self.report_type_combo = widget
            elif index == 1:
                self.report_party_combo = widget
            elif index == 2:
                self.report_document_combo = widget
            elif index == 3:
                self.report_from_entry = widget
            else:
                self.report_to_entry = widget
        self.report_type_combo.bind("<<ComboboxSelected>>", self._report_type_changed)
        self.report_document_combo.bind("<<ComboboxSelected>>", lambda _event: self._sync_report_party_from_document())
        bar = self._bar(body)
        bar.configure(bg=self.colors["surface"])
        self._button(bar, "به‌روزرسانی فهرست اسناد", self._refresh_report_choices, manage=True, neutral=True)
        self.send_report_button = self._button(bar, "ساخت و ارسال فایل PDF", self.send_selected_report, manage=True)
        self.report_hint_var = tk.StringVar(master=self.frame, value="")
        tk.Label(body, textvariable=self.report_hint_var, bg=self.colors["surface"], fg=self.colors["muted"],
                 font=(self.font_family, 8), anchor="e", justify="right", wraplength=950).pack(
                     fill="x", padx=7, pady=(1, 5))
        self._refresh_report_choices()
        self._report_type_changed()

    def _build_customer_reports(self):
        section = build_kodkhoda_section(
            self.content, "دسترسی مشتری به گزارش‌ها", self.font_family, self.theme_name, padx=8, pady=4,
        )
        section.pack(fill="both", expand=True, padx=0, pady=2)
        body = section.content
        tk.Label(
            body,
            text=("مشتری پس از اتصال شمارهٔ متعلق به خودش می‌تواند فقط گزارش‌های مجاز پروندهٔ خود را درخواست کند. "
                  "این بخش مستقل از پیام‌های خودکار و تأیید دیجیتال است و به‌صورت پیش‌فرض خاموش می‌ماند."),
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=950,
            bg=self.colors["surface"], fg=self.colors["muted"],
        ).pack(fill="x", padx=7, pady=(5, 6))
        self.customer_report_vars = {}
        self.customer_report_specs = {
            "cargo_owner": ("صاحب بار", (
                ("consignments", "محموله‌های من"), ("inventory", "موجودی باقی‌مانده من"),
                ("owner_sales", "فروش بارهای من"), ("settlement", "صورتحساب و وضعیت تسویه من"),
                ("returns", "عودت، کسری و خسارت"), ("statement", "گردش حساب من"), ("documents", "اسناد من"),
            )),
            "customer": ("خریدار", (
                ("sales_invoices", "فاکتورهای من"), ("deliveries", "وضعیت سفارش و تحویل"),
                ("statement", "صورتحساب من"), ("cash_activity", "دریافت‌ها و پرداخت‌های من"),
                ("sales_returns", "برگشت از فروش من"), ("documents", "اسناد من"),
            )),
            "supplier": ("تأمین‌کننده", (
                ("purchase_invoices", "فاکتورهای خرید من"), ("statement", "صورتحساب من"),
                ("payments", "پرداخت‌های من"), ("documents", "اسناد خرید من"),
            )),
        }
        master = build_kodkhoda_section(body, "فعال‌سازی کلی", self.font_family, self.theme_name, padx=5, pady=3)
        self.customer_report_vars["enabled"] = tk.BooleanVar(master=self.frame, value=False)
        _build_rtl_checkbox(master.content, "فعال‌سازی منوی گزارش‌های من در ربات بله",
                            self.customer_report_vars["enabled"], self.font_family, self.colors)
        roles = build_kodkhoda_section(body, "نقش‌ها و مجوز گزارش‌ها", self.font_family, self.theme_name, padx=5, pady=3)
        for role, (title, report_specs) in self.customer_report_specs.items():
            role_host = tk.Frame(roles.content, bg=self.colors["surface"],
                                 highlightbackground=self.colors["border"], highlightthickness=1)
            role_host.pack(fill="x", padx=5, pady=3)
            self.customer_report_vars["role_" + role] = tk.BooleanVar(master=self.frame, value=False)
            _build_rtl_checkbox(role_host, "فعال‌سازی نقش {}".format(title),
                                self.customer_report_vars["role_" + role], self.font_family, self.colors)
            report_host = tk.Frame(role_host, bg=self.colors["surface"])
            report_host.pack(fill="x", padx=18, pady=(0, 4))
            for index, (code, report_title) in enumerate(report_specs):
                var_key = "report_{}_{}".format(role, code)
                self.customer_report_vars[var_key] = tk.BooleanVar(master=self.frame, value=True)
                cell = tk.Frame(report_host, bg=self.colors["surface"])
                cell.grid(row=index // 2, column=1 - (index % 2), sticky="ew", padx=3, pady=1)
                _build_rtl_checkbox(cell, report_title, self.customer_report_vars[var_key],
                                    self.font_family, self.colors, font_size=8)
            report_host.grid_columnconfigure(0, weight=1)
            report_host.grid_columnconfigure(1, weight=1)
        schedule = build_kodkhoda_section(body, "گزارش‌های زمان‌بندی‌شده با رضایت مشتری", self.font_family,
                                          self.theme_name, padx=5, pady=3)
        for key, title in (("scheduled_enabled", "اجازهٔ ارسال دوره‌ای گزارش‌ها"),
                           ("weekly_enabled", "اجازهٔ گزارش هفتگی"),
                           ("monthly_enabled", "اجازهٔ گزارش ماهانه")):
            self.customer_report_vars[key] = tk.BooleanVar(master=self.frame, value=False)
            _build_rtl_checkbox(schedule.content, title, self.customer_report_vars[key],
                                self.font_family, self.colors, font_size=8)
        bar = self._bar(body)
        bar.configure(bg=self.colors["surface"])
        self._button(bar, "ذخیره مجوزهای گزارش مشتریان", self.save_customer_report_settings, manage=True)
        self._button(bar, "به‌روزرسانی سوابق درخواست‌ها", self.reload_customer_report_history,
                     manage=True, neutral=True)
        self.customer_report_history_tree = self._table(body, (
            ("created", "زمان درخواست", 160), ("role", "نقش", 100),
            ("report", "نوع گزارش", 180), ("period", "بازه", 180),
            ("status", "نتیجه", 120),
        ), "BaleCustomerReports", height=6)

    def save_customer_report_settings(self):
        payload = {key: bool(var.get()) for key, var in self.customer_report_vars.items()}
        try:
            self.service.save_customer_report_settings(payload)
        except Exception as exc:
            self._error("مجوزهای گزارش مشتریان", exc)
            return
        self.reload()
        message = "ذخیرهٔ مجوز گزارش مشتریان با موفقیت انجام شد.\nقابلیت فقط پس از فعال‌سازی کلی در دسترس مشتریان قرار می‌گیرد."
        self.status_var.set("مجوزهای گزارش مشتریان با موفقیت ذخیره شد.")
        show_centered_success(
            self.frame, "ذخیرهٔ مجوز گزارش مشتریان", message,
            font_family=self.font_family, colors=self.colors,
        )

    def reload_customer_report_history(self):
        tree = getattr(self, "customer_report_history_tree", None)
        if tree is None:
            return
        tree.delete(*tree.get_children())
        try:
            rows = self.service.list_customer_report_requests(limit=200)
        except Exception as exc:
            self.status_var.set("دریافت سوابق گزارش مشتریان ناموفق بود: {}".format(exc))
            return
        role_names = {"cargo_owner": "صاحب بار", "customer": "خریدار", "supplier": "تأمین‌کننده"}
        report_names = {code: title for _role, (_title, specs) in self.customer_report_specs.items()
                        for code, title in specs}
        status_names = {"started": "در حال تولید", "summary_sent": "خلاصه ارسال شد",
                        "pdf_sent": "PDF ارسال شد", "failed": "ناموفق", "pdf_failed": "خطای PDF",
                        "scheduled_sent": "گزارش دوره‌ای ارسال شد",
                        "scheduled_failed": "ارسال دوره‌ای ناموفق"}
        def period_date(value):
            value = str(value or "").strip()
            if not value:
                return "از ابتدا" if not value else "—"
            try:
                from datetime import date
                return format_jalali(date.fromisoformat(value))
            except Exception:
                return to_persian_digits(value)
        for row in rows:
            period = "{} تا {}".format(period_date(row.get("start_date")),
                                       period_date(row.get("end_date")) if row.get("end_date") else "تا امروز")
            insert_kodkhoda_row(tree, "", "end", values=(
                _persian_datetime(row.get("created_at")), role_names.get(row.get("role_code"), row.get("role_code")),
                report_names.get(row.get("report_code"), row.get("report_code") or "—"),
                to_persian_digits(period),
                status_names.get(row.get("status"), row.get("status") or "—"),
            ))

    def _refresh_report_choices(self):
        self.report_party_labels = {}
        try:
            parties = self.party_service.list_parties(role="", status="فعال") if self.party_service else []
        except Exception as exc:
            parties = []
            self.report_hint_var.set("دریافت فهرست اشخاص ناموفق بود: {}".format(exc))
        for party in parties:
            name = str(party.get("display_name") or "طرف حساب")
            mobile = str(party.get("mobile") or "")
            label = "{} — {}".format(name, to_persian_digits(mobile)) if mobile else name
            suffix = 2
            base = label
            while label in self.report_party_labels:
                label = "{} – {}".format(base, to_persian_digits(suffix))
                suffix += 1
            self.report_party_labels[label] = party
        self.report_party_combo.configure(values=tuple(self.report_party_labels.keys()))
        if self.report_party_var.get() not in self.report_party_labels:
            self.report_party_var.set("")
        self.report_document_rows = {}
        report_type = self.report_type_var.get()
        try:
            start = parse_jalali_date(self.report_from_var.get())
            end = parse_jalali_date(self.report_to_var.get())
            if start and end and start > end:
                raise ValueError("تاریخ شروع نباید بعد از تاریخ پایان باشد.")
        except ValueError as exc:
            self.report_hint_var.set(str(exc))
            start = end = None
        if report_type == "فهرست کالاهای فاکتور خرید" and self.purchase_service:
            documents = self.purchase_service.list_invoices(status="تأییدشده")
            for item in documents:
                if not self._document_in_period(item, start, end):
                    continue
                label = "{} — {} — {}".format(item.get("document_no") or "بدون شماره",
                                                item.get("jalali_date") or "",
                                                item.get("supplier_name_snapshot") or "تأمین‌کننده")
                self.report_document_rows[label] = ("purchase", item)
        elif report_type == "گزارش محموله" and self.consignment_service:
            documents = self.consignment_service.list(status="تأییدشده")
            for item in documents:
                if not self._document_in_period(item, start, end):
                    continue
                label = "{} — {} — {}".format(item.get("document_no") or "بدون شماره",
                                                item.get("jalali_date") or "",
                                                item.get("owner_name_snapshot") or "صاحب بار")
                self.report_document_rows[label] = ("consignment", item)
        self.report_document_combo.configure(values=tuple(self.report_document_rows.keys()))
        if self.report_document_var.get() not in self.report_document_rows:
            self.report_document_var.set("")
        self._sync_report_party_from_document()
        if self.report_type_var.get() == "صورتحساب گردش شخص":
            self.report_hint_var.set("برای صورتحساب، شخص و اگه لازم شد بازهٔ تاریخ شمسی را انتخاب کنید.")
        elif report_type == "فهرست کالاهای فاکتور خرید":
            self.report_hint_var.set("فقط فاکتورهای خرید تأییدشده نمایش داده می‌شوند؛ فایل شامل ریز کالاها و مبالغ فاکتور است.")
        else:
            self.report_hint_var.set("فقط محموله‌های تأییدشده نمایش داده می‌شوند؛ PDF با قالب رسید محموله تهیه می‌شود.")

    @staticmethod
    def _document_in_period(item, start, end):
        try:
            value = parse_jalali_date(item.get("jalali_date") or "")
        except ValueError:
            value = None
        return not ((start and value and value < start) or (end and value and value > end))

    def _report_type_changed(self, _event=None):
        kind = self.report_type_var.get()
        if kind == "صورتحساب گردش شخص":
            self.report_party_combo.configure(state="readonly")
            self.report_document_combo.configure(state="disabled")
        else:
            self.report_party_combo.configure(state="disabled")
            self.report_document_combo.configure(state="readonly")
        self._refresh_report_choices()

    def _sync_report_party_from_document(self):
        if self.report_type_var.get() == "صورتحساب گردش شخص":
            return
        selected = self.report_document_rows.get(self.report_document_var.get())
        if not selected:
            self.report_party_var.set("")
            return
        kind, item = selected
        party_id = (item.get("supplier_party_id") if kind == "purchase" else item.get("owner_party_id")) or ""
        party = next((row for row in self.report_party_labels.values() if str(row.get("id")) == str(party_id)), None)
        if party:
            label = next((key for key, row in self.report_party_labels.items()
                          if str(row.get("id")) == str(party_id)), "")
            self.report_party_var.set(label)
        else:
            self.report_party_var.set("")

    def _selected_report_party(self):
        return self.report_party_labels.get(self.report_party_var.get())

    @staticmethod
    def _report_money(value, currency_title):
        amount = abs(int(value or 0))
        text = to_persian_digits("{:,.0f}".format(amount).replace(",", "٬"))
        return rtl_money_text(text, currency_title)

    def _build_party_statement_report(self, party, from_value="", to_value=""):
        if not self.accounting_service:
            raise MessagingError("سرویس حسابداری برای تهیه صورتحساب در دسترس نیست.")
        start = parse_jalali_date(from_value)
        end = parse_jalali_date(to_value)
        if start and end and start > end:
            raise MessagingError("تاریخ شروع نباید بعد از تاریخ پایان باشد.")
        settings = self.financial_setup_service.get_settings() if self.financial_setup_service else {}
        currency = str((settings or {}).get("base_currency") or "IRT")
        currency_title = CURRENCY_TITLES.get(currency, currency)
        opening = 0
        if start:
            prior = self.accounting_service.get_party_statement(
                party["id"], currency, end_date=(start - __import__("datetime").timedelta(days=1)).isoformat(),
            )
            opening = int(prior[-1].get("running_net_debit_minor") or 0) if prior else 0
        lines = self.accounting_service.get_party_statement(
            party["id"], currency, start_date=start.isoformat() if start else None,
            end_date=end.isoformat() if end else None,
        )
        rows = []
        calculated_lines, running = calculate_party_running_balances(lines, opening)
        debit_total = credit_total = 0
        vat_cache = {}
        for item in calculated_lines:
            debit = int(item.get("debit_minor") or 0)
            credit = int(item.get("credit_minor") or 0)
            row_balance = int(item.get("balance_after_minor", 0) or 0)
            debit_total += debit
            credit_total += credit
            description = (item.get("description") or item.get("line_description")
                           or item.get("journal_description") or "")
            cheque_details = []
            for detail in item.get("cheque_details") or ():
                number = to_persian_digits(str(detail.get("cheque_number_snapshot") or "—"))
                bank = str(detail.get("bank_name_snapshot") or "بانک نامشخص")
                cheque_details.append("چک شماره {} | بانک {}".format(number, bank))
            if cheque_details:
                description = "{} | {}".format(description, "؛ ".join(cheque_details)).strip(" |؛")
            vat_minor = (statement_vat_minor(
                item, self.sales_service, self.purchase_service, self.consignment_service, vat_cache,
            ) if getattr(self, "vat_enabled", True) else 0)
            rows.append({
                "date": to_persian_digits(str(item.get("jalali_date") or "")),
                "journal": to_persian_digits(str(item.get("journal_no") or "")),
                "document": to_persian_digits(str(item.get("source_document_no_snapshot") or item.get("source_type") or "")),
                "description": description,
                "debit": self._report_money(debit, currency_title) if debit else "—",
                "credit": self._report_money(credit, currency_title) if credit else "—",
                "vat": self._report_money(vat_minor, currency_title) if vat_minor else "—",
                "balance": "{} {}".format(self._report_money(row_balance, currency_title), side_label(row_balance)),
                "detail_amount": "—",
            })
        summary = [
            ("نام طرف حساب", party.get("display_name") or "—"),
            ("شماره شخص", to_persian_digits(str(party.get("party_number") or "—"))),
            ("موبایل", to_persian_digits(str(party.get("mobile") or "—"))),
            ("از تاریخ", to_persian_digits(from_value or "از ابتدا")),
            ("تا تاریخ", to_persian_digits(to_value or "تا امروز")),
            ("واحد پول", currency_title),
            ("مانده ابتدای دوره", "{} {}".format(self._report_money(opening, currency_title), side_label(opening))),
            ("جمع بدهکار", self._report_money(debit_total, currency_title)),
            ("جمع بستانکار", self._report_money(credit_total, currency_title)),
            ("مانده نهایی", "{} {}".format(self._report_money(running, currency_title), side_label(running))),
        ]
        # VAT (when globally enabled) remains immediately after credit,
        # matching the party-ledger table. Cost/discount values occupy a separate informational column and never
        # change debit, credit, or running-balance calculations.
        headers = (("date", "تاریخ"), ("journal", "شماره سند دفترکل"), ("document", "سند مبدأ"),
                   ("description", "شرح"), ("debit", "بدهکار"), ("credit", "بستانکار"))
        if getattr(self, "vat_enabled", True):
            headers += (("vat", "مالیات بر ارزش افزوده"),)
        headers += (("detail_amount", "مبلغ جزئیات"), ("balance", "مانده"))
        display_rows = list(reversed(rows))
        # Attach each cost/discount line to the corresponding document in the
        # same report table. An adjustment whose source journal line is absent
        # from this date range is retained at the end as an independently
        # identified detail row rather than silently disappearing.
        try:
            adjustments, _totals = collect_party_performance_adjustments(
                party, sales_service=self.sales_service, purchase_service=self.purchase_service,
                consignment_service=self.consignment_service, accounting_service=self.accounting_service,
                default_currency_code=currency,
            )
            filtered = []
            for adj in adjustments:
                adj_date = parse_jalali_date(adj.get("date") or "")
                if adj_date and ((start and adj_date < start) or (end and adj_date > end)):
                    continue
                filtered.append(adj)
            adjustments_by_document = {}
            unmatched_adjustments = []
            for adj in sorted(filtered, key=lambda item: (
                    str(item.get("date") or ""), str(item.get("document_no") or ""),
                    _adjustment_display_rank(item))):
                document_no = str(adj.get("document_no") or "")
                detail_row = {
                    "date": to_persian_digits(str(adj.get("date") or "")),
                    "journal": "—", "document": to_persian_digits(document_no or "—"),
                    "description": "{} | {} | مسئولیت {}".format(
                        adj.get("kind") or "هزینه/تخفیف", adj.get("detail") or "—",
                        adj.get("responsibility") or "—"),
                    "debit": "—", "credit": "—", "vat": "—",
                    "detail_amount": self._report_money(
                        adj.get("amount_minor"), CURRENCY_TITLES.get(
                            str(adj.get("currency_code") or currency), str(adj.get("currency_code") or currency))),
                    "balance": "—",
                }
                target = adjustments_by_document.setdefault(document_no, []) if document_no else None
                if target is not None:
                    target.append(detail_row)
                else:
                    unmatched_adjustments.append(detail_row)
            emitted = set()
            last_index_by_document = {}
            for index, row in enumerate(display_rows):
                key = str(row.get("document") or "")
                if key in adjustments_by_document:
                    last_index_by_document[key] = index
            combined = []
            for index, row in enumerate(display_rows):
                combined.append(row)
                for key, last_index in last_index_by_document.items():
                    if last_index == index:
                        combined.extend(adjustments_by_document.get(key, ()))
                        emitted.add(key)
            for key, detail_rows in adjustments_by_document.items():
                if key not in emitted:
                    unmatched_adjustments.extend(detail_rows)
            combined.extend(unmatched_adjustments)
            display_rows = combined
        except Exception:
            # Accounting statement remains valid if optional adjustment sources
            # are unavailable; the core ledger data is not discarded.
            pass
        html_report = build_operational_report_html(
            "صورتحساب گردش شخص", headers, display_rows, self.theme_name,
            filter_groups=(("مشخصات و دوره", summary[:6], 6, "compact-metadata"),
                           ("خلاصه مالی", summary[6:], 4, "financial-summary")),
            prepared_by=self.actor_name,
        )
        return html_report

    def send_selected_report(self):
        if not self.can_manage():
            return
        if getattr(self, "_report_send_busy", False):
            self.status_var.set("ارسال گزارش قبلی هنوز در حال انجام است؛ از ارسال دوباره خودداری شد.")
            return
        report_type = self.report_type_var.get()
        party = self._selected_report_party()
        selected_doc = self.report_document_rows.get(self.report_document_var.get())
        report_from = self.report_from_var.get()
        report_to = self.report_to_var.get()
        if report_type == "صورتحساب گردش شخص" and not party:
            messagebox.showinfo("ارسال گزارش", "ابتدا شخص موردنظر را انتخاب کنید.", parent=self.frame)
            return
        if report_type != "صورتحساب گردش شخص" and not selected_doc:
            messagebox.showinfo("ارسال گزارش", "ابتدا فاکتور یا محمولهٔ موردنظر را انتخاب کنید.", parent=self.frame)
            return
        if report_type != "صورتحساب گردش شخص":
            self._sync_report_party_from_document()
            party = self._selected_report_party()
        if not party:
            messagebox.showwarning("ارسال گزارش", "طرف حساب سند در فهرست اشخاص فعال پیدا نشد.", parent=self.frame)
            return

        # All Tk variables and database-backed report assembly stay on the UI
        # thread. The worker below only renders files and performs network I/O.
        try:
            if report_type == "صورتحساب گردش شخص":
                html_text = self._build_party_statement_report(party, report_from, report_to)
                caption = "صورتحساب گردش شخص {} | از {} تا {}".format(
                    party.get("display_name") or "", report_from or "ابتدا", report_to or "امروز")
                category = "party_statement_pdf"
            elif selected_doc and selected_doc[0] == "purchase":
                invoice = self.purchase_service.get_invoice(selected_doc[1].get("id"))
                if not invoice or invoice.get("status") != "تأییدشده":
                    raise MessagingError("فاکتور خرید انتخاب‌شده دیگر تأییدشده نیست؛ فهرست را تازه‌سازی کنید.")
                resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
                html_text = build_purchase_invoice_html(
                    invoice, self.theme_name, resolver, show_vat=self.vat_enabled)
                caption = "فهرست کالاهای فاکتور خرید شماره {}".format(invoice.get("document_no") or "")
                category = "purchase_invoice_goods_pdf"
            else:
                consignment = self.consignment_service.get(selected_doc[1].get("id"))
                if not consignment or consignment.get("status") != "تأییدشده":
                    raise MessagingError("محمولهٔ انتخاب‌شده دیگر تأییدشده نیست؛ فهرست را تازه‌سازی کنید.")
                base_currency = str((self.financial_setup_service.get_settings() or {}).get("base_currency") or "") if self.financial_setup_service else ""
                top = self.frame.winfo_toplevel()
                resolver = getattr(top, "_rasme_user_display_name_resolver", None)
                approval = get_current_digital_approval(top, "consignment", consignment)
                html_text = build_receipt_html(consignment, self.theme_name, base_currency, resolver, approval)
                caption = "گزارش محموله شماره {}".format(consignment.get("document_no") or "")
                category = "consignment_report_pdf"
        except Exception as exc:
            _write_bale_ui_diagnostic("آماده‌سازی محتوای گزارش برای ارسال", type(exc), exc, exc.__traceback__)
            self._error("تهیه گزارش برای ارسال به بله", exc)
            return

        recipient = dict(party)
        actor = self.actor_name
        service = self.service
        self._report_send_busy = True
        self.status_var.set("در حال آماده‌سازی PDF گزارش...")
        self.send_report_button.configure(state="disabled")

        def _frame_is_live():
            try:
                return bool(self.frame.winfo_exists())
            except tk.TclError:
                return False

        def _set_report_status(message):
            if not _frame_is_live():
                return
            try:
                self.status_var.set(str(message or ""))
            except tk.TclError:
                pass

        def work(progress):
            safe_id = uuid.uuid4().hex
            report_dir = _bale_report_storage_directory()
            html_path = Path(tempfile.gettempdir()) / "RasmeKasebi" / "bale_reports" / ("report_{}.html".format(safe_id))
            pdf_path = report_dir / ("report_{}.pdf".format(safe_id))
            try:
                report_dir.mkdir(parents=True, exist_ok=True)
                html_path.parent.mkdir(parents=True, exist_ok=True)
                html_path.write_text(html_text, encoding="utf-8")
                progress("در حال ساخت PDF گزارش؛ مرورگر چاپ در حال اجراست...")
                render_html_to_pdf(html_path, pdf_path, timeout=60)
                if not pdf_path.is_file() or pdf_path.stat().st_size < 500:
                    raise RuntimeError("فایل PDF معتبر ساخته نشد؛ ارسال گزارش متوقف شد.")
                progress("PDF ساخته شد؛ در حال ارسال فایل به بله...")
                try:
                    result = service.send_document_to_party(
                        recipient, pdf_path, caption=caption, category=category, actor=actor,
                    )
                except Exception as exc:
                    # Preserve the locally generated PDF. The user can retry after
                    # fixing the connection without recreating the financial report.
                    raise RuntimeError(
                        "ارسال به بله ناموفق بود، اما فایل PDF روی دستگاه ذخیره شد: {}\nعلت: {}".format(
                            pdf_path, str(exc)[:700]))
                progress("ارسال فایل تأیید شد؛ نسخه PDF در پوشه گزارش‌های بله نگهداری می‌شود...")
                result = dict(result or {})
                result["local_pdf_path"] = str(pdf_path)
                return result
            finally:
                try:
                    html_path.unlink()
                except OSError:
                    pass

        def done(value, error):
            self._report_send_busy = False
            if not _frame_is_live():
                return
            try:
                self.send_report_button.configure(state="normal" if self.can_manage() else "disabled")
                self.status_var.set("")
            except tk.TclError:
                return
            if error is not None:
                _write_bale_ui_diagnostic("ارسال PDF گزارش به بله", type(error), error, error.__traceback__)
                try:
                    self._error("ارسال فایل گزارش به بله", error)
                except tk.TclError:
                    pass
                return
            try:
                messagebox.showinfo(
                    "ارسال گزارش",
                    "فایل PDF با موفقیت برای {} ارسال شد.\nنام فایل: {}".format(
                        (value or {}).get("party_name") or recipient.get("display_name") or "طرف حساب",
                        (value or {}).get("file_name") or "گزارش.pdf") +
                        "\nنسخه محلی: {}".format((value or {}).get("local_pdf_path") or "—"),
                    parent=self.frame,
                )
            except tk.TclError:
                pass

        try:
            run_async(self.frame, work, done, on_progress=_set_report_status)
        except Exception as exc:
            self._report_send_busy = False
            try:
                self.send_report_button.configure(state="normal" if self.can_manage() else "disabled")
                self.status_var.set("شروع ارسال گزارش ناموفق بود؛ جزئیات فنی ثبت شد.")
            except tk.TclError:
                pass
            _write_bale_ui_diagnostic("شروع ارسال PDF گزارش به بله", type(exc), exc, exc.__traceback__)
            self._error("ارسال گزارش", exc)

    def save(self):
        if not self.can_manage():
            messagebox.showwarning("عدم دسترسی", "مجوز تغییر تنظیمات پیام‌رسان را ندارید.", parent=self.frame)
            return
        candidate = str(self.token_var.get() or "").strip()
        if candidate and self.is_development_preview:
            self.status_var.set("توکن در پیش‌نمایش از مسیر ذخیرهٔ عادی ثبت نمی‌شود.")
            messagebox.showinfo(
                "پیش‌نمایش توسعه‌ای بله",
                "برای ثبت توکن در پروفایل ایزولهٔ توسعه، «آزمایش اتصال» را بزنید. "
                "توکن فقط پس از پاسخ معتبر بله ذخیره می‌شود؛ بعد از ذخیره مقدار کامل آن در رابط نمایش داده نمی‌شود. "
                "در پیش‌نمایش معمولی، ارسال پیام و پردازش صف همچنان غیرفعال است.",
                parent=self.frame,
            )
            return
        if candidate:
            # Validate the new token remotely before replacing a working token.
            # On failure the stored token and existing contact bindings remain.
            self.status_var.set("در حال بررسی توکن جدید؛ تنظیم فعلی تا تأیید آن حفظ می‌شود...")

            def work():
                return self.service.test_connection(
                    token_override=candidate,
                    enabled=self.enabled_var.get(),
                    allow_insecure_tls=self.insecure_var.get(),
                )

            def done(value, error):
                if error is not None:
                    self.status_var.set("توکن جدید ذخیره نشد؛ تنظیم قبلی حفظ شد.")
                    self._error("بررسی و ذخیره توکن ربات", error)
                    return
                self.reload()
                self.status_var.set("توکن ربات بررسی و تنظیمات ذخیره شد.")
                messagebox.showinfo("تنظیمات بله", "اتصال معتبر است. ربات: {}".format(value), parent=self.frame)

            run_async(self.frame, work, done)
            return
        try:
            self.service.save_settings(self.enabled_var.get(), None,
                                       allow_insecure_tls=self.insecure_var.get())
        except MessagingError as exc:
            self._error("تنظیمات پیام‌رسان بله", exc)
            return
        self.reload()
        self.status_var.set("تنظیمات ذخیره شد.")

    def clear_token(self):
        if not self.can_manage():
            messagebox.showwarning("عدم دسترسی", "مجوز تغییر تنظیمات پیام‌رسان را ندارید.", parent=self.frame)
            return
        if not ask_yes_no("حذف توکن", "توکن ربات حذف و ارسال پیام غیرفعال شود؟", parent=self.frame):
            return
        self.service.clear_token()
        self.reload()

    def test_connection(self):
        if not self.can_manage():
            messagebox.showwarning("عدم دسترسی", "مجوز مدیریت تنظیمات پیام‌رسان را ندارید.", parent=self.frame)
            return
        candidate = str(self.token_var.get() or "").strip()
        if self.is_development_preview:
            settings_before = self.service.get_settings()
            if not candidate and not settings_before.get("has_token"):
                messagebox.showwarning(
                    "آزمایش اتصال", "ابتدا یک توکن آزمایشی را وارد کنید.", parent=self.frame,
                )
                return
            if candidate:
                confirmation = (
                    "درخواست «مشخصات ربات (getMe)» به بله فرستاده می‌شود. اگر پاسخ معتبر باشد، "
                    "توکن در پایگاه‌دادهٔ جداگانهٔ DEV_TEST_DATA_STAGE395 ذخیره می‌شود تا پس از خروج از صفحه باقی بماند.\n\n"
                    "مقدار کامل توکن دوباره در رابط نمایش داده نمی‌شود. هیچ پیامی ارسال و هیچ صفی پردازش نخواهد شد.\n"
                    "فقط با توکن ربات آزمایشی ادامه بدهید. ادامه می‌دهید؟"
                )
            else:
                confirmation = (
                    "از توکن ثبت‌شدهٔ پروفایل آزمایشی برای درخواست «مشخصات ربات (getMe)» استفاده می‌شود.\n\n"
                    "توکن کامل نمایش داده نمی‌شود. هیچ پیام یا صفی ارسال/پردازش نخواهد شد. ادامه می‌دهید؟"
                )
            if not ask_yes_no("تأیید آزمایش اتصال بله", confirmation, parent=self.frame):
                return
            self.status_var.set("در حال آزمایش اتصال؛ توکن فقط پس از پاسخ معتبر ثبت می‌شود...")

            def preview_done(value, error):
                if error is not None:
                    self.status_var.set("آزمایش اتصال ناموفق بود؛ تنظیم قبلی حفظ شد.")
                    self._error("آزمایش اتصال", error)
                    return
                self.reload()
                self.status_var.set("اتصال تأیید شد؛ توکن در پروفایل ایزوله ثبت و مخفی نگه داشته شد.")
                messagebox.showinfo(
                    "آزمایش اتصال",
                    "اتصال برقرار است. ربات: {}\nتوکن کامل در رابط نمایش داده نمی‌شود و با خروج از صفحه باقی می‌ماند.\n"
                    "در پیش‌نمایش معمولی هیچ پیامی ارسال نمی‌شود.".format(value),
                    parent=self.frame,
                )

            run_async(
                self.frame,
                lambda: self.service.test_connection(
                    token_override=candidate or None,
                    enabled=self.enabled_var.get() if candidate else None,
                    allow_insecure_tls=self.insecure_var.get(),
                ),
                preview_done,
            )
            return
        self.status_var.set("در حال آزمایش اتصال...")

        def done(value, error):
            if error is not None:
                self.status_var.set("")
                self._error("آزمایش اتصال", error)
            else:
                if candidate:
                    self.reload()
                self.status_var.set("")
                messagebox.showinfo("آزمایش اتصال", "اتصال برقرار است. ربات: {}".format(value), parent=self.frame)
        run_async(
            self.frame,
            lambda: self.service.test_connection(
                token_override=candidate or None,
                enabled=self.enabled_var.get() if candidate else None,
                allow_insecure_tls=self.insecure_var.get() if candidate else None,
            ),
            done,
        )

    def bind_contact_to_party(self):
        """Require an explicit manager confirmation after an exact unique phone match."""
        if not self.can_manage():
            return
        selection = self.contacts_tree.selection() if hasattr(self, "contacts_tree") else ()
        if not selection:
            messagebox.showinfo("تأیید اتصال شخص", "ابتدا شمارهٔ متصل را انتخاب کنید.", parent=self.frame)
            return
        phone = normalize_phone(selection[0])
        contact = next((row for row in getattr(self, "contacts", ())
                        if normalize_phone(row.get("phone")) == phone), None)
        if not contact:
            self.reload()
            return
        try:
            candidates = [row for row in self.party_service.list_parties(role="", status="فعال")
                          if normalize_phone(row.get("mobile")) == phone]
        except Exception as exc:
            self._error("تطبیق شماره با پرونده اشخاص", exc)
            return
        if len(candidates) != 1:
            messagebox.showwarning(
                "تطبیق شماره با پرونده",
                "برای این شماره دقیقاً یک شخص فعال پیدا نشد.\n"
                "تعداد پرونده‌های منطبق: {}\nابتدا شماره‌های تکراری یا اطلاعات پایه را اصلاح کنید؛ "
                "اتصال مبهم به هیچ پرونده‌ای مجاز نیست.".format(to_persian_digits(len(candidates))),
                parent=self.frame,
            )
            return
        party = candidates[0]
        approved = ask_yes_no(
            "تأیید اتصال به پرونده شخص",
            "آیا تأیید می‌کنید شمارهٔ اشتراک‌گذاری‌شده متعلق به پروندهٔ زیر است؟\n\n"
            "نام: {}\nشماره شخص: {}\nموبایل: {}\n\n"
            "پس از تأیید، شخص فقط به گزارش‌های مجاز همین پرونده دسترسی خواهد داشت.".format(
                party.get("display_name") or "—", to_persian_digits(party.get("party_number") or "—"),
                to_persian_digits(party.get("mobile") or "—")),
            parent=self.frame,
        )
        if not approved:
            return
        try:
            if not self.service.set_contact_party(phone, party.get("id")):
                raise MessagingError("اتصال شماره در فهرست بله پیدا نشد؛ فهرست را تازه‌سازی کنید.")
        except Exception as exc:
            self._error("تأیید اتصال به پرونده شخص", exc)
            return
        self.reload()
        self.status_var.set("اتصال شماره به پروندهٔ شخص تأیید شد؛ دسترسی گزارش تابع مجوزهای نقش و گزارش است.")

    def sync_contacts(self):
        self.status_var.set("در حال دریافت رویدادهای تازه از بله؛ این کار ممکن است چند ثانیه طول بکشد...")

        def show_result(value):
            self.reload()
            value = dict(value or {})
            linked = int(value.get("linked") or 0)
            prompted = int(value.get("prompted") or 0)
            already = int(value.get("already_linked") or 0)
            link_mismatch = int(value.get("link_mismatch") or 0)
            mismatch_details = list(value.get("link_mismatch_details") or [])
            seen = int(value.get("updates_seen") or 0)
            prompt_failed = int(value.get("prompt_failed") or 0)
            ignored = int(value.get("ignored") or 0)
            self.status_var.set(
                "اتصال جدید: {} | راهنما: {} | از قبل متصل: {} | مغایرت شماره: {} | کل کاربران ثبت‌شده: {}".format(
                    to_persian_digits(linked), to_persian_digits(prompted), to_persian_digits(already),
                    to_persian_digits(link_mismatch), to_persian_digits(len(getattr(self, "contacts", ()))))
            )
            if linked:
                message = "{} شمارهٔ جدید با موفقیت به اشخاص متصل شد.".format(to_persian_digits(linked))
                if prompted:
                    message += "\nبرای {} نفر پیام درخواست اشتراک‌گذاری شماره ارسال شد.".format(to_persian_digits(prompted))
                if already:
                    message += "\n{} شماره از قبل متصل بودند.".format(to_persian_digits(already))
                if prompt_failed:
                    message += "\nارسال پیام راهنما برای {} نفر ناموفق بود.".format(to_persian_digits(prompt_failed))
                if ignored:
                    message += "\n{} رویداد به‌دلیل نداشتن اشتراک‌گذاری معتبر شماره نادیده گرفته شد.".format(to_persian_digits(ignored))
                if link_mismatch:
                    message += "\nهشدار امنیتی: در {} درخواست دعوت، شمارهٔ اشتراک‌گذاری‌شده با شمارهٔ پرونده مغایرت داشت؛ اتصال انجام نشد و نتیجه در سوابق دعوت ثبت شد.".format(to_persian_digits(link_mismatch))
                    for detail in mismatch_details[:5]:
                        message += "\n• {} | پرونده: {} | ارسالی: {}".format(
                            str(detail.get("party_name") or "طرف حساب"),
                            str(detail.get("expected_phone_masked") or "—"),
                            str(detail.get("provided_phone_masked") or "—"),
                        )
                messagebox.showinfo("دریافت شماره‌های بله", message, parent=self.frame)
            elif prompted:
                message = "هنوز شمارهٔ جدیدی دریافت نشد. برای {} گفت‌وگوی خصوصی پیام درخواست اشتراک‌گذاری شماره ارسال شد.\n"
                message += "شخص باید در بله دکمهٔ «اشتراک‌گذاری شمارهٔ من» را بزند و سپس دوباره دریافت شماره‌ها را اجرا کنید."
                if link_mismatch:
                    message += "\nهشدار: {} اتصال به‌دلیل مغایرت شماره رد شد؛ جزئیات در سوابق دعوت ثبت شده است.".format(to_persian_digits(link_mismatch))
                messagebox.showinfo("دریافت شماره‌های بله", message.format(to_persian_digits(prompted)), parent=self.frame)
            elif seen == 0:
                messagebox.showinfo(
                    "دریافت شماره‌های بله",
                    "اتصال ربات برقرار است، اما در صف بله رویداد تازه‌ای وجود نداشت.\n\n"
                    "هر شخص باید ابتدا ربات را در بله باز کند، «شروع» را بزند و با دکمهٔ «اشتراک‌گذاری شمارهٔ من» شمارهٔ خودش را بفرستد. سپس این دکمه را دوباره بزنید.\n\n"
                    "این عملیات دفترچه تلفن اشخاص را از بله استخراج نمی‌کند؛ فقط شماره‌ای را می‌پذیرد که خود شخص به ربات می‌فرستد.",
                    parent=self.frame,
                )
            else:
                message = "{} رویداد دریافت شد، اما شمارهٔ جدیدی قابل اتصال نبود.".format(to_persian_digits(seen))
                if already:
                    message += "\n{} شماره از قبل متصل بودند.".format(to_persian_digits(already))
                if prompt_failed:
                    message += "\nارسال پیام راهنما برای {} نفر ناموفق بود.".format(to_persian_digits(prompt_failed))
                if ignored:
                    message += "\n{} رویداد به‌دلیل نداشتن اشتراک‌گذاری معتبر شماره نادیده گرفته شد.".format(to_persian_digits(ignored))
                if link_mismatch:
                    message += "\nهشدار امنیتی: در {} درخواست دعوت، شمارهٔ اشتراک‌گذاری‌شده با شمارهٔ پرونده مغایرت داشت؛ اتصال انجام نشد و نتیجه در سوابق دعوت ثبت شد.".format(to_persian_digits(link_mismatch))
                    for detail in mismatch_details[:5]:
                        message += "\n• {} | پرونده: {} | ارسالی: {}".format(
                            str(detail.get("party_name") or "طرف حساب"),
                            str(detail.get("expected_phone_masked") or "—"),
                            str(detail.get("provided_phone_masked") or "—"),
                        )
                messagebox.showinfo("دریافت شماره‌های بله", message, parent=self.frame)

        def run_poll(remove_webhook=False):
            def done(value, error):
                if isinstance(error, MessagingWebhookConflict):
                    self.status_var.set("")
                    approved = ask_yes_no(
                        "وب‌هوک فعال بله",
                        str(error) + "\n\nآیا اجازه می‌دهید وب‌هوک حذف شود تا دریافت شماره‌ها با روش دریافت رویداد انجام شود؟ پیام‌های معوق حذف نخواهند شد.",
                        parent=self.frame,
                    )
                    if approved:
                        run_poll(remove_webhook=True)
                    return
                if error is not None:
                    self.status_var.set("")
                    self._error("دریافت شماره‌های بله", error)
                    return
                show_result(value)
            run_async(self.frame, lambda: self.service.sync_updates(remove_webhook=remove_webhook), done)

        run_poll(False)

    def unlink_contact(self):
        selection = self.contacts_tree.selection()
        if not selection:
            messagebox.showinfo("اتصال شماره‌ها", "ابتدا یک شماره را انتخاب کنید.", parent=self.frame)
            return
        if ask_yes_no("حذف اتصال", "اتصال این شماره حذف شود؟ شخص باید دوباره شمارهٔ خود را به ربات بدهد.",
                      parent=self.frame):
            self.service.unlink_contact(selection[0])
            self.reload()

    def _selected(self):
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo("گیرندگان مجاز", "ابتدا یک گیرنده را انتخاب کنید.", parent=self.frame)
            return None
        return next((row for row in self.recipients if row["id"] == selection[0]), None)

    def _recipient_form(self, title, recipient=None):
        dialog = _Dialog(self.frame, title, self.font_family, self.theme_name)
        name = tk.StringVar(value=recipient["display_name"] if recipient else "")
        chat = tk.StringVar(value=recipient["chat_id"] if recipient else "")
        dialog.caption("نام گیرنده")
        name_shell, name_entry = _build_bale_entry(dialog.body, name, self.font_family,
                                                   dialog.colors, justify="right", persian_input=True)
        name_shell.pack(fill="x", pady=(0, 5))
        dialog.caption("شناسهٔ عددی گفت‌وگو")
        chat_shell, chat_entry = _build_bale_entry(dialog.body, chat, self.font_family,
                                                   dialog.colors, justify="left", convert_digits=False)
        chat_shell.pack(fill="x", pady=(0, 5))

        def submit():
            try:
                if recipient:
                    self.service.update_recipient(recipient["id"], name.get(), chat.get())
                else:
                    self.service.add_recipient(name.get(), chat.get(), actor=self.actor_name)
            except MessagingError as exc:
                self._error(title, exc)
                return
            dialog.result = True
            dialog.close()
        dialog.buttons("ذخیره", submit)
        return dialog.show()

    def add_recipient(self):
        if self._recipient_form("گیرندهٔ جدید"):
            self.reload()

    def edit_recipient(self):
        row = self._selected()
        if row and self._recipient_form("ویرایش گیرنده", row):
            self.reload()

    def toggle_recipient(self):
        row = self._selected()
        if row:
            self.service.set_recipient_active(row["id"], not row["is_active"])
            self.reload()

    def delete_recipient(self):
        row = self._selected()
        if row and ask_yes_no("حذف گیرنده", "گیرندهٔ «{}» حذف شود؟".format(row["display_name"]),
                              parent=self.frame):
            self.service.delete_recipient(row["id"])
            self.reload()

# ----------------------------------------------------------------- صف خروجی
class OutboxFrame(_BaleBase):
    FILTERS = (("در انتظار، ناموفق و منتظر اتصال", (STATUS_PENDING, STATUS_FAILED, STATUS_AWAITING)), ("همهٔ پیام‌ها", None))

    def __init__(self, parent, service, permissions, font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", actor_name="", party_service=None):
        _BaleBase.__init__(self, parent, service, permissions, font_family, theme_name,
                           "صف پیام‌های خروجی", actor_name, party_service)
        bar = self._bar()
        self._button(bar, "پیام جدید", self.compose, manage=True)
        self._button(bar, "ارسال صف", self.send_queue, manage=True)
        self._button(bar, "تلاش مجدد", self.retry_selected, manage=True)
        self._button(bar, "لغو پیام", self.cancel_selected, manage=True, neutral=True)
        self._button(bar, "به‌روزرسانی", self.reload)
        self.filter_var = tk.StringVar(value=self.FILTERS[0][0])
        combo = ttk.Combobox(bar, textvariable=self.filter_var, state="readonly", justify="right", width=22,
                             values=[title for title, _s in self.FILTERS], font=(self.font_family, 9), style="RasmeBale.TCombobox")
        combo.pack(side="left", padx=4)
        combo.bind("<<ComboboxSelected>>", lambda _e: self.reload())
        # Keep immediate loading feedback near the toolbar, not below a tall
        # table where users cannot see it without scrolling.
        self._status_line()
        section = build_kodkhoda_section(self.content, "پیام‌های صف", self.font_family, self.theme_name, padx=8, pady=4)
        section.pack_configure(fill="both", expand=True)
        self.tree = self._table(section.content, (
            ("error", "خطا", 220), ("attempts", "تلاش", 60), ("category", "دسته", 80),
            ("text", "متن پیام", 320), ("status", "وضعیت", 90), ("recipient", "گیرنده", 150),
            ("time", "زمان ثبت", 150),
        ), "BaleOutbox", height=12)
        self._reload_generation = 0
        self._render_after_job = None
        # Treeview item IDs are UI-only identifiers. Keep the durable outbox IDs
        # separately so imported/legacy IDs can never break the Tk widget.
        self._row_id_by_iid = {}
        self.reload()

    def _statuses(self):
        return dict(self.FILTERS).get(self.filter_var.get())

    def reload(self):
        """Read the outbox off the UI thread and paint rows in guarded batches."""
        try:
            if not self.frame.winfo_exists():
                return
        except tk.TclError:
            return
        self._reload_generation = getattr(self, "_reload_generation", 0) + 1
        generation = self._reload_generation
        try:
            if self._render_after_job is not None:
                self.frame.after_cancel(self._render_after_job)
        except (tk.TclError, AttributeError):
            pass
        self._render_after_job = None
        statuses = self._statuses()
        self.status_var.set("در حال خواندن صف پیام‌ها؛ برنامه قابل استفاده است…")

        def done(rows, error):
            if generation != self._reload_generation:
                return
            try:
                if not self.frame.winfo_exists() or not self.tree.winfo_exists():
                    return
            except tk.TclError:
                return
            if error is not None:
                self.status_var.set("بارگذاری صف پیام‌ها ناموفق بود؛ جزئیات فنی ثبت شد.")
                _write_bale_ui_diagnostic("خواندن صف پیام‌های خروجی", type(error), error, error.__traceback__)
                self._error("صف پیام‌های خروجی", error)
                return

            try:
                self.rows = [row for row in (rows or ()) if isinstance(row, dict)]
                prepared = []
                row_id_by_iid = {}
                missing_id_count = 0
                for index, row in enumerate(self.rows):
                    row_id = str(row.get("id") or "").strip()
                    if not row_id:
                        missing_id_count += 1
                        continue
                    # Generated IDs are ASCII and deterministic for this render;
                    # actions map them back to the exact database row ID.
                    iid = "baleoutbox-{}".format(index)
                    row_id_by_iid[iid] = row_id
                    prepared.append((iid, (
                        short_text(row.get("last_error") or "—", 150),
                        to_persian_digits(row.get("attempts") or 0),
                        CATEGORY_TITLES.get(row.get("category"), "سیستمی"),
                        short_text(row.get("message_text")),
                        STATUS_TITLES.get(row.get("status"), "-"),
                        short_text(row.get("recipient_name") or "—", 90),
                        _persian_datetime(row.get("created_at")),
                    )))
                self.tree.delete(*self.tree.get_children())
                self._row_id_by_iid = row_id_by_iid
            except Exception as exc:
                self._row_id_by_iid = {}
                self.status_var.set("آماده‌سازی صف پیام‌ها ناموفق بود؛ جزئیات فنی ثبت شد.")
                _write_bale_ui_diagnostic("آماده‌سازی صف پیام‌های خروجی", type(exc), exc, exc.__traceback__)
                self._error("صف پیام‌های خروجی", exc)
                return

            cursor = {"index": 0}
            batch_size = 30
            render_failed = {"value": False}

            def paint_batch():
                self._render_after_job = None
                if generation != self._reload_generation:
                    return
                try:
                    if not self.frame.winfo_exists() or not self.tree.winfo_exists():
                        return
                    stop = min(len(prepared), cursor["index"] + batch_size)
                    for iid, values in prepared[cursor["index"]:stop]:
                        insert_kodkhoda_row(self.tree, "", "end", iid=iid, values=values)
                    cursor["index"] = stop
                    if stop < len(prepared):
                        self.status_var.set("در حال نمایش {} از {} پیام…".format(
                            to_persian_digits(stop), to_persian_digits(len(prepared))))
                        self._render_after_job = self.frame.after(1, paint_batch)
                    else:
                        label = "تعداد پیام‌ها {}".format(to_persian_digits(len(prepared)))
                        if missing_id_count:
                            label += "؛ {} ردیف بدون شناسه نمایش داده نشد".format(
                                to_persian_digits(missing_id_count))
                        self.status_var.set(label)
                except Exception as exc:
                    if render_failed["value"]:
                        return
                    render_failed["value"] = True
                    _write_bale_ui_diagnostic("رسم ردیف‌های صف پیام‌های خروجی", type(exc), exc, exc.__traceback__)
                    try:
                        self.status_var.set("نمایش صف پیام‌ها با خطا متوقف شد؛ جزئیات فنی ثبت شد.")
                    except tk.TclError:
                        pass
                    try:
                        self._error("صف پیام‌های خروجی", exc)
                    except tk.TclError:
                        pass
            try:
                self._render_after_job = self.frame.after_idle(paint_batch)
            except tk.TclError:
                self._render_after_job = None

        try:
            run_async(self.frame, lambda: self.service.list_outbox(statuses=statuses, limit=500), done)
        except Exception as exc:
            self.status_var.set("خواندن صف پیام‌ها شروع نشد؛ جزئیات فنی ثبت شد.")
            _write_bale_ui_diagnostic("شروع خواندن صف پیام‌های خروجی", type(exc), exc, exc.__traceback__)
            self._error("صف پیام‌های خروجی", exc)

    def _selected_ids(self):
        selected = list(self.tree.selection())
        ids = [self._row_id_by_iid[iid] for iid in selected if iid in self._row_id_by_iid]
        if not ids:
            messagebox.showinfo("صف پیام‌ها", "ابتدا یک یا چند پیام را انتخاب کنید.", parent=self.frame)
        return ids

    def compose(self):
        recipients = self.service.list_recipients(active_only=True)
        if not recipients:
            messagebox.showinfo("پیام جدید", "ابتدا در تنظیمات پیام‌رسان بله یک گیرندهٔ فعال تعریف کنید.",
                                parent=self.frame)
            return
        dialog = _Dialog(self.frame, "پیام جدید", self.font_family, self.theme_name, width=520)
        dialog.caption("گیرندگان")
        variables = {}
        for row in recipients:
            variable = tk.BooleanVar(value=False)
            variables[row["id"]] = variable
            _build_rtl_checkbox(dialog.body, row["display_name"], variable,
                                self.font_family, dialog.colors, font_size=10)
        selected_parties = self._party_picker(dialog)
        dialog.caption("متن پیام")
        editor_shell, text = _build_bale_message_editor(
            dialog.body, self.font_family, dialog.colors, height=8,
        )
        editor_shell.pack(fill="both", expand=True, pady=(0, 6))

        def submit():
            chosen = [rid for rid, variable in variables.items() if variable.get()]
            parties = list(selected_parties().values())
            body = text.get("1.0", "end")
            try:
                if not chosen and not parties:
                    raise MessagingError("حداقل یک گیرنده انتخاب کنید.")
                skipped = []
                if chosen:
                    self.service.enqueue(chosen, body, category="manual", actor=self.actor_name)
                if parties:
                    _ids, skipped = self.service.enqueue_for_parties(parties, body, category="manual",
                                                                     actor=self.actor_name)
            except MessagingError as exc:
                self._error("پیام جدید", exc)
                return
            if skipped:
                messagebox.showwarning("پیام جدید", "برای این اشخاص شمارهٔ موبایل معتبر ثبت نشده و پیام ساخته نشد:\n"
                                       + "\n".join(skipped), parent=dialog.window)
            dialog.result = True
            dialog.close()
        dialog.buttons("افزودن به صف", submit)
        if dialog.show():
            self.reload()

    def _party_picker(self, dialog):
        """انتخاب اشخاص از اطلاعات پایه؛ تابعی برمی‌گرداند که اشخاص انتخاب‌شده را می‌دهد."""
        chosen = {}
        if self.party_service is None:
            return lambda: chosen
        try:
            parties = [p for p in self.party_service.list_parties(search="", role="", status="فعال")]
        except Exception:
            return lambda: chosen
        dialog.caption("اشخاص (بر اساس شمارهٔ موبایل ثبت‌شده در اطلاعات پایه)")
        search_var = tk.StringVar()
        dialog.entry(search_var)
        listbox = tk.Listbox(dialog.body, selectmode="extended", height=7, exportselection=False,
                             font=(self.font_family, 10), justify="right")
        listbox.pack(fill="x", pady=(4, 0))
        visible = []
        linked_phones = {row["phone"] for row in self.service.list_contacts()}

        def label(party):
            phone = normalize_phone(party.get("mobile"))
            if not phone:
                state = "بدون شماره"
            else:
                state = "متصل" if phone in linked_phones else "منتظر اتصال"
            return "{} | {}".format(normalize_persian_display(party.get("display_name") or ""), state)

        def refill(*_args):
            needle = normalize_persian_display(search_var.get()).strip()
            listbox.delete(0, "end")
            visible.clear()
            for party in parties:
                if needle and needle not in normalize_persian_display(party.get("display_name") or ""):
                    continue
                visible.append(party)
                listbox.insert("end", label(party))
                if party["id"] in chosen:
                    listbox.selection_set("end")

        def on_select(_event=None):
            picked = set(listbox.curselection())
            for index, party in enumerate(visible):
                if index in picked:
                    chosen[party["id"]] = party
                else:
                    chosen.pop(party["id"], None)
        listbox.bind("<<ListboxSelect>>", on_select)
        search_var.trace_add("write", refill)
        refill()
        return lambda: chosen

    def send_queue(self):
        if not self.can_manage():
            messagebox.showwarning("عدم دسترسی", "مجوز ارسال یا مدیریت صف پیام‌های بله را ندارید.", parent=self.frame)
            return
        self.status_var.set("در حال ارسال پیام‌های صف...")

        def done(value, error):
            if error is not None:
                self.status_var.set("ارسال صف ناموفق بود.")
                self._error("ارسال صف", error)
                return
            self.reload()
            if value and value.get("busy"):
                self.status_var.set("صف توسط پردازش دیگری در حال ارسال است؛ چند لحظه بعد دوباره تلاش کنید.")
                return
            value = value or {}
            self.status_var.set("ارسال‌شده {} | ناموفق {} | در انتظار اتصال {}".format(
                to_persian_digits(value.get("sent", 0)), to_persian_digits(value.get("failed", 0)),
                to_persian_digits(value.get("awaiting", 0))))
        run_async(self.frame, self.service.process_outbox, done)

    def retry_selected(self):
        if not self.can_manage():
            messagebox.showwarning("عدم دسترسی", "مجوز تلاش مجدد برای پیام‌ها را ندارید.", parent=self.frame)
            return
        ids = self._selected_ids()
        if not ids:
            return
        try:
            self.service.retry(ids)
        except Exception as exc:
            self._error("تلاش مجدد پیام‌ها", exc)
            return
        self.status_var.set("در حال تلاش مجدد برای پیام‌های انتخاب‌شده...")

        def done(value, error):
            if error is not None:
                self.reload()
                self._error("تلاش مجدد پیام‌ها", error)
                return
            self.reload()
            value = value or {}
            if value.get("busy"):
                self.status_var.set("صف توسط پردازش دیگری در حال اجراست؛ پیام‌ها برای تلاش مجدد آماده ماندند.")
            else:
                self.status_var.set("تلاش مجدد پایان یافت؛ ارسال‌شده {} | ناموفق {}".format(
                    to_persian_digits(value.get("sent", 0)), to_persian_digits(value.get("failed", 0))))
        # Retry means reset selected failed rows and immediately attempt delivery,
        # rather than waiting for a later background tick with no user feedback.
        run_async(self.frame, lambda: self.service.process_outbox(
            limit=max(20, len(ids)), item_ids=ids), done)

    def cancel_selected(self):
        if not self.can_manage():
            messagebox.showwarning("عدم دسترسی", "مجوز لغو پیام‌های خروجی را ندارید.", parent=self.frame)
            return
        ids = self._selected_ids()
        if ids and ask_yes_no("لغو پیام", "پیام‌های انتخاب‌شده لغو شود؟", parent=self.frame):
            try:
                self.service.cancel(ids)
            except Exception as exc:
                self._error("لغو پیام‌ها", exc)
                return
            self.reload()


# ----------------------------------------------------------------- گزارش ارسال‌ها
class SendLogFrame(_BaleBase):
    STATUS_FILTERS = (("همه", None), ("ارسال‌شده", (STATUS_SENT,)), ("ناموفق", (STATUS_FAILED,)),
                      ("لغوشده", (STATUS_CANCELLED,)), ("در انتظار", (STATUS_PENDING,)))
    COLUMNS = (("time", "زمان"), ("recipient", "گیرنده"), ("status", "وضعیت"), ("category", "دسته"),
               ("text", "متن پیام"), ("error", "خطا"))
    TABLE_COLUMNS = (("error", "خطا", 190), ("text", "متن پیام", 270), ("category", "دسته", 90),
                     ("status", "وضعیت", 100), ("recipient", "گیرنده", 155), ("time", "زمان", 155))

    def __init__(self, parent, service, permissions, font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", actor_name="", party_service=None):
        _BaleBase.__init__(self, parent, service, permissions, font_family, theme_name,
                           "گزارش ارسال‌ها", actor_name, party_service)
        self.from_var, self.to_var = tk.StringVar(), tk.StringVar()
        self.filter_var = tk.StringVar(value=self.STATUS_FILTERS[0][0])
        self.rows = []
        self._reload_generation = 0
        self._render_after_job = None
        self._loading = False
        bar = self._bar()
        for caption, variable in (("از تاریخ", self.from_var), ("تا تاریخ", self.to_var)):
            holder = tk.Frame(bar, bg=self.colors["background"])
            holder.pack(side="right", padx=(0, 10))
            build_rtl_field_caption(holder, caption, font_family, 9, self.colors["background"],
                                    self.colors["text"], bold=True).pack(side="right", padx=(0, 4))
            date_input = build_jalali_date_input(holder, variable, font_family, theme_name, width=11,
                                                 clearable=True, bg=self.colors["background"])
            date_input.pack(side="right", padx=(0, 4))
        holder = tk.Frame(bar, bg=self.colors["background"])
        holder.pack(side="right", padx=(0, 10))
        build_rtl_field_caption(holder, "وضعیت پیام", font_family, 9, self.colors["background"],
                                self.colors["text"], bold=True).pack(anchor="e")
        combo = ttk.Combobox(holder, textvariable=self.filter_var, state="readonly", justify="right", width=14,
                             values=[title for title, _s in self.STATUS_FILTERS], font=(font_family, 10))
        combo.pack(ipady=2)
        combo.bind("<<ComboboxSelected>>", lambda _e: self.reload())
        actions = tk.Frame(bar, bg=self.colors["background"])
        actions.pack(side="left", pady=(14, 0))
        for title, command in (("اعمال", self.reload), ("چاپ / ذخیره PDF", self.print_report),
                               ("خروجی اکسل", self.export_excel)):
            build_rtl_caption_button(actions, title, command, font_family, 9,
                                     bg=self.colors["accent"]).pack(side="left", padx=(0, 6))
        self._status_line()
        section = build_kodkhoda_section(self.content, "سوابق ارسال پیام‌ها", self.font_family,
                                         self.theme_name, padx=8, pady=4)
        section.pack_configure(fill="both", expand=True)
        # A single themed Treeview replaces hundreds of nested Tk labels/frames.
        # This is substantially lighter on older Windows/Tk installations.
        self.tree = self._table(section.content, self.TABLE_COLUMNS, "BaleSendLog", height=14)
        self.reload()

    def _dates(self):
        try:
            start, end = parse_jalali_date(self.from_var.get()), parse_jalali_date(self.to_var.get())
        except ValueError as exc:
            messagebox.showwarning("گزارش ارسال‌ها", str(exc), parent=self.frame)
            return None
        if start and end and start > end:
            messagebox.showwarning("گزارش ارسال‌ها", "تاریخ شروع نباید بعد از تاریخ پایان باشد.", parent=self.frame)
            return None
        return (start.isoformat() if start else None, end.isoformat() if end else None)

    def reload(self):
        """Read records asynchronously and paint rows in small, guarded batches."""
        try:
            if not self.frame.winfo_exists():
                return
        except tk.TclError:
            return
        dates = self._dates()
        if dates is None:
            return
        if self._loading:
            # Ignore rapid duplicate clicks rather than launching competing reads/renders.
            self.status_var.set("گزارش ارسال‌ها در حال به‌روزرسانی است…")
            return
        self._loading = True
        self._reload_generation += 1
        generation = self._reload_generation
        try:
            if self._render_after_job is not None:
                self.frame.after_cancel(self._render_after_job)
        except (tk.TclError, AttributeError):
            pass
        self._render_after_job = None
        statuses = dict(self.STATUS_FILTERS).get(self.filter_var.get())
        self.status_var.set("در حال خواندن گزارش ارسال‌ها؛ برنامه قابل استفاده است…")

        def done(rows, error):
            if generation != self._reload_generation:
                return
            try:
                if not self.frame.winfo_exists():
                    return
            except tk.TclError:
                return
            self._loading = False
            if error is not None:
                self.status_var.set("گزارش ارسال‌ها بارگذاری نشد؛ جزئیات فنی در فایل خطا ثبت شد.")
                _write_bale_ui_diagnostic("خواندن گزارش ارسال‌ها", type(error), error, error.__traceback__)
                self._error("گزارش ارسال‌ها", error)
                return
            try:
                self.rows = list(rows or ())
                prepared = []
                ordered_keys = [key for key, _title, _width in self.TABLE_COLUMNS]
                for index, row in enumerate(self.rows):
                    display = {
                        "time": _persian_datetime(row.get("sent_at") or row.get("created_at")),
                        "recipient": row.get("recipient_name") or "—",
                        "status": STATUS_TITLES.get(row.get("status"), "-"),
                        "category": CATEGORY_TITLES.get(row.get("category"), "سیستمی"),
                        "text": short_text(row.get("message_text"), 110),
                        "error": short_text(row.get("last_error"), 110) if row.get("last_error") else "-",
                    }
                    # Use an ordinary generated IID for portability; IDs from imported
                    # legacy rows may contain characters Tk does not accept consistently.
                    prepared.append(("sendlog-{}".format(index), tuple(display[k] for k in ordered_keys)))
                self.tree.delete(*self.tree.get_children())
                cursor = {"index": 0}
                batch_size = 40
                def paint_batch():
                    self._render_after_job = None
                    if generation != self._reload_generation:
                        return
                    try:
                        if not self.frame.winfo_exists() or not self.tree.winfo_exists():
                            return
                    except tk.TclError:
                        return
                    try:
                        stop = min(len(prepared), cursor["index"] + batch_size)
                        for iid, values in prepared[cursor["index"]:stop]:
                            insert_kodkhoda_row(self.tree, "", "end", iid=iid, values=values)
                        cursor["index"] = stop
                        if stop < len(prepared):
                            self.status_var.set("در حال نمایش {} از {} سابقه…".format(
                                to_persian_digits(stop), to_persian_digits(len(prepared))))
                            self._render_after_job = self.frame.after(1, paint_batch)
                        else:
                            self.status_var.set("تعداد پیام‌ها {}".format(to_persian_digits(len(self.rows)))
                                if self.rows else "پیامی با این فیلترها ثبت نشده است.")
                    except Exception as exc:
                        self._loading = False
                        _write_bale_ui_diagnostic("رسم ردیف‌های گزارش ارسال‌ها", type(exc), exc, exc.__traceback__)
                        self.status_var.set("نمایش گزارش ارسال‌ها با خطا متوقف شد؛ جزئیات در فایل خطا ثبت شد.")
                        return
                self._render_after_job = self.frame.after_idle(paint_batch)
            except Exception as exc:
                _write_bale_ui_diagnostic("آماده‌سازی گزارش ارسال‌ها", type(exc), exc, exc.__traceback__)
                self.status_var.set("آماده‌سازی گزارش ارسال‌ها ناموفق بود؛ جزئیات در فایل خطا ثبت شد.")
                self._error("گزارش ارسال‌ها", exc)

        run_async(self.frame, lambda: self.service.list_outbox(
            statuses=statuses, start_date=dates[0], end_date=dates[1], limit=300), done)


    def _table_rows(self):
        return [{
            "time": _persian_datetime(row.get("sent_at") or row.get("created_at")),
            "recipient": row.get("recipient_name") or "—",
            "status": STATUS_TITLES.get(row.get("status"), "-"),
            "category": CATEGORY_TITLES.get(row.get("category"), "سیستمی"),
            "text": " ".join(str(row.get("message_text") or "").split()),
            "error": row.get("last_error") or "-",
        } for row in self.rows]

    def print_report(self):
        if not self.rows:
            messagebox.showinfo("گزارش ارسال‌ها", "ردیفی برای چاپ پیدا نشد.", parent=self.frame)
            return
        summary = "وضعیت: {} | تعداد: {}".format(self.filter_var.get(), to_persian_digits(len(self.rows)))
        if self.from_var.get().strip() or self.to_var.get().strip():
            summary += " | بازه: {} تا {}".format(self.from_var.get().strip() or "ابتدا",
                                                   self.to_var.get().strip() or "انتها")
        print_table_report(self.frame, "گزارش ارسال‌های پیام‌رسان", list(self.COLUMNS), self._table_rows(),
                           self.theme_name, filter_summary=summary, prepared_by=self.actor_name,
                           file_key="bale_send_log")

    def export_excel(self):
        if not self.rows:
            messagebox.showinfo("گزارش ارسال‌ها", "ردیفی برای خروجی پیدا نشد.", parent=self.frame)
            return
        path = filedialog.asksaveasfilename(parent=self.frame, defaultextension=".xlsx",
                                            filetypes=(("Excel", "*.xlsx"),), initialfile="گزارش ارسال‌ها.xlsx")
        if not path:
            return
        ordered = list(reversed(self.COLUMNS))
        headers = tuple(title for _k, title in ordered)
        rows = [tuple(row[key] for key, _t in ordered) for row in self._table_rows()]
        try:
            write_xlsx(path, "گزارش ارسال‌ها", headers, rows, self.colors,
                       footer_text="{} | تعداد: {}".format(FOOTER_TEXT, to_persian_digits(len(rows))))
            with zipfile.ZipFile(path, "r") as workbook:
                bad = workbook.testzip()
                if bad:
                    raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad))
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            messagebox.showerror("گزارش ارسال‌ها", "فایل اکسل ساخته نشد.\n{}".format(exc), parent=self.frame)
            return
        messagebox.showinfo("گزارش ارسال‌ها", "فایل اکسل ذخیره شد.", parent=self.frame)
