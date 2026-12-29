"""Classic RTL party and counterparty registry for Rasme Kasebi."""
import tkinter as tk
import threading
import re
import hashlib
from tkinter import ttk, messagebox, simpledialog
from datetime import datetime

from rasme_kasebi_persian.core.jalali import format_jalali, to_persian_digits
from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_field, build_kodkhoda_header,
    build_kodkhoda_section, configure_kodkhoda_treeview,
    configure_kodkhoda_tree_rows, insert_kodkhoda_row,
    configure_rtl_combobox, theme_colors, bind_mousewheel_scrolling,
    build_rtl_field_caption,
)
from rasme_shared_core.parties import PARTY_ROLES, PARTY_TYPES, PartyValidationError
from rasme_shared_core.messaging import normalize_phone, MessagingError
from rasme_shared_core.phone_verification import PhoneVerificationError
from rasme_shared_core.safir_otp_gateway import SafirOtpGatewayClient
from rasme_shared_core.identity_verification import IdentityVerificationError
from rasme_kasebi_persian.ui.search_trace_ui import attach_entry_trace
from rasme_kasebi_persian.ui.keyboard_focus import keep_keyboard_focus_on_click
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_shared_core.search_trace import trace
from rasme_shared_core.persian_text import (
    bind_persian_input, bind_stable_persian_input, normalize_persian_display,
    rtl_text_run, rtl_isolated_text_run,
)
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_kasebi_persian.feature_flags import BALE_TEST_ACCESS_ENABLED
from rasme_kasebi_persian.build_policy import (
    BUILD_CHANNEL, DEVELOPMENT_UI_PREVIEW_ALL_MODULES, DEVELOPMENT_BALE_LIVE_TEST,
)
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox

ROLE_CODES_BY_TITLE = {title: code for code, title in PARTY_ROLES.items()}
DEFAULT_BALE_BOT_USERNAME = "rasmekasebibot"


def _has_bale_entitlement(module_access_policy):
    """Require the signed Bale grant for Bale communications UI."""
    if BALE_TEST_ACCESS_ENABLED:
        return True
    if module_access_policy is None:
        return False
    try:
        return bool(module_access_policy.allows_purchased_module("bale", "view"))
    except Exception:
        return False


def _has_customer_club_entitlement(module_access_policy):
    """The second customer-facing bot is available only with the club module."""
    if BALE_TEST_ACCESS_ENABLED:
        return True
    if module_access_policy is None:
        return False
    try:
        return bool(module_access_policy.allows_purchased_module("customer_club", "view"))
    except Exception:
        return False


def _read_installed_license_tokens(module_access_policy):
    policy = module_access_policy
    license_service = getattr(policy, "license_service", None) if policy is not None else None
    store = getattr(license_service, "store", None) if license_service is not None else None
    reader = getattr(store, "read_tokens", None) if store is not None else None
    if not callable(reader):
        return []
    try:
        return list(reader() or [])
    except Exception:
        return []


def build_bot_invitation_message(party, messaging_service=None, invitation_code="",
                                 customer_club_bot_username="", customer_club_invitation_code="",
                                 bot_title="ربات اطلاع‌رسانی"):
    """Build the verified-phone invitation; optional club link uses a distinct invite code."""
    username = ""
    if messaging_service is not None:
        try:
            settings = messaging_service.get_settings() or {}
            username = str(settings.get("bot_username") or "").strip().lstrip("@")
        except Exception:
            username = ""
    if not re.fullmatch(r"[A-Za-z0-9_]{3,64}", username or ""):
        username = DEFAULT_BALE_BOT_USERNAME
    name = normalize_persian_display((party or {}).get("display_name") or "مشتری")
    code = str(invitation_code or "").strip()
    club_username = str(customer_club_bot_username or "").strip().lstrip("@")
    club_code = str(customer_club_invitation_code or "").strip()
    if code:
        return SafirOtpGatewayClient.build_invitation_message(
            name, username, code, bot_title=bot_title,
            customer_club_bot_username=club_username,
            customer_club_invitation_code=club_code,
        )
    lines = [
        "سلام {} گرامی، خوش آمدید!".format(name),
        "این ربات راه ارتباطی شما با کسب‌وکار است و برای دریافت اطلاع‌رسانی‌های مجاز دربارهٔ فاکتورها، محموله‌ها و حساب شما استفاده می‌شود.",
        "لینک ربات اطلاع‌رسانی: https://ble.ir/{}".format(username),
        "اگر قبلاً به این ربات متصل شده‌اید، نیازی به اتصال دوباره نیست.",
    ]
    if club_username and club_code:
        lines.extend([
            "",
            "ربات باشگاه مشتریان (اتصال جداگانه): https://ble.ir/{}".format(club_username),
            "کد اتصال ربات باشگاه مشتریان: {}".format(club_code),
        ])
    return "\n\n".join(lines)


def _copy_invitation_to_clipboard(invitation, clipboard_owner):
    if clipboard_owner is None:
        raise RuntimeError("کلیپ‌بورد برای کپی متن دعوت‌نامه در دسترس نیست.")
    try:
        clipboard_owner.clipboard_clear()
        clipboard_owner.clipboard_append(invitation)
        clipboard_owner.update_idletasks()
    except Exception as exc:
        raise RuntimeError("کپی متن دعوت‌نامه در کلیپ‌بورد انجام نشد.") from exc


def _verified_request_id_for_invitation(party, phone, phone_verification_service, gateway_client):
    """Return the verified OTP challenge id, or a local reference in direct-Safir mode.

    Older records can legitimately have ``mobile_verified_at`` but no surviving
    local challenge row. The direct Safir client only needs a non-empty audit
    correlation id; unlike proxy mode, it does not send this id for server-side
    verification. Never synthesize one for the central/proxy gateway.
    """
    party = dict(party or {})
    party_id = str(party.get("id") or "").strip()
    phone = normalize_phone(phone)
    get_challenge_id = getattr(phone_verification_service, "latest_verified_challenge_id", None)
    challenge_id = get_challenge_id(party_id, phone) if callable(get_challenge_id) else ""
    if challenge_id:
        return str(challenge_id).strip()
    if (getattr(gateway_client, "direct_mode", False)
            and party_id and phone and str(party.get("mobile_verified_at") or "").strip()):
        # The party record is only marked verified by the OTP verification flow;
        # hash identifiers so the local correlation reference exposes no phone.
        source = "|".join((party_id, phone, str(party.get("mobile_verified_at") or "")))
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()[:32]
        return "local-verified-" + digest
    return ""


def share_or_copy_bot_invitation(party, messaging_service=None, actor="", clipboard_owner=None,
                                gateway_client=None, license_tokens=None,
                                phone_verification_service=None,
                                customer_club_messaging_service=None,
                                customer_club_bot_settings=None,
                                customer_club_licensed=False):
    """Send the info-bot invite and, when licensed/configured, an independent club-bot invite."""
    party = dict(party or {})
    party_id = str(party.get("id") or "").strip()
    phone = normalize_phone(party.get("mobile"))
    if not party_id or not phone:
        raise MessagingError("برای صدور لینک دعوت امن، ابتدا پرونده و شمارهٔ همراه شخص را ذخیره کنید.")
    if not str(party.get("mobile_verified_at") or "").strip():
        raise MessagingError("ارسال لینک دعوت فقط پس از تأیید شمارهٔ فعلی با رمز مرکزی گروه تجاری الماس مجاز است.")

    club_settings = dict(customer_club_bot_settings or {})
    club_username = str(club_settings.get("bot_username") or "").strip().lstrip("@")
    club_ready = bool(
        customer_club_licensed and club_settings.get("active") and club_settings.get("has_token", True)
        and re.fullmatch(r"[A-Za-z0-9_]{3,64}", club_username or "")
        and customer_club_messaging_service is not None
    )

    # If the notification bot is already securely linked, send a separate club
    # invitation from that chat. It still gets its own database/code and never
    # reuses the notification bot's invitation token.
    if messaging_service is not None:
        try:
            is_bound = getattr(messaging_service, "is_party_phone_linked", None)
            if callable(is_bound) and is_bound(party_id, phone):
                club_invite = None
                if club_ready:
                    club_invite = customer_club_messaging_service.create_party_link_invite(party, actor=actor)
                invitation = build_bot_invitation_message(
                    party, messaging_service,
                    customer_club_bot_username=(club_username if club_invite else ""),
                    customer_club_invitation_code=(club_invite.get("code", "") if club_invite else ""),
                )
                try:
                    result = messaging_service.send_manual_message_to_party(party, invitation, actor=actor)
                except Exception as exc:
                    if club_invite:
                        try:
                            customer_club_messaging_service.update_party_link_invite(
                                club_invite["id"], "prepared", error=str(exc)[:220])
                        except Exception:
                            pass
                    _copy_invitation_to_clipboard(invitation, clipboard_owner)
                    return {"status": "copied_with_send_error", "message": invitation, "error": str(exc)[:220],
                            "customer_club_included": bool(club_invite)}
                if club_invite:
                    customer_club_messaging_service.update_party_link_invite(club_invite["id"], "sent")
                state = str((result or {}).get("status") or "sent").lower()
                return {"status": "queued" if state == "queued" else "sent",
                        "message": invitation, "result": result,
                        "customer_club_included": bool(club_invite),
                        "customer_club_invite_id": club_invite.get("id", "") if club_invite else ""}
        except Exception:
            # If the existing binding cannot be used, proceed via the one-time invite path.
            pass

    create_invite = getattr(messaging_service, "create_party_link_invite", None) if messaging_service else None
    update_invite = getattr(messaging_service, "update_party_link_invite", None) if messaging_service else None
    if not callable(create_invite) or not callable(update_invite):
        invitation = build_bot_invitation_message(party, messaging_service)
        _copy_invitation_to_clipboard(invitation, clipboard_owner)
        return {"status": "copied", "message": invitation}

    invite = create_invite(party, actor=actor)
    club_invite = None
    if club_ready:
        try:
            club_invite = customer_club_messaging_service.create_party_link_invite(party, actor=actor)
        except Exception as exc:
            try:
                update_invite(invite["id"], "revoked", error="دعوت هم‌زمان ربات باشگاه ساخته نشد؛ دعوت اطلاع‌رسانی نیز باطل شد.")
            except Exception:
                pass
            raise MessagingError("دعوت مستقل ربات باشگاه مشتریان ساخته نشد؛ هیچ دعوت‌نامه‌ای ارسال نشد. {}".format(str(exc)[:160]))
    invitation = build_bot_invitation_message(
        party, messaging_service, invite.get("code", ""),
        customer_club_bot_username=(club_username if club_invite else ""),
        customer_club_invitation_code=(club_invite.get("code", "") if club_invite else ""),
    )
    try:
        if gateway_client is None or phone_verification_service is None:
            raise MessagingError("درگاه مرکزی ارسال دعوت‌نامه آماده نیست؛ متن همراه کد برای ارسال دستی کپی می‌شود.")
        verification_request_id = _verified_request_id_for_invitation(
            party, phone, phone_verification_service, gateway_client,
        )
        if not verification_request_id:
            raise MessagingError(
                "شناسهٔ سابقهٔ تأیید مرکزی برای ارسال خودکار در دسترس نیست؛ "
                "متن دعوت آمادهٔ ارسال دستی می‌شود و برای ارسال خودکار باید تأیید مرکزی جدید انجام شود."
            )
        settings = messaging_service.get_settings() or {}
        username = str(settings.get("bot_username") or DEFAULT_BALE_BOT_USERNAME).strip().lstrip("@")
        result = gateway_client.send_invitation(
            phone, request_id=invite["id"], verification_request_id=verification_request_id,
            invitation_code=invite.get("code", ""), bot_username=username,
            party_name=party.get("display_name") or "مشتری", license_tokens=license_tokens or [],
            bot_title="ربات اطلاع‌رسانی",
            customer_club_bot_username=(club_username if club_invite else ""),
            customer_club_invitation_code=(club_invite.get("code", "") if club_invite else ""),
        )
        update_invite(invite["id"], "sent")
        if club_invite:
            customer_club_messaging_service.update_party_link_invite(club_invite["id"], "sent")
        return {"status": "safir_sent", "message": invitation, "result": result,
                "invite_id": invite["id"], "expires_at": invite.get("expires_at", ""),
                "customer_club_included": bool(club_invite),
                "customer_club_invite_id": club_invite.get("id", "") if club_invite else ""}
    except Exception as exc:
        safe_error = str(exc)[:220]
        try:
            update_invite(invite["id"], "prepared", error=safe_error)
        except Exception:
            pass
        _copy_invitation_to_clipboard(invitation, clipboard_owner)
        return {"status": "copied_with_send_error", "message": invitation,
                "invite_id": invite["id"], "error": safe_error, "expires_at": invite.get("expires_at", ""),
                "customer_club_included": bool(club_invite),
                "customer_club_invite_id": club_invite.get("id", "") if club_invite else ""}


