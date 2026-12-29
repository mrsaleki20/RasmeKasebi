"""Qt migration of the party/counterparty register.

The screen uses the existing PartyService for reads and controlled writes.
It never opens a second database connection or invents business records.
Phone verification and Bale invitations remain on their established workflow
until those dependencies are migrated in a separate, tested stage.
"""

from datetime import datetime

from rasme_shared_core.parties import PARTY_ROLES
from rasme_shared_core.persian_text import to_persian_digits, normalize_persian_display
from rasme_kasebi_persian.core.jalali import format_jalali

from .qt_compat import (
    QWidget, QDialog, QFrame, QLabel, QPushButton, QLineEdit, QComboBox,
    QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem, QMessageBox,
    NO_EDIT_TRIGGERS, SELECT_ROWS, SINGLE_SELECTION, INTERACTIVE, RIGHT_TO_LEFT,
    ALIGN_RIGHT, ALIGN_LEFT, ALIGN_VCENTER, ALIGN_ABSOLUTE, QSizePolicy,
    MESSAGE_YES, MESSAGE_NO, QTimer, execute_dialog,
)
from .qt_rtl import (
    apply_physical_rtl, align_label_right, align_input_right,
    set_physical_button_text, align_table_right,
    mark_horizontal_layout_host_ltr, add_rtl_row,
)
from .language_style import (
    register_static_caption, register_static_combo_items, register_static_table_headers,
)
from .qt_theme import resolve_theme
from .party_editor_dialog import QtPartyEditorDialog
from .otp_policy import resolve_otp_live_network_allowed


ROLE_CODES_BY_TITLE = {title: code for code, title in PARTY_ROLES.items()}
# Tkinter declares its Treeview columns left-to-right as status ... custom_code.
# Qt's table is physically RTL, so this reversed sequence places custom_code at
# the visual right edge and preserves the approved Tkinter report reading order.
TABLE_COLUMNS = (
    ("custom_code", "کد اختصاصی"),
    ("display_name", "نام شخص / شرکت"),
    ("party_type", "نوع شخص"),
    ("roles", "نقش‌ها"),
    ("national_or_company_id", "کد ملی / شناسه ملی"),
    ("contact", "شماره تماس"),
    ("status", "وضعیت"),
)

# These widths mirror PartyManagementFrame.WIDTHS in the Tkinter screen.
TABLE_WIDTHS = {
    # Keep the original Tkinter proportions while omitting its serial/row
    # column. The party_number remains stored in PartyService and document
    # numbering; it is intentionally not displayed as a table column.
    "custom_code": 100,
    "display_name": 250,
    "party_type": 90,
    "roles": 165,
    "national_or_company_id": 145,
    "contact": 150,
    "status": 85,
}


def proportional_column_widths(available_width, base_widths, min_width=58):
    """Scale every column by its Tkinter baseline share and fill the viewport."""
    weights = [max(1, int(value)) for value in (base_widths or ())]
    if not weights:
        return []
    minimum = max(1, int(min_width))
    available = max(0, int(available_width or 0))
    if available < minimum * len(weights):
        return [minimum] * len(weights)

    widths = [None] * len(weights)
    active = list(range(len(weights)))
    remaining = available
    while active:
        weight_total = sum(weights[index] for index in active)
        too_small = [
            index for index in active
            if (remaining * weights[index] / float(weight_total)) < minimum
        ]
        if too_small:
            for index in too_small:
                widths[index] = minimum
                remaining -= minimum
                active.remove(index)
            continue

        quotas = [remaining * weights[index] / float(weight_total) for index in active]
        allocated = [int(value) for value in quotas]
        for index, value in zip(active, allocated):
            widths[index] = value
        remainder = remaining - sum(allocated)
        order = sorted(
            range(len(active)),
            key=lambda offset: (quotas[offset] - allocated[offset], weights[active[offset]]),
            reverse=True,
        )
        for offset in order[:remainder]:
            widths[active[offset]] += 1
        break
    return widths


