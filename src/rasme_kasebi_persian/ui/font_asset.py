"""Resolve and bootstrap the optional Vazirmatn font for the desktop app.

The source archive intentionally does not carry binary font files.  When the
font is absent, Windows startup downloads the pinned official upstream TTF to
per-user application data so installations under Program Files remain usable.
"""
from pathlib import Path
import os
import sys
import tempfile
import urllib.request

FONT_FILENAME = "Vazirmatn-Regular.ttf"
FONT_VERSION = "v33.003"
FONT_URL = (
    "https://raw.githubusercontent.com/rastikerdar/vazirmatn/"
    + FONT_VERSION
    + "/fonts/ttf/"
    + FONT_FILENAME
)
_MIN_FONT_SIZE = 10000
_MAX_FONT_SIZE = 12 * 1024 * 1024
_VALID_TTF_HEADERS = (b"\x00\x01\x00\x00", b"OTTO", b"true", b"typ1")


def application_asset_font_path():
    """Return the optional font path under the app package/source tree."""
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        return base / "rasme_kasebi_persian" / "assets" / "fonts" / FONT_FILENAME
    return Path(__file__).resolve().parents[1] / "assets" / "fonts" / FONT_FILENAME


def user_font_cache_path():
    """Return a writable per-user cache path; never requires admin rights."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        base = Path(local_app_data)
    else:
        app_data = os.environ.get("APPDATA")
        if app_data:
            base = Path(app_data)
        else:
            base = Path.home() / ".local" / "share"
    return base / "ALMAS" / "RasmeKasebi" / "fonts" / FONT_FILENAME


def _valid_ttf_file(path):
    try:
        size = path.stat().st_size
        if size < _MIN_FONT_SIZE or size > _MAX_FONT_SIZE:
            return False
        with path.open("rb") as handle:
            header = handle.read(4)
        return header in _VALID_TTF_HEADERS
    except OSError:
        return False


def resolve_vazirmatn_font_path():
    """Return an existing packaged/cached TTF, or the expected package path.

    Callers that embed the font in a report should use this function rather
    than constructing an asset path themselves; that lets printing use the
    same font downloaded during application startup.
    """
    packaged = application_asset_font_path()
    if _valid_ttf_file(packaged):
        return packaged
    cached = user_font_cache_path()
    if _valid_ttf_file(cached):
        return cached
    return packaged


def _valid_ttf_bytes(data):
    return (
        isinstance(data, bytes)
        and len(data) >= _MIN_FONT_SIZE
        and data[:4] in _VALID_TTF_HEADERS
        and len(data) <= _MAX_FONT_SIZE
    )


def ensure_vazirmatn_font(progress_callback=None, timeout=15):
    """Ensure the official pinned Regular TTF exists; return path or None.

    A missing font is downloaded once from the upstream Vazirmatn v33.003 tag.
    The payload is checked for a TrueType/OpenType header and a plausible size,
    written atomically, and kept under the current user's local application
    data.  Callers should treat download failures as optional and continue with
    the system fallback font.
    """
    existing = resolve_vazirmatn_font_path()
    if _valid_ttf_file(existing):
        return existing

    if sys.platform != "win32":
        return None

    target = user_font_cache_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if progress_callback is not None:
            progress_callback("downloading official Vazirmatn {} font".format(FONT_VERSION))
        request = urllib.request.Request(
            FONT_URL,
            headers={"User-Agent": "ALMAS-RasmeKasebi-FontBootstrap/1.0"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(_MAX_FONT_SIZE + 1)
        if not _valid_ttf_bytes(data):
            raise ValueError("Downloaded Vazirmatn file is not a valid-sized TTF payload")

        temporary_path = None
        try:
            handle = tempfile.NamedTemporaryFile(
                prefix=".vazirmatn-", suffix=".tmp", dir=str(target.parent), delete=False,
            )
            temporary_path = Path(handle.name)
            try:
                handle.write(data)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            finally:
                handle.close()
            os.replace(str(temporary_path), str(target))
            temporary_path = None
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink()
                except OSError:
                    pass
        if progress_callback is not None:
            progress_callback("official Vazirmatn font downloaded to user cache")
        return target
    except Exception as exc:
        if progress_callback is not None:
            try:
                progress_callback("Vazirmatn download unavailable: {}: {}".format(
                    type(exc).__name__, str(exc)[:240]))
            except Exception:
                pass
        return None