def share_or_copy_customer_club_bot_invitation(party, customer_club_messaging_service,
                                                customer_club_bot_settings, actor="",
                                                clipboard_owner=None, gateway_client=None,
                                                license_tokens=None, phone_verification_service=None):
    """Create/send an invitation for the customer-club bot only, in its own invite store."""
    party = dict(party or {})
    party_id = str(party.get("id") or "").strip()
    phone = normalize_phone(party.get("mobile"))
    settings = dict(customer_club_bot_settings or {})
    username = str(settings.get("bot_username") or "").strip().lstrip("@")
    if not party_id or not phone:
        raise MessagingError("برای دعوت به ربات باشگاه، ابتدا پرونده و شمارهٔ همراه را ذخیره کنید.")
    if not str(party.get("mobile_verified_at") or "").strip():
        raise MessagingError("دعوت به ربات باشگاه فقط پس از تأیید شمارهٔ فعلی مجاز است.")
    if not settings.get("active") or not settings.get("has_token", True):
        raise MessagingError("ابتدا ربات باشگاه را فعال کنید و پس از بررسی موفق اتصال، دوباره دعوت بفرستید.")
    if not re.fullmatch(r"[A-Za-z0-9_]{3,64}", username or ""):
        raise MessagingError("نام کاربری ربات باشگاه معتبر نیست؛ اتصال ربات را دوباره بررسی کنید.")
    if customer_club_messaging_service is None:
        raise MessagingError("سرویس مستقل ربات باشگاه در دسترس نیست؛ برنامه را ببندید و دوباره باز کنید.")
    invite = customer_club_messaging_service.create_party_link_invite(party, actor=actor)
    invitation = SafirOtpGatewayClient.build_invitation_message(
        normalize_persian_display(party.get("display_name") or "مشتری"),
        username, invite.get("code", ""), bot_title="ربات باشگاه مشتریان",
    )
    try:
        if gateway_client is None or phone_verification_service is None:
            raise MessagingError("درگاه امن ارسال دعوت‌نامه آماده نیست؛ متن دعوت کپی می‌شود.")
        verification_request_id = _verified_request_id_for_invitation(
            party, phone, phone_verification_service, gateway_client,
        )
        if not verification_request_id:
            raise MessagingError(
                "شناسهٔ سابقهٔ تأیید مرکزی برای ارسال خودکار در دسترس نیست؛ "
                "متن دعوت آمادهٔ ارسال دستی می‌شود و برای ارسال خودکار باید تأیید مرکزی جدید انجام شود."
            )
        result = gateway_client.send_invitation(
            phone, request_id=invite["id"], verification_request_id=verification_request_id,
            invitation_code=invite.get("code", ""), bot_username=username,
            party_name=party.get("display_name") or "مشتری", license_tokens=license_tokens or [],
            bot_title="ربات باشگاه مشتریان",
        )
        customer_club_messaging_service.update_party_link_invite(invite["id"], "sent")
        return {"status": "safir_sent", "message": invitation, "result": result,
                "invite_id": invite["id"], "expires_at": invite.get("expires_at", "")}
    except Exception as exc:
        safe_error = str(exc)[:220]
        try:
            _copy_invitation_to_clipboard(invitation, clipboard_owner)
        except Exception:
            try:
                customer_club_messaging_service.update_party_link_invite(
                    invite["id"], "prepared", error=safe_error)
            except Exception:
                pass
            raise MessagingError("ارسال دعوت انجام نشد و متن هم کپی نشد: {}".format(safe_error))
        try:
            customer_club_messaging_service.update_party_link_invite(invite["id"], "prepared", error=safe_error)
        except Exception:
            pass
        return {"status": "copied_with_send_error", "message": invitation,
                "invite_id": invite["id"], "error": safe_error,
                "expires_at": invite.get("expires_at", "")}


