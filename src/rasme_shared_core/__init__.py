"""Shared, UI-independent business primitives for ALMAS products."""
from .packaged_sales import calculate_packaged_sale, split_packaged_sale_across_sources
from .proforma import Proforma
from .vat_quarter import build_quarter_vat_report, jalali_quarter

__all__ = [
    "calculate_packaged_sale", "split_packaged_sale_across_sources",
    "Proforma", "build_quarter_vat_report", "jalali_quarter",
]
from .business_profile import BusinessProfile
from .iran_banks import IRANIAN_BANKS, search_iranian_banks, validate_bank_name
from .purchase_workflow import calculate_purchase_invoice, calculate_purchase_return

__all__ += [
    "BusinessProfile", "IRANIAN_BANKS", "search_iranian_banks", "validate_bank_name",
    "calculate_purchase_invoice", "calculate_purchase_return",
]

from .business_profile_store import (
    BusinessProfileDatabase, BusinessProfileService, BusinessProfileValidationError,
)

__all__ += ["BusinessProfileDatabase", "BusinessProfileService", "BusinessProfileValidationError"]

from .accounting import AccountingDatabase, AccountingService, AccountingValidationError

__all__ += ["AccountingDatabase", "AccountingService", "AccountingValidationError"]
