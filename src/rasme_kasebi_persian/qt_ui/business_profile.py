"""Operational Qt first-run business profile form.

The UI delegates all validation, storage, logo copying and audit history to
rasme_shared_core.business_profile_store.BusinessProfileService.  It does not
introduce a second profile schema or touch the identity database.
"""
from pathlib import Path

from rasme_shared_core.business_profile_store import BusinessProfileValidationError
from rasme_shared_core.persian_text import normalize_persian_display
from rasme_kasebi_persian.ui.brand_assets import get_qt_brand_header_paths

from .qt_compat import (
    QDialog, QWidget, QFrame, QLabel, QPushButton, QLineEdit, QComboBox,
    QPlainTextEdit, QVBoxLayout, QHBoxLayout, QGridLayout, QScrollArea,
    QPixmap, QFileDialog, QMessageBox, QSizePolicy, RIGHT_TO_LEFT,
    LEFT_TO_RIGHT, ALIGN_CENTER, KEEP_ASPECT_RATIO, SMOOTH_TRANSFORMATION,
    WINDOW_MAXIMIZED, SCROLLBAR_ALWAYS_OFF,
)
from .qt_rtl import (
    apply_physical_rtl, align_label_right, align_label_center,
    align_input_right, mark_physical_ltr, mark_horizontal_layout_host_ltr,
    set_physical_rtl_row,
)
from .qt_theme import THEME_DEFAULT, build_stylesheet, resolve_theme
from .language_style import (
    register_static_caption, register_static_window_title, register_static_placeholder,
    register_static_combo_items, apply_qt_language_style,
)


CONTENT_MAX_WIDTH = 1180
# Match the Tkinter first-run header: compact 68px brand marks in an 84px row.
BRAND_LOGO_SIZE = 68
BRAND_HEADER_HEIGHT = 84


