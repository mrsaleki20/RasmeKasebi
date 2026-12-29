"""صفحهٔ شناسنامهٔ رسم کاسبی، معرفی گروه تجاری الماس و راه‌های پشتیبانی."""
import tkinter as tk
from tkinter import messagebox, ttk
from datetime import datetime
import webbrowser
import threading

from rasme_kasebi_persian import __version__
from rasme_kasebi_persian.core.jalali import format_jalali, gregorian_to_jalali
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, build_kodkhoda_header, build_kodkhoda_section,
    build_rtl_field_caption, build_rtl_caption_button,
)
from rasme_shared_core.licensing import MODULE_CATALOG
from rasme_shared_core.support_context import (
    build_support_context, render_support_context_preview, request_support_context_link,
    support_context_connect_command,
)
from rasme_shared_core.persian_text import normalize_persian_display, to_persian_digits
from rasme_kasebi_persian.ui.rtl_text_runs import (
    create_directional_text_block, render_directional_text_block,
)


# محتوای معرفی و پشتیبانی میان رابط Tk و Qt مشترک است؛ متن‌های رسمی فقط یک‌بار نگهداری می‌شوند.
from rasme_kasebi_persian.ui.about_content import (
    COMPANY_NAME, COMPANY_TAGLINE, PRODUCT_TAGLINE, SUPPORT_BALE_USERNAME,
    SUPPORT_BALE_URL, COPYRIGHT_OWNER, COMPANY_INTRO_PARAGRAPHS,
    PRODUCT_INTRO_PARAGRAPHS, PRODUCT_FEATURES, VISION_PARAGRAPHS,
    PRODUCT_DESCRIPTION, SUPPORT_INSTRUCTIONS, LICENSE_STATUS_TITLES,
    LICENSE_TYPE_TITLES, MODULE_STATE_TITLES,
)

def _jalali_from_iso(value, empty_text="بدون انقضا"):
    text = str(value or "").strip()
    if not text:
        return empty_text
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone()
        return format_jalali(stamp.date(), persian_digits=True)
    except (ValueError, TypeError, OverflowError):
        return normalize_persian_display(text)


def _status_title(status):
    return LICENSE_STATUS_TITLES.get(str(status or ""), "نامشخص")


def _license_type_title(license_type):
    if not license_type:
        return "—"
    return LICENSE_TYPE_TITLES.get(str(license_type), normalize_persian_display(str(license_type)))


def _module_rows(evaluation):
    """Return explicitly granted commercial menu modules, not technical dependencies."""
    if evaluation is None:
        return []
    states = getattr(evaluation, "menu_module_states", None)
    if states is None:
        states = getattr(evaluation, "module_states", {})
    rows = []
    for code, item in MODULE_CATALOG.items():
        state = "active" if code == "core" else str((states or {}).get(code, "disabled"))
        if state not in ("active", "readonly"):
            continue
        title = item.get("title", code)
        if code == "core":
            title = "هستهٔ اصلی نرم‌افزار"
        rows.append((title, MODULE_STATE_TITLES.get(state, state), state))
    return rows


def _current_jalali_year():
    try:
        return to_persian_digits(str(gregorian_to_jalali(datetime.now().date())[0]))
    except Exception:
        return to_persian_digits(str(datetime.now().year))


