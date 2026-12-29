"""Qt 5 main shell with a data-driven dashboard and the first migrated information page.

This is the first migrated Qt screen. It consumes the existing typed
DashboardSnapshot contract; all figures, rows and alerts come from the caller's
real data source. No sample business data is created here.
"""

from datetime import date

from rasme_kasebi_persian import __version__
from rasme_kasebi_persian.core.jalali import format_jalali
from rasme_kasebi_persian.ui.dashboard_data import EmptyDashboardDataSource
from rasme_shared_core.persian_text import to_persian_digits, normalize_persian_display

from .qt_compat import (
    QApplication, QMainWindow, QWidget, QFrame, QLabel, QPushButton,
    QVBoxLayout, QHBoxLayout, QGridLayout, QScrollArea, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QSizePolicy,
    QComboBox, QMessageBox, QProgressBar, ALIGN_RIGHT, ALIGN_VCENTER,
    ALIGN_ABSOLUTE, FRAME_STYLED_PANEL, FRAME_NO_FRAME, RIGHT_TO_LEFT,
    POINTING_HAND_CURSOR, HORIZONTAL_RIGHT_TO_LEFT,
    SCROLLBAR_ALWAYS_OFF, NO_EDIT_TRIGGERS, SELECT_ROWS, SINGLE_SELECTION, STRETCH,
    QStackedWidget,
)
from .qt_rtl import (
    configure_application_rtl, apply_physical_rtl, mark_physical_ltr,
    align_label_right, align_label_center, align_input_right, align_button_right, align_table_right, add_rtl_row,
    mark_horizontal_layout_host_ltr,
)
from .qt_theme import THEME_DEFAULT, THEMES, resolve_theme, build_stylesheet
from .language_style import (
    LANGUAGE_STYLES, LANGUAGE_STYLE_FORMAL, LANGUAGE_STYLE_CASUAL,
    LanguageStyleStore, register_static_caption, register_static_window_title,
    register_static_table_headers, apply_qt_language_style,
)
from .about_screen import QtAboutScreen
from .parties_screen import QtPartiesRegistryScreen
from .otp_policy import resolve_otp_live_network_allowed
from .navigation_access import navigation_page_allowed


METRIC_DEFINITIONS = (
    ("today_sales", "فروش امروز", "success"),
    ("consignor_payables", "طلب صاحبان بار", "danger"),
    ("customer_receivables", "مطالبات خریداران", "warning"),
    ("commission_income", "درآمد حق‌العمل ماه جاری", "accent"),
    ("supplier_payables", "بدهی تأمین‌کنندگان", "warning"),
)

TONE_TO_PALETTE = {
    "accent": "accent",
    "success": "success",
    "warning": "warning",
    "danger": "danger",
    "blue": "info",
    "orange": "warning",
    "info": "info",
}

NAVIGATION_GROUPS = (
    ("صفحهٔ اصلی", ()),
    ("اطلاعات پایه", ("مشخصات بنگاه", "اشخاص و طرف‌حساب‌ها", "مدیریت کالاها", "انبارها")),
    ("محموله‌ها", ("ثبت محموله جدید", "فهرست محموله‌ها", "عودت بار")),
    ("خرید", ("فاکتور خرید", "فهرست خریدها")),
    ("فروش", ("فاکتور فروش", "فهرست فروش‌ها", "پیگیری تحویل")),
    ("مالی", ("دریافت وجه", "پرداخت وجه", "دفتر حساب‌ها")),
    ("گزارش‌ها", ("گزارش‌های عملیاتی", "گزارش‌های مالی")),
    ("تنظیمات", ("تنظیمات سیستم", "مدیریت مجوزها", "دربارهٔ نرم‌افزار")),
)


