"""Product identity metadata shared by ALMAS desktop products.

This file contains identifiers and extension points, not a shared executable
application. Product-specific business rules remain in separate modules.
"""

PRODUCT_PROFILES = {
    "rasme_kasebi": {
        "product_id": "rasme_kasebi",
        "name_fa": "رسم کاسبی",
        "name_en": "Rasme Kasebi",
        "family": "almas_business",
        "license_engine": "almas_offline_v1",
        "status": "active_development",
    },
    "almas_retail": {
        "product_id": "almas_retail",
        "name_fa": "الماس ریتیل",
        "name_en": "ALMAS Retail",
        "family": "almas_business",
        "license_engine": "almas_offline_v1",
        "status": "planned_reuse_target",
    },
}


def get_product_profile(product_id):
    """Return a copy of a known ALMAS product identity profile."""
    profile = PRODUCT_PROFILES.get(str(product_id))
    return dict(profile) if profile else None