class QtBusinessProfileDialog(QDialog):
    """First-run profile capture/edit page backed by the shared profile service."""

    def __init__(self, business_profile_service, actor_user_id, on_saved=None,
                 initial_profile=None, edit_mode=False, theme_name=THEME_DEFAULT,
                 parent=None):
        super(QtBusinessProfileDialog, self).__init__(parent)
        if business_profile_service is None:
            raise ValueError("سرویس مشخصات کسب‌وکار برای این صفحه الزامی است.")
        if not actor_user_id:
            raise ValueError("شناسهٔ کاربر ثبت‌کننده مشخص نیست.")

        self.business_profile_service = business_profile_service
        self.actor_user_id = str(actor_user_id)
        self.on_saved = on_saved
        self.initial_profile = dict(initial_profile or {})
        self.edit_mode = bool(edit_mode)
        self.theme_name, self.colors = resolve_theme(theme_name)
        self.logo_source = ""
        self.remove_logo = False
        self.logo_pixmap = None
        self.saved_profile = None
        self.fields = {}
        self._field_blocks = {}
        self._brand_pixmaps = {}
        self.brand_logo_paths = {}
        self.brand_logo_errors = []

        register_static_window_title(
            self,
            "رسم کاسبی | ویرایش مشخصات کسب‌وکار" if self.edit_mode
            else "رسم کاسبی | راه‌اندازی کسب‌وکار",
        )
        self.setMinimumSize(820, 620)
        self.resize(1180, 820)
        self.setWindowState(self.windowState() | WINDOW_MAXIMIZED)
        self.setLayoutDirection(RIGHT_TO_LEFT)
        self.setStyleSheet(build_stylesheet(self.theme_name) + self._local_stylesheet())

        self._build_ui()
        self._load_values()
        apply_physical_rtl(self, recursive=True)
        self._refresh_brand_logos()
        apply_qt_language_style(self)

    def _local_stylesheet(self):
        c = self.colors
        return """
        QFrame#businessProfilePageCard {{
            background: {surface}; border: 1px solid {border}; border-radius: 14px;
        }}
        QFrame#businessProfileBrandRow {{
            background: {surface}; border: 0;
        }}
        QLabel#businessProfileCompanyName {{
            color: {accent}; font-size: 13pt; font-weight: 800; background: transparent;
        }}
        QLabel#businessProfileProductName {{
            color: {primary}; font-size: 20pt; font-weight: 900; background: transparent;
        }}
        QLabel#businessProfilePageHeading {{
            color: {primary}; font-size: 16pt; font-weight: 800; background: transparent;
        }}
        QLabel#businessProfileSubtitle {{ color: {muted}; background: transparent; }}
        QFrame#businessProfileSection {{
            background: {surface}; border: 1px solid {border}; border-radius: 10px;
        }}
        QLabel#businessProfileSectionHeading {{
            color: {primary}; background: {accent_soft}; border: 0;
            border-radius: 6px; padding: 6px 9px; font-weight: 800;
        }}
        QLabel#businessProfileFieldCaption {{ color: {text}; background: transparent; font-weight: 700; }}
        QLineEdit#businessProfileInput, QComboBox#businessProfileCombo,
        QPlainTextEdit#businessProfileTextArea {{
            background: {surface_alt}; color: {text}; border: 1px solid {border};
            border-radius: 7px; padding: 6px 9px; selection-background-color: {accent};
        }}
        QLineEdit#businessProfileInput:focus, QComboBox#businessProfileCombo:focus,
        QPlainTextEdit#businessProfileTextArea:focus {{ border: 1px solid {accent}; }}
        QLabel#businessProfileLogoPreview {{
            background: {surface_alt}; border: 1px dashed {border}; border-radius: 8px;
            color: {muted}; padding: 5px;
        }}
        QLabel#businessProfileStatus {{ color: {danger}; background: transparent; }}
        QPushButton#businessProfileSave {{
            background: {accent}; color: #FFFFFF; border: 1px solid {accent};
            border-radius: 8px; padding: 8px 18px; font-weight: 800; min-height: 34px;
        }}
        QPushButton#businessProfileSave:hover {{ background: {primary}; border-color: {primary}; }}
        QPushButton#businessProfileSecondary {{
            background: {surface_alt}; color: {text}; border: 1px solid {border};
            border-radius: 8px; padding: 7px 14px; min-height: 34px;
        }}
        QPushButton#businessProfileDanger {{
            background: transparent; color: {danger}; border: 1px solid transparent;
            padding: 5px 10px;
        }}
        QScrollArea#businessProfileScroll, QScrollArea#businessProfileScroll QWidget#qt_scrollarea_viewport {{
            background: transparent; border: 0;
        }}
        """.format(**c)

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(0)

        page = QFrame(self)
        page.setObjectName("businessProfilePageCard")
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
        self.scroll.setObjectName("businessProfileScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(SCROLLBAR_ALWAYS_OFF)
        self.scroll.setLayoutDirection(RIGHT_TO_LEFT)
        self.form_body = QWidget(self.scroll)
        self.form_body.setLayoutDirection(RIGHT_TO_LEFT)
        self.form_layout = QVBoxLayout(self.form_body)
        self.form_layout.setContentsMargins(2, 2, 2, 4)
        self.form_layout.setSpacing(7)
        self._build_identity_section()
        self._build_contact_section()
        self._build_address_section()
        self._build_logo_section()
        self.form_layout.addStretch(1)
        self.scroll.setWidget(self.form_body)
        page_layout.addWidget(self.scroll, 1)

        self._build_footer(page_layout)

    def _build_brand_header(self, parent_layout):
        """Build the same 1:3:1 corporate/title/product header as Tkinter.

        The host is explicitly LTR so grid column 0 is always the physical
        left side (ALMAS GROUP) and column 2 is always the physical right side
        (Rasme Kasebi), independent of the Persian application direction.
        """
        row = QWidget(self.page_card)
        row.setObjectName("businessProfileBrandRow")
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
        company_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        company_layout = QVBoxLayout(company_host)
        company_layout.setContentsMargins(0, 0, 0, 0)
        company_layout.setAlignment(ALIGN_CENTER)
        self.company_logo_label = QLabel(company_host)
        self.company_logo_label.setObjectName("businessProfileCompanyLogo")
        self.company_logo_label.setFixedSize(BRAND_LOGO_SIZE, BRAND_LOGO_SIZE)
        self.company_logo_label.setAlignment(ALIGN_CENTER)
        self.company_logo_label.setToolTip("نشان گروه تجاری الماس")
        company_layout.addWidget(self.company_logo_label, 0, ALIGN_CENTER)

        names_host = QWidget(row)
        names_host.setLayoutDirection(RIGHT_TO_LEFT)
        names_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        names_layout = QVBoxLayout(names_host)
        names_layout.setContentsMargins(0, 0, 0, 0)
        names_layout.setSpacing(0)
        names_layout.setAlignment(ALIGN_CENTER)
        self.company_name_label = QLabel("گروه تجاری الماس", names_host)
        register_static_caption(self.company_name_label, "گروه تجاری الماس")
        self.company_name_label.setObjectName("businessProfileCompanyName")
        align_label_center(self.company_name_label)
        self.product_name_label = QLabel("رسم کاسبی", names_host)
        register_static_caption(self.product_name_label, "رسم کاسبی")
        self.product_name_label.setObjectName("businessProfileProductName")
        align_label_center(self.product_name_label)
        names_layout.addWidget(self.company_name_label)
        names_layout.addWidget(self.product_name_label)

        product_host = QWidget(row)
        product_host.setLayoutDirection(LEFT_TO_RIGHT)
        product_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        product_layout = QVBoxLayout(product_host)
        product_layout.setContentsMargins(0, 0, 0, 0)
        product_layout.setAlignment(ALIGN_CENTER)
        self.product_logo_label = QLabel(product_host)
        self.product_logo_label.setObjectName("businessProfileProductLogo")
        self.product_logo_label.setFixedSize(BRAND_LOGO_SIZE, BRAND_LOGO_SIZE)
        self.product_logo_label.setAlignment(ALIGN_CENTER)
        self.product_logo_label.setToolTip("نشان نرم‌افزار رسم کاسبی")
        product_layout.addWidget(self.product_logo_label, 0, ALIGN_CENTER)

        # Grid columns are kept physically stable by the LTR host:
        # left = corporate logo, center = two-line name, right = product logo.
        layout.addWidget(company_host, 0, 0, 1, 1, ALIGN_CENTER)
        layout.addWidget(names_host, 0, 1, 1, 1)
        layout.addWidget(product_host, 0, 2, 1, 1, ALIGN_CENTER)
        parent_layout.addWidget(row)

        divider = QFrame(self.page_card)
        divider.setFixedHeight(2)
        divider.setStyleSheet("background-color: {}; border: 0;".format(self.colors["accent"]))
        parent_layout.addWidget(divider)

    def _build_page_heading(self, parent_layout):
        heading = QLabel("راه‌اندازی کسب‌وکار", self.page_card)
        register_static_caption(heading, "راه‌اندازی کسب‌وکار")
        heading.setObjectName("businessProfilePageHeading")
        align_label_center(heading)
        parent_layout.addWidget(heading)
        title = QLabel(
            "مشخصات کسب‌وکار و اطلاعات قانونی", self.page_card
        )
        register_static_caption(title, "مشخصات کسب‌وکار و اطلاعات قانونی")
        title.setObjectName("businessProfileFieldCaption")
        title.setStyleSheet("font-size: 11pt; font-weight: 800;")
        align_label_center(title)
        parent_layout.addWidget(title)
        subtitle_text = (
            "اطلاعات این صفحه در سربرگ فاکتورها و گزارش‌ها استفاده می‌شود. موارد ستاره‌دار الزامی هستند."
        )
        subtitle = QLabel(subtitle_text, self.page_card)
        register_static_caption(subtitle, subtitle_text)
        subtitle.setObjectName("businessProfileSubtitle")
        subtitle.setWordWrap(True)
        align_label_center(subtitle)
        parent_layout.addWidget(subtitle)

    def _section(self, title):
        panel = QFrame(self.form_body)
        panel.setObjectName("businessProfileSection")
        panel.setLayoutDirection(RIGHT_TO_LEFT)
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(10, 8, 10, 8)
        panel_layout.setSpacing(6)
        heading = QLabel(title, panel)
        register_static_caption(heading, title)
        heading.setObjectName("businessProfileSectionHeading")
        align_label_right(heading)
        panel_layout.addWidget(heading)
        content = QWidget(panel)
        # Use physical LTR grid ordering: column 1 is the visual right column,
        # matching the approved Tkinter form exactly.
        content.setLayoutDirection(LEFT_TO_RIGHT)
        grid = QGridLayout(content)
        grid.setContentsMargins(2, 0, 2, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        panel_layout.addWidget(content)
        self.form_layout.addWidget(panel)
        return grid

    def _field_block(self, parent, key, title, required=False, multiline=False,
                     lines=2, left_to_right=False, combo_values=None):
        block = QWidget(parent)
        block.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QVBoxLayout(block)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        caption_text = title + (" *" if required else "")
        caption = QLabel(caption_text, block)
        register_static_caption(caption, caption_text)
        caption.setObjectName("businessProfileFieldCaption")
        align_label_right(caption)
        caption.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        layout.addWidget(caption)

        if combo_values is not None:
            field = QComboBox(block)
            field.setObjectName("businessProfileCombo")
            for option in combo_values:
                field.addItem(str(option), str(option))
            register_static_combo_items(field, combo_values)
            field.setLayoutDirection(RIGHT_TO_LEFT)
            field.setMinimumHeight(36)
            field.setPlaceholderText("نوع مؤدی را انتخاب کنید")
            register_static_placeholder(field, "نوع مؤدی را انتخاب کنید")
            field.setCurrentIndex(-1)
        elif multiline:
            field = QPlainTextEdit(block)
            field.setObjectName("businessProfileTextArea")
            field.setMinimumHeight(max(60, int(lines) * 25 + 12))
            align_input_right(field)
        else:
            field = QLineEdit(block)
            field.setObjectName("businessProfileInput")
            field.setMinimumHeight(36)
            if left_to_right:
                mark_physical_ltr(field)
            else:
                align_input_right(field)
        if key:
            self.fields[key] = field
            self._field_blocks[key] = block
        layout.addWidget(field)
        return block, field

    def _add_two_fields(self, grid, row, right_spec, left_spec):
        right_block, right_field = self._field_block(grid.parentWidget(), *right_spec)
        left_block, left_field = self._field_block(grid.parentWidget(), *left_spec)
        grid.addWidget(left_block, row, 0)
        grid.addWidget(right_block, row, 1)
        return right_field, left_field

    def _add_full_field(self, grid, row, spec):
        block, field = self._field_block(grid.parentWidget(), *spec)
        grid.addWidget(block, row, 0, 1, 2)
        return field

    def _build_identity_section(self):
        grid = self._section("۱. هویت تجاری و قانونی")
        self._add_two_fields(
            grid, 0,
            ("business_name", "نام تجاری / عنوان بنگاه", True),
            ("taxpayer_type", "نوع مؤدی", True, False, 2, False, ("حقیقی", "حقوقی")),
        )
        self._add_two_fields(
            grid, 1,
            ("legal_name", "نام و نام خانوادگی مؤدی", True),
            ("national_or_company_id", "کد ملی مؤدی", True),
        )
        self._add_two_fields(
            grid, 2,
            ("economic_code", "کد اقتصادی", True),
            ("registration_number", "شماره ثبت شخص حقوقی", False),
        )
        self.registration_block = self._field_blocks["registration_number"]
        activity = self._add_full_field(
            grid, 3, ("business_activity", "شرح زمینه فعالیت (اختیاری)", False, True, 3)
        )
        hint_text = "برای مؤدی حقیقی: کد ملی ۱۰ رقمی؛ برای شخص حقوقی: شناسه ملی ۱۱ رقمی."
        hint = QLabel(hint_text, grid.parentWidget())
        register_static_caption(hint, hint_text)
        hint.setObjectName("rasmeMuted")
        align_label_right(hint)
        grid.addWidget(hint, 4, 0, 1, 2)
        self.taxpayer_type_combo = self.fields["taxpayer_type"]
        self.taxpayer_type_combo.currentIndexChanged.connect(
            lambda _index: self._taxpayer_type_changed(self.taxpayer_type_combo.currentData())
        )
        self._taxpayer_type_changed()

    def _build_contact_section(self):
        grid = self._section("۲. اطلاعات تماس")
        self._add_two_fields(
            grid, 0,
            ("phone_primary", "تلفن اصلی", True),
            ("mobile", "تلفن همراه (اختیاری)", False),
        )
        self._add_two_fields(
            grid, 1,
            ("phone_secondary", "تلفن دوم (اختیاری)", False),
            ("email", "نشانی رایانامه (اختیاری)", False, False, 2, True),
        )
        self._add_full_field(
            grid, 2, ("website", "نشانی وبگاه (اختیاری)", False, False, 2, True)
        )
        hint_text = "عددها در این فرم به شکل رقم‌های فارسی نمایش داده می‌شوند."
        hint = QLabel(hint_text, grid.parentWidget())
        register_static_caption(hint, hint_text)
        hint.setObjectName("rasmeMuted")
        align_label_right(hint)
        grid.addWidget(hint, 3, 0, 1, 2)

    def _build_address_section(self):
        grid = self._section("۳. نشانی کسب‌وکار")
        self._add_two_fields(
            grid, 0,
            ("province", "استان (اختیاری)", False),
            ("city", "شهر", True),
        )
        self._add_full_field(
            grid, 1, ("postal_code", "کد پستی (۱۰ رقم، اختیاری)", False)
        )
        self._add_full_field(grid, 2, ("address", "نشانی کامل", True, True, 2))
        self._add_full_field(grid, 3, ("notes", "توضیحات (اختیاری)", False, True, 2))

    def _build_logo_section(self):
        grid = self._section("۴. لوگوی اختصاصی بنگاه (اختیاری)")
        host = QWidget(grid.parentWidget())
        host.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QHBoxLayout(host)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(10)
        self.logo_preview = QLabel("بدون لوگوی اختصاصی", host)
        self.logo_preview.setObjectName("businessProfileLogoPreview")
        self.logo_preview.setFixedSize(126, 104)
        self.logo_preview.setAlignment(ALIGN_CENTER)
        layout.addWidget(self.logo_preview, 0)

        action_host = QWidget(host)
        action_host.setLayoutDirection(RIGHT_TO_LEFT)
        actions = QVBoxLayout(action_host)
        actions.setContentsMargins(0, 0, 0, 0)
        self.choose_logo_button = QPushButton("انتخاب تصویر پی‌ان‌جی", action_host)
        register_static_caption(self.choose_logo_button, "انتخاب تصویر پی‌ان‌جی")
        self.choose_logo_button.setObjectName("businessProfileSecondary")
        self.choose_logo_button.clicked.connect(self._choose_logo)
        actions.addWidget(self.choose_logo_button)
        self.remove_logo_button = QPushButton("حذف لوگوی اختصاصی", action_host)
        register_static_caption(self.remove_logo_button, "حذف لوگوی اختصاصی")
        self.remove_logo_button.setObjectName("businessProfileDanger")
        self.remove_logo_button.clicked.connect(self._remove_logo)
        actions.addWidget(self.remove_logo_button)
        actions.addStretch(1)
        layout.addWidget(action_host, 0)

        note_text = (
            "فقط لوگوی کسب‌وکار خودت؛ نشان‌های رسمی رسم کاسبی و گروه الماس جداگانه و ثابت باقی می‌مانند.\n"
            "تصویر با قالب پی‌ان‌جی تا ۵ مگابایت پذیرفته می‌شود و فایل اصلی با کیفیت خودش نگهداری می‌شود."
        )
        note = QLabel(note_text, host)
        register_static_caption(note, note_text)
        note.setWordWrap(True)
        note.setObjectName("rasmeMuted")
        align_label_right(note)
        layout.addWidget(note, 1)
        grid.addWidget(host, 0, 0, 1, 2)
        if self.initial_profile.get("logo_path"):
            self._show_logo(self.initial_profile["logo_path"])

    def _build_footer(self, parent_layout):
        footer = QWidget(self.page_card)
        footer.setLayoutDirection(LEFT_TO_RIGHT)
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(0, 5, 0, 0)
        layout.setSpacing(8)
        set_physical_rtl_row(layout)

        save_text = "ذخیره تغییرات" if self.edit_mode else "ذخیره اطلاعات و ورود به برنامه"
        self.save_button = QPushButton(save_text, footer)
        register_static_caption(self.save_button, save_text)
        self.save_button.setObjectName("businessProfileSave")
        self.save_button.setMinimumWidth(210)
        self.save_button.clicked.connect(self._submit)
        layout.addWidget(self.save_button, 0)

        self.cancel_button = None
        if self.edit_mode:
            self.cancel_button = QPushButton("بازگشت", footer)
            register_static_caption(self.cancel_button, "بازگشت")
            self.cancel_button.setObjectName("businessProfileSecondary")
            self.cancel_button.clicked.connect(self.reject)
            layout.addWidget(self.cancel_button, 0)

        self.status_label = QLabel("", footer)
        self.status_label.setObjectName("businessProfileStatus")
        self.status_label.setWordWrap(True)
        align_label_right(self.status_label)
        layout.addWidget(self.status_label, 1)
        parent_layout.addWidget(footer)

    def _refresh_brand_logos(self):
        """Load both theme-specific image files and expose missing assets clearly."""
        paths = get_qt_brand_header_paths(self.theme_name)
        self.brand_logo_paths = {key: str(Path(value).resolve()) for key, value in paths.items()
                                 if key in ("company", "product")}
        self.brand_logo_errors = []
        loaded_company = self._set_header_logo(
            self.company_logo_label, self.brand_logo_paths["company"], "company"
        )
        loaded_product = self._set_header_logo(
            self.product_logo_label, self.brand_logo_paths["product"], "product"
        )
        if not loaded_company:
            self.brand_logo_errors.append("نشان گروه تجاری الماس")
        if not loaded_product:
            self.brand_logo_errors.append("نشان رسم کاسبی")
        if self.brand_logo_errors and hasattr(self, "status_label"):
            self.status_label.setText(
                "فایل تصویری این نشان‌ها بارگذاری نشد: {}. پوشهٔ assets/brand/header را بررسی کنید.".format(
                    "، ".join(self.brand_logo_errors)
                )
            )
        return not self.brand_logo_errors

    def _set_header_logo(self, label, path, logo_key):
        """Load a real image from an absolute package path, never a text substitute."""
        resolved = Path(path).resolve()
        label.setAlignment(ALIGN_CENTER)
        label.setStyleSheet("background: transparent; border: 0; padding: 0;")
        if not resolved.is_file():
            label.setPixmap(QPixmap())
            label.setText("نشان موجود نیست")
            label.setToolTip("فایل نشان پیدا نشد: {}".format(str(resolved)))
            self._brand_pixmaps.pop(logo_key, None)
            return False

        pixmap = QPixmap()
        loaded = pixmap.load(str(resolved))
        if not loaded or pixmap.isNull():
            label.setPixmap(QPixmap())
            label.setText("خطا در بارگذاری نشان")
            label.setToolTip("فایل نشان قابل خواندن نیست: {}".format(str(resolved)))
            self._brand_pixmaps.pop(logo_key, None)
            return False

        scaled = pixmap.scaled(
            BRAND_LOGO_SIZE, BRAND_LOGO_SIZE, KEEP_ASPECT_RATIO, SMOOTH_TRANSFORMATION
        )
        # Retain an explicit reference as an additional safeguard for bindings
        # and platform-specific image-plugin behavior.
        self._brand_pixmaps[logo_key] = scaled
        label.setText("")
        label.setPixmap(self._brand_pixmaps[logo_key])
        label.setToolTip(str(resolved))
        return True

    def update_theme(self, theme_name):
        self.theme_name, self.colors = resolve_theme(theme_name)
        self.setStyleSheet(build_stylesheet(self.theme_name) + self._local_stylesheet())
        self._refresh_brand_logos()
        return self.theme_name

    def _load_values(self):
        profile = self.initial_profile
        for key, field in self.fields.items():
            if key in ("taxpayer_type", "business_activity", "address", "notes"):
                continue
            value = str(profile.get(key) or "")
            value = normalize_persian_display(value, convert_digits=key not in ("email", "website"))
            field.setText(value)
        taxpayer_type = str(profile.get("taxpayer_type") or "")
        if taxpayer_type in ("حقیقی", "حقوقی"):
            match_index = next(
                (index for index in range(self.taxpayer_type_combo.count())
                 if str(self.taxpayer_type_combo.itemData(index)) == taxpayer_type), -1
            )
            self.taxpayer_type_combo.setCurrentIndex(match_index)
        else:
            self.taxpayer_type_combo.setCurrentIndex(-1)
        self._taxpayer_type_changed()
        for key in ("business_activity", "address", "notes"):
            field = self.fields[key]
            field.setPlainText(normalize_persian_display(profile.get(key, "")))
            align_input_right(field)

    def _collect(self):
        data = {}
        for key, field in self.fields.items():
            if isinstance(field, QPlainTextEdit):
                value = field.toPlainText().strip()
            elif isinstance(field, QComboBox):
                current_data = field.currentData()
                value = str(current_data if current_data is not None else field.currentText()).strip()
            else:
                value = field.text().strip()
            data[key] = normalize_persian_display(
                value, convert_digits=key not in ("email", "website")
            ).strip()
        return data

    def _taxpayer_type_changed(self, _value=None):
        selected_type = self.taxpayer_type_combo.currentData()
        legal_entity = str(selected_type if selected_type is not None else self.taxpayer_type_combo.currentText()) == "حقوقی"
        self.registration_block.setVisible(legal_entity)
        if not legal_entity and "registration_number" in self.fields:
            self.fields["registration_number"].clear()

        if "legal_name" in self.fields:
            label = self._field_blocks["legal_name"].findChild(QLabel)
            if label is not None:
                caption = (
                    "نام رسمی ثبت‌شده شخص حقوقی *" if legal_entity
                    else "نام و نام خانوادگی مؤدی *"
                )
                register_static_caption(label, caption)
        if "national_or_company_id" in self.fields:
            label = self._field_blocks["national_or_company_id"].findChild(QLabel)
            if label is not None:
                caption = "شناسه ملی شخص حقوقی *" if legal_entity else "کد ملی مؤدی *"
                register_static_caption(label, caption)

    def _choose_logo(self):
        path, _selected_filter = QFileDialog.getOpenFileName(
            self, "انتخاب لوگوی اختصاصی کسب‌وکار", "", "تصویر پی‌ان‌جی (*.png)"
        )
        if not path:
            return
        try:
            candidate = Path(path)
            if candidate.suffix.lower() != ".png" or candidate.stat().st_size > 5 * 1024 * 1024:
                raise ValueError("فقط تصویر PNG با حجم حداکثر ۵ مگابایت قابل انتخاب است.")
            pixmap = QPixmap(str(candidate))
            if pixmap.isNull():
                raise ValueError("تصویر انتخاب‌شده قابل خواندن نیست.")
            self.logo_source = str(candidate)
            self.remove_logo = False
            self.logo_pixmap = pixmap
            self._show_logo_pixmap(pixmap)
        except Exception as exc:
            QMessageBox.warning(self, "خطا در انتخاب تصویر", str(exc))

    def _show_logo_pixmap(self, pixmap):
        self.logo_preview.setText("")
        self.logo_preview.setPixmap(pixmap.scaled(
            112, 90, KEEP_ASPECT_RATIO, SMOOTH_TRANSFORMATION
        ))

    def _show_logo(self, path):
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            self.logo_preview.setText("لوگوی ثبت‌شده موجود است")
            return
        self.logo_pixmap = pixmap
        self._show_logo_pixmap(pixmap)

    def _remove_logo(self):
        self.logo_source = ""
        self.remove_logo = True
        self.logo_pixmap = None
        self.logo_preview.setPixmap(QPixmap())
        self.logo_preview.setText("بدون لوگوی اختصاصی")

    def _submit(self):
        self.save_button.setEnabled(False)
        self.status_label.setText("در حال بررسی و ذخیرهٔ اطلاعات...")
        from .qt_compat import QApplication
        QApplication.processEvents()
        try:
            profile = self.business_profile_service.save_profile(
                self._collect(), self.actor_user_id,
                logo_source=self.logo_source or None,
                remove_logo=self.remove_logo,
            )
        except (BusinessProfileValidationError, ValueError, OSError) as exc:
            self.status_label.setText(str(exc))
            self.save_button.setEnabled(True)
            return
        except Exception:
            self.status_label.setText(
                "ذخیره اطلاعات انجام نشد. لطفاً موارد واردشده را بررسی و دوباره تلاش کنید."
            )
            self.save_button.setEnabled(True)
            return
        self.saved_profile = profile
        self.status_label.setText("اطلاعات کسب‌وکار با موفقیت ذخیره شد.")
        if callable(self.on_saved):
            self.on_saved(profile)
        self.accept()

    def accept(self):
        # Never allow the caller to treat a dismissed, unsaved first-run form as complete.
        if self.saved_profile is None and not self.edit_mode:
            self.status_label.setText("ابتدا اطلاعات کسب‌وکار را ذخیره کنید.")
            return
        super(QtBusinessProfileDialog, self).accept()


__all__ = ["QtBusinessProfileDialog"]
