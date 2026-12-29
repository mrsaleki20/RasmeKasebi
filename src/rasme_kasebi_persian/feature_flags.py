"""Temporary feature switches for controlled development-build validation.

The ordinary source launch does not bypass communications entitlements. Only
RUN_RASME_DEVELOPER.bat can activate the isolated full-access developer profile;
that profile still keeps real network operations subject to provider credentials
and explicit live-test policy. Inquiry API operations remain disabled until a
future explicitly approved provider integration release.
"""

from rasme_kasebi_persian.build_policy import BUILD_CHANNEL, DEVELOPMENT_UI_PREVIEW_ALL_MODULES

# Kept false: service proxies must continue to consult ModuleAccessPolicy.
# The explicit developer profile is handled centrally by build_policy and does
# not rely on this legacy test shortcut.
BALE_TEST_ACCESS_ENABLED = False


# Show the retained inquiry screen only in development so the owner can inspect
# the planned navigation and layout. Commercial builds keep the menu hidden.
INQUIRY_MENU_ENABLED = BUILD_CHANNEL == "development" and DEVELOPMENT_UI_PREVIEW_ALL_MODULES

# Live API calls stay disabled while provider/server routes are being reviewed.
# Secure credential staging is a separate setting below and does not send queries.
# Enable live operations only in a future tested release after provider/server and
# entitlement arrangements are ready.
INQUIRY_OPERATIONS_ENABLED = False

# Credentials may be entered and stored with the existing Windows-protected
# local secret store after the user has opened the separately licensed module.
# This does not enable any inquiry API call; live operations remain independently
# disabled until a reviewed provider/server integration is released.
INQUIRY_CREDENTIALS_CONFIG_ENABLED = True
