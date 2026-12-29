"""Persian-only product profile and taxpayer identity validation."""
from dataclasses import dataclass

SUPPORTED_CURRENCIES = ("IRR", "IRT")
TAXPAYER_TYPES = ("حقیقی", "حقوقی")


@dataclass
class BusinessProfile:
    business_name: str
    taxpayer_type: str
    economic_code: str
    base_currency: str
    national_or_company_id: str = ""
    address: str = ""
    phone: str = ""

    def validate(self):
        if not str(self.business_name or "").strip():
            raise ValueError("نام بنگاه الزامی است.")
        if self.taxpayer_type not in TAXPAYER_TYPES:
            raise ValueError("نوع مؤدی باید حقیقی یا حقوقی باشد.")
        if self.base_currency not in SUPPORTED_CURRENCIES:
            raise ValueError("واحد پول فقط می‌تواند ریال یا تومان باشد.")
        if not str(self.economic_code or "").strip():
            raise ValueError("کد اقتصادی بنگاه را وارد کنید.")
        if not str(self.address or "").strip():
            raise ValueError("نشانی بنگاه الزامی است.")
        if not str(self.phone or "").strip():
            raise ValueError("تلفن بنگاه الزامی است.")
        return True
