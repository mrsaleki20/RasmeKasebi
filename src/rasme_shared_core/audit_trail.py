"""Append-only, hash-chained application audit trail for user-triggered mutations.

This log supplements document-specific audit tables. It intentionally records
operation metadata and safe identifiers rather than passwords, tokens, or full
personal-information payloads. The chain detects accidental/manual edits to
stored rows; it is not a substitute for OS-level protection of the data folder.
"""
import hashlib
import inspect
import json
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone

_MUTATION_PREFIXES = (
    "create_", "save_", "update_", "delete_", "remove_", "confirm_", "post_",
    "cancel_", "issue_", "allocate_", "reverse_", "apply_", "add_", "import_",
    "restore_", "close_fiscal", "reopen_", "set_", "record_", "upsert_", "attach_",
    "replace_", "mark_", "transfer_", "deliver_", "ship_", "receive_", "pay_",
    "collect_", "reconcile_", "assign_", "grant_", "revoke_", "deactivate_",
    "activate_", "approve_", "reject_", "void_", "archive_", "link_", "unlink_",
    "enable_", "disable_", "consume_", "adjust_", "edit_", "commit_", "withdraw_", "ensure_",
    "deposit_", "settle_", "register_", "finalize_", "return_", "complete_",
    "configure_", "change_", "lock_", "unlock_", "sync_", "migrate_", "start_",
    "create", "save", "update", "delete", "remove", "confirm", "post", "cancel",
    "insert_", "write_", "rename_", "reset_", "update_or_create", "create_or_update",
    "next_number", "allocate_in_transaction", "advance_to_at_least", "reserve_",
    "issue", "allocate", "reverse", "apply", "import", "restore", "record", "upsert",
    "attach", "replace", "transfer", "deliver", "ship", "receive", "pay", "collect",
    "reconcile", "assign", "grant", "revoke", "approve", "reject", "void", "archive",
    "adjust", "edit", "commit", "withdraw", "deposit", "settle", "register", "finalize",
    "complete", "return",
)
_SAFE_KEY_RE = re.compile(r"(?:^id$|_id$|(?:document|invoice|transaction|receipt|return|consignment|transfer|journal|cheque|account|party|warehouse|product|record|source|target|reference|operation|event)_?no$|(?:document|invoice|transaction|receipt|return|consignment|journal|cheque)_?no$|^(?:status|date|jalali_date|gregorian_date|amount_minor|final_amount_minor|gross_minor|net_amount_minor|currency_code|method_code|type_code|reason_code|quantity|line_count|count|result_code|party_code|document_type|sequence_type|last_value|minimum_value|generated_number|prefix)$)", re.I)
_SERVICE_TITLES = {
    "SalesService": "فروش", "PurchaseService": "خرید", "ConsignmentService": "محموله",
    "InventoryService": "انبار", "PartyService": "اشخاص و طرف‌حساب‌ها",
    "CatalogService": "کالاها و واحدها", "AccountingService": "حسابداری",
    "AccountingSyncService": "همگام‌سازی حسابداری", "FinancialSetupService": "صندوق و تنظیمات مالی",
    "ChequeService": "چک‌ها", "AttachmentService": "مدارک مستند",
    "IdentityService": "کاربران و هویت", "PhoneVerificationService": "تأیید شماره",
    "IdentityVerificationService": "احراز هویت", "MessagingService": "ارتباطات",
    "SampleDispatchService": "ارسال نمونه کالا", "DocumentNumberingService": "شماره‌گذاری اسناد",
    "IdentityDatabase": "کاربران و هویت", "BusinessProfileDatabase": "مشخصات بنگاه",
    "FinancialSetupDatabase": "تنظیمات مالی", "PartyDatabase": "اشخاص و طرف‌حساب‌ها",
    "AccountingDatabase": "حسابداری", "ChequeDatabase": "چک‌ها", "CatalogDatabase": "کالاها و واحدها",
    "InventoryDatabase": "انبار", "ConsignmentDatabase": "محموله‌ها", "PurchaseDatabase": "خرید",
    "SalesDatabase": "فروش",
}
_ACTION_TITLES = (
    ("create", "ایجاد"), ("save", "ذخیره"), ("update", "اصلاح"), ("edit", "ویرایش"),
    ("delete", "حذف"), ("remove", "حذف"), ("confirm", "تأیید"), ("post", "قطعی‌سازی/ثبت"),
    ("cancel", "لغو"), ("reverse", "برگشت/معکوس‌سازی"), ("return", "برگشت"),
    ("approve", "تصویب"), ("reject", "رد"), ("allocate", "تخصیص"), ("transfer", "انتقال"),
    ("settle", "تسویه"), ("receive", "دریافت"), ("pay", "پرداخت"), ("collect", "وصول"),
    ("deliver", "تحویل"), ("issue", "صدور"), ("adjust", "اصلاح موجودی/مانده"),
    ("attach", "افزودن مدرک"), ("replace", "جایگزینی"), ("assign", "واگذاری"),
    ("reserve", "رزرو/تخصیص شماره"),
    ("grant", "اعطای دسترسی"), ("revoke", "لغو دسترسی"), ("import", "ورود گروهی"),
    ("restore", "بازیابی"), ("register", "ثبت"), ("finalize", "نهایی‌سازی"),
    ("activate", "فعال‌سازی"), ("deactivate", "غیرفعال‌سازی"), ("set", "تنظیم"),
    ("record", "ثبت"), ("apply", "اعمال"), ("upsert", "ثبت/اصلاح"),
)


