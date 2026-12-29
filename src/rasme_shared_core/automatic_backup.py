"""Automatic backup policy runner for the desktop application."""
from datetime import datetime
import os

from rasme_shared_core.backup import create_backup, delete_old_backups
from rasme_shared_core.backup_preferences import BackupPreferences


class AutomaticBackupManager(object):
    def __init__(self, data_directory, app_version=""):
        self.data_directory = os.path.abspath(str(data_directory))
        self.preferences = BackupPreferences(self.data_directory)
        self.app_version = str(app_version or "")
        self._last_attempt_minute = None

    def _settings(self):
        return self.preferences.load_settings()

    def _destination(self, settings):
        return os.path.abspath(settings.get("destination") or self.preferences.default_destination)

    def _cleanup(self, settings, destination):
        return delete_old_backups(destination, settings.get("retention_days", 30))

    def backup_on_exit(self):
        settings = self._settings()
        if not settings.get("backup_on_exit"):
            return None
        destination = self._destination(settings)
        os.makedirs(destination, exist_ok=True)
        path = create_backup(self.data_directory, destination, self.app_version)
        self._cleanup(settings, destination)
        return path

    def run_scheduled_if_due(self, now=None):
        now = now or datetime.now()
        settings = self._settings()
        if not settings.get("scheduled_enabled"):
            return None
        schedule = str(settings.get("scheduled_time") or "23:00")
        if now.strftime("%H:%M") != schedule:
            return None
        date_key = now.strftime("%Y-%m-%d")
        if settings.get("last_scheduled_date") == date_key or self._last_attempt_minute == now.strftime("%Y-%m-%d %H:%M"):
            return None
        self._last_attempt_minute = now.strftime("%Y-%m-%d %H:%M")
        destination = self._destination(settings)
        os.makedirs(destination, exist_ok=True)
        path = create_backup(self.data_directory, destination, self.app_version, now=now)
        self._cleanup(settings, destination)
        settings["last_scheduled_date"] = date_key
        self.preferences.save_settings(settings)
        return path
