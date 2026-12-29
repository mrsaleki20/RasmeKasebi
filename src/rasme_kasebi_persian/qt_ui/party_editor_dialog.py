"""Qt create/edit dialog for the shared PartyService contract.

The form reuses the established party service and central Almas OTP workflow.
Optional Bale invitation and identity-inquiry actions remain independently
license-gated and are not replaced by a different OTP provider.
"""

import threading

from rasme_shared_core.parties import PARTY_ROLES, PARTY_TYPES, PartyValidationError
from rasme_shared_core.persian_text import normalize_persian_display, to_persian_digits, to_standard_digits
from rasme_shared_core.messaging import normalize_phone
from rasme_shared_core.safir_otp_gateway import SafirOtpGatewayClient

from .qt_compat import (
    QDialog, QWidget, QFrame, QLabel, QPushButton, QCheckBox, QLineEdit,
    QComboBox, QTextEdit, QVBoxLayout, QHBoxLayout, QGridLayout, QScrollArea,
    QSizePolicy, QTimer, RIGHT_TO_LEFT, SCROLLBAR_ALWAYS_OFF,
)
from .qt_rtl import (
    apply_physical_rtl, align_label_right, align_input_right,
    mark_physical_ltr, mark_horizontal_layout_host_ltr,
    add_rtl_row,
)
from .qt_theme import resolve_theme
from .language_style import register_static_caption, register_static_combo_items


PERSIAN_DIGIT_FIELDS = {
    "national_or_company_id", "economic_code", "registration_number",
    "phone_primary", "phone_secondary", "mobile", "postal_code",
}


