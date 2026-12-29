"""Proforma document lifecycle with explicit no-posting guarantees."""
from dataclasses import dataclass, field
from copy import deepcopy
from uuid import uuid4

ALLOWED_TYPES = ("purchase_proforma", "sales_proforma")
ALLOWED_STATES = ("draft", "issued", "converted", "cancelled")


@dataclass
class Proforma:
    document_type: str
    document_no: str
    party_id: str
    warehouse_id: str
    lines: list
    currency_code: str
    document_date: str
    expires_at: str = None
    discount_minor: int = 0
    vat_rate_snapshot: str = "0"
    notes: str = ""
    id: str = field(default_factory=lambda: str(uuid4()))
    status: str = "draft"
    converted_invoice_id: str = None

    def __post_init__(self):
        if self.document_type not in ALLOWED_TYPES:
            raise ValueError("نوع پیش‌فاکتور معتبر نیست.")
        if not self.document_no or not self.party_id or not self.warehouse_id:
            raise ValueError("شماره، طرف حساب و انبار الزامی هستند.")
        if not self.lines:
            raise ValueError("پیش‌فاکتور باید دست‌کم یک ردیف داشته باشد.")
        if self.status not in ALLOWED_STATES:
            raise ValueError("وضعیت پیش‌فاکتور معتبر نیست.")

    @property
    def affects_inventory(self):
        return False

    @property
    def affects_ledger(self):
        return False

    @property
    def included_in_vat_report(self):
        return False

    def issue(self):
        if self.status != "draft":
            raise ValueError("فقط پیش‌نویس قابل صدور است.")
        self.status = "issued"
        return self

    def edit(self, **changes):
        if self.status not in ("draft", "issued"):
            raise ValueError("پیش‌فاکتور تبدیل‌شده یا لغوشده قابل ویرایش نیست.")
        protected = {"id", "document_no", "document_type", "status", "converted_invoice_id"}
        for key, value in changes.items():
            if key in protected or not hasattr(self, key):
                raise ValueError("فیلد غیرقابل ویرایش: {0}".format(key))
            setattr(self, key, deepcopy(value))
        return self

    def conversion_payload(self, invoice_no, invoice_date):
        if self.converted_invoice_id or self.status == "converted":
            raise ValueError("این پیش‌فاکتور قبلاً به فاکتور تبدیل شده است.")
        if self.status != "issued":
            raise ValueError("برای تبدیل، ابتدا پیش‌فاکتور باید صادر شده باشد.")
        return {
            "source_proforma_id": self.id,
            "source_proforma_no": self.document_no,
            "document_type": "purchase_invoice" if self.document_type == "purchase_proforma" else "sales_invoice",
            "invoice_no": invoice_no,
            "invoice_date": invoice_date,
            "party_id": self.party_id,
            "warehouse_id": self.warehouse_id,
            "lines": deepcopy(self.lines),
            "currency_code": self.currency_code,
            "discount_minor": int(self.discount_minor),
            "vat_rate_snapshot": str(self.vat_rate_snapshot),
            "notes": self.notes,
        }

    def mark_converted(self, invoice_id):
        if self.status != "issued" or self.converted_invoice_id:
            raise ValueError("پیش‌فاکتور قابل تبدیل نیست یا قبلاً تبدیل شده است.")
        if not invoice_id:
            raise ValueError("شناسه فاکتور قطعی الزامی است.")
        self.converted_invoice_id = str(invoice_id)
        self.status = "converted"
        return self

    def cancel(self, reason):
        if self.status not in ("draft", "issued"):
            raise ValueError("این پیش‌فاکتور قابل لغو نیست.")
        if not str(reason or "").strip():
            raise ValueError("علت لغو الزامی است.")
        self.status = "cancelled"
        return self
