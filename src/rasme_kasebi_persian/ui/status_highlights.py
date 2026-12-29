"""Shared status colors for operational and financial registers."""

import tkinter as tk


STATUS_TAG_STYLES = {
    # Deliberately more saturated than the former almost-white tints. The
    # status should be immediately distinguishable in a complete register row.
    "rk_status_confirmed": {"background": "#A9E3B8", "foreground": "#104B27"},
    "rk_status_cancelled": {"background": "#EEA9B7", "foreground": "#76172B"},
    "rk_status_draft": {"background": "#FFD36B", "foreground": "#624000"},
    "rk_status_attention": {"background": "#F5C27A", "foreground": "#6A3500"},
    "rk_status_deleted": {"background": "#D5DDE6", "foreground": "#263445"},
}


def lifecycle_status_tag(status):
    """Return a consistent row tag for confirmed, cancelled and draft-like records."""
    value = str(status or "").strip().replace(chr(0x064A), "ی").replace(chr(0x0643), "ک")
    # Normalize half-spaces, whitespace, Arabic/Persian variants and common
    # legacy spellings so a status coming from an older database still gets
    # the same row treatment in every operational register.
    normalized = "".join(
        char for char in value
        if not char.isspace() and char not in ("\u200c", "\u200e", "\u200f", "ـ", ":", "：")
    )
    if normalized in (
        "تأییدشده", "تاییدشده", "تأیید", "تایید", "قطعی", "قطعیشده", "ثبتقطعی",
        "تبدیلشده", "تبدیلشدهبهفاکتور", "تکمیلشده", "نهایی", "نهاییشده",
        "confirmed", "posted", "approved", "finalized",
    ):
        return "rk_status_confirmed"
    if normalized in (
        "لغوشده", "باطل", "باطلشده", "ابطال", "ابطالشده", "کنسلشده",
        "لغوشدهبهصورتقطعی", "cancelled", "canceled", "void", "voided",
    ):
        return "rk_status_cancelled"
    if normalized in ("حذفشده", "حذف", "deleted"):
        return "rk_status_deleted"
    if normalized in (
        "پیشنویس", "صادرشده", "تأییدنشده", "تاییدنشده", "درانتظارتأیید",
        "درانتظارتایید", "درانتظارثبت", "درانتظاربررسی", "منتظرتأیید",
        "منتظرتایید", "ثبتنشده", "تکمیلنشده", "draft", "issued", "pending", "unconfirmed",
    ):
        return "rk_status_draft"
    if normalized in ("نیازمندرسیدگی", "درحالتثبت", "درحالابطال", "درحالجبران", "نیازمندبازیابی"):
        return "rk_status_attention"
    return ""



def lifecycle_document_row_tags(status, inventory_sync_status=""):
    """Return the lifecycle fill for a document row.

    Inventory synchronization is a separate operational flag. It must remain
    in its own column and must never replace the document's confirmed/cancelled/
    draft color across the entire row.
    """
    tag = lifecycle_status_tag(status)
    return (tag,) if tag else ()


def inventory_sync_display(value, last_error=""):
    """Show legacy and current sync states consistently across all registers."""
    text = str(value or "").strip()
    compact = "".join(ch for ch in text if not ch.isspace() and ch not in ("\u200c", "\u200e", "\u200f", "：", ":"))
    folded = compact.casefold()
    # A missing outbox event is not a real pending queue item. Check explicit
    # review states before the broader "در انتظار ثبت" matcher, otherwise the
    # label looks like an active queue even though no event exists to process.
    if "نیازمندبررسی" in compact or "نیازمندرسیدگی" in compact:
        return "خطای ثبت موجودی" if str(last_error or "").strip() else "وضعیت ثبت نامشخص"
    pending = (
        "درانتظارثبت" in compact or "منتظرثبت" in compact or "درصفثبت" in compact
        or folded == "pending" or folded.startswith("pending(")
    )
    if pending:
        return "خطای ثبت موجودی" if str(last_error or "").strip() else "در صف ثبت"
    return text


def build_lifecycle_status_legend(parent, font_family="Vazirmatn", background="#E7EEF5"):
    """Build a compact RTL legend for lifecycle-colored document registers."""
    host = tk.Frame(parent, bg=background)
    items = (
        ("تأییدشده / قطعی", STATUS_TAG_STYLES["rk_status_confirmed"]),
        ("لغوشده / باطل", STATUS_TAG_STYLES["rk_status_cancelled"]),
        ("پیش‌نویس / صادرشده / تأییدنشده", STATUS_TAG_STYLES["rk_status_draft"]),
    )
    for caption, style in items:
        chip = tk.Label(
            host, text=caption, bg=style["background"], fg=style["foreground"],
            font=(font_family, 8, "bold"), relief="solid", bd=1,
            padx=7, pady=2, anchor="e",
        )
        chip.pack(side="right", padx=3, pady=1)
    return host

def configure_lifecycle_status_tags(tree):
    """Install consistent soft status colors on a ttk.Treeview."""
    for tag, options in STATUS_TAG_STYLES.items():
        tree.tag_configure(tag, **options)
        try:
            tree.tag_raise(tag)
        except Exception:
            pass


def invoice_settlement_tag(status):
    value = str(status or "").strip().replace(chr(0x064A), "ی").replace(chr(0x0643), "ک")
    normalized = value.replace("\u200c", "").replace(" ", "")
    return {
        "تسویهشده": "rk_invoice_settled",
        "دارایمانده": "rk_invoice_open_balance",
        "دارایاعتبار": "rk_invoice_credit",
    }.get(normalized, "")


def configure_invoice_settlement_tags(tree):
    tree.tag_configure("rk_invoice_settled", background="#A9E3B8", foreground="#104B27")
    tree.tag_configure("rk_invoice_open_balance", background="#EEA9B7", foreground="#76172B")
    tree.tag_configure("rk_invoice_credit", background="#BFD9F2", foreground="#163E68")


def cheque_row_tag(row, index=0):
    """Keep lifecycle exceptions first, then distinct issued/bank-collected tints."""
    status = str((row or {}).get("status") or "")
    direction = str((row or {}).get("direction") or "")
    if status == "returned_delivered":
        return "returned_delivered"
    if status == "returned":
        return "returned"
    if status == "in_clearing":
        return "in_clearing"
    if status == "collected":
        return "bank_collected"
    if status == "collected_cash":
        return "cash_collected"
    if status == "paid":
        return "settled"
    if status == "transferred":
        return "transferred"
    if direction == "issued" and status == "issued":
        return "issued"
    return "even" if index % 2 == 0 else "odd"


def configure_cheque_status_tags(tree, colors):
    tree.tag_configure("even", background=colors.get("surface", "#FFFFFF"),
                       foreground=colors.get("text", "#243447"))
    tree.tag_configure("odd", background=colors.get("row_alt", "#F3F7FA"),
                       foreground=colors.get("text", "#243447"))
    tree.tag_configure("in_clearing", background="#FFD47A", foreground="#694100")
    tree.tag_configure("returned", background="#F2BAC5", foreground="#821D32")
    tree.tag_configure("returned_delivered", background="#E7D7C3", foreground="#62431F")
    tree.tag_configure("issued", background="#BFD5FA", foreground="#173E78")
    tree.tag_configure("bank_collected", background="#8DDDD4", foreground="#07564F")
    tree.tag_configure("cash_collected", background="#BFE8CB", foreground="#14532D")
    tree.tag_configure("settled", background="#BFE8CB", foreground="#14532D")
    tree.tag_configure("transferred", background="#E8DDF7", foreground="#503878")