class PartyManagementFrame(object):
    """Searchable party register with multi-role records and non-destructive status."""

    # Treeview columns are declared left-to-right. The final column therefore
    # appears at the visual right, matching the approved Persian report layout.
    COLUMNS = ("status", "contact", "identity", "roles", "party_type", "name", "number", "custom_code")
    HEADINGS = {
        "status": "وضعیت", "contact": "راه تماس", "identity": "کد ملی / شناسه ملی",
        "roles": "نقش‌ها", "party_type": "نوع شخص", "name": "نام شخص / شرکت", "number": "شماره",
        "custom_code": "کد اختصاصی",
    }
    WIDTHS = {
        "status": 85, "contact": 150, "identity": 145, "roles": 165,
        "party_type": 90, "name": 250, "number": 65, "custom_code": 100,
    }

    def __init__(self, parent, service, actor_user_id, permissions,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                 on_close=None, messaging_service=None, phone_verification_service=None,
                 identity_verification_service=None, module_access_policy=None,
                 customer_club_bot_runtime=None):
        self.parent = parent
        self.root = parent.winfo_toplevel()
        self.service = service
        self.actor_user_id = actor_user_id
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.messaging_service = messaging_service
        self.phone_verification_service = phone_verification_service
        self.identity_verification_service = identity_verification_service
        self.module_access_policy = module_access_policy
        self.bale_module_licensed = _has_bale_entitlement(module_access_policy)
        self.customer_club_licensed = _has_customer_club_entitlement(module_access_policy)
        self.customer_club_bot_runtime = customer_club_bot_runtime
        self.customer_club_messaging_service = getattr(customer_club_bot_runtime, "messaging_service", None)
        self.otp_gateway_client = SafirOtpGatewayClient()
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self.selected_party_id = None
        self._photo_refs = []
        self._page_limit = 200
        self._page_offset = 0
        self._page_has_more = False
        self._build()
        self.refresh()

    def _build(self):
        self.header = build_kodkhoda_header(
            self.frame, "مدیریت اشخاص و طرف‌حساب‌ها",
            self.font_family, self.theme_name, height=UI_METRICS["form_header_height"],
        )
        self._build_quick_actions()
        self._build_filters()
        self._build_table()
        self._build_actions()

    def _build_quick_actions(self):
        """One visible entry point; choose the party role in the registration form."""
        section = build_kodkhoda_section(
            self.frame, "افزودن طرف حساب", self.font_family,
            self.theme_name, padx=6, pady=(1, 2),
        )
        self.quick_action_section = section
        body = section.content
        if "parties.create" not in self.permissions:
            tk.Label(
                body,
                text="حساب شما مجوز افزودن طرف حساب ندارد؛ برای دریافت دسترسی با مدیر اصلی تماس بگیرید.",
                font=(self.font_family, 9, "bold"), bg=self.colors["surface"],
                fg=self.colors["danger"], anchor="e",
            ).pack(fill="x", padx=8, pady=6)
            self.quick_add_buttons = {}
            return
        # A single entry point keeps the action bar uncluttered.  The role
        # (or multiple roles) is selected in the same party form below.
        self.quick_add_buttons = {}
        self.add_party_button = build_kodkhoda_button(
            body, "افزودن طرف حساب", self.add_new,
            self.font_family, self.theme_name, primary=True,
        )
        self.add_party_button.pack(side="right", padx=5, pady=3)
        # Backward-compatible attribute for code that refers to the general
        # add action; it points to the one visible button, not a second control.
        self.add_general_button = self.add_party_button

    def _build_filters(self):
        section = build_kodkhoda_section(
            self.frame, "جست‌وجو و پالایش اشخاص", self.font_family,
            self.theme_name, padx=6, pady=2,
        )
        self.filter_section = section
        body = section.content
        for column in range(6):
            body.grid_columnconfigure(column, weight=1 if column in (0, 2, 4) else 0)

        self.search_var = tk.StringVar(master=body, value="")
        self.role_var = tk.StringVar(master=body, value="همه نقش‌ها")
        self.type_var = tk.StringVar(master=body, value="همه")
        self.status_var = tk.StringVar(master=body, value="فعال")

        self.search_entry = ttk.Entry(
            body, textvariable=self.search_var, justify="right",
            font=(self.font_family, 9),
        )
        self.search_entry.grid(row=0, column=0, sticky="ew", padx=3, pady=3, ipady=2)
        keep_keyboard_focus_on_click(self.search_entry)
        bind_persian_input(self.search_entry, live=False)
        build_rtl_field_caption(
            body, "جست‌وجو بر اساس نام، شناسه یا شماره", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=1, sticky="e", padx=3, pady=3)

        self.role_combo = ttk.Combobox(
            body, textvariable=self.role_var,
            values=("همه نقش‌ها",) + tuple(PARTY_ROLES.values()),
            state="readonly", justify="right", font=(self.font_family, 8),
        )
        self.role_combo.grid(row=0, column=2, sticky="ew", padx=3, pady=3, ipady=2)
        configure_rtl_combobox(self.role_combo, self.font_family, 8, self.theme_name, self.colors)
        build_rtl_field_caption(
            body, "نقش", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=3, sticky="e", padx=3, pady=3)

        self.type_combo = ttk.Combobox(
            body, textvariable=self.type_var, values=("همه", "حقیقی", "حقوقی"),
            state="readonly", justify="right", font=(self.font_family, 8),
        )
        self.type_combo.grid(row=0, column=4, sticky="ew", padx=3, pady=3, ipady=2)
        configure_rtl_combobox(self.type_combo, self.font_family, 8, self.theme_name, self.colors)
        build_rtl_field_caption(
            body, "نوع شخص", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=5, sticky="e", padx=3, pady=3)

        self.status_combo = ttk.Combobox(
            body, textvariable=self.status_var,
            values=("فعال", "غیرفعال", "همه"), state="readonly",
            justify="right", font=(self.font_family, 8),
        )
        self.status_combo.grid(row=1, column=4, sticky="ew", padx=3, pady=3, ipady=2)
        configure_rtl_combobox(self.status_combo, self.font_family, 8, self.theme_name, self.colors)
        build_rtl_field_caption(
            body, "وضعیت", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=1, column=5, sticky="e", padx=3, pady=3)

        self.search_button = build_kodkhoda_button(
            body, "جست‌وجو", self.refresh, self.font_family, self.theme_name, primary=True,
        )
        self.search_button.grid(row=1, column=2, sticky="e", padx=5, pady=5)
        self.clear_button = build_kodkhoda_button(
            body, "پاک کردن فیلترها", self._clear_filters,
            self.font_family, self.theme_name,
        )
        self.clear_button.grid(row=1, column=3, sticky="e", padx=5, pady=5)
        self.role_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        self.type_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        self.status_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        self.search_entry.bind("<Return>", lambda _event: self.refresh())
        self.search_entry.bind("<KeyRelease>", self._on_search_key, add="+")
        attach_entry_trace(self.search_entry, "party", self.search_var,
                           lambda: len(self.tree.get_children()))
        self.search_entry.bind("<<Paste>>", lambda _e: self.root.after_idle(self._schedule_search_refresh), add="+")
        self.search_entry.bind("<<Cut>>", lambda _e: self.root.after_idle(self._schedule_search_refresh), add="+")
        self.search_entry.bind("<Escape>", lambda _e: (self._clear_filters(), "break")[1], add="+")
        self.search_entry.bind("<Down>", self._focus_table, add="+")
        self.search_entry.bind("<Control-f>", lambda _e: (self.search_entry.focus_set(), "break")[1], add="+")

    def _build_table(self):
        section = build_kodkhoda_section(
            self.frame, "فهرست اشخاص و طرف‌حساب‌ها", self.font_family,
            self.theme_name, padx=6, pady=2,
        )
        self.table_section = section
        host = section.content
        host.grid_rowconfigure(0, weight=1)
        host.grid_columnconfigure(0, weight=1)
        style_name, _ = configure_kodkhoda_treeview(
            self.root, self.font_family, self.theme_name, style_prefix="Parties",
        )
        self.tree = ttk.Treeview(
            host, columns=self.COLUMNS, displaycolumns=self.COLUMNS,
            show="headings", style=style_name, height=11,
        )
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        for column in self.COLUMNS:
            self.tree.heading(column, text=self.HEADINGS[column], anchor="e")
            self.tree.column(column, width=self.WIDTHS[column], minwidth=55,
                             anchor="e", stretch=(column in ("contact", "name", "roles")))
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.scrollbar = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        self.scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=self.scrollbar.set)
        bind_mousewheel_scrolling(self.tree, host, axis="y")
        self.tree.bind("<<TreeviewSelect>>", self._selection_changed)
        self.tree.bind("<Double-1>", lambda _event: self.edit_selected())
        self.empty_label = tk.Label(
            host, text="هنوز شخصی ثبت نشده است.",
            font=(self.font_family, 9), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="center",
        )
        self.empty_label.place(relx=0.5, rely=0.5, anchor="center")

    def _build_actions(self):
        bar = tk.Frame(self.frame, bg=self.colors["background"])
        bar.pack(fill="x", padx=6, pady=(3, 5))
        self.action_bar = bar
        self.selection_hint = tk.Label(
            bar, text="برای ویرایش یا مشاهده سوابق، یک شخص را از جدول انتخاب کنید.",
            font=(self.font_family, 8), bg=self.colors["background"],
            fg=self.colors["muted"], anchor="e", justify="right", width=26, wraplength=230,
        )
        self.selection_hint.pack(side="right", padx=6)
        self.edit_button = build_kodkhoda_button(
            bar, "ویرایش مشخصات", self.edit_selected,
            self.font_family, self.theme_name,
        )
        self.edit_button.pack(side="right", padx=4)
        if self.bale_module_licensed:
            self.copy_bot_invite_button = build_kodkhoda_button(
                bar, "ارسال لینک دعوت به ربات", self.copy_selected_bot_invitation,
                self.font_family, self.theme_name,
            )
            self.copy_bot_invite_button.pack(side="right", padx=4)
        self.audit_button = build_kodkhoda_button(
            bar, "سوابق تغییرات", self.show_audit,
            self.font_family, self.theme_name,
        )
        self.audit_button.pack(side="right", padx=4)
        if "parties.disable" in self.permissions:
            self.status_button = build_kodkhoda_button(
                bar, "حذف از فهرست / بازیابی", self.delete_selected,
                self.font_family, self.theme_name,
            )
            self.status_button.pack(side="right", padx=4)
        self.close_button = build_kodkhoda_button(
            bar, "بازگشت به صفحه اصلی",
            self.on_close or (lambda: None),
            self.font_family, self.theme_name,
        )
        self.close_button.pack(side="left", padx=4)
        self.previous_page_button = build_kodkhoda_button(
            bar, "صفحه قبل", self._previous_page,
            self.font_family, self.theme_name,
        )
        self.previous_page_button.pack(side="left", padx=3)
        self.page_status_label = tk.Label(
            bar, text="صفحه ۱", font=(self.font_family, 8),
            bg=self.colors["background"], fg=self.colors["muted"],
        )
        self.page_status_label.pack(side="left", padx=4)
        self.next_page_button = build_kodkhoda_button(
            bar, "صفحه بعد", self._next_page,
            self.font_family, self.theme_name,
        )
        self.next_page_button.pack(side="left", padx=3)
        self._selection_changed()

    _IGNORED_KEYS = frozenset((
        "Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next", "Tab",
        "ISO_Left_Tab", "Return", "KP_Enter", "Escape", "Shift_L", "Shift_R",
        "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock", "Num_Lock",
    ))

    def _on_search_key(self, event=None):
        if getattr(event, "keysym", "") in self._IGNORED_KEYS:
            return None
        self._schedule_search_refresh()
        return None

    def _focus_table(self, _event=None):
        children = self.tree.get_children()
        if children:
            self.tree.focus_set()
            self.tree.selection_set(children[0])
        return "break"

    def _schedule_search_refresh(self):
        """Filter by person/company name while typing, without a server call."""
        job = getattr(self, "_search_refresh_job", None)
        if job:
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass
        try:
            self._search_refresh_job = self.root.after(250, self.refresh)
        except tk.TclError:
            self._search_refresh_job = None

    def _clear_filters(self):
        self.search_var.set("")
        self.role_var.set("همه نقش‌ها")
        self.type_var.set("همه")
        self.status_var.set("فعال")
        self.refresh()

    def _previous_page(self):
        if self._page_offset <= 0:
            return
        self._page_offset = max(0, self._page_offset - self._page_limit)
        self.refresh(reset_page=False)

    def _next_page(self):
        if not self._page_has_more:
            return
        self._page_offset += self._page_limit
        self.refresh(reset_page=False)

    def refresh(self, reset_page=True):
        if reset_page:
            self._page_offset = 0
        role_title = self.role_var.get()
        role_code = ROLE_CODES_BY_TITLE.get(role_title, "")
        rows = self.service.list_parties(
            search=self.search_var.get(), role=role_code,
            party_type=self.type_var.get() if self.type_var.get() in PARTY_TYPES else "",
            status=self.status_var.get(),
            limit=self._page_limit + 1, offset=self._page_offset,
        )
        self._page_has_more = len(rows) > self._page_limit
        rows = rows[:self._page_limit]
        if hasattr(self, "page_status_label"):
            page_number = (self._page_offset // self._page_limit) + 1
            self.page_status_label.configure(text="صفحه {}".format(to_persian_digits(page_number)))
            self.previous_page_button.configure(state=("normal" if self._page_offset else "disabled"))
            self.next_page_button.configure(state=("normal" if self._page_has_more else "disabled"))
        trace("[party] refresh search={!r} offset={} shown={} more={}".format(
            self.search_var.get(), self._page_offset, len(rows), self._page_has_more))
        for item in self.tree.get_children(""):
            self.tree.delete(item)
        self._party_by_item = {}
        for row in rows:
            item_id = insert_kodkhoda_row(self.tree, "", "end", values=(
                "فعال" if row["is_active"] else "غیرفعال",
                normalize_persian_display(row.get("mobile") or row.get("phone_primary") or ""),
                normalize_persian_display(row.get("national_or_company_id") or ""),
                "، ".join(row.get("role_titles", ())),
                row["party_type"], row["display_name"],
                to_persian_digits(str(row["party_number"])),
                to_persian_digits(str(row.get("custom_code") or "")),
            ))
            self._party_by_item[item_id] = row
        self._rows = rows
        self.empty_label.configure(text="موردی با این فیلتر پیدا نشد." if rows == [] and self.search_var.get() else "هنوز شخصی ثبت نشده است.")
        self.empty_label.place_forget() if rows else self.empty_label.place(relx=0.5, rely=0.5, anchor="center")
        self.selected_party_id = None
        self._selection_changed()
        return rows

    def _selection_changed(self, _event=None):
        selection = self.tree.selection() if hasattr(self, "tree") else ()
        item = self._party_by_item.get(selection[0]) if selection and hasattr(self, "_party_by_item") else None
        self.selected_party_id = item["id"] if item else None
        can_edit = "parties.edit" in self.permissions and item is not None and bool(item["is_active"])
        can_audit = item is not None
        if hasattr(self, "edit_button"):
            self.edit_button.configure(state=("normal" if can_edit else "disabled"))
        if hasattr(self, "audit_button"):
            self.audit_button.configure(state=("normal" if can_audit else "disabled"))
        if hasattr(self, "copy_bot_invite_button"):
            verified_mobile = bool(
                self.bale_module_licensed and item is not None and item.get("is_active")
                and item.get("mobile_verified_at") and normalize_phone(item.get("mobile"))
            )
            # Keep a stable button caption; changing it caused the action bar to
            # jump and made neighbouring actions appear to disappear.
            self.copy_bot_invite_button.configure(state=("normal" if verified_mobile else "disabled"))
            if hasattr(self, "selection_hint"):
                if item is None:
                    hint = "برای ویرایش یا مشاهده سوابق، یک شخص را از جدول انتخاب کنید."
                elif not normalize_phone(item.get("mobile")):
                    hint = "برای دعوت، ابتدا شماره همراه شخص را ثبت کنید."
                elif not item.get("mobile_verified_at"):
                    hint = "برای اتصال، پروندهٔ شخص را باز کنید و دعوت ربات موردنظر را انتخاب کنید."
                else:
                    hint = "شماره تأیید شده است؛ می‌توانید لینک ربات کسب‌وکار را ارسال کنید."
                self.selection_hint.configure(text=hint)
        if hasattr(self, "status_button"):
            self.status_button.configure(state=("normal" if item else "disabled"))
            if item:
                self.status_button.configure(text="حذف از فهرست" if item["is_active"] else "بازیابی از فهرست")

    def add_new(self, initial_role=None):
        if "parties.create" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز ثبت شخص جدید را ندارید.", parent=self.root)
            return
        PartyEditorDialog(
            self, self.service, self.actor_user_id, self.font_family,
            self.theme_name, party=None, on_saved=self.refresh,
            initial_role=initial_role, messaging_service=self.messaging_service,
            phone_verification_service=self.phone_verification_service,
            identity_verification_service=getattr(self, "identity_verification_service", None),
            module_access_policy=getattr(self, "module_access_policy", None),
            customer_club_bot_runtime=getattr(self, "customer_club_bot_runtime", None),
        )

    def edit_selected(self):
        if "parties.edit" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز ویرایش اشخاص را ندارید.", parent=self.root)
            return
        party = self._selected_party()
        if not party:
            return
        if not party["is_active"]:
            messagebox.showwarning("شخص غیرفعال", "برای ویرایش، ابتدا شخص را فعال کنید.", parent=self.root)
            return
        PartyEditorDialog(
            self, self.service, self.actor_user_id, self.font_family,
            self.theme_name, party=party, on_saved=self.refresh,
            messaging_service=self.messaging_service,
            phone_verification_service=self.phone_verification_service,
            identity_verification_service=getattr(self, "identity_verification_service", None),
            module_access_policy=getattr(self, "module_access_policy", None),
            customer_club_bot_runtime=getattr(self, "customer_club_bot_runtime", None),
        )

    def copy_selected_bot_invitation(self):
        """Invite the selected party when its exact saved phone is already verified."""
        if not self.bale_module_licensed:
            messagebox.showwarning("ماژول بله", "ماژول بله برای این نصب فعال نیست.", parent=self.root)
            return
        party = self._selected_party()
        if not party:
            return
        if not (party.get("mobile_verified_at") and normalize_phone(party.get("mobile"))):
            messagebox.showwarning(
                "تأیید شماره لازم است",
                "برای اتصال امن، پروندهٔ شخص را باز کنید و دکمهٔ دعوت به ربات را بزنید؛ اگر تأیید لازم باشد، رمز به‌صورت خودکار درخواست می‌شود و در همان پرونده واردش می‌کنید.",
                parent=self.root,
            )
            return
        try:
            outcome = share_or_copy_bot_invitation(
                party, self.messaging_service, actor=self.actor_user_id,
                clipboard_owner=self.root, gateway_client=self.otp_gateway_client,
                license_tokens=_read_installed_license_tokens(self.module_access_policy),
                phone_verification_service=self.phone_verification_service,
            )
        except Exception as exc:
            messagebox.showerror("دعوت‌نامه بله", str(exc), parent=self.root)
            return
        name = normalize_persian_display(party.get("display_name") or "مشتری")
        if outcome["status"] == "safir_sent":
            messagebox.showinfo(
                "دعوت‌نامه ارسال شد",
                "دعوت‌نامهٔ «{}» از طریق سرویس سفیر به شمارهٔ ثبت‌شده ارسال شد.\n\n"
                "کد دعوت به همان پرونده و شماره محدود است و ۱۰ دقیقه اعتبار دارد. پذیرش سرویس به معنی تضمین تحویل یا خواندن پیام روی گوشی نیست.".format(name),
                parent=self.root,
            )
        elif outcome["status"] == "sent":
            messagebox.showinfo(
                "دعوت‌نامه ارسال شد",
                "متن دعوت ربات به گفت‌وگوی بلهٔ «{}» ارسال شد؛ این شماره از قبل به همین پرونده متصل بود.".format(name),
                parent=self.root,
            )
        elif outcome["status"] == "queued":
            messagebox.showinfo(
                "دعوت‌نامه در صف ارسال",
                "متن دعوت برای «{}» در صف ارسال بله قرار گرفت. وضعیت صف به معنی تأیید تحویل پیام به گوشی نیست.".format(name),
                parent=self.root,
            )
        elif outcome["status"] == "copied_with_send_error":
            messagebox.showwarning(
                "ارسال مستقیم انجام نشد",
                "ارسال دعوت‌نامه از طریق سفیر تأیید نشد؛ متن دعوت همراه با کد یک‌بارمصرف کپی شد تا آن را فقط برای شمارهٔ ثبت‌شده بفرستید.\n\n"
                "خطا: {}\n\nکد فقط ۱۰ دقیقه معتبر است و اتصال همچنان منوط به اشتراک‌گذاری شمارهٔ خودِ مخاطب و تطبیق دقیق شماره است.".format(outcome.get("error") or "وضعیت ارسال نامشخص"),
                parent=self.root,
            )
        else:
            messagebox.showinfo(
                "متن دعوت آماده است",
                "متن دعوت ربات کپی شد. آن را برای شمارهٔ ثبت‌شده در پرونده ارسال کنید.\n\n"
                "برای اتصال خودکار، مخاطب باید کد را داخل ربات بفرستد و شمارهٔ خودش را به اشتراک بگذارد؛ اگر شماره‌ها مغایر باشند اتصال رد می‌شود.",
                parent=self.root,
            )

    def _selected_party(self):
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo("انتخاب شخص", "ابتدا یک شخص را از فهرست انتخاب کنید.", parent=self.root)
            return None
        item_id = selection[0]
        return self._party_by_item.get(item_id)

    def delete_selected(self):
        """Remove an active party from active lists without destroying history."""
        if "parties.disable" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز حذف یا بازیابی اشخاص را ندارید.", parent=self.root)
            return
        party = self._selected_party()
        if not party:
            return
        if not party["is_active"]:
            self.toggle_selected_status()
            return
        if not ask_yes_no(
            "تأیید حذف شخص",
            "آیا «{}» از فهرست اشخاص فعال حذف شود؟\n\n"
            "این عملیات حذف فیزیکی نیست؛ سوابق و ارتباطات حفظ می‌شود و از فیلتر «غیرفعال» قابل بازیابی است.".format(
                party["display_name"]
            ),
            parent=self.root,
        ):
            return
        try:
            self.service.set_active(self.actor_user_id, party["id"], False)
        except Exception as exc:
            messagebox.showerror("خطا", str(exc), parent=self.root)
            return
        self.refresh()

    def toggle_selected_status(self):
        if "parties.disable" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز تغییر وضعیت اشخاص را ندارید.", parent=self.root)
            return
        party = self._selected_party()
        if not party:
            return
        active = not bool(party["is_active"])
        action = "فعال" if active else "غیرفعال"
        if not ask_yes_no(
            "تأیید تغییر وضعیت",
            "آیا از {} کردن «{}» مطمئن هستید؟\nسوابق و ارتباطات این شخص حفظ می‌شود.".format(action, party["display_name"]),
            parent=self.root,
        ):
            return
        try:
            self.service.set_active(self.actor_user_id, party["id"], active)
        except Exception as exc:
            messagebox.showerror("خطا", str(exc), parent=self.root)
            return
        self.refresh()

    def show_audit(self):
        party = self._selected_party()
        if not party:
            return
        rows = self.service.get_audit(party["id"])
        dialog = tk.Toplevel(self.root)
        dialog.title("سوابق تغییرات شخص")
        dialog.transient(self.root)
        dialog.geometry("800x420")
        dialog.configure(bg=self.colors["background"])
        configure_kodkhoda_treeview(self.root, self.font_family, self.theme_name, "PartyAudit")
        header = build_kodkhoda_header(
            dialog, "سوابق تغییرات: " + party["display_name"],
            self.font_family, self.theme_name, height=90,
        )
        style = "PartyAudit.Treeview"
        tree = ttk.Treeview(dialog, columns=("fields", "event", "date"),
                            displaycolumns=("fields", "event", "date"),
                            show="headings", style=style, height=9)
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        for column, label, width in (
            ("fields", "فیلدهای تغییرکرده", 380),
            ("event", "عملیات", 120),
            ("date", "تاریخ و ساعت", 180),
        ):
            tree.heading(column, text=label, anchor="e")
            tree.column(column, width=width, anchor="e")
        tree.pack(fill="both", expand=True, padx=10, pady=8)
        for row in rows:
            date_text = row["occurred_at"]
            try:
                parsed = datetime.fromisoformat(date_text.replace("Z", "+00:00")).astimezone()
                date_text = "{} {}".format(format_jalali(parsed.date(), True), to_persian_digits(parsed.strftime("%H:%M")))
            except Exception:
                pass
            insert_kodkhoda_row(tree, "", "end", values=("، ".join(row["changed_fields"]), row["event_type"], date_text))
        build_kodkhoda_button(dialog, "بستن", dialog.destroy, self.font_family, self.theme_name).pack(anchor="w", padx=12, pady=9)
        fit_toplevel_to_screen(dialog, 800, 420, min_width=600, min_height=300)
        dialog.grab_set()


    def dispose(self):
        """Stop a pending live-search query when leaving the parties page."""
        job = getattr(self, "_search_refresh_job", None)
        self._search_refresh_job = None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass


class PartyEditorDialog(object):
    """Centered create/edit dialog using the shared Kadkhoda-style form layout."""

    def __init__(self, host, service, actor_user_id, font_family, theme_name,
                 party=None, on_saved=None, initial_role=None, on_saved_record=None,
                 messaging_service=None, phone_verification_service=None,
                 identity_verification_service=None, module_access_policy=None,
                 customer_club_bot_runtime=None):
        self.host = host
        self.service = service
        self.actor_user_id = actor_user_id
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.party = party
        self.on_saved = on_saved
        self.on_saved_record = on_saved_record
        self.initial_role = initial_role
        # Keep the optional services explicitly injected. This fixes the earlier
        # missing attribute that caused the party-form Bale action to fail.
        self.messaging_service = messaging_service
        self.phone_verification_service = phone_verification_service
        self.identity_verification_service = identity_verification_service
        self.module_access_policy = module_access_policy
        self.customer_club_bot_runtime = customer_club_bot_runtime
        self.customer_club_messaging_service = getattr(customer_club_bot_runtime, "messaging_service", None)
        self.otp_gateway_client = SafirOtpGatewayClient()
        # The communication feature is hidden unless the current signed license
        # grants the Bale module. The central OTP onboarding path must not depend
        # on optional ALMAS Connect or identity-inquiry modules.
        self.bale_module_licensed = _has_bale_entitlement(module_access_policy)
        self.customer_club_licensed = _has_customer_club_entitlement(module_access_policy)
        self.identity_addon_licensed = False
        if module_access_policy is not None:
            try:
                self.identity_addon_licensed = bool(
                    module_access_policy.allows_purchased_module("identity_verification", "view")
                )
            except Exception:
                self.identity_addon_licensed = False
        # Central OTP is part of Bale onboarding; the separate add-on is only
        # required for Shahkar and identity-information inquiries.
        self.entries = {}
        self.text_widgets = {}
        self._otp_send_busy = False
        self._otp_verify_busy = False
        self._otp_pending_callback = None
        self._otp_code_sent_for_mobile = ""
        self._otp_mobile_snapshot = ""
        self.otp_entry = None
        self.verify_otp_button = None
        self.request_otp_button = None
        self.otp_status_label = None
        # OTP is a central Almas service, not a paid per-business Bale bot.
        # In the isolated development preview, real sends require the explicit
        # live-test launcher; commercial builds keep the central OTP available.
        self.otp_live_network_allowed = bool(
            BUILD_CHANNEL == "commercial"
            or not DEVELOPMENT_UI_PREVIEW_ALL_MODULES
            or DEVELOPMENT_BALE_LIVE_TEST
        )
        selected_roles = set((party or {}).get("roles", ()))
        if initial_role in PARTY_ROLES:
            selected_roles.add(initial_role)
        self.role_vars = {code: tk.BooleanVar(value=(code in selected_roles))
                          for code in PARTY_ROLES}
        self.type_var = tk.StringVar(value=(party or {}).get("party_type", "حقیقی"))
        self.window = tk.Toplevel(host.root)
        self.window.party_editor = self
        self.window.title("ویرایش طرف حساب" if party else "افزودن طرف حساب")
        self.window.transient(host.root)
        self.window.configure(bg=self.colors["background"])
        self.window.resizable(True, True)
        self._build()
        # Apply the final geometry only after all widgets exist. Tk geometry
        # excludes the native title bar/borders, so reserve extra vertical room
        # for Windows decorations and the taskbar on short displays. The form
        # body remains scrollable while the save/back bar stays visible.
        try:
            self.window.update_idletasks()
        except tk.TclError:
            pass
        fit_toplevel_to_screen(
            self.window, 1020, 690, min_width=800, min_height=460,
            margin_x=56, margin_y=144,
        )
        self.window.grab_set()
        self.window.focus_set()

    def _build(self):
        if self.party:
            title = "ویرایش مشخصات شخص"
        elif self.initial_role in PARTY_ROLES:
            title = "ثبت {} جدید".format(PARTY_ROLES[self.initial_role])
        else:
            title = "افزودن طرف حساب و تعیین نقش"
        self.header = build_kodkhoda_header(
            self.window, title, self.font_family, self.theme_name, height=100,
        )

        # Keep the primary actions directly under the title. On short Windows 7
        # displays the form body scrolls below this stable, always-visible bar.
        self.action_bar = tk.Frame(self.window, bg=self.colors["background"], height=48)
        self.action_bar.pack(fill="x", padx=10, pady=(2, 2))
        self.action_bar.pack_propagate(False)
        self.save_button = build_kodkhoda_button(
            self.action_bar, "ذخیره تغییرات" if self.party else "ذخیره شخص جدید", self._save,
            self.font_family, self.theme_name, primary=True,
        )
        self.save_button.pack(side="right", padx=4, pady=4)
        self.back_button = build_kodkhoda_button(
            self.action_bar, "بازگشت", self.window.destroy,
            self.font_family, self.theme_name,
        )
        self.back_button.pack(side="right", padx=4, pady=4)

        body_host = tk.Frame(self.window, bg=self.colors["background"])
        body_host.pack(fill="both", expand=True, padx=8, pady=3)
        self.body_host = body_host
        self.body_canvas = tk.Canvas(
            body_host, bg=self.colors["background"], highlightthickness=0,
            bd=0, yscrollincrement=24,
        )
        self.body_scrollbar = ttk.Scrollbar(body_host, orient="vertical", command=self.body_canvas.yview)
        self.body_canvas.configure(yscrollcommand=self.body_scrollbar.set)
        self.body_canvas.pack(side="left", fill="both", expand=True)
        self.body_scrollbar.pack(side="right", fill="y")
        body = tk.Frame(self.body_canvas, bg=self.colors["background"])
        self._body_window = self.body_canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda _event: self.body_canvas.configure(scrollregion=self.body_canvas.bbox("all")))
        self.body_canvas.bind("<Configure>", lambda event: self.body_canvas.itemconfigure(self._body_window, width=event.width))
        bind_mousewheel_scrolling(self.body_canvas, body_host, axis="y")
        self._identity_section(body)
        self._contact_section(body)
        self._address_section(body)
        self.body = body


    def _identity_section(self, parent):
        section = build_kodkhoda_section(parent, "۱. مشخصات هویتی و نقش طرف حساب",
                                         self.font_family, self.theme_name, padx=4, pady=2)
        body = section.content
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(2, weight=1)
        self._add_entry_pair(body, 0, "نام و نام خانوادگی / نام شرکت", "display_name", right=True, required=True, width=32)
        self.type_combo = ttk.Combobox(body, textvariable=self.type_var, values=PARTY_TYPES,
                                      state="readonly", justify="right", font=(self.font_family, 8))
        self.type_combo.grid(row=0, column=0, sticky="ew", padx=(5, 3), pady=3, ipady=3)
        configure_rtl_combobox(self.type_combo, self.font_family, 8, self.theme_name, self.colors)
        build_rtl_field_caption(
            body, "نوع شخص", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=1, sticky="e", padx=(8, 5), pady=3)
        self._add_entry_pair(body, 1, "کد ملی / شناسه ملی", "national_or_company_id", right=True, width=32)
        self._add_entry_pair(body, 1, "کد اقتصادی", "economic_code", right=False, width=28)
        self._add_entry_pair(body, 2, "شماره ثبت (ویژه حقوقی)", "registration_number", right=True, width=32)
        self._add_entry_pair(body, 3, "کد اختصاصی خودکار", "custom_code", right=True, width=18)
        self.registration_entry = self.entries["registration_number"]
        self.type_combo.bind("<<ComboboxSelected>>", self._party_type_changed)
        self._party_type_changed()
        role_host = tk.Frame(body, bg=self.colors["surface"])
        role_host.grid(row=2, column=0, columnspan=2, sticky="ew", padx=5, pady=3)
        for code, title in PARTY_ROLES.items():
            role_row, _check, _label = build_rtl_checkbox(
                role_host, title, self.role_vars[code], self.font_family,
                bg=self.colors["surface"], fg=self.colors["text"],
                selectcolor=self.colors["accent_soft"], font_size=8, bold=True,
                padx=3, pady=1, wraplength=220,
            )
            role_row.pack(side="right", padx=9)
        tk.Label(body, text="نقش طرف حساب — یک یا چند مورد", font=(self.font_family, 8, "bold"),
                 bg=self.colors["surface"], fg=self.colors["text"], anchor="e").grid(row=2, column=3, sticky="e", padx=(8, 5))

    def _party_type_changed(self, _event=None):
        """Keep company registration input unavailable for natural persons."""
        is_legal = self.type_var.get() == "حقوقی"
        try:
            if is_legal:
                self.registration_entry.configure(state="normal")
            else:
                self.registration_entry.configure(state="normal")
                self.registration_entry.delete(0, "end")
                self.registration_entry.configure(state="disabled")
        except tk.TclError:
            pass

    def _contact_section(self, parent):
        section = build_kodkhoda_section(parent, "۲. اطلاعات تماس",
                                         self.font_family, self.theme_name, padx=4, pady=2)
        body = section.content
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(2, weight=1)
        self._add_entry_pair(body, 0, "تلفن اصلی", "phone_primary", right=True)
        self._add_entry_pair(body, 0, "تلفن دوم", "phone_secondary", right=False)
        self._add_entry_pair(body, 1, "تلفن همراه", "mobile", right=True)
        self._add_entry_pair(body, 1, "رایانامه", "email", right=False, persian_input=False)
        bale_actions = tk.Frame(body, bg=self.colors["surface"])
        self.bale_actions_frame = bale_actions
        bale_actions.grid(row=2, column=0, columnspan=4, sticky="ew", padx=5, pady=(5, 2))
        # Sending arbitrary manual messages is intentionally removed from the
        # party form. Only the invitation workflows remain here.
        self.send_bale_button = None
        self.copy_bot_invitation_button = None
        if self.bale_module_licensed:
            self.copy_bot_invitation_button = build_kodkhoda_button(
                bale_actions, "دعوت به ربات اطلاع‌رسانی", self._copy_bot_invitation,
                self.font_family, self.theme_name,
            )
            self.copy_bot_invitation_button.pack(side="right", padx=(5, 0), pady=2)
        self.customer_club_bot_button = None
        if self.customer_club_licensed:
            self.customer_club_bot_button = build_kodkhoda_button(
                bale_actions, "دعوت به ربات باشگاه مشتریان", self._send_customer_club_bot_invitation,
                self.font_family, self.theme_name,
            )
            self.customer_club_bot_button.pack(side="right", padx=(5, 0), pady=2)
        self.bale_status_label = tk.Label(
            body, text="برای اتصال، دکمهٔ ربات موردنظر را بزنید؛ اتصال هر ربات مستقل است.",
            font=(self.font_family, 8), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="e",
        )
        self.bale_status_label.grid(row=3, column=0, columnspan=4, sticky="ew", padx=5, pady=(1, 4))

        # The central Almas OTP flow is independent from either optional customer bot.
        # Keep a visible request button so phone verification remains available even
        # when the business has not purchased either messaging add-on.
        self.otp_frame = tk.Frame(body, bg=self.colors["surface"])
        self.otp_frame.grid(row=4, column=0, columnspan=4, sticky="ew", padx=5, pady=(4, 1))
        tk.Label(
            self.otp_frame, text="رمز یک‌بارمصرف", font=(self.font_family, 8, "bold"),
            bg=self.colors["surface"], fg=self.colors["text"], anchor="e", justify="right",
        ).pack(side="right", padx=(4, 6), pady=3)
        self.otp_entry = tk.Entry(
            self.otp_frame, font=(self.font_family, 10), justify="right", relief="solid", bd=1,
            bg=self.colors["input"], fg=self.colors["text"], insertbackground=self.colors["navy"],
            highlightthickness=1, highlightbackground=self.colors["border"],
            highlightcolor=self.colors["accent"], width=14,
        )
        self.otp_entry.pack(side="right", padx=4, pady=3, ipady=3)
        bind_persian_input(self.otp_entry)
        _bind_live_persian_digits(self.otp_entry)
        self.otp_entry.bind("<KeyRelease>", lambda _event: self._refresh_otp_status(), add="+")
        self.otp_entry.bind("<<Paste>>", lambda _event: self.window.after_idle(self._refresh_otp_status), add="+")
        self.verify_otp_button = build_kodkhoda_button(
            self.otp_frame, "تأیید شماره", self._verify_phone_otp,
            self.font_family, self.theme_name,
        )
        self.verify_otp_button.pack(side="right", padx=(5, 2), pady=2)
        self.request_otp_button = build_kodkhoda_button(
            self.otp_frame, "دریافت کد تأیید", lambda: self._request_phone_otp_inline(None),
            self.font_family, self.theme_name,
        )
        self.request_otp_button.pack(side="right", padx=(5, 2), pady=2)
        self.otp_status_label = tk.Label(
            body, text="برای دریافت کد، دکمهٔ «دریافت کد تأیید» را بزنید. ارسال کد از مسیر مرکزی گروه تجاری الماس انجام می‌شود.",
            font=(self.font_family, 8), bg=self.colors["surface"], fg=self.colors["muted"],
            anchor="e", justify="right", wraplength=850,
        )
        self.otp_status_label.grid(row=5, column=0, columnspan=4, sticky="ew", padx=5, pady=(1, 4))
        self._otp_mobile_snapshot = normalize_phone(self.entries.get("mobile").get() if self.entries.get("mobile") else "")
        self.shahkar_button = None
        self.person_info_button = None
        self.identity_module_status = tk.Label(
            body, text="", font=(self.font_family, 8), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="e",
        )
        self.identity_module_status.grid(row=7, column=0, columnspan=4, sticky="ew", padx=5, pady=3)
        self.identity_actions_frame = None
        if self.bale_module_licensed:
            # Keep the buttons visible when Bale is licensed. If the identity
            # add-on is absent they are disabled with an explanatory status.
            self.identity_actions_frame = tk.Frame(body, bg=self.colors["surface"])
            self.identity_actions_frame.grid(row=6, column=0, columnspan=4, sticky="ew", padx=5, pady=(2, 6))
            self.shahkar_button = build_kodkhoda_button(
                self.identity_actions_frame, "تطبیق کد ملی و شماره موبایل", self._run_shahkar,
                self.font_family, self.theme_name,
            )
            self.shahkar_button.pack(side="right", padx=(5, 0))
            self.person_info_button = build_kodkhoda_button(
                self.identity_actions_frame, "استعلام اطلاعات هویتی", self._run_person_info,
                self.font_family, self.theme_name,
            )
            self.person_info_button.pack(side="right", padx=(5, 0))
        if not self.bale_module_licensed:
            for widget in (self.identity_module_status, self.identity_actions_frame):
                if widget is None:
                    continue
                try:
                    widget.grid_remove()
                except tk.TclError:
                    pass
        if not (self.bale_module_licensed or self.customer_club_licensed):
            # Hide only the optional per-business bot actions. Central Almas OTP
            # remains visible and available independently from these add-ons.
            for widget in (self.bale_actions_frame, self.bale_status_label):
                if widget is None:
                    continue
                try:
                    widget.grid_remove()
                except tk.TclError:
                    pass
        self.entries["mobile"].bind("<KeyRelease>", self._on_mobile_input_changed, add="+")
        self.entries["mobile"].bind("<FocusOut>", self._on_mobile_input_changed, add="+")
        self._refresh_bale_button()
        self._refresh_identity_controls()
        self._refresh_otp_status()

    def _identity_settings(self):
        # These are only optional Shahkar/person-information settings. Central
        # OTP policy is checked independently and cannot be disabled or rerouted
        # by these business-specific settings.
        if not self.bale_module_licensed or self.identity_verification_service is None:
            return {}
        try:
            return dict(self.identity_verification_service.get_settings() or {})
        except Exception:
            return {}

    def _current_mobile_is_verified(self):
        """Only the exact saved mobile with a successful OTP timestamp is verified."""
        mobile_widget = self.entries.get("mobile")
        mobile = normalize_phone(mobile_widget.get() if mobile_widget is not None else "")
        saved = self.party or {}
        stored_mobile = normalize_phone(saved.get("mobile"))
        return bool(saved.get("id") and saved.get("mobile_verified_at") and mobile and mobile == stored_mobile)

    # OTP is a central Almas/Safir service. It must not depend on, display, or
    # invite a customer installation's optional notification/club bot.

    def _persist_party_otp_channel(self, party_id=None):
        # The sender is fixed internally; the form does not expose a provider selector or send-code button.
        party_id = str(party_id or (self.party or {}).get("id") or "").strip()
        if not party_id or self.phone_verification_service is None:
            return False
        self.phone_verification_service.set_party_delivery_channel(
            party_id, "safir_gateway", actor=self.actor_user_id,
        )
        return True

    def _installed_license_tokens(self):
        return _read_installed_license_tokens(self.module_access_policy)

    def _refresh_identity_controls(self):
        if not self.bale_module_licensed:
            return
        settings = self._identity_settings()
        module_on = bool(settings.get("module_enabled"))
        if not self.identity_addon_licensed or self.identity_verification_service is None:
            message = "برای تطبیق کد ملی و شماره موبایل یا دریافت اطلاعات هویتی، مجوز افزونهٔ تأیید هویت لازم است."
            if hasattr(self, "identity_module_status"):
                self.identity_module_status.configure(text=message)
            for button in (self.shahkar_button, self.person_info_button):
                if button is not None:
                    try:
                        button.configure(state="disabled")
                    except tk.TclError:
                        pass
            return
        if hasattr(self, "identity_module_status"):
            if not module_on:
                message = "افزونهٔ استعلام هویتی خاموش است."
            else:
                active = []
                if settings.get("shahkar_enabled"):
                    active.append("تطبیق کد ملی و شماره موبایل")
                if settings.get("person_info_enabled"):
                    active.append("استعلام هویتی")
                message = "روش‌های فعال: {}".format("، ".join(active) if active else "هیچ‌کدام")
            self.identity_module_status.configure(text=message)
        mobile_valid = bool(normalize_phone(self.entries.get("mobile").get() if self.entries.get("mobile") else ""))
        national_widget = self.entries.get("national_or_company_id")
        national_code = str(national_widget.get() if national_widget is not None else
                            (self.party or {}).get("national_or_company_id") or "")
        shahkar_ok = bool(module_on and settings.get("shahkar_enabled") and settings.get("zohal_configured"))
        person_ok = bool(module_on and settings.get("person_info_enabled") and settings.get("zohal_configured")
                         and self.type_var.get() == "حقیقی")
        try:
            if self.shahkar_button is not None:
                self.shahkar_button.configure(state=("normal" if shahkar_ok and mobile_valid and national_code else "disabled"))
            if self.person_info_button is not None:
                self.person_info_button.configure(state=("normal" if person_ok and national_code else "disabled"))
        except tk.TclError:
            pass

    def _ensure_party_saved(self, require_mobile=True):
        payload = self._collect_payload()
        current_mobile = normalize_phone(payload.get("mobile"))
        if require_mobile and not current_mobile:
            messagebox.showwarning("شماره موبایل", "ابتدا شماره موبایل معتبر وارد کنید.", parent=self.window)
            return False
        current = self.party or {}
        needs_save = not current.get("id")
        for field in ("mobile", "national_or_company_id", "display_name", "party_type", "roles"):
            left = payload.get(field) or ( [] if field == "roles" else "" )
            right = current.get(field) or ( [] if field == "roles" else "" )
            if field == "mobile":
                left, right = normalize_phone(left), normalize_phone(right)
            elif field in ("national_or_company_id",):
                left = re.sub(r"\D", "", str(left))
                right = re.sub(r"\D", "", str(right))
            elif field == "roles":
                left, right = sorted(left), sorted(right)
            if left != right:
                needs_save = True
        if needs_save and not self._save(close_window=False):
            return False
        return bool(self.party and self.party.get("id"))

    def _ensure_party_saved_for_otp(self):
        return self._ensure_party_saved(require_mobile=True)

    def _continue_after_phone_verification(self, callback):
        """Request a code automatically when a bot action needs an unverified number."""
        if self._current_mobile_is_verified():
            callback()
            return True
        self._request_phone_otp_inline(callback)
        return False

    def _refresh_otp_status(self, _event=None):
        """Refresh the independent Almas OTP controls without requiring a Bale licence."""
        entry = getattr(self, "otp_entry", None)
        verify_button = getattr(self, "verify_otp_button", None)
        request_button = getattr(self, "request_otp_button", None)
        label = getattr(self, "otp_status_label", None)
        if entry is None or verify_button is None or label is None:
            return
        mobile_widget = self.entries.get("mobile")
        mobile = normalize_phone(mobile_widget.get() if mobile_widget is not None else "")
        from rasme_shared_core.persian_text import to_standard_digits
        code = "".join(ch for ch in to_standard_digits(entry.get()) if ch.isdigit())
        same_snapshot = bool(mobile and mobile == self._otp_mobile_snapshot)
        verified = self._current_mobile_is_verified()
        gateway_ready = bool(self.otp_gateway_client and self.otp_gateway_client.is_configured())
        service_ready = bool(self.phone_verification_service is not None and gateway_ready)
        network_allowed = bool(getattr(self, "otp_live_network_allowed", True))
        can_request = bool(
            network_allowed and service_ready and mobile and not verified
            and not self._otp_send_busy and not self._otp_verify_busy
        )
        can_verify = bool(
            network_allowed and service_ready and mobile and same_snapshot
            and self._otp_code_sent_for_mobile == mobile and len(code) == 6
            and not self._otp_send_busy and not self._otp_verify_busy
        )
        try:
            verify_button.configure(
                state=("normal" if can_verify else "disabled"),
                text=("در حال بررسی..." if self._otp_verify_busy else "تأیید شماره"),
            )
            if request_button is not None:
                request_button.configure(
                    state=("normal" if can_request else "disabled"),
                    text=("در حال ارسال..." if self._otp_send_busy else "دریافت کد تأیید"),
                )
            if verified:
                status = "شمارهٔ همراه این پرونده تأیید شده است."
            elif not mobile:
                status = "ابتدا شمارهٔ همراه معتبر وارد کنید."
            elif not network_allowed:
                status = "برای ارسال واقعی کد در محیط توسعه، برنامه را با RUN_RASME_BALE_LIVE_TEST.bat و پروفایل ایزوله اجرا کنید."
            elif self.phone_verification_service is None:
                status = "سرویس تأیید شماره در دسترس نیست."
            elif not gateway_ready:
                status = "سرویس مرکزی کد تأیید آماده نیست؛ تنظیمات اتصال را بررسی کنید."
            elif self._otp_send_busy:
                status = "در حال درخواست کد تأیید از مسیر مرکزی گروه تجاری الماس..."
            elif self._otp_verify_busy:
                status = "در حال بررسی کد واردشده..."
            elif self._otp_code_sent_for_mobile != mobile or not same_snapshot:
                status = "برای ارسال کد، «دریافت کد تأیید» را بزنید؛ این کار به مجوز ربات اختصاصی فروشگاه وابسته نیست."
            else:
                status = "کد ۶ رقمی ارسال شده را وارد کنید و «تأیید شماره» را بزنید."
            label.configure(
                text=status,
                fg=self.colors["accent"] if (verified or (mobile and self._otp_code_sent_for_mobile == mobile)) else self.colors["muted"],
            )
        except tk.TclError:
            pass

    def _request_phone_otp_inline(self, callback=None):
        """Request the central Almas OTP, optionally continuing a licensed bot-invitation action."""
        if self._otp_send_busy or self._otp_verify_busy:
            if callable(callback):
                self._otp_pending_callback = callback
            return False
        if not getattr(self, "otp_live_network_allowed", True):
            self._refresh_otp_status()
            messagebox.showinfo(
                "کد تأیید مرکزی",
                "ارسال واقعی در پیش‌نمایش عادی توسعه غیرفعال است. برای آزمون کنترل‌شده، "
                "برنامه را با RUN_RASME_BALE_LIVE_TEST.bat و پروفایل آزمایشی اجرا کنید.",
                parent=self.window,
            )
            return False
        if self.phone_verification_service is None or not self.otp_gateway_client.is_configured():
            self._refresh_otp_status()
            messagebox.showwarning(
                "تأیید شماره", "سرویس امن درخواست رمز آماده نیست؛ تنظیمات اتصال را بررسی کنید.", parent=self.window,
            )
            return False
        if not self._ensure_party_saved(require_mobile=True):
            return False
        mobile = normalize_phone(self.entries.get("mobile").get() if self.entries.get("mobile") else "")
        if not mobile:
            self._refresh_otp_status()
            return False
        if self._current_mobile_is_verified():
            if callable(callback):
                callback()
            return True
        try:
            self._persist_party_otp_channel((self.party or {}).get("id"))
        except Exception as exc:
            if self.otp_status_label is not None:
                self.otp_status_label.configure(text="ثبت درخواست تأیید شماره ناموفق بود: {}".format(exc), fg=self.colors["danger"])
            return False
        self._otp_mobile_snapshot = mobile
        self._otp_pending_callback = callback
        self._otp_send_busy = True
        self._refresh_otp_status()

        def work():
            verification = self.phone_verification_service
            if getattr(verification, "direct_safir_sender", False):
                def sender(party_id, normalized_phone, otp_code, challenge_id, actor):
                    # All installations and counterparties use only the central
                    # Almas/Safir sender. Optional business bots are unrelated.
                    return self.otp_gateway_client.request_otp(
                        normalized_phone, request_id=challenge_id, license_tokens=[], code=otp_code,
                    )
            else:
                def sender(party_id, normalized_phone, challenge_id, actor):
                    return self.otp_gateway_client.request_otp(
                        normalized_phone, request_id=challenge_id,
                        license_tokens=self._installed_license_tokens(),
                    )
            return verification.send_code(
                self.party["id"], mobile, actor=self.actor_user_id,
                provider="safir_gateway", provider_settings={}, provider_sender=sender,
            )

        def done(value, error):
            self._otp_send_busy = False
            if error is not None:
                self._otp_code_sent_for_mobile = ""
                self._refresh_otp_status()
                if self.otp_status_label is not None:
                    self.otp_status_label.configure(text="درخواست رمز انجام نشد: {}".format(error), fg=self.colors["danger"])
                return
            self._otp_code_sent_for_mobile = mobile
            if self.otp_entry is not None:
                try:
                    self.otp_entry.delete(0, "end")
                    self.otp_entry.focus_set()
                except tk.TclError:
                    pass
            result = dict(value or {})
            if result.get("status") == "queued":
                label = "درخواست رمز در صف امن قرار گرفت؛ پس از دریافت پیام، کد را وارد کنید."
            else:
                label = "درخواست رمز پذیرفته شد؛ کد ۶ رقمی را وارد کنید. اعتبار رمز ۵ دقیقه است."
            if self.otp_status_label is not None:
                self.otp_status_label.configure(text=label, fg=self.colors["accent"])
            self._refresh_otp_status()

        self._run_async_operation(work, done, thread_name="RasmePartyOtpRequest")
        return False

    def _verify_phone_otp(self):
        if self._otp_send_busy or self._otp_verify_busy:
            return
        if not getattr(self, "otp_live_network_allowed", True):
            self._refresh_otp_status()
            messagebox.showinfo(
                "کد تأیید مرکزی",
                "تأیید واقعی در پیش‌نمایش عادی توسعه غیرفعال است. برای آزمون کنترل‌شده، "
                "برنامه را با RUN_RASME_BALE_LIVE_TEST.bat و پروفایل آزمایشی اجرا کنید.",
                parent=self.window,
            )
            return
        if self.phone_verification_service is None:
            messagebox.showwarning("تأیید شماره", "سرویس تأیید شماره در دسترس نیست.", parent=self.window)
            return
        if not self._ensure_party_saved_for_otp():
            return
        mobile = normalize_phone(self.entries.get("mobile").get() if self.entries.get("mobile") else "")
        if not mobile or mobile != self._otp_mobile_snapshot or self._otp_code_sent_for_mobile != mobile:
            if self.otp_status_label is not None:
                self.otp_status_label.configure(text="ابتدا از دکمهٔ دعوت، درخواست رمز را انجام دهید.", fg=self.colors["danger"])
            return
        from rasme_shared_core.persian_text import to_standard_digits
        code = "".join(ch for ch in to_standard_digits(self.otp_entry.get()) if ch.isdigit()) if self.otp_entry is not None else ""
        if len(code) != 6:
            self._refresh_otp_status()
            if self.otp_status_label is not None:
                self.otp_status_label.configure(text="کد تأیید باید ۶ رقم باشد.", fg=self.colors["danger"])
            return
        self._otp_verify_busy = True
        self._refresh_otp_status()

        def work():
            verification = self.phone_verification_service
            if getattr(verification, "direct_safir_sender", False):
                return verification.verify_code(self.party["id"], mobile, code)
            def verifier(normalized_phone, submitted_code, challenge_id):
                return self.otp_gateway_client.verify_otp(
                    normalized_phone, submitted_code, request_id=challenge_id,
                    license_tokens=self._installed_license_tokens(),
                )
            return verification.verify_code(
                self.party["id"], mobile, code, provider_verifier=verifier,
            )

        def done(result, error):
            self._otp_verify_busy = False
            if error is not None:
                self._refresh_otp_status()
                if self.otp_status_label is not None:
                    self.otp_status_label.configure(text="تأیید شماره انجام نشد: {}".format(error), fg=self.colors["danger"])
                return
            try:
                updated = self.service.mark_mobile_verified(
                    self.party["id"], result["phone"], result["verified_at"],
                    actor_user_id=self.actor_user_id,
                )
            except (PhoneVerificationError, PartyValidationError) as exc:
                self._refresh_otp_status()
                if self.otp_status_label is not None:
                    self.otp_status_label.configure(text="ثبت تأیید شماره انجام نشد: {}".format(exc), fg=self.colors["danger"])
                return
            except Exception as exc:
                self._refresh_otp_status()
                if self.otp_status_label is not None:
                    self.otp_status_label.configure(text="ثبت نتیجهٔ تأیید ناموفق بود: {}".format(exc), fg=self.colors["danger"])
                return
            self.party = dict(updated or self.party)
            callback = self._otp_pending_callback
            self._otp_pending_callback = None
            self._otp_code_sent_for_mobile = ""
            if self.otp_entry is not None:
                try:
                    self.otp_entry.delete(0, "end")
                except tk.TclError:
                    pass
            if self.on_saved:
                self.on_saved()
            if self.otp_status_label is not None:
                self.otp_status_label.configure(text="شمارهٔ همراه با موفقیت تأیید شد.", fg=self.colors["accent"])
            self._refresh_bale_button()
            self._refresh_otp_status()
            if callable(callback):
                try:
                    self.window.after(0, callback)
                except tk.TclError:
                    pass

        self._run_async_operation(work, done, thread_name="RasmePartyOtpVerification")

    def _run_async_operation(self, work, on_done, thread_name="RasmePartyBackgroundOperation"):
        """Run an inquiry off the UI thread and safely deliver its result to Tk."""
        result = {}
        worker = threading.Thread(
            target=lambda: _capture_result(result, work), daemon=True, name=thread_name,
        )
        worker.start()
        def poll():
            try:
                if not self.window.winfo_exists():
                    return
                if worker.is_alive():
                    self.window.after(100, poll)
                    return
                on_done(result.get("value"), result.get("error"))
            except tk.TclError:
                return
        self.window.after(100, poll)

    def _run_shahkar(self):
        if not self._ensure_party_saved_for_otp():
            return
        if self.identity_verification_service is None or not self.identity_addon_licensed:
            messagebox.showwarning("تطبیق کد ملی و شماره موبایل", "مجوز افزونهٔ تأیید هویت فعال نیست.", parent=self.window)
            return
        party = dict(self.party or {})
        mobile = self.entries["mobile"].get()
        national = party.get("national_or_company_id") or self.entries.get("national_or_company_id").get()
        self.shahkar_button.configure(state="disabled", text="در حال استعلام...")
        def work():
            return self.identity_verification_service.verify_shahkar(
                party["id"], mobile, national, is_company=(self.type_var.get() == "حقوقی"),
                actor_user_id=self.actor_user_id,
            )
        def done(value, error):
            try:
                self.shahkar_button.configure(text="تطبیق کد ملی و شماره موبایل")
            except tk.TclError:
                return
            self._refresh_identity_controls()
            if error is not None:
                messagebox.showerror("نتیجهٔ تطبیق کد ملی و شماره موبایل", str(error), parent=self.window)
                return
            tracking = rtl_isolated_text_run(value.get("track_id", ""))
            if value.get("matched"):
                result_text = rtl_text_run("شماره موبایل با کد ملی ثبت‌شده مطابقت دارد.")
                result_text += "\n" + rtl_text_run("کد پیگیری") + " " + tracking
                messagebox.showinfo("نتیجهٔ تطبیق کد ملی و شماره موبایل", result_text, parent=self.window)
            else:
                result_text = rtl_text_run("شماره موبایل با کد ملی ثبت‌شده مطابقت ندارد.")
                result_text += "\n" + rtl_text_run("کد پیگیری") + " " + tracking
                messagebox.showwarning("نتیجهٔ تطبیق کد ملی و شماره موبایل", result_text, parent=self.window)
        self._run_async_operation(work, done, thread_name="RasmeIdentityInquiry")

    def _run_person_info(self):
        if not self._ensure_party_saved(require_mobile=False):
            return
        if self.identity_verification_service is None or not self.identity_addon_licensed:
            messagebox.showwarning("استعلام هویتی", "مجوز افزونهٔ تأیید هویت فعال نیست.", parent=self.window)
            return
        national = str((self.party or {}).get("national_or_company_id") or "")
        birth_date = simpledialog.askstring(
            "استعلام اطلاعات هویتی", "تاریخ تولد را با قالب شمسی سال/ماه/روز وارد کنید",
            parent=self.window,
        )
        if not birth_date:
            return
        self.person_info_button.configure(state="disabled", text="در حال استعلام...")
        def work():
            return self.identity_verification_service.inquire_person(
                self.party["id"], national, birth_date, actor_user_id=self.actor_user_id,
            )
        def done(value, error):
            try:
                self.person_info_button.configure(text="استعلام اطلاعات هویتی")
            except tk.TclError:
                return
            self._refresh_identity_controls()
            if error is not None:
                messagebox.showerror("استعلام اطلاعات هویتی", str(error), parent=self.window)
                return
            lines = [rtl_text_run("استعلام با موفقیت انجام شد.")]
            full_name = " ".join(part for part in (value.get("first_name"), value.get("last_name")) if part)
            if full_name:
                lines.append(rtl_text_run("نام ثبت‌شده") + " " + rtl_isolated_text_run(full_name))
            if value.get("father_name"):
                lines.append(rtl_text_run("نام پدر") + " " + rtl_isolated_text_run(value.get("father_name")))
            alive = value.get("alive")
            if alive is not None:
                lines.append(rtl_text_run("وضعیت حیات") + " " + rtl_text_run(
                    "در قید حیات" if alive is True else "تأیید نشده / متوفی"
                ))
            lines.append(rtl_text_run("کد پیگیری") + " " + rtl_isolated_text_run(value.get("track_id", "")))
            messagebox.showinfo("نتیجه استعلام هویتی", "\n".join(lines), parent=self.window)
        self._run_async_operation(work, done, thread_name="RasmeIdentityInquiry")

    def _on_mobile_input_changed(self, _event=None):
        """Changing the mobile invalidates any pending code and prior verification match."""
        mobile = normalize_phone(self.entries.get("mobile").get() if self.entries.get("mobile") else "")
        if mobile != getattr(self, "_otp_mobile_snapshot", ""):
            self._otp_mobile_snapshot = mobile
            self._otp_code_sent_for_mobile = ""
            self._otp_pending_callback = None
            if self.otp_entry is not None:
                try:
                    self.otp_entry.delete(0, "end")
                except tk.TclError:
                    pass
        self._refresh_bale_button()
        self._refresh_otp_status()

    def _refresh_bale_button(self, _event=None):
        """Enable optional bot actions independently from the central OTP controls."""
        mobile = normalize_phone(self.entries.get("mobile").get() if self.entries.get("mobile") else "")
        base_enabled = bool(self.bale_module_licensed and mobile and self.messaging_service is not None)
        if getattr(self, "send_bale_button", None) is not None:
            self.send_bale_button.configure(state=("normal" if base_enabled else "disabled"))
        if getattr(self, "copy_bot_invitation_button", None) is not None:
            self.copy_bot_invitation_button.configure(state=("normal" if base_enabled else "disabled"))
        if hasattr(self, "bale_status_label"):
            if not mobile:
                status = "برای دعوت به هر ربات، شمارهٔ همراه معتبر وارد کنید."
            elif not self.bale_module_licensed and self.customer_club_licensed:
                club_settings = self._customer_club_bot_public_settings()
                if not club_settings.get("active"):
                    status = self._customer_club_bot_readiness_message(club_settings)
                else:
                    status = "اتصال ربات باشگاه از دکمهٔ مستقل انجام می‌شود؛ اتصال هر ربات جداست."
            elif not self.bale_module_licensed:
                status = "مجوز ماژول پیام‌رسان اطلاع‌رسانی برای این نصب فعال نیست."
            elif self.messaging_service is None:
                status = "سرویس ربات اطلاع‌رسانی در این نشست در دسترس نیست."
            else:
                status = "برای اتصال، دکمهٔ ربات موردنظر را بزنید؛ اتصال هر ربات مستقل است."
                if self.customer_club_licensed:
                    club_settings = self._customer_club_bot_public_settings()
                    if not club_settings.get("active"):
                        status += "  " + self._customer_club_bot_readiness_message(club_settings)
            self.bale_status_label.configure(text=status)
        self._refresh_identity_controls()
        self._refresh_customer_club_bot_button()
        self._refresh_otp_status()

    def _customer_club_bot_public_settings(self):
        runtime = getattr(self, "customer_club_bot_runtime", None)
        getter = getattr(runtime, "public_settings", None) if runtime is not None else None
        if not callable(getter):
            return {"enabled": False, "has_token": False, "bot_username": "", "active": False}
        try:
            return dict(getter() or {})
        except Exception:
            return {"enabled": False, "has_token": False, "bot_username": "", "active": False}

    def _customer_club_bot_readiness_message(self, settings=None):
        """Explain what prevents club invitations without silently disabling the button."""
        settings = dict(settings or self._customer_club_bot_public_settings())
        if not self.customer_club_licensed:
            return "مجوز باشگاه مشتریان برای این نصب فعال نیست."
        if self.customer_club_messaging_service is None:
            return "سرویس مستقل ربات باشگاه در دسترس نیست؛ برنامه را ببندید و دوباره باز کنید."
        if not settings.get("has_token"):
            return "ابتدا توکن ربات باشگاه را در تنظیمات ربات مشتریان ثبت کنید."
        if not settings.get("bot_id") or not settings.get("bot_username"):
            return "توکن ربات باشگاه هنوز با «بررسی اتصال و مشخصات ربات» تأیید نشده است."
        if not settings.get("enabled"):
            return "در تنظیمات ربات باشگاه، گزینهٔ «فعال‌بودن ماژول» را روشن و تنظیمات را ذخیره کنید."
        if not settings.get("write_allowed", True):
            return "مجوز اجرای عملیات ربات باشگاه برای این نصب فعال نیست."
        if not settings.get("active"):
            return "ربات باشگاه هنوز آماده نیست؛ تنظیمات و مجوز ماژول را بررسی کنید."
        return "ربات باشگاه آمادهٔ ارسال دعوت است."

    def _refresh_customer_club_bot_button(self):
        button = getattr(self, "customer_club_bot_button", None)
        if button is None:
            return
        mobile = normalize_phone(self.entries.get("mobile").get() if self.entries.get("mobile") else "")
        # Keep the action clickable when the club module is licensed and a phone exists;
        # its handler shows a precise prerequisite message if bot setup is incomplete.
        enabled = bool(self.customer_club_licensed and mobile)
        button.configure(state=("normal" if enabled else "disabled"))

    def _copy_bot_invitation(self):
        """Send the business-specific bot invite only after central OTP verified the current mobile."""
        if not self.bale_module_licensed:
            messagebox.showwarning("ماژول پیام‌رسان", "ماژول ربات اطلاع‌رسانی برای این نصب فعال نیست.", parent=self.window)
            return
        if not self._current_mobile_is_verified():
            self._continue_after_phone_verification(self._copy_bot_invitation)
            return
        if not self.party or not self.party.get("id"):
            messagebox.showwarning(
                "ابتدا ذخیره کنید", "برای صدور کد دعوت امن، ابتدا اطلاعات طرف حساب را ذخیره کنید.",
                parent=self.window,
            )
            return
        payload = self._collect_payload_with_id()
        try:
            outcome = share_or_copy_bot_invitation(
                payload, self.messaging_service, actor=self.actor_user_id,
                clipboard_owner=self.window, gateway_client=self.otp_gateway_client,
                license_tokens=self._installed_license_tokens(),
                phone_verification_service=self.phone_verification_service,
                customer_club_messaging_service=self.customer_club_messaging_service,
                customer_club_bot_settings=self._customer_club_bot_public_settings(),
                customer_club_licensed=self.customer_club_licensed,
            )
        except Exception as exc:
            messagebox.showerror("دعوت‌نامه بله", str(exc), parent=self.window)
            return
        name = normalize_persian_display(payload.get("display_name") or "مشتری")
        if outcome["status"] == "safir_sent":
            messagebox.showinfo(
                "دعوت‌نامه ارسال شد",
                "دعوت‌نامهٔ «{}» از طریق سفیر به شمارهٔ ثبت‌شده ارسال شد.\n\n"
                "هر کد اتصال ۱۰ دقیقه اعتبار دارد؛ برای اتصال به دو ربات، کد هر ربات را فقط در همان ربات بفرستید. "
                "پذیرش سرویس تضمین تحویل/خواندن پیام نیست.".format(name),
                parent=self.window,
            )
        elif outcome["status"] == "sent":
            messagebox.showinfo(
                "دعوت‌نامه ارسال شد",
                "دعوت به گفت‌وگوی بلهٔ «{}» فرستاده شد؛ این شماره قبلاً به همین پرونده وصل شده است.".format(name),
                parent=self.window,
            )
        elif outcome["status"] == "queued":
            messagebox.showinfo(
                "دعوت‌نامه در صف ارسال",
                "متن دعوت برای «{}» در صف بله قرار گرفت؛ این وضعیت به معنی تأیید تحویل پیام به گوشی نیست.".format(name),
                parent=self.window,
            )
        elif outcome["status"] == "copied_with_send_error":
            messagebox.showwarning(
                "ارسال مستقیم انجام نشد",
                "ارسال از طریق سفیر تأیید نشد؛ متن دعوت و کد یک‌بارمصرف کپی شد. آن را فقط به شمارهٔ ثبت‌شده بفرستید.\n\n"
                "خطا: {}\nاتصال فقط پس از تطبیق دقیق شماره انجام می‌شود.".format(outcome.get("error") or "وضعیت ارسال نامشخص"),
                parent=self.window,
            )
        else:
            messagebox.showinfo(
                "متن دعوت آماده است",
                "متن دعوت کپی شد. برای اتصال، مخاطب باید کد رو داخل ربات بفرسته و شمارهٔ خودش رو به اشتراک بذاره؛ اگه شماره با شمارهٔ ثبت‌شده یکی نباشه، اتصال رد می‌شه.",
                parent=self.window,
            )

    def _send_customer_club_bot_invitation(self):
        """Invite this party to the independently configured customer-club bot."""
        if not self.customer_club_licensed:
            messagebox.showwarning("ربات باشگاه مشتریان", "ماژول باشگاه مشتریان برای این نصب فعال نیست.", parent=self.window)
            return
        settings = self._customer_club_bot_public_settings()
        if not settings.get("active") or self.customer_club_messaging_service is None:
            messagebox.showwarning(
                "ربات باشگاه آماده نیست", self._customer_club_bot_readiness_message(settings),
                parent=self.window,
            )
            return
        if not self._current_mobile_is_verified():
            self._continue_after_phone_verification(self._send_customer_club_bot_invitation)
            return
        if not self.party or not self.party.get("id"):
            messagebox.showwarning("ابتدا ذخیره کن", "برای دعوت مستقل، ابتدا اطلاعات طرف‌حساب را ذخیره کن.", parent=self.window)
            return
        try:
            outcome = share_or_copy_customer_club_bot_invitation(
                self._collect_payload_with_id(), self.customer_club_messaging_service, settings,
                actor=self.actor_user_id, clipboard_owner=self.window,
                gateway_client=self.otp_gateway_client, license_tokens=self._installed_license_tokens(),
                phone_verification_service=self.phone_verification_service,
            )
        except Exception as exc:
            messagebox.showerror("دعوت به ربات باشگاه مشتریان", str(exc), parent=self.window)
            return
        name = normalize_persian_display((self.party or {}).get("display_name") or "مشتری")
        if outcome.get("status") == "safir_sent":
            messagebox.showinfo(
                "دعوت‌نامهٔ باشگاه ارسال شد",
                "دعوت مستقل ربات باشگاه مشتریان برای «{}» از طریق سفیر ارسال شد. کد فقط ۱۰ دقیقه اعتبار دارد.".format(name),
                parent=self.window,
            )
        else:
            messagebox.showwarning(
                "متن دعوت آماده شد",
                "ارسال خودکار دعوت انجام نشد؛ متن و کد مستقل ربات باشگاه کپی شد تا فقط به شمارهٔ تأییدشده ارسال شود.\n\nخطا: {}".format(
                    outcome.get("error") or "سرویس ارسال آماده نبود"),
                parent=self.window,
            )

    def _send_bale_message(self):
        if not self.bale_module_licensed:
            messagebox.showwarning("ارسال به بله", "ماژول بله برای این نصب فعال نیست.", parent=self.window)
            return
        if not self._current_mobile_is_verified():
            self._continue_after_phone_verification(self._send_bale_message)
            return
        if self.messaging_service is None:
            messagebox.showwarning("ارسال به بله", "سرویس بله در دسترس نیست.", parent=self.window)
            return
        payload = self._collect_payload()
        if not normalize_phone(payload.get("mobile")):
            messagebox.showwarning("شماره موبایل", "ابتدا شمارهٔ موبایل معتبر وارد کنید.", parent=self.window)
            return
        if (not self.party or
                normalize_phone((self.party or {}).get("mobile")) != normalize_phone(payload.get("mobile"))):
            if not ask_yes_no(
                "ذخیره طرف حساب", "برای ارسال امن پیام، ابتدا باید شماره موبایل و اطلاعات طرف حساب ذخیره شود. اکنون ذخیره شود؟",
                parent=self.window,
            ):
                return
            if not self._save(close_window=False):
                return
        message = simpledialog.askstring(
            "ارسال پیام به بله", "متن پیام یا لینک موردنظر را وارد کنید:",
            parent=self.window,
        )
        if message is None or not str(message).strip():
            return
        try:
            result = self.messaging_service.send_manual_message_to_party(
                self._collect_payload_with_id(), message, actor=self.actor_user_id,
            )
        except Exception as exc:
            messagebox.showerror("ارسال ناموفق", str(exc), parent=self.window)
            return
        messagebox.showinfo(
            "ارسال به بله", "پیام / لینک با موفقیت به بله ارسال شد.\nشماره: {}".format(
                normalize_persian_display(result.get("phone", ""))), parent=self.window,
        )

    def _collect_payload_with_id(self):
        payload = self._collect_payload()
        if self.party and self.party.get("id"):
            payload["id"] = self.party["id"]
            payload["mobile_verified_at"] = self.party.get("mobile_verified_at") or ""
        return payload

    def _address_section(self, parent):
        section = build_kodkhoda_section(parent, "۳. نشانی و توضیحات",
                                         self.font_family, self.theme_name, padx=4, pady=2)
        body = section.content
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(2, weight=1)
        self._add_entry_pair(body, 0, "استان", "province", right=True)
        self._add_entry_pair(body, 0, "شهر", "city", right=False)
        self._add_entry_pair(body, 1, "کد پستی", "postal_code", right=True)
        self._add_text_pair(body, 2, "نشانی کامل", "address", height=2)
        self._add_text_pair(body, 3, "توضیحات", "notes", height=2)

    def _initial_value(self, key):
        if not self.party:
            return ""
        return self.party.get(key, "") or ""

    def _add_entry_pair(self, parent, row, label_text, key, right=True,
                        required=False, width=26, persian_input=True):
        entry = tk.Entry(
            parent, font=(self.font_family, 9), justify="right",
            relief="solid", bd=1, bg=self.colors["input"], fg=self.colors["text"],
            insertbackground=self.colors["navy"], highlightthickness=1,
            highlightbackground=self.colors["border"], highlightcolor=self.colors["accent"],
            width=width,
        )
        value = self._initial_value(key)
        if value:
            entry.insert(0, normalize_persian_display(value, convert_digits=key != "email"))
        if persian_input and key != "custom_code":
            bind_persian_input(entry, convert_digits=(key != "email"))
            _bind_live_persian_digits(entry, enabled=(key != "email"))
        if key == "custom_code":
            # Display-only. The service allocates this code on save and ignores
            # any code sent by stale forms or direct callers.
            entry.configure(state="readonly")
        self.entries[key] = entry
        if right:
            entry.grid(row=row, column=2, sticky="ew", padx=(5, 3), pady=3, ipady=4)
            label_column = 3
        else:
            entry.grid(row=row, column=0, sticky="ew", padx=(5, 3), pady=3, ipady=4)
            label_column = 1
        caption_text = label_text
        if required:
            if caption_text.rstrip().endswith(")"):
                opening = caption_text.rfind("(")
                if opening >= 0:
                    caption_text = caption_text[:opening].rstrip() + " * " + caption_text[opening:]
                else:
                    caption_text += " *"
            else:
                caption_text += " *"
        build_rtl_field_caption(
            parent, caption_text, self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(
            row=row, column=label_column, sticky="e", padx=(8, 5), pady=3
        )

    def _add_text_pair(self, parent, row, label_text, key, height=3):
        text = tk.Text(
            parent, height=height, font=(self.font_family, 9),
            bg=self.colors["input"], fg=self.colors["text"],
            relief="solid", bd=1, wrap="word", insertbackground=self.colors["navy"],
            highlightthickness=1, highlightbackground=self.colors["border"],
            highlightcolor=self.colors["accent"],
        )
        text.tag_configure("rtl", justify="right")
        value = self._initial_value(key)
        if value:
            text.insert("1.0", normalize_persian_display(value))
        text.tag_add("rtl", "1.0", "end")
        bind_persian_input(text)
        _bind_live_persian_digits(text)
        self.text_widgets[key] = text
        text.grid(row=row, column=0, columnspan=3, sticky="ew", padx=5, pady=3)
        build_rtl_field_caption(
            parent, label_text, self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(
            row=row, column=3, sticky="ne", padx=(8, 5), pady=3
        )
        text.bind("<KeyRelease>", lambda _event, widget=text: widget.tag_add("rtl", "1.0", "end"), add="+")

    def _collect_payload(self):
        payload = {key: widget.get() for key, widget in self.entries.items()}
        for key, widget in self.text_widgets.items():
            payload[key] = widget.get("1.0", "end-1c")
        payload.update({"party_type": self.type_var.get(),
                        "roles": [code for code, variable in self.role_vars.items() if variable.get()]})
        return payload

    def _save(self, close_window=True):
        saved_record = None
        try:
            payload = self._collect_payload()
            if self.party:
                saved_record = self.service.update_party(self.actor_user_id, self.party["id"], payload)
                notice = "اطلاعات شخص با موفقیت ویرایش شد."
            else:
                saved_record = self.service.create_party(self.actor_user_id, payload)
                notice = "شخص جدید با موفقیت ثبت شد."
        except PartyValidationError as exc:
            messagebox.showwarning("بررسی اطلاعات", str(exc), parent=self.window)
            return False
        except Exception as exc:
            messagebox.showerror("خطا در ذخیره اطلاعات", str(exc), parent=self.window)
            return False
        if self.on_saved:
            self.on_saved()
        if close_window:
            messagebox.showinfo("ثبت اطلاعات", notice, parent=self.window)
            self.window.destroy()
            if self.on_saved_record and saved_record:
                self.on_saved_record(saved_record)
        else:
            self.party = dict(saved_record or {})
            self.window.title("ویرایش طرف حساب")
            code_entry = self.entries.get("custom_code")
            if code_entry is not None:
                try:
                    code_entry.configure(state="normal")
                    code_entry.delete(0, "end")
                    code_entry.insert(0, to_persian_digits(str(self.party.get("custom_code") or "")))
                    code_entry.configure(state="readonly")
                except tk.TclError:
                    pass
            self._otp_mobile_snapshot = normalize_phone(self.entries.get("mobile").get() if self.entries.get("mobile") else "")
            self._refresh_bale_button()
            self._refresh_otp_status()
            messagebox.showinfo("ثبت اطلاعات", notice + " اکنون می‌توانید اتصال ربات موردنظر را مدیریت کنید.", parent=self.window)
        return True



def _capture_result(container, work):
    try:
        container["value"] = work()
    except Exception as exc:
        container["error"] = exc


def _bind_live_persian_digits(widget, enabled=True):
    """Convert newly inserted digits without replacing the active text buffer."""
    if not enabled:
        return widget
    return bind_stable_persian_input(
        widget, convert_digits=True, normalize_letters=False,
    )
