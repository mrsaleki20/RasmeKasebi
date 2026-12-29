"""Persist only the optional remembered username for the local Windows user."""
import json
import os
from pathlib import Path


class LoginPreferences(object):
    """Store a username preference without ever storing authentication secrets."""

    def __init__(self, file_path):
        self.file_path = Path(file_path)

    def load_username(self):
        try:
            data = json.loads(self.file_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return ""
        if not isinstance(data, dict) or data.get("remember_username") is not True:
            return ""
        username = data.get("username")
        if not isinstance(username, str):
            return ""
        username = username.strip()
        if not username or len(username) > 120:
            return ""
        return username

    def save_username(self, username):
        """Atomically persist only the account name; passwords are never accepted."""
        value = str(username or "").strip()
        if not value or len(value) > 120:
            return False
        payload = {"remember_username": True, "username": value}
        temporary_path = self.file_path.with_name(self.file_path.name + ".tmp")
        try:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            with temporary_path.open("w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
                stream.flush()
                try:
                    os.fsync(stream.fileno())
                except OSError:
                    pass
            os.replace(str(temporary_path), str(self.file_path))
            return True
        except OSError:
            try:
                temporary_path.unlink()
            except OSError:
                pass
            return False

    def clear(self):
        try:
            if self.file_path.exists():
                self.file_path.unlink()
            temporary_path = self.file_path.with_name(self.file_path.name + ".tmp")
            if temporary_path.exists():
                temporary_path.unlink()
            return True
        except OSError:
            return False