class AboutFrame(object):
    def __init__(self, parent, license_service=None, data_directory="", device_fingerprint="",
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                 business_profile_service=None, current_user_name="", current_user_login=""):
        self.colors = theme_colors(theme_name)
        self.theme_name = theme_name
        self.font_family = font_family
        self.root = parent.winfo_toplevel()
        self.license_service = license_service
        self.data_directory = str(data_directory or "")
        self.device_fingerprint = str(device_fingerprint or "")
        self.business_profile_service = business_profile_service
        self.current_user_name = normalize_persian_display(current_user_name or "")
        self.current_user_login = str(current_user_login or "").strip()
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        build_kodkhoda_header(self.frame, "دربارهٔ نرم‌افزار", font_family, theme_name, height=72)

        self.evaluation = self._evaluate_license(license_service)
        self.rows = self._collect_rows(self.evaluation)
        self.module_rows = self._collect_modules(self.evaluation)
        self._wrap_labels = []

        # Keep the header and support actions visible while the full company profile scrolls.
        body = tk.Frame(self.frame, bg=self.colors["background"])
        body.pack(fill="both", expand=True, padx=5, pady=(0, 2))
        self.canvas = tk.Canvas(body, bg=self.colors["background"], highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        self.content = tk.Frame(self.canvas, bg=self.colors["background"])
        self._content_window = self.canvas.create_window((0, 0), window=self.content, anchor="nw")
        self.content.bind("<Configure>", self._update_scroll_region, add="+")
        self.canvas.bind("<Configure>", self._resize_content, add="+")

        self._build_intro()
        self._build_license_section()
        self._build_modules_section()
        self._build_support_section()
        self._build_footer()

        actions = tk.Frame(self.frame, bg=self.colors["background"])
        actions.pack(fill="x", padx=8, pady=(2, 6))
        self.support_send_button = build_rtl_caption_button(
            actions, "ارسال خودکار مشخصات به پشتیبانی", self.send_support_context, font_family, 9,
            bg=self.colors["accent"], fg=self.colors["navy"],
            hover_bg=self.colors["accent_soft"], active_bg=self.colors["accent"],
        )
        self.support_send_button.pack(side="right", padx=(0, 7))
        build_rtl_caption_button(
            actions, "کپی اطلاعات برای پشتیبانی", self.copy_info, font_family, 9,
            bg=self.colors["button"], fg=self.colors["button_text"],
            hover_bg=self.colors["accent_soft"], active_bg=self.colors["button"],
        ).pack(side="right")

    def _evaluate_license(self, license_service):
        if license_service is None:
            return None
        try:
            return license_service.evaluate()
        except Exception:
            return None

    def _collect_rows(self, evaluation):
        status = "وضعیت مجوز در دسترس نیست"
        license_type = "—"
        expiry = "—"
        remaining_days = "—"
        if evaluation is not None:
            status = _status_title(getattr(evaluation, "status", ""))
            raw_license_type = str(getattr(evaluation, "license_type", "") or "")
            license_type = _license_type_title(raw_license_type)
            if raw_license_type:
                expiry = _jalali_from_iso(getattr(evaluation, "expires_at", None))
                days = getattr(evaluation, "days_remaining", None)
                if raw_license_type == "perpetual" or getattr(evaluation, "expires_at", None) is None:
                    remaining_days = "بدون انقضا"
                elif days is not None:
                    remaining_days = "{} روز".format(to_persian_digits(str(max(0, int(days)))))
                else:
                    remaining_days = "نامشخص"
        rows = [
            ("نام نرم‌افزار", "رسم کاسبی"),
            ("نسخه", normalize_persian_display(__version__)),
            ("سازنده و مالک محصول", COMPANY_NAME),
            ("وضعیت مجوز", status),
            ("نوع مجوز", license_type),
            ("تاریخ انقضای مجوز", expiry),
            ("روزهای باقی‌مانده", remaining_days),
        ]
        if self.device_fingerprint:
            rows.append(("شناسه دستگاه", normalize_persian_display(self.device_fingerprint)))
        if self.data_directory:
            rows.append(("مسیر داده‌های محلی", normalize_persian_display(self.data_directory)))
        return rows

    def _collect_modules(self, evaluation):
        if evaluation is None:
            return []
        if getattr(evaluation, "status", "") == "development_unlocked":
            return None
        return _module_rows(evaluation)

    def _add_value_row(self, parent, caption, value, value_color=None, wraplength=800):
        row = tk.Frame(parent, bg=self.colors["surface"])
        row.pack(fill="x", pady=3)
        build_rtl_field_caption(
            row, caption, self.font_family, 9, self.colors["surface"],
            self.colors["muted"], bold=True,
        ).pack(side="right", padx=(0, 12), anchor="ne")
        value_label = create_directional_text_block(
            row, str(value), (self.font_family, 9), value_color or self.colors["text"],
            self.colors["surface"], wraplength,
        )
        value_label.pack(side="right", fill="x", expand=True, anchor="e")
        row.value_label = value_label
        self._register_wrap_label(value_label, 0.68)
        return row

    def _add_paragraph(self, parent, text, *, font_size=9, bold=False, color=None,
                       pady=(1, 4), width_fraction=0.93):
        label = create_directional_text_block(
            parent, text,
            (self.font_family, font_size, "bold") if bold else (self.font_family, font_size),
            color or self.colors["text"], self.colors["surface"], 760,
        )
        label.pack(fill="x", anchor="e", pady=pady)
        self._register_wrap_label(label, width_fraction)
        return label

    def _add_subheading(self, parent, text):
        return self._add_paragraph(
            parent, text, font_size=10, bold=True, color=self.colors["navy"],
            pady=(5, 2), width_fraction=0.94,
        )

    def _add_bullet(self, parent, title, description):
        row = tk.Frame(parent, bg=self.colors["surface"])
        row.pack(fill="x", pady=2)
        marker = tk.Label(
            row, text="•", font=(self.font_family, 10, "bold"),
            bg=self.colors["surface"], fg=self.colors["accent"], anchor="ne",
        )
        marker.pack(side="right", padx=(0, 5), anchor="ne")
        label = create_directional_text_block(
            row, "{}: {}".format(title, description), (self.font_family, 9),
            self.colors["text"], self.colors["surface"], 740,
        )
        label.pack(side="right", fill="x", expand=True, anchor="e")
        self._register_wrap_label(label, 0.91)
        return row

    def _build_intro(self):
        section = build_kodkhoda_section(
            self.content, "گروه تجاری الماس", self.font_family, self.theme_name, padx=5, pady=4,
        )
        self._add_paragraph(
            section.content, COMPANY_TAGLINE, font_size=12, bold=True,
            color=self.colors["navy"], pady=(3, 5),
        )
        for paragraph in COMPANY_INTRO_PARAGRAPHS:
            self._add_paragraph(section.content, paragraph)

        product = build_kodkhoda_section(
            self.content, "رسم کاسبی؛ فراتر از حسابداری، همراه کسب‌وکار شما",
            self.font_family, self.theme_name, padx=5, pady=4,
        )
        self._add_paragraph(
            product.content, PRODUCT_TAGLINE, font_size=11, bold=True,
            color=self.colors["navy"], pady=(3, 5),
        )
        for paragraph in PRODUCT_INTRO_PARAGRAPHS:
            self._add_paragraph(product.content, paragraph)

        features = build_kodkhoda_section(
            self.content, "چرا رسم کاسبی؟", self.font_family, self.theme_name, padx=5, pady=4,
        )
        self._add_paragraph(
            features.content,
            "آنچه رسم کاسبی را از یک نرم‌افزار حسابداری معمولی متمایز می‌کند، نگاه تخصصی آن به فرایندهای واقعی تجارت است.",
        )
        for title, description in PRODUCT_FEATURES:
            self._add_bullet(features.content, title, description)

        vision = build_kodkhoda_section(
            self.content, "چشم‌انداز ما؛ تجارت هوشمندتر، آینده‌ای روشن‌تر",
            self.font_family, self.theme_name, padx=5, pady=4,
        )
        for paragraph in VISION_PARAGRAPHS[:2]:
            self._add_paragraph(vision.content, paragraph)
        self._add_subheading(vision.content, "باور ما")
        self._add_paragraph(vision.content, VISION_PARAGRAPHS[2], bold=True, color=self.colors["navy"])
        self._add_paragraph(
            vision.content, COMPANY_TAGLINE, font_size=10, bold=True,
            color=self.colors["navy"], pady=(5, 2),
        )
        self._add_paragraph(
            vision.content, PRODUCT_TAGLINE, font_size=10, bold=True,
            color=self.colors["navy"], pady=(1, 5),
        )

    def _build_license_section(self):
        section = build_kodkhoda_section(
            self.content, "اطلاعات نرم‌افزار و مجوز", self.font_family,
            self.theme_name, padx=5, pady=4,
        )
        for caption, value in self.rows:
            if caption in ("شناسه دستگاه", "مسیر داده‌های محلی"):
                continue
            color = self.colors["text"]
            if caption == "وضعیت مجوز":
                raw_status = getattr(self.evaluation, "status", "") if self.evaluation is not None else ""
                if raw_status in ("active", "valid", "licensed"):
                    color = "#287A4B"
                elif raw_status in ("invalid", "unlicensed", "configuration_error", "expired_read_only"):
                    color = self.colors["danger"]
            self._add_value_row(section.content, caption, value, color)

    def _build_modules_section(self):
        section = build_kodkhoda_section(
            self.content, "امکانات فعال و مجاز", self.font_family,
            self.theme_name, padx=5, pady=4,
        )
        if self.module_rows is None:
            text = (
                "این نسخه در حالت توسعه اجرا شده است. فهرست امکانات این حالت ممکن است "
                "با امکانات مجاز در نسخهٔ تجاری یکسان نباشد."
            )
            note = create_directional_text_block(
                section.content, text, (self.font_family, 9), self.colors["muted"],
                self.colors["surface"], 700,
            )
            note.pack(fill="x", anchor="e", pady=3)
            self._register_wrap_label(note, 0.92)
            return
        if not self.module_rows:
            tk.Label(
                section.content, text="امکان فعال اضافه‌ای برای نمایش پیدا نشد.",
                font=(self.font_family, 9), bg=self.colors["surface"],
                fg=self.colors["muted"], anchor="e", justify="right",
            ).pack(fill="x", anchor="e", pady=3)
            return
        for title, state_title, state in self.module_rows:
            line = tk.Frame(section.content, bg=self.colors["surface"])
            line.pack(fill="x", pady=2)
            color = "#287A4B" if state == "active" else self.colors["muted"]
            tk.Label(
                line, text=state_title, font=(self.font_family, 8, "bold"),
                bg=self.colors["accent_soft"] if state == "active" else self.colors["row_alt"],
                fg=color, padx=7, pady=2,
            ).pack(side="right", padx=(0, 2))
            module_label = create_directional_text_block(
                line, title, (self.font_family, 9), self.colors["text"],
                self.colors["surface"], 600,
            )
            module_label.pack(side="right", fill="x", expand=True, padx=(0, 8))
            self._register_wrap_label(module_label, 0.78)

    def _build_support_section(self):
        section = build_kodkhoda_section(
            self.content, "ارتباط با گروه تجاری الماس و پشتیبانی", self.font_family,
            self.theme_name, padx=5, pady=4,
        )
        self._add_paragraph(
            section.content, SUPPORT_INSTRUCTIONS, font_size=9, pady=(2, 6),
        )
        self._add_value_row(section.content, "شناسه ربات پشتیبانی بله", SUPPORT_BALE_USERNAME)

        actions = tk.Frame(section.content, bg=self.colors["surface"])
        actions.pack(fill="x", anchor="e", pady=(6, 4))
        build_rtl_caption_button(
            actions, "ورود به ربات پشتیبانی بله", self.open_bale_support,
            self.font_family, 9, bg=self.colors["accent"], fg=self.colors["navy"],
            hover_bg=self.colors["accent_soft"], active_bg=self.colors["accent"],
        ).pack(side="right", padx=(0, 7))
        build_rtl_caption_button(
            actions, "کپی اطلاعات برای ارسال به پشتیبانی", self.copy_info,
            self.font_family, 9, bg=self.colors["button"], fg=self.colors["button_text"],
            hover_bg=self.colors["accent_soft"], active_bg=self.colors["button"],
        ).pack(side="right", padx=(0, 7))
        self.support_actions = actions

    def _build_footer(self):
        year = _current_jalali_year()
        label = "© {} {} | کلیه حقوق این نرم‌افزار محفوظ است.".format(year, COPYRIGHT_OWNER)
        tk.Label(
            self.content, text=label, font=(self.font_family, 8),
            bg=self.colors["background"], fg=self.colors["muted"], anchor="center", justify="center",
        ).pack(fill="x", padx=6, pady=(5, 8))

    def _register_wrap_label(self, label, width_fraction=0.85):
        self._wrap_labels.append((label, float(width_fraction)))

    def _update_scroll_region(self, _event=None):
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except tk.TclError:
            pass

    def _resize_content(self, event):
        width = max(1, int(event.width))
        try:
            self.canvas.itemconfigure(self._content_window, width=width)
        except tk.TclError:
            pass
        for label, fraction in list(self._wrap_labels):
            try:
                if not label.winfo_exists():
                    continue
                target_width = max(220, int(width * fraction))
                if hasattr(label, "_rasme_directional_source"):
                    previous_width = int(getattr(label, "_rasme_directional_max_width", target_width) or target_width)
                    if abs(target_width - previous_width) >= 20:
                        render_directional_text_block(label, max_width=target_width)
                else:
                    label.configure(wraplength=target_width)
            except (tk.TclError, AttributeError, TypeError, ValueError):
                continue

    def _copy_to_clipboard(self, value):
        self.root.clipboard_clear()
        self.root.clipboard_append(str(value))
        self.root.update_idletasks()

    def open_bale_support(self):
        try:
            opened = webbrowser.open(SUPPORT_BALE_URL, new=2)
        except Exception:
            opened = False
        if not opened:
            try:
                messagebox.showinfo(
                    "پشتیبانی بله",
                    "بازکردن خودکار بله انجام نشد. برنامهٔ بله را باز کنید و شناسهٔ @almas_servicebot را جست‌وجو کنید.",
                    parent=self.frame,
                )
            except Exception:
                pass

    def _support_business_name(self):
        try:
            profile = self.business_profile_service.get_profile() if self.business_profile_service else None
            return normalize_persian_display((profile or {}).get("business_name") or "")
        except Exception:
            return ""

    def collect_support_info(self):
        """Build an opt-in support summary; never include device IDs or local paths."""
        row_values = {caption: value for caption, value in self.rows}
        business_name = self._support_business_name()
        lines = [
            "رسم کاسبی — اطلاعات برای پشتیبانی",
            "نام بنگاه: {}".format(business_name or "ثبت نشده"),
            "نام کاربر برنامه: {}".format(self.current_user_name or "ثبت نشده"),
            "نام کاربری برنامه: {}".format(self.current_user_login or "ثبت نشده"),
            "نسخه نرم‌افزار: {}".format(row_values.get("نسخه", normalize_persian_display(__version__))),
            "نوع مجوز: {}".format(row_values.get("نوع مجوز", "نامشخص")),
            "وضعیت مجوز: {}".format(row_values.get("وضعیت مجوز", "نامشخص")),
            "تاریخ انقضا: {}".format(row_values.get("تاریخ انقضای مجوز", "نامشخص")),
            "روزهای باقی‌مانده: {}".format(row_values.get("روزهای باقی‌مانده", "نامشخص")),
            "سازنده و مالک محصول: {}".format(COMPANY_NAME),
            "مسیر ارتباط و پشتیبانی: فقط ربات بله {}".format(SUPPORT_BALE_USERNAME),
        ]
        if self.module_rows is None:
            lines.append("وضعیت امکانات: حالت توسعه؛ فهرست مجوز تجاری قطعی نیست")
        elif self.module_rows:
            lines.append("امکانات فعال/فقط‌خواندنی:")
            lines.extend("{} — {}".format(title, state_title) for title, state_title, _state in self.module_rows)
        return "\n".join(lines)


    def _build_approved_support_context(self):
        row_values = {caption: value for caption, value in self.rows}
        modules = []
        for item in self.module_rows or []:
            if len(item) >= 3:
                modules.append({"title": item[0], "state": item[2]})
        return build_support_context(
            software_version=row_values.get("نسخه", __version__),
            business_name=self._support_business_name(),
            login_username=self.current_user_login,
            login_display_name=self.current_user_name,
            license_type=row_values.get("نوع مجوز", "نامشخص"),
            license_status=row_values.get("وضعیت مجوز", "نامشخص"),
            license_expiry_jalali=row_values.get("تاریخ انقضای مجوز", "بدون انقضا"),
            license_days_remaining=row_values.get("روزهای باقی‌مانده", "نامشخص"),
            modules=modules,
            user_approved=True,
        )

    def send_support_context(self):
        """After explicit preview/approval, create a one-time Bale pairing link."""
        try:
            context = self._build_approved_support_context()
            preview = render_support_context_preview(context)
        except Exception as exc:
            messagebox.showerror("اطلاعات پشتیبانی", str(exc), parent=self.frame)
            return
        question = preview + "\n\nبا ارسال این اطلاعات موافق هستید؟"
        if not messagebox.askyesno("تأیید ارسال اطلاعات به پشتیبانی", question, parent=self.frame):
            return

        try:
            self.support_send_button.configure(state="disabled", text="در حال آماده‌سازی…")
        except tk.TclError:
            pass

        def worker():
            try:
                start_url = request_support_context_link(context)
                connect_command = support_context_connect_command(start_url)
                error = None
            except Exception as exc:
                start_url = ""
                connect_command = ""
                error = str(exc)

            def finish():
                try:
                    self.support_send_button.configure(state="normal", text="ارسال خودکار مشخصات به پشتیبانی")
                except tk.TclError:
                    pass
                if error:
                    try:
                        messagebox.showerror("ارسال اطلاعات پشتیبانی", error, parent=self.frame)
                    except tk.TclError:
                        pass
                    return
                try:
                    opened = webbrowser.open(start_url, new=2)
                except Exception:
                    opened = False
                try:
                    self._copy_to_clipboard(connect_command)
                except Exception:
                    pass
                if opened:
                    messagebox.showinfo(
                        "اتصال اطلاعات پشتیبانی",
                        "درخواست اطلاعات با موفقیت آماده شد و ربات بله باز شد. اگر اطلاعات به‌صورت خودکار متصل نشد و فقط منوی دکمه‌ای ربات را دیدید، در همان گفت‌وگو فرمانی را که اکنون در حافظهٔ کپی است جای‌گذاری و ارسال کنید.\n\n"
                        "پس از ارسال فرمان، ربات پیام تأیید اتصال اطلاعات رسم کاسبی را نمایش می‌دهد. کد فقط یک‌بار و تا ۱۰ دقیقه معتبر است.",
                        parent=self.frame,
                    )
                else:
                    messagebox.showwarning(
                        "بازکردن بله انجام نشد",
                        "اطلاعات با موفقیت آماده شده و فرمان یک‌بارمصرف اتصال در حافظهٔ کپی قرار گرفت. برنامه بله را باز کنید، گفت‌وگوی ربات @almas_servicebot را باز کنید و فرمان کپی‌شده را جای‌گذاری و ارسال کنید.",
                        parent=self.frame,
                    )
            try:
                self.root.after(0, finish)
            except Exception:
                pass

        threading.Thread(target=worker, name="almas-support-context", daemon=True).start()

    def copy_info(self):
        try:
            self._copy_to_clipboard(self.collect_support_info())
            messagebox.showinfo(
                "اطلاعات پشتیبانی",
                "اطلاعات بنگاه، کاربر برنامه، نسخه و مجوز کپی شد. برای ارسال، آن را در گفت‌وگوی ربات بله جای‌گذاری کنید.",
                parent=self.frame,
            )
        except tk.TclError:
            try:
                messagebox.showerror("اطلاعات پشتیبانی", "کپی اطلاعات انجام نشد؛ دوباره تلاش کن.", parent=self.frame)
            except tk.TclError:
                pass