class QtPartyEditorDialog(QDialog):
    """Create or edit one party using the application's existing service."""

    def __init__(self, party_service, actor_user_id, party=None,
                 initial_role=None, theme_name=None, phone_verification_service=None,
                 otp_gateway_client=None, otp_live_network_allowed=False,
                 license_tokens=None, on_saved=None, parent=None):
        super(QtPartyEditorDialog, self).__init__(parent)
        if party_service is None:
            raise ValueError("سرویس دفتر اشخاص متصل نیست.")
        self.party_service = party_service
        self.actor_user_id = str(actor_user_id or "system")
        self.party = dict(party or {}) if party else None
        self.initial_role = initial_role if initial_role in PARTY_ROLES else None
        self.theme_name, self.colors = resolve_theme(theme_name)
        self.fields = {}
        self.text_fields = {}
        self.role_checks = {}
        self.saved_record = None
        self.phone_verification_service = phone_verification_service
        self.otp_gateway_client = otp_gateway_client or SafirOtpGatewayClient()
        self.otp_live_network_allowed = bool(otp_live_network_allowed)
        self.license_tokens = list(license_tokens or ())
        self.on_saved = on_saved
        self._otp_send_busy = False
        self._otp_verify_busy = False
        self._otp_code_sent_for_mobile = ""
        self._otp_mobile_snapshot = normalize_phone((self.party or {}).get("mobile"))
        self._otp_worker = None
        self._otp_worker_result = {}
        self._otp_worker_done = None
        self._otp_poll_timer = QTimer(self)
        self._otp_poll_timer.setInterval(100)
        self._otp_poll_timer.timeout.connect(self._poll_otp_worker)

        self.setWindowTitle("ویرایش مشخصات شخص" if self.party else "ثبت شخص جدید")
        self.setLayoutDirection(RIGHT_TO_LEFT)
        self.setMinimumSize(720, 560)
        self.resize(960, 720)
        self.setStyleSheet(self._dialog_stylesheet())
        self._build_ui()
        apply_physical_rtl(self, recursive=True)

    def _dialog_stylesheet(self):
        c = self.colors
        return """
        QDialog {{ background: {background}; color: {text}; }}
        QFrame#rasmeCard {{ background: {surface}; border: 1px solid {border}; border-radius: 11px; }}
        QLabel#rasmeDialogTitle {{ color: {text}; font-size: 15pt; font-weight: 800; }}
        QLabel#rasmeFieldCaption {{ color: {text}; font-weight: 700; }}
        QLabel#rasmeMuted {{ color: {muted}; }}
        QLineEdit, QComboBox, QTextEdit {{
            background: {surface}; color: {text}; border: 1px solid {border};
            border-radius: 7px; padding: 7px 9px; selection-background-color: {accent};
        }}
        QCheckBox {{ spacing: 7px; padding: 4px; }}
        QFrame#rasmeOtpPanel {{ background: {surface_alt}; border: 1px solid {border}; border-radius: 8px; }}
        QLabel#rasmeOtpStatus {{ color: {muted}; }}
        QPushButton {{ background: {surface}; color: {text}; border: 1px solid {border};
            border-radius: 8px; padding: 5px 9px; }}
        QPushButton#rasmePrimaryAction {{ background: {primary}; color: #FFFFFF; border-color: {primary}; font-weight: 800; }}
        QPushButton#rasmeActionButton[rasme_centered_action_text="true"],
        QPushButton#rasmePrimaryAction[rasme_centered_action_text="true"] {{ text-align: center; padding: 4px 8px; }}
        QPushButton:hover {{ background: {accent_soft}; border-color: {accent}; }}
        """.format(**c)

    def _label(self, text, muted=False, title=False, translatable=True):
        label = QLabel(str(text or ""))
        if translatable and text:
            register_static_caption(label, str(text))
        label.setWordWrap(True)
        if title:
            label.setObjectName("rasmeDialogTitle")
        elif muted:
            label.setObjectName("rasmeMuted")
        else:
            label.setObjectName("rasmeFieldCaption")
        align_label_right(label)
        return label

    def _section(self, title, subtitle=None, parent=None):
        frame = QFrame(parent or self)
        frame.setObjectName("rasmeCard")
        frame.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(15, 13, 15, 13)
        layout.setSpacing(9)
        layout.addWidget(self._label(title))
        if subtitle:
            layout.addWidget(self._label(subtitle, muted=True))
        return frame, layout

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 12)
        outer.setSpacing(10)

        title = "ویرایش مشخصات شخص" if self.party else "ثبت شخص جدید"
        outer.addWidget(self._label(title, title=True))
        outer.addWidget(self._label(
            "فیلدهای ستاره‌دار الزامی‌اند. کد اختصاصی پس از ذخیره به‌صورت خودکار تخصیص داده می‌شود.",
            muted=True,
        ))

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(SCROLLBAR_ALWAYS_OFF)
        body = QWidget(scroll)
        body.setLayoutDirection(RIGHT_TO_LEFT)
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(1, 1, 8, 1)
        body_layout.setSpacing(10)

        self._build_identity_section(body_layout)
        self._build_contact_section(body_layout)
        self._build_address_section(body_layout)
        body_layout.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        actions_host = QWidget(self)
        mark_horizontal_layout_host_ltr(actions_host)
        actions = QHBoxLayout(actions_host)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        self.save_button = QPushButton("ذخیره تغییرات" if self.party else "ذخیره شخص جدید", actions_host)
        register_static_caption(self.save_button, "ذخیره تغییرات" if self.party else "ذخیره شخص جدید")
        self.save_button.setObjectName("rasmePrimaryAction")
        self.save_button.setMinimumWidth(158)
        self.save_button.setFixedHeight(36)
        self.save_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.save_button.setLayoutDirection(RIGHT_TO_LEFT)
        self.save_button.setProperty("rasme_centered_action_text", True)
        self.save_button.clicked.connect(self._save)
        self.cancel_button = QPushButton("بازگشت", actions_host)
        register_static_caption(self.cancel_button, "بازگشت")
        self.cancel_button.setObjectName("rasmeActionButton")
        self.cancel_button.setMinimumWidth(108)
        self.cancel_button.setFixedHeight(36)
        self.cancel_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.cancel_button.setLayoutDirection(RIGHT_TO_LEFT)
        self.cancel_button.setProperty("rasme_centered_action_text", True)
        self.cancel_button.clicked.connect(self.reject)
        add_rtl_row(actions, [self.save_button, self.cancel_button])
        actions.addStretch(1)
        outer.addWidget(actions_host)
        apply_physical_rtl(self, recursive=True)

    def _field_tile(self, parent, label_text, key, required=False, multiline=False, ltr=False):
        tile = QWidget(parent)
        tile.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QVBoxLayout(tile)
        layout.setContentsMargins(2, 2, 2, 3)
        layout.setSpacing(4)
        caption = label_text + (" *" if required else "")
        layout.addWidget(self._label(caption))
        initial = self._initial_value(key)
        if multiline:
            widget = QTextEdit(tile)
            widget.setMinimumHeight(72)
            widget.setPlainText(normalize_persian_display(initial))
            align_input_right(widget)
            self.text_fields[key] = widget
        else:
            widget = QLineEdit(tile)
            widget.setMinimumHeight(34)
            value = initial if ltr else to_persian_digits(str(initial or ""))
            widget.setText(str(value or ""))
            if ltr:
                mark_physical_ltr(widget)
            else:
                align_input_right(widget)
            if key in PERSIAN_DIGIT_FIELDS:
                widget.textChanged.connect(
                    lambda value, target=widget: self._normalize_digits_live(target, value)
                )
            self.fields[key] = widget
        layout.addWidget(widget)
        return tile

    @staticmethod
    def _normalize_digits_live(widget, value):
        converted = to_persian_digits(str(value or ""))
        if converted == value:
            return
        position = widget.cursorPosition()
        widget.blockSignals(True)
        widget.setText(converted)
        widget.setCursorPosition(min(position, len(converted)))
        widget.blockSignals(False)

    def _initial_value(self, key):
        if not self.party:
            return ""
        return self.party.get(key, "") or ""

    def _add_grid_field(self, grid, row, column, label, key, required=False, ltr=False):
        tile = self._field_tile(grid.parentWidget(), label, key, required=required, ltr=ltr)
        grid.addWidget(tile, row, column)
        return tile

    def _build_identity_section(self, parent_layout):
        frame, section_layout = self._section("۱. مشخصات هویتی و نقش طرف‌حساب")
        grid_host = QWidget(frame)
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        self._add_grid_field(grid, 0, 0, "نام و نام خانوادگی / نام شرکت", "display_name", required=True)
        type_tile = QWidget(grid_host)
        type_layout = QVBoxLayout(type_tile)
        type_layout.setContentsMargins(2, 2, 2, 3)
        type_layout.setSpacing(4)
        type_layout.addWidget(self._label("نوع شخص *"))
        self.type_combo = QComboBox(type_tile)
        for party_type in PARTY_TYPES:
            self.type_combo.addItem(party_type, party_type)
        register_static_combo_items(self.type_combo)
        current_type = str((self.party or {}).get("party_type") or "حقیقی")
        self.type_combo.setCurrentText(current_type if current_type in PARTY_TYPES else "حقیقی")
        self.type_combo.setMinimumHeight(34)
        align_input_right(self.type_combo)
        self.type_combo.currentIndexChanged.connect(
            lambda _index: self._party_type_changed(str(self.type_combo.currentData() or ""))
        )
        type_layout.addWidget(self.type_combo)
        grid.addWidget(type_tile, 0, 1)

        self._add_grid_field(grid, 1, 0, "کد ملی / شناسه ملی", "national_or_company_id")
        self._add_grid_field(grid, 1, 1, "کد اقتصادی", "economic_code")
        self.registration_tile = self._field_tile(
            grid_host, "شماره ثبت (ویژه شخص حقوقی)", "registration_number"
        )
        grid.addWidget(self.registration_tile, 2, 0)

        code_tile = QWidget(grid_host)
        code_layout = QVBoxLayout(code_tile)
        code_layout.setContentsMargins(2, 2, 2, 3)
        code_layout.setSpacing(4)
        code_layout.addWidget(self._label("کد اختصاصی"))
        code_value = str((self.party or {}).get("custom_code") or "پس از ذخیره تخصیص داده می‌شود")
        code_layout.addWidget(self._label(to_persian_digits(code_value), muted=True, translatable=False))
        grid.addWidget(code_tile, 2, 1)

        section_layout.addWidget(grid_host)
        role_label = self._label("نقش طرف‌حساب — انتخاب یک یا چند مورد")
        section_layout.addWidget(role_label)
        role_host = QWidget(frame)
        mark_horizontal_layout_host_ltr(role_host)
        role_row = QHBoxLayout(role_host)
        role_row.setContentsMargins(0, 0, 0, 0)
        role_row.setSpacing(12)
        selected = set((self.party or {}).get("roles", ()) or ())
        if self.initial_role:
            selected.add(self.initial_role)
        for code, title in PARTY_ROLES.items():
            check = QCheckBox(title, role_host)
            check.setLayoutDirection(RIGHT_TO_LEFT)
            check.setChecked(code in selected)
            self.role_checks[code] = check
        add_rtl_row(role_row, list(self.role_checks.values()))
        role_row.addStretch(1)
        section_layout.addWidget(role_host)
        parent_layout.addWidget(frame)
        self._party_type_changed(str(self.type_combo.currentData() or ""))

    def _build_contact_section(self, parent_layout):
        frame, section_layout = self._section("۲. اطلاعات تماس")
        grid_host = QWidget(frame)
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self._add_grid_field(grid, 0, 0, "تلفن اصلی", "phone_primary")
        self._add_grid_field(grid, 0, 1, "تلفن دوم", "phone_secondary")
        self._add_grid_field(grid, 1, 0, "تلفن همراه", "mobile")
        self._add_grid_field(grid, 1, 1, "رایانامه", "email", ltr=True)
        self.fields["mobile"].textChanged.connect(self._mobile_changed)
        section_layout.addWidget(grid_host)
        section_layout.addWidget(self._label(
            "هر شمارهٔ همراه فقط برای یک پروندهٔ طرف‌حساب قابل ثبت است؛ "
            "غیرفعال‌کردن پروندهٔ قبلی نیز شماره را آزاد نمی‌کند.",
            muted=True,
        ))
        section_layout.addWidget(self._build_otp_controls(frame))
        parent_layout.addWidget(frame)

    def _build_otp_controls(self, parent):
        """Show the same central Almas OTP controls as the Tkinter party form."""
        host = QFrame(parent)
        host.setObjectName("rasmeOtpPanel")
        host.setLayoutDirection(RIGHT_TO_LEFT)
        layout = QVBoxLayout(host)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        layout.addWidget(self._label("تأیید شمارهٔ همراه با رمز یک‌بارمصرف"))

        actions_host = QWidget(host)
        actions_host.setLayoutDirection(RIGHT_TO_LEFT)
        actions = QHBoxLayout(actions_host)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(7)

        self.otp_entry = QLineEdit(actions_host)
        self.otp_entry.setObjectName("rasmePartyOtpCode")
        self.otp_entry.setPlaceholderText("رمز ۶ رقمی")
        self.otp_entry.setMaxLength(6)
        self.otp_entry.setMinimumSize(130, 34)
        self.otp_entry.setMaximumWidth(190)
        align_input_right(self.otp_entry)
        self.otp_entry.textChanged.connect(self._normalize_otp_digits_live)
        self.otp_entry.textChanged.connect(self._refresh_otp_status)

        self.request_otp_button = QPushButton("دریافت کد تأیید", actions_host)
        self.request_otp_button.setObjectName("rasmeActionButton")
        self.request_otp_button.setMinimumWidth(138)
        self.request_otp_button.setFixedHeight(34)
        self.request_otp_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.request_otp_button.setLayoutDirection(RIGHT_TO_LEFT)
        self.request_otp_button.setProperty("rasme_centered_action_text", True)
        self.request_otp_button.clicked.connect(self._request_phone_otp)

        self.verify_otp_button = QPushButton("تأیید شماره", actions_host)
        self.verify_otp_button.setObjectName("rasmePrimaryAction")
        self.verify_otp_button.setMinimumWidth(126)
        self.verify_otp_button.setFixedHeight(34)
        self.verify_otp_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.verify_otp_button.setLayoutDirection(RIGHT_TO_LEFT)
        self.verify_otp_button.setProperty("rasme_centered_action_text", True)
        self.verify_otp_button.clicked.connect(self._verify_phone_otp)

        add_rtl_row(actions, [self.request_otp_button, self.otp_entry, self.verify_otp_button])
        actions.addStretch(1)
        layout.addWidget(actions_host)
        self.otp_status_label = self._label("برای دریافت کد، دکمهٔ «دریافت کد تأیید» را بزنید. ارسال از مسیر مرکزی گروه تجاری الماس انجام می‌شود.", muted=True, translatable=False)
        self.otp_status_label.setObjectName("rasmeOtpStatus")
        layout.addWidget(self.otp_status_label)
        self._refresh_otp_status()
        return host

    def _normalize_otp_digits_live(self, value):
        """Keep the displayed OTP Persian while verification receives standard digits."""
        converted = to_persian_digits(str(value or ""))
        if converted == value:
            return
        position = self.otp_entry.cursorPosition()
        self.otp_entry.blockSignals(True)
        self.otp_entry.setText(converted)
        self.otp_entry.setCursorPosition(min(position, len(converted)))
        self.otp_entry.blockSignals(False)

    def _current_mobile(self):
        widget = self.fields.get("mobile")
        return normalize_phone(widget.text() if widget is not None else "")

    def _current_mobile_is_verified(self):
        mobile = self._current_mobile()
        saved_mobile = normalize_phone((self.party or {}).get("mobile"))
        return bool((self.party or {}).get("id") and
                    (self.party or {}).get("mobile_verified_at") and
                    mobile and mobile == saved_mobile)

    def _refresh_otp_status(self, *_args):
        if not hasattr(self, "otp_status_label"):
            return
        mobile = self._current_mobile()
        verified = self._current_mobile_is_verified()
        gateway_ready = bool(self.otp_gateway_client and self.otp_gateway_client.is_configured())
        service_ready = self.phone_verification_service is not None
        code = to_standard_digits(self.otp_entry.text() if hasattr(self, "otp_entry") else "")
        same_snapshot = bool(mobile and mobile == self._otp_mobile_snapshot)
        can_request = bool(self.otp_live_network_allowed and service_ready and gateway_ready
                           and mobile and not verified and not self._otp_send_busy and not self._otp_verify_busy)
        can_verify = bool(self.otp_live_network_allowed and service_ready and gateway_ready
                          and mobile and same_snapshot and self._otp_code_sent_for_mobile == mobile
                          and len("".join(ch for ch in code if ch.isdigit())) == 6
                          and not self._otp_send_busy and not self._otp_verify_busy)
        self.request_otp_button.setEnabled(can_request)
        self.verify_otp_button.setEnabled(can_verify)
        self.otp_entry.setEnabled(bool(self.otp_live_network_allowed and service_ready and gateway_ready and mobile))
        self.request_otp_button.setText("در حال ارسال..." if self._otp_send_busy else "دریافت کد تأیید")
        self.verify_otp_button.setText("در حال بررسی..." if self._otp_verify_busy else "تأیید شماره")
        if verified:
            status = "شمارهٔ همراه این پرونده قبلاً تأیید شده است."
        elif not mobile:
            status = "ابتدا شمارهٔ همراه معتبر وارد کنید."
        elif not self.otp_live_network_allowed:
            status = "ارسال واقعی کد در پیش‌نمایش آزمایشی غیرفعال است؛ هیچ پیام واقعی ارسال نمی‌شود."
        elif self.phone_verification_service is None:
            status = "سرویس مرکزی تأیید شماره به این صفحه متصل نشده است."
        elif not gateway_ready:
            status = "درگاه مرکزی کد تأیید آماده نیست؛ تنظیمات اتصال را بررسی کنید."
        elif self._otp_send_busy:
            status = "در حال درخواست رمز از مسیر مرکزی گروه تجاری الماس..."
        elif self._otp_verify_busy:
            status = "در حال بررسی رمز واردشده..."
        elif self._otp_code_sent_for_mobile != mobile or not same_snapshot:
            status = "برای دریافت رمز، «دریافت کد تأیید» را بزنید؛ ارسال به ربات اختصاصی فروشگاه وابسته نیست."
        else:
            status = "رمز ۶ رقمی ارسال شده را وارد کنید. اعتبار رمز ۵ دقیقه است."
        self.otp_status_label.setText(status)

    def _ensure_party_saved_for_otp(self):
        """Persist unsaved edits before issuing a challenge for a party id."""
        mobile = self._current_mobile()
        if not mobile:
            from .qt_compat import QMessageBox
            QMessageBox.warning(self, "شمارهٔ همراه", "ابتدا شمارهٔ همراه معتبر وارد کنید.")
            return False
        return bool(self._save(close_dialog=False, show_notice=False))

    def _start_otp_worker(self, action_name, work, on_done):
        if self._otp_send_busy or self._otp_verify_busy:
            return False
        self._otp_worker_result = {}
        self._otp_worker_done = on_done
        self._otp_send_busy = action_name == "send"
        self._otp_verify_busy = action_name == "verify"

        def run():
            try:
                self._otp_worker_result["value"] = work()
            except Exception as exc:
                self._otp_worker_result["error"] = exc

        self._otp_worker = threading.Thread(target=run, daemon=True, name="RasmeQtPartyOTP")
        self._refresh_otp_status()
        self._otp_worker.start()
        self._otp_poll_timer.start()
        return True

    def _poll_otp_worker(self):
        worker = self._otp_worker
        if worker is not None and worker.is_alive():
            return
        self._otp_poll_timer.stop()
        self._otp_worker = None
        self._otp_send_busy = False
        self._otp_verify_busy = False
        result = dict(self._otp_worker_result or {})
        callback = self._otp_worker_done
        self._otp_worker_done = None
        if callable(callback):
            callback(result.get("value"), result.get("error"))
        self._refresh_otp_status()

    def _request_phone_otp(self):
        if self._otp_send_busy or self._otp_verify_busy:
            return
        if not self.otp_live_network_allowed:
            self.otp_status_label.setText("ارسال واقعی کد در این پیش‌نمایش غیرفعال است؛ هیچ پیام واقعی ارسال نمی‌شود.")
            return
        if self.phone_verification_service is None or self.otp_gateway_client is None or not self.otp_gateway_client.is_configured():
            self.otp_status_label.setText("سرویس امن درخواست رمز آماده نیست؛ تنظیمات اتصال را بررسی کنید.")
            return
        if not self._ensure_party_saved_for_otp():
            return
        mobile = self._current_mobile()
        if self._current_mobile_is_verified():
            self.otp_status_label.setText("شمارهٔ همراه این پرونده قبلاً تأیید شده است.")
            return
        try:
            self.phone_verification_service.set_party_delivery_channel(
                self.party["id"], "safir_gateway", actor=self.actor_user_id,
            )
        except Exception as exc:
            self.otp_status_label.setText("ثبت مسیر تأیید شماره ناموفق بود: {}".format(exc))
            return
        self._otp_mobile_snapshot = mobile

        def work():
            verification = self.phone_verification_service
            if getattr(verification, "direct_safir_sender", False):
                def sender(party_id, normalized_phone, otp_code, challenge_id, actor):
                    return self.otp_gateway_client.request_otp(
                        normalized_phone, request_id=challenge_id,
                        license_tokens=[], code=otp_code,
                    )
            else:
                def sender(party_id, normalized_phone, challenge_id, actor):
                    return self.otp_gateway_client.request_otp(
                        normalized_phone, request_id=challenge_id,
                        license_tokens=self.license_tokens,
                    )
            return verification.send_code(
                self.party["id"], mobile, actor=self.actor_user_id,
                provider="safir_gateway", provider_settings={}, provider_sender=sender,
            )

        def done(value, error):
            if error is not None:
                self._otp_code_sent_for_mobile = ""
                self.otp_status_label.setText("درخواست رمز انجام نشد: {}".format(error))
                return
            self._otp_code_sent_for_mobile = mobile
            self.otp_entry.clear()
            status = dict(value or {}).get("status")
            if status == "queued":
                self.otp_status_label.setText("درخواست رمز در صف امن قرار گرفت؛ پس از دریافت پیام، کد را وارد کنید.")
            else:
                self.otp_status_label.setText("درخواست رمز پذیرفته شد؛ کد ۶ رقمی را وارد کنید. اعتبار رمز ۵ دقیقه است.")
            self.otp_entry.setFocus()

        self._start_otp_worker("send", work, done)

    def _verify_phone_otp(self):
        if self._otp_send_busy or self._otp_verify_busy:
            return
        if not self.otp_live_network_allowed or self.phone_verification_service is None:
            self.otp_status_label.setText("تأیید واقعی شماره در این پیش‌نمایش غیرفعال است.")
            return
        if not self._ensure_party_saved_for_otp():
            return
        mobile = self._current_mobile()
        if not mobile or mobile != self._otp_mobile_snapshot or self._otp_code_sent_for_mobile != mobile:
            self.otp_status_label.setText("ابتدا برای همین شماره، کد تأیید دریافت کنید.")
            return
        code = "".join(ch for ch in to_standard_digits(self.otp_entry.text()) if ch.isdigit())
        if len(code) != 6:
            self.otp_status_label.setText("کد تأیید باید ۶ رقم باشد.")
            return

        def work():
            verification = self.phone_verification_service
            if getattr(verification, "direct_safir_sender", False):
                return verification.verify_code(self.party["id"], mobile, code)

            def verifier(normalized_phone, submitted_code, challenge_id):
                return self.otp_gateway_client.verify_otp(
                    normalized_phone, submitted_code, request_id=challenge_id,
                    license_tokens=self.license_tokens,
                )
            return verification.verify_code(
                self.party["id"], mobile, code, provider_verifier=verifier,
            )

        def done(result, error):
            if error is not None:
                self.otp_status_label.setText("تأیید شماره انجام نشد: {}".format(error))
                return
            try:
                updated = self.party_service.mark_mobile_verified(
                    self.party["id"], result["phone"], result["verified_at"],
                    actor_user_id=self.actor_user_id,
                )
            except Exception as exc:
                self.otp_status_label.setText("ثبت نتیجهٔ تأیید ناموفق بود: {}".format(exc))
                return
            self.party = dict(updated or self.party)
            self.saved_record = dict(self.party)
            if callable(self.on_saved):
                self.on_saved()
            self._otp_code_sent_for_mobile = ""
            self.otp_entry.clear()
            self.otp_status_label.setText("شمارهٔ همراه با موفقیت تأیید شد.")
            self._refresh_otp_status()

        self._start_otp_worker("verify", work, done)

    def _mobile_changed(self, *_args):
        mobile = self._current_mobile()
        if mobile != self._otp_mobile_snapshot:
            self._otp_mobile_snapshot = mobile
            self._otp_code_sent_for_mobile = ""
            if hasattr(self, "otp_entry"):
                self.otp_entry.clear()
        self._refresh_otp_status()

    def _build_address_section(self, parent_layout):
        frame, section_layout = self._section("۳. نشانی و توضیحات")
        grid_host = QWidget(frame)
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self._add_grid_field(grid, 0, 0, "استان", "province")
        self._add_grid_field(grid, 0, 1, "شهر", "city")
        self._add_grid_field(grid, 1, 0, "کد پستی", "postal_code")
        section_layout.addWidget(grid_host)
        section_layout.addWidget(self._field_tile(frame, "نشانی کامل", "address", multiline=True))
        section_layout.addWidget(self._field_tile(frame, "توضیحات", "notes", multiline=True))
        parent_layout.addWidget(frame)

    def _party_type_changed(self, value):
        is_legal = str(value or "") == "حقوقی"
        registration = self.fields.get("registration_number")
        if registration is None:
            return
        if not is_legal:
            registration.clear()
        registration.setEnabled(is_legal)

    def _collect_payload(self):
        payload = {key: widget.text() for key, widget in self.fields.items()}
        payload.update({key: widget.toPlainText() for key, widget in self.text_fields.items()})
        payload["party_type"] = str(self.type_combo.currentData() or "")
        payload["roles"] = [code for code, widget in self.role_checks.items() if widget.isChecked()]
        if "email" in payload:
            payload["email"] = str(payload["email"] or "").strip()
        return payload

    def _save(self, close_dialog=True, show_notice=True):
        try:
            payload = self._collect_payload()
            if self.party:
                current = dict(self.party or {})
                changed = False
                for key, value in payload.items():
                    if key == "roles":
                        left = sorted(str(item) for item in (value or ()))
                        right = sorted(str(item) for item in (current.get(key) or ()))
                    else:
                        left = str(value or "").strip()
                        right = str(current.get(key) or "").strip()
                    if left != right:
                        changed = True
                        break
                self.saved_record = (
                    self.party_service.update_party(self.actor_user_id, self.party["id"], payload)
                    if changed else dict(self.party)
                )
                notice = "اطلاعات شخص با موفقیت ویرایش شد."
            else:
                self.saved_record = self.party_service.create_party(
                    self.actor_user_id, payload
                )
                notice = "شخص جدید با موفقیت ثبت شد."
        except PartyValidationError as exc:
            from .qt_compat import QMessageBox
            QMessageBox.warning(self, "بررسی اطلاعات", str(exc))
            return False
        except Exception as exc:
            from .qt_compat import QMessageBox
            QMessageBox.critical(self, "ذخیره اطلاعات انجام نشد", str(exc))
            return False

        self.party = dict(self.saved_record or {})
        self.setWindowTitle("ویرایش مشخصات شخص")
        if callable(self.on_saved):
            self.on_saved()
        self._refresh_otp_status()
        if close_dialog:
            if show_notice:
                from .qt_compat import QMessageBox
                QMessageBox.information(self, "ثبت اطلاعات", notice)
            self.accept()
        elif show_notice:
            from .qt_compat import QMessageBox
            QMessageBox.information(self, "ثبت اطلاعات", notice)
        return True


__all__ = ["QtPartyEditorDialog", "PERSIAN_DIGIT_FIELDS"]