def _json_default(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)[:160]


def _short_safe_summary(method, args, kwargs, result=None):
    """Make a small safe summary from signature-bound parameters and result."""
    selected = {}
    try:
        signature = inspect.signature(method)
        bound = signature.bind_partial(*args, **kwargs)
        values = bound.arguments
    except (TypeError, ValueError):
        values = dict(kwargs or {})
    changed_fields = set()
    method_name = str(getattr(method, "__name__", "") or "").lower()
    track_fields = method_name.startswith(("create", "update", "edit", "save", "set", "change",
                                           "replace", "configure", "add", "insert", "register",
                                           "issue", "post", "import", "delete", "remove"))
    container_names = {"values", "data", "fields", "payload", "record", "details", "metadata", "body", "request"}
    secret_terms = ("password", "secret", "token", "mobile", "phone", "email", "national",
                    "payload_json", "license_key", "api_key", "private_key", "credential", "authorization")
    for key, value in values.items():
        lowered = str(key).lower()
        if track_fields and lowered not in container_names and re.match(r"^[a-zA-Z][a-zA-Z0-9_]{0,59}$", str(key)):
            changed_fields.add(str(key))
        if any(secret in lowered for secret in secret_terms) or lowered.endswith("_key"):
            continue
        if isinstance(value, dict):
            nested = {}
            for nested_key, nested_value in value.items():
                k = str(nested_key)
                lk = k.lower()
                # Record the name of changed fields even when their values are
                # intentionally omitted (phones, e-mails, credentials, addresses).
                if track_fields and re.match(r"^[a-zA-Z][a-zA-Z0-9_]{0,59}$", k):
                    changed_fields.add(k)
                if any(secret in lk for secret in secret_terms + ("name", "address")) or lk.endswith("_key"):
                    continue
                if _SAFE_KEY_RE.search(lk):
                    nested[k] = _json_default(nested_value)
            if nested:
                selected[str(key)] = nested
        elif isinstance(value, (list, tuple)):
            # Never serialize full payload rows. Record only the presence/count of
            # detail collections so an auditor can see the size of the change.
            if track_fields and value and lowered in ("lines", "items", "entries", "allocations", "details", "rows"):
                selected[str(key) + "_count"] = len(value)
        elif isinstance(value, (str, int, float, bool)) or value is None:
            if _SAFE_KEY_RE.search(lowered):
                selected[str(key)] = _json_default(value)
    if changed_fields:
        selected["changed_fields"] = sorted(changed_fields)[:60]
    if isinstance(result, dict):
        for key in ("id", "invoice_id", "proforma_id", "transaction_id", "consignment_id", "return_id", "journal_id", "document_id", "account_id", "party_id", "record_id", "document_no", "invoice_no", "transaction_no", "reference_no", "status"):
            value = result.get(key)
            if value not in (None, "") and key not in selected:
                selected["result_" + key] = _json_default(value)
    elif isinstance(result, (str, int)) and result:
        selected.setdefault("result_reference", _json_default(result))
    return selected


