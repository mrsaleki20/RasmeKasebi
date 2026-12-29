"""Owner-only, backup-first removal of a supported document and its operational chain.

This service is deliberately fail-closed. It never removes party/product/account master
records; only a narrowly supported root document and linked transactional rows are eligible.
A separate recovery snapshot and minimal owner-operation audit are retained outside normal
business tables so an accidental purge can be recovered and the authority can be verified.
"""
from __future__ import print_function

import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
from collections import defaultdict
from pathlib import Path


class DocumentChainPurgeError(ValueError):
    """The requested chain purge is unsafe, unsupported, or incomplete."""


_LINK_COLUMNS = frozenset((
    "journal_id", "last_journal_id", "accounting_journal_id", "accounting_journal_line_id",
    "reversal_journal_id", "reversal_of_journal_id",
    "reverses_journal_id", "source_journal_id", "original_journal_id", "revised_from_journal_id",
    "replaces_journal_id", "adjusts_journal_id", "source_id", "source_document_id",
    "document_id", "invoice_id", "invoice_line_id", "sales_invoice_id", "purchase_invoice_id",
    "sales_invoice_line_id", "purchase_invoice_line_id", "source_invoice_id", "transaction_id",
    "cash_transaction_id", "receipt_id", "payment_id", "entry_id", "commission_entry_id",
    "broker_commission_entry_id", "owner_commission_entry_id", "line_id", "sale_line_id",
    "purchase_line_id", "sales_line_id", "invoice_line_id", "source_line_id", "event_id",
    "outbox_id", "return_id", "proforma_id", "delivery_note_id", "voucher_id",
    "accounting_document_id", "inventory_document_id", "inventory_event_id", "valuation_event_id",
    "movement_id", "consignment_id", "consignment_return_id", "consignment_line_id",
    "purchase_return_id", "sales_return_id", "return_line_id", "transport_cost_id",
    "inventory_source_id", "adjustment_id", "reversal_id", "revision_id", "revision_of_id",
    "component_id", "allocation_id", "attachment_id", "entity_id", "related_document_id",
    "reference_id", "reference_document_id", "parent_document_id", "original_transaction_id",
    "replacement_transaction_id", "lifecycle_source_transaction_id", "lifecycle_replacement_transaction_id",
    "journal_source_id", "linked_journal_id", "source_journal_entry_id", "cash_receipt_id",
    "cash_payment_id", "advance_application_id", "application_id", "valuation_outbox_id",
    "external_event_id", "ledger_id", "event_key",
))

# Tables that represent persistent business identities/configuration rather than a document chain.
_MASTER_TABLES = frozenset((
    "parties", "party_roles", "party_roles_v6", "party_audit", "users", "roles", "cheques",
    "permissions", "user_permissions", "chart_of_accounts", "financial_accounts",
    "financial_account_ledger_links", "products", "catalog_products", "units", "catalog_units",
    "product_units", "warehouses", "business_profiles", "business_profile", "settings",
    "schema_migrations", "accounting_schema_migrations", "purchase_schema_migrations",
    "sales_schema_migrations", "consignment_schema_migrations", "inventory_schema_migrations",
    "catalog_schema_migrations", "identity_schema_migrations", "finance_schema_migrations",
))

_SUPPORTED_MANUAL = frozenset(("manual_adjustment", "party_adjustment", "consignment_adjustment", "invoice_adjustment"))
_LINK_JSON_FIELDS = frozenset((
    "sales_invoice_id", "sales_line_id", "sales_return_id", "return_id", "return_line_id",
    "purchase_invoice_id", "purchase_line_id", "original_external_event_id", "external_event_id",
    "invoice_id", "source_document_id", "source_invoice_id", "revision_id",
))


def _identifier(value):
    return '"{}"'.format(str(value).replace('"', '""'))


def _digits(value):
    try:
        from rasme_shared_core.persian_text import to_standard_digits
        value = to_standard_digits(str(value or ""))
    except Exception:
        value = str(value or "")
    return value


