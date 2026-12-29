"""Qt5 authentication and first-run identity flow backed by the shared core.

This module deliberately contains no credential database or password logic.
All account creation, hashing, throttling, recovery, password changes and
session issuance are delegated to rasme_shared_core.identity.IdentityService.
"""
import platform
from pathlib import Path

from rasme_kasebi_persian.ui.brand_assets import get_qt_brand_header_paths
from rasme_kasebi_persian.qt_ui.qt_compat import (
    QDialog, QWidget, QFrame, QLabel, QPushButton, QCheckBox, QLineEdit,
    QPlainTextEdit, QVBoxLayout, QHBoxLayout, QGridLayout, QStackedWidget, QApplication,
    QMessageBox, QSizePolicy, QPixmap, RIGHT_TO_LEFT, LEFT_TO_RIGHT, ALIGN_CENTER,
    ALIGN_VCENTER, KEEP_ASPECT_RATIO, SMOOTH_TRANSFORMATION,
    MESSAGE_YES, MESSAGE_NO, WINDOW_MAXIMIZED,
)
from rasme_kasebi_persian.qt_ui.qt_theme import THEME_DEFAULT, build_stylesheet, resolve_theme
from rasme_kasebi_persian.qt_ui.qt_rtl import align_label_right, align_input_right, mark_physical_ltr
from rasme_kasebi_persian.qt_ui.language_style import (
    register_static_caption, register_static_window_title, apply_qt_language_style,
)
from rasme_kasebi_persian.qt_ui.qt_rtl import align_label_center
from rasme_shared_core.identity import AuthenticationError


AUTH_CONTENT_MAX_WIDTH = 700
AUTH_CONTENT_MIN_WIDTH = 360
AUTH_ROOT_HORIZONTAL_MARGIN = 26
AUTH_BRAND_LOGO_SIZE = 68
AUTH_BRAND_HEADER_CONTENTS_MARGIN = 8


