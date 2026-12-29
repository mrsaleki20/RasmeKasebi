"""Qt version of the approved About page; business services are injected, never fabricated."""

from datetime import datetime
import threading
import webbrowser

from rasme_kasebi_persian import __version__
from rasme_kasebi_persian.core.jalali import format_jalali, gregorian_to_jalali
from rasme_kasebi_persian.ui.about_content import (
    COMPANY_NAME, COMPANY_TAGLINE, PRODUCT_TAGLINE, SUPPORT_BALE_USERNAME,
    SUPPORT_BALE_URL, COPYRIGHT_OWNER, COMPANY_INTRO_PARAGRAPHS,
    PRODUCT_INTRO_PARAGRAPHS, PRODUCT_FEATURES, VISION_PARAGRAPHS,
    PRODUCT_DESCRIPTION, SUPPORT_INSTRUCTIONS, LICENSE_STATUS_TITLES,
    LICENSE_TYPE_TITLES, MODULE_STATE_TITLES,
)
from rasme_shared_core.licensing import MODULE_CATALOG
from rasme_shared_core.support_context import (
    build_support_context, render_support_context_preview, request_support_context_link,
    support_context_connect_command,
)
from rasme_shared_core.persian_text import normalize_persian_display, to_persian_digits

from .qt_compat import (
    QApplication, QWidget, QFrame, QLabel, QPushButton, QVBoxLayout, QHBoxLayout,
    QObject, Signal,
    QScrollArea, QMessageBox, RIGHT_TO_LEFT, FRAME_STYLED_PANEL, FRAME_NO_FRAME,
    SCROLLBAR_ALWAYS_OFF, POINTING_HAND_CURSOR, MESSAGE_YES, MESSAGE_NO,
)
from .qt_rtl import (
    apply_physical_rtl, align_label_right, align_label_center, align_button_right,
    add_rtl_row, mark_horizontal_layout_host_ltr, mark_physical_ltr,
)
from .qt_theme import resolve_theme
from .language_style import register_static_caption


class _SupportContextSignals(QObject):
    finished = Signal(str, str, str)


