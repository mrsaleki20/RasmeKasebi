"""Per-user font family and size preferences for the desktop interface."""
import hashlib
import json
import os
import tempfile
from pathlib import Path

import tkinter.font as tkfont

from rasme_shared_core.persian_text import to_standard_digits

DEFAULT_FONT_FAMILY = "Vazirmatn"
DEFAULT_FONT_SIZE = 9
MIN_FONT_SIZE = 8
MAX_FONT_SIZE = 16


def normalize_font_preferences(values=None, fallback_family=DEFAULT_FONT_FAMILY):
    source = values if isinstance(values, dict) else {}
    family = str(source.get("font_family") or fallback_family or DEFAULT_FONT_FAMILY).strip()
    if not family or len(family) > 120:
        family = fallback_family or DEFAULT_FONT_FAMILY
    try:
        size = int(to_standard_digits(str(source.get("font_size", DEFAULT_FONT_SIZE))))
    except (TypeError, ValueError):
        size = DEFAULT_FONT_SIZE
    size = max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, size))
    return {"font_family": family, "font_size": size}


def available_font_families(root=None):
    """List installed Tk font families; safely fall back on old Windows/Tk."""
    try:
        values = tkfont.families(root=root)
    except Exception:
        values = ("Vazirmatn", "Tahoma", "Arial", "Segoe UI")
    cleaned = {str(value).strip() for value in values if str(value).strip()}
    cleaned.update(("Vazirmatn", "Tahoma", "Arial"))
    return tuple(sorted(cleaned, key=lambda value: value.casefold()))


class FontPreferencesStore(object):
    """Atomic JSON settings scoped to the current application user."""

    def __init__(self, data_directory, user_id=None):
        self.data_directory = Path(str(data_directory)) if data_directory else None
        identity = str(user_id or "default-user").strip() or "default-user"
        user_key = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
        self.path = (self.data_directory / "ui_preferences" / (user_key + ".json")
                     if self.data_directory is not None else None)

    def load(self, fallback_family=DEFAULT_FONT_FAMILY):
        values = {}
        if self.path is not None:
            try:
                values = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                values = {}
        return normalize_font_preferences(values, fallback_family=fallback_family)

    def save(self, values):
        if self.path is None:
            raise OSError("مسیر ذخیره تنظیمات ظاهری در دسترس نیست.")
        preferences = normalize_font_preferences(values)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_path = tempfile.mkstemp(
            prefix=".font-preferences-", suffix=".tmp", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(preferences, stream, ensure_ascii=False, sort_keys=True, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, str(self.path))
        except Exception:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass
            raise
        return preferences
