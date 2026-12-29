"""Safe manual backup of every Rasme Kasebi database (no UI, no Tk).

A backup is one ZIP file holding a consistent snapshot of each ``*.sqlite3``
file in the data directory, produced with SQLite's online-backup API, so it is
correct even while the program has the databases open. A ``manifest.json``
records size and SHA-256 of every snapshot so the archive can be verified later.
Restoring is intentionally NOT done here; it is part of the final release stage.
"""
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime

MANIFEST_NAME = "manifest.json"
BACKUP_PREFIX = "RasmeKasebi_Backup_"
FORMAT_VERSION = 2
RESTORE_PENDING_DIR = ".rasme_restore_pending"

# Keep synchronized with the schema versions implemented in this development base.
# A future backup is rejected before swapping databases; silently lowering
# PRAGMA user_version is never a compatibility strategy.
SUPPORTED_RESTORE_SCHEMA_VERSIONS = {
    "parties.sqlite3": 6,
    "sales.sqlite3": 18,
    "accounting.sqlite3": 11,
}


class BackupError(Exception):
    """A backup could not be created or verified."""


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def database_files(data_dir):
    """Return the ``*.sqlite3`` files in ``data_dir`` (sorted, no sub-folders)."""
    if not data_dir or not os.path.isdir(data_dir):
        raise BackupError("پوشهٔ داده پیدا نشد: {}".format(data_dir))
    return sorted(
        os.path.join(data_dir, name) for name in os.listdir(data_dir)
        if name.lower().endswith(".sqlite3") and os.path.isfile(os.path.join(data_dir, name))
    )


def _snapshot(source_path, target_path):
    source = sqlite3.connect(source_path)
    try:
        target = sqlite3.connect(target_path)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def _support_files(data_dir):
    """Small non-database state files required to preserve accounting controls."""
    name = "fiscal_year_state.json"
    path = os.path.join(data_dir, name)
    return [(path, name)] if os.path.isfile(path) and not os.path.islink(path) else []


def _attachment_files(data_dir):
    """Return regular attachment payload files, preserving relative paths."""
    root = os.path.join(data_dir, "attachments")
    result = []
    if not os.path.isdir(root):
        return result
    for current, directories, filenames in os.walk(root, followlinks=False):
        directories[:] = [name for name in directories
                          if not os.path.islink(os.path.join(current, name))]
        for name in filenames:
            path = os.path.join(current, name)
            if name.startswith(".upload_") or os.path.islink(path) or not os.path.isfile(path):
                continue
            relative = os.path.relpath(path, data_dir).replace("\\", "/")
            result.append((path, relative))
    result.sort(key=lambda item: item[1])
    return result


def _safe_archive_name(name):
    name = str(name or "").replace("\\", "/")
    if not name or name.startswith("/") or ".." in name.split("/"):
        return False
    if len(name) > 512:
        return False
    return True


def _assert_supported_database_versions(database_directory, database_names):
    """Reject backups with newer known schemas before live databases are replaced."""
    incompatible = []
    for name in database_names or []:
        basename = os.path.basename(str(name or ""))
        supported = SUPPORTED_RESTORE_SCHEMA_VERSIONS.get(basename.lower())
        if supported is None:
            continue
        path = os.path.join(database_directory, basename)
        if not os.path.isfile(path):
            raise BackupError("پایگاه دادهٔ لازم برای بررسی سازگاری پیدا نشد: {}".format(basename))
        connection = sqlite3.connect(path)
        try:
            current = int(connection.execute("PRAGMA user_version").fetchone()[0])
        finally:
            connection.close()
        if current > supported:
            incompatible.append("{} (نسخهٔ بکاپ: {}، نسخهٔ پشتیبانی‌شده: {})".format(
                basename, current, supported))
    if incompatible:
        raise BackupError(
            "بازیابی متوقف شد؛ ساختار این بکاپ از نسخهٔ برنامه جدیدتر است: {}. "
            "اطلاعات فعلی تغییر نکرده‌اند. ابتدا برنامه را به نسخه‌ای ارتقا دهید که این بکاپ را پشتیبانی می‌کند.".format(
                "؛ ".join(incompatible))
        )


def estimate_backup_size(data_dir):
    """Conservative uncompressed size estimate for the data being archived."""
    total = 0
    for path in database_files(data_dir):
        for candidate in (path, path + "-wal"):
            try:
                total += os.path.getsize(candidate)
            except OSError:
                pass
    for path, _relative in _attachment_files(data_dir):
        try:
            total += os.path.getsize(path)
        except OSError:
            pass
    return total


