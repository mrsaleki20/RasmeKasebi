"""Operational Qt5 first-run financial setup backed by shared core services.

This screen creates the base currency, cashboxes, bank accounts and opening
balances through FinancialSetupService.  It intentionally does not implement a
second financial schema or duplicate accounting rules in the UI.
"""
from datetime import date

from rasme_kasebi_persian.core.jalali import format_jalali
from rasme_shared_core.financial_setup import (
    ACCOUNT_TYPE_TITLES,
    BASE_CURRENCIES,
    CURRENCY_TITLES,
    FinancialSetupValidationError,
    convert_amount,
    format_decimal_persian,
)
from rasme_shared_core.iran_banks import IRANIAN_BANKS
from rasme_shared_core.persian_text import (
    normalize_persian_display,
    rtl_money_text,
    to_persian_digits,
    to_standard_digits,
)
from rasme_kasebi_persian.ui.brand_assets import get_qt_brand_header_paths

from .qt_compat import (
    QDialog,
    QWidget,
    QFrame,
    QLabel,
    QPushButton,
    QLineEdit,
    QComboBox,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QSizePolicy,
    QPixmap,
    QMessageBox,
    RIGHT_TO_LEFT,
    LEFT_TO_RIGHT,
    ALIGN_CENTER,
    ALIGN_RIGHT,
    ALIGN_VCENTER,
    KEEP_ASPECT_RATIO,
    SMOOTH_TRANSFORMATION,
    WINDOW_MAXIMIZED,
    SCROLLBAR_ALWAYS_OFF,
    STRETCH,
    NO_EDIT_TRIGGERS,
)
from .qt_rtl import (
    apply_physical_rtl,
    align_label_right,
    align_label_center,
    align_input_right,
    mark_physical_ltr,
    mark_horizontal_layout_host_ltr,
    set_physical_rtl_row,
)
from .qt_theme import THEME_DEFAULT, build_stylesheet, resolve_theme
from .language_style import (
    register_static_caption, register_static_window_title, register_static_combo_items,
    register_static_table_headers, apply_qt_language_style,
)


CONTENT_MAX_WIDTH = 1160
BRAND_LOGO_SIZE = 68
BRAND_HEADER_HEIGHT = 84