class QtAuthenticationDialog(QDialog):
    """Secure first-run/login/recovery dialog using the existing identity core.

    On success, ``session`` contains the exact signed-in session returned by
    IdentityService.authenticate. It is intentionally not converted into a
    UI-only permission object.
    """

    def __init__(self, identity_service, login_preferences=None, device_id=None,
                 theme_name=THEME_DEFAULT, parent=None):
        super(QtAuthenticationDialog, self).__init__(parent)
        from .language_style import install_qt_messagebox_translation
        install_qt_messagebox_translation()
        if identity_service is None:
            raise ValueError("سرویس هویت برای ورود الزامی است.")
        self.identity_service = identity_service
        self.login_preferences = login_preferences
        self.device_id = str(device_id or platform.node())[:120]
        self.theme_name, self.colors = resolve_theme(theme_name)
        self.session = None
        self._pending_recovery_codes = False
        self._recovery_codes = []
        self._close_confirmed = False
        self._pages = {}
        self._recovery_codes_heading = "کدهای بازیابی مدیر اصلی"
        self._recovery_codes_notice = ""
        self._auth_card_widgets = []
        self._auth_brand_pixmaps = {}
        self.auth_brand_logo_errors = []

        register_static_window_title(self, "رسم کاسبی | ورود و امنیت حساب")
        self.setModal(True)
        self.setMinimumSize(470, 560)
        # Open at the available desktop size immediately; users should not need
        # to maximize the login/first-run dialog to see all fields. Keep the
        # normal restored size generous as well.
        self.resize(900, 720)
        self.setWindowState(self.windowState() | WINDOW_MAXIMIZED)
        self.setLayoutDirection(RIGHT_TO_LEFT)
        self.setStyleSheet(build_stylesheet(self.theme_name) + self._auth_stylesheet())

        root = QVBoxLayout(self)
        root.setContentsMargins(
            AUTH_ROOT_HORIZONTAL_MARGIN, 22, AUTH_ROOT_HORIZONTAL_MARGIN, 22
        )
        root.setSpacing(12)

        # Match the approved Tkinter header on the very first screen:
        # ALMAS GROUP image on the physical left, two centered name lines,
        # and the Rasme Kasebi product image on the physical right.
        brand = QFrame(self)
        brand.setObjectName("rasmeBrandCard")
        brand.setLayoutDirection(LEFT_TO_RIGHT)
        brand_layout = QGridLayout(brand)
        brand_layout.setContentsMargins(
            AUTH_BRAND_HEADER_CONTENTS_MARGIN,
            AUTH_BRAND_HEADER_CONTENTS_MARGIN,
            AUTH_BRAND_HEADER_CONTENTS_MARGIN,
            AUTH_BRAND_HEADER_CONTENTS_MARGIN,
        )
        brand_layout.setHorizontalSpacing(8)
        brand_layout.setVerticalSpacing(0)
        brand_layout.setColumnStretch(0, 1)
        brand_layout.setColumnStretch(1, 3)
        brand_layout.setColumnStretch(2, 1)
        brand.setMaximumWidth(AUTH_CONTENT_MAX_WIDTH)
        brand.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._auth_card_widgets.append(brand)

        company_host = QWidget(brand)
        company_host.setLayoutDirection(LEFT_TO_RIGHT)
        company_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        company_layout = QVBoxLayout(company_host)
        company_layout.setContentsMargins(0, 0, 0, 0)
        company_layout.setAlignment(ALIGN_CENTER | ALIGN_VCENTER)
        self.company_logo_label = QLabel(company_host)
        self.company_logo_label.setObjectName("authBrandCompanyLogo")
        self.company_logo_label.setFixedSize(AUTH_BRAND_LOGO_SIZE, AUTH_BRAND_LOGO_SIZE)
        self.company_logo_label.setAlignment(ALIGN_CENTER | ALIGN_VCENTER)
        self.company_logo_label.setToolTip("نشان گروه تجاری الماس")
        company_layout.addWidget(self.company_logo_label, 0, ALIGN_CENTER)

        names_host = QWidget(brand)
        names_host.setLayoutDirection(RIGHT_TO_LEFT)
        names_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        names_layout = QVBoxLayout(names_host)
        names_layout.setContentsMargins(0, 0, 0, 0)
        names_layout.setSpacing(0)
        names_layout.setAlignment(ALIGN_CENTER | ALIGN_VCENTER)
        company = QLabel("گروه تجاری الماس", names_host)
        register_static_caption(company, "گروه تجاری الماس")
        company.setObjectName("authBrandCompany")
        align_label_center(company)
        company.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        product = QLabel("رسم کاسبی", names_host)
        product.setObjectName("authBrandTitle")
        align_label_center(product)
        product.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        names_layout.addWidget(company)
        names_layout.addWidget(product)

        product_host = QWidget(brand)
        product_host.setLayoutDirection(LEFT_TO_RIGHT)
        product_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        product_layout = QVBoxLayout(product_host)
        product_layout.setContentsMargins(0, 0, 0, 0)
        product_layout.setAlignment(ALIGN_CENTER | ALIGN_VCENTER)
        self.product_logo_label = QLabel(product_host)
        self.product_logo_label.setObjectName("authBrandProductLogo")
        self.product_logo_label.setFixedSize(AUTH_BRAND_LOGO_SIZE, AUTH_BRAND_LOGO_SIZE)
        self.product_logo_label.setAlignment(ALIGN_CENTER | ALIGN_VCENTER)
        self.product_logo_label.setToolTip("نشان نرم‌افزار رسم کاسبی")
        product_layout.addWidget(self.product_logo_label, 0, ALIGN_CENTER)

        # Explicit absolute asset paths and retained pixmap references prevent
        # missing logos due to launch-directory differences on Windows.
        paths = get_qt_brand_header_paths(self.theme_name)
        self.auth_brand_logo_paths = {
            key: str(Path(paths[key]).resolve()) for key in ("company", "product")
        }
        self._load_auth_brand_logo(
            self.company_logo_label, self.auth_brand_logo_paths["company"], "company"
        )
        self._load_auth_brand_logo(
            self.product_logo_label, self.auth_brand_logo_paths["product"], "product"
        )

        brand_layout.addWidget(company_host, 0, 0, 1, 1, ALIGN_CENTER | ALIGN_VCENTER)
        brand_layout.addWidget(names_host, 0, 1, 1, 1)
        brand_layout.addWidget(product_host, 0, 2, 1, 1, ALIGN_CENTER | ALIGN_VCENTER)
        root.addWidget(brand, 0, ALIGN_CENTER)

        self.stack = QStackedWidget(self)
        self.stack.setMaximumWidth(AUTH_CONTENT_MAX_WIDTH)
        self.stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._auth_card_widgets.append(self.stack)
        root.addWidget(self.stack, 1, ALIGN_CENTER)

        self._build_initial_owner_page()
        self._build_login_page()
        self._build_recovery_page()
        self._build_recovery_codes_page()
        self._build_change_password_page()
        apply_qt_language_style(self)

        if self.identity_service.initial_setup_required():
            self._show_page("initial_owner")
        else:
            self._show_page("login")
        self._update_auth_card_width()

    def _auth_stylesheet(self):
        c = self.colors
        return """
        QFrame#rasmeBrandCard {{
            background: {surface}; border: 1px solid {border}; border-radius: 12px;
        }}
        QLabel#authBrandCompany {{ color: {accent}; font-size: 10pt; font-weight: 800; background: transparent; }}
        QLabel#authBrandTitle {{ color: {primary}; font-size: 18pt; font-weight: 900; background: transparent; }}
        QLabel#authBrandCompanyLogo, QLabel#authBrandProductLogo {{ background: {surface}; border: 0; }}
        QLabel#authPageTitle {{ font-size: 15pt; font-weight: 800; }}
        QLabel#authPageDescription {{ color: {muted}; }}
        QLabel#authError {{ color: {danger}; font-weight: 600; }}
        QLabel#authNotice {{ color: {success}; }}
        QFrame#authPanel {{ background: {surface}; border: 1px solid {border}; border-radius: 12px; }}
        QPlainTextEdit#authRecoveryCodes {{ background: {surface_alt}; border: 1px solid {accent};
            border-radius: 8px; padding: 9px; font-size: 11pt; font-weight: 700; }}
        QPushButton#rasmePrimary {{ min-height: 34px; }}
        QPushButton#authLink {{ background: transparent; border: 0; color: {primary};
            text-decoration: underline; padding: 4px; }}
        """.format(**c)

    def _load_auth_brand_logo(self, label, path, key):
        """Load and retain the actual theme-specific PNG used on first-run."""
        resolved = Path(path).resolve()
        pixmap = QPixmap()
        if not resolved.is_file() or not pixmap.load(str(resolved)) or pixmap.isNull():
            label.setPixmap(QPixmap())
            label.setText("نشان موجود نیست")
            label.setToolTip("فایل نشان پیدا نشد یا قابل خواندن نیست: {}".format(resolved))
            self.auth_brand_logo_errors.append(key)
            self._auth_brand_pixmaps.pop(key, None)
            return False

        scaled = pixmap.scaled(
            AUTH_BRAND_LOGO_SIZE, AUTH_BRAND_LOGO_SIZE,
            KEEP_ASPECT_RATIO, SMOOTH_TRANSFORMATION,
        )
        self._auth_brand_pixmaps[key] = scaled
        label.setText("")
        label.setPixmap(self._auth_brand_pixmaps[key])
        label.setToolTip(str(resolved))
        return True

    def _new_page(self, key, title, description=""):
        page = QWidget(self.stack)
        page.setLayoutDirection(RIGHT_TO_LEFT)
        outer = QVBoxLayout(page)
        # Keep the authentication panel exactly as wide as the brand card.
        # The root layout provides the shared outer margin for both.
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        panel = QFrame(page)
        panel.setObjectName("authPanel")
        panel.setMaximumWidth(AUTH_CONTENT_MAX_WIDTH)
        panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._auth_card_widgets.append(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(10)
        heading = QLabel(title, panel)
        register_static_caption(heading, title)
        heading.setObjectName("authPageTitle")
        self._right_align_label(heading)
        layout.addWidget(heading)
        if description:
            subtitle = QLabel(description, panel)
            register_static_caption(subtitle, description)
            subtitle.setObjectName("authPageDescription")
            subtitle.setWordWrap(True)
            self._right_align_label(subtitle)
            layout.addWidget(subtitle)
        error = QLabel("", panel)
        error.setObjectName("authError")
        error.setWordWrap(True)
        self._right_align_label(error)
        error.setMinimumHeight(22)
        layout.addWidget(error)
        outer.addWidget(panel, 1, ALIGN_CENTER)
        self.stack.addWidget(page)
        self._pages[key] = {"page": page, "layout": layout, "error": error}
        return page, layout, error

    @staticmethod
    def _right_align_label(label):
        """Use physical-right alignment and a full-width text surface.

        AlignRight alone is logical in Qt and can appear left-aligned when
        inherited layout direction or native styles are applied. The shared
        helper adds AlignAbsolute and explicitly sets RTL; Expanding ensures
        the label has the full row width on which that alignment can be seen.
        """
        align_label_right(label, vertically_centered=False)
        label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        label.setMinimumWidth(0)
        return label

    @staticmethod
    def _prepare_checkbox(check_box):
        """Keep Persian checkbox captions on a full-width RTL row."""
        check_box.setLayoutDirection(RIGHT_TO_LEFT)
        check_box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        check_box.setProperty("rasme_persian_caption_alignment", "physical-right")
        return check_box

    def _field(self, layout, label_text, password=False, left_to_right=True, parent=None):
        parent = parent or layout.parentWidget() or self
        label = QLabel(label_text, parent)
        register_static_caption(label, label_text)
        self._right_align_label(label)
        layout.addWidget(label)
        field = QLineEdit(parent)
        field.setMinimumHeight(36)
        field.setClearButtonEnabled(not password)
        if left_to_right:
            mark_physical_ltr(field)
        else:
            align_input_right(field)
        if password:
            field.setEchoMode(QLineEdit.Password)
        layout.addWidget(field)
        return field

    def _button(self, layout, text, callback, primary=False, parent=None):
        button = QPushButton(text, parent or self)
        register_static_caption(button, text)
        button.setMinimumHeight(36)
        button.setObjectName("rasmePrimary" if primary else "rasmeActionButton")
        # Center captions consistently on every authentication action button.
        # This includes login, recovery, and recovery-code acknowledgement.
        button.setStyleSheet("text-align: center;")
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def _message(self, key, text, success=False):
        label = self._pages[key]["error"]
        label.setObjectName("authNotice" if success else "authError")
        label.setText(str(text or ""))
        self._right_align_label(label)
        label.style().unpolish(label)
        label.style().polish(label)

    def _show_page(self, key, notice=""):
        page = self._pages[key]["page"]
        self.stack.setCurrentWidget(page)
        self._message(key, notice, success=bool(notice))
        self.setMinimumSize(470, 560)
        if key == "initial_owner":
            self.display_name_field.setFocus()
        elif key == "login":
            self.username_field.setFocus()
        elif key == "recovery":
            self.recovery_username_field.setFocus()
        elif key == "change_password":
            self.current_password_field.setFocus()

    def _build_initial_owner_page(self):
        _page, layout, _error = self._new_page(
            "initial_owner", "راه‌اندازی اولیه و ایجاد مدیر اصلی",
            "این حساب، مدیر اصلی نرم‌افزار است و مدیریت کاربران، مجوزها و تنظیمات امنیتی را بر عهده دارد.",
        )
        self.display_name_field = self._field(layout, "نام و نام خانوادگی مدیر اصلی", left_to_right=False)
        self.owner_username_field = self._field(layout, "نام کاربری (۳ تا ۶۴ نویسه)")
        self.owner_password_field = self._field(layout, "رمز عبور (حداقل ۶ نویسه)", password=True)
        self.owner_confirm_field = self._field(layout, "تکرار رمز عبور", password=True)
        self.owner_show_password = self._prepare_checkbox(QCheckBox("نمایش رمز عبور", self))
        self.owner_show_password.toggled.connect(
            lambda checked: self._set_password_visibility(
                checked, (self.owner_password_field, self.owner_confirm_field)
            )
        )
        layout.addWidget(self.owner_show_password)
        self.owner_create_button = self._button(
            layout, "ایجاد حساب مدیر اصلی", self._create_initial_owner, primary=True
        )
        self.owner_create_button.setStyleSheet("text-align: center;")
        note = QLabel(
            "پس از ایجاد حساب، ۱۰ کد بازیابی یک‌بارمصرف نمایش داده می‌شود. آن‌ها را در محل امن نگهداری کنید.",
            self,
        )
        note.setWordWrap(True)
        self._right_align_label(note)
        layout.addWidget(note)

    def _build_login_page(self):
        _page, layout, _error = self._new_page(
            "login", "ورود به رسم کاسبی",
            "برای ورود، نام کاربری و رمز عبور حساب خود را وارد کنید. ورود با اثر انگشت در این مرحله هنوز به Qt منتقل نشده است.",
        )
        remembered = self.login_preferences.load_username() if self.login_preferences else ""
        self.username_field = self._field(layout, "نام کاربری")
        if remembered:
            self.username_field.setText(remembered)
        self.password_field = self._field(layout, "رمز عبور", password=True)
        self.show_login_password = self._prepare_checkbox(QCheckBox("نمایش رمز عبور", self))
        self.show_login_password.toggled.connect(
            lambda checked: self._set_password_visibility(checked, (self.password_field,))
        )
        layout.addWidget(self.show_login_password)
        self.remember_username = self._prepare_checkbox(QCheckBox("مرا به خاطر بسپار", self))
        self.remember_username.setChecked(bool(remembered))
        if self.login_preferences is None:
            self.remember_username.setEnabled(False)
            self.remember_username.setToolTip("ذخیره نام کاربری در این پیش‌نمایش موقت غیرفعال است.")
        layout.addWidget(self.remember_username)
        self._button(layout, "ورود", self._login, primary=True)
        self._button(layout, "بازیابی رمز با کد یک‌بارمصرف", self._show_recovery, parent=self)

    def _build_recovery_page(self):
        _page, layout, _error = self._new_page(
            "recovery", "بازیابی رمز عبور",
            "با یکی از کدهای یک‌بارمصرفی که هنگام راه‌اندازی یا بازیابی قبلی دریافت کرده‌اید، رمز تازه تعیین کنید.",
        )
        self.recovery_username_field = self._field(layout, "نام کاربری")
        self.recovery_code_field = self._field(layout, "کد بازیابی ۱۶ نویسه‌ای")
        self.recovery_password_field = self._field(layout, "رمز عبور جدید", password=True)
        self.recovery_confirm_field = self._field(layout, "تکرار رمز عبور جدید", password=True)
        self.recovery_show_password = self._prepare_checkbox(QCheckBox("نمایش رمزها", self))
        self.recovery_show_password.toggled.connect(
            lambda checked: self._set_password_visibility(
                checked, (self.recovery_password_field, self.recovery_confirm_field)
            )
        )
        layout.addWidget(self.recovery_show_password)
        self._button(layout, "ثبت رمز جدید و صدور کدهای تازه", self._recover_password, primary=True)
        self._button(layout, "بازگشت به ورود", lambda: self._show_page("login"))

    def _build_recovery_codes_page(self):
        _page, layout, _error = self._new_page(
            "recovery_codes", "کدهای بازیابی حساب",
            "این کدها فقط یک‌بار نمایش داده می‌شوند. آن‌ها را خارج از رایانه و در محل امن نگهداری کنید.",
        )
        self.recovery_codes_heading = QLabel("کدهای بازیابی مدیر اصلی", self)
        register_static_caption(self.recovery_codes_heading, "کدهای بازیابی مدیر اصلی")
        self._right_align_label(self.recovery_codes_heading)
        layout.addWidget(self.recovery_codes_heading)
        self.recovery_codes_box = QPlainTextEdit(self)
        self.recovery_codes_box.setObjectName("authRecoveryCodes")
        self.recovery_codes_box.setReadOnly(True)
        self.recovery_codes_box.setMinimumHeight(220)
        self.recovery_codes_box.setLayoutDirection(LEFT_TO_RIGHT)
        layout.addWidget(self.recovery_codes_box)
        copy_row = QHBoxLayout()
        self.copy_recovery_button = QPushButton("کپی همه کدها", self)
        register_static_caption(self.copy_recovery_button, "کپی همه کدها")
        self.copy_recovery_button.clicked.connect(self._copy_recovery_codes)
        self.copy_recovery_feedback = QLabel("", self)
        self.copy_recovery_feedback.setWordWrap(True)
        self._right_align_label(self.copy_recovery_feedback)
        copy_row.addWidget(self.copy_recovery_button)
        copy_row.addWidget(self.copy_recovery_feedback, 1)
        layout.addLayout(copy_row)
        self.recovery_saved_checkbox = self._prepare_checkbox(QCheckBox(
            "کدهای بازیابی را در محل امن ذخیره کرده‌ام", self
        ))
        self.recovery_saved_checkbox.toggled.connect(self._toggle_recovery_continue)
        layout.addWidget(self.recovery_saved_checkbox)
        self.recovery_continue_button = self._button(
            layout, "همه چیز را ذخیره کردم؛ ادامه بده", self._acknowledge_recovery_codes,
            primary=True,
        )
        self.recovery_continue_button.setEnabled(False)

    def _build_change_password_page(self):
        _page, layout, _error = self._new_page(
            "change_password", "تغییر رمز عبور",
            "برای این حساب تغییر رمز الزامی است. پس از ثبت رمز تازه، دوباره وارد نرم‌افزار شوید.",
        )
        self.current_password_field = self._field(layout, "رمز عبور فعلی", password=True)
        self.new_password_field = self._field(layout, "رمز عبور جدید", password=True)
        self.new_password_confirm_field = self._field(layout, "تکرار رمز عبور جدید", password=True)
        self.change_show_password = self._prepare_checkbox(QCheckBox("نمایش رمزها", self))
        self.change_show_password.toggled.connect(
            lambda checked: self._set_password_visibility(
                checked, (self.current_password_field, self.new_password_field,
                          self.new_password_confirm_field)
            )
        )
        layout.addWidget(self.change_show_password)
        self._button(layout, "ثبت رمز جدید", self._change_password, primary=True)

    def _update_auth_card_width(self):
        """Keep every authentication card centered and at one responsive width."""
        available_width = self.width() - (2 * AUTH_ROOT_HORIZONTAL_MARGIN)
        target_width = min(
            AUTH_CONTENT_MAX_WIDTH,
            max(AUTH_CONTENT_MIN_WIDTH, available_width),
        )
        for widget in self._auth_card_widgets:
            widget.setFixedWidth(target_width)

    def resizeEvent(self, event):
        # Recalculate after maximizing, restoring, or moving to a narrower screen.
        self._update_auth_card_width()
        super(QtAuthenticationDialog, self).resizeEvent(event)

    @staticmethod
    def _set_password_visibility(visible, fields):
        mode = QLineEdit.Normal if visible else QLineEdit.Password
        for field in fields:
            field.setEchoMode(mode)

    def _create_initial_owner(self):
        display_name = self.display_name_field.text().strip()
        username = self.owner_username_field.text().strip()
        password = self.owner_password_field.text()
        if not display_name or not username or not password:
            self._message("initial_owner", "نام مدیر، نام کاربری و رمز عبور الزامی است.")
            return
        if password != self.owner_confirm_field.text():
            self._message("initial_owner", "رمز عبور و تکرار آن یکسان نیستند.")
            return
        self.owner_create_button.setEnabled(False)
        QApplication.processEvents()
        try:
            result = self.identity_service.create_initial_owner(
                username=username, display_name=display_name, password=password,
            )
        except Exception as exc:
            self.owner_create_button.setEnabled(True)
            self._message("initial_owner", str(exc))
            return
        self.username_field.setText(username)
        self._show_recovery_codes(
            result.get("recovery_codes", []),
            heading="کدهای بازیابی مدیر اصلی",
            notice="این کدها تنها راه بازیابی آفلاین حساب مدیر اصلی هستند.",
        )

    def _login(self):
        username = self.username_field.text().strip()
        password = self.password_field.text()
        if not username or not password:
            self._message("login", "نام کاربری و رمز عبور را وارد کنید.")
            return
        try:
            session = self.identity_service.authenticate(
                username, password, device_id=self.device_id,
            )
        except AuthenticationError as exc:
            self._message("login", str(exc))
            return
        except Exception as exc:
            self._message("login", "ورود انجام نشد: {}".format(exc))
            return
        if self.login_preferences is not None:
            if self.remember_username.isChecked():
                self.login_preferences.save_username(username)
            else:
                self.login_preferences.clear()
        self.session = session
        if session.get("must_change_password"):
            self.current_password_field.clear()
            self.new_password_field.clear()
            self.new_password_confirm_field.clear()
            self._show_page("change_password")
            return
        self._close_confirmed = True
        self.accept()

    def _show_recovery(self):
        self.recovery_username_field.setText(self.username_field.text().strip())
        self._show_page("recovery")

    def _recover_password(self):
        username = self.recovery_username_field.text().strip()
        recovery_code = self.recovery_code_field.text().strip()
        new_password = self.recovery_password_field.text()
        if not username or not recovery_code or not new_password:
            self._message("recovery", "نام کاربری، کد بازیابی و رمز تازه را وارد کنید.")
            return
        if new_password != self.recovery_confirm_field.text():
            self._message("recovery", "رمز تازه و تکرار آن یکسان نیستند.")
            return
        try:
            result = self.identity_service.recover_with_code(
                username, recovery_code, new_password,
            )
        except Exception as exc:
            self._message("recovery", str(exc))
            return
        self.username_field.setText(username)
        self.recovery_code_field.clear()
        self.recovery_password_field.clear()
        self.recovery_confirm_field.clear()
        self._show_recovery_codes(
            result.get("recovery_codes", []),
            heading="کدهای تازهٔ بازیابی",
            notice="رمز عبور تغییر کرد و کدهای قبلی باطل شدند. این کدهای تازه را ذخیره کنید.",
        )

    def _show_recovery_codes(self, codes, heading, notice=""):
        self._recovery_codes = list(codes or [])
        self._pending_recovery_codes = True
        self._recovery_codes_heading = str(heading or "کدهای بازیابی حساب")
        self._recovery_codes_notice = str(notice or "")
        self.recovery_codes_heading.setText(self._recovery_codes_heading)
        self.recovery_codes_box.setPlainText("\n".join(self._recovery_codes))
        self.recovery_saved_checkbox.setChecked(False)
        self.recovery_continue_button.setEnabled(False)
        self.copy_recovery_feedback.setText("")
        self._show_page("recovery_codes", self._recovery_codes_notice)

    def _copy_recovery_codes(self):
        payload = "\n".join(self._recovery_codes)
        if not payload:
            self.copy_recovery_feedback.setText("کدی برای کپی وجود ندارد.")
            return
        QApplication.clipboard().setText(payload)
        copied = QApplication.clipboard().text()
        self.copy_recovery_feedback.setText(
            "کدها کپی شدند." if copied == payload else "کپی کامل نشد؛ کدها را دستی ذخیره کنید."
        )

    def _toggle_recovery_continue(self, checked):
        self.recovery_continue_button.setEnabled(bool(checked))

    def _acknowledge_recovery_codes(self):
        if not self.recovery_saved_checkbox.isChecked():
            return
        self._pending_recovery_codes = False
        self._recovery_codes = []
        self.recovery_codes_box.clear()
        self._show_page("login", "کدهای بازیابی ذخیره شدند. اکنون وارد شوید.")

    def _change_password(self):
        if self.new_password_field.text() != self.new_password_confirm_field.text():
            self._message("change_password", "رمز جدید و تکرار آن یکسان نیستند.")
            return
        if not self.session:
            self._show_page("login", "نشست معتبر نیست؛ دوباره وارد شوید.")
            return
        try:
            self.identity_service.change_password(
                self.session.get("user_id"), self.current_password_field.text(),
                self.new_password_field.text(),
            )
        except Exception as exc:
            self._message("change_password", str(exc))
            return
        self.session = None
        self.current_password_field.clear()
        self.new_password_field.clear()
        self.new_password_confirm_field.clear()
        self._show_page("login", "رمز عبور تغییر کرد. لطفاً با رمز جدید دوباره وارد شوید.")

    def reject(self):
        if self._pending_recovery_codes and not self._confirm_close_with_codes_pending():
            return
        self._close_confirmed = True
        if self.session and self.session.get("session_token"):
            try:
                self.identity_service.logout(self.session.get("session_token"))
            except Exception:
                pass
            self.session = None
        super(QtAuthenticationDialog, self).reject()

    def closeEvent(self, event):
        if self._pending_recovery_codes and not self._confirm_close_with_codes_pending():
            event.ignore()
            return
        event.accept()

    def _confirm_close_with_codes_pending(self):
        result = QMessageBox.question(
            self, "کدهای بازیابی ذخیره نشده‌اند",
            "کدهای بازیابی فقط همین‌جا نمایش داده می‌شوند. اگر آن‌ها را ذخیره نکرده باشید و رمز را فراموش کنید، ممکن است نتوانید حساب را بازیابی کنید.\n\nبا وجود این هشدار، خارج می‌شوید؟",
            MESSAGE_YES | MESSAGE_NO, MESSAGE_NO,
        )
        if result == MESSAGE_YES:
            self._pending_recovery_codes = False
            self._recovery_codes = []
            self.recovery_codes_box.clear()
            return True
        return False


__all__ = ["QtAuthenticationDialog"]