def _now_stamp():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class OwnerDocumentChainPurgeService(object):
    """Perform a highly-confirmed owner-only hard purge of a supported document chain."""

    def __init__(self, data_directory, accounting_service, sales_service=None, purchase_service=None):
        self.data_directory = Path(str(data_directory or "")).expanduser().resolve()
        self.accounting_service = accounting_service
        self.sales_service = sales_service
        self.purchase_service = purchase_service

    def _is_owner(self, actor_user_id):
        checker = getattr(self.accounting_service, "is_system_owner", None)
        if not callable(checker):
            return False
        try:
            return bool(checker(str(actor_user_id or "")))
        except Exception:
            return False

    def _require_owner(self, actor_user_id):
        if not self._is_owner(actor_user_id):
            raise DocumentChainPurgeError("حذف کامل زنجیرهٔ سند فقط برای حساب فعال مدیر اصلی مجاز است.")

    def _database_paths(self):
        if not self.data_directory.is_dir():
            raise DocumentChainPurgeError("مسیر پایگاه‌های داده معتبر نیست؛ حذف کامل انجام نشد.")
        found = {}
        for path in self.data_directory.iterdir():
            if not path.is_file() or path.suffix.lower() not in (".sqlite3", ".sqlite", ".db"):
                continue
            found[path.name.lower()] = path.resolve()
        if not found:
            raise DocumentChainPurgeError("هیچ پایگاه دادهٔ عملیاتی در مسیر برنامه پیدا نشد.")
        return found

    @staticmethod
    def _find_db(paths, preferred):
        preferred = str(preferred or "").lower()
        for name, path in paths.items():
            if name == preferred or name.startswith(preferred.rsplit(".", 1)[0] + "."):
                return path
        return None

    def _resolve_root(self, journal_id):
        journal = self.accounting_service.get_journal(str(journal_id or ""))
        if not journal:
            raise DocumentChainPurgeError("سند حسابداری انتخاب‌شده دیگر پیدا نمی‌شود.")
        paths = self._database_paths()
        account_path = self._find_db(paths, "accounting.sqlite3")
        if not account_path:
            raise DocumentChainPurgeError("پایگاه دفترکل پیدا نشد؛ هیچ تغییری انجام نشد.")
        source_module = str(journal.get("source_module") or "")
        source_type = str(journal.get("source_type") or "")
        source_id = str(journal.get("source_id") or "").strip()
        roots = [{"path": account_path, "table": "accounting_journals", "id": str(journal.get("id") or journal_id)}]
        handler = "manual"
        if source_module == "sales" and source_type in ("receivable_invoice", "receivable_invoice_revision") and source_id:
            db_path = self._find_db(paths, "sales.sqlite3")
            if not db_path:
                raise DocumentChainPurgeError("پایگاه فاکتورهای فروش پیدا نشد؛ حذف متوقف شد.")
            roots.append({"path": db_path, "table": "sales_invoices", "id": source_id})
            handler = "sales_invoice"
        elif source_module == "purchases" and source_type in ("payable_invoice", "payable_invoice_revision") and source_id:
            db_path = self._find_db(paths, "purchases.sqlite3")
            if not db_path:
                raise DocumentChainPurgeError("پایگاه فاکتورهای خرید پیدا نشد؛ حذف متوقف شد.")
            roots.append({"path": db_path, "table": "purchase_invoices", "id": source_id})
            handler = "purchase_invoice"
        elif source_module == "cashbank" and source_type in ("cash_receipt", "cash_payment") and source_id:
            roots.append({"path": account_path, "table": "cash_transactions", "id": source_id})
            handler = "cash_transaction"
        elif source_type == "invoice_adjustment" and source_module in ("sales", "purchases"):
            # This is an adjustment document that references an invoice; the invoice itself is
            # deliberately not a root and therefore will not be deleted with the adjustment.
            handler = "manual"
        elif source_type in ("manual_adjustment", "party_adjustment") and source_module in ("manual", "accounting", "party"):
            # Adjustment journals may mention a party, but must never delete that master record.
            handler = "manual"
        elif source_type == "consignment_adjustment" and source_module in ("manual", "accounting", "consignment"):
            # The consignment is an external source/master, not part of this adjustment root.
            handler = "manual"
        else:
            raise DocumentChainPurgeError(
                "حذف کامل این نوع سند از مسیر عمومی پشتیبانی نمی‌شود ({} / {}). برای جلوگیری از باقی‌ماندن گردش ناسازگار، سند حذف نشد.".format(
                    source_module or "نامشخص", source_type or "نامشخص")
            )
        for root in roots:
            if not root.get("id"):
                raise DocumentChainPurgeError("شناسهٔ ریشهٔ زنجیره خالی است؛ حذف متوقف شد.")
        return journal, roots, handler, paths


    @staticmethod
    def _table_exists(path, table):
        if not path or not Path(path).is_file():
            return False
        conn = OwnerDocumentChainPurgeService._connect(path)
        try:
            return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (str(table),)).fetchone() is not None
        finally:
            conn.close()

    @staticmethod
    def _fetchone(path, sql, params=()):
        conn = OwnerDocumentChainPurgeService._connect(path)
        try:
            row = conn.execute(sql, tuple(params or ())).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    @staticmethod
    def _fetchall(path, sql, params=()):
        conn = OwnerDocumentChainPurgeService._connect(path)
        try:
            return [dict(row) for row in conn.execute(sql, tuple(params or ())).fetchall()]
        finally:
            conn.close()

    def _expand_operational_roots(self, journal, initial_roots, handler, paths):
        """Expand invoice-payment links into one explicit, previewable purge graph.

        Shared payment vouchers are treated as part of the same chain. Therefore, if one voucher
        settled multiple invoices, the preview and purge include every such invoice rather than
        silently leaving another invoice settled by a deleted voucher.
        """
        account_path = self._find_db(paths, "accounting.sqlite3")
        roots = list(initial_roots or ())
        root_keys = set()
        for item in roots:
            root_keys.add((str(item.get("path") or "").lower(), str(item.get("table") or ""), str(item.get("id") or "")))

        def add_root(path, table, row_id, required=False):
            row_id = str(row_id or "").strip()
            if not path or not row_id or not self._table_exists(path, table):
                if required:
                    raise DocumentChainPurgeError("جدول یا شناسهٔ لازم برای گسترش زنجیره پیدا نشد؛ هیچ تغییری انجام نشد.")
                return False
            key = (str(path).lower(), str(table), row_id)
            if key in root_keys:
                return False
            found = self._fetchone(path, "SELECT id FROM {} WHERE id=? LIMIT 1".format(_identifier(table)), (row_id,))
            if not found:
                if required:
                    raise DocumentChainPurgeError("رکورد وابسته {} با شناسهٔ {} پیدا نشد؛ زنجیره کامل نیست و حذف متوقف شد.".format(table, row_id))
                return False
            roots.append({"path": path, "table": table, "id": row_id})
            root_keys.add(key)
            return True

        invoice_actions = {}
        return_actions = {}
        pending_invoices = []
        pending_transactions = []
        transaction_ids = set()
        advance_journal_ids = set()
        club_journal_ids = set()
        broker_payment_ids = set()
        source_module = str(journal.get("source_module") or "")
        source_type = str(journal.get("source_type") or "")
        source_id = str(journal.get("source_id") or "").strip()

        def add_invoice(doc_type, doc_id, required=True):
            doc_type = str(doc_type or "").strip()
            doc_id = str(doc_id or "").strip()
            if doc_type not in ("sales_invoice", "purchase_invoice") or not doc_id:
                return
            key = (doc_type, doc_id)
            if key in invoice_actions:
                return
            if doc_type == "sales_invoice":
                path = self._find_db(paths, "sales.sqlite3")
                table = "sales_invoices"
                service = self.sales_service
            else:
                path = self._find_db(paths, "purchases.sqlite3")
                table = "purchase_invoices"
                service = self.purchase_service
            if not path or not self._table_exists(path, table):
                if required:
                    raise DocumentChainPurgeError("پایگاه عملیاتی {} برای سند وابسته پیدا نشد؛ حذف متوقف شد.".format(table))
                return
            row = self._fetchone(path, "SELECT id,status,is_deleted,document_no FROM {} WHERE id=?".format(_identifier(table)), (doc_id,))
            if not row:
                if required:
                    raise DocumentChainPurgeError("فاکتور وابسته {} پیدا نشد؛ حذف جزئی مجاز نیست.".format(doc_id))
                return
            status = str(row.get("status") or "")
            is_deleted = bool(row.get("is_deleted"))
            if not is_deleted and status not in ("تأییدشده", "لغوشده", "باطل‌شده"):
                if required:
                    raise DocumentChainPurgeError("وضعیت فاکتور وابسته {} برای بازگردانی امن قابل تشخیص نیست ({}).".format(row.get("document_no") or doc_id, status or "نامشخص"))
            invoice_actions[key] = {
                "document_type": doc_type, "document_id": doc_id, "path": path, "table": table,
                "service": service, "status": status, "is_deleted": is_deleted,
                "needs_operational_reversal": bool(not is_deleted and status == "تأییدشده"),
            }
            add_root(path, table, doc_id, required=True)
            pending_invoices.append(key)
            # Sales returns are part of the invoice chain. Their incoming stock and valuation
            # movements must be compensated before the original sale movement is reversed,
            # otherwise deleting a sale that has returned stock would leave extra inventory.
            if doc_type == "sales_invoice" and self._table_exists(path, "sales_returns"):
                return_rows = self._fetchall(path,
                    "SELECT * FROM sales_returns WHERE sales_invoice_id=? ORDER BY created_at,id", (doc_id,))
                for return_row in return_rows:
                    return_id = str(return_row.get("id") or "")
                    if not return_id:
                        raise DocumentChainPurgeError("یکی از اسناد برگشت فروش شناسه ندارد؛ حذف زنجیره متوقف شد.")
                    if not self._table_exists(path, "sales_return_outbox"):
                        raise DocumentChainPurgeError("صف گردش موجودی برگشت فروش پیدا نشد؛ بازگردانی موجودی امن نیست.")
                    return_events = self._fetchall(path,
                        "SELECT * FROM sales_return_outbox WHERE reference_id=? ORDER BY created_at,id", (return_id,))
                    if (str(return_row.get("status") or "") == "تأییدشده"
                            and not return_events):
                        raise DocumentChainPurgeError("برگشت فروش تأییدشده صف گردش موجودی ندارد؛ حذف زنجیره متوقف شد.")
                    add_root(path, "sales_returns", return_id, required=True)
                    for return_event in return_events:
                        event_id = str(return_event.get("id") or "")
                        if event_id:
                            add_root(path, "sales_return_outbox", event_id, required=True)
                    return_actions[return_id] = {
                        "return_id": return_id,
                        "return_no": str(return_row.get("document_no") or ""),
                        "status": str(return_row.get("status") or ""),
                        "inventory_sync_status": str(return_row.get("inventory_sync_status") or ""),
                        "sales_invoice_id": doc_id,
                        "sales_no": str(row.get("document_no") or ""),
                        "events": return_events,
                    }
            # Include invoice-owned GL journals and their reversal rows even where the journal
            # uses a classification/revision source type rather than the primary invoice type.
            if account_path and self._table_exists(account_path, "accounting_journals"):
                rows = self._fetchall(account_path,
                    "SELECT id FROM accounting_journals WHERE source_id=? AND source_module IN ('sales','purchases','inventory')",
                    (doc_id,))
                for item in rows:
                    add_root(account_path, "accounting_journals", item.get("id"), required=True)
            # The broker ledger has its own payment rows, which are not represented as ordinary
            # invoice allocations in cash_transaction_allocations. Include the broker payment,
            # its cash transaction/journal, every allocation made by that payment, and any other
            # invoice commission settled by the same payment.
            if doc_type == "sales_invoice" and self._table_exists(path, "sales_broker_commission_entries"):
                entries = self._fetchall(path,
                    "SELECT id FROM sales_broker_commission_entries WHERE invoice_id=?", (doc_id,))
                entry_ids = [str(item.get("id") or "") for item in entries if item.get("id")]
                for entry_id in entry_ids:
                    add_root(path, "sales_broker_commission_entries", entry_id, required=True)
                if entry_ids and self._table_exists(path, "sales_broker_payment_allocations"):
                    marks = ",".join("?" for _ in entry_ids)
                    payments = self._fetchall(path,
                        "SELECT DISTINCT payment_id FROM sales_broker_payment_allocations WHERE commission_entry_id IN ({})".format(marks),
                        entry_ids)
                    for payment_row in payments:
                        payment_id = str(payment_row.get("payment_id") or "")
                        if not payment_id or payment_id in broker_payment_ids:
                            continue
                        pay = self._fetchone(path, "SELECT * FROM sales_broker_payments WHERE id=?", (payment_id,)) if self._table_exists(path, "sales_broker_payments") else None
                        if not pay:
                            raise DocumentChainPurgeError("پرداخت پورسانت واسطهٔ وابسته پیدا نشد؛ حذف زنجیره ناقص است.")
                        broker_payment_ids.add(payment_id)
                        add_root(path, "sales_broker_payments", payment_id, required=True)
                        add_root(path, "sales_broker_payment_allocations", payment_id, required=False)
                        cash_tx_id = str(pay.get("cash_transaction_id") or "").strip()
                        if cash_tx_id:
                            add_transaction(cash_tx_id, required=True)
                        # One broker payment can settle multiple invoice entries. Expand those
                        # invoices too, so no remaining commission ledger points to a purged pay.
                        if self._table_exists(path, "sales_broker_payment_allocations"):
                            linked_entries = self._fetchall(path,
                                "SELECT DISTINCT e.invoice_id FROM sales_broker_payment_allocations a "
                                "JOIN sales_broker_commission_entries e ON e.id=a.commission_entry_id WHERE a.payment_id=?",
                                (payment_id,))
                            for related in linked_entries:
                                add_invoice("sales_invoice", related.get("invoice_id"), required=True)
                if entry_ids and self._table_exists(path, "sales_broker_accounting_outbox"):
                    marks = ",".join("?" for _ in entry_ids)
                    outbox_rows = self._fetchall(path,
                        "SELECT id,journal_id FROM sales_broker_accounting_outbox WHERE entry_id IN ({})".format(marks),
                        entry_ids)
                    for outbox in outbox_rows:
                        add_root(path, "sales_broker_accounting_outbox", outbox.get("id"), required=True)
                        add_root(account_path, "accounting_journals", outbox.get("journal_id"), required=False)
            return

        def add_transaction(tx_id, required=True):
            tx_id = str(tx_id or "").strip()
            if not tx_id or tx_id in transaction_ids:
                return
            if not account_path or not self._table_exists(account_path, "cash_transactions"):
                if required:
                    raise DocumentChainPurgeError("دفتر دریافت/پرداخت برای گسترش زنجیره پیدا نشد؛ حذف متوقف شد.")
                return
            tx = self._fetchone(account_path, "SELECT * FROM cash_transactions WHERE id=?", (tx_id,))
            if not tx:
                if required:
                    raise DocumentChainPurgeError("سند دریافت/پرداخت وابسته {} پیدا نشد؛ حذف جزئی مجاز نیست.".format(tx_id))
                return
            transaction_ids.add(tx_id)
            pending_transactions.append(tx_id)
            add_root(account_path, "cash_transactions", tx_id, required=True)
            add_root(account_path, "accounting_journals", tx.get("journal_id"), required=True)
            add_root(account_path, "accounting_journals", tx.get("reversal_journal_id"), required=False)

        if handler == "sales_invoice":
            add_invoice("sales_invoice", source_id, required=True)
        elif handler == "purchase_invoice":
            add_invoice("purchase_invoice", source_id, required=True)
        elif handler == "cash_transaction":
            add_transaction(source_id, required=True)

        processed_invoices = set()
        processed_transactions = set()
        while pending_invoices or pending_transactions:
            while pending_invoices:
                doc_type, doc_id = pending_invoices.pop(0)
                if (doc_type, doc_id) in processed_invoices:
                    continue
                processed_invoices.add((doc_type, doc_id))
                if not account_path:
                    raise DocumentChainPurgeError("دفترکل برای یافتن اسناد تسویه لازم است؛ حذف متوقف شد.")
                if self._table_exists(account_path, "cash_transaction_allocations"):
                    rows = self._fetchall(account_path,
                        "SELECT DISTINCT transaction_id FROM cash_transaction_allocations WHERE allocation_type=? AND document_id=?",
                        (doc_type, doc_id))
                    for row in rows:
                        add_transaction(row.get("transaction_id"), required=True)
                if doc_type == "sales_invoice" and self._table_exists(account_path, "cash_transaction_owner_allocations"):
                    rows = self._fetchall(account_path,
                        "SELECT DISTINCT transaction_id FROM cash_transaction_owner_allocations WHERE invoice_id=?",
                        (doc_id,))
                    for row in rows:
                        add_transaction(row.get("transaction_id"), required=True)
                if self._table_exists(account_path, "cash_advance_applications"):
                    rows = self._fetchall(account_path,
                        "SELECT journal_id FROM cash_advance_applications WHERE document_type=? AND document_id=?",
                        (doc_type, doc_id))
                    for row in rows:
                        jid = str(row.get("journal_id") or "")
                        if jid:
                            advance_journal_ids.add(jid)
                            add_root(account_path, "accounting_journals", jid, required=True)
                if doc_type == "sales_invoice" and self._table_exists(account_path, "customer_club_credit_applications"):
                    columns = {str(r.get("name") or "") for r in self._fetchall(account_path, "PRAGMA table_info(customer_club_credit_applications)")}
                    if "journal_id" in columns:
                        rows = self._fetchall(account_path,
                            "SELECT journal_id FROM customer_club_credit_applications WHERE invoice_id=?",
                            (doc_id,))
                        for row in rows:
                            jid = str(row.get("journal_id") or "")
                            if jid:
                                club_journal_ids.add(jid)
                                add_root(account_path, "accounting_journals", jid, required=True)
            while pending_transactions:
                tx_id = pending_transactions.pop(0)
                if tx_id in processed_transactions:
                    continue
                processed_transactions.add(tx_id)
                if self._table_exists(account_path, "cash_transaction_allocations"):
                    rows = self._fetchall(account_path,
                        "SELECT DISTINCT allocation_type,document_id FROM cash_transaction_allocations WHERE transaction_id=?",
                        (tx_id,))
                    for row in rows:
                        allocation_type = str(row.get("allocation_type") or "")
                        if allocation_type in ("sales_invoice", "purchase_invoice"):
                            add_invoice(allocation_type, row.get("document_id"), required=True)
                if self._table_exists(account_path, "cash_transaction_owner_allocations"):
                    rows = self._fetchall(account_path,
                        "SELECT DISTINCT invoice_id FROM cash_transaction_owner_allocations WHERE transaction_id=?",
                        (tx_id,))
                    for row in rows:
                        if str(row.get("invoice_id") or "").strip():
                            add_invoice("sales_invoice", row.get("invoice_id"), required=True)

        return roots, {
            "invoices": list(invoice_actions.values()),
            "returns": list(return_actions.values()),
            "transaction_ids": sorted(transaction_ids),
            "advance_journal_ids": sorted(advance_journal_ids),
            "club_journal_ids": sorted(club_journal_ids),
            "broker_payment_ids": sorted(broker_payment_ids),
            "accounting_path": account_path,
        }

    def _restore_cheque_chain_for_transaction(self, transaction_id, actor_user_id, paths):
        """Undo cheque-book state changes caused solely by a transaction being purged.

        The cheque master record remains. If the cheque has any later financial/status/holder
        movement, the service refuses to guess and the outer backup restore keeps all databases
        intact.
        """
        tx = self.accounting_service.get_cash_transaction(str(transaction_id))
        if not tx:
            raise DocumentChainPurgeError("سند دریافت/پرداخت برای بازیابی وضعیت چک پیدا نشد.")
        components = [dict(item) for item in (tx.get("components") or ())
                      if str(item.get("component_type") or "").startswith("cheque_")]
        if not components:
            return 0
        cheque_path = None
        for candidate in paths.values():
            if self._table_exists(candidate, "cheque_financial_events"):
                cheque_path = candidate
                break
        if not cheque_path:
            raise DocumentChainPurgeError("دفتر چک برای بازگردانی اثر این سند پیدا نشد؛ حذف متوقف شد.")
        financial = self._fetchall(cheque_path,
            "SELECT * FROM cheque_financial_events WHERE cash_transaction_id=? ORDER BY event_at,id",
            (str(transaction_id),))
        if not financial:
            raise DocumentChainPurgeError("ردپای مالی چک متصل به سند پیدا نشد؛ برای جلوگیری از تغییر وضعیت نادرست، حذف متوقف شد.")
        cheque_ids = [str(row.get("cheque_id") or "") for row in financial]
        if len(set(cheque_ids)) != len(cheque_ids):
            raise DocumentChainPurgeError("یک چک چند بار در همین سند جابه‌جا شده است؛ بازگردانی خودکار امن نیست.")
        now = _now_stamp()
        restored_status_ids = []
        restored_holder_ids = []
        for event in financial:
            cheque_id = str(event.get("cheque_id") or "")
            event_at = str(event.get("event_at") or "")
            event_type = str(event.get("component_type") or "")
            if not cheque_id or not event_at:
                raise DocumentChainPurgeError("رویداد چک ناقص است؛ حذف متوقف شد.")
            future_financial = self._fetchone(cheque_path,
                "SELECT id FROM cheque_financial_events WHERE cheque_id=? AND event_at>? LIMIT 1",
                (cheque_id, event_at))
            future_status = self._fetchone(cheque_path,
                "SELECT id FROM cheque_status_events WHERE cheque_id=? AND event_at>? LIMIT 1",
                (cheque_id, event_at)) if self._table_exists(cheque_path, "cheque_status_events") else None
            future_holder = self._fetchone(cheque_path,
                "SELECT id FROM cheque_holder_events WHERE cheque_id=? AND event_at>? LIMIT 1",
                (cheque_id, event_at)) if self._table_exists(cheque_path, "cheque_holder_events") else None
            future_deposit = None
            if self._table_exists(cheque_path, "cheque_deposits"):
                future_deposit = self._fetchone(cheque_path,
                    "SELECT id FROM cheque_deposits WHERE cheque_id=? AND COALESCE(NULLIF(confirmed_at,''),deposited_at)>? LIMIT 1",
                    (cheque_id, event_at))
            if future_financial or future_status or future_holder or future_deposit:
                raise DocumentChainPurgeError("چک {} بعد از این سند گردش دیگری دارد؛ ابتدا زنجیرهٔ بعدی چک باید به‌صورت تخصصی تعیین تکلیف شود.".format(cheque_id))
            cheque = self._fetchone(cheque_path, "SELECT * FROM cheques WHERE id=?", (cheque_id,))
            if not cheque:
                raise DocumentChainPurgeError("رکورد اصلی چک {} پیدا نشد؛ حذف متوقف شد.".format(cheque_id))
            status_before = str(cheque.get("status") or "")
            holder_before = str(cheque.get("current_holder_party_id") or "")
            holder_name_before = str(cheque.get("current_holder_name_snapshot") or "فروشگاه")
            status_row = None
            holder_row = None
            if event_type == "cheque_transfer":
                status_row = self._fetchone(cheque_path,
                    "SELECT * FROM cheque_status_events WHERE cheque_id=? AND event_at=? AND actor_user_id=? AND to_status='transferred' ORDER BY id LIMIT 1",
                    (cheque_id, event_at, str(event.get("actor_user_id") or "")))
                holder_row = self._fetchone(cheque_path,
                    "SELECT * FROM cheque_holder_events WHERE cheque_id=? AND cash_transaction_id=? AND event_at=? ORDER BY id LIMIT 1",
                    (cheque_id, str(transaction_id), event_at))
                if not status_row or not holder_row or status_before != str(status_row.get("to_status") or ""):
                    raise DocumentChainPurgeError("سابقهٔ واگذاری چک برای بازگردانی دقیق پیدا نشد؛ حذف متوقف شد.")
                status_before = str(status_row.get("from_status") or "")
                holder_before = str(holder_row.get("from_holder_party_id") or "")
                holder_name_before = str(holder_row.get("from_holder_name_snapshot") or "فروشگاه")
            elif event_type == "cheque_return":
                status_row = self._fetchone(cheque_path,
                    "SELECT * FROM cheque_status_events WHERE cheque_id=? AND event_at=? AND actor_user_id=? AND to_status='received' ORDER BY id LIMIT 1",
                    (cheque_id, event_at, str(event.get("actor_user_id") or "")))
                holder_row = self._fetchone(cheque_path,
                    "SELECT * FROM cheque_holder_events WHERE cheque_id=? AND cash_transaction_id=? AND event_at=? ORDER BY id LIMIT 1",
                    (cheque_id, str(transaction_id), event_at))
                if not status_row or not holder_row or status_before != str(status_row.get("to_status") or ""):
                    raise DocumentChainPurgeError("سابقهٔ دریافت مجدد چک برای بازگردانی دقیق پیدا نشد؛ حذف متوقف شد.")
                status_before = str(status_row.get("from_status") or "")
                holder_before = str(holder_row.get("from_holder_party_id") or "")
                holder_name_before = str(holder_row.get("from_holder_name_snapshot") or "طرف حساب")
            elif event_type not in ("cheque_received", "cheque_issued"):
                raise DocumentChainPurgeError("نوع گردش چک {} برای حذف زنجیره‌ای پشتیبانی نشده است.".format(event_type))
            with self._connect(cheque_path) as conn:
                conn.execute("UPDATE cheques SET status=?,current_holder_party_id=?,current_holder_name_snapshot=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                    (status_before, holder_before, holder_name_before, now, str(actor_user_id or ""), cheque_id))
                if status_row:
                    restored_status_ids.append(str(status_row.get("id") or ""))
                if holder_row:
                    restored_holder_ids.append(str(holder_row.get("id") or ""))
        # Only erase event rows created by this exact transaction; earlier cheque history is kept.
        with self._connect(cheque_path) as conn:
            if restored_status_ids:
                conn.executemany("DELETE FROM cheque_status_events WHERE id=?", [(x,) for x in restored_status_ids if x])
            if restored_holder_ids:
                conn.executemany("DELETE FROM cheque_holder_events WHERE id=?", [(x,) for x in restored_holder_ids if x])
            conn.execute("DELETE FROM cheque_financial_events WHERE cash_transaction_id=?", (str(transaction_id),))
        return len(financial)

    @staticmethod
    def _connect(path):
        conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _scan_database(self, path):
        conn = self._connect(path)
        try:
            table_rows = conn.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            rows = []
            for table_row in table_rows:
                table = str(table_row["name"])
                if table in _MASTER_TABLES or table.endswith("_schema_migrations"):
                    continue
                info = conn.execute("PRAGMA table_info({})".format(_identifier(table))).fetchall()
                columns = [str(item["name"]) for item in info]
                primary = [(int(item["pk"]), str(item["name"])) for item in info if int(item["pk"] or 0) > 0]
                primary.sort()
                if not primary:
                    continue
                link_cols = [name for name in columns if name.lower() in _LINK_COLUMNS]
                if not link_cols and "id" not in columns:
                    continue
                try:
                    fetched = conn.execute("SELECT rowid AS __purge_rowid__, * FROM {}".format(_identifier(table))).fetchall()
                    has_rowid = True
                except sqlite3.Error:
                    fetched = conn.execute("SELECT * FROM {}".format(_identifier(table))).fetchall()
                    has_rowid = False
                for row in fetched:
                    payload = dict(row)
                    pk_values = tuple(payload.get(key) for _pos, key in primary)
                    primary_columns = tuple(key for _pos, key in primary)
                    record_id = str(payload.get("id") or "").strip()
                    if not record_id and len(primary_columns) == 1:
                        record_id = str(payload.get(primary_columns[0]) or "").strip()
                    record = {
                        "path": path, "table": table, "columns": columns,
                        "primary": primary_columns, "pk_values": pk_values,
                        "row": payload, "id": record_id,
                        "link_values": [], "depth": None,
                    }
                    for col in link_cols:
                        value = str(payload.get(col) or "").strip()
                        if value:
                            record["link_values"].append(value)
                    # Inventory valuation keys encode the sales/return outbox ID, which
                    # is the cross-database idempotency key. Add only known structured
                    # identifier fields from JSON metadata; never traverse party/product IDs.
                    details_text = payload.get("details_json")
                    if details_text:
                        try:
                            details_obj = json.loads(details_text) if isinstance(details_text, str) else details_text
                        except (TypeError, ValueError):
                            details_obj = {}
                        if isinstance(details_obj, dict):
                            for key in _LINK_JSON_FIELDS:
                                value = str(details_obj.get(key) or "").strip()
                                if value:
                                    record["link_values"].append(value)
                    if table == "inventory_valuation_ledger":
                        event_key = str(payload.get("event_key") or "")
                        if event_key.startswith("sales-return:"):
                            event_id = event_key[len("sales-return:"):].split(":layer:", 1)[0].strip()
                            if event_id:
                                record["link_values"].append(event_id)
                        elif event_key.startswith("sale:"):
                            event_id = event_key[len("sale:"):].split(":layer:", 1)[0].strip()
                            if event_id:
                                record["link_values"].append(event_id)
                        elif ":sale:" in event_key:
                            event_id = event_key.rsplit(":sale:", 1)[1].split(":layer:", 1)[0].strip()
                            if event_id:
                                record["link_values"].append(event_id)
                    rows.append(record)
            return rows
        finally:
            conn.close()

    def _collect_chain(self, roots, paths):
        all_records = []
        for path in sorted(set(paths.values()), key=lambda p: str(p).lower()):
            all_records.extend(self._scan_database(path))
        by_table_id = {}
        link_index = defaultdict(list)
        for record in all_records:
            if record["id"]:
                by_table_id[(str(record["path"]).lower(), record["table"], record["id"])] = record
            for value in set(record["link_values"]):
                link_index[value].append(record)
        selected = {}
        seen_ids = set()
        queue = []
        for root in roots:
            record = by_table_id.get((str(root["path"]).lower(), root["table"], str(root["id"])))
            if record is None:
                raise DocumentChainPurgeError("رکورد اصلی {} در پایگاه {} پیدا نشد؛ هیچ تغییری انجام نشد.".format(root["table"], root["path"].name))
            key = (str(record["path"]).lower(), record["table"], record["pk_values"])
            record["depth"] = 0
            selected[key] = record
            queue.append(record)
            seen_ids.add(record["id"])
        while queue:
            current = queue.pop(0)
            parent_ids = [current["id"]] if current["id"] else []
            # Reversal/replacement journals are linked in both directions. Include the financial
            # chain without walking out through unrelated party/product/master foreign keys.
            if current["table"] == "accounting_journals":
                for name in ("source_journal_id", "reversal_journal_id", "reversal_of_journal_id",
                             "reverses_journal_id", "original_journal_id", "revised_from_journal_id",
                             "replaces_journal_id", "adjusts_journal_id", "linked_journal_id"):
                    value = str(current["row"].get(name) or "").strip()
                    if value:
                        parent_ids.append(value)
            if current["table"] == "inventory_external_events":
                # This table uses external_event_id as its primary key and ledger_id
                # as an outgoing pointer, not a conventional FK field on inventory_ledger.
                ledger_id = str(current["row"].get("ledger_id") or "").strip()
                if ledger_id:
                    target = by_table_id.get((str(current["path"]).lower(), "inventory_ledger", ledger_id))
                    if target is not None:
                        target_key = (str(target["path"]).lower(), target["table"], target["pk_values"])
                        if target_key not in selected:
                            target["depth"] = (current["depth"] or 0) + 1
                            selected[target_key] = target
                            if target["id"] and target["id"] not in seen_ids:
                                seen_ids.add(target["id"])
                            queue.append(target)
            if current["table"] == "inventory_ledger":
                # The physical ledger points to its inventory document through document_id.
                # Follow that direction explicitly so both the immutable movement and its
                # document header/lines are removed or retained together.
                document_id = str(current["row"].get("document_id") or "").strip()
                if document_id:
                    target = by_table_id.get((str(current["path"]).lower(), "inventory_documents", document_id))
                    if target is not None:
                        target_key = (str(target["path"]).lower(), target["table"], target["pk_values"])
                        if target_key not in selected:
                            target["depth"] = (current["depth"] or 0) + 1
                            selected[target_key] = target
                            if target["id"] and target["id"] not in seen_ids:
                                seen_ids.add(target["id"])
                            queue.append(target)
            for parent_id in parent_ids:
                for candidate in link_index.get(parent_id, ()):
                    key = (str(candidate["path"]).lower(), candidate["table"], candidate["pk_values"])
                    if key in selected:
                        continue
                    candidate["depth"] = (current["depth"] or 0) + 1
                    selected[key] = candidate
                    if candidate["id"] and candidate["id"] not in seen_ids:
                        seen_ids.add(candidate["id"])
                    queue.append(candidate)
            # Avoid cycles by only expanding newly discovered rows. Root rows are expanded once;
            # the selected key guard above blocks duplicate visits.
        return list(selected.values())

    @staticmethod
    def _counts(records):
        counts = defaultdict(lambda: defaultdict(int))
        for item in records:
            counts[item["path"].name][item["table"]] += 1
        return {db: dict(sorted(tables.items())) for db, tables in sorted(counts.items())}

    def preview(self, journal_id, actor_user_id):
        self._require_owner(actor_user_id)
        journal, roots, handler, paths = self._resolve_root(journal_id)
        roots, plan = self._expand_operational_roots(journal, roots, handler, paths)
        records = self._collect_chain(roots, paths)
        if not records or not any(item["table"] == "accounting_journals" for item in records):
            raise DocumentChainPurgeError("زنجیرهٔ سند قابل تشخیص نیست؛ حذف انجام نشد.")
        return {
            "journal_id": str(journal.get("id") or journal_id),
            "journal_no": str(journal.get("journal_no") or ""),
            "source_module": str(journal.get("source_module") or ""),
            "source_type": str(journal.get("source_type") or ""),
            "status": str(journal.get("status") or ""),
            "handler": handler,
            "counts": self._counts(records),
            "total_rows": len(records),
            "database_names": sorted({item["path"].name for item in records}),
            "affected_invoice_count": len(plan.get("invoices") or ()),
            "affected_cash_transaction_count": len(plan.get("transaction_ids") or ()),
            "affected_advance_application_count": len(plan.get("advance_journal_ids") or ()),
            "affected_club_credit_count": len(plan.get("club_journal_ids") or ()),
            "affected_broker_payment_count": len(plan.get("broker_payment_ids") or ()),
            "scope_warning": "تمام فاکتورهایی که با سند دریافت/پرداخت یا پرداخت پورسانت مشترک شده‌اند نیز در این زنجیره قرار می‌گیرند.",
        }

    def _backup_databases(self, paths):
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8]
        backup_dir = self.data_directory / "owner_purge_backups" / stamp
        backup_dir.mkdir(parents=True, exist_ok=False)
        backups = {}
        try:
            for path in sorted(set(paths.values()), key=lambda p: str(p).lower()):
                if not path.is_file():
                    continue
                target = backup_dir / path.name
                source_conn = self._connect(path)
                backup_conn = self._connect(target)
                try:
                    source_conn.backup(backup_conn)
                finally:
                    backup_conn.close()
                    source_conn.close()
                with target.open("rb") as handle:
                    header = handle.read(16)
                if header != b"SQLite format 3\x00":
                    raise DocumentChainPurgeError("پشتیبان پایگاه {} معتبر نیست؛ حذف انجام نشد.".format(path.name))
                backups[path] = target
            if not backups:
                raise DocumentChainPurgeError("پیش از حذف هیچ پشتیبان معتبری ساخته نشد.")
            return backup_dir, backups
        except Exception:
            shutil.rmtree(str(backup_dir), ignore_errors=True)
            raise

    def _backup_attachment_blobs(self, backup_dir, records):
        attachment_db = self._find_db({p.name.lower(): p for p in self.data_directory.iterdir() if p.is_file()}, "attachments.sqlite3")
        if not attachment_db:
            return []
        attachment_rows = [item for item in records if item["path"] == attachment_db and item["table"] == "attachments"]
        if not attachment_rows:
            return []
        root = self.data_directory.resolve()
        allowed_blob_root = (self.data_directory / "attachments").resolve()
        saved = []
        for item in attachment_rows:
            relative = str(item["row"].get("relative_path") or "").strip().replace("\\", "/")
            if not relative:
                continue
            blob = (root / relative).resolve()
            try:
                common = os.path.commonpath((str(allowed_blob_root), str(blob)))
            except (OSError, ValueError):
                raise DocumentChainPurgeError("مسیر یکی از فایل‌های پیوست خارج از پوشهٔ مجاز است؛ حذف متوقف شد.")
            if common != str(allowed_blob_root) or not blob.is_file():
                raise DocumentChainPurgeError("فایل پیوست مرتبط پیدا نشد یا مسیر آن ناامن است؛ حذف متوقف شد.")
            target = backup_dir / "attachment_blobs" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(blob), str(target))
            saved.append(blob)
        return saved

    @staticmethod
    def _record_key_sql(record):
        return " AND ".join("{}=?".format(_identifier(key)) for key in record["primary"])

    @staticmethod
    def _drop_table_triggers(conn, tables):
        definitions = []
        for table in sorted(set(tables)):
            rows = conn.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? ORDER BY name", (table,)
            ).fetchall()
            for row in rows:
                if row["sql"]:
                    definitions.append(str(row["sql"]))
                conn.execute("DROP TRIGGER IF EXISTS {}".format(_identifier(row["name"])))
        return definitions

    @staticmethod
    def _delete_rows_with_fk_order(conn, records):
        pending = list(records)
        deleted = 0
        while pending:
            progress = False
            deferred = []
            for record in pending:
                try:
                    sql = "DELETE FROM {} WHERE {}".format(
                        _identifier(record["table"]), OwnerDocumentChainPurgeService._record_key_sql(record))
                    cursor = conn.execute(sql, tuple(record["pk_values"]))
                    deleted += max(0, int(cursor.rowcount or 0))
                    progress = True
                except sqlite3.IntegrityError as exc:
                    if "foreign key constraint failed" in str(exc).lower():
                        deferred.append(record)
                    else:
                        raise
            if not progress and deferred:
                tables = ", ".join(sorted({item["table"] for item in deferred}))
                raise DocumentChainPurgeError(
                    "زنجیرهٔ سند به رکورد خارج از محدودهٔ حذف متصل است ({}). برای جلوگیری از خرابی مانده‌ها، حذف کامل متوقف شد.".format(tables)
                )
            pending = deferred
        return deleted

    def _remove_graph(self, records):
        by_path = defaultdict(list)
        for record in records:
            by_path[record["path"]].append(record)
        connections = {}
        trigger_definitions = {}
        committed = []
        try:
            # Acquire all DB write locks before deleting any row, then commit only after all graphs
            # are valid. A snapshot is available if a late commit or I/O error requires restoration.
            for path in sorted(by_path, key=lambda p: str(p).lower()):
                conn = self._connect(path)
                connections[path] = conn
                conn.execute("BEGIN IMMEDIATE")
            for path, db_records in by_path.items():
                tables = {item["table"] for item in db_records}
                trigger_definitions[path] = self._drop_table_triggers(connections[path], tables)
                self._delete_rows_with_fk_order(connections[path], db_records)
                for sql in trigger_definitions[path]:
                    connections[path].execute(sql)
            for path in sorted(connections, key=lambda p: str(p).lower()):
                connections[path].commit()
                committed.append(path)
            return self._counts(records)
        except Exception:
            for path, conn in connections.items():
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
            raise
        finally:
            for conn in connections.values():
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    def _restore_backups(self, backups):
        errors = []
        for target, backup in sorted(backups.items(), key=lambda item: str(item[0]).lower()):
            try:
                src = self._connect(backup)
                dst = self._connect(target)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
            except Exception as exc:
                errors.append("{}: {}".format(target.name, str(exc)[:180]))
        return errors

    def _safe_reverse_source(self, journal, handler, actor_user_id, reason,
                             allow_settled_chain_purge=False):
        if handler == "sales_invoice":
            if self.sales_service is None:
                raise DocumentChainPurgeError("سرویس فروش برای بازگردانی موجودی در دسترس نیست؛ حذف متوقف شد.")
            invoice = self.sales_service.get_invoice(str(journal.get("source_id") or ""))
            if not invoice:
                raise DocumentChainPurgeError("فاکتور فروش مرجع پیدا نشد؛ حذف متوقف شد.")
            if invoice.get("is_deleted") or str(invoice.get("status") or "") in ("لغوشده", "باطل‌شده"):
                return
            self.sales_service.delete_unpaid_invoice(
                invoice["id"], actor_user_id, reason=reason,
                allow_settled_chain_purge=bool(allow_settled_chain_purge))
        elif handler == "purchase_invoice":
            if self.purchase_service is None:
                raise DocumentChainPurgeError("سرویس خرید برای بازگردانی موجودی در دسترس نیست؛ حذف متوقف شد.")
            invoice = self.purchase_service.get_invoice(str(journal.get("source_id") or ""))
            if not invoice:
                raise DocumentChainPurgeError("فاکتور خرید مرجع پیدا نشد؛ حذف متوقف شد.")
            if invoice.get("is_deleted") or str(invoice.get("status") or "") in ("لغوشده", "باطل‌شده"):
                return
            self.purchase_service.delete_unpaid_invoice(
                invoice["id"], actor_user_id, reason=reason,
                allow_settled_chain_purge=bool(allow_settled_chain_purge))
        elif handler == "cash_transaction":
            # This is an explicit hard purge: once all dependencies are backed up and captured
            # in the graph, deleting the original transaction and all linked journals restores
            # the previous cash/GL state. Cheque-book state is unwound separately and safely.
            return

    def _write_purge_audit(self, journal, actor_user_id, reason, backup_dir, counts):
        audit_dir = self.data_directory / "owner_purge_audit"
        audit_dir.mkdir(parents=True, exist_ok=True)
        document_fingerprint = hashlib.sha256(
            (str(journal.get("id") or "") + "|" + str(journal.get("journal_no") or "")).encode("utf-8")
        ).hexdigest()
        event = {
            "event_id": uuid.uuid4().hex,
            "event": "owner_document_chain_purged",
            "occurred_at_utc": _now_stamp(),
            "actor_user_id": str(actor_user_id),
            "reason": str(reason),
            "document_fingerprint_sha256": document_fingerprint,
            "source_module": str(journal.get("source_module") or ""),
            "source_type": str(journal.get("source_type") or ""),
            "database_counts": counts,
            "recovery_backup_directory": str(backup_dir),
            "retained_outside_operational_register": True,
        }
        path = audit_dir / "owner_document_chain_purge.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        return path

    def purge(self, journal_id, actor_user_id, typed_confirmation, reason):
        self._require_owner(actor_user_id)
        journal, initial_roots, handler, paths = self._resolve_root(journal_id)
        roots, plan = self._expand_operational_roots(journal, initial_roots, handler, paths)
        expected = _digits(journal.get("journal_no") or "").strip()
        supplied = _digits(typed_confirmation).strip()
        if not expected or supplied != expected:
            raise DocumentChainPurgeError("شماره سند برای تأیید نهایی دقیقاً مطابق فهرست وارد نشده است؛ حذف انجام نشد.")
        reason = str(reason or "").strip()
        if len(reason) < 12:
            raise DocumentChainPurgeError("برای حذف کامل، علت باید حداقل ۱۲ نویسه داشته باشد.")
        initial_records = self._collect_chain(roots, paths)
        if len(initial_records) < 2 and handler != "manual":
            raise DocumentChainPurgeError("زنجیرهٔ سند کامل تشخیص داده نشد؛ حذف کامل متوقف شد.")
        backup_dir, backups = self._backup_databases(paths)
        blob_paths = []
        try:
            # First undo stock that was put back by sales returns, then reverse the original
            # sale movements. Doing this in the opposite order would leave the returned quantity
            # as extra stock after all sale/return ledger rows were purged.
            return_stock_reversed = 0
            if plan.get("returns"):
                inventory_service = getattr(self.sales_service, "inventory_service", None)
                reverse_return = getattr(inventory_service, "reverse_sales_return_stock", None)
                if not callable(reverse_return):
                    raise DocumentChainPurgeError("سرویس بازگردانی موجودی برگشت فروش در دسترس نیست؛ حذف کامل متوقف شد.")
                return_groups = {}
                for return_action in plan.get("returns") or ():
                    invoice_key = str(return_action.get("sales_invoice_id") or "")
                    group = return_groups.setdefault(invoice_key, {
                        "sales_invoice_id": invoice_key, "sales_no": str(return_action.get("sales_no") or ""),
                        "return_ids": [], "events": [],
                    })
                    group["return_ids"].append(str(return_action["return_id"]))
                    for raw_event in return_action.get("events") or ():
                        event = dict(raw_event)
                        event["_chain_sales_return_id"] = str(return_action["return_id"])
                        event["_chain_sales_invoice_id"] = invoice_key
                        event["_chain_sales_no"] = str(return_action.get("sales_no") or "")
                        group["events"].append(event)
                for group in return_groups.values():
                    return_stock_reversed += int(reverse_return(
                        ",".join(group["return_ids"]), group["events"], actor_user_id, reason,
                        "owner-chain-purge:{}:{}".format(
                            str(journal.get("id") or journal_id), group["sales_invoice_id"]),
                        sales_invoice_id=group["sales_invoice_id"], sales_no=group["sales_no"],
                    ) or 0)

            # Now reverse derived operational state for all invoice roots. Original + compensating
            # stock and valuation rows will all be removed together after a fresh graph scan.
            # Settlement transactions are removed from the same expanded graph, so balances return
            # to their state before the invoice/return/payment chain existed.
            if handler in ("sales_invoice", "purchase_invoice", "cash_transaction"):
                for action in plan.get("invoices") or ():
                    if not action.get("needs_operational_reversal"):
                        continue
                    doc_type = str(action.get("document_type") or "")
                    pseudo_journal = dict(journal)
                    pseudo_journal["source_module"] = "sales" if doc_type == "sales_invoice" else "purchases"
                    pseudo_journal["source_type"] = "receivable_invoice" if doc_type == "sales_invoice" else "payable_invoice"
                    pseudo_journal["source_id"] = str(action.get("document_id") or "")
                    if doc_type == "sales_invoice":
                        self._safe_reverse_source(pseudo_journal, "sales_invoice", actor_user_id, reason,
                                                  allow_settled_chain_purge=True)
                    else:
                        self._safe_reverse_source(pseudo_journal, "purchase_invoice", actor_user_id, reason,
                                                  allow_settled_chain_purge=True)

            # Before removing any cheque payment, restore only the cheque state changes that
            # belong to this transaction. If a later cheque lifecycle exists, fail closed; the
            # outer exception handler restores every SQLite database from the pre-operation copy.
            cheque_events_removed = 0
            for tx_id in plan.get("transaction_ids") or ():
                cheque_events_removed += self._restore_cheque_chain_for_transaction(tx_id, actor_user_id, paths)

            # Re-collect after the operational stock reversal and cheque-state restoration so
            # new stock/accounting compensation rows are included. Explicit roots cover cash
            # receipts/payments, allocations, advances, club-credit applications, and shared invoices.
            records = self._collect_chain(roots, paths)
            if not records or not any(item["table"] == "accounting_journals" for item in records):
                raise DocumentChainPurgeError("پس از بازگردانی موجودی، زنجیرهٔ مالی ناقص تشخیص داده شد؛ حذف متوقف شد.")
            blob_paths = self._backup_attachment_blobs(backup_dir, records)
            counts = self._remove_graph(records)
            audit_counts = dict(counts)
            if cheque_events_removed:
                audit_counts.setdefault("cheques.sqlite3", {})["cheque_lifecycle_events_restored"] = int(cheque_events_removed)
            audit_path = self._write_purge_audit(journal, actor_user_id, reason, backup_dir, audit_counts)
            cleanup_errors = []
            for blob_path in blob_paths:
                try:
                    blob_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    cleanup_errors.append("{}: {}".format(blob_path.name, str(exc)[:120]))
            return {
                "journal_no": str(journal.get("journal_no") or ""),
                "counts": audit_counts, "backup_directory": str(backup_dir),
                "audit_path": str(audit_path), "cleanup_warnings": cleanup_errors,
                "affected_invoice_count": len(plan.get("invoices") or ()),
                "affected_cash_transaction_count": len(plan.get("transaction_ids") or ()),
                "affected_broker_payment_count": len(plan.get("broker_payment_ids") or ()),
                "sales_return_stock_events_reversed": int(return_stock_reversed),
                "affected_sales_return_count": len(plan.get("returns") or ()),
                "cheque_events_restored": int(cheque_events_removed),
            }
        except Exception as exc:
            restore_errors = self._restore_backups(backups)
            if restore_errors:
                raise DocumentChainPurgeError(
                    "حذف کامل ناموفق بود و بازیابی خودکار همهٔ پایگاه‌ها کامل نشد. پشتیبان‌های اضطراری را دست‌نخورده نگه دارید و برنامه را دوباره اجرا نکنید تا بررسی انجام شود. جزئیات: {} | بازیابی: {}".format(
                        str(exc)[:300], "؛ ".join(restore_errors)[:500])
                )
            raise DocumentChainPurgeError(
                "حذف کامل انجام نشد؛ پایگاه‌های داده از پشتیبان قبل از عملیات بازیابی شدند. جزئیات: {} | پشتیبان: {}".format(
                    str(exc)[:400], backup_dir)
            )