class QtFinancialSetupDialog(QDialog):
    """Initial financial setup page with shared validation and persistence."""

    def __init__(self, financial_setup_service, actor_user_id, on_saved=None,
                 initial_configuration=None, edit_mode=False, view_only=False,
                 theme_name=THEME_DEFAULT, parent=None, on_cancel=None):
        super(QtFinancialSetupDialog, self).__init__(parent)
        if financial_setup_service is None:
            raise ValueError("سرویس تنظیمات مالی برای این صفحه الزامی است.")
        if not actor_user_id:
            raise ValueError("شناسهٔ کاربر ثبت‌کننده مشخص نیست.")

        self.service = financial_setup_service
        self.actor_user_id = str(actor_user_id)
        self.on_saved = on_saved
        self.on_cancel = on_cancel
        self.initial_configuration = dict(initial_configuration or {})
        self.edit_mode = bool(edit_mode)
        self.view_only = bool(view_only)
        self.theme_name, self.colors = resolve_theme(theme_name)
        settings = self.initial_configuration.get("settings") or {}
        self.selected_currency = str(settings.get("base_currency") or "")
        self.currency_locked = bool(settings.get("currency_locked_at"))
        self.cashbox_rows = []
        self.bank_rows = []
        self._brand_pixmaps = {}
        self.brand_logo_errors = []
        self.saved_configuration = None
        self._submitting = False
        self._formatting_amount = False

        register_static_window_title(
            self,
            "رسم کاسبی | مدیریت صندوق‌ها و حساب‌های بانکی" if self.edit_mode
            else "رسم کاسبی | تنظیمات مالی اولیه",
        )
        self.setMinimumSize(900, 640)
        self.resize(1180, 820)
        self.setWindowState(self.windowState() | WINDOW_MAXIMIZED)
        self.setLayoutDirection(RIGHT_TO_LEFT)
        self.setStyleSheet(build_stylesheet(self.theme_name) + self._local_stylesheet())

        self._build_ui()
        self._load_existing_accounts()
        self._refresh_currency_buttons()
        apply_physical_rtl(self, recursive=True)
        apply_qt_language_style(self)

    def _local_stylesheet(self):
        c = self.colors
        return """
        QFrame#financialSetupPageCard {{
            background: {surface}; border: 1px solid {border}; border-radius: 14px;
        }}
        QFrame#financialSetupBrandRow {{ background: {surface}; border: 0; }}
        QLabel#financialSetupCompanyName {{
            color: {accent}; font-size: 13pt; font-weight: 800; background: transparent;
        }}
        QLabel#financialSetupProductName {{
            color: {primary}; font-size: 20pt; font-weight: 900; background: transparent;
        }}
        QLabel#financialSetupTitle {{
            color: {primary}; font-size: 16pt; font-weight: 800; background: transparent;
        }}
        QLabel#financialSetupSubtitle {{ color: {muted}; background: transparent; }}
        QFrame#financialSetupSection {{
            background: {surface}; border: 1px solid {border}; border-radius: 10px;
        }}
        QLabel#financialSetupSectionHeading {{
            color: {primary}; background: {accent_soft}; border: 0;
            border-radius: 6px; padding: 6px 9px; font-weight: 800;
        }}
        QLabel#financialSetupFieldCaption {{ color: {text}; background: transparent; font-weight: 700; }}
        QLabel#financialSetupMuted {{ color: {muted}; background: transparent; }}
        QLabel#financialSetupEquivalent {{
            color: {primary}; background: {accent_soft}; border: 1px solid {border};
            border-radius: 6px; padding: 5px 8px; font-weight: 700;
        }}
        QLabel#financialSetupStatus {{ color: {danger}; background: transparent; }}
        QLineEdit#financialSetupInput, QComboBox#financialSetupCombo {{
            background: {surface_alt}; color: {text}; border: 1px solid {border};
            border-radius: 7px; padding: 6px 9px; min-height: 34px;
            selection-background-color: {accent};
        }}
        QLineEdit#financialSetupInput:focus, QComboBox#financialSetupCombo:focus {{
            border: 1px solid {accent};
        }}
        QPushButton#financialSetupPrimary {{
            background: {accent}; color: #FFFFFF; border: 1px solid {accent};
            border-radius: 8px; padding: 8px 18px; font-weight: 800; min-height: 36px;
        }}
        QPushButton#financialSetupPrimary:hover {{ background: {primary}; border-color: {primary}; }}
        QPushButton#financialSetupSecondary {{
            background: {surface_alt}; color: {text}; border: 1px solid {border};
            border-radius: 8px; padding: 6px 12px; min-height: 32px;
        }}
        QPushButton#financialSetupDanger {{
            background: transparent; color: {danger}; border: 1px solid {border};
            border-radius: 7px; padding: 4px 10px; min-height: 28px;
        }}
        QPushButton#financialSetupCurrency {{
            background: {surface_alt}; color: {text}; border: 1px solid {border};
            border-radius: 8px; padding: 8px 20px; min-height: 34px; font-weight: 700;
        }}
        QPushButton#financialSetupCurrency[selected="true"] {{
            background: {accent}; color: #FFFFFF; border: 1px solid {accent};
        }}
        QPushButton#financialSetupCurrency:disabled {{ color: {muted}; }}
        QScrollArea#financialSetupScroll,
        QScrollArea#financialSetupScroll QWidget#qt_scrollarea_viewport {{
            background: transparent; border: 0;
        }}
        QTableWidget#financialSetupAccountsTable {{
            background: {surface_alt}; color: {text}; border: 1px solid {border};
            gridline-color: {border}; alternate-background-color: {surface};
        }}
        QHeaderView::section {{
            background: {accent_soft}; color: {text}; border: 0;
            border-bottom: 1px solid {border}; padding: 6px; font-weight: 800;
        }}
        """.format(**c)

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(0)

        page = QFrame(self)
        page.setObjectName("financialSetupPageCard")
        page.setMaximumWidth(CONTENT_MAX_WIDTH)
        page.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        root.addWidget(page, 1, ALIGN_CENTER)
        self.page_card = page

        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(22, 14, 22, 12)
        page_layout.setSpacing(7)
        self._build_brand_header(page_layout)
        self._build_page_heading(page_layout)

        self.scroll = QScrollArea(page)
        self.scroll.setObjectName("financialSetupScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(SCROLLBAR_ALWAYS_OFF)
        self.scroll.setLayoutDirection(RIGHT_TO_LEFT)
        self.form_body = QWidget(self.scroll)
        self.form_body.setLayoutDirection(RIGHT_TO_LEFT)
        self.form_layout = QVBoxLayout(self.form_body)
        self.form_layout.setContentsMargins(2, 2, 2, 4)
        self.form_layout.setSpacing(7)
        self._build_currency_section()
        self._build_existing_accounts_section()
        self._build_expense_accounts_section()
        self._build_cashbox_section()
        self._build_bank_section()
        self.form_layout.addStretch(1)
        self.scroll.setWidget(self.form_body)
        page_layout.addWidget(self.scroll, 1)
        self._build_footer(page_layout)

    def _build_brand_header(self, parent_layout):
        row = QWidget(self.page_card)
        row.setObjectName("financialSetupBrandRow")
        row.setFixedHeight(BRAND_HEADER_HEIGHT)
        mark_horizontal_layout_host_ltr(row)
        layout = QGridLayout(row)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(0)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 3)
        layout.setColumnStretch(2, 1)

        company_host = QWidget(row)
        company_host.setLayoutDirection(LEFT_TO_RIGHT)
        company_layout = QVBoxLayout(company_host)
        company_layout.setContentsMargins(0, 0, 0, 0)
        company_layout.setAlignment(ALIGN_CENTER)
        company_logo = QLabel(company_host)
        company_logo.setFixedSize(BRAND_LOGO_SIZE, BRAND_LOGO_SIZE)
        company_logo.setAlignment(ALIGN_CENTER)
        company_layout.addWidget(company_logo, 0, ALIGN_CENTER)

        names_host = QWidget(row)
        names_host.setLayoutDirection(RIGHT_TO_LEFT)
        names_layout = QVBoxLayout(names_host)
        names_layout.setContentsMargins(0, 0, 0, 0)
        names_layout.setSpacing(0)
        names_layout.setAlignment(ALIGN_CENTER)
        company_name = QLabel("گروه تجاری الماس", names_host)
        register_static_caption(company_name, "گروه تجاری الماس")
        company_name.setObjectName("financialSetupCompanyName")
        align_label_center(company_name)
        product_name = QLabel("رسم کاسبی", names_host)
        register_static_caption(product_name, "رسم کاسبی")
        product_name.setObjectName("financialSetupProductName")
        align_label_center(product_name)
        names_layout.addWidget(company_name)
        names_layout.addWidget(product_name)

        product_host = QWidget(row)
        product_host.setLayoutDirection(LEFT_TO_RIGHT)
        product_layout = QVBoxLayout(product_host)
        product_layout.setContentsMargins(0, 0, 0, 0)
        product_layout.setAlignment(ALIGN_CENTER)
        product_logo = QLabel(product_host)
        product_logo.setFixedSize(BRAND_LOGO_SIZE, BRAND_LOGO_SIZE)
        product_logo.setAlignment(ALIGN_CENTER)
        product_layout.addWidget(product_logo, 0, ALIGN_CENTER)

        self._header_logo_labels = {"company": company_logo, "product": product_logo}
        layout.addWidget(company_host, 0, 0, 1, 1, ALIGN_CENTER)
        layout.addWidget(names_host, 0, 1, 1, 1)
        layout.addWidget(product_host, 0, 2, 1, 1, ALIGN_CENTER)
        parent_layout.addWidget(row)
        self._refresh_brand_logos()

        divider = QFrame(self.page_card)
        divider.setFixedHeight(2)
        divider.setStyleSheet("background-color: {}; border: 0;".format(self.colors["accent"]))
        parent_layout.addWidget(divider)

    def _refresh_brand_logos(self):
        paths = get_qt_brand_header_paths(self.theme_name)
        self.brand_logo_errors = []
        for key in ("company", "product"):
            path = paths[key]
            label = self._header_logo_labels[key]
            label.setStyleSheet("background: transparent; border: 0; padding: 0;")
            pixmap = QPixmap()
            if not pixmap.load(str(path)) or pixmap.isNull():
                label.setPixmap(QPixmap())
                label.setText("نشان موجود نیست")
                self.brand_logo_errors.append(key)
                self._brand_pixmaps.pop(key, None)
                continue
            scaled = pixmap.scaled(
                BRAND_LOGO_SIZE, BRAND_LOGO_SIZE, KEEP_ASPECT_RATIO, SMOOTH_TRANSFORMATION
            )
            self._brand_pixmaps[key] = scaled
            label.setText("")
            label.setPixmap(self._brand_pixmaps[key])

    def update_theme(self, theme_name):
        self.theme_name, self.colors = resolve_theme(theme_name)
        self.setStyleSheet(build_stylesheet(self.theme_name) + self._local_stylesheet())
        self._refresh_brand_logos()
        return self.theme_name

    def _build_page_heading(self, parent_layout):
        title_text = (
            "مدیریت صندوق‌ها و حساب‌های بانکی" if self.edit_mode else "تنظیمات مالی اولیه"
        )
        title = QLabel(title_text, self.page_card)
        register_static_caption(title, title_text)
        title.setObjectName("financialSetupTitle")
        align_label_center(title)
        parent_layout.addWidget(title)
        subtitle_text = (
            "حساب‌های قبلی حفظ می‌شوند؛ حساب‌های تازه به فهرست اضافه خواهند شد."
            if self.edit_mode else
            "واحد پول دفاتر را انتخاب کنید و صندوق‌ها و حساب‌های بانکی اولیه را تعریف کنید."
        )
        subtitle = QLabel(subtitle_text, self.page_card)
        register_static_caption(subtitle, subtitle_text)
        subtitle.setObjectName("financialSetupSubtitle")
        subtitle.setWordWrap(True)
        align_label_center(subtitle)
        parent_layout.addWidget(subtitle)

    def _section(self, title):
        panel = QFrame(self.form_body)
        panel.setObjectName("financialSetupSection")
        panel.setLayoutDirection(RIGHT_TO_LEFT)
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(10, 8, 10, 8)
        panel_layout.setSpacing(6)
        heading = QLabel(title, panel)
        register_static_caption(heading, title)
        heading.setObjectName("financialSetupSectionHeading")
        align_label_right(heading)
        panel_layout.addWidget(heading)
        content = QWidget(panel)
        content.setLayoutDirection(RIGHT_TO_LEFT)
        panel_layout.addWidget(content)
        self.form_layout.addWidget(panel)
        return content

    def _field_block(self, parent, title, value="", field_type="line", values=None,
                     key=None, ltr=False, placeholder=""):
        block = QWidget(parent)
        block.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QVBoxLayout(block)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        caption = QLabel(title, block)
        register_static_caption(caption, title)
        caption.setObjectName("financialSetupFieldCaption")
        align_label_right(caption)
        layout.addWidget(caption)

        if field_type == "combo":
            field = QComboBox(block)
            field.setObjectName("financialSetupCombo")
            for option in (values or ()):
                field.addItem(str(option), str(option))
            if tuple(str(option) for option in (values or ())) == tuple(ACCOUNT_TYPE_TITLES):
                register_static_combo_items(field, values)
            field.setCurrentIndex(-1)
            field.setLayoutDirection(RIGHT_TO_LEFT)
            field.setMinimumHeight(36)
            if value:
                canonical_value = str(value)
                matching_index = next(
                    (index for index in range(field.count())
                     if str(field.itemData(index)) == canonical_value), -1
                )
                if matching_index >= 0:
                    field.setCurrentIndex(matching_index)
                else:
                    field.setCurrentText(canonical_value)
        elif field_type == "editable_combo":
            field = QComboBox(block)
            field.setObjectName("financialSetupCombo")
            field.setEditable(True)
            for option in (values or ()):
                field.addItem(str(option), str(option))
            field.setMinimumHeight(36)
            field.setLayoutDirection(RIGHT_TO_LEFT)
            editor = field.lineEdit()
            if editor is not None:
                editor.setPlaceholderText(placeholder)
                align_input_right(editor)
            if value:
                field.setCurrentText(str(value))
        else:
            field = QLineEdit(block)
            field.setObjectName("financialSetupInput")
            field.setMinimumHeight(36)
            field.setPlaceholderText(placeholder)
            if value:
                field.setText(str(value))
            if ltr:
                mark_physical_ltr(field)
            else:
                align_input_right(field)
        layout.addWidget(field)
        if key:
            block.setProperty("financial_field_key", str(key))
        return block, field

    def _add_physical_grid_field(self, grid, row, physical_column, columns, block):
        # The grid host is LTR, so the last column is physically at the right.
        grid.addWidget(block, row, columns - 1 - int(physical_column), 1, 1)

    def _build_currency_section(self):
        content = self._section("۱. واحد پول پایه دفاتر")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(6)
        description_text = "واحدی را انتخاب کنید که تمام مانده‌ها و دفاتر مالی بر مبنای آن نگهداری شوند."
        description = QLabel(description_text, content)
        register_static_caption(description, description_text)
        description.setObjectName("financialSetupMuted")
        align_label_right(description)
        layout.addWidget(description)

        button_host = QWidget(content)
        mark_horizontal_layout_host_ltr(button_host)
        button_layout = QHBoxLayout(button_host)
        set_physical_rtl_row(button_layout)
        button_layout.setContentsMargins(0, 0, 0, 0)
        button_layout.setSpacing(8)
        self.currency_buttons = {}
        for code in BASE_CURRENCIES:
            button = QPushButton(CURRENCY_TITLES[code], button_host)
            register_static_caption(button, CURRENCY_TITLES[code])
            button.setObjectName("financialSetupCurrency")
            button.clicked.connect(lambda _checked=False, value=code: self._select_currency(value))
            button.setEnabled(not self.view_only and not self.currency_locked)
            self.currency_buttons[code] = button
            button_layout.addWidget(button)
        button_layout.addStretch(1)
        layout.addWidget(button_host)

        currency_hint_text = "هر ۱ تومان برابر با ۱۰ ریال است؛ مبلغ‌ها در دفاتر با واحد پایه ذخیره می‌شوند."
        self.currency_hint = QLabel(currency_hint_text, content)
        register_static_caption(self.currency_hint, currency_hint_text)
        self.currency_hint.setObjectName("financialSetupMuted")
        self.currency_hint.setWordWrap(True)
        align_label_right(self.currency_hint)
        if self.currency_locked:
            self.currency_hint.setText(
                "واحد پول پایه به‌دلیل ثبت مانده افتتاحیه یا سند مالی قفل شده و قابل تغییر نیست."
            )
            register_static_caption(
                self.currency_hint,
                "واحد پول پایه به‌دلیل ثبت مانده افتتاحیه یا سند مالی قفل شده و قابل تغییر نیست.",
            )
        layout.addWidget(self.currency_hint)

    def _build_existing_accounts_section(self):
        accounts = list(self.initial_configuration.get("accounts") or [])
        if not accounts:
            return
        content = self._section("حساب‌های ثبت‌شده")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 2, 2, 2)
        table = QTableWidget(len(accounts), 7, content)
        table.setObjectName("financialSetupAccountsTable")
        account_headers = (
            "نوع حساب", "عنوان", "بانک", "شماره حساب / شبا", "مانده افتتاحیه", "تاریخ مانده", "وضعیت"
        )
        table.setHorizontalHeaderLabels(account_headers)
        register_static_table_headers(table, account_headers)
        table.setEditTriggers(NO_EDIT_TRIGGERS)
        table.setAlternatingRowColors(True)
        table.setLayoutDirection(RIGHT_TO_LEFT)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setLayoutDirection(RIGHT_TO_LEFT)
        table.horizontalHeader().setDefaultAlignment(ALIGN_RIGHT | ALIGN_VCENTER)
        table.horizontalHeader().setSectionResizeMode(STRETCH)
        for row_index, account in enumerate(accounts):
            kind = "صندوق" if account.get("account_kind") == "cashbox" else "بانک"
            number = account.get("account_number") or account.get("sheba") or account.get("cashbox_code") or "—"
            amount = account.get("opening_amount")
            currency = account.get("opening_currency") or (self.initial_configuration.get("settings") or {}).get("base_currency", "IRT")
            amount_text = "—" if amount is None else rtl_money_text(
                format_decimal_persian(amount), CURRENCY_TITLES.get(currency, "")
            )
            date_text = "—"
            raw_date = account.get("opening_date")
            if raw_date:
                try:
                    date_text = format_jalali(date.fromisoformat(str(raw_date)))
                except Exception:
                    date_text = ""
            values = (
                kind, account.get("title") or "—", account.get("bank_name") or "—",
                to_persian_digits(number), amount_text, date_text,
                "فعال" if account.get("is_active", 1) else "غیرفعال",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(normalize_persian_display(value))
                item.setTextAlignment(ALIGN_RIGHT | ALIGN_VCENTER)
                table.setItem(row_index, column, item)
        table.setMinimumHeight(min(220, 48 + len(accounts) * 28))
        layout.addWidget(table)

    def _build_expense_accounts_section(self):
        content = self._section("سرفصل‌های پیش‌فرض هزینه")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(4, 2, 4, 2)
        description_text = (
            "این سرفصل‌ها به‌صورت خودکار در کدینگ حسابداری ایجاد شده‌اند و آمادهٔ استفاده هستند:"
        )
        description = QLabel(description_text, content)
        register_static_caption(description, description_text)
        description.setObjectName("financialSetupMuted")
        description.setWordWrap(True)
        align_label_right(description)
        layout.addWidget(description)
        defaults_text = "هزینه حمل و جابه‌جایی فروشگاه  •  هزینه‌های عملیاتی  •  سایر هزینه‌ها"
        defaults = QLabel(defaults_text, content)
        register_static_caption(defaults, defaults_text)
        defaults.setStyleSheet("font-weight: 800; color: {}; background: transparent;".format(self.colors["primary"]))
        align_label_right(defaults)
        layout.addWidget(defaults)
        hint_text = "پس از راه‌اندازی، از بخش «سایر هزینه‌ها» می‌توانید عنوان‌های جدید را اضافه کنید."
        hint = QLabel(hint_text, content)
        register_static_caption(hint, hint_text)
        hint.setObjectName("financialSetupMuted")
        hint.setWordWrap(True)
        align_label_right(hint)
        layout.addWidget(hint)

    def _build_cashbox_section(self):
        content = self._section("۲. صندوق‌ها")
        self.cashbox_host = QWidget(content)
        self.cashbox_host.setLayoutDirection(RIGHT_TO_LEFT)
        self.cashbox_layout = QVBoxLayout(self.cashbox_host)
        self.cashbox_layout.setContentsMargins(0, 0, 0, 0)
        self.cashbox_layout.setSpacing(5)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.addWidget(self.cashbox_host)
        self.add_cashbox_button = QPushButton("افزودن صندوق دیگر", content)
        register_static_caption(self.add_cashbox_button, "افزودن صندوق دیگر")
        self.add_cashbox_button.setObjectName("financialSetupSecondary")
        self.add_cashbox_button.clicked.connect(lambda: self._add_cashbox_row())
        self.add_cashbox_button.setEnabled(not self.view_only)
        button_host = QWidget(content)
        mark_horizontal_layout_host_ltr(button_host)
        button_layout = QHBoxLayout(button_host)
        set_physical_rtl_row(button_layout)
        button_layout.setContentsMargins(0, 0, 0, 0)
        button_layout.addWidget(self.add_cashbox_button)
        button_layout.addStretch(1)
        layout.addWidget(button_host)

        existing = list(self.initial_configuration.get("accounts") or [])
        has_cashbox = any(item.get("account_kind") == "cashbox" and item.get("is_active", 1) for item in existing)
        if not has_cashbox and not self.edit_mode and not self.view_only:
            self._add_cashbox_row({
                "title": "صندوق نقدی فروشگاه",
                "opening_amount": "۰",
                "opening_date": format_jalali(date.today()),
            })

    def _build_bank_section(self):
        content = self._section("۳. حساب‌های بانکی")
        self.bank_host = QWidget(content)
        self.bank_host.setLayoutDirection(RIGHT_TO_LEFT)
        self.bank_layout = QVBoxLayout(self.bank_host)
        self.bank_layout.setContentsMargins(0, 0, 0, 0)
        self.bank_layout.setSpacing(5)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.addWidget(self.bank_host)
        self.add_bank_button = QPushButton("افزودن حساب بانکی", content)
        register_static_caption(self.add_bank_button, "افزودن حساب بانکی")
        self.add_bank_button.setObjectName("financialSetupSecondary")
        self.add_bank_button.clicked.connect(lambda: self._add_bank_row())
        self.add_bank_button.setEnabled(not self.view_only)
        button_host = QWidget(content)
        mark_horizontal_layout_host_ltr(button_host)
        button_layout = QHBoxLayout(button_host)
        set_physical_rtl_row(button_layout)
        button_layout.setContentsMargins(0, 0, 0, 0)
        button_layout.addWidget(self.add_bank_button)
        button_layout.addStretch(1)
        layout.addWidget(button_host)

    def _build_footer(self, parent_layout):
        footer = QWidget(self.page_card)
        mark_horizontal_layout_host_ltr(footer)
        layout = QHBoxLayout(footer)
        set_physical_rtl_row(layout)
        layout.setContentsMargins(0, 5, 0, 0)
        layout.setSpacing(8)
        save_text = (
            "ثبت حساب‌های جدید و ذخیره تنظیمات" if self.edit_mode
            else "ذخیره تنظیمات مالی و ورود به برنامه"
        )
        self.save_button = QPushButton(save_text, footer)
        register_static_caption(self.save_button, save_text)
        self.save_button.setObjectName("financialSetupPrimary")
        self.save_button.setMinimumWidth(240)
        self.save_button.setEnabled(not self.view_only)
        self.save_button.clicked.connect(self._submit)
        layout.addWidget(self.save_button, 0)

        self.back_button = None
        if self.on_cancel is not None:
            self.back_button = QPushButton("بازگشت", footer)
            register_static_caption(self.back_button, "بازگشت")
            self.back_button.setObjectName("financialSetupSecondary")
            self.back_button.clicked.connect(self._cancel)
            layout.addWidget(self.back_button, 0)
        self.status_label = QLabel("", footer)
        self.status_label.setObjectName("financialSetupStatus")
        self.status_label.setWordWrap(True)
        align_label_right(self.status_label)
        layout.addWidget(self.status_label, 1)
        parent_layout.addWidget(footer)
        if self.brand_logo_errors:
            self.status_label.setText("بارگذاری نشان‌های سربرگ کامل نشد؛ پوشهٔ assets/brand/header را بررسی کنید.")

    def _cancel(self):
        """Return from setup without changing saved financial configuration."""
        if callable(self.on_cancel):
            try:
                self.on_cancel()
            except Exception as exc:
                QMessageBox.warning(
                    self, "بازگشت از تنظیمات مالی",
                    "بازگشت انجام نشد. پنجره باز می‌ماند تا اطلاعات حفظ شوند.\n\n{}".format(exc),
                )
                return
        self.reject()

    def _select_currency(self, code):
        if self.view_only or self.currency_locked or code not in BASE_CURRENCIES:
            return
        self.selected_currency = code
        self._refresh_currency_buttons()

    def _refresh_currency_buttons(self):
        for code, button in self.currency_buttons.items():
            selected = code == self.selected_currency
            button.setProperty("selected", "true" if selected else "false")
            button.setEnabled(not self.view_only and not self.currency_locked)
            button.style().unpolish(button)
            button.style().polish(button)
        currency_title = CURRENCY_TITLES.get(self.selected_currency, "واحد پایه")
        for row in self.cashbox_rows + self.bank_rows:
            caption = row.get("amount_caption")
            if caption is not None:
                caption_text = "مانده افتتاحیه ({})".format(currency_title)
                register_static_caption(caption, caption_text)
            self._refresh_equivalent(row)

    @staticmethod
    def _field_text(field):
        if isinstance(field, QComboBox):
            data = field.currentData()
            return str(data if data is not None else (field.currentText() or "")).strip()
        return str(field.text() or "").strip()

    def _add_equivalent(self, row, parent_layout):
        label = QLabel("", row["frame"])
        label.setObjectName("financialSetupEquivalent")
        label.setWordWrap(True)
        align_label_right(label)
        parent_layout.addWidget(label)
        row["equivalent_label"] = label
        row["opening_amount"].textChanged.connect(lambda _value, item=row: self._refresh_equivalent(item))
        self._refresh_equivalent(row)

    def _refresh_equivalent(self, row):
        label = row.get("equivalent_label")
        field = row.get("opening_amount")
        if label is None or field is None:
            return
        raw = to_standard_digits(self._field_text(field))
        for separator in (",", "٬", "،", " ", "\u00a0"):
            raw = raw.replace(separator, "")
        if not raw or not raw.isdigit() or self.selected_currency not in BASE_CURRENCIES:
            label.setText("")
            label.setVisible(False)
            return
        amount = int(raw)
        other_currency = "IRT" if self.selected_currency == "IRR" else "IRR"
        try:
            other = format_decimal_persian(convert_amount(amount, self.selected_currency, other_currency))
            label.setText("معادل {}".format(rtl_money_text(other, CURRENCY_TITLES[other_currency])))
            label.setVisible(True)
        except Exception:
            label.setText("")
            label.setVisible(False)

    def _new_line_field(self, parent, value="", placeholder="", numeric=False, ltr=False):
        field = QLineEdit(parent)
        field.setObjectName("financialSetupInput")
        field.setMinimumHeight(36)
        field.setPlaceholderText(placeholder)
        if value:
            field.setText(to_persian_digits(value) if numeric else str(value))
        if ltr:
            mark_physical_ltr(field)
        else:
            align_input_right(field)
        return field

    def _attach_grouped_amount_input(self, field):
        """Group integer amounts as the user types while retaining cursor position."""
        def format_live(_value=None):
            if self._formatting_amount:
                return
            raw_text = str(field.text() or "")
            cursor = field.cursorPosition()
            standard = to_standard_digits(raw_text)
            before_cursor = standard[:cursor]
            digits_before = sum(1 for char in before_cursor if char.isdigit())
            digits = "".join(char for char in standard if char.isdigit())
            if not digits:
                if raw_text:
                    self._formatting_amount = True
                    field.clear()
                    self._formatting_amount = False
                return
            formatted = to_persian_digits(format(int(digits), ",d").replace(",", "٬"))
            if formatted == raw_text:
                return
            new_cursor = 0
            seen = 0
            if digits_before > 0:
                for index, char in enumerate(formatted):
                    if char.isdigit():
                        seen += 1
                        new_cursor = index + 1
                        if seen >= digits_before:
                            break
            self._formatting_amount = True
            field.setText(formatted)
            field.setCursorPosition(min(new_cursor, len(formatted)))
            self._formatting_amount = False

        field.textEdited.connect(format_live)
        return field

    def _add_cashbox_row(self, initial=None):
        if self.view_only:
            return None
        initial = dict(initial or {})
        frame = QFrame(self.cashbox_host)
        frame.setObjectName("financialSetupSection")
        frame.setLayoutDirection(RIGHT_TO_LEFT)
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(9, 7, 9, 7)
        outer.setSpacing(5)
        row = {"frame": frame, "kind": "cashbox"}
        grid_host = QWidget(frame)
        mark_horizontal_layout_host_ltr(grid_host)
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(5)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        grid.setColumnStretch(3, 2)

        fields = (
            ("title", "نام صندوق *", initial.get("title", ""), False),
            ("cashbox_code", "کد صندوق (اختیاری)", initial.get("cashbox_code", ""), True),
            ("opening_amount", "مانده افتتاحیه ({})".format(CURRENCY_TITLES.get(self.selected_currency, "واحد پایه")), initial.get("opening_amount", "۰"), True),
            ("opening_date", "تاریخ مانده شمسی *", initial.get("opening_date", format_jalali(date.today())), True),
        )
        for physical_column, spec in enumerate(fields):
            key, title, value, numeric = spec
            block = QWidget(grid_host)
            block_layout = QVBoxLayout(block)
            block_layout.setContentsMargins(0, 0, 0, 0)
            block_layout.setSpacing(3)
            caption = QLabel(title, block)
            register_static_caption(caption, title)
            caption.setObjectName("financialSetupFieldCaption")
            align_label_right(caption)
            field = self._new_line_field(block, value, numeric=numeric)
            block_layout.addWidget(caption)
            block_layout.addWidget(field)
            self._add_physical_grid_field(grid, 0, physical_column, 4, block)
            row[key] = field
            if key == "opening_amount":
                row["amount_caption"] = caption
                self._attach_grouped_amount_input(field)
        outer.addWidget(grid_host)

        action_host = QWidget(frame)
        mark_horizontal_layout_host_ltr(action_host)
        action_layout = QHBoxLayout(action_host)
        set_physical_rtl_row(action_layout)
        action_layout.setContentsMargins(0, 0, 0, 0)
        remove = QPushButton("حذف این صندوق", action_host)
        register_static_caption(remove, "حذف این صندوق")
        remove.setObjectName("financialSetupDanger")
        remove.clicked.connect(lambda _checked=False, item=row: self._remove_row(self.cashbox_rows, item))
        action_layout.addWidget(remove)
        action_layout.addStretch(1)
        outer.addWidget(action_host)
        row["remove_button"] = remove

        equivalent_host = QWidget(frame)
        equivalent_layout = QVBoxLayout(equivalent_host)
        equivalent_layout.setContentsMargins(0, 0, 0, 0)
        self._add_equivalent(row, equivalent_layout)
        outer.addWidget(equivalent_host)

        self.cashbox_layout.addWidget(frame)
        self.cashbox_rows.append(row)
        return row

    def _add_bank_row(self, initial=None):
        if self.view_only:
            return None
        initial = dict(initial or {})
        frame = QFrame(self.bank_host)
        frame.setObjectName("financialSetupSection")
        frame.setLayoutDirection(RIGHT_TO_LEFT)
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(9, 7, 9, 7)
        outer.setSpacing(5)
        row = {"frame": frame, "kind": "bank"}

        header_host = QWidget(frame)
        mark_horizontal_layout_host_ltr(header_host)
        header_layout = QHBoxLayout(header_host)
        set_physical_rtl_row(header_layout)
        header_layout.setContentsMargins(0, 0, 0, 0)
        title_label = QLabel("حساب بانکی", header_host)
        register_static_caption(title_label, "حساب بانکی")
        title_label.setStyleSheet("font-weight: 800; color: {}; background: transparent;".format(self.colors["primary"]))
        align_label_right(title_label)
        header_layout.addWidget(title_label)
        header_layout.addStretch(1)
        remove = QPushButton("حذف این ردیف", header_host)
        register_static_caption(remove, "حذف این ردیف")
        remove.setObjectName("financialSetupDanger")
        remove.clicked.connect(lambda _checked=False, item=row: self._remove_row(self.bank_rows, item))
        header_layout.addWidget(remove)
        outer.addWidget(header_host)
        row["remove_button"] = remove

        grid_host = QWidget(frame)
        mark_horizontal_layout_host_ltr(grid_host)
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(5)
        for column in range(4):
            grid.setColumnStretch(column, 1)

        row_specs = (
            (("title", "عنوان حساب *", initial.get("title", ""), "line", None),
             ("bank_name", "نام بانک *", initial.get("bank_name", ""), "bank", None),
             ("account_type", "نوع حساب *", initial.get("account_type", ACCOUNT_TYPE_TITLES[0]), "type", None),
             ("branch_name", "نام شعبه", initial.get("branch_name", ""), "line", None)),
            (("account_number", "شماره حساب", initial.get("account_number", ""), "numeric", None),
             ("sheba", "شماره شبا", initial.get("sheba", ""), "ltr", None),
             ("opening_amount", "مانده افتتاحیه ({})".format(CURRENCY_TITLES.get(self.selected_currency, "واحد پایه")), initial.get("opening_amount", "۰"), "numeric", None),
             ("opening_date", "تاریخ مانده شمسی *", initial.get("opening_date", format_jalali(date.today())), "numeric", None)),
        )
        for row_index, specs in enumerate(row_specs):
            for physical_column, (key, title, value, field_kind, _unused) in enumerate(specs):
                block = QWidget(grid_host)
                block_layout = QVBoxLayout(block)
                block_layout.setContentsMargins(0, 0, 0, 0)
                block_layout.setSpacing(3)
                caption = QLabel(title, block)
                register_static_caption(caption, title)
                caption.setObjectName("financialSetupFieldCaption")
                align_label_right(caption)
                if field_kind == "bank":
                    field = QComboBox(block)
                    field.setObjectName("financialSetupCombo")
                    field.setEditable(True)
                    field.addItems(list(IRANIAN_BANKS))
                    field.setMinimumHeight(36)
                    field.setLayoutDirection(RIGHT_TO_LEFT)
                    if field.lineEdit() is not None:
                        align_input_right(field.lineEdit())
                    if value:
                        field.setCurrentText(str(value))
                elif field_kind == "type":
                    field = QComboBox(block)
                    field.setObjectName("financialSetupCombo")
                    for account_type in ACCOUNT_TYPE_TITLES:
                        field.addItem(str(account_type), str(account_type))
                    register_static_combo_items(field, ACCOUNT_TYPE_TITLES)
                    field.setMinimumHeight(36)
                    field.setLayoutDirection(RIGHT_TO_LEFT)
                    field.setCurrentIndex(max(0, next(
                        (index for index in range(field.count())
                         if str(field.itemData(index)) == str(value or ACCOUNT_TYPE_TITLES[0])), 0
                    )))
                else:
                    field = self._new_line_field(
                        block, value,
                        numeric=field_kind in ("numeric", "ltr"),
                        ltr=field_kind == "ltr",
                    )
                block_layout.addWidget(caption)
                block_layout.addWidget(field)
                self._add_physical_grid_field(grid, row_index, physical_column, 4, block)
                row[key] = field
                if key == "opening_amount":
                    row["amount_caption"] = caption
                    self._attach_grouped_amount_input(field)
        outer.addWidget(grid_host)

        equivalent_host = QWidget(frame)
        equivalent_layout = QVBoxLayout(equivalent_host)
        equivalent_layout.setContentsMargins(0, 0, 0, 0)
        self._add_equivalent(row, equivalent_layout)
        outer.addWidget(equivalent_host)

        self.bank_layout.addWidget(frame)
        self.bank_rows.append(row)
        return row

    def _remove_row(self, collection, row):
        if row not in collection:
            return
        collection.remove(row)
        try:
            row["frame"].hide()
            row["frame"].deleteLater()
        except Exception:
            pass

    def _load_existing_accounts(self):
        # Existing accounts are displayed in a read-only table; the shared
        # service appends newly registered accounts and never revises immutable
        # opening-balance documents from this first-run screen.
        return None

    def _collect_accounts(self):
        accounts = []
        for row in self.cashbox_rows:
            accounts.append({
                "account_kind": "cashbox",
                "title": self._field_text(row["title"]),
                "cashbox_code": self._field_text(row["cashbox_code"]),
                "opening_amount": self._field_text(row["opening_amount"]),
                "opening_date": self._field_text(row["opening_date"]),
            })
        for row in self.bank_rows:
            accounts.append({
                "account_kind": "bank",
                "title": self._field_text(row["title"]),
                "bank_name": self._field_text(row["bank_name"]),
                "account_type": self._field_text(row["account_type"]),
                "branch_name": self._field_text(row["branch_name"]),
                "account_number": self._field_text(row["account_number"]),
                "sheba": self._field_text(row["sheba"]),
                "opening_amount": self._field_text(row["opening_amount"]),
                "opening_date": self._field_text(row["opening_date"]),
            })
        return accounts

    def _format_amount_fields(self):
        for row in self.cashbox_rows + self.bank_rows:
            field = row.get("opening_amount")
            if field is None:
                continue
            raw = to_standard_digits(self._field_text(field))
            for separator in (",", "٬", "،", " ", "\u00a0"):
                raw = raw.replace(separator, "")
            if raw.isdigit() and raw:
                field.setText(to_persian_digits(format(int(raw), ",d").replace(",", "٬")))

    def _submit(self):
        if self.view_only or self._submitting:
            return
        if self.selected_currency not in BASE_CURRENCIES:
            self.status_label.setText("واحد پول پایه را انتخاب کنید.")
            return
        self._submitting = True
        self.save_button.setEnabled(False)
        self.status_label.setText("در حال بررسی و ذخیرهٔ تنظیمات مالی...")
        from .qt_compat import QApplication
        QApplication.processEvents()
        try:
            self._format_amount_fields()
            configuration = self.service.save_configuration(
                self.selected_currency, self._collect_accounts(), self.actor_user_id
            )
        except (FinancialSetupValidationError, ValueError, OSError) as exc:
            self.status_label.setText(str(exc))
            self.save_button.setEnabled(True)
            self._submitting = False
            return
        except Exception:
            self.status_label.setText(
                "ذخیرهٔ تنظیمات مالی انجام نشد. اطلاعات واردشده را بررسی و دوباره تلاش کنید."
            )
            self.save_button.setEnabled(True)
            self._submitting = False
            return

        self.saved_configuration = configuration
        self.status_label.setText("تنظیمات مالی با موفقیت ذخیره شد.")
        if callable(self.on_saved):
            try:
                self.on_saved(configuration)
            except Exception as exc:
                QMessageBox.warning(
                    self,
                    "تنظیمات ذخیره شد؛ همگام‌سازی نیاز به بررسی دارد",
                    "تنظیمات مالی ذخیره شدند، اما همگام‌سازی دفترکل کامل نشد. "
                    "اطلاعات مالی حذف یا بازنویسی نشده‌اند.\n\n{}".format(exc),
                )
        super(QtFinancialSetupDialog, self).accept()

    def accept(self):
        if self.saved_configuration is None and not self.view_only:
            self.status_label.setText("ابتدا تنظیمات مالی را ذخیره کنید.")
            return
        super(QtFinancialSetupDialog, self).accept()


__all__ = ["QtFinancialSetupDialog"]