class QtDashboardWindow(QMainWindow):
    """Right-to-left Qt shell with a dashboard backed by DashboardSnapshot.

    Parameters
    ----------
    data_source:
        Existing provider implementing get_dashboard_snapshot().
    snapshot:
        Optional already-built DashboardSnapshot for testing/integration.
    on_navigate:
        Optional callback receiving the legacy page name. During this first
        migration stage, the standalone preview does not attach business pages.
    preview_mode:
        When true, navigation actions explain that the relevant page will be
        migrated in a later stage instead of pretending to perform operations.
    """

    def __init__(self, data_source=None, snapshot=None, user_name="مدیر سیستم",
                 theme_name=THEME_DEFAULT, on_navigate=None, preview_mode=True,
                 party_service=None, permissions=None, actor_user_id="system",
                 phone_verification_service=None, otp_gateway_client=None,
                 otp_live_network_allowed=None, license_tokens=None, language_data_directory=None,
                 module_access_policy=None, license_service=None, business_profile_service=None,
                 current_user_login="", parent=None):
        super(QtDashboardWindow, self).__init__(parent)
        from .language_style import install_qt_messagebox_translation
        install_qt_messagebox_translation()
        self.data_source = data_source or EmptyDashboardDataSource()
        self.snapshot = snapshot if snapshot is not None else self._load_snapshot()
        self.user_name = normalize_persian_display(user_name or "کاربر")
        self.on_navigate = on_navigate
        self.preview_mode = bool(preview_mode)
        self.party_service = party_service
        self.permissions = None if permissions is None else set(permissions or ())
        self.actor_user_id = str(actor_user_id or "system")
        self.language_style_store = LanguageStyleStore(language_data_directory, self.actor_user_id)
        self.language_style = self.language_style_store.load()
        self.phone_verification_service = phone_verification_service
        self.otp_gateway_client = otp_gateway_client
        self.otp_live_network_allowed = resolve_otp_live_network_allowed(
            preview_mode=self.preview_mode, explicit_setting=otp_live_network_allowed,
        )
        self.license_tokens = list(license_tokens or ())
        self.module_access_policy = module_access_policy
        self.license_service = license_service
        self.business_profile_service = business_profile_service
        self.current_user_login = str(current_user_login or "").strip()
        self.session_guard = None
        self.theme_name, self.colors = resolve_theme(theme_name)
        self.nav_buttons = []
        self.nav_button_pages = {}
        self.menu_sections = {}
        self.expanded_group = None
        self.home_navigation_button = None
        self.navigation_viewport = None
        self.metric_cards = {}
        register_static_window_title(self, "رسم کاسبی")
        apply_qt_language_style(self, self.language_style)
        self.setMinimumSize(980, 650)
        self.resize(1360, 820)
        self.setLayoutDirection(RIGHT_TO_LEFT)
        self.setStyleSheet(build_stylesheet(self.theme_name))
        self._build_ui()
        self._configure_status_bar()
        apply_physical_rtl(self, recursive=True)

    def _configure_status_bar(self):
        """Theme status feedback and hide the strip when it has no message."""
        status = self.statusBar()
        status.setObjectName("rasmeStatusBar")
        status.setSizeGripEnabled(False)
        status.messageChanged.connect(self._sync_status_bar_visibility)
        status.hide()
        return status

    def _sync_status_bar_visibility(self, message):
        """Show transient feedback only while readable text is present."""
        status = self.statusBar()
        status.setVisible(bool(str(message or "").strip()))

    def _apply_navigation_viewport_theme(self):
        """Refresh the scroll viewport's explicit color after theme changes."""
        viewport = getattr(self, "navigation_viewport", None)
        if viewport is None:
            return
        viewport.setStyleSheet(
            "background-color: {}; border: 0;".format(self.colors["navigation"])
        )
        viewport.setAutoFillBackground(True)
        viewport.update()

    def attach_session_guard(self, session_guard):
        """Attach the authenticated session monitor after window creation."""
        self.session_guard = session_guard
        enabled = session_guard is not None
        self.session_lock_button.setEnabled(enabled)
        self.session_logout_button.setEnabled(enabled)
        return enabled

    def _request_session_lock(self):
        guard = self.session_guard
        if guard is None:
            self.statusBar().showMessage("کنترل نشست برای این پنجره فعال نیست.", 5000)
            return
        handled = guard.lock_now()
        if handled and not guard.is_terminated and not guard.is_locked:
            self.statusBar().showMessage("قفل صفحه با موفقیت باز شد.", 5000)

    def _request_session_logout(self):
        guard = self.session_guard
        if guard is None:
            self.statusBar().showMessage("خروج امن برای این پنجره فعال نیست.", 5000)
            return
        completed = guard.logout(confirm=True, notify=True)
        if not completed and not guard.is_terminated:
            self.statusBar().showMessage("خروج از حساب لغو شد یا انجام نشد.", 5000)

    def _load_snapshot(self):
        getter = getattr(self.data_source, "get_dashboard_snapshot", None)
        if not callable(getter):
            return None
        try:
            return getter()
        except Exception:
            # A dashboard rendering issue must not block other application flows.
            return None

    def _label(self, text, object_name=None, muted=False, centered=False, bold=False, translatable=True):
        label = QLabel(str(text or ""))
        if translatable and text:
            register_static_caption(label, str(text))
        label.setWordWrap(True)
        if object_name:
            label.setObjectName(object_name)
        if muted:
            label.setObjectName("rasmeMuted")
        if centered:
            align_label_center(label)
        else:
            align_label_right(label)
        if bold:
            font = label.font()
            font.setBold(True)
            label.setFont(font)
        return label

    def _card(self, title=None, subtitle=None):
        frame = QFrame()
        frame.setObjectName("rasmeCard")
        frame.setLayoutDirection(RIGHT_TO_LEFT)
        frame.setFrameShape(FRAME_STYLED_PANEL)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        if title:
            title_label = self._label(title, object_name="rasmeSectionTitle", bold=True)
            layout.addWidget(title_label)
        if subtitle:
            layout.addWidget(self._label(subtitle, muted=True))
        apply_physical_rtl(frame, recursive=True)
        return frame, layout

    def _build_ui(self):
        central = QWidget(self)
        mark_horizontal_layout_host_ltr(central)
        outer = QHBoxLayout(central)
        outer.setDirection(HORIZONTAL_RIGHT_TO_LEFT)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(14)

        self.sidebar = self._build_sidebar()
        self.content_host = self._build_content()
        # The central host is deliberately LTR; the outer QBoxLayout is
        # explicitly RTL, so its first child is physically at the right edge.
        self.sidebar.setLayoutDirection(RIGHT_TO_LEFT)
        self.content_host.setLayoutDirection(RIGHT_TO_LEFT)
        outer.addWidget(self.sidebar, 0)
        outer.addWidget(self.content_host, 1)
        self.setCentralWidget(central)
        apply_physical_rtl(central, recursive=True)

    def _build_sidebar(self):
        """Build a physically right-aligned, exclusive accordion navigation."""
        sidebar = QFrame()
        sidebar.setObjectName("rasmeSidebar")
        sidebar.setFixedWidth(258)
        sidebar.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(12, 14, 12, 14)
        layout.setSpacing(9)

        # A single, solid brand header replaces the pale/blank-looking tiles.
        # Its text colors and background are explicitly defined by the active
        # theme so they remain readable in every color scheme.
        brand_card = QFrame()
        brand_card.setObjectName("rasmeBrandCard")
        brand_card.setLayoutDirection(RIGHT_TO_LEFT)
        brand_card.setMinimumHeight(112)
        brand_layout = QVBoxLayout(brand_card)
        brand_layout.setContentsMargins(13, 12, 13, 12)
        brand_layout.setSpacing(4)
        brand_company = self._label(
            "گروه تجاری الماس", object_name="rasmeBrandCompany", bold=True
        )
        brand_product = self._label(
            "رسم کاسبی", object_name="rasmeBrandTitle", bold=True
        )
        brand_title = self._label(
            "همراه هوشمند تجارت امروز", object_name="rasmeBrandSubtitle"
        )
        brand_layout.addWidget(brand_company)
        brand_layout.addWidget(brand_product)
        brand_layout.addWidget(brand_title)
        layout.addWidget(brand_card)

        separator = QFrame()
        separator.setFixedHeight(1)
        separator.setStyleSheet("background:rgba(255,255,255,0.22);border:0;")
        layout.addWidget(separator)

        menu_scroll = QScrollArea()
        menu_scroll.setObjectName("rasmeNavigationScroll")
        menu_scroll.setWidgetResizable(True)
        menu_scroll.setHorizontalScrollBarPolicy(SCROLLBAR_ALWAYS_OFF)
        menu_scroll.setLayoutDirection(RIGHT_TO_LEFT)
        menu_scroll.setFrameShape(FRAME_NO_FRAME)
        self.navigation_viewport = menu_scroll.viewport()
        self.navigation_viewport.setObjectName("rasmeNavigationViewport")
        self.navigation_viewport.setAutoFillBackground(True)
        self._apply_navigation_viewport_theme()
        menu_host = QWidget()
        menu_host.setObjectName("rasmeNavigationHost")
        menu_host.setLayoutDirection(RIGHT_TO_LEFT)
        menu_layout = QVBoxLayout(menu_host)
        menu_layout.setContentsMargins(0, 3, 0, 3)
        menu_layout.setSpacing(5)

        for group_title, configured_pages in NAVIGATION_GROUPS:
            if group_title == "صفحهٔ اصلی":
                if not self._navigation_page_allowed("داشبورد"):
                    continue
                pages = ()
            else:
                pages = tuple(
                    page for page in configured_pages
                    if self._navigation_page_allowed(page)
                )
                # Do not leave empty headings that reveal unavailable modules.
                if not pages:
                    continue

            section_button = self._build_navigation_section_button(group_title)
            if group_title == "صفحهٔ اصلی":
                # Home is a direct navigation command, not an accordion with
                # a redundant one-item "داشبورد" submenu.
                arrow = section_button.findChild(QLabel, "rasmeNavArrow")
                if arrow is not None:
                    arrow.hide()
                section_button.setToolTip("رفتن مستقیم به صفحهٔ اصلی")
                section_button.setChecked(True)
                section_button.setProperty("home_active", True)
                section_button.clicked.connect(
                    lambda checked=False: self._navigate_from_menu("داشبورد")
                )
                self.home_navigation_button = section_button
                menu_layout.addWidget(section_button)
                continue

            section_button.clicked.connect(
                lambda checked=False, name=group_title: self._toggle_navigation_group(name)
            )
            menu_layout.addWidget(section_button)

            submenu = QWidget()
            submenu.setObjectName("rasmeNavSubmenu")
            submenu.setLayoutDirection(RIGHT_TO_LEFT)
            submenu_layout = QVBoxLayout(submenu)
            submenu_layout.setContentsMargins(7, 1, 0, 5)
            submenu_layout.setSpacing(3)
            for page in pages:
                page_button = QPushButton(page)
                page_button.setObjectName("rasmeNavSubmenuButton")
                page_button.setCursor(POINTING_HAND_CURSOR)
                page_button.setMinimumHeight(34)
                page_button.setLayoutDirection(RIGHT_TO_LEFT)
                page_button.setProperty("active", page == "داشبورد")
                align_button_right(page_button, padding=25)
                page_button.clicked.connect(
                    lambda checked=False, target=page: self._navigate_from_menu(target)
                )
                submenu_layout.addWidget(page_button)
                self.nav_buttons.append(page_button)
                self.nav_button_pages[page_button] = page
            submenu.setVisible(False)
            menu_layout.addWidget(submenu)
            self.menu_sections[group_title] = {
                "button": section_button,
                "submenu": submenu,
                "pages": tuple(pages),
            }

        menu_layout.addStretch(1)
        menu_scroll.setWidget(menu_host)
        layout.addWidget(menu_scroll, 1)

        separator_bottom = QFrame()
        separator_bottom.setObjectName("rasmeSidebarBottomSeparator")
        separator_bottom.setFixedHeight(1)
        # Theme stylesheet owns its color so it changes with the active palette.
        layout.addWidget(separator_bottom)
        version_label = self._label(
            "نسخهٔ {}".format(to_persian_digits(__version__)),
            object_name="rasmeSidebarVersion", translatable=False,
        )
        version_label.setAutoFillBackground(False)
        version_label.setStyleSheet("background-color: transparent; border: 0;")
        layout.addWidget(version_label)

        # The home button is direct; all expandable menu groups start closed.
        apply_physical_rtl(sidebar, recursive=True)
        return sidebar

    def _build_navigation_section_button(self, group_title):
        """Create a section button with a small chevron before its Persian title.

        The chevron is a separate label placed at the physical right edge.
        The title occupies the remaining row and is independently right-aligned,
        so Qt's bidirectional text algorithm cannot move the glyph to the wrong
        side of the menu name.
        """
        button = QPushButton()
        button.setObjectName("rasmeNavSectionButton")
        button.setCursor(POINTING_HAND_CURSOR)
        button.setMinimumHeight(42)
        button.setCheckable(True)
        button.setLayoutDirection(RIGHT_TO_LEFT)
        button.setAccessibleName(str(group_title))
        button.setProperty("rasme_navigation_title", str(group_title))

        content_host = QWidget(button)
        content_host.setObjectName("rasmeNavSectionContentHost")
        mark_horizontal_layout_host_ltr(content_host)
        row = QHBoxLayout(content_host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(7)

        arrow = QLabel("˅", content_host)
        arrow.setObjectName("rasmeNavArrow")
        arrow.setFixedWidth(14)
        arrow.setAlignment(ALIGN_RIGHT | ALIGN_VCENTER | ALIGN_ABSOLUTE)
        arrow.setLayoutDirection(RIGHT_TO_LEFT)

        title_label = self._label(
            group_title, object_name="rasmeNavSectionText", bold=True
        )
        # On an explicitly RTL row, the first item is physically at the right.
        add_rtl_row(row, [arrow, title_label])
        row.setStretchFactor(title_label, 1)

        content_layout = QVBoxLayout(button)
        content_layout.setContentsMargins(10, 0, 10, 0)
        content_layout.setSpacing(0)
        content_layout.addWidget(content_host)
        button.setText("")
        return button

    def _set_navigation_section_state(self, button, group_title, expanded):
        """Update the arrow separately from the label to preserve visual order."""
        arrow = button.findChild(QLabel, "rasmeNavArrow")
        title_label = button.findChild(QLabel, "rasmeNavSectionText")
        if arrow is not None:
            arrow.setText("˄" if expanded else "˅")
            arrow.setAccessibleName("بستن زیرمنو" if expanded else "بازکردن زیرمنو")
            arrow.update()
        if title_label is not None:
            register_static_caption(title_label, str(group_title))
            align_label_right(title_label)
            title_label.update()
        button.setAccessibleName(str(group_title))

    def _refresh_style(self, widget):
        """Re-evaluate dynamic-property selectors after state changes."""
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()

    def _toggle_navigation_group(self, group_title, force_open=False):
        """Keep at most one submenu open; clicking another closes the former."""
        should_open = force_open or self.expanded_group != group_title
        for name, section in self.menu_sections.items():
            expanded = bool(should_open and name == group_title)
            section["submenu"].setVisible(expanded)
            section["button"].setChecked(expanded)
            self._set_navigation_section_state(
                section["button"], name, expanded
            )
            section["button"].setProperty("expanded", expanded)
            self._refresh_style(section["button"])
        self.expanded_group = group_title if should_open else None

    def _navigation_page_allowed(self, page_name):
        """Apply the same RBAC + product-entitlement gates as the Tk host."""
        return navigation_page_allowed(
            page_name,
            permissions=self.permissions,
            module_access_policy=self.module_access_policy,
            preview_mode=self.preview_mode,
        )

    def _navigate_from_menu(self, target_page):
        """Update active navigation; home is a direct, submenu-free command."""
        if not self._navigation_page_allowed(target_page):
            self.statusBar().showMessage(
                "این بخش برای حساب کاربری یا مجوز نصب فعلی فعال نیست.", 5000
            )
            return
        for button, page in self.nav_button_pages.items():
            button.setProperty("active", page == target_page)
            self._refresh_style(button)
        if self.home_navigation_button is not None:
            is_home = target_page == "داشبورد"
            self.home_navigation_button.setChecked(is_home)
            self.home_navigation_button.setProperty("home_active", is_home)
            self._refresh_style(self.home_navigation_button)
        if target_page == "داشبورد":
            for name, section in self.menu_sections.items():
                section["submenu"].setVisible(False)
                section["button"].setChecked(False)
                section["button"].setProperty("expanded", False)
                self._set_navigation_section_state(section["button"], name, False)
                self._refresh_style(section["button"])
            self.expanded_group = None
        self._navigate(target_page)

    def _build_content(self):
        """Create the page host used by migrated Qt screens."""
        host = QWidget()
        host.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.page_stack = QStackedWidget(host)
        self.page_stack.setObjectName("rasmePageStack")
        self.dashboard_page = self._build_dashboard_page()
        self.about_page = QtAboutScreen(
            theme_name=self.theme_name, license_service=self.license_service,
            business_profile_service=self.business_profile_service,
            current_user_name=self.user_name, current_user_login=self.current_user_login,
            parent=self.page_stack,
        )
        self.parties_page = QtPartiesRegistryScreen(
            party_service=self.party_service, permissions=self.permissions,
            actor_user_id=self.actor_user_id, theme_name=self.theme_name,
            preview_mode=self.preview_mode,
            phone_verification_service=self.phone_verification_service,
            otp_gateway_client=self.otp_gateway_client,
            otp_live_network_allowed=self.otp_live_network_allowed,
            license_tokens=self.license_tokens,
            parent=self.page_stack,
        )
        self.page_stack.addWidget(self.dashboard_page)
        self.page_stack.addWidget(self.about_page)
        self.page_stack.addWidget(self.parties_page)
        self.page_stack.setCurrentWidget(self.dashboard_page)
        layout.addWidget(self.page_stack, 1)
        apply_physical_rtl(host, recursive=True)
        return host

    def _build_dashboard_page(self):
        """Keep the existing dashboard intact as the first stacked Qt page."""
        page = QWidget()
        page.setObjectName("rasmeDashboardPage")
        page.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        header = self._build_header()
        layout.addWidget(header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(SCROLLBAR_ALWAYS_OFF)
        scroll.setLayoutDirection(RIGHT_TO_LEFT)
        body = QWidget()
        body.setLayoutDirection(RIGHT_TO_LEFT)
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(2, 2, 8, 8)
        body_layout.setSpacing(12)

        body_layout.addWidget(self._build_quick_actions())
        body_layout.addWidget(self._build_metrics())
        body_layout.addWidget(self._build_alert_activity_row())
        body_layout.addWidget(self._build_sales_stock_row())
        body_layout.addWidget(self._build_recent_consignments())
        body_layout.addStretch(1)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)

        footer = QFrame()
        footer.setObjectName("rasmeCard")
        footer.setLayoutDirection(RIGHT_TO_LEFT)
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(12, 6, 12, 6)
        footer_text = self._label(
            "داشبورد بر پایهٔ اطلاعات ثبت‌شدهٔ نرم‌افزار نمایش داده می‌شود.", muted=True
        )
        today = to_persian_digits(format_jalali(date.today()))
        footer_date = self._label(today, muted=True, translatable=False)
        add_rtl_row(footer_layout, [footer_text, footer_date])
        layout.addWidget(footer)
        apply_physical_rtl(page, recursive=True)
        return page

    def _build_header(self):
        frame, layout = self._card()
        frame.setObjectName("rasmeHeader")
        frame.setMinimumHeight(104)
        layout.setContentsMargins(18, 12, 18, 12)
        layout.setSpacing(0)

        header_row_host = QWidget()
        header_row_host.setObjectName("rasmeHeaderRowHost")
        mark_horizontal_layout_host_ltr(header_row_host)
        header_row = QHBoxLayout(header_row_host)
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(14)

        title_host = QWidget()
        title_host.setObjectName("rasmeHeaderTitleHost")
        title_host.setLayoutDirection(RIGHT_TO_LEFT)
        title_block = QVBoxLayout(title_host)
        title_block.setContentsMargins(0, 0, 0, 0)
        title_block.setSpacing(4)
        title = self._label("داشبورد", object_name="rasmePageTitle", bold=True)
        subtitle = self._label(
            "نمای کلی عملیات و وضعیت کسب‌وکار",
            object_name="rasmeHeaderSubtitle",
        )
        title_block.addWidget(title)
        title_block.addWidget(subtitle)
        title_host.setMinimumWidth(240)

        theme_host = QFrame()
        theme_host.setObjectName("rasmeHeaderControl")
        theme_host.setLayoutDirection(RIGHT_TO_LEFT)
        theme_layout = QVBoxLayout(theme_host)
        theme_layout.setContentsMargins(11, 7, 11, 7)
        theme_layout.setSpacing(4)
        theme_caption = self._label("رنگ‌بندی برنامه", object_name="rasmeHeaderCaption", bold=True)
        theme_combo = QComboBox()
        theme_combo.setObjectName("rasmeThemeCombo")
        theme_combo.addItems(list(THEMES.keys()))
        theme_combo.setCurrentText(self.theme_name)
        theme_combo.setMinimumWidth(164)
        theme_combo.setMinimumHeight(34)
        align_input_right(theme_combo)
        theme_combo.currentTextChanged.connect(self.change_theme)
        theme_layout.addWidget(theme_caption)
        theme_layout.addWidget(theme_combo)

        language_host = QFrame()
        language_host.setObjectName("rasmeHeaderControl")
        language_host.setLayoutDirection(RIGHT_TO_LEFT)
        language_layout = QVBoxLayout(language_host)
        language_layout.setContentsMargins(11, 7, 11, 7)
        language_layout.setSpacing(4)
        language_caption = self._label("زبان نوشته‌ها", object_name="rasmeHeaderCaption", bold=True)
        self.language_combo = QComboBox(language_host)
        self.language_combo.setObjectName("rasmeLanguageStyleCombo")
        self.language_combo.addItem("رسمی و اداری", LANGUAGE_STYLE_FORMAL)
        self.language_combo.addItem("خودمونی و عامیانه", LANGUAGE_STYLE_CASUAL)
        self.language_combo.setCurrentIndex(
            max(0, self.language_combo.findData(self.language_style))
        )
        self.language_combo.setMinimumWidth(178)
        self.language_combo.setMinimumHeight(34)
        align_input_right(self.language_combo)
        self.language_combo.currentIndexChanged.connect(self._language_combo_changed)
        language_layout.addWidget(language_caption)
        language_layout.addWidget(self.language_combo)

        user_frame = QFrame()
        user_frame.setObjectName("rasmeHeaderUser")
        user_frame.setLayoutDirection(RIGHT_TO_LEFT)
        user_layout = QVBoxLayout(user_frame)
        user_layout.setContentsMargins(13, 8, 13, 8)
        user_layout.setSpacing(4)
        user_name = self._label(self.user_name, object_name="rasmeHeaderUserName", bold=True, translatable=False)
        user_hint = self._label("کاربر واردشده", object_name="rasmeHeaderUserHint")
        user_layout.addWidget(user_name)
        user_layout.addWidget(user_hint)

        session_actions_host = QWidget(user_frame)
        session_actions_host.setObjectName("rasmeSessionActionsHost")
        mark_horizontal_layout_host_ltr(session_actions_host)
        session_actions_layout = QHBoxLayout(session_actions_host)
        session_actions_layout.setContentsMargins(0, 3, 0, 0)
        session_actions_layout.setSpacing(5)

        self.session_lock_button = QPushButton("قفل صفحه", session_actions_host)
        register_static_caption(self.session_lock_button, "قفل صفحه")
        self.session_lock_button.setObjectName("rasmeSessionLockButton")
        self.session_lock_button.setMinimumSize(84, 30)
        self.session_lock_button.setMaximumHeight(30)
        self.session_lock_button.setEnabled(False)
        self.session_lock_button.setStyleSheet("text-align: center; padding: 2px 6px;")
        self.session_lock_button.setToolTip("قفل کردن صفحه تا ورود دوبارهٔ رمز عبور")
        self.session_lock_button.clicked.connect(self._request_session_lock)

        self.session_logout_button = QPushButton("خروج از حساب", session_actions_host)
        register_static_caption(self.session_logout_button, "خروج از حساب")
        self.session_logout_button.setObjectName("rasmeSessionLogoutButton")
        self.session_logout_button.setMinimumSize(98, 30)
        self.session_logout_button.setMaximumHeight(30)
        self.session_logout_button.setEnabled(False)
        self.session_logout_button.setStyleSheet("text-align: center; padding: 2px 6px;")
        self.session_logout_button.setToolTip("خروج امن از حساب کاربری")
        self.session_logout_button.clicked.connect(self._request_session_logout)

        add_rtl_row(session_actions_layout, [
            self.session_lock_button, self.session_logout_button,
        ])
        user_layout.addWidget(session_actions_host)
        user_frame.setMinimumWidth(218)

        # The host is LTR to suppress auto-mirroring; its row layout is explicitly RTL.
        add_rtl_row(header_row, [title_host, theme_host, language_host, user_frame])
        header_row.setStretch(0, 1)
        layout.addWidget(header_row_host)
        apply_physical_rtl(frame, recursive=True)
        return frame

    def _build_quick_actions(self):
        """Compact, uniform dashboard shortcuts matching the Tkinter quick bar."""
        frame, layout = self._card("عملیات پرکاربرد")
        row_host = QWidget()
        row_host.setObjectName("rasmeQuickActionsRowHost")
        mark_horizontal_layout_host_ltr(row_host)
        row = QHBoxLayout(row_host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        actions = (
            ("ثبت محموله جدید", "ثبت محموله جدید", 132),
            ("ثبت خرید", "فاکتور خرید", 94),
            ("ثبت فروش", "فاکتور فروش", 94),
            ("دریافت", "دریافت وجه", 82),
            ("پرداخت", "پرداخت وجه", 82),
        )
        buttons = []
        for title, target, width in actions:
            button = QPushButton(title)
            register_static_caption(button, title)
            # All quick-action buttons intentionally share one style/color.
            button.setObjectName("rasmeActionButton")
            button.setMinimumWidth(width)
            button.setFixedHeight(34)
            button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            button.setLayoutDirection(RIGHT_TO_LEFT)
            button.setProperty("rasme_centered_action_text", True)
            button.clicked.connect(lambda checked=False, page=target: self._navigate(page))
            buttons.append(button)
        add_rtl_row(row, buttons)
        row.addStretch(1)
        layout.addWidget(row_host)
        apply_physical_rtl(frame, recursive=True)
        return frame

    def _build_metrics(self):
        frame, layout = self._card("خلاصهٔ مالی و عملیاتی")
        metrics = getattr(self.snapshot, "metrics", {}) if self.snapshot is not None else {}
        grid_host = QWidget()
        mark_horizontal_layout_host_ltr(grid_host)
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        visible = []
        for key, title, tone in METRIC_DEFINITIONS:
            metric = metrics.get(key) if hasattr(metrics, "get") else None
            if metric is not None:
                visible.append((key, title, tone, metric))
        # No figures are invented. The panel clearly says when the real source
        # has not supplied any data or the current user lacks relevant access.
        if not visible:
            empty = self._label(
                "برای این کاربر، اطلاعات مالی یا عملیاتی قابل نمایش ثبت نشده است.",
                muted=True,
            )
            layout.addWidget(empty)
            return frame

        for index, (key, title, tone, metric) in enumerate(visible):
            card = QFrame()
            card.setObjectName("rasmeCard")
            card.setStyleSheet("QFrame#rasmeCard{border-top:3px solid %s;}" % self._tone_color(tone))
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(10, 10, 10, 10)
            card_layout.setSpacing(7)
            card_layout.addWidget(self._label(title, muted=True, bold=True))
            value = str(getattr(metric, "value", "") or "—")
            value_label = self._label(normalize_persian_display(value), object_name="rasmeMetricValue", bold=True, translatable=False)
            value_label.setStyleSheet("color:%s;font-size:17pt;font-weight:700;" % self._tone_color(tone))
            card_layout.addWidget(value_label)
            # QGridLayout is not a QBoxLayout: use an explicit physical column
            # map because this grid host is intentionally LTR.
            grid.addWidget(card, index // 3, 2 - (index % 3))
            self.metric_cards[key] = card
        layout.addWidget(grid_host)
        apply_physical_rtl(frame, recursive=True)
        return frame

    def _build_activity_item(self, item, index):
        """Render one dashboard activity like Tkinter: separated title, fields and time."""
        row_frame = QFrame()
        row_frame.setObjectName("rasmeActivityRow")
        surface = self.colors.get("surface", "#FFFFFF")
        alternate = self.colors.get("surface_alt", surface)
        grid_color = self.colors.get("table_grid", self.colors.get("border", "#D8D8D8"))
        row_background = surface if index % 2 == 0 else alternate
        row_frame.setStyleSheet(
            "QFrame#rasmeActivityRow { background-color: %s; border-bottom: 1px solid %s; } "
            "QLabel { background: transparent; border: 0; }"
            % (row_background, grid_color)
        )
        row_frame.setLayoutDirection(RIGHT_TO_LEFT)

        row_layout = QHBoxLayout(row_frame)
        row_layout.setContentsMargins(5, 3, 5, 3)
        row_layout.setSpacing(7)

        tone = str(getattr(item, "tone", "accent") or "accent")
        tone_key = TONE_TO_PALETTE.get(tone, "primary")
        tone_color = self.colors.get(tone_key, self.colors.get("primary", "#285FA8"))
        tone_bar = QFrame(row_frame)
        tone_bar.setFixedWidth(3)
        tone_bar.setMinimumHeight(30)
        tone_bar.setStyleSheet("background-color: %s; border: 0;" % tone_color)

        content = QWidget(row_frame)
        content.setLayoutDirection(RIGHT_TO_LEFT)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(2)

        title_text = str(
            getattr(item, "display_title", "") or getattr(item, "description", "") or ""
        ).strip()
        title_label = self._label(
            normalize_persian_display(title_text), object_name="rasmeActivityTitle", bold=True, translatable=False
        )
        title_label.setWordWrap(True)
        content_layout.addWidget(title_label)

        fields = tuple(getattr(item, "display_fields", ()) or ())
        if fields:
            meta_host = QWidget(content)
            mark_horizontal_layout_host_ltr(meta_host)
            meta_layout = QHBoxLayout(meta_host)
            meta_layout.setContentsMargins(0, 0, 0, 0)
            meta_layout.setSpacing(10)
            for field in fields[:3]:
                group = QWidget(meta_host)
                mark_horizontal_layout_host_ltr(group)
                group_layout = QHBoxLayout(group)
                group_layout.setContentsMargins(0, 0, 0, 0)
                group_layout.setSpacing(3)
                field_label = QLabel(normalize_persian_display(
                    str(getattr(field, "label", "") or "")
                ), group)
                field_label.setObjectName("rasmeActivityFieldLabel")
                field_label.setStyleSheet("color: %s;" % self.colors.get("muted", "#718078"))
                field_value_text = str(getattr(field, "value", "") or "")
                direction = str(getattr(field, "direction", "rtl") or "rtl").lower()
                field_value = QLabel(
                    field_value_text if direction == "ltr" else normalize_persian_display(field_value_text),
                    group,
                )
                field_value.setObjectName("rasmeActivityFieldValue")
                field_value.setWordWrap(True)
                field_tone = str(getattr(field, "tone", "normal") or "normal")
                if field_tone == "success":
                    field_value.setStyleSheet("color: %s;" % self.colors.get("success", tone_color))
                elif field_tone == "danger":
                    field_value.setStyleSheet("color: %s;" % self.colors.get("danger", tone_color))
                if direction == "ltr":
                    mark_physical_ltr(field_value)
                else:
                    align_label_right(field_value)
                # Label and value stay separate to prevent Persian/Latin bidi mixing.
                add_rtl_row(group_layout, [field_label, field_value])
                meta_layout.addWidget(group)
            meta_layout.addStretch(1)
            content_layout.addWidget(meta_host)
        else:
            # Legacy providers have only a plain description. It is rendered
            # once here; no extra unlabelled details are appended below it.
            title_label.setWordWrap(True)

        time_label = self._label(
            normalize_persian_display(str(getattr(item, "time_text", "") or "")),
            muted=True, translatable=False,
        )
        time_label.setAlignment(ALIGN_RIGHT | ALIGN_VCENTER | ALIGN_ABSOLUTE)
        time_label.setMinimumWidth(76)
        time_label.setMaximumWidth(92)

        add_rtl_row(row_layout, [content, tone_bar, time_label])
        row_layout.setStretchFactor(content, 1)
        apply_physical_rtl(row_frame, recursive=True)
        return row_frame

    def _build_alert_activity_row(self):
        host = QWidget()
        mark_horizontal_layout_host_ltr(host)
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)

        alert_frame, alert_layout = self._card("موارد نیازمند پیگیری")
        alerts = tuple(getattr(self.snapshot, "alerts", ()) or ()) if self.snapshot is not None else ()
        if alerts:
            for item in alerts[:6]:
                line = QFrame()
                line_layout = QVBoxLayout(line)
                line_layout.setContentsMargins(0, 3, 0, 3)
                line_layout.setSpacing(2)
                line_layout.addWidget(self._label(getattr(item, "title", ""), bold=True, translatable=False))
                occurred = str(getattr(item, "occurred_at", "") or "")
                if occurred:
                    line_layout.addWidget(self._label(occurred, muted=True, translatable=False))
                alert_layout.addWidget(line)
        else:
            alert_layout.addWidget(self._label("موردی برای پیگیری ثبت نشده است.", muted=True))

        activity_frame, activity_layout = self._card("آخرین فعالیت‌ها")
        activities = tuple(getattr(self.snapshot, "activities", ()) or ()) if self.snapshot is not None else ()
        if activities:
            for index, item in enumerate(activities[:4]):
                activity_layout.addWidget(self._build_activity_item(item, index))
        else:
            activity_layout.addWidget(self._label("هنوز فعالیتی برای نمایش وجود ندارد.", muted=True))
        add_rtl_row(row, [alert_frame, activity_frame])
        apply_physical_rtl(host, recursive=True)
        return host

    def _build_sales_stock_row(self):
        host = QWidget()
        mark_horizontal_layout_host_ltr(host)
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)

        sales_frame, sales_layout = self._card("روند فروش هفتگی")
        points = tuple(getattr(self.snapshot, "sales_points", ()) or ()) if self.snapshot is not None else ()
        if points:
            max_value = max([abs(float(getattr(point, "value", 0) or 0)) for point in points] or [1.0]) or 1.0
            for point in points[-7:]:
                value = float(getattr(point, "value", 0) or 0)
                label = self._label("{}  |  {}".format(
                    getattr(point, "label", ""), to_persian_digits(str(int(value))),
                ), muted=True, translatable=False)
                sales_layout.addWidget(label)
                bar = QProgressBar()
                bar.setTextVisible(False)
                bar.setRange(0, 100)
                bar.setValue(int(min(100, abs(value) / max_value * 100)))
                bar.setInvertedAppearance(False)
                sales_layout.addWidget(bar)
        else:
            sales_layout.addWidget(self._label("اطلاعات فروش هفتگی در دسترس نیست.", muted=True))
        stock_frame, stock_layout = self._card("ترکیب موجودی")
        segments = tuple(getattr(self.snapshot, "stock_breakdown", ()) or ()) if self.snapshot is not None else ()
        if segments:
            total = sum(max(0.0, float(getattr(item, "value", 0) or 0)) for item in segments) or 1.0
            for item in segments[:6]:
                amount = max(0.0, float(getattr(item, "value", 0) or 0))
                name = str(getattr(item, "label", "") or "")
                display = str(getattr(item, "display_value", "") or to_persian_digits(str(int(amount))))
                stock_layout.addWidget(self._label("{}  |  {}".format(name, display), muted=True, translatable=False))
                bar = QProgressBar()
                bar.setTextVisible(False)
                bar.setRange(0, 100)
                bar.setValue(int(min(100, amount / total * 100)))
                bar.setInvertedAppearance(False)
                stock_layout.addWidget(bar)
        else:
            stock_layout.addWidget(self._label("اطلاعات موجودی برای نمایش ثبت نشده است.", muted=True))
        add_rtl_row(row, [sales_frame, stock_frame])
        apply_physical_rtl(host, recursive=True)
        return host

    def _build_recent_consignments(self):
        frame, layout = self._card("آخرین محموله‌ها")
        rows = tuple(getattr(self.snapshot, "consignments", ()) or ()) if self.snapshot is not None else ()
        table = QTableWidget(max(0, len(rows)), 6, frame)
        recent_headers = (
            "شماره محموله", "تاریخ", "صاحب بار", "کالا", "وزن خالص", "وضعیت",
        )
        table.setHorizontalHeaderLabels(recent_headers)
        register_static_table_headers(table, recent_headers)
        table.setEditTriggers(NO_EDIT_TRIGGERS)
        table.setSelectionBehavior(SELECT_ROWS)
        table.setSelectionMode(SINGLE_SELECTION)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(STRETCH)
        table.setMinimumHeight(120)
        align_table_right(table)
        for row_index, record in enumerate(rows):
            values = (
                getattr(record, "number", ""), getattr(record, "date", ""),
                getattr(record, "owner", ""), getattr(record, "product", ""),
                getattr(record, "net_weight", ""), getattr(record, "status", ""),
            )
            for column_index, value in enumerate(values):
                item = QTableWidgetItem(str(value or "—"))
                item.setTextAlignment(ALIGN_RIGHT | ALIGN_VCENTER | ALIGN_ABSOLUTE)
                table.setItem(row_index, column_index, item)
        if not rows:
            layout.addWidget(self._label("محموله‌ای برای نمایش ثبت نشده است.", muted=True))
        else:
            layout.addWidget(table)
        apply_physical_rtl(frame, recursive=True)
        return frame

    def _tone_color(self, tone):
        key = TONE_TO_PALETTE.get(tone, "primary")
        return self.colors.get(key, self.colors["primary"])

    def _navigate(self, target_page):
        if not self._navigation_page_allowed(target_page):
            self.statusBar().showMessage(
                "این بخش برای حساب کاربری یا مجوز نصب فعلی فعال نیست.", 5000
            )
            return
        if self.home_navigation_button is not None:
            is_home = target_page in ("داشبورد", "صفحهٔ اصلی")
            self.home_navigation_button.setChecked(is_home)
            self.home_navigation_button.setProperty("home_active", is_home)
            self._refresh_style(self.home_navigation_button)
        if callable(self.on_navigate):
            self.on_navigate(target_page)
            return
        if target_page == "دربارهٔ نرم‌افزار":
            self.page_stack.setCurrentWidget(self.about_page)
            register_static_window_title(self, "رسم کاسبی — دربارهٔ نرم‌افزار")
            return
        if target_page == "اشخاص و طرف‌حساب‌ها":
            self.page_stack.setCurrentWidget(self.parties_page)
            register_static_window_title(self, "رسم کاسبی — اشخاص و طرف‌حساب‌ها")
            return
        if target_page == "داشبورد":
            self.page_stack.setCurrentWidget(self.dashboard_page)
            register_static_window_title(self, "رسم کاسبی")
            return
        if self.preview_mode:
            QMessageBox.information(
                self, "پیش‌نمایش رابط Qt",
                __import__("rasme_kasebi_persian.ui.language_style", fromlist=["translate_caption"]).translate_caption(
                    "صفحهٔ «{}» هنوز به Qt منتقل نشده است.\n\n"
                    "اتصال عملیات این بخش در مرحلهٔ انتقال همان صفحه انجام می‌شود.\n"
                    "تا آن زمان نسخهٔ اصلی Tkinter برای عملیات روزانه حفظ شده است."
                ).format(target_page),
            )
        else:
            self.statusBar().showMessage("صفحهٔ {} هنوز به میزبان Qt متصل نشده است.".format(target_page), 5000)

    def _language_combo_changed(self, index):
        style = self.language_combo.itemData(index)
        if style:
            self.change_language_style(style)

    def change_language_style(self, style):
        """Persist and apply the shared display language without altering models."""
        style = str(style or LANGUAGE_STYLE_FORMAL)
        try:
            self.language_style_store.save(style)
        except Exception as exc:
            from .qt_compat import QMessageBox
            QMessageBox.warning(
                self, "ذخیرهٔ زبان انجام نشد",
                "تنظیم زبان ذخیره نشد؛ مسیر داده‌های برنامه را بررسی کنید.\n{}".format(exc),
            )
            return self.language_style
        from .qt_compat import QApplication
        application = QApplication.instance()
        if application is not None:
            for top_level in application.topLevelWidgets():
                apply_qt_language_style(top_level, style)
        self.language_style = apply_qt_language_style(self, style)
        if hasattr(self, "language_combo"):
            target_index = self.language_combo.findData(self.language_style)
            self.language_combo.blockSignals(True)
            self.language_combo.setCurrentIndex(max(0, target_index))
            self.language_combo.blockSignals(False)
        return self.language_style

    def change_theme(self, theme_name):
        """Change the preview theme and refresh navigation/status surfaces."""
        self.theme_name, self.colors = resolve_theme(theme_name)
        self.setStyleSheet(build_stylesheet(self.theme_name))
        # The viewport has a direct stylesheet for Qt's native scroll-area
        # painting; refresh it explicitly so it does not retain the old theme.
        self._apply_navigation_viewport_theme()
        for section in self.menu_sections.values():
            button = section.get("button")
            if button is not None:
                self._refresh_style(button)
            submenu = section.get("submenu")
            if submenu is not None:
                submenu.update()
        for button in self.nav_buttons:
            self._refresh_style(button)
        status = self.statusBar()
        self._refresh_style(status)
        self._sync_status_bar_visibility(status.currentMessage())
        if hasattr(self, "about_page"):
            self.about_page.update_theme(self.theme_name)
        if hasattr(self, "parties_page"):
            self.parties_page.update_theme(self.theme_name)
        apply_physical_rtl(self, recursive=True)
        self.update()


def title_block_widget(layout):
    """Wrap an already-populated layout in a QWidget for horizontal composition."""
    widget = QWidget()
    widget.setLayout(layout)
    widget.setLayoutDirection(RIGHT_TO_LEFT)
    return widget


__all__ = ["QtDashboardWindow", "METRIC_DEFINITIONS", "NAVIGATION_GROUPS"]
