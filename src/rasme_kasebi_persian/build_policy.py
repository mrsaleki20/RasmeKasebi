"""Build-time entitlement policy for Rasme Kasebi.

The development source has an optional, project-local full-access profile. It is
activated only by RUN_RASME_DEVELOPER.bat, which points the app at the dedicated
DEV_TEST_DATA_STAGE395 data directory. In that profile every product module is
available without a customer license so the system owner can exercise the full
application. External services still require their own credentials and explicit
live-test switches.

Commercial release builds set BUILD_CHANNEL="commercial" in the isolated
release copy. All development access flags then become false, independently of
any inherited environment variables. Never distribute the unmodified source
build as a commercial customer package.
"""
import os

PRODUCT_ID = "rasme_kasebi"
BUILD_CHANNEL = "development"

# A development preview must use the exact project-local test data directory.
# This prevents accidental use of the developer bypass against a customer's
# normal LOCALAPPDATA profile or an arbitrary database directory.
_preview_data_dir = os.environ.get("RASME_KASEBI_DATA_DIR", "")
_project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_expected_preview_data_dir = os.path.abspath(os.path.join(_project_root, "DEV_TEST_DATA_STAGE395"))
_preview_path_is_isolated = bool(
    _preview_data_dir
    and os.path.normcase(os.path.abspath(os.path.expanduser(_preview_data_dir)))
    == os.path.normcase(_expected_preview_data_dir)
)
DEVELOPMENT_UI_PREVIEW_ALL_MODULES = (
    BUILD_CHANNEL == "development"
    and os.environ.get("RASME_DEVELOPMENT_UI_PREVIEW_ALL_MODULES", "").strip() == "1"
    and _preview_path_is_isolated
)

# The approved developer mode is full product-entitlement access, not a menu
# preview. It includes independently sold and signed add-on module gates, but
# does not manufacture provider credentials, OTPs, API permissions or bot tokens.
DEVELOPMENT_ALL_MODULES_OPEN = (
    BUILD_CHANNEL == "development" and DEVELOPMENT_UI_PREVIEW_ALL_MODULES
)
DEVELOPMENT_PAID_MODULES_OPEN = DEVELOPMENT_ALL_MODULES_OPEN
DEVELOPMENT_INDEPENDENT_MODULES_OPEN = DEVELOPMENT_ALL_MODULES_OPEN
LICENSE_ENFORCEMENT_ENABLED = not DEVELOPMENT_PAID_MODULES_OPEN

# Real Bale network traffic is a separate, explicit opt-in. The ordinary
# developer launcher stays local/test-only even though its module is unlocked.
DEVELOPMENT_BALE_LIVE_TEST = (
    BUILD_CHANNEL == "development"
    and DEVELOPMENT_ALL_MODULES_OPEN
    and os.environ.get("RASME_DEVELOPMENT_BALE_LIVE_TEST", "").strip() == "1"
    and os.path.basename(os.path.normpath(_preview_data_dir)).lower() == "dev_test_data_stage395"
)

# Temporary UI/RBAC access is applied to the in-memory system-owner session
# only inside the isolated development profile. It is never stored in identity DB.
DEVELOPMENT_OWNER_FULL_ACCESS = DEVELOPMENT_ALL_MODULES_OPEN

# This list remains useful for narrowly scoped non-full development builds.
# Full-access development mode opens the complete MODULE_CATALOG through the
# entitlement policy itself; these local grants are not needed in that mode.
DEVELOPMENT_TEST_MODULES = (
    ("bank_reconciliation", "customer_club", "cheque_inquiry")
    if BUILD_CHANNEL == "development" and not DEVELOPMENT_ALL_MODULES_OPEN
    else ()
)

# Settings-only preview remains confined to the isolated development UI.
IDENTITY_SETTINGS_DEVELOPMENT_PREVIEW = DEVELOPMENT_ALL_MODULES_OPEN

def identity_settings_page_access(module_licensed):
    """Allow settings preview during development without granting service use."""
    return bool(module_licensed or IDENTITY_SETTINGS_DEVELOPMENT_PREVIEW)

IDENTITY_VERIFICATION_TEST_MODE = (
    BUILD_CHANNEL == "development"
    and os.environ.get("RASME_IDENTITY_TEST_MODE", "").strip() == "1"
)
LICENSE_PUBLIC_KEY = {'algorithm': 'RSA-3072-SHA256-PKCS1v15', 'modulus_hex': 'a1949334ab4560a664a2c3cec3d8fa6716a28f9ecb770c80a3874a948289361472c05bd3cb12366fc69c5f81c4be2e21c3e8bfd1ef5bac6e0f37e56d3bd65e3c48d68346a9d46a6d25ba6724a7029d4707d6cbdb37f5899a1103874bad20b8edadfb833ae542ac56d6404b3072cd1ae7ebe39b8985416c21d73c0926c4f1f4c81645110aaf631a31ef59be02f43c71083ce8e1e63bcc46b4fc41e7c1d5db4b5fc53dafb896b4518c773a705cbb21457dc822f285abf78b4a0cc4c4e7e9ecfcf7584120c1bf856533b3c731e74bd81f53a45dbfe0ac08be13f003e350d5edf8311949820dfa86b5e60f716dab682045c9cb815b202cb35f604ce4a864dde9bdfee2e690e4e3c3b47a1d70fff1a0f2860ec13f2e7e2b52a171f7be2ccb080fc9a32afd1971c53cb1fc37278feaafedd3f6a58aa07fe9a2b40aa0d0b0cfc9e5b4f31cf9567fa51b783fe6f252fa58fb6fe89bb918780bfaa9368102c5d6ffff7242b5cef83d3e5a172a944204299638fc56c2840a8f76a6aa42b785837741c51477', 'exponent': 65537, 'key_id': '6f7948ca72734ff5829b6f0067114fb5'}

# Set only by the ALMAS commercial build/deployment pipeline. This is not exposed in customer settings.
OTP_GATEWAY_BASE_URL = "https://quiet-butterfly-d922.almas-service.workers.dev"

# Safir credentials and OTP generation/verification are server-side only.
SAFIR_DIRECT_CLIENT_MODE = False
