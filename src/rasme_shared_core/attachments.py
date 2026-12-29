"""Shared, document-linked attachment storage for Rasme Kasebi.

Files are stored as immutable SHA-256 blobs below ``data_dir/attachments``.
Metadata and audit history live in ``attachments.sqlite3`` at the data root,
so the regular backup flow can include the index and the binary payloads.
There is deliberately no application-level file-count or file-size ceiling.
"""
from __future__ import absolute_import

import hashlib
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import uuid
from datetime import datetime, timezone


class AttachmentError(ValueError):
    """A file could not be attached, opened, replaced, or removed."""


_ENTITY_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,47}$")
_CHUNK = 1024 * 1024
_LOCK = threading.RLock()


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _id():
    return str(uuid.uuid4())


def _safe_text(value, maximum=512):
    result = str(value or "").replace("\x00", "").strip()
    if not result:
        raise AttachmentError("نام فایل یا شناسه سند خالی است.")
    if len(result) > maximum:
        raise AttachmentError("نام فایل یا شناسه سند بیش از حد طولانی است.")
    return result


def _entity(entity_type, entity_id):
    kind = _safe_text(entity_type, 48).lower()
    if not _ENTITY_RE.match(kind):
        raise AttachmentError("نوع سند برای ضمیمه معتبر نیست.")
    return kind, _safe_text(entity_id, 256)


