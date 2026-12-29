"""ثبت و پیگیری ارسال نمونه کالا بدون ایجاد گردش مالی.

اسناد ارسال نمونه در همان sales.sqlite3 نگهداری می‌شوند، اما جداول مستقلی دارند.
کسر موجودی از مسیر دفتر تغییرناپذیر inventory انجام می‌شود و با کلید یکتا قابل تکرار امن است.
"""
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from .persian_text import (normalize_persian_display, to_standard_digits, to_persian_digits,
                            to_standard_decimal_text, rtl_quantity_text)


class SampleDispatchError(ValueError):
    """خطای اعتبارسنجی ارسال نمونه کالا."""


def _id():
    return str(uuid.uuid4())


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _decimal_quantity(value, field_name="مقدار نمونه"):
    text = to_standard_decimal_text(value if value is not None else "")
    try:
        result = Decimal(text)
    except (InvalidOperation, TypeError, ValueError):
        raise SampleDispatchError("{} معتبر نیست.".format(field_name))
    if not result.is_finite() or result <= 0 or result > Decimal("1000000000000"):
        raise SampleDispatchError("{} باید عددی مثبت و در محدوده مجاز باشد.".format(field_name))
    return result


def _decimal_text(value):
    return format(Decimal(str(value)).normalize(), "f")


def _weight_unit_factor_to_kg(unit):
    """Return a safe kg conversion factor for an active weight unit."""
    if not unit or unit.get("dimension") != "وزن":
        return None
    name = normalize_persian_display(unit.get("name") or unit.get("symbol") or "").strip().replace(" ", "")
    defaults = {
        "میلی‌گرم": Decimal("0.000001"), "میلیگرم": Decimal("0.000001"),
        "گرم": Decimal("0.001"), "کیلوگرم": Decimal("1"), "کیلو": Decimal("1"),
        "تن": Decimal("1000"),
    }
    if name in defaults:
        return defaults[name]
    raw = unit.get("weight_to_kg_factor")
    if raw in (None, ""):
        raw = unit.get("factor_to_kg")
    try:
        factor = Decimal(to_standard_decimal_text(raw)) if raw not in (None, "") else None
        return factor if factor is not None and factor.is_finite() and factor > 0 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def calculate_sample_base_quantity(catalog_service, product, basis_type, basis_id, raw_quantity, actual_base_quantity=None):
    """Convert a sample weight directly into the product's weight stock unit.

    Sample dispatch is intentionally weight-only. Cartons, sacks, package
    counts and per-product conversion ratios do not participate. Both the
    selected measurement unit and the inventory base unit are converted
    through the catalogue's global kg factors.
    """
    quantity = _decimal_quantity(raw_quantity, "وزن نمونه")
    product = dict(product or {})
    product_id = str(product.get("id") or "").strip()
    base_unit_id = str(product.get("base_unit_id") or "").strip()
    base_unit = catalog_service.get_unit(base_unit_id) if base_unit_id else None
    if not product_id or not base_unit or not base_unit.get("is_active", 1):
        raise SampleDispatchError("کالا یا واحد پایهٔ فعال آن مشخص نیست؛ کالا را دوباره انتخاب کنید.")

    if str(basis_type or "").strip() != "وزن":
        raise SampleDispatchError("ارسال نمونه فقط بر اساس وزن کالا ثبت می‌شود؛ بسته‌بندی و تعداد در این فرم کاربردی ندارد.")

    unit = catalog_service.get_unit(str(basis_id or "").strip())
    if not unit or not unit.get("is_active", 1) or unit.get("dimension") != "وزن":
        raise SampleDispatchError("واحد وزن انتخاب‌شده معتبر یا فعال نیست.")
    if base_unit.get("dimension") != "وزن":
        raise SampleDispatchError(
            "واحد پایهٔ موجودی این کالا وزنی نیست. برای کسر نمونه بر اساس وزن، واحد پایهٔ کالا باید از گروه وزن باشد."
        )

    selected_kg = _weight_unit_factor_to_kg(unit)
    base_kg = _weight_unit_factor_to_kg(base_unit)
    if selected_kg is None:
        raise SampleDispatchError("برای این واحد وزن، ضریب عمومی تبدیل به کیلوگرم در مدیریت واحدها تعریف نشده است.")
    if base_kg is None:
        raise SampleDispatchError("برای واحد پایهٔ وزنی کالا، ضریب تبدیل به کیلوگرم در مدیریت واحدها تعریف نشده است.")

    base_quantity = quantity * selected_kg / base_kg
    if not base_quantity.is_finite() or base_quantity <= 0 or base_quantity > Decimal("1000000000000"):
        raise SampleDispatchError("وزن نمونهٔ تبدیل‌شده خارج از محدودهٔ مجاز است.")
    return base_quantity, quantity, normalize_persian_display(unit.get("name") or unit.get("symbol") or "واحد وزن")