def compact_party_summary(record):
    """Return only location and mobile-verification state, never table fields."""
    record = dict(record or {})
    location = "، ".join(item for item in (
        normalize_persian_display(record.get("province") or ""),
        normalize_persian_display(record.get("city") or ""),
    ) if item) or "ثبت نشده"
    mobile = str(record.get("mobile") or "").strip()
    if not mobile:
        verification = "شمارهٔ همراه ثبت نشده"
    elif record.get("mobile_verified_at"):
        verification = "شمارهٔ همراه تأیید شده"
    else:
        verification = "شمارهٔ همراه تأیید نشده"
    return "محل: {}    |    {}".format(location, verification)


def party_additional_details(record):
    """Format useful party fields that are not already shown in the table."""
    record = dict(record or {})
    fields = (
        ("economic_code", "کد اقتصادی", True),
        ("registration_number", "شمارهٔ ثبت", True),
        ("email", "رایانامه", False),
        ("postal_code", "کد پستی", True),
        ("address", "نشانی", False),
        ("notes", "یادداشت", False),
    )
    lines = []
    for key, title, numeric in fields:
        value = record.get(key)
        if value is None or not str(value).strip():
            continue
        text = str(value).strip()
        if numeric:
            text = to_persian_digits(text)
        elif key == "email":
            # Keep Latin letters and digits intact so the address remains usable.
            text = normalize_persian_display(text, convert_digits=False)
        else:
            text = normalize_persian_display(text)
        lines.append("{}: {}".format(title, text))
    return "\n".join(lines) if lines else "اطلاعات تکمیلی دیگری برای این پرونده ثبت نشده است."