class AttachmentService(object):
    """Stores any file type against a stable document type + document ID."""

    def __init__(self, data_directory):
        self.data_directory = os.path.abspath(str(data_directory))
        if not os.path.isdir(self.data_directory):
            os.makedirs(self.data_directory)
        self.database_path = os.path.join(self.data_directory, "attachments.sqlite3")
        self.storage_directory = os.path.join(self.data_directory, "attachments")
        self.blob_directory = os.path.join(self.storage_directory, "blobs")
        if not os.path.isdir(self.blob_directory):
            os.makedirs(self.blob_directory)
        self._initialize()

    def _connect(self):
        conn = sqlite3.connect(self.database_path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    def _initialize(self):
        with _LOCK:
            conn = self._connect()
            try:
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS attachments (
                        id TEXT PRIMARY KEY,
                        entity_type TEXT NOT NULL,
                        entity_id TEXT NOT NULL,
                        title TEXT NOT NULL,
                        original_name TEXT NOT NULL,
                        relative_path TEXT NOT NULL,
                        mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
                        size_bytes INTEGER NOT NULL CHECK(size_bytes >= 0),
                        sha256 TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        created_by TEXT NOT NULL DEFAULT '',
                        updated_at TEXT NOT NULL,
                        updated_by TEXT NOT NULL DEFAULT '',
                        is_deleted INTEGER NOT NULL DEFAULT 0 CHECK(is_deleted IN (0,1)),
                        deleted_at TEXT,
                        deleted_by TEXT NOT NULL DEFAULT ''
                    );
                    CREATE INDEX IF NOT EXISTS ix_attachments_document
                        ON attachments(entity_type, entity_id, is_deleted, created_at);
                    CREATE TABLE IF NOT EXISTS attachment_audit (
                        id TEXT PRIMARY KEY,
                        attachment_id TEXT NOT NULL,
                        entity_type TEXT NOT NULL,
                        entity_id TEXT NOT NULL,
                        action TEXT NOT NULL,
                        old_name TEXT NOT NULL DEFAULT '',
                        new_name TEXT NOT NULL DEFAULT '',
                        old_sha256 TEXT NOT NULL DEFAULT '',
                        new_sha256 TEXT NOT NULL DEFAULT '',
                        occurred_at TEXT NOT NULL,
                        actor_user_id TEXT NOT NULL DEFAULT '',
                        details_json TEXT NOT NULL DEFAULT '{}'
                    );
                    CREATE INDEX IF NOT EXISTS ix_attachment_audit_document
                        ON attachment_audit(entity_type, entity_id, occurred_at);
                    CREATE TRIGGER IF NOT EXISTS trg_attachment_audit_no_update
                        BEFORE UPDATE ON attachment_audit BEGIN
                        SELECT RAISE(ABORT, 'attachment audit is immutable'); END;
                    CREATE TRIGGER IF NOT EXISTS trg_attachment_audit_no_delete
                        BEFORE DELETE ON attachment_audit BEGIN
                        SELECT RAISE(ABORT, 'attachment audit is immutable'); END;
                """)
            finally:
                conn.close()

    def _store_blob(self, source_path):
        source_path = os.path.abspath(str(source_path))
        if not os.path.isfile(source_path):
            raise AttachmentError("فایل انتخاب‌شده پیدا نشد: {}".format(source_path))
        digest = hashlib.sha256()
        temp_dir = self.blob_directory
        fd, temp_path = tempfile.mkstemp(prefix=".upload_", dir=temp_dir)
        size = 0
        try:
            with os.fdopen(fd, "wb") as dst, open(source_path, "rb") as src:
                while True:
                    chunk = src.read(_CHUNK)
                    if not chunk:
                        break
                    dst.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                dst.flush()
                try:
                    os.fsync(dst.fileno())
                except OSError:
                    pass
            checksum = digest.hexdigest()
            extension = os.path.splitext(os.path.basename(source_path))[1].lower()
            if not re.match(r"^\.[a-z0-9]{1,12}$", extension):
                extension = ""
            relative = os.path.join("attachments", "blobs", checksum[:2], checksum + extension).replace("\\", "/")
            destination = os.path.join(self.data_directory, *relative.split("/"))
            parent = os.path.dirname(destination)
            if not os.path.isdir(parent):
                os.makedirs(parent)
            if os.path.exists(destination):
                os.remove(temp_path)
            else:
                os.replace(temp_path, destination)
            return relative, size, checksum
        except Exception:
            try:
                os.remove(temp_path)
            except OSError:
                pass
            raise

    def _audit(self, conn, attachment_id, entity_type, entity_id, action,
               old_name="", new_name="", old_hash="", new_hash="", actor="", details=None):
        conn.execute("""INSERT INTO attachment_audit(
            id,attachment_id,entity_type,entity_id,action,old_name,new_name,
            old_sha256,new_sha256,occurred_at,actor_user_id,details_json
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (_id(), str(attachment_id), entity_type, entity_id, action,
             old_name or "", new_name or "", old_hash or "", new_hash or "",
             _now(), str(actor or ""), json.dumps(details or {}, ensure_ascii=False)))

    def add_file(self, entity_type, entity_id, source_path, actor_user_id="", title=None):
        kind, doc_id = _entity(entity_type, entity_id)
        source_path = os.path.abspath(str(source_path))
        filename = _safe_text(os.path.basename(source_path), 512)
        relative, size, checksum = self._store_blob(source_path)
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        now = _now()
        attachment_id = _id()
        display_title = _safe_text(title or filename, 512)
        with _LOCK:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""INSERT INTO attachments(
                    id,entity_type,entity_id,title,original_name,relative_path,mime_type,
                    size_bytes,sha256,created_at,created_by,updated_at,updated_by
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (attachment_id,kind,doc_id,display_title,filename,relative,mime,size,
                     checksum,now,str(actor_user_id or ""),now,str(actor_user_id or "")))
                self._audit(conn,attachment_id,kind,doc_id,"add",new_name=filename,
                            new_hash=checksum,actor=actor_user_id,details={"size_bytes":size,"mime_type":mime})
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        return self.get(attachment_id)

    def add_files(self, entity_type, entity_id, source_paths, actor_user_id=""):
        result = []
        for path in source_paths or ():
            result.append(self.add_file(entity_type, entity_id, path, actor_user_id))
        return result

    def list_for_document(self, entity_type, entity_id, include_deleted=False):
        kind, doc_id = _entity(entity_type, entity_id)
        conn = self._connect()
        try:
            sql = "SELECT * FROM attachments WHERE entity_type=? AND entity_id=?"
            args = [kind, doc_id]
            if not include_deleted:
                sql += " AND is_deleted=0"
            sql += " ORDER BY created_at,id"
            return [dict(row) for row in conn.execute(sql, args).fetchall()]
        finally:
            conn.close()

    def counts_for_documents(self, entity_type, entity_ids):
        """Return active attachment counts for a batch of document IDs.

        A single grouped query is used so list screens do not issue one query
        per row when displaying the paperclip/attachment indicator.
        """
        kind = _safe_text(entity_type, 48).lower()
        if not _ENTITY_RE.match(kind):
            raise AttachmentError("نوع سند برای ضمیمه معتبر نیست.")
        ids = []
        seen = set()
        for value in entity_ids or ():
            if value is None:
                continue
            doc_id = _safe_text(value, 256)
            if doc_id not in seen:
                ids.append(doc_id)
                seen.add(doc_id)
        if not ids:
            return {}
        # Keep each query below SQLite's conservative 999-parameter ceiling,
        # including installations that ship with older SQLite versions.
        result = {}
        conn = self._connect()
        try:
            for offset in range(0, len(ids), 800):
                batch = ids[offset:offset + 800]
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(
                    "SELECT entity_id, COUNT(*) AS attachment_count FROM attachments "
                    "WHERE entity_type=? AND is_deleted=0 AND entity_id IN ({}) "
                    "GROUP BY entity_id".format(placeholders),
                    [kind] + batch,
                ).fetchall()
                result.update({str(row["entity_id"]): int(row["attachment_count"]) for row in rows})
            return result
        finally:
            conn.close()

    def get(self, attachment_id):
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM attachments WHERE id=?", (str(attachment_id),)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def file_path(self, attachment_id):
        row = self.get(attachment_id)
        if not row or row["is_deleted"]:
            raise AttachmentError("فایل ضمیمه‌شده در دسترس نیست.")
        path = os.path.abspath(os.path.join(self.data_directory, *row["relative_path"].replace("\\", "/").split("/")))
        root = os.path.abspath(self.storage_directory) + os.sep
        if not path.startswith(root) or not os.path.isfile(path):
            raise AttachmentError("محتوای فایل ضمیمه پیدا نشد؛ نسخه پشتیبان را بررسی کنید.")
        return path

    def replace_file(self, attachment_id, source_path, actor_user_id=""):
        old = self.get(attachment_id)
        if not old or old["is_deleted"]:
            raise AttachmentError("فایل ضمیمه برای جایگزینی پیدا نشد.")
        filename = _safe_text(os.path.basename(str(source_path)), 512)
        relative, size, checksum = self._store_blob(source_path)
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        now = _now()
        with _LOCK:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""UPDATE attachments SET original_name=?,relative_path=?,mime_type=?,
                    size_bytes=?,sha256=?,updated_at=?,updated_by=? WHERE id=? AND is_deleted=0""",
                    (filename,relative,mime,size,checksum,now,str(actor_user_id or ""),str(attachment_id)))
                self._audit(conn,attachment_id,old["entity_type"],old["entity_id"],"replace",
                    old_name=old["original_name"],new_name=filename,old_hash=old["sha256"],
                    new_hash=checksum,actor=actor_user_id,details={"old_size":old["size_bytes"],"new_size":size})
                conn.commit()
            except Exception:
                conn.rollback(); raise
            finally:
                conn.close()
        return self.get(attachment_id)

    def rename(self, attachment_id, title, actor_user_id=""):
        title = _safe_text(title, 512)
        old = self.get(attachment_id)
        if not old or old["is_deleted"]:
            raise AttachmentError("فایل ضمیمه پیدا نشد.")
        with _LOCK:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("UPDATE attachments SET title=?,updated_at=?,updated_by=? WHERE id=?",
                             (title,_now(),str(actor_user_id or ""),str(attachment_id)))
                self._audit(conn,attachment_id,old["entity_type"],old["entity_id"],"rename",
                    old_name=old["title"],new_name=title,old_hash=old["sha256"],new_hash=old["sha256"],
                    actor=actor_user_id)
                conn.commit()
            except Exception:
                conn.rollback(); raise
            finally:
                conn.close()
        return self.get(attachment_id)

    def delete(self, attachment_id, actor_user_id=""):
        old = self.get(attachment_id)
        if not old or old["is_deleted"]:
            return False
        now = _now()
        with _LOCK:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""UPDATE attachments SET is_deleted=1,deleted_at=?,deleted_by=?,
                    updated_at=?,updated_by=? WHERE id=? AND is_deleted=0""",
                    (now,str(actor_user_id or ""),now,str(actor_user_id or ""),str(attachment_id)))
                self._audit(conn,attachment_id,old["entity_type"],old["entity_id"],"delete",
                    old_name=old["original_name"],new_name="",old_hash=old["sha256"],new_hash="",
                    actor=actor_user_id)
                conn.commit()
            except Exception:
                conn.rollback(); raise
            finally:
                conn.close()
        return True

    def delete_for_document(self, entity_type, entity_id, actor_user_id=""):
        """Soft-delete every active attachment of a removed draft document."""
        rows = self.list_for_document(entity_type, entity_id)
        deleted = 0
        for row in rows:
            if self.delete(row["id"], actor_user_id):
                deleted += 1
        return deleted

    def audit_for_document(self, entity_type, entity_id):
        kind, doc_id = _entity(entity_type, entity_id)
        conn = self._connect()
        try:
            rows = conn.execute("""SELECT * FROM attachment_audit
                WHERE entity_type=? AND entity_id=? ORDER BY occurred_at,id""", (kind,doc_id)).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()