def _check_free_space(data_dir, destination_dir):
    estimate = estimate_backup_size(data_dir)
    try:
        free = shutil.disk_usage(destination_dir).free
    except (OSError, AttributeError):
        return
    # Keep a 10% safety margin plus 8 MiB for the manifest and temporary files.
    required = estimate + max(8 * 1024 * 1024, int(estimate * 0.10))
    if free < required:
        raise BackupError("فضای آزاد مقصد کافی نیست؛ حداقل حدود {} مگابایت فضای آزاد لازم است.".format(
            max(1, int(required / (1024.0 * 1024.0)))))


def create_backup(data_dir, destination_dir, app_version="", now=None):
    """Create a verified backup ZIP and return its path.

    The archive is written under a temporary name and renamed only after it
    passes verification, so a failed run never leaves a half-written backup.
    """
    now = now or datetime.now()
    files = database_files(data_dir)
    if not files:
        raise BackupError("هیچ پایگاه دادهٔ قابل پشتیبان‌گیری در پوشهٔ داده نیست.")
    os.makedirs(destination_dir, exist_ok=True)
    _check_free_space(data_dir, destination_dir)
    final_path = os.path.join(
        destination_dir, "{}{}.zip".format(BACKUP_PREFIX, now.strftime("%Y%m%d_%H%M%S"))
    )
    if os.path.exists(final_path):
        raise BackupError("فایلی با همین نام وجود دارد؛ چند ثانیه بعد دوباره تلاش کنید.")
    temp_dir = tempfile.mkdtemp(prefix="rasme_backup_")
    partial_path = final_path + ".partial"
    try:
        entries = []
        for source_path in files:
            name = os.path.basename(source_path)
            snapshot_path = os.path.join(temp_dir, name)
            _snapshot(source_path, snapshot_path)
            entries.append({
                "name": name,
                "size": os.path.getsize(snapshot_path),
                "sha256": _sha256(snapshot_path),
            })
        support_entries = []
        for source_path, relative_name in _support_files(data_dir):
            support_entries.append({
                "name": relative_name,
                "size": os.path.getsize(source_path),
                "sha256": _sha256(source_path),
            })
        attachment_entries = []
        for source_path, relative_name in _attachment_files(data_dir):
            attachment_entries.append({
                "name": relative_name,
                "size": os.path.getsize(source_path),
                "sha256": _sha256(source_path),
            })
        manifest = {
            "format_version": FORMAT_VERSION,
            "application": "Rasme Kasebi",
            "app_version": str(app_version or ""),
            "created_at": now.isoformat(timespec="seconds"),
            "files": entries,
        }
        has_attachment_store = (
            os.path.isfile(os.path.join(data_dir, "attachments.sqlite3"))
            or os.path.isdir(os.path.join(data_dir, "attachments"))
        )
        if has_attachment_store:
            manifest["attachments"] = attachment_entries
        if support_entries:
            manifest["support_files"] = support_entries
        with zipfile.ZipFile(partial_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for entry in entries:
                archive.write(os.path.join(temp_dir, entry["name"]), entry["name"])
            for entry in attachment_entries:
                source = os.path.join(data_dir, *entry["name"].split("/"))
                archive.write(source, entry["name"])
            for entry in support_entries:
                source = os.path.join(data_dir, entry["name"])
                archive.write(source, entry["name"])
            archive.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        result = verify_backup(partial_path)
        if not result["ok"]:
            raise BackupError("نسخهٔ پشتیبان ساخته شد ولی بررسی سلامت آن ناموفق بود: " + "؛ ".join(result["problems"]))
        os.replace(partial_path, final_path)
        return final_path
    except BackupError:
        raise
    except (OSError, sqlite3.Error, zipfile.BadZipFile) as exc:
        raise BackupError("ایجاد نسخهٔ پشتیبان ناموفق بود: {}".format(exc))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        if os.path.exists(partial_path):
            try:
                os.remove(partial_path)
            except OSError:
                pass


def verify_backup(zip_path):
    """Verify database snapshots and every attachment payload in the archive."""
    problems = []
    count = 0
    try:
        with zipfile.ZipFile(zip_path) as archive:
            bad = archive.testzip()
            if bad:
                problems.append("فایل آسیب‌دیده در بایگانی: {}".format(bad))
            names = set(archive.namelist())
            if MANIFEST_NAME not in names:
                problems.append("فایل manifest.json در بایگانی نیست.")
                return {"ok": False, "problems": problems, "files": 0, "attachments": 0}
            manifest = json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
            if not isinstance(manifest, dict) or manifest.get("application") != "Rasme Kasebi":
                problems.append("این فایل، نسخهٔ پشتیبان معتبر رسم کاسبی نیست.")
                return {"ok": False, "problems": problems, "files": 0, "attachments": 0}
            database_entries = manifest.get("files", [])
            if not isinstance(database_entries, list) or not database_entries:
                problems.append("نسخهٔ پشتیبان هیچ پایگاه داده‌ای ندارد.")
                return {"ok": False, "problems": problems, "files": 0, "attachments": 0}
            database_names = [entry.get("name") for entry in database_entries if isinstance(entry, dict)]
            if len(database_names) != len(database_entries) or len(set(database_names)) != len(database_names):
                problems.append("فهرست پایگاه‌های داده تکراری یا نامعتبر است.")
                return {"ok": False, "problems": problems, "files": 0, "attachments": 0}
            attachment_entries = manifest.get("attachments", [])
            if not isinstance(attachment_entries, list):
                problems.append("فهرست فایل‌های ضمیمه معتبر نیست.")
                return {"ok": False, "problems": problems, "files": 0, "attachments": 0}
            support_entries = manifest.get("support_files", [])
            if not isinstance(support_entries, list):
                problems.append("فهرست فایل‌های پشتیبان کنترلی معتبر نیست.")
                return {"ok": False, "problems": problems, "files": 0, "attachments": 0}
            temp_dir = tempfile.mkdtemp(prefix="rasme_verify_")
            try:
                for entry in database_entries:
                    name = os.path.basename(entry["name"])
                    if name != entry["name"] or not name.lower().endswith(".sqlite3"):
                        problems.append("نام پایگاه داده در manifest معتبر نیست: {}".format(entry.get("name")))
                        continue
                    if name not in names:
                        problems.append("فایل {} در بایگانی نیست.".format(name))
                        continue
                    if not isinstance(entry.get("sha256"), str) or len(entry.get("sha256", "")) != 64:
                        problems.append("اثر انگشت پایگاه {} معتبر نیست.".format(name))
                        continue
                    extracted = os.path.join(temp_dir, name)
                    with archive.open(name) as src, open(extracted, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    if _sha256(extracted) != entry.get("sha256"):
                        problems.append("اثر انگشت فایل {} با manifest نمی‌خواند.".format(name))
                        continue
                    connection = sqlite3.connect(extracted)
                    try:
                        verdict = connection.execute("PRAGMA integrity_check").fetchone()[0]
                    finally:
                        connection.close()
                    if str(verdict).lower() != "ok":
                        problems.append("بررسی سلامت پایگاه {} ناموفق بود.".format(name))
                        continue
                    count += 1
                for entry in support_entries:
                    name = entry.get("name", "") if isinstance(entry, dict) else ""
                    if name != "fiscal_year_state.json":
                        problems.append("نام فایل پشتیبان کنترلی معتبر نیست: {}".format(name))
                        continue
                    if name not in names:
                        problems.append("فایل پشتیبان کنترلی {} در بایگانی نیست.".format(name))
                        continue
                    extracted = os.path.join(temp_dir, "support_" + name)
                    with archive.open(name) as src, open(extracted, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    if os.path.getsize(extracted) != int(entry.get("size", -1)) or _sha256(extracted) != entry.get("sha256"):
                        problems.append("بررسی فایل پشتیبان کنترلی {} ناموفق بود.".format(name))
                checked_attachments = 0
                for entry in attachment_entries:
                    name = entry.get("name", "")
                    if not _safe_archive_name(name) or not name.startswith("attachments/"):
                        problems.append("مسیر فایل ضمیمه در manifest معتبر نیست: {}".format(name))
                        continue
                    if name not in names:
                        problems.append("فایل ضمیمه {} در بایگانی نیست.".format(name))
                        continue
                    extracted = os.path.join(temp_dir, "payload_{}".format(checked_attachments))
                    with archive.open(name) as src, open(extracted, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    if os.path.getsize(extracted) != int(entry.get("size", -1)):
                        problems.append("اندازه فایل ضمیمه {} با manifest نمی‌خواند.".format(name))
                    elif _sha256(extracted) != entry.get("sha256"):
                        problems.append("اثر انگشت فایل ضمیمه {} با manifest نمی‌خواند.".format(name))
                    else:
                        checked_attachments += 1
                # Compatibility: backups made before attachment support are valid.
                return {"ok": not problems, "problems": problems,
                        "files": count, "attachments": checked_attachments if not problems else checked_attachments}
            finally:
                shutil.rmtree(temp_dir, ignore_errors=True)
    except (OSError, zipfile.BadZipFile, ValueError, KeyError, sqlite3.Error) as exc:
        problems.append("بایگانی قابل خواندن نیست: {}".format(exc))
    return {"ok": not problems, "problems": problems, "files": count, "attachments": 0}


def prepare_restore(zip_path, data_dir, safety_backup_path=None):
    """Stage a verified backup for restoration at the next application start.

    This does not touch live databases. The running application must be closed;
    ``apply_pending_restore`` runs before SQLite services are opened on next start.
    """
    verdict = verify_backup(zip_path)
    if not verdict["ok"]:
        raise BackupError("نسخه پشتیبان سالم نیست و قابل بازیابی نیست: " + "؛ ".join(verdict["problems"]))
    data_dir = os.path.abspath(data_dir)
    os.makedirs(data_dir, exist_ok=True)
    stage_root = os.path.join(data_dir, RESTORE_PENDING_DIR)
    if os.path.exists(stage_root):
        shutil.rmtree(stage_root)
    os.makedirs(stage_root)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            manifest = json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
            database_names = [os.path.basename(entry.get("name", "")) for entry in manifest.get("files", [])]
            has_attachment_store = "attachments" in manifest or "attachments.sqlite3" in database_names
            # An attachment-aware backup with zero blobs must still clear newer
            # blobs on restore. A legacy backup without attachment support must
            # leave the current attachment store untouched.
            if has_attachment_store:
                os.makedirs(os.path.join(stage_root, "attachments"), exist_ok=True)
            for entry in manifest.get("files", []):
                name = os.path.basename(entry["name"])
                if name != entry["name"] or not name.lower().endswith(".sqlite3"):
                    raise BackupError("نام پایگاه داده برای بازیابی معتبر نیست.")
                target = os.path.join(stage_root, "databases", name)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with archive.open(name) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                if _sha256(target) != entry["sha256"]:
                    raise BackupError("بررسی فایل پایگاه {} ناموفق شد.".format(name))
            _assert_supported_database_versions(
                os.path.join(stage_root, "databases"), database_names)
            attachment_names = []
            support_names = []
            for entry in manifest.get("support_files", []):
                name = entry.get("name", "")
                if name != "fiscal_year_state.json":
                    raise BackupError("نام فایل پشتیبان کنترلی برای بازیابی معتبر نیست.")
                target = os.path.join(stage_root, "support_files", name)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with archive.open(name) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                if os.path.getsize(target) != int(entry["size"]) or _sha256(target) != entry["sha256"]:
                    raise BackupError("بررسی فایل پشتیبان کنترلی {} ناموفق شد.".format(name))
                support_names.append(name)
            for entry in manifest.get("attachments", []):
                name = entry.get("name", "")
                if not _safe_archive_name(name) or not name.startswith("attachments/"):
                    raise BackupError("مسیر فایل ضمیمه برای بازیابی معتبر نیست.")
                target = os.path.join(stage_root, *name.split("/"))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with archive.open(name) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                if os.path.getsize(target) != int(entry["size"]) or _sha256(target) != entry["sha256"]:
                    raise BackupError("بررسی فایل ضمیمه {} ناموفق شد.".format(name))
                attachment_names.append(name)
        metadata = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "databases": database_names,
            "attachments": attachment_names,
            "support_files": support_names,
            "has_attachment_store": has_attachment_store,
            "source_backup": os.path.abspath(zip_path),
            "safety_backup": os.path.abspath(safety_backup_path) if safety_backup_path else "",
        }
        with open(os.path.join(stage_root, "restore.json"), "w", encoding="utf-8") as handle:
            json.dump(metadata, handle, ensure_ascii=False, indent=2)
        return {"ok": True, "stage": stage_root, "databases": len(database_names),
                "attachments": len(attachment_names), "support_files": len(support_names)}
    except Exception:
        shutil.rmtree(stage_root, ignore_errors=True)
        raise


def apply_pending_restore(data_dir):
    """Apply a staged restore before databases are opened; rollback on failure."""
    data_dir = os.path.abspath(data_dir)
    stage_root = os.path.join(data_dir, RESTORE_PENDING_DIR)
    metadata_path = os.path.join(stage_root, "restore.json")
    if not os.path.isfile(metadata_path):
        return {"restored": False, "databases": 0, "attachments": 0}
    with open(metadata_path, "r", encoding="utf-8") as handle:
        metadata = json.load(handle)

    database_names = metadata.get("databases", [])
    if not isinstance(database_names, list) or not database_names:
        raise BackupError("فهرست پایگاه‌های نسخه پشتیبان معتبر نیست.")
    for name in database_names:
        if os.path.basename(name) != name or not name.lower().endswith(".sqlite3"):
            raise BackupError("نام پایگاه در بسته بازیابی معتبر نیست.")
        staged = os.path.join(stage_root, "databases", name)
        if not os.path.isfile(staged):
            raise BackupError("پایگاه آماده بازیابی پیدا نشد: {}".format(name))

    _assert_supported_database_versions(
        os.path.join(stage_root, "databases"), database_names)

    support_names = metadata.get("support_files", [])
    if not isinstance(support_names, list):
        raise BackupError("فهرست فایل‌های پشتیبان کنترلی معتبر نیست.")
    for name in support_names:
        if name != "fiscal_year_state.json":
            raise BackupError("نام فایل پشتیبان کنترلی برای بازیابی معتبر نیست.")
        if not os.path.isfile(os.path.join(stage_root, "support_files", name)):
            raise BackupError("فایل پشتیبان کنترلی آماده بازیابی پیدا نشد: {}".format(name))

    attachment_names = metadata.get("attachments", [])
    if not isinstance(attachment_names, list):
        raise BackupError("فهرست فایل‌های ضمیمه در نسخه پشتیبان معتبر نیست.")
    for name in attachment_names:
        if not _safe_archive_name(name) or not str(name).startswith("attachments/"):
            raise BackupError("مسیر فایل ضمیمه برای بازیابی معتبر نیست.")
        staged = os.path.join(stage_root, *str(name).split("/"))
        if not os.path.isfile(staged):
            raise BackupError("فایل ضمیمه آماده بازیابی پیدا نشد: {}".format(name))

    rollback_root = os.path.join(stage_root, "rollback")
    os.makedirs(rollback_root, exist_ok=True)
    database_changes = []
    support_changes = []
    attachments_target = os.path.join(data_dir, "attachments")
    old_attachments = None
    attachments_installed = False
    had_attachments = os.path.isdir(attachments_target)
    try:
        for name in database_names:
            current = os.path.join(data_dir, name)
            rollback = os.path.join(rollback_root, name)
            existed = os.path.isfile(current)
            if existed:
                shutil.copy2(current, rollback)
            for suffix in ("-wal", "-shm"):
                sidecar = current + suffix
                if os.path.isfile(sidecar):
                    shutil.copy2(sidecar, rollback + suffix)
            staged = os.path.join(stage_root, "databases", name)
            # Register the rollback target before mutating the live database so
            # even a failure between sidecar removal and atomic replacement is recoverable.
            database_changes.append((name, existed))
            temp_target = current + ".restore_tmp"
            try:
                shutil.copy2(staged, temp_target)
                # A stale WAL/SHM from the live database must never be replayed
                # against the restored snapshot.
                for suffix in ("-wal", "-shm"):
                    sidecar = current + suffix
                    if os.path.exists(sidecar):
                        os.remove(sidecar)
                os.replace(temp_target, current)
            finally:
                if os.path.exists(temp_target):
                    os.remove(temp_target)

        staged_attachments = os.path.join(stage_root, "attachments")
        if metadata.get("has_attachment_store", os.path.isdir(staged_attachments)) and os.path.isdir(staged_attachments):
            if had_attachments:
                old_attachments = os.path.join(rollback_root, "attachments_old")
                if os.path.exists(old_attachments):
                    shutil.rmtree(old_attachments)
                os.replace(attachments_target, old_attachments)
            os.replace(staged_attachments, attachments_target)
            attachments_installed = True

        for name in support_names:
            current = os.path.join(data_dir, name)
            rollback = os.path.join(rollback_root, "support_" + name)
            existed = os.path.isfile(current)
            if existed:
                shutil.copy2(current, rollback)
            support_changes.append((name, existed))
            staged = os.path.join(stage_root, "support_files", name)
            temp_target = current + ".restore_tmp"
            shutil.copy2(staged, temp_target)
            os.replace(temp_target, current)

        # Cleanup failure must not turn a successfully applied restore into a rollback attempt.
        try:
            shutil.rmtree(stage_root, ignore_errors=True)
        except OSError:
            pass
        return {"restored": True, "databases": len(database_changes),
                "attachments": len(attachment_names), "support_files": len(support_names),
                "safety_backup": metadata.get("safety_backup", "")}
    except Exception as exc:
        # Restore prior databases, and remove newly introduced files that did not previously exist.
        for name, existed in reversed(database_changes):
            rollback = os.path.join(rollback_root, name)
            current = os.path.join(data_dir, name)
            try:
                if existed and os.path.isfile(rollback):
                    temp_restore = current + ".rollback_tmp"
                    shutil.copy2(rollback, temp_restore)
                    os.replace(temp_restore, current)
                elif not existed and os.path.exists(current):
                    os.remove(current)
                for suffix in ("-wal", "-shm"):
                    sidecar = current + suffix
                    saved_sidecar = rollback + suffix
                    if os.path.exists(sidecar):
                        os.remove(sidecar)
                    if os.path.isfile(saved_sidecar):
                        shutil.copy2(saved_sidecar, sidecar)
            except OSError:
                pass
        for name, existed in reversed(support_changes):
            current = os.path.join(data_dir, name)
            rollback = os.path.join(rollback_root, "support_" + name)
            try:
                if existed and os.path.isfile(rollback):
                    temp_restore = current + ".rollback_tmp"
                    shutil.copy2(rollback, temp_restore)
                    os.replace(temp_restore, current)
                elif not existed and os.path.exists(current):
                    os.remove(current)
            except OSError:
                pass
        if attachments_installed:
            try:
                if os.path.isdir(attachments_target):
                    shutil.rmtree(attachments_target)
                if old_attachments and os.path.isdir(old_attachments):
                    os.replace(old_attachments, attachments_target)
            except OSError:
                pass
        elif old_attachments and os.path.isdir(old_attachments):
            try:
                os.replace(old_attachments, attachments_target)
            except OSError:
                pass
        raise BackupError("بازیابی کامل نشد؛ تلاش برای بازگرداندن نسخه قبلی انجام شد: {}".format(exc))

def list_backups(destination_dir):
    """Return backups in ``destination_dir`` newest first as dicts."""
    if not destination_dir or not os.path.isdir(destination_dir):
        return []
    items = []
    for name in os.listdir(destination_dir):
        if name.startswith(BACKUP_PREFIX) and name.lower().endswith((".zip", ".rkbak")):
            path = os.path.join(destination_dir, name)
            try:
                stat = os.stat(path)
            except OSError:
                continue
            items.append({
                "name": name, "path": path, "size": stat.st_size,
                "modified": datetime.fromtimestamp(stat.st_mtime),
            })
    items.sort(key=lambda item: item["name"], reverse=True)
    return items


def delete_old_backups(destination_dir, retention_days, now=None):
    """Delete only this application's named ZIP backups older than the selected retention period."""
    from datetime import timedelta
    try:
        days = int(retention_days)
    except (TypeError, ValueError):
        raise BackupError("بازهٔ نگهداری پشتیبان معتبر نیست.")
    if days not in (10, 20, 30, 50, 90):
        raise BackupError("بازهٔ نگهداری باید ۱۰، ۲۰، ۳۰، ۵۰ یا ۹۰ روز باشد.")
    if not destination_dir or not os.path.isdir(destination_dir):
        return []
    now = now or datetime.now()
    cutoff = now - timedelta(days=days)
    deleted = []
    # Restrict cleanup to the exact application prefix and ZIP extension.
    for item in list_backups(destination_dir):
        path = item.get("path", "")
        try:
            if os.path.commonpath([os.path.abspath(destination_dir), os.path.abspath(path)]) != os.path.abspath(destination_dir):
                continue
            if item.get("modified") < cutoff and os.path.basename(path).startswith(BACKUP_PREFIX) and path.lower().endswith((".zip", ".rkbak")):
                os.remove(path)
                deleted.append(path)
        except (OSError, ValueError):
            continue
    return deleted
