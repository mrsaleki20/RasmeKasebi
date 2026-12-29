"""Paths to the approved product and corporate logo artwork.

Rasme Kasebi is the product identity. ALMAS GROUP is the corporate identity.
Keep both as image assets in UI/document headers; do not substitute the
corporate logo with a plain-text ALMAS GROUP label.
"""
from pathlib import Path

# Global visual rule for every page, dialog and document header that shows
# both identities: product mark on the visual right, corporate mark on the left.
PRODUCT_LOGO_SIDE = "right"
COMPANY_LOGO_SIDE = "left"
PRODUCT_LOGO_GRID_COLUMN = 2
COMPANY_LOGO_GRID_COLUMN = 0
HEADER_TITLE_GRID_COLUMN = 1

COMPANY_LOGO_FILES = {
    "آبی سرمه‌ای و فیروزه‌ای": "almas_group_logo_navy_teal.png",
    "آبی آسمانی و سفید": "almas_group_logo_sky_blue.png",
    "ذغالی و طلایی": "almas_group_logo_charcoal_gold.png",
}
PRODUCT_HEADER_LOGO_FILES = {
    "آبی سرمه‌ای و فیروزه‌ای": "rasme_kasebi_logo_header_navy_teal.png",
    "آبی آسمانی و سفید": "rasme_kasebi_logo_header_sky_blue.png",
    "ذغالی و طلایی": "rasme_kasebi_logo_header_charcoal_gold.png",
}
COMPANY_HEADER_LOGO_FILES = {
    "آبی سرمه‌ای و فیروزه‌ای": "almas_group_header_navy_teal.png",
    "آبی آسمانی و سفید": "almas_group_header_sky_blue.png",
    "ذغالی و طلایی": "almas_group_header_charcoal_gold.png",
}
DEFAULT_THEME = "ذغالی و طلایی"


def get_brand_asset_paths(theme_name=None):
    base = Path(__file__).resolve().parents[1] / "assets" / "brand"
    theme_name = theme_name if theme_name in COMPANY_LOGO_FILES else DEFAULT_THEME
    return {
        # The untouched master artwork is retained for official exports.
        "company": base / "almas_group_logo.png",
        "company_header": base / "almas_group_logo_header.png",
        "company_theme": base / COMPANY_LOGO_FILES[theme_name],
        "company_header_theme": base / "header" / COMPANY_HEADER_LOGO_FILES[theme_name],
        "rasme_original": base / "rasme_kasebi_logo_original.png",
        "rasme_header_theme": base / PRODUCT_HEADER_LOGO_FILES[theme_name],
        "rasme_header_sky_blue": base / "rasme_kasebi_logo_header_sky_blue.png",
        "rasme_header_navy_teal": base / "rasme_kasebi_logo_header_navy_teal.png",
        "rasme_header_charcoal_gold": base / "rasme_kasebi_logo_header_charcoal_gold.png",
        "rasme_theme": str(base / "{filename}"),
        "rasme_navy_teal": base / "rasme_kasebi_logo_navy_teal.png",
        "rasme_sky_blue": base / "rasme_kasebi_logo_sky_blue.png",
        "rasme_charcoal_gold": base / "rasme_kasebi_logo_charcoal_gold.png",
    }
