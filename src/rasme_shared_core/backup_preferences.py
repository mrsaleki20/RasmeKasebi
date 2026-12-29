"""Persistent backup destination preferences (kept outside business backups)."""
from __future__ import absolute_import

import json
import os
import tempfile
from datetime import datetime


class BackupPreferencesError(ValueError):
    pass


class BackupPreferences(object):
    def __init__(self, data_directory):
        self.data_directory = os.path.abspath(str(data_directory))
        self.path = os.path.join(self.data_directory, "backup_preferences.json")
        self.default_destination = os.path.join(os.path.dirname(self.data_directory), "backups")

    def load_destination(self):
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            candidate = payload.get("destination") if isinstance(payload, dict) else None
            if isinstance(candidate, str) and candidate.strip():
                return os.path.abspath(candidate.strip())
        except (OSError, ValueError, TypeError):
            pass
        return os.path.abspath(self.default_destination)

    def save_destination(self, destination):
        if not isinstance(destination, str) or not destination.strip():
            raise BackupPreferencesError("مسیر پوشهٔ پشتیبان مشخص نشده است.")
        candidate = os.path.abspath(os.path.expanduser(destination.strip()))
        if not os.path.isdir(candidate):
            raise BackupPreferencesError("پوشهٔ انتخاب‌شده وجود ندارد یا در دسترس نیست.")
        if not os.access(candidate, os.W_OK):
            raise BackupPreferencesError("اجازهٔ ذخیره‌سازی در پوشهٔ انتخاب‌شده پیدا نشد.")
        fd, temp_path = tempfile.mkstemp(prefix=".backup-preferences-", suffix=".tmp", dir=self.data_directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                payload = self.load_settings()
                payload["destination"] = candidate
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(temp_path, self.path)
        except Exception:
            try:
                os.remove(temp_path)
            except OSError:
                pass
            raise
        return candidate


    def load_settings(self):
        defaults = {
            "destination": os.path.abspath(self.default_destination),
            "backup_on_exit": False,
            "scheduled_enabled": False,
            "scheduled_time": "23:00",
            "retention_days": 30,
            "last_scheduled_date": "",
        }
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            if isinstance(payload, dict):
                defaults.update(payload)
        except (OSError, ValueError, TypeError):
            pass
        try:
            if int(defaults.get("retention_days")) not in (10, 20, 30, 50, 90):
                defaults["retention_days"] = 30
        except (TypeError, ValueError):
            defaults["retention_days"] = 30
        time_value = str(defaults.get("scheduled_time") or "23:00")
        if len(time_value) != 5 or time_value[2] != ":" or not time_value[:2].isdigit() or not time_value[3:].isdigit() or not (0 <= int(time_value[:2]) <= 23 and 0 <= int(time_value[3:]) <= 59):
            defaults["scheduled_time"] = "23:00"
        defaults["backup_on_exit"] = bool(defaults.get("backup_on_exit"))
        defaults["scheduled_enabled"] = bool(defaults.get("scheduled_enabled"))
        return defaults

    def save_settings(self, settings):
        current = self.load_settings()
        if not isinstance(settings, dict):
            raise BackupPreferencesError("تنظیمات پشتیبان‌گیری معتبر نیست.")
        current.update(settings)
        try:
            retention = int(current.get("retention_days"))
        except (TypeError, ValueError):
            raise BackupPreferencesError("بازهٔ حذف خودکار معتبر نیست.")
        if retention not in (10, 20, 30, 50, 90):
            raise BackupPreferencesError("بازهٔ حذف خودکار باید ۱۰، ۲۰، ۳۰، ۵۰ یا ۹۰ روز باشد.")
        time_value = str(current.get("scheduled_time") or "")
        if len(time_value) != 5 or time_value[2] != ":" or not time_value[:2].isdigit() or not time_value[3:].isdigit() or not (0 <= int(time_value[:2]) <= 23 and 0 <= int(time_value[3:]) <= 59):
            raise BackupPreferencesError("ساعت زمان‌بندی را به شکل ساعت:دقیقه وارد کنید؛ مانند 23:00.")
        destination = os.path.abspath(os.path.expanduser(str(current.get("destination") or "").strip()))
        if not os.path.isdir(destination) or not os.access(destination, os.W_OK):
            raise BackupPreferencesError("پوشهٔ پشتیبان در دسترس یا قابل نوشتن نیست.")
        current["destination"] = destination
        current["retention_days"] = retention
        current["backup_on_exit"] = bool(current.get("backup_on_exit"))
        current["scheduled_enabled"] = bool(current.get("scheduled_enabled"))
        fd, temp_path = tempfile.mkstemp(prefix=".backup-preferences-", suffix=".tmp", dir=self.data_directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(current, handle, ensure_ascii=False, indent=2)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(temp_path, self.path)
        except Exception:
            try:
                os.remove(temp_path)
            except OSError:
                pass
            raise
        return current

def check_writable_directory(path):
    """Check a destination by creating and removing a tiny temporary file."""
    path = os.path.abspath(str(path or ""))
    if not os.path.isdir(path):
        raise BackupPreferencesError("پوشهٔ پشتیبان در دسترس نیست؛ ممکن است حافظهٔ جانبی جدا شده باشد.")
    fd, probe = tempfile.mkstemp(prefix=".rasme-backup-check-", dir=path)
    os.close(fd)
    try:
        os.remove(probe)
    except OSError:
        raise BackupPreferencesError("امکان حذف فایل آزمایشی از پوشهٔ انتخاب‌شده پیدا نشد.")
    return True