def _result_reference(args, kwargs, result):
    if isinstance(result, dict):
        for key in ("id", "invoice_id", "proforma_id", "transaction_id", "consignment_id", "return_id", "journal_id", "document_id", "account_id", "party_id", "record_id", "document_no", "invoice_no", "transaction_no", "reference_no"):
            if result.get(key) not in (None, ""):
                return str(result[key])[:120]
    for key in ("document_id", "invoice_id", "transaction_id", "consignment_id", "return_id", "journal_id", "account_id", "party_id", "document_no", "invoice_no", "transaction_no", "reference_no", "id"):
        value = kwargs.get(key)
        if value not in (None, "") and not isinstance(value, (dict, list, tuple)):
            return str(value)[:120]
    return ""


class AuditTrailService(object):
    """SQLite-backed append-only operation journal with a verifiable hash chain."""

    def __init__(self, data_directory):
        self.data_directory = os.path.abspath(str(data_directory))
        os.makedirs(self.data_directory, exist_ok=True)
        self.path = os.path.join(self.data_directory, "audit_trail.sqlite3")
        self._local = threading.local()
        self._init_schema()

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self):
        with self._connect() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS audit_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                occurred_at TEXT NOT NULL,
                actor_user_id TEXT NOT NULL,
                actor_name TEXT NOT NULL,
                area TEXT NOT NULL,
                action TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                summary_json TEXT NOT NULL,
                outcome TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                event_hash TEXT NOT NULL UNIQUE
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_audit_time ON audit_events(occurred_at DESC,sequence DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_audit_actor ON audit_events(actor_user_id,sequence DESC)")
            conn.execute("CREATE TRIGGER IF NOT EXISTS audit_events_no_update BEFORE UPDATE ON audit_events BEGIN SELECT RAISE(ABORT,'audit trail is append-only'); END")
            conn.execute("CREATE TRIGGER IF NOT EXISTS audit_events_no_delete BEFORE DELETE ON audit_events BEGIN SELECT RAISE(ABORT,'audit trail is append-only'); END")

    def is_inside_operation(self):
        return bool(getattr(self._local, "depth", 0))

    def _enter_operation(self):
        self._local.depth = int(getattr(self._local, "depth", 0)) + 1

    def _leave_operation(self):
        self._local.depth = max(0, int(getattr(self._local, "depth", 1)) - 1)

    def _write_failure_fallback(self, actor_user_id, actor_name, area, action,
                                entity_type="", entity_id="", summary=None,
                                outcome="ناموفق", error_type=""):
        """Preserve who/when/what metadata if the SQLite audit log is unavailable."""
        path = os.path.join(self.data_directory, "audit_trail_failures.log")
        payload = {
            "occurred_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "actor_user_id": str(actor_user_id or "unknown")[:120],
            "actor_name": str(actor_name or "کاربر نامشخص")[:120],
            "area": str(area or "سایر عملیات")[:120],
            "action": str(action or "عملیات")[:160],
            "entity_type": str(entity_type or "سند/رکورد")[:120],
            "entity_id": str(entity_id or "")[:120],
            "summary": summary or {}, "outcome": str(outcome or "نامشخص")[:100],
            "audit_error_type": str(error_type or "UnknownError")[:100],
        }
        try:
            with open(path, "a", encoding="utf-8") as stream:
                stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                        default=_json_default) + "\n")
            return True
        except Exception:
            return False

    def record_event(self, actor_user_id, actor_name, area, action, entity_type="", entity_id="", summary=None, outcome="موفق"):
        occurred_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        summary_json = json.dumps(summary or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=_json_default)
        payload = {
            "event_id": str(uuid.uuid4()), "occurred_at": occurred_at,
            "actor_user_id": str(actor_user_id or "unknown")[:120],
            "actor_name": str(actor_name or "کاربر نامشخص")[:120],
            "area": str(area or "سایر عملیات")[:120], "action": str(action or "عملیات")[:160],
            "entity_type": str(entity_type or "سند/رکورد")[:120], "entity_id": str(entity_id or "")[:120],
            "summary_json": summary_json, "outcome": str(outcome or "موفق")[:80],
        }
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            previous = conn.execute("SELECT event_hash FROM audit_events ORDER BY sequence DESC LIMIT 1").fetchone()
            previous_hash = str(previous[0]) if previous else "0" * 64
            event_hash = hashlib.sha256((previous_hash + "\n" + payload_json).encode("utf-8")).hexdigest()
            conn.execute("""INSERT INTO audit_events(
                event_id,occurred_at,actor_user_id,actor_name,area,action,entity_type,entity_id,
                summary_json,outcome,previous_hash,payload_json,event_hash
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                payload["event_id"], payload["occurred_at"], payload["actor_user_id"], payload["actor_name"],
                payload["area"], payload["action"], payload["entity_type"], payload["entity_id"],
                payload["summary_json"], payload["outcome"], previous_hash, payload_json, event_hash,
            ))
            conn.commit()
            return event_hash
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def list_events(self, search="", limit=3000):
        """List newest audit rows; pass limit=None to retrieve the complete matching history.

        The interactive screen remains bounded for responsiveness, while exports and
        compliance reviews can access older rows instead of silently stopping at 20k.
        """
        if limit is None:
            sql = "SELECT * FROM audit_events ORDER BY sequence DESC"
            parameters = ()
        else:
            safe_limit = max(1, min(int(limit or 3000), 20000))
            sql = "SELECT * FROM audit_events ORDER BY sequence DESC LIMIT ?"
            parameters = (safe_limit,)
        conn = self._connect()
        try:
            rows = conn.execute(sql, parameters).fetchall()
            records = [dict(row) for row in rows]
        finally:
            conn.close()
        query = str(search or "").strip().casefold()
        if query:
            records = [row for row in records if query in " ".join(str(row.get(k) or "") for k in (
                "sequence", "event_id", "actor_name", "actor_user_id", "area", "action", "entity_type",
                "entity_id", "summary_json", "outcome", "occurred_at", "previous_hash", "event_hash"
            )).casefold()]
        return records

    def verify_chain(self):
        conn = self._connect()
        try:
            rows = conn.execute("""SELECT sequence, event_id, occurred_at, actor_user_id, actor_name,
                area, action, entity_type, entity_id, summary_json, outcome,
                previous_hash, payload_json, event_hash
                FROM audit_events ORDER BY sequence ASC""").fetchall()
        finally:
            conn.close()
        previous_hash = "0" * 64
        expected_sequence = 1
        indexed_fields = ("event_id", "occurred_at", "actor_user_id", "actor_name", "area", "action",
                          "entity_type", "entity_id", "summary_json", "outcome")
        for row in rows:
            sequence = int(row["sequence"])
            if sequence != expected_sequence:
                return {"ok": False, "count": len(rows), "broken_sequence": sequence, "reason": "sequence_gap"}
            if row["previous_hash"] != previous_hash:
                return {"ok": False, "count": len(rows), "broken_sequence": sequence, "reason": "previous_hash_mismatch"}
            computed = hashlib.sha256((previous_hash + "\n" + row["payload_json"]).encode("utf-8")).hexdigest()
            if computed != row["event_hash"]:
                return {"ok": False, "count": len(rows), "broken_sequence": sequence, "reason": "event_hash_mismatch"}
            try:
                payload = json.loads(row["payload_json"])
            except ValueError:
                return {"ok": False, "count": len(rows), "broken_sequence": sequence, "reason": "invalid_payload"}
            if payload.get("occurred_at") is None or payload.get("actor_user_id") is None or payload.get("event_id") is None:
                return {"ok": False, "count": len(rows), "broken_sequence": sequence, "reason": "payload_missing_fields"}
            # Detect tampering with indexed/query columns, not only the hashed JSON.
            for field in indexed_fields:
                if str(row[field] if row[field] is not None else "") != str(payload.get(field) if payload.get(field) is not None else ""):
                    return {"ok": False, "count": len(rows), "broken_sequence": sequence,
                            "reason": "indexed_field_mismatch:" + field}
            previous_hash = computed
            expected_sequence += 1
        return {"ok": True, "count": len(rows), "broken_sequence": None, "reason": ""}

    @staticmethod
    def _action_title(method_name):
        value = str(method_name or "عملیات").strip()
        for prefix, title in _ACTION_TITLES:
            if value == prefix or value.startswith(prefix + "_"):
                remainder = value[len(prefix):].strip("_").replace("_", " ")
                return title + (" — " + remainder if remainder else "")
        return value.replace("_", " ")

    def instrument_service(self, service, actor_getter):
        """Wrap likely service mutation methods. Read-only methods are untouched."""
        if service is None:
            return 0
        wrapped_count = 0
        service_class = service.__class__.__name__
        area = _SERVICE_TITLES.get(service_class, service_class.replace("Service", "").replace("Database", "").strip() or "سایر عملیات")
        for method_name in dir(service):
            if method_name.startswith("_") or not method_name.startswith(_MUTATION_PREFIXES):
                continue
            try:
                original = getattr(service, method_name)
            except Exception:
                continue
            if not callable(original):
                continue
            if getattr(original, "_rasme_audit_wrapped", False):
                # Services may survive a user-session change. Refresh the actor/logger
                # context rather than retaining the identity from a previous login.
                try:
                    original._rasme_audit_context = (self, actor_getter)
                except Exception:
                    pass
                continue
            def make_wrapper(bound_method, name, section):
                def wrapper(*args, **kwargs):
                    audit_service, current_actor_getter = getattr(
                        wrapper, "_rasme_audit_context", (self, actor_getter)
                    )
                    if audit_service.is_inside_operation():
                        return bound_method(*args, **kwargs)
                    actor_id, actor_name = current_actor_getter()
                    audit_service._enter_operation()
                    try:
                        try:
                            result = bound_method(*args, **kwargs)
                        except Exception as exc:
                            failure_summary = _short_safe_summary(bound_method, args, kwargs)
                            entity_ref = _result_reference(args, kwargs, None)
                            try:
                                audit_service.record_event(actor_id, actor_name, section, audit_service._action_title(name),
                                    entity_type=section, entity_id=entity_ref, summary=failure_summary,
                                    outcome="ناموفق: " + exc.__class__.__name__)
                            except Exception as audit_exc:
                                audit_service._write_failure_fallback(
                                    actor_id, actor_name, section, audit_service._action_title(name),
                                    entity_type=section, entity_id=entity_ref, summary=failure_summary,
                                    outcome="ناموفق: " + exc.__class__.__name__,
                                    error_type=audit_exc.__class__.__name__)
                            raise
                        try:
                            audit_service.record_event(actor_id, actor_name, section, audit_service._action_title(name),
                                entity_type=section, entity_id=_result_reference(args, kwargs, result),
                                summary=_short_safe_summary(bound_method, args, kwargs, result), outcome="موفق")
                        except Exception as audit_exc:
                            # Never break an otherwise committed business operation; preserve
                            # safe metadata in a fallback file if the SQLite journal is unavailable.
                            audit_service._write_failure_fallback(
                                actor_id, actor_name, section, audit_service._action_title(name),
                                entity_type=section, entity_id=_result_reference(args, kwargs, result),
                                summary=_short_safe_summary(bound_method, args, kwargs, result),
                                outcome="موفق؛ ثبت زنجیرهٔ ممیزی ناموفق",
                                error_type=audit_exc.__class__.__name__)
                        return result
                    finally:
                        audit_service._leave_operation()
                wrapper._rasme_audit_wrapped = True
                wrapper._rasme_audit_context = (self, actor_getter)
                wrapper.__name__ = getattr(bound_method, "__name__", name)
                wrapper.__doc__ = getattr(bound_method, "__doc__", None)
                return wrapper
            try:
                setattr(service, method_name, make_wrapper(original, method_name, area))
                wrapped_count += 1
            except Exception:
                continue
        return wrapped_count