def list_sample_measure_options(catalog_service, product):
    """Return only globally-convertible mass units for weight-only samples."""
    product = dict(product or {})
    product_id = str(product.get("id") or "").strip()
    base_unit_id = str(product.get("base_unit_id") or "").strip()
    base_unit = catalog_service.get_unit(base_unit_id) if base_unit_id else None
    if (not product_id or not base_unit or not base_unit.get("is_active", 1)
            or base_unit.get("dimension") != "وزن"
            or _weight_unit_factor_to_kg(base_unit) is None):
        return {}

    units = [dict(item) for item in (catalog_service.list_units(active_only=True) or ())
             if item.get("is_active", 1) and item.get("dimension") == "وزن"
             and _weight_unit_factor_to_kg(item) is not None]
    units.sort(key=lambda item: (
        0 if str(item.get("id") or "") == base_unit_id else 1,
        int(item.get("unit_number") or 999999),
        normalize_persian_display(item.get("name") or ""),
    ))

    records = []
    seen = set()
    for unit in units:
        unit_id = str(unit.get("id") or "").strip()
        if not unit_id or unit_id in seen:
            continue
        label = normalize_persian_display(unit.get("name") or unit.get("symbol") or "واحد وزن").strip()
        if not label:
            continue
        if any(existing == label for existing, _ in records):
            label = "{} | {}".format(label, unit_id[:6])
        records.append((label, {
            "kind": "وزن", "id": unit_id, "name": label,
            "unit_id": unit_id, "conversion_ready": True,
            "weight_to_kg_factor": format(_weight_unit_factor_to_kg(unit).normalize(), "f"),
        }))
        seen.add(unit_id)
    return dict(records)