class QtPartiesRegistryScreen(QWidget):
    """Search, create, edit and manage party records through PartyService."""

    PAGE_LIMIT = 200

    def __init__(self, party_service=None, permissions=None, actor_user_id="system",
                 theme_name=None, preview_mode=True, phone_verification_service=None,
                 otp_gateway_client=None, otp_live_network_allowed=None,
                 license_tokens=None, parent=None):
        super(QtPartiesRegistryScreen, self).__init__(parent)
        self.party_service = party_service
        self.actor_user_id = str(actor_user_id or "system")
        self.permissions = None if permissions is None else set(permissions or ())
        self.preview_mode = bool(preview_mode)
        self.phone_verification_service = phone_verification_service
        self.otp_gateway_client = otp_gateway_client
        self.otp_live_network_allowed = resolve_otp_live_network_allowed(
            preview_mode=self.preview_mode, explicit_setting=otp_live_network_allowed,
        )
        self.license_tokens = list(license_tokens or ())
        self.theme_name, self.colors = resolve_theme(theme_name)
        self._records = []
        self._page_offset = 0
        self._page_has_more = False
        self._column_fit_pending = False
        self._build_ui()
        self._set_connection_state()
        self._update_action_states()
        apply_physical_rtl(self, recursive=True)

    @staticmethod
    def _action_button(text, parent, primary=False, minimum_width=124, height=34):
        """Create a compact, predictable-size Qt5 action button."""
        button = QPushButton(str(text), parent)
        button.setObjectName("rasmePrimaryAction" if primary else "rasmeActionButton")
        button.setLayoutDirection(RIGHT_TO_LEFT)
        button.setMinimumWidth(int(minimum_width))
        button.setFixedHeight(int(height))
        button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        button.setProperty("rasme_centered_action_text", True)
        return button

    def _label(self, text, object_name=None, muted=False, bold=False, translatable=True):
        label = QLabel(str(text or ""))
        if translatable and text:
            register_static_caption(label, str(text))
        label.setWordWrap(True)
        if object_name:
            label.setObjectName(object_name)
        if muted:
            label.setObjectName("rasmeMuted")
        if bold:
            font = label.font()
            font.setBold(True)
            label.setFont(font)
        align_label_right(label)
        return label

    def _section(self, title, subtitle=None):
        frame = QFrame(self)
        frame.setObjectName("rasmeCard")
        frame.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(6)
        layout.addWidget(self._label(title, "rasmeSectionTitle", bold=True))
        if subtitle:
            layout.addWidget(self._label(subtitle, muted=True))
        return frame, layout

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(7)

        header, header_layout = self._section(
            "اشخاص و طرف‌حساب‌ها",
            "فهرست مرکزی اشخاص؛ هر شخص می‌تواند هم‌زمان چند نقش تجاری داشته باشد.",
        )
        self.status_label = self._label("", muted=True, translatable=False)
        header_layout.addWidget(self.status_label)
        outer.addWidget(header)

        filters, filter_layout = self._section("جست‌وجو و پالایش")
        filter_host = QWidget(filters)
        filter_host.setLayoutDirection(RIGHT_TO_LEFT)
        filter_stack = QVBoxLayout(filter_host)
        filter_stack.setContentsMargins(0, 0, 0, 0)
        filter_stack.setSpacing(6)

        search_row_host = QWidget(filter_host)
        mark_horizontal_layout_host_ltr(search_row_host)
        search_row = QHBoxLayout(search_row_host)
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(6)

        self.search_input = QLineEdit(search_row_host)
        self.search_input.setObjectName("rasmePartySearch")
        self.search_input.setPlaceholderText("نام، کد اختصاصی، شناسه یا شماره تماس")
        self.search_input.setMinimumSize(250, 34)
        self.search_input.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        align_input_right(self.search_input)

        self.role_combo = QComboBox(search_row_host)
        self.role_combo.setObjectName("rasmePartyRoleFilter")
        self.role_combo.addItem("همه نقش‌ها", "")
        for code, title in PARTY_ROLES.items():
            self.role_combo.addItem(title, code)
        register_static_combo_items(self.role_combo)
        self.role_combo.setMinimumSize(170, 34)
        self.role_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        align_input_right(self.role_combo)

        add_rtl_row(search_row, [self.search_input, self.role_combo])
        search_row.setStretchFactor(self.search_input, 3)
        search_row.setStretchFactor(self.role_combo, 1)
        filter_stack.addWidget(search_row_host)

        filter_options_host = QWidget(filter_host)
        mark_horizontal_layout_host_ltr(filter_options_host)
        filter_options = QHBoxLayout(filter_options_host)
        filter_options.setContentsMargins(0, 0, 0, 0)
        filter_options.setSpacing(6)

        self.type_combo = QComboBox(filter_options_host)
        self.type_combo.setObjectName("rasmePartyTypeFilter")
        self.type_combo.addItem("همه انواع", "")
        self.type_combo.addItem("حقیقی", "حقیقی")
        self.type_combo.addItem("حقوقی", "حقوقی")
        register_static_combo_items(self.type_combo)
        self.type_combo.setMinimumSize(110, 34)
        self.type_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        align_input_right(self.type_combo)

        self.status_combo = QComboBox(filter_options_host)
        self.status_combo.setObjectName("rasmePartyStatusFilter")
        self.status_combo.addItem("فعال", "فعال")
        self.status_combo.addItem("غیرفعال", "غیرفعال")
        self.status_combo.addItem("همه", "همه")
        register_static_combo_items(self.status_combo)
        self.status_combo.setMinimumSize(110, 34)
        self.status_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        align_input_right(self.status_combo)

        self.search_button = self._action_button(
            "جست‌وجو", filter_options_host, primary=True, minimum_width=98, height=34
        )
        self.search_button.clicked.connect(self.refresh)

        self.clear_button = self._action_button(
            "پاک کردن", filter_options_host, minimum_width=98, height=34
        )
        self.clear_button.clicked.connect(self.clear_filters)

        add_rtl_row(filter_options, [
            self.type_combo, self.status_combo, self.search_button, self.clear_button,
        ])
        for widget in (self.type_combo, self.status_combo, self.search_button, self.clear_button):
            filter_options.setStretchFactor(widget, 1)
        filter_stack.addWidget(filter_options_host)
        filter_layout.addWidget(filter_host)
        self.search_input.returnPressed.connect(self.refresh)
        outer.addWidget(filters)

        actions, action_layout = self._section("عملیات پرونده")
        actions_host = QWidget(actions)
        mark_horizontal_layout_host_ltr(actions_host)
        actions_row = QHBoxLayout(actions_host)
        actions_row.setContentsMargins(0, 0, 0, 0)
        actions_row.setSpacing(7)

        self.add_button = self._action_button(
            "افزودن شخص جدید", actions_host, primary=True, minimum_width=138, height=35
        )
        self.add_button.clicked.connect(self.add_new)
        self.edit_button = self._action_button(
            "ویرایش پرونده", actions_host, minimum_width=128, height=35
        )
        self.edit_button.clicked.connect(self.edit_selected)
        self.toggle_status_button = self._action_button(
            "غیرفعال‌سازی", actions_host, minimum_width=128, height=35
        )
        self.toggle_status_button.clicked.connect(self.toggle_selected_status)
        self.audit_button = self._action_button(
            "سوابق تغییرات", actions_host, minimum_width=128, height=35
        )
        self.audit_button.clicked.connect(self.show_audit)
        add_rtl_row(actions_row, [
            self.add_button, self.edit_button,
            self.toggle_status_button, self.audit_button,
        ])
        actions_row.addStretch(1)
        action_layout.addWidget(actions_host)
        outer.addWidget(actions)

        table_frame, table_layout = self._section("فهرست اشخاص")
        self.count_label = self._label("", muted=True, translatable=False)
        table_layout.addWidget(self.count_label)
        self.table = QTableWidget(0, len(TABLE_COLUMNS), table_frame)
        self.table.setObjectName("rasmePartiesTable")
        table_headers = [title for _key, title in TABLE_COLUMNS]
        self.table.setHorizontalHeaderLabels(table_headers)
        register_static_table_headers(self.table, table_headers)
        self.table.setEditTriggers(NO_EDIT_TRIGGERS)
        self.table.setSelectionBehavior(SELECT_ROWS)
        self.table.setSelectionMode(SINGLE_SELECTION)
        # Match the Tkinter table: alternating paper/surface row fills, thin
        # horizontal and vertical rules, the same proportional column widths,
        # and a pale accent header with clearly separated columns.
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(26)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(INTERACTIVE)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(58)
        for column_index, (key, _title) in enumerate(TABLE_COLUMNS):
            self.table.setColumnWidth(column_index, TABLE_WIDTHS.get(key, 110))
        # Keep enough vertical room for several visible records; the table
        # receives the remaining page height through the outer stretch.
        self.table.setMinimumHeight(300)
        align_table_right(self.table)
        self.table.currentCellChanged.connect(self._selection_changed)
        table_layout.addWidget(self.table, 1)

        paging_host = QWidget(table_frame)
        mark_horizontal_layout_host_ltr(paging_host)
        paging_row = QHBoxLayout(paging_host)
        paging_row.setContentsMargins(0, 4, 0, 0)
        paging_row.setSpacing(6)
        self.next_page_button = self._action_button(
            "صفحهٔ بعد", paging_host, minimum_width=102, height=32
        )
        self.next_page_button.clicked.connect(self._next_page)
        self.page_status_label = self._label("صفحهٔ ۱", muted=True, translatable=False)
        self.previous_page_button = self._action_button(
            "صفحهٔ قبل", paging_host, minimum_width=102, height=32
        )
        self.previous_page_button.clicked.connect(self._previous_page)
        add_rtl_row(paging_row, [
            self.next_page_button, self.page_status_label,
            self.previous_page_button,
        ])
        paging_row.addStretch(1)
        table_layout.addWidget(paging_host)
        outer.addWidget(table_frame, 1)

        details, details_layout = self._section("خلاصهٔ پروندهٔ انتخاب‌شده")
        details_host = QWidget(details)
        mark_horizontal_layout_host_ltr(details_host)
        details_row = QHBoxLayout(details_host)
        details_row.setContentsMargins(0, 0, 0, 0)
        details_row.setSpacing(8)
        self.details_label = self._label(
            "برای مشاهدهٔ خلاصه، یک شخص را از فهرست انتخاب کنید.", muted=True, translatable=False
        )
        self.details_label.setObjectName("rasmePartyDetails")
        self.details_toggle_button = self._action_button(
            "نمایش جزئیات بیشتر", details_host, minimum_width=142, height=29
        )
        self.details_toggle_button.setCheckable(True)
        self.details_toggle_button.clicked.connect(self._toggle_party_details)
        add_rtl_row(details_row, [self.details_label, self.details_toggle_button])
        details_row.setStretchFactor(self.details_label, 1)
        details_layout.addWidget(details_host)
        self.details_extra_label = self._label("", muted=True, translatable=False)
        self.details_extra_label.setObjectName("rasmePartyExtraDetails")
        self.details_extra_label.setWordWrap(True)
        self.details_extra_label.setVisible(False)
        details_layout.addWidget(self.details_extra_label)
        self.details_toggle_button.setEnabled(False)
        outer.addWidget(details)
        apply_physical_rtl(self, recursive=True)
        self._schedule_column_fit()

    def resizeEvent(self, event):
        super(QtPartiesRegistryScreen, self).resizeEvent(event)
        self._schedule_column_fit()

    def _schedule_column_fit(self):
        """Queue one column recalculation after Qt finishes the layout pass."""
        if self._column_fit_pending or not hasattr(self, "table"):
            return
        self._column_fit_pending = True
        QTimer.singleShot(0, self._fit_columns_to_viewport)

    def _fit_columns_to_viewport(self):
        """Fill the table width by scaling every column with its Tk baseline ratio."""
        self._column_fit_pending = False
        if not hasattr(self, "table"):
            return
        available = int(self.table.viewport().width())
        if available <= 0:
            return
        base_widths = [TABLE_WIDTHS.get(key, 110) for key, _title in TABLE_COLUMNS]
        widths = proportional_column_widths(available, base_widths, min_width=58)
        for column_index, width in enumerate(widths):
            self.table.setColumnWidth(column_index, int(width))

    def _set_connection_state(self):
        allowed = self.permissions is None or "parties.view" in self.permissions
        connected = self.party_service is not None
        self._access_allowed = bool(allowed)
        self._connected = bool(connected)
        self._set_controls_enabled(allowed and connected)
        self.previous_page_button.setEnabled(False)
        self.next_page_button.setEnabled(False)
        if not allowed:
            self.status_label.setText("دسترسی مشاهدهٔ اشخاص برای این حساب فعال نیست.")
            self.count_label.setText("اطلاعاتی نمایش داده نمی‌شود.")
            self._records = []
            self.table.setRowCount(0)
        elif not connected:
            if self.preview_mode:
                self.status_label.setText(
                    "این پیش‌نمایش به دفتر اشخاص متصل نیست؛ هیچ اطلاعات آزمایشی یا ساختگی نمایش داده نمی‌شود."
                )
            else:
                self.status_label.setText("سرویس دفتر اشخاص به صفحهٔ Qt متصل نشده است.")
            self.count_label.setText("پس از اتصال سرویس، فهرست واقعی اینجا نمایش داده می‌شود.")
        else:
            if self.preview_mode:
                self.status_label.setText(
                    "این پیش‌نمایش از دفتر اشخاص موقت استفاده می‌کند؛ اطلاعاتی که اینجا ثبت کنید با بستن پیش‌نمایش پاک می‌شود."
                )
            else:
                self.status_label.setText("جست‌وجو مستقیماً از دفتر اشخاص نرم‌افزار انجام می‌شود.")
            self.refresh()
        self._update_action_states()

    def _has_permission(self, code):
        return self.permissions is None or code in self.permissions

    def _set_controls_enabled(self, enabled):
        for widget in (
            self.search_input, self.role_combo, self.type_combo, self.status_combo,
            self.search_button, self.clear_button, self.table,
            self.next_page_button, self.previous_page_button,
        ):
            widget.setEnabled(bool(enabled))

    def clear_filters(self):
        self.search_input.clear()
        self.role_combo.setCurrentIndex(0)
        self.type_combo.setCurrentIndex(0)
        self.status_combo.setCurrentIndex(0)
        self.refresh()

    def _previous_page(self):
        if self._page_offset <= 0:
            return []
        self._page_offset = max(0, self._page_offset - self.PAGE_LIMIT)
        return self.refresh(reset_page=False)

    def _next_page(self):
        if not self._page_has_more:
            return []
        self._page_offset += self.PAGE_LIMIT
        return self.refresh(reset_page=False)

    def refresh(self, reset_page=True):
        if not getattr(self, "_access_allowed", False):
            return []
        if self.party_service is None:
            self._records = []
            self.table.setRowCount(0)
            self._clear_party_details("سرویس دفتر اشخاص متصل نیست.")
            self._update_action_states()
            return []
        if reset_page:
            self._page_offset = 0
        role = str(self.role_combo.currentData() or "")
        party_type = str(self.type_combo.currentData() or "")
        status = str(self.status_combo.currentData() or "")
        search = normalize_persian_display(self.search_input.text()).strip()
        try:
            records = self.party_service.list_parties(
                search=search, role=role, party_type=party_type,
                status=status, limit=self.PAGE_LIMIT + 1, offset=self._page_offset,
            )
        except Exception as exc:
            self._records = []
            self._page_has_more = False
            self.table.setRowCount(0)
            self.status_label.setText("خواندن دفتر اشخاص انجام نشد؛ دوباره تلاش کنید یا به پشتیبانی اطلاع دهید.")
            self.count_label.setText("فهرست بارگذاری نشد.")
            page_number = (self._page_offset // self.PAGE_LIMIT) + 1
            self.page_status_label.setText("صفحهٔ {}".format(to_persian_digits(str(page_number))))
            self.previous_page_button.setEnabled(self._page_offset > 0)
            self.next_page_button.setEnabled(False)
            self._clear_party_details("پس از رفع خطا، دوباره جست‌وجو کنید.")
            self._update_action_states()
            return []

        rows = list(records or [])
        self._page_has_more = len(rows) > self.PAGE_LIMIT
        rows = rows[:self.PAGE_LIMIT]
        self._records = [dict(record or {}) for record in rows]
        self.table.setRowCount(len(self._records))
        for row_index, record in enumerate(self._records):
            values = self._row_values(record)
            for column_index, (key, _title) in enumerate(TABLE_COLUMNS):
                item = QTableWidgetItem(values.get(key, "—") or "—")
                alignment = ALIGN_LEFT if key in ("custom_code", "national_or_company_id", "contact") else ALIGN_RIGHT
                item.setTextAlignment(alignment | ALIGN_VCENTER | ALIGN_ABSOLUTE)
                self.table.setItem(row_index, column_index, item)
        count_text = to_persian_digits(str(len(self._records)))
        suffix = "؛ موارد بیشتری در صفحهٔ بعد هست" if self._page_has_more else ""
        self.count_label.setText("{} پرونده در این صفحه نمایش داده شد{}".format(count_text, suffix))
        page_number = (self._page_offset // self.PAGE_LIMIT) + 1
        self.page_status_label.setText("صفحهٔ {}".format(to_persian_digits(str(page_number))))
        self.previous_page_button.setEnabled(self._page_offset > 0)
        self.next_page_button.setEnabled(self._page_has_more)
        self._schedule_column_fit()
        if self._records:
            self.table.selectRow(0)
            self._selection_changed(0, 0, -1, -1)
        else:
            self._clear_party_details("با فیلترهای انتخاب‌شده شخصی پیدا نشد.")
            self._update_action_states()
        return list(self._records)

    @staticmethod
    def _row_values(record):
        roles = record.get("role_titles")
        if not roles:
            roles = [PARTY_ROLES.get(code, code) for code in (record.get("roles") or ())]
        contact = record.get("mobile") or record.get("phone_primary") or record.get("phone_secondary") or ""
        return {
            "custom_code": to_persian_digits(str(record.get("custom_code") or "—")),
            "party_number": to_persian_digits(str(record.get("party_number") or "—")),
            "display_name": normalize_persian_display(record.get("display_name") or "—"),
            "party_type": normalize_persian_display(record.get("party_type") or "—"),
            "roles": "، ".join(normalize_persian_display(item) for item in roles) or "—",
            "national_or_company_id": to_persian_digits(str(record.get("national_or_company_id") or "—")),
            "contact": to_persian_digits(str(contact or "—")),
            "status": "فعال" if bool(record.get("is_active", True)) else "غیرفعال",
        }

    def _clear_party_details(self, message):
        self.details_label.setText(str(message or ""))
        self.details_extra_label.clear()
        self.details_extra_label.setVisible(False)
        self.details_toggle_button.setChecked(False)
        self.details_toggle_button.setText("نمایش جزئیات بیشتر")
        self.details_toggle_button.setEnabled(False)

    def _toggle_party_details(self, checked):
        expanded = bool(checked)
        self.details_extra_label.setVisible(expanded)
        self.details_toggle_button.setText(
            "بستن جزئیات" if expanded else "نمایش جزئیات بیشتر"
        )

    def _selection_changed(self, current_row, _current_column, _previous_row, _previous_column):
        if current_row < 0 or current_row >= len(self._records):
            self._clear_party_details("یک شخص را از فهرست انتخاب کنید.")
            self._update_action_states()
            return
        record = self._records[current_row]
        self.details_label.setText(compact_party_summary(record))
        self.details_extra_label.setText(party_additional_details(record))
        self.details_extra_label.setVisible(False)
        self.details_toggle_button.setChecked(False)
        self.details_toggle_button.setText("نمایش جزئیات بیشتر")
        self.details_toggle_button.setEnabled(True)
        self._update_action_states()

    def _selected_record(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self._records):
            return None
        return self._records[row]

    def _update_action_states(self):
        connected = bool(getattr(self, "_connected", False))
        view_allowed = bool(getattr(self, "_access_allowed", False))
        selected = self._selected_record() if hasattr(self, "table") else None
        active = bool((selected or {}).get("is_active", False))
        self.add_button.setEnabled(connected and view_allowed and self._has_permission("parties.create"))
        self.edit_button.setEnabled(
            connected and view_allowed and selected is not None and active
            and self._has_permission("parties.edit")
        )
        self.toggle_status_button.setEnabled(
            connected and view_allowed and selected is not None
            and self._has_permission("parties.disable")
        )
        set_physical_button_text(self.toggle_status_button, "غیرفعال‌سازی" if active else "فعال‌سازی")
        self.audit_button.setEnabled(
            connected and view_allowed and selected is not None
            and callable(getattr(self.party_service, "get_audit", None))
        )

    def add_new(self):
        if not self._has_permission("parties.create"):
            QMessageBox.warning(self, "عدم دسترسی", "مجوز ثبت شخص جدید را ندارید.")
            return
        self._open_editor(party=None)

    def edit_selected(self):
        if not self._has_permission("parties.edit"):
            QMessageBox.warning(self, "عدم دسترسی", "مجوز ویرایش اشخاص را ندارید.")
            return
        party = self._selected_record()
        if not party:
            QMessageBox.information(self, "انتخاب شخص", "ابتدا یک شخص را از فهرست انتخاب کنید.")
            return
        if not bool(party.get("is_active", True)):
            QMessageBox.warning(self, "شخص غیرفعال", "برای ویرایش، ابتدا شخص را فعال کنید.")
            return
        self._open_editor(party=party)

    def _open_editor(self, party=None):
        if self.party_service is None:
            QMessageBox.warning(self, "سرویس اشخاص", "سرویس دفتر اشخاص متصل نیست.")
            return
        dialog = QtPartyEditorDialog(
            party_service=self.party_service,
            actor_user_id=self.actor_user_id,
            party=party,
            theme_name=self.theme_name,
            phone_verification_service=self.phone_verification_service,
            otp_gateway_client=self.otp_gateway_client,
            otp_live_network_allowed=self.otp_live_network_allowed,
            license_tokens=self.license_tokens,
            on_saved=self.refresh,
            parent=self,
        )
        result = execute_dialog(dialog)
        if result:
            saved_id = str((dialog.saved_record or {}).get("id") or "")
            self.refresh()
            if saved_id:
                for index, record in enumerate(self._records):
                    if str(record.get("id") or "") == saved_id:
                        self.table.selectRow(index)
                        self._selection_changed(index, 0, -1, -1)
                        break

    def toggle_selected_status(self):
        if not self._has_permission("parties.disable"):
            QMessageBox.warning(self, "عدم دسترسی", "مجوز تغییر وضعیت اشخاص را ندارید.")
            return
        party = self._selected_record()
        if not party:
            QMessageBox.information(self, "انتخاب شخص", "ابتدا یک شخص را از فهرست انتخاب کنید.")
            return
        wanted_active = not bool(party.get("is_active", True))
        action = "فعال" if wanted_active else "غیرفعال"
        answer = QMessageBox.question(
            self, "تأیید تغییر وضعیت",
            "آیا از {} کردن «{}» مطمئن هستید؟\nسوابق و ارتباطات این شخص حفظ می‌شود.".format(
                action, normalize_persian_display(party.get("display_name") or "")
            ),
            MESSAGE_YES | MESSAGE_NO, MESSAGE_NO,
        )
        if answer != MESSAGE_YES:
            return
        try:
            self.party_service.set_active(
                self.actor_user_id, party["id"], wanted_active
            )
        except Exception as exc:
            QMessageBox.critical(self, "تغییر وضعیت انجام نشد", str(exc))
            return
        self.refresh()

    def show_audit(self):
        party = self._selected_record()
        if not party:
            return
        try:
            rows = list(self.party_service.get_audit(party["id"]) or [])
        except Exception as exc:
            QMessageBox.critical(self, "خواندن سوابق انجام نشد", str(exc))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("سوابق تغییرات شخص")
        dialog.setLayoutDirection(RIGHT_TO_LEFT)
        dialog.resize(900, 480)
        layout = QVBoxLayout(dialog)
        layout.addWidget(self._label(
            "سوابق تغییرات: {}".format(normalize_persian_display(party.get("display_name") or "")),
            "rasmeSectionTitle", bold=True,
        ))
        table = QTableWidget(len(rows), 4, dialog)
        table.setHorizontalHeaderLabels(["تاریخ و ساعت", "کاربر", "عملیات", "فیلدهای تغییرکرده"])
        table.setEditTriggers(NO_EDIT_TRIGGERS)
        table.setSelectionBehavior(SELECT_ROWS)
        table.setSelectionMode(SINGLE_SELECTION)
        table.setAlternatingRowColors(True)
        table.setShowGrid(True)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(30)
        audit_header = table.horizontalHeader()
        audit_header.setSectionResizeMode(INTERACTIVE)
        audit_header.setStretchLastSection(False)
        audit_header.setMinimumSectionSize(90)
        for column_index, width in enumerate((180, 130, 120, 380)):
            table.setColumnWidth(column_index, width)
        align_table_right(table)
        for row_index, record in enumerate(rows):
            stamp = str(record.get("occurred_at") or "")
            try:
                parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone()
                stamp = "{} {}".format(
                    format_jalali(parsed.date(), True),
                    to_persian_digits(parsed.strftime("%H:%M")),
                )
            except Exception:
                stamp = normalize_persian_display(stamp)
            values = (
                stamp,
                normalize_persian_display(record.get("actor_user_id") or "سیستم"),
                normalize_persian_display(record.get("event_type") or "—"),
                "، ".join(normalize_persian_display(value) for value in (record.get("changed_fields") or ())) or "—",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setTextAlignment(ALIGN_RIGHT | ALIGN_VCENTER | ALIGN_ABSOLUTE)
                table.setItem(row_index, column, item)
        layout.addWidget(table, 1)
        close_button = self._action_button("بستن", dialog, minimum_width=108, height=34)
        close_button.clicked.connect(dialog.accept)
        layout.addWidget(close_button)
        apply_physical_rtl(dialog, recursive=True)
        execute_dialog(dialog)

    def update_theme(self, theme_name):
        self.theme_name, self.colors = resolve_theme(theme_name)
        apply_physical_rtl(self, recursive=True)


__all__ = ["QtPartiesRegistryScreen", "TABLE_COLUMNS", "TABLE_WIDTHS", "ROLE_CODES_BY_TITLE", "proportional_column_widths"]