class QtAboutScreen(QWidget):
    """Company/product profile and support page migrated from the Tk source.

    ``license_service`` is optional and is deliberately not auto-created. The
    standalone Qt preview has no access to the operational license session, so
    it reports that information as unavailable rather than guessing.
    """

    def __init__(self, theme_name=None, license_service=None, data_directory="",
                 device_fingerprint="", parent=None, business_profile_service=None,
                 current_user_name="", current_user_login=""):
        super(QtAboutScreen, self).__init__(parent)
        self.theme_name, self.colors = resolve_theme(theme_name)
        self.license_service = license_service
        self.data_directory = str(data_directory or "")
        self.device_fingerprint = str(device_fingerprint or "")
        self.business_profile_service = business_profile_service
        self.current_user_name = normalize_persian_display(current_user_name or "")
        self.current_user_login = str(current_user_login or "").strip()
        self._support_thread = None
        self._support_signals = _SupportContextSignals(self)
        self._support_signals.finished.connect(self._finish_support_context)
        self.support_send_button = None
        self.evaluation = self._evaluate_license()
        self.rows = self._collect_rows()
        self.module_rows = self._collect_modules()
        self.setObjectName("rasmeAboutPage")
        self.setLayoutDirection(RIGHT_TO_LEFT)
        self._build_ui()
        apply_physical_rtl(self, recursive=True)

    def _evaluate_license(self):
        if self.license_service is None:
            return None
        try:
            return self.license_service.evaluate()
        except Exception:
            return None

    def _collect_rows(self):
        status = "وضعیت مجوز در دسترس نیست"
        license_type = "—"
        expiry = "—"
        remaining_days = "—"
        if self.evaluation is not None:
            status = LICENSE_STATUS_TITLES.get(
                str(getattr(self.evaluation, "status", "") or ""), "نامشخص"
            )
            raw_type = str(getattr(self.evaluation, "license_type", "") or "")
            license_type = LICENSE_TYPE_TITLES.get(
                raw_type, normalize_persian_display(raw_type) if raw_type else "—"
            )
            if raw_type:
                expiry = self._jalali_from_iso(getattr(self.evaluation, "expires_at", None))
                days = getattr(self.evaluation, "days_remaining", None)
                if raw_type == "perpetual" or getattr(self.evaluation, "expires_at", None) is None:
                    remaining_days = "بدون انقضا"
                elif days is not None:
                    remaining_days = "{} روز".format(to_persian_digits(str(max(0, int(days)))))
                else:
                    remaining_days = "نامشخص"
        rows = [
            ("نام نرم‌افزار", "رسم کاسبی"),
            ("نسخه", to_persian_digits(__version__)),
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

    def _collect_modules(self):
        if self.evaluation is None:
            return []
        if getattr(self.evaluation, "status", "") == "development_unlocked":
            return None
        states = getattr(self.evaluation, "menu_module_states", None)
        if states is None:
            states = getattr(self.evaluation, "module_states", {})
        rows = []
        for code, item in MODULE_CATALOG.items():
            state = "active" if code == "core" else str((states or {}).get(code, "disabled"))
            if state not in ("active", "readonly"):
                continue
            title = "هستهٔ اصلی نرم‌افزار" if code == "core" else item.get("title", code)
            rows.append((title, MODULE_STATE_TITLES.get(state, state), state))
        return rows

    @staticmethod
    def _jalali_from_iso(value, empty_text="بدون انقضا"):
        raw = str(value or "").strip()
        if not raw:
            return empty_text
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if stamp.tzinfo is not None:
                stamp = stamp.astimezone()
            return format_jalali(stamp.date(), persian_digits=True)
        except (ValueError, TypeError, OverflowError):
            return normalize_persian_display(raw)

    @staticmethod
    def _current_jalali_year():
        try:
            year = gregorian_to_jalali(datetime.now().date())[0]
        except Exception:
            year = datetime.now().year
        return to_persian_digits(str(year))

    def _label(self, text, *, bold=False, muted=False, centered=False, object_name=None, translatable=True):
        label = QLabel(str(text or ""))
        if translatable and text:
            register_static_caption(label, str(text))
        label.setWordWrap(True)
        if object_name:
            label.setObjectName(object_name)
        if centered:
            align_label_center(label)
        else:
            align_label_right(label)
        if bold:
            font = label.font()
            font.setBold(True)
            label.setFont(font)
        if muted:
            self._apply_label_color(label, "muted")
        return label

    def _apply_label_color(self, label, role):
        if label is None:
            return
        if role in self.colors:
            label.setProperty("rasme_theme_color_role", role)
            label.setStyleSheet("color: {};".format(self.colors[role]))

    def update_theme(self, theme_name):
        """Refresh theme-derived text accents when the dashboard theme changes."""
        self.theme_name, self.colors = resolve_theme(theme_name)
        for label in self.findChildren(QLabel):
            role = label.property("rasme_theme_color_role")
            if role in self.colors:
                label.setStyleSheet("color: {};".format(self.colors[role]))
        self.update()

    def _section(self, title):
        frame = QFrame()
        frame.setObjectName("rasmeCard")
        frame.setFrameShape(FRAME_STYLED_PANEL)
        frame.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(15, 13, 15, 13)
        layout.setSpacing(8)
        layout.addWidget(self._label(title, bold=True, object_name="rasmeSectionTitle"))
        return frame, layout

    def _add_paragraph(self, layout, text, *, bold=False, muted=False, color=None):
        label = self._label(text, bold=bold, muted=muted)
        if color:
            role = next((name for name, value in self.colors.items() if value == color), None)
            if role:
                self._apply_label_color(label, role)
            else:
                label.setStyleSheet("color: {};".format(color))
        layout.addWidget(label)
        return label

    def _add_value_row(self, layout, caption, value, *, value_color=None):
        row_host = QWidget()
        row_host.setObjectName("rasmeAboutValueRowHost")
        mark_horizontal_layout_host_ltr(row_host)
        row = QHBoxLayout(row_host)
        row.setContentsMargins(0, 3, 0, 3)
        row.setSpacing(12)
        caption_label = self._label(caption, bold=True)
        value_label = self._label(value, translatable=False)
        if caption in ("شناسه دستگاه", "مسیر داده‌های محلی", "ربات پشتیبانی در بله"):
            mark_physical_ltr(value_label)
        if value_color:
            role = next((name for name, value in self.colors.items() if value == value_color), None)
            if role:
                self._apply_label_color(value_label, role)
            else:
                value_label.setStyleSheet("color: {};".format(value_color))
        add_rtl_row(row, [caption_label, value_label])
        row.setStretch(1, 1)
        layout.addWidget(row_host)
        return row_host

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        header, header_layout = self._section("دربارهٔ نرم‌افزار")
        header_layout.addWidget(self._label(
            "معرفی گروه تجاری الماس، محصول رسم کاسبی و راه‌های ارتباط با پشتیبانی.",
            muted=True,
        ))
        outer.addWidget(header)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("rasmeAboutScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(SCROLLBAR_ALWAYS_OFF)
        self.scroll.setFrameShape(FRAME_NO_FRAME)
        self.scroll.setLayoutDirection(RIGHT_TO_LEFT)
        body = QWidget()
        body.setObjectName("rasmeAboutBody")
        body.setLayoutDirection(RIGHT_TO_LEFT)
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(2, 1, 8, 8)
        body_layout.setSpacing(10)

        body_layout.addWidget(self._build_company_section())
        body_layout.addWidget(self._build_product_section())
        body_layout.addWidget(self._build_features_section())
        body_layout.addWidget(self._build_vision_section())
        body_layout.addWidget(self._build_license_section())
        body_layout.addWidget(self._build_modules_section())
        body_layout.addWidget(self._build_support_section())
        body_layout.addWidget(self._build_footer())
        body_layout.addStretch(1)
        self.scroll.setWidget(body)
        outer.addWidget(self.scroll, 1)
        outer.addWidget(self._build_actions())

    def _build_company_section(self):
        frame, layout = self._section(COMPANY_NAME)
        self._add_paragraph(layout, COMPANY_TAGLINE, bold=True, color=self.colors["primary"])
        for paragraph in COMPANY_INTRO_PARAGRAPHS:
            self._add_paragraph(layout, paragraph)
        return frame

    def _build_product_section(self):
        frame, layout = self._section("رسم کاسبی؛ فراتر از حسابداری، همراه کسب‌وکار شما")
        self._add_paragraph(layout, PRODUCT_TAGLINE, bold=True, color=self.colors["primary"])
        self._add_paragraph(layout, PRODUCT_DESCRIPTION, muted=True)
        for paragraph in PRODUCT_INTRO_PARAGRAPHS:
            self._add_paragraph(layout, paragraph)
        return frame

    def _build_features_section(self):
        frame, layout = self._section("چرا رسم کاسبی؟")
        self._add_paragraph(
            layout,
            "آنچه رسم کاسبی را از یک نرم‌افزار حسابداری معمولی متمایز می‌کند، نگاه تخصصی آن به فرایندهای واقعی تجارت است.",
        )
        for title, description in PRODUCT_FEATURES:
            line_host = QWidget()
            line_host.setLayoutDirection(RIGHT_TO_LEFT)
            line = QVBoxLayout(line_host)
            line.setContentsMargins(0, 2, 0, 2)
            line.setSpacing(2)
            self._add_paragraph(line, "•  " + title, bold=True, color=self.colors["primary"])
            self._add_paragraph(line, description)
            layout.addWidget(line_host)
        return frame

    def _build_vision_section(self):
        frame, layout = self._section("چشم‌انداز ما؛ تجارت هوشمندتر، آینده‌ای روشن‌تر")
        for paragraph in VISION_PARAGRAPHS[:2]:
            self._add_paragraph(layout, paragraph)
        self._add_paragraph(layout, "باور ما", bold=True, color=self.colors["primary"])
        self._add_paragraph(layout, VISION_PARAGRAPHS[2], bold=True)
        self._add_paragraph(layout, COMPANY_TAGLINE, bold=True, color=self.colors["primary"])
        self._add_paragraph(layout, PRODUCT_TAGLINE, bold=True, color=self.colors["primary"])
        return frame

    def _build_license_section(self):
        frame, layout = self._section("اطلاعات نرم‌افزار و مجوز")
        for caption, value in self.rows:
            if caption in ("شناسه دستگاه", "مسیر داده‌های محلی"):
                continue
            color = None
            if caption == "وضعیت مجوز" and self.evaluation is not None:
                raw_status = str(getattr(self.evaluation, "status", "") or "")
                if raw_status in ("active", "valid", "licensed"):
                    color = self.colors["success"]
                elif raw_status in ("invalid", "unlicensed", "configuration_error", "expired_read_only", "partially_expired_read_only", "expired_locked", "partially_expired_locked"):
                    color = self.colors["danger"]
            self._add_value_row(layout, caption, value, value_color=color)
        if self.evaluation is None:
            self._add_paragraph(
                layout,
                "در این پیش‌نمایش، سرویس مجوز برنامهٔ عملیاتی متصل نیست؛ برای همین وضعیت واقعی مجوز نمایش داده نمی‌شود.",
                muted=True,
            )
        return frame

    def _build_modules_section(self):
        frame, layout = self._section("امکانات فعال و مجاز")
        if self.module_rows is None:
            self._add_paragraph(
                layout,
                "این نسخه در حالت توسعه اجرا شده است. فهرست امکانات این حالت ممکن است با امکانات مجاز در نسخهٔ تجاری یکسان نباشد.",
                muted=True,
            )
            return frame
        if not self.module_rows:
            self._add_paragraph(
                layout,
                "فهرست امکانات مجاز در این پیش‌نمایش در دسترس نیست؛ پس هیچ امکانی به‌صورت حدسی فعال نشان داده نمی‌شود.",
                muted=True,
            )
            return frame
        for title, state_title, state in self.module_rows:
            self._add_value_row(
                layout, title, state_title,
                value_color=self.colors["success"] if state == "active" else self.colors["muted"],
            )
        return frame

    def _build_support_section(self):
        frame, layout = self._section("ارتباط با گروه تجاری الماس و پشتیبانی")
        self._add_paragraph(layout, SUPPORT_INSTRUCTIONS)
        self._add_value_row(layout, "شناسه ربات پشتیبانی بله", SUPPORT_BALE_USERNAME)
        return frame

    def _build_footer(self):
        frame = QFrame()
        frame.setObjectName("rasmeAboutFooter")
        frame.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(4, 6, 4, 6)
        label = self._label(
            "© {} {} | کلیه حقوق این نرم‌افزار محفوظ است.".format(
                self._current_jalali_year(), COPYRIGHT_OWNER
            ),
            muted=True,
            centered=True,
            translatable=False,
        )
        layout.addWidget(label)
        return frame

    def _build_actions(self):
        frame = QFrame()
        frame.setObjectName("rasmeAboutActions")
        frame.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(0, 3, 0, 0)
        layout.setSpacing(6)
        for caption, callback in (
            ("ارسال خودکار مشخصات به پشتیبانی", self.send_support_context),
            ("ورود به ربات پشتیبانی بله", self.open_bale_support),
            ("کپی اطلاعات برای ارسال به پشتیبانی", self.copy_info),
        ):
            row_host = QWidget()
            mark_horizontal_layout_host_ltr(row_host)
            row = QHBoxLayout(row_host)
            row.setContentsMargins(0, 0, 0, 0)
            button = QPushButton(caption)
            if caption == "ارسال خودکار مشخصات به پشتیبانی":
                self.support_send_button = button
            register_static_caption(button, caption)
            button.setObjectName("rasmeActionButton")
            button.setCursor(POINTING_HAND_CURSOR)
            button.setMinimumHeight(36)
            align_button_right(button, padding=12)
            button.clicked.connect(lambda checked=False, handler=callback: handler())
            add_rtl_row(row, [button])
            layout.addWidget(row_host)
        return frame

    def _copy_text(self, value):
        QApplication.clipboard().setText(str(value))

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
        """Submit the approved support metadata from the operational Qt page."""
        if self._support_thread is not None and self._support_thread.is_alive():
            return
        try:
            context = self._build_approved_support_context()
            preview = render_support_context_preview(context)
        except Exception as exc:
            QMessageBox.warning(self, "اطلاعات پشتیبانی", str(exc))
            return
        answer = QMessageBox.question(
            self, "تأیید ارسال اطلاعات به پشتیبانی",
            preview + "\n\nبا ارسال این اطلاعات موافق هستید؟",
            MESSAGE_YES | MESSAGE_NO, MESSAGE_NO,
        )
        if answer != MESSAGE_YES:
            return
        if self.support_send_button is not None:
            self.support_send_button.setEnabled(False)
            self.support_send_button.setText("در حال آماده‌سازی…")

        def worker():
            try:
                start_url = request_support_context_link(context)
                command = support_context_connect_command(start_url)
                error = ""
            except Exception as exc:
                start_url, command, error = "", "", str(exc)
            self._support_signals.finished.emit(start_url, command, error)

        self._support_thread = threading.Thread(
            target=worker, name="RasmeQtSupportContext", daemon=True
        )
        self._support_thread.start()

    def _finish_support_context(self, start_url, command, error):
        self._support_thread = None
        if self.support_send_button is not None:
            self.support_send_button.setEnabled(True)
            self.support_send_button.setText("ارسال خودکار مشخصات به پشتیبانی")
        if error:
            QMessageBox.warning(self, "ارسال اطلاعات پشتیبانی", error)
            return
        try:
            self._copy_text(command)
        except Exception:
            pass
        try:
            opened = webbrowser.open(start_url, new=2)
        except Exception:
            opened = False
        if opened:
            QMessageBox.information(
                self, "اتصال اطلاعات پشتیبانی",
                "درخواست اطلاعات با موفقیت آماده شد و ربات بله باز شد. اگر اطلاعات به‌صورت خودکار متصل نشد و فقط منوی دکمه‌ای ربات را دیدید، در همان گفت‌وگو فرمانی را که اکنون در حافظهٔ کپی است جای‌گذاری و ارسال کنید.\n\n"
                "پس از ارسال فرمان، ربات پیام تأیید اتصال اطلاعات رسم کاسبی را نمایش می‌دهد. کد فقط یک‌بار و تا ۱۰ دقیقه معتبر است.",
            )
        else:
            QMessageBox.information(
                self, "بازکردن بله انجام نشد",
                "اطلاعات با موفقیت آماده شده و فرمان یک‌بارمصرف اتصال در حافظهٔ کپی قرار گرفت. برنامه بله را باز کنید، گفت‌وگوی ربات @almas_servicebot را باز کنید و فرمان کپی‌شده را جای‌گذاری و ارسال کنید.",
            )

    def open_bale_support(self):
        try:
            opened = webbrowser.open(SUPPORT_BALE_URL, new=2)
        except Exception:
            opened = False
        if not opened:
            QMessageBox.information(
                self,
                "پشتیبانی بله",
                "بازکردن خودکار بله انجام نشد. برنامهٔ بله را باز کنید و شناسهٔ @almas_servicebot را جست‌وجو کنید.",
            )

    def _support_business_name(self):
        try:
            profile = self.business_profile_service.get_profile() if self.business_profile_service else None
            return normalize_persian_display((profile or {}).get("business_name") or "")
        except Exception:
            return ""

    def collect_support_info(self):
        """Build an opt-in support summary without hardware IDs or local paths."""
        row_values = {caption: value for caption, value in self.rows}
        lines = [
            "رسم کاسبی — اطلاعات برای پشتیبانی",
            "نام بنگاه: {}".format(self._support_business_name() or "ثبت نشده"),
            "نام کاربر برنامه: {}".format(self.current_user_name or "ثبت نشده"),
            "نام کاربری برنامه: {}".format(self.current_user_login or "ثبت نشده"),
            "نسخه نرم‌افزار: {}".format(row_values.get("نسخه", to_persian_digits(__version__))),
            "نوع مجوز: {}".format(row_values.get("نوع مجوز", "نامشخص")),
            "وضعیت مجوز: {}".format(row_values.get("وضعیت مجوز", "نامشخص")),
            "تاریخ انقضا: {}".format(row_values.get("تاریخ انقضای مجوز", "نامشخص")),
            "روزهای باقی‌مانده: {}".format(row_values.get("روزهای باقی‌مانده", "نامشخص")),
            "سازنده و مالک محصول: {}".format(COMPANY_NAME),
            "مسیر ارتباط و پشتیبانی: فقط ربات بله {}".format(SUPPORT_BALE_USERNAME),
        ]
        if self.module_rows is None:
            lines.append("وضعیت امکانات: حالت توسعه؛ فهرست مجوز تجاری قطعی نیست")
        elif self.evaluation is None:
            lines.append("وضعیت امکانات: در پیش‌نمایش مستقل Qt ارزیابی نشده است")
        elif self.module_rows:
            lines.append("امکانات فعال/فقط‌خواندنی:")
            lines.extend("{} — {}".format(title, state_title) for title, state_title, _state in self.module_rows)
        return "\n".join(lines)

    def copy_info(self):
        try:
            self._copy_text(self.collect_support_info())
            QMessageBox.information(
                self, "اطلاعات پشتیبانی",
                "اطلاعات بنگاه، کاربر برنامه، نسخه و مجوز کپی شد. برای ارسال، آن را در گفت‌وگوی ربات بله جای‌گذاری کنید."
            )
        except Exception:
            QMessageBox.warning(self, "اطلاعات پشتیبانی", "کپی اطلاعات انجام نشد؛ دوباره تلاش کنید.")


__all__ = ["QtAboutScreen"]