class SampleDispatchService(object):
    """Business service for no-value sample dispatch documents."""

    def __init__(self, sales_database, party_service, catalog_service, inventory_service):
        self.database = sales_database
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.inventory_service = inventory_service

    def initialize(self):
        now = _now()
        with self.database.transaction() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS sample_dispatches(
                id TEXT PRIMARY KEY,
                document_no TEXT NOT NULL UNIQUE,
                jalali_date TEXT NOT NULL,
                gregorian_date TEXT NOT NULL,
                customer_party_id TEXT NOT NULL,
                customer_name_snapshot TEXT NOT NULL,
                warehouse_id TEXT NOT NULL,
                warehouse_name_snapshot TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'ثبت‌شده',
                inventory_sync_status TEXT NOT NULL DEFAULT 'در انتظار ثبت',
                created_at TEXT NOT NULL,
                created_by_user_id TEXT NOT NULL,
                created_by_name_snapshot TEXT NOT NULL,
                confirmed_at TEXT NOT NULL,
                confirmed_by_user_id TEXT NOT NULL
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sample_dispatch_date ON sample_dispatches(gregorian_date,created_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sample_dispatch_customer ON sample_dispatches(customer_party_id,gregorian_date)")
            conn.execute("""CREATE TABLE IF NOT EXISTS sample_dispatch_lines(
                id TEXT PRIMARY KEY,
                dispatch_id TEXT NOT NULL,
                line_no INTEGER NOT NULL,
                product_id TEXT NOT NULL,
                product_code_snapshot TEXT NOT NULL DEFAULT '',
                product_name_snapshot TEXT NOT NULL,
                base_unit_id TEXT NOT NULL,
                base_unit_name_snapshot TEXT NOT NULL,
                base_quantity TEXT NOT NULL,
                source_id TEXT NOT NULL,
                source_type_snapshot TEXT NOT NULL DEFAULT '',
                source_document_no_snapshot TEXT NOT NULL DEFAULT '',
                consignment_id_snapshot TEXT NOT NULL DEFAULT '',
                consignment_no_snapshot TEXT NOT NULL DEFAULT '',
                owner_party_id_snapshot TEXT NOT NULL DEFAULT '',
                owner_name_snapshot TEXT NOT NULL DEFAULT '',
                supplier_party_id_snapshot TEXT NOT NULL DEFAULT '',
                supplier_name_snapshot TEXT NOT NULL DEFAULT '',
                cargo_mark_snapshot TEXT NOT NULL DEFAULT '',
                grade_snapshot TEXT NOT NULL DEFAULT '',
                warehouse_id TEXT NOT NULL,
                warehouse_name_snapshot TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(dispatch_id) REFERENCES sample_dispatches(id) ON DELETE RESTRICT,
                UNIQUE(dispatch_id,line_no)
            )""")
            # Presentation snapshots retain the entered sample weight and its
            # selected weight unit. base_quantity remains the sole stock-ledger
            # quantity in the product's weight-based inventory unit. Historical
            # package/quantity snapshots are kept for backward compatibility.
            line_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(sample_dispatch_lines)").fetchall()}
            for column_name, declaration in (
                ("entered_quantity", "TEXT NOT NULL DEFAULT ''"),
                ("entered_unit_name_snapshot", "TEXT NOT NULL DEFAULT ''"),
                ("quantity_basis_type", "TEXT NOT NULL DEFAULT ''"),
                ("quantity_basis_id_snapshot", "TEXT NOT NULL DEFAULT ''"),
            ):
                if column_name not in line_columns:
                    conn.execute("ALTER TABLE sample_dispatch_lines ADD COLUMN {} {}".format(column_name, declaration))
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sample_dispatch_lines_dispatch ON sample_dispatch_lines(dispatch_id,line_no)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sample_dispatch_lines_owner ON sample_dispatch_lines(owner_party_id_snapshot,dispatch_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sample_dispatch_lines_supplier ON sample_dispatch_lines(supplier_party_id_snapshot,dispatch_id)")
            conn.execute("""CREATE TABLE IF NOT EXISTS sample_dispatch_inventory_outbox(
                id TEXT PRIMARY KEY,
                dispatch_id TEXT NOT NULL,
                line_id TEXT NOT NULL,
                source_id TEXT NOT NULL,
                warehouse_id TEXT NOT NULL,
                warehouse_name_snapshot TEXT NOT NULL,
                quantity TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'در انتظار ثبت',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '',
                inventory_document_no TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                posted_at TEXT,
                FOREIGN KEY(dispatch_id) REFERENCES sample_dispatches(id) ON DELETE RESTRICT,
                FOREIGN KEY(line_id) REFERENCES sample_dispatch_lines(id) ON DELETE RESTRICT
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sample_dispatch_outbox_status ON sample_dispatch_inventory_outbox(status,created_at)")
            conn.execute("""CREATE TABLE IF NOT EXISTS sample_dispatch_audit(
                id TEXT PRIMARY KEY, dispatch_id TEXT NOT NULL, occurred_at TEXT NOT NULL,
                actor_user_id TEXT NOT NULL, event_type TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}'
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sample_dispatch_audit_doc ON sample_dispatch_audit(dispatch_id,occurred_at)")
        return True

    def _snapshot_header(self, payload):
        data = dict(payload or {})
        customer_id = str(data.get("customer_party_id") or "").strip()
        customer = self.party_service.get_party(customer_id) if customer_id else None
        if not customer or not customer.get("is_active") or "customer" not in customer.get("roles", ()):
            raise SampleDispatchError("مشتری فعال را انتخاب کنید.")

        warehouse_id = str(data.get("warehouse_id") or "").strip()
        warehouse_all = bool(data.get("warehouse_all")) and not warehouse_id
        warehouse = self.catalog_service.get_warehouse(warehouse_id) if warehouse_id else None
        if warehouse_all:
            warehouse_name = "همه انبارها"
        elif not warehouse or not warehouse.get("is_active"):
            raise SampleDispatchError("انبار فعال را انتخاب کنید.")
        else:
            warehouse_name = warehouse.get("name") or ""

        jalali_date = to_standard_digits(str(data.get("jalali_date") or "").strip()).replace("-", "/")
        gregorian_date = str(data.get("gregorian_date") or "").strip()
        if len(jalali_date.split("/")) != 3:
            raise SampleDispatchError("تاریخ شمسی را به‌درستی وارد کنید.")
        try:
            datetime.strptime(gregorian_date, "%Y-%m-%d")
        except ValueError:
            raise SampleDispatchError("تاریخ میلادی متناظر با تاریخ شمسی معتبر نیست.")
        return {
            "customer_party_id": customer_id,
            "customer_name_snapshot": customer.get("display_name") or "",
            "warehouse_id": warehouse_id,
            "warehouse_name_snapshot": warehouse_name,
            "warehouse_all": warehouse_all,
            "jalali_date": jalali_date,
            "gregorian_date": gregorian_date,
            "notes": normalize_persian_display(data.get("notes") or "").strip(),
        }

    def _snapshot_lines(self, raw_lines, warehouse_id, allow_all=False):
        if not raw_lines:
            raise SampleDispatchError("فرم ارسال نمونه باید دست‌کم یک ردیف کالا داشته باشد.")
        sources = self.inventory_service.list_balances(
            warehouse_id="" if allow_all else warehouse_id,
            include_zero=False, stock_state="قابل برداشت",
        )
        # A stock source may legitimately be present in more than one warehouse
        # after transfers. Keep each balance as a distinct source-location pair.
        source_map = {
            (str(item.get("id")), str(item.get("warehouse_id") or item.get("balance_warehouse_id") or "")): item
            for item in sources
        }
        sources_by_id = {}
        for source in sources:
            sources_by_id.setdefault(str(source.get("id")), []).append(source)
        aggregate = {}
        result = []
        allowed_source_types = {"خرید", "امانی"}
        for index, raw in enumerate(raw_lines, 1):
            item = dict(raw or {})
            product_id = str(item.get("product_id") or "").strip()
            product = self.catalog_service.get_product(product_id) if product_id else None
            if not product or not product.get("is_active"):
                raise SampleDispatchError("کالای ردیف {} انتخاب نشده یا غیرفعال است.".format(index))
            source_id = str(item.get("source_id") or "").strip()
            line_warehouse_id = str(item.get("warehouse_id") or warehouse_id or "").strip()
            if not line_warehouse_id and allow_all:
                candidates = sources_by_id.get(source_id, ())
                if len(candidates) == 1:
                    line_warehouse_id = str(candidates[0].get("warehouse_id") or "")
                else:
                    raise SampleDispatchError(
                        "انبار مبدأ ردیف {} مشخص نیست؛ کالا و منبع را دوباره از فهرست انتخاب کنید.".format(index)
                    )
            source = source_map.get((source_id, line_warehouse_id))
            if not source:
                raise SampleDispatchError("منبع موجودی ردیف {} دیگر قابل برداشت نیست؛ منبع را دوباره انتخاب کنید.".format(index))
            if str(source.get("product_id") or "") != product_id:
                raise SampleDispatchError("کالای انتخاب‌شده با محموله یا منبع موجودی ردیف {} یکسان نیست.".format(index))
            if not allow_all and line_warehouse_id != warehouse_id:
                raise SampleDispatchError("انبار منبع موجودی ردیف {} با انبار فرم یکسان نیست.".format(index))
            source_type = str(source.get("source_type") or "امانی")
            if source_type not in allowed_source_types:
                raise SampleDispatchError("نوع منبع کالای ردیف {} برای ارسال نمونه پشتیبانی نمی‌شود.".format(index))
            basis_type = str(item.get("quantity_basis_type") or "").strip()
            basis_id = str(item.get("quantity_basis_id") or item.get("quantity_basis_id_snapshot") or "").strip()
            entered_raw = item.get("entered_quantity")
            entered_unit_name = str(item.get("entered_unit_name_snapshot") or "").strip()
            has_measurement_data = bool(basis_type or basis_id or str(entered_raw or "").strip())
            if has_measurement_data:
                if not basis_type or not basis_id or not str(entered_raw or "").strip():
                    raise SampleDispatchError(
                        "واحد مقدار و مقدار نمونهٔ ردیف {} کامل نیست؛ ردیف را دوباره انتخاب کنید.".format(index)
                    )
                quantity, entered_quantity, entered_unit_name = calculate_sample_base_quantity(
                    self.catalog_service, product, basis_type, basis_id, entered_raw,
                )
            else:
                # Backward compatibility for legacy callers: base_quantity has
                # always meant stock unit. Partial new-form data is never accepted.
                quantity = _decimal_quantity(item.get("base_quantity"))
                entered_quantity = quantity
                entered_unit_name = entered_unit_name or str(
                    item.get("base_unit_name_snapshot") or product.get("base_unit_name") or ""
                )
                basis_type, basis_id = "", ""
            source_balance = Decimal(str(source.get("balance") or "0"))
            aggregate_key = (source_id, line_warehouse_id)
            already = aggregate.get(aggregate_key, Decimal("0"))
            if quantity + already > source_balance:
                raise SampleDispatchError(
                    "مقدار نمونه ردیف {} از مقدار قابل برداشت این منبع بیشتر است.".format(index)
                )
            aggregate[aggregate_key] = already + quantity
            base_unit_id = str(product.get("base_unit_id") or source.get("base_unit_id") or "")
            base_unit = self.catalog_service.get_unit(base_unit_id) if base_unit_id else None
            if not base_unit:
                raise SampleDispatchError("واحد پایه کالای ردیف {} پیدا نشد.".format(index))
            if str(source.get("base_unit_id") or base_unit_id) != base_unit_id:
                raise SampleDispatchError("واحد پایه منبع موجودی با واحد پایه فعلی کالا متفاوت است؛ این ردیف قابل ارسال نیست.")
            source_warehouse_name = (source.get("warehouse_name") or source.get("balance_warehouse_name") or "")
            result.append({
                "line_no": index, "product_id": product_id,
                "product_code_snapshot": product.get("product_code") or "",
                "product_name_snapshot": product.get("name") or "",
                "base_unit_id": base_unit_id,
                "base_unit_name_snapshot": source.get("base_unit_name") or base_unit.get("name") or "",
                "base_quantity": _decimal_text(quantity),
                "entered_quantity": _decimal_text(entered_quantity),
                "entered_unit_name_snapshot": normalize_persian_display(entered_unit_name),
                "quantity_basis_type": basis_type,
                "quantity_basis_id_snapshot": basis_id,
                "source_id": source_id,
                "source_type_snapshot": source_type,
                "source_document_no_snapshot": source.get("source_document_no") or "",
                "consignment_id_snapshot": source.get("consignment_id") or "",
                "consignment_no_snapshot": source.get("consignment_no") or "",
                "owner_party_id_snapshot": source.get("owner_party_id") or "",
                "owner_name_snapshot": source.get("owner_name") or "",
                "supplier_party_id_snapshot": source.get("supplier_party_id") or "",
                "supplier_name_snapshot": source.get("supplier_name") or "",
                "cargo_mark_snapshot": source.get("cargo_mark") or "",
                "grade_snapshot": source.get("grade") or "",
                "warehouse_id": line_warehouse_id,
                "warehouse_name_snapshot": source_warehouse_name,
                "notes": normalize_persian_display(item.get("notes") or "").strip(),
            })
        return result

    def create_dispatch(self, payload, actor_user_id, actor_name):
        actor_id = str(actor_user_id or "").strip()
        actor_label = normalize_persian_display(actor_name or "کاربر").strip() or "کاربر"
        if not actor_id:
            raise SampleDispatchError("کاربر ثبت‌کننده مشخص نیست؛ دوباره وارد نرم‌افزار شوید.")
        header = self._snapshot_header(payload)
        lines = self._snapshot_lines((payload or {}).get("lines") or (), header["warehouse_id"],
                                     allow_all=header.get("warehouse_all", False))
        dispatch_id = _id()
        now = _now()
        jalali_year = header["jalali_date"].split("/")[0]
        with self.database.transaction() as conn:
            sequence = int(conn.execute(
                "SELECT COUNT(*) FROM sample_dispatches WHERE document_no LIKE ?", ("SMP-{}-%".format(jalali_year),)
            ).fetchone()[0]) + 1
            document_no = "SMP-{}-{:06d}".format(jalali_year, sequence)
            conn.execute("""INSERT INTO sample_dispatches(
                id,document_no,jalali_date,gregorian_date,customer_party_id,customer_name_snapshot,
                warehouse_id,warehouse_name_snapshot,notes,status,inventory_sync_status,
                created_at,created_by_user_id,created_by_name_snapshot,confirmed_at,confirmed_by_user_id
            ) VALUES(?,?,?,?,?,?,?,?,?,'ثبت‌شده','در انتظار ثبت',?,?,?,?,?)""",
                (dispatch_id, document_no, header["jalali_date"], header["gregorian_date"],
                 header["customer_party_id"], header["customer_name_snapshot"], header["warehouse_id"],
                 header["warehouse_name_snapshot"], header["notes"], now, actor_id, actor_label, now, actor_id))
            for line in lines:
                line_id = _id()
                conn.execute("""INSERT INTO sample_dispatch_lines(
                    id,dispatch_id,line_no,product_id,product_code_snapshot,product_name_snapshot,
                    base_unit_id,base_unit_name_snapshot,base_quantity,entered_quantity,
                    entered_unit_name_snapshot,quantity_basis_type,quantity_basis_id_snapshot,
                    source_id,source_type_snapshot,source_document_no_snapshot,consignment_id_snapshot,
                    consignment_no_snapshot,owner_party_id_snapshot,owner_name_snapshot,
                    supplier_party_id_snapshot,supplier_name_snapshot,cargo_mark_snapshot,grade_snapshot,
                    warehouse_id,warehouse_name_snapshot,notes
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (line_id, dispatch_id, line["line_no"], line["product_id"], line["product_code_snapshot"],
                     line["product_name_snapshot"], line["base_unit_id"], line["base_unit_name_snapshot"],
                     line["base_quantity"], line["entered_quantity"], line["entered_unit_name_snapshot"],
                     line["quantity_basis_type"], line["quantity_basis_id_snapshot"], line["source_id"],
                     line["source_type_snapshot"], line["source_document_no_snapshot"], line["consignment_id_snapshot"],
                     line["consignment_no_snapshot"], line["owner_party_id_snapshot"], line["owner_name_snapshot"],
                     line["supplier_party_id_snapshot"], line["supplier_name_snapshot"], line["cargo_mark_snapshot"],
                     line["grade_snapshot"], line["warehouse_id"], line["warehouse_name_snapshot"], line["notes"]))
                conn.execute("""INSERT INTO sample_dispatch_inventory_outbox(
                    id,dispatch_id,line_id,source_id,warehouse_id,warehouse_name_snapshot,quantity,
                    idempotency_key,status,created_at
                ) VALUES(?,?,?,?,?,?,?,?,'در انتظار ثبت',?)""",
                    (_id(), dispatch_id, line_id, line["source_id"], line["warehouse_id"],
                     line["warehouse_name_snapshot"], line["base_quantity"],
                     "sample-dispatch:{}:{}".format(dispatch_id, line_id), now))
            conn.execute("""INSERT INTO sample_dispatch_audit(
                id,dispatch_id,occurred_at,actor_user_id,event_type,details_json
            ) VALUES(?,?,?,?,'ثبت ارسال نمونه',?)""",
                (_id(), dispatch_id, now, actor_id, json.dumps({
                    "document_no": document_no, "customer_party_id": header["customer_party_id"],
                    "line_count": len(lines), "actor_name": actor_label,
                }, ensure_ascii=False)))
        sync = self.sync_pending_inventory(dispatch_id=dispatch_id, actor_user_id=actor_id)
        dispatch = self.get_dispatch(dispatch_id)
        dispatch["inventory_sync_result"] = sync
        return dispatch

    def sync_pending_inventory(self, dispatch_id=None, actor_user_id="system"):
        clauses = ["o.status<>'ثبت‌شده'"]
        params = []
        if dispatch_id:
            clauses.append("o.dispatch_id=?")
            params.append(str(dispatch_id))
        rows = self.database.connection.execute(
            "SELECT o.*,d.document_no,d.customer_party_id,d.customer_name_snapshot,"
            "d.created_by_user_id,d.created_by_name_snapshot "
            "FROM sample_dispatch_inventory_outbox o JOIN sample_dispatches d ON d.id=o.dispatch_id "
            "WHERE " + " AND ".join(clauses) + " ORDER BY o.created_at,o.id", params,
        ).fetchall()
        posted, failed = 0, []
        for row in rows:
            try:
                result = self.inventory_service.issue_sample_quantity(
                    row["source_id"], row["warehouse_id"], row["warehouse_name_snapshot"],
                    row["quantity"], row["document_no"], row["dispatch_id"], row["line_id"],
                    row["customer_party_id"], row["customer_name_snapshot"],
                    row["created_by_user_id"] or actor_user_id,
                    idempotency_key=row["idempotency_key"],
                    actor_user_name_snapshot=row["created_by_name_snapshot"],
                )
                with self.database.transaction() as conn:
                    conn.execute("""UPDATE sample_dispatch_inventory_outbox
                        SET status='ثبت‌شده',attempts=attempts+1,last_error='',inventory_document_no=?,posted_at=?
                        WHERE id=? AND status<>'ثبت‌شده'""",
                        (str(result.get("document_no") or ""), _now(), row["id"]))
                posted += 1
            except Exception as exc:
                error = str(exc)[:1000]
                with self.database.transaction() as conn:
                    conn.execute("UPDATE sample_dispatch_inventory_outbox SET attempts=attempts+1,last_error=? WHERE id=?",
                                 (error, row["id"]))
                failed.append({"line_id": row["line_id"], "error": error})
        if dispatch_id:
            pending = int(self.database.connection.execute(
                "SELECT COUNT(*) FROM sample_dispatch_inventory_outbox WHERE dispatch_id=? AND status<>'ثبت‌شده'",
                (str(dispatch_id),),
            ).fetchone()[0])
            with self.database.transaction() as conn:
                conn.execute("UPDATE sample_dispatches SET inventory_sync_status=? WHERE id=?",
                             ("ثبت‌شده" if pending == 0 else "نیازمند پیگیری موجودی", str(dispatch_id)))
        return {"posted": posted, "failed": failed, "pending": len(rows) - posted}

    def get_dispatch(self, dispatch_id):
        row = self.database.connection.execute(
            "SELECT * FROM sample_dispatches WHERE id=?", (str(dispatch_id),)
        ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["lines"] = [dict(item) for item in self.database.connection.execute(
            "SELECT * FROM sample_dispatch_lines WHERE dispatch_id=? ORDER BY line_no", (str(dispatch_id),)
        ).fetchall()]
        result["inventory_events"] = [dict(item) for item in self.database.connection.execute(
            "SELECT line_id,status,attempts,last_error,inventory_document_no,posted_at "
            "FROM sample_dispatch_inventory_outbox WHERE dispatch_id=? ORDER BY created_at,id", (str(dispatch_id),)
        ).fetchall()]
        return result

    def list_dispatches(self, search="", limit=500):
        safe_limit = max(1, min(5000, int(limit or 500)))
        rows = self.database.connection.execute(
            "SELECT d.*,(SELECT COUNT(*) FROM sample_dispatch_lines l WHERE l.dispatch_id=d.id) AS line_count "
            "FROM sample_dispatches d ORDER BY d.gregorian_date DESC,d.created_at DESC LIMIT ?", (safe_limit,)
        ).fetchall()
        result = [dict(row) for row in rows]
        if str(search or "").strip():
            term = normalize_persian_display(search).casefold()
            result = [item for item in result if term in " ".join((item.get("document_no", ""),
                item.get("customer_name_snapshot", ""), item.get("jalali_date", ""),
                item.get("created_by_name_snapshot", ""))).casefold()]
        for item in result:
            quantities = self.database.connection.execute(
                "SELECT product_name_snapshot,base_quantity,base_unit_name_snapshot,"
                "entered_quantity,entered_unit_name_snapshot FROM sample_dispatch_lines "
                "WHERE dispatch_id=? ORDER BY line_no", (item["id"],)
            ).fetchall()
            def _summary_amount(value):
                try:
                    amount = Decimal(str(value or "0"))
                    if amount == amount.to_integral_value():
                        rendered = "{:,.0f}".format(amount)
                    else:
                        left, dot, right = format(amount.normalize(), "f").partition(".")
                        rendered = "{:,.0f}".format(Decimal(left)) + (dot + right if dot else "")
                    return to_persian_digits(rendered.replace(",", "٬").replace(".", "٫"))
                except (InvalidOperation, ValueError, TypeError):
                    return to_persian_digits(str(value or "—"))

            item["quantity_summary"] = "؛ ".join(
                "{} ({})".format(
                    rtl_quantity_text(
                        _summary_amount(row["entered_quantity"] or row["base_quantity"]),
                        row["entered_unit_name_snapshot"] or row["base_unit_name_snapshot"] or "",
                    ),
                    row["product_name_snapshot"],
                ) for row in quantities
            )
        return result

    def list_party_activities(self, party_id, start_date=None, end_date=None):
        """Read-only memo entries surfaced in the customer/owner statement."""
        party_id = str(party_id or "")
        if not party_id:
            return []
        clauses = ["(d.customer_party_id=? OR l.owner_party_id_snapshot=? OR l.supplier_party_id_snapshot=?)"]
        params = [party_id, party_id, party_id]
        if start_date:
            clauses.append("d.gregorian_date>=?")
            params.append(str(start_date))
        if end_date:
            clauses.append("d.gregorian_date<=?")
            params.append(str(end_date))
        rows = self.database.connection.execute(
            "SELECT d.*,l.* FROM sample_dispatches d JOIN sample_dispatch_lines l ON l.dispatch_id=d.id "
            "WHERE " + " AND ".join(clauses) + " ORDER BY d.gregorian_date,d.created_at,d.document_no,l.line_no", params,
        ).fetchall()
        grouped = {}
        for raw in rows:
            row = dict(raw)
            key = row["id"]
            activity = grouped.setdefault(key, {
                "dispatch_id": row["id"], "document_no": row["document_no"],
                "jalali_date": row["jalali_date"], "gregorian_date": row["gregorian_date"],
                "created_at": row["created_at"], "created_by_user_id": row["created_by_user_id"],
                "created_by_name_snapshot": row["created_by_name_snapshot"],
                "customer_name_snapshot": row["customer_name_snapshot"],
                "lines": [],
            })
            if row["customer_party_id"] == party_id:
                role = "customer"
                target_name = row["customer_name_snapshot"]
                description = "ارسال نمونه کالا به مشتری {}".format(target_name)
            elif row.get("owner_party_id_snapshot") == party_id:
                role = "cargo_owner"
                target_name = row.get("owner_name_snapshot") or "صاحب بار"
                description = "کسر نمونه از محموله متعلق به {} برای مشتری {}".format(
                    target_name, row["customer_name_snapshot"])
            else:
                role = "supplier"
                target_name = row.get("supplier_name_snapshot") or "تأمین‌کننده"
                description = "کسر نمونه از موجودی خریداری‌شده تأمین‌کننده {} برای مشتری {}".format(
                    target_name, row["customer_name_snapshot"])
            if not any(item.get("role") == role for item in activity["lines"]):
                activity["role"] = role
            line = {
                "product_name": row["product_name_snapshot"],
                "quantity": row.get("entered_quantity") or row["base_quantity"],
                "unit": row.get("entered_unit_name_snapshot") or row["base_unit_name_snapshot"],
                "consignment_no": row["consignment_no_snapshot"],
                "source_document_no": row["source_document_no_snapshot"],
                "owner_name": row["owner_name_snapshot"], "cargo_mark": row["cargo_mark_snapshot"],
                "description": description, "role": role,
            }
            activity["lines"].append(line)
        result = []
        for item in grouped.values():
            role = item.get("role") or "customer"
            details = "؛ ".join("{}: {} {}{}".format(
                line["product_name"],
                to_persian_digits(str(line["quantity"]).replace(".", "٫")),
                line["unit"],
                " | محموله {}".format(to_persian_digits(line["consignment_no"])) if line["consignment_no"] else "",
            ) for line in item["lines"])
            try:
                timestamp_text = str(item.get("created_at") or "")
                normalized_timestamp = timestamp_text[:-1] + "+00:00" if timestamp_text.endswith("Z") else timestamp_text
                local_clock = datetime.fromisoformat(normalized_timestamp).astimezone().strftime("%H:%M:%S")
                local_clock = to_persian_digits(local_clock)
            except Exception:
                local_clock = "—"
            item.update({
                "role": role,
                "journal_no": item["document_no"],
                "source_module": "samples",
                "source_type": "sample_dispatch",
                "source_id": item["dispatch_id"],
                "source_document_no_snapshot": item["document_no"],
                "description": "{} | {} | ثبت در تاریخ {} ساعت {} توسط {}".format(
                    item["lines"][0]["description"], details,
                    to_persian_digits(item["jalali_date"]), local_clock,
                    item["created_by_name_snapshot"],
                ),
                "debit_minor": 0, "credit_minor": 0,
                "account_name": "اطلاع‌رسانی ارسال نمونه", "account_code": "",
            })
            result.append(item)
        return result
