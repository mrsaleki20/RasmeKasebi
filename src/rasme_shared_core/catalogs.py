"""دفتر پایهٔ واحدها، گروه کالا، کالاها و انبارها برای رسم کاسبی."""
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from .persian_text import normalize_persian_display, search_matches, to_standard_digits, to_standard_decimal_text, to_persian_digits
from .numbering import DocumentNumberingService

SCHEMA_VERSION = 5
UNIT_DIMENSIONS = ("وزن", "تعداد", "حجم", "طول", "سفارشی")
CONVERSION_MODES = ("ثابت", "متغیر")


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _digits(value):
    return to_standard_decimal_text(str(value or ""))


def _new_id():
    return str(uuid.uuid4())


class CatalogValidationError(ValueError):
    """خطای اعتبارسنجی اطلاعات پایه کالا و انبار."""


class CatalogDatabase(object):
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
        self.connection = sqlite3.connect(
            self.path, timeout=15, isolation_level=None, check_same_thread=False
        )
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA busy_timeout = 15000")
        if self.path != ":memory:":
            self.connection.execute("PRAGMA journal_mode = WAL")
        self.connection.execute("PRAGMA synchronous = FULL")

    @contextmanager
    def transaction(self):
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self.connection
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def initialize(self, now_text=None):
        now_text = now_text or _now()
        with self.transaction() as conn:
            current = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if current > SCHEMA_VERSION:
                raise RuntimeError("نسخهٔ دفتر کالا و انبار از نسخهٔ برنامه جدیدتر است.")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, description TEXT NOT NULL)"
            )
            if current < 1:
                conn.execute("""CREATE TABLE IF NOT EXISTS units (
                    id TEXT PRIMARY KEY,
                    unit_number INTEGER NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    symbol TEXT NOT NULL DEFAULT '',
                    dimension TEXT NOT NULL CHECK(dimension IN ('وزن','تعداد','حجم','طول','سفارشی')),
                    decimal_places INTEGER NOT NULL DEFAULT 3 CHECK(decimal_places BETWEEN 0 AND 6),
                    is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
                    is_system INTEGER NOT NULL DEFAULT 0 CHECK(is_system IN (0,1)),
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL, updated_by_user_id TEXT NOT NULL
                )""")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_units_active_name ON units(name) WHERE is_active=1")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_units_dimension_active ON units(dimension,is_active)")

                conn.execute("""CREATE TABLE IF NOT EXISTS product_categories (
                    id TEXT PRIMARY KEY,
                    category_number INTEGER NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    parent_id TEXT,
                    description TEXT NOT NULL DEFAULT '',
                    is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL, updated_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(parent_id) REFERENCES product_categories(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_categories_active_name_parent ON product_categories(name,COALESCE(parent_id,'')) WHERE is_active=1")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_categories_parent_active ON product_categories(parent_id,is_active)")

                conn.execute("""CREATE TABLE IF NOT EXISTS products (
                    id TEXT PRIMARY KEY,
                    product_number INTEGER NOT NULL UNIQUE,
                    product_code TEXT NOT NULL DEFAULT '',
                    name TEXT NOT NULL,
                    category_id TEXT,
                    base_unit_id TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL, updated_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(category_id) REFERENCES product_categories(id) ON DELETE RESTRICT,
                    FOREIGN KEY(base_unit_id) REFERENCES units(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_products_active_name ON products(name) WHERE is_active=1")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_products_code ON products(product_code) WHERE product_code<>''")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_products_category_active ON products(category_id,is_active)")

                conn.execute("""CREATE TABLE IF NOT EXISTS product_units (
                    id TEXT PRIMARY KEY,
                    product_id TEXT NOT NULL,
                    unit_id TEXT NOT NULL,
                    conversion_mode TEXT NOT NULL CHECK(conversion_mode IN ('ثابت','متغیر')),
                    factor_to_base TEXT,
                    is_purchase_unit INTEGER NOT NULL DEFAULT 0 CHECK(is_purchase_unit IN (0,1)),
                    is_sales_unit INTEGER NOT NULL DEFAULT 0 CHECK(is_sales_unit IN (0,1)),
                    is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
                    UNIQUE(product_id,unit_id),
                    FOREIGN KEY(product_id) REFERENCES products(id) ON DELETE RESTRICT,
                    FOREIGN KEY(unit_id) REFERENCES units(id) ON DELETE RESTRICT,
                    CHECK((conversion_mode='ثابت' AND factor_to_base IS NOT NULL) OR
                          (conversion_mode='متغیر' AND factor_to_base IS NULL))
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_product_units_product ON product_units(product_id,is_active)")

                conn.execute("""CREATE TABLE IF NOT EXISTS warehouses (
                    id TEXT PRIMARY KEY,
                    warehouse_number INTEGER NOT NULL UNIQUE,
                    code TEXT NOT NULL DEFAULT '',
                    name TEXT NOT NULL,
                    address TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL, updated_by_user_id TEXT NOT NULL
                )""")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_warehouses_active_name ON warehouses(name) WHERE is_active=1")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_warehouses_code ON warehouses(code) WHERE code<>''")

                conn.execute("""CREATE TABLE IF NOT EXISTS catalog_audit (
                    id TEXT PRIMARY KEY,
                    entity_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}'
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_catalog_audit_entity_time ON catalog_audit(entity_type,entity_id,occurred_at,id)")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_catalog_audit_no_update
                    BEFORE UPDATE ON catalog_audit BEGIN SELECT RAISE(ABORT,'catalog audit records are immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_catalog_audit_no_delete
                    BEFORE DELETE ON catalog_audit BEGIN SELECT RAISE(ABORT,'catalog audit records are immutable'); END""")
                for table in ("units", "product_categories", "products", "warehouses"):
                    conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_{0}_no_delete
                        BEFORE DELETE ON {0} BEGIN SELECT RAISE(ABORT,'catalog records must be deactivated, not deleted'); END""".format(table))
                conn.execute(
                    "INSERT INTO schema_migrations(version,applied_at,description) VALUES(1,?,?)",
                    (now_text, "ایجاد دفتر واحدها، گروه کالا، کالاها، واحدهای هر کالا و انبارها"),
                )
                conn.execute("PRAGMA user_version = 1")
                self._seed_units(conn, now_text)
                current = 1
            if current < 2:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(product_units)").fetchall()}
                if "package_has_variable_weight" not in columns:
                    conn.execute(
                        "ALTER TABLE product_units ADD COLUMN package_has_variable_weight "
                        "INTEGER NOT NULL DEFAULT 0 CHECK(package_has_variable_weight IN (0,1))"
                    )
                # Legacy column retained only for schema compatibility. The old
                # per-product checkbox is no longer imported, read by workflows,
                # displayed or written by current product forms.
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(2,?,?)",
                    (now_text, "افزودن نشانگر ثبت وزن واقعی بسته‌بندی در واحدهای هر کالا"),
                )
                conn.execute("PRAGMA user_version = 2")
                current = 2
            if current < 3:
                # Weight units can optionally define their multiplier to the
                # canonical kilogram. Standard units are seeded automatically;
                # custom weight units can provide the factor in unit settings.
                columns = {row[1] for row in conn.execute("PRAGMA table_info(units)").fetchall()}
                if "weight_to_kg_factor" not in columns:
                    conn.execute("ALTER TABLE units ADD COLUMN weight_to_kg_factor TEXT NOT NULL DEFAULT ''")
                conn.execute("UPDATE units SET weight_to_kg_factor='0.001' WHERE dimension='وزن' AND (name='گرم' OR symbol='گرم') AND weight_to_kg_factor=''")
                conn.execute("UPDATE units SET weight_to_kg_factor='1' WHERE dimension='وزن' AND (name='کیلوگرم' OR name='کیلو' OR symbol='کیلو') AND weight_to_kg_factor=''")
                conn.execute("UPDATE units SET weight_to_kg_factor='1000' WHERE dimension='وزن' AND name='تن' AND weight_to_kg_factor=''")
                # The old per-package checkbox is no longer part of the data
                # model. Keep the legacy column for existing databases, but
                # neutralize all stored values so no workflow reads it.
                product_unit_columns = {row[1] for row in conn.execute("PRAGMA table_info(product_units)").fetchall()}
                if "package_has_variable_weight" in product_unit_columns:
                    conn.execute("UPDATE product_units SET package_has_variable_weight=0")
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(3,?,?)",
                    (now_text, "تفکیک وزن واقعی از بسته‌بندی، افزودن ضریب واحد وزن به کیلوگرم و حذف نشانگر قدیمی وزن بسته"),
                )
                conn.execute("PRAGMA user_version = 3")
                current = 3
            if current < 4:
                conn.execute("""CREATE TABLE IF NOT EXISTS packaging_types(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE,
                    count_unit_id TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
                    is_system INTEGER NOT NULL DEFAULT 0 CHECK(is_system IN (0,1)),
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL, updated_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(count_unit_id) REFERENCES units(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_packaging_types_active ON packaging_types(is_active,name)")
                conn.execute("""CREATE TABLE IF NOT EXISTS product_packages(
                    id TEXT PRIMARY KEY, product_id TEXT NOT NULL,
                    flow_type TEXT NOT NULL CHECK(flow_type IN ('خرید','فروش')),
                    packaging_type_id TEXT NOT NULL, content_quantity TEXT NOT NULL,
                    content_unit_id TEXT NOT NULL, content_base_quantity TEXT NOT NULL,
                    base_unit_id_snapshot TEXT NOT NULL, package_name TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL, updated_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(product_id) REFERENCES products(id) ON DELETE RESTRICT,
                    FOREIGN KEY(packaging_type_id) REFERENCES packaging_types(id) ON DELETE RESTRICT,
                    FOREIGN KEY(content_unit_id) REFERENCES units(id) ON DELETE RESTRICT,
                    FOREIGN KEY(base_unit_id_snapshot) REFERENCES units(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_product_packages_active_name ON product_packages(product_id,flow_type,package_name) WHERE is_active=1")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_product_packages_product_flow ON product_packages(product_id,flow_type,is_active)")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_product_packages_no_delete
                    BEFORE DELETE ON product_packages BEGIN SELECT RAISE(ABORT,'product packages must be deactivated, not deleted'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_packaging_types_no_delete
                    BEFORE DELETE ON packaging_types BEGIN SELECT RAISE(ABORT,'packaging types must be deactivated, not deleted'); END""")
                # Default container types. A new, user-defined type is kept in
                # this shared list and can then be reused for any product.
                count_units = {row['name']: row['id'] for row in conn.execute(
                    "SELECT id,name FROM units WHERE is_active=1"
                ).fetchall()}
                fallback_count_unit = count_units.get('بسته') or count_units.get('عدد')
                defaults = (
                    ('پاکت', 'بسته'), ('جعبه', 'جعبه'), ('قوطی', 'بسته'),
                    ('بطری', 'بسته'), ('کارتن', 'کارتن'), ('کیسه', 'بسته'),
                    ('گونی', 'گونی'), ('بسته', 'بسته'),
                )
                for type_name, count_unit_name in defaults:
                    count_unit_id = count_units.get(count_unit_name) or fallback_count_unit
                    if not count_unit_id:
                        continue
                    existing = conn.execute("SELECT id FROM packaging_types WHERE name=?", (type_name,)).fetchone()
                    if not existing:
                        conn.execute("INSERT INTO packaging_types(id,name,count_unit_id,is_active,is_system,created_at,updated_at,created_by_user_id,updated_by_user_id) VALUES(?,?,?,?,?,?,?,?,?)",
                                     (_new_id(), type_name, count_unit_id, 1, 1, now_text, now_text, 'system', 'system'))
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(4,?,?)",
                    (now_text, "افزودن انواع بسته‌بندی پیش‌فرض و بسته‌بندی مستقل خرید و فروش برای هر کالا"),
                )
                conn.execute("PRAGMA user_version = 4")

            if current < 5:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(warehouses)").fetchall()}
                if "system_role" not in columns:
                    conn.execute("ALTER TABLE warehouses ADD COLUMN system_role TEXT NOT NULL DEFAULT ''")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_warehouses_system_role ON warehouses(system_role) WHERE system_role<>''")
                conn.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(5,?,?)",
                             (now_text, "افزودن نقش سیستمی انبار ضایعات"))
                conn.execute("PRAGMA user_version = 5")
                current = 5

    @staticmethod
    def _seed_units(conn, now_text):
        seeds = (
            ("گرم", "گرم", "وزن", 0), ("کیلوگرم", "کیلو", "وزن", 1),
            ("تن", "تن", "وزن", 3), ("عدد", "عدد", "تعداد", 1),
            ("بسته", "بسته", "تعداد", 0), ("جعبه", "جعبه", "تعداد", 0),
            ("کارتن", "کارتن", "تعداد", 0), ("گونی", "گونی", "تعداد", 0),
        )
        for index, (name, symbol, dimension, decimals) in enumerate(seeds, start=1):
            unit_id = _new_id()
            conn.execute(
                "INSERT OR IGNORE INTO units(id,unit_number,name,symbol,dimension,decimal_places,is_active,is_system,created_at,updated_at,created_by_user_id,updated_by_user_id) "
                "VALUES(?,?,?,?,?,?,1,1,?,?,?,?)",
                (unit_id, index, name, symbol, dimension, decimals, now_text, now_text, "system", "system"),
            )

    def close(self):
        self.connection.close()


class CatalogService(object):
    """اعتبارسنجی و عملیات ثبت/ویرایش/غیرفعال‌سازی اطلاعات پایه."""
    # STAGE571_STORAGE_PATH_METADATA
    def get_storage_path(self):
        """Return the active SQLite main-file path through the read-only service API."""
        try:
            row = self.database.connection.execute("PRAGMA database_list").fetchone()
            if row is not None:
                try:
                    path = str(row["file"] or "")
                except (KeyError, TypeError):
                    path = str(row[2] or "")
                if path:
                    return os.path.realpath(path)
        except Exception:
            pass
        return str(getattr(self.database, "path", "") or ":memory:")


    def __init__(self, database):
        self.database = database
        self.numbering = DocumentNumberingService(database)

    def _audit(self, conn, entity_type, entity_id, actor, event, details=None, now=None):
        conn.execute(
            "INSERT INTO catalog_audit(id,entity_type,entity_id,occurred_at,actor_user_id,event_type,details_json) VALUES(?,?,?,?,?,?,?)",
            (_new_id(), entity_type, entity_id, now or _now(), str(actor or ""), event,
             json.dumps(details or {}, ensure_ascii=False, sort_keys=True)),
        )

    def _next_number(self, conn, table, column):
        return int(conn.execute("SELECT COALESCE(MAX({0}),0)+1 FROM {1}".format(column, table)).fetchone()[0])

    # ---- واحدها ----
    def list_units(self, active_only=True):
        sql = "SELECT * FROM units" + (" WHERE is_active=1" if active_only else "") + " ORDER BY unit_number"
        return [dict(row) for row in self.database.connection.execute(sql).fetchall()]

    def create_unit(self, payload, actor_user_id):
        data = dict(payload or {})
        name = normalize_persian_display(data.get("name", "")).strip()
        symbol = normalize_persian_display(data.get("symbol", "")).strip()
        dimension = str(data.get("dimension") or "").strip()
        decimals = int(_digits(data.get("decimal_places", 3)) or 0)
        weight_factor = self._normalize_weight_factor(dimension, data.get("weight_to_kg_factor"), name, symbol)
        if not name:
            raise CatalogValidationError("نام واحد اندازه‌گیری را وارد کنید.")
        if dimension not in UNIT_DIMENSIONS:
            raise CatalogValidationError("گروه واحد اندازه‌گیری را انتخاب کنید.")
        if not 0 <= decimals <= 6:
            raise CatalogValidationError("تعداد رقم اعشار باید بین صفر تا شش باشد.")
        now, item_id = _now(), _new_id()
        try:
            with self.database.transaction() as conn:
                number = self._next_number(conn, "units", "unit_number")
                conn.execute("INSERT INTO units(id,unit_number,name,symbol,dimension,decimal_places,weight_to_kg_factor,created_at,updated_at,created_by_user_id,updated_by_user_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                             (item_id, number, name, symbol, dimension, decimals, weight_factor, now, now, actor_user_id, actor_user_id))
                self._audit(conn, "unit", item_id, actor_user_id, "create", data, now)
        except sqlite3.IntegrityError:
            raise CatalogValidationError("واحدی با این نام از قبل وجود دارد.")
        return self.get_unit(item_id)

    def get_unit(self, item_id):
        row = self.database.connection.execute("SELECT * FROM units WHERE id=?", (item_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _normalize_weight_factor(dimension, raw_value, name="", symbol=""):
        if dimension != "وزن":
            return ""
        raw = _digits(raw_value)
        if not raw:
            normalized_name = normalize_persian_display(name).replace(" ", "")
            normalized_symbol = normalize_persian_display(symbol).replace(" ", "").lower()
            defaults = {
                "گرم": "0.001", "کیلوگرم": "1", "کیلو": "1", "تن": "1000",
            }
            if normalized_name in defaults:
                return defaults[normalized_name]
            if normalized_symbol in ("g",):
                return "0.001"
            if normalized_symbol in ("kg",):
                return "1"
            if normalized_symbol in ("t", "ton"):
                return "1000"
            raise CatalogValidationError(
                "برای واحد وزن سفارشی، ضریب تبدیل به کیلوگرم را وارد کنید؛ مثلاً برای هر من چند کیلوگرم است."
            )
        try:
            factor = Decimal(raw)
        except (InvalidOperation, TypeError, ValueError):
            raise CatalogValidationError("ضریب تبدیل واحد وزن به کیلوگرم معتبر نیست.")
        if not factor.is_finite() or factor <= 0 or factor > Decimal("1000000000000"):
            raise CatalogValidationError("ضریب تبدیل به کیلوگرم باید عددی مثبت باشد.")
        return format(factor.normalize(), "f")

    def update_unit(self, item_id, payload, actor_user_id):
        data = dict(payload or {})
        current = self.get_unit(item_id)
        if not current:
            raise CatalogValidationError("واحد موردنظر پیدا نشد.")
        # System/base units may be personalized (name, symbol and precision).
        # Their dimension is protected once products refer to them, to avoid
        # changing the meaning of historical/future quantity conversions.
        name = normalize_persian_display(data.get("name", current["name"])).strip()
        symbol = normalize_persian_display(data.get("symbol", current["symbol"])).strip()
        dimension = str(data.get("dimension", current["dimension"]))
        decimals = int(_digits(data.get("decimal_places", current["decimal_places"])) or 0)
        weight_factor = self._normalize_weight_factor(
            dimension, data.get("weight_to_kg_factor", current.get("weight_to_kg_factor", "")), name, symbol
        )
        if not name or dimension not in UNIT_DIMENSIONS or not 0 <= decimals <= 6:
            raise CatalogValidationError("اطلاعات واحد اندازه‌گیری معتبر نیست.")
        now = _now()
        try:
            with self.database.transaction() as conn:
                if current["is_system"] and dimension != current["dimension"]:
                    linked = conn.execute(
                        "SELECT 1 FROM products WHERE base_unit_id=? LIMIT 1", (item_id,)
                    ).fetchone()
                    linked_option = conn.execute(
                        "SELECT 1 FROM product_units WHERE unit_id=? LIMIT 1", (item_id,)
                    ).fetchone()
                    if linked or linked_option:
                        raise CatalogValidationError(
                            "گروه واحد پایه‌ای که به کالا متصل شده قابل تغییر نیست؛ نام، نماد و رقم اعشار قابل ویرایش است."
                        )
                conn.execute("UPDATE units SET name=?,symbol=?,dimension=?,decimal_places=?,weight_to_kg_factor=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                             (name, symbol, dimension, decimals, weight_factor, now, actor_user_id, item_id))
                self._audit(conn, "unit", item_id, actor_user_id, "update", data, now)
        except sqlite3.IntegrityError:
            raise CatalogValidationError("واحد فعال دیگری با این نام وجود دارد.")
        return self.get_unit(item_id)

    def set_unit_active(self, item_id, active, actor_user_id):
        current = self.get_unit(item_id)
        if not current:
            raise CatalogValidationError("واحد موردنظر پیدا نشد.")
        if current["is_system"] and not active:
            raise CatalogValidationError("واحدهای پایه قابل غیرفعال‌سازی نیستند.")
        now = _now()
        with self.database.transaction() as conn:
            if not active:
                package_type_use = conn.execute(
                    "SELECT 1 FROM packaging_types WHERE count_unit_id=? AND is_active=1 LIMIT 1", (item_id,)
                ).fetchone()
                package_content_use = conn.execute(
                    "SELECT 1 FROM product_packages WHERE content_unit_id=? AND is_active=1 LIMIT 1", (item_id,)
                ).fetchone()
                if package_type_use or package_content_use:
                    raise CatalogValidationError("این واحد در یک بسته‌بندی فعال استفاده می‌شود؛ ابتدا بسته‌بندی‌های وابسته را غیرفعال یا اصلاح کنید.")
            conn.execute("UPDATE units SET is_active=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (1 if active else 0, now, actor_user_id, item_id))
            self._audit(conn, "unit", item_id, actor_user_id, "activate" if active else "deactivate", {}, now)

    # ---- گروه کالا ----
    def list_categories(self, active_only=True):
        sql = "SELECT c.*, p.name AS parent_name FROM product_categories c LEFT JOIN product_categories p ON p.id=c.parent_id"
        if active_only:
            sql += " WHERE c.is_active=1"
        sql += " ORDER BY c.category_number"
        return [dict(row) for row in self.database.connection.execute(sql).fetchall()]

    def create_category(self, payload, actor_user_id):
        data = dict(payload or {})
        name = normalize_persian_display(data.get("name", "")).strip()
        parent_id = data.get("parent_id") or None
        description = normalize_persian_display(data.get("description", "")).strip()
        if not name:
            raise CatalogValidationError("نام گروه کالا را وارد کنید.")
        if parent_id and not self.database.connection.execute("SELECT 1 FROM product_categories WHERE id=? AND is_active=1", (parent_id,)).fetchone():
            raise CatalogValidationError("گروه بالادستی معتبر نیست.")
        now, item_id = _now(), _new_id()
        try:
            with self.database.transaction() as conn:
                number = self._next_number(conn, "product_categories", "category_number")
                conn.execute("INSERT INTO product_categories(id,category_number,name,parent_id,description,created_at,updated_at,created_by_user_id,updated_by_user_id) VALUES(?,?,?,?,?,?,?,?,?)",
                             (item_id, number, name, parent_id, description, now, now, actor_user_id, actor_user_id))
                self._audit(conn, "category", item_id, actor_user_id, "create", data, now)
        except sqlite3.IntegrityError:
            raise CatalogValidationError("گروهی فعال با همین نام در این سطح وجود دارد.")
        return self.get_category(item_id)

    def get_category(self, item_id):
        row = self.database.connection.execute("SELECT * FROM product_categories WHERE id=?", (item_id,)).fetchone()
        return dict(row) if row else None

    def update_category(self, item_id, payload, actor_user_id):
        current = self.get_category(item_id)
        if not current:
            raise CatalogValidationError("گروه کالا پیدا نشد.")
        data = dict(payload or {})
        name = normalize_persian_display(data.get("name", current["name"])).strip()
        parent_id = data.get("parent_id", current["parent_id"]) or None
        description = normalize_persian_display(data.get("description", current["description"])).strip()
        if not name or parent_id == item_id:
            raise CatalogValidationError("نام گروه یا گروه بالادستی معتبر نیست.")
        if parent_id:
            parent = self.get_category(parent_id)
            if not parent or not parent["is_active"]:
                raise CatalogValidationError("گروه بالادستی معتبر نیست.")
            # Prevent cycles by checking all descendants.
            if self._is_descendant(parent_id, item_id):
                raise CatalogValidationError("انتقال گروه به زیرمجموعهٔ خودش مجاز نیست.")
        now = _now()
        try:
            with self.database.transaction() as conn:
                conn.execute("UPDATE product_categories SET name=?,parent_id=?,description=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                             (name, parent_id, description, now, actor_user_id, item_id))
                self._audit(conn, "category", item_id, actor_user_id, "update", data, now)
        except sqlite3.IntegrityError:
            raise CatalogValidationError("گروهی فعال با همین نام در این سطح وجود دارد.")
        return self.get_category(item_id)

    def _is_descendant(self, candidate_id, ancestor_id):
        seen, current = set(), candidate_id
        while current:
            if current == ancestor_id:
                return True
            if current in seen:
                return True
            seen.add(current)
            row = self.database.connection.execute("SELECT parent_id FROM product_categories WHERE id=?", (current,)).fetchone()
            current = row[0] if row else None
        return False

    def set_category_active(self, item_id, active, actor_user_id):
        current = self.get_category(item_id)
        if not current:
            raise CatalogValidationError("گروه کالا پیدا نشد.")
        now = _now()
        with self.database.transaction() as conn:
            if not active:
                child = conn.execute("SELECT 1 FROM product_categories WHERE parent_id=? AND is_active=1 LIMIT 1", (item_id,)).fetchone()
                if child:
                    raise CatalogValidationError("ابتدا زیرگروه‌های فعال را تعیین تکلیف کنید.")
                product = conn.execute("SELECT 1 FROM products WHERE category_id=? AND is_active=1 LIMIT 1", (item_id,)).fetchone()
                if product:
                    raise CatalogValidationError("تا زمانی که کالای فعالی در این گروه وجود دارد، غیرفعال‌سازی ممکن نیست.")
            conn.execute("UPDATE product_categories SET is_active=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (1 if active else 0, now, actor_user_id, item_id))
            self._audit(conn, "category", item_id, actor_user_id, "activate" if active else "deactivate", {}, now)

    # ---- کالاها و واحدهای هر کالا ----
    def list_products(self, active_only=True, search=""):
        sql = "SELECT p.*, c.name AS category_name, u.name AS base_unit_name FROM products p LEFT JOIN product_categories c ON c.id=p.category_id JOIN units u ON u.id=p.base_unit_id"
        clauses, params = [], []
        if active_only:
            clauses.append("p.is_active=1")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY p.product_number"
        rows = [dict(row) for row in self.database.connection.execute(sql, params).fetchall()]
        if str(search or "").strip():
            rows = [
                row for row in rows
                if search_matches(search, row.get("name"), row.get("product_code"),
                                  row.get("category_name"), row.get("base_unit_name"),
                                  row.get("description"), row.get("product_number"))
            ]
        return rows

    def get_product(self, item_id):
        row = self.database.connection.execute("SELECT * FROM products WHERE id=?", (item_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        result["units"] = [dict(item) for item in self.database.connection.execute(
            "SELECT pu.*,u.name AS unit_name,u.symbol AS unit_symbol FROM product_units pu JOIN units u ON u.id=pu.unit_id WHERE pu.product_id=? ORDER BY pu.id",
            (item_id,),
        ).fetchall()]
        for option in result["units"]:
            option.pop("package_has_variable_weight", None)
        result["packages"] = [dict(item) for item in self.database.connection.execute(
            """SELECT pp.*,pt.name AS packaging_type_name,pt.count_unit_id,pt.is_active AS type_is_active,
                      ctu.name AS count_unit_name,ctu.is_active AS count_unit_is_active,
                      cu.name AS content_unit_name,bu.name AS base_unit_name
               FROM product_packages pp
               JOIN packaging_types pt ON pt.id=pp.packaging_type_id
               JOIN units ctu ON ctu.id=pt.count_unit_id
               JOIN units cu ON cu.id=pp.content_unit_id
               JOIN units bu ON bu.id=pp.base_unit_id_snapshot
               WHERE pp.product_id=? ORDER BY pp.flow_type,pp.package_name COLLATE NOCASE,pp.id""",
            (item_id,),
        ).fetchall()]
        return result

    def list_packaging_types(self, active_only=True):
        sql = "SELECT pt.*,u.name AS count_unit_name FROM packaging_types pt JOIN units u ON u.id=pt.count_unit_id"
        if active_only:
            sql += " WHERE pt.is_active=1"
        sql += " ORDER BY pt.is_system DESC,pt.name"
        return [dict(row) for row in self.database.connection.execute(sql).fetchall()]

    def create_packaging_type(self, name, actor_user_id, count_unit_id=None):
        name = normalize_persian_display(str(name or "")).strip()
        if not name:
            raise CatalogValidationError("نام نوع بسته‌بندی را وارد کنید.")
        if len(name) > 60:
            raise CatalogValidationError("نام نوع بسته‌بندی نباید بیشتر از ۶۰ نویسه باشد.")
        units = self.list_units(active_only=True)
        selected = next((u for u in units if str(u.get("id")) == str(count_unit_id or "")), None)
        if not selected:
            selected = next((u for u in units if u.get("name") == "بسته"), None) or next((u for u in units if u.get("name") == "عدد"), None)
        if not selected:
            raise CatalogValidationError("واحد شمارش بسته‌بندی در اطلاعات پایه تعریف نشده است.")
        now, item_id = _now(), _new_id()
        existing = self.database.connection.execute(
            "SELECT * FROM packaging_types WHERE name=? COLLATE NOCASE", (name,)
        ).fetchone()
        if existing:
            if not existing["is_active"]:
                with self.database.transaction() as conn:
                    conn.execute("UPDATE packaging_types SET is_active=1,updated_at=?,updated_by_user_id=? WHERE id=?",
                                 (now, str(actor_user_id or ""), existing["id"]))
                    self._audit(conn, "packaging_type", str(existing["id"]), actor_user_id,
                                "activate", {"name": name, "reason": "reuse_existing_name"}, now)
            return next((item for item in self.list_packaging_types() if item["id"] == existing["id"]), dict(existing))
        try:
            with self.database.transaction() as conn:
                conn.execute("INSERT INTO packaging_types(id,name,count_unit_id,is_active,is_system,created_at,updated_at,created_by_user_id,updated_by_user_id) VALUES(?,?,?,1,0,?,?,?,?)",
                             (item_id, name, selected["id"], now, now, str(actor_user_id or ""), str(actor_user_id or "")))
                self._audit(conn, "packaging_type", item_id, actor_user_id, "create", {
                    "name": name, "count_unit_id": selected["id"],
                }, now)
        except sqlite3.IntegrityError:
            row = self.database.connection.execute("SELECT * FROM packaging_types WHERE name=? COLLATE NOCASE", (name,)).fetchone()
            if row and row["is_active"]:
                return next((item for item in self.list_packaging_types() if item["id"] == row["id"]), dict(row))
            raise CatalogValidationError("نوع بسته‌بندی با همین نام قبلاً تعریف شده است.")
        return next((item for item in self.list_packaging_types() if item["id"] == item_id), None)

    def set_packaging_type_active(self, type_id, active, actor_user_id):
        row = self.database.connection.execute("SELECT * FROM packaging_types WHERE id=?", (str(type_id),)).fetchone()
        if not row:
            raise CatalogValidationError("نوع بسته‌بندی پیدا نشد.")
        if row["is_system"] and not active:
            raise CatalogValidationError("انواع پیش‌فرض بسته‌بندی قابل غیرفعال‌سازی نیستند.")
        now = _now()
        with self.database.transaction() as conn:
            conn.execute("UPDATE packaging_types SET is_active=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (1 if active else 0, now, str(actor_user_id or ""), str(type_id)))
            self._audit(conn, "packaging_type", str(type_id), actor_user_id,
                        "activate" if active else "deactivate", {"name": row["name"]}, now)

    def get_product_packages(self, product_id, flow_type=None, active_only=True):
        clauses, params = ["pp.product_id=?"], [str(product_id)]
        if flow_type:
            if flow_type not in ("خرید", "فروش"):
                raise CatalogValidationError("نوع بسته‌بندی معتبر نیست.")
            clauses.append("pp.flow_type=?"); params.append(flow_type)
        if active_only:
            clauses.append("pp.is_active=1 AND pt.is_active=1 AND ctu.is_active=1 AND cu.is_active=1")
        sql = """SELECT pp.*,pt.name AS packaging_type_name,pt.count_unit_id,
                        ctu.name AS count_unit_name,ctu.is_active AS count_unit_is_active,
                        cu.name AS content_unit_name,cu.dimension AS content_unit_dimension,
                        bu.name AS base_unit_name,pt.is_active AS type_is_active
                 FROM product_packages pp JOIN packaging_types pt ON pt.id=pp.packaging_type_id
                 JOIN units ctu ON ctu.id=pt.count_unit_id
                 JOIN units cu ON cu.id=pp.content_unit_id
                 JOIN units bu ON bu.id=pp.base_unit_id_snapshot WHERE """ + " AND ".join(clauses) + " ORDER BY pp.flow_type,pp.package_name COLLATE NOCASE,pp.id"
        return [dict(row) for row in self.database.connection.execute(sql, params).fetchall()]

    def _package_base_quantity(self, base_unit_id, content_unit_id, content_quantity, unit_options):
        base = self.get_unit(base_unit_id)
        content = self.get_unit(content_unit_id)
        if not base or not content or not base.get("is_active") or not content.get("is_active"):
            raise CatalogValidationError("واحد محتویات بسته‌بندی فعال یا معتبر نیست.")
        try:
            quantity = Decimal(_digits(content_quantity))
        except (InvalidOperation, TypeError, ValueError):
            raise CatalogValidationError("مقدار داخل هر بسته‌بندی معتبر نیست.")
        if not quantity.is_finite() or quantity <= 0 or quantity > Decimal("1000000000000"):
            raise CatalogValidationError("مقدار داخل هر بسته باید عددی مثبت و در محدودهٔ مجاز باشد.")
        if str(base_unit_id) == str(content_unit_id):
            return quantity
        if base.get("dimension") == "وزن" and content.get("dimension") == "وزن":
            def kg_factor(unit):
                raw = unit.get("weight_to_kg_factor")
                if raw not in (None, ""):
                    try:
                        result = Decimal(_digits(raw))
                        return result if result > 0 else None
                    except Exception:
                        return None
                name = normalize_persian_display(unit.get("name", "")).replace(" ", "")
                return {"گرم": Decimal("0.001"), "کیلوگرم": Decimal("1"), "کیلو": Decimal("1"), "تن": Decimal("1000")}.get(name)
            bf, cf = kg_factor(base), kg_factor(content)
            if bf is None or cf is None or bf <= 0:
                raise CatalogValidationError("ضریب تبدیل واحد وزن بسته‌بندی به واحد پایه مشخص نیست.")
            return quantity * cf / bf
        option = next((item for item in unit_options or () if str(item.get("unit_id")) == str(content_unit_id)), None)
        if option and option.get("conversion_mode") == "ثابت" and option.get("factor_to_base") not in (None, ""):
            factor = Decimal(_digits(option.get("factor_to_base")))
            if factor > 0:
                return quantity * factor
        raise CatalogValidationError("واحد محتویات این بسته‌بندی به واحد پایهٔ کالا قابل تبدیل نیست؛ ابتدا واحد آن را در بخش واحدهای کالا تعریف کنید.")

    def _normalize_product_packages(self, product_id, base_unit_id, unit_options, raw_packages):
        normalized, seen = [], set()
        types = {str(item["id"]): item for item in self.list_packaging_types(active_only=True)}
        for raw in raw_packages or ():
            item = dict(raw or {})
            flow = str(item.get("flow_type") or "")
            if flow not in ("خرید", "فروش"):
                raise CatalogValidationError("نوع استفاده از بسته‌بندی باید خرید یا فروش باشد.")
            type_id = str(item.get("packaging_type_id") or "")
            package_type = types.get(type_id)
            if not package_type:
                raise CatalogValidationError("نوع بسته‌بندی فعال را انتخاب کنید.")
            content_unit_id = str(item.get("content_unit_id") or "")
            try:
                content_quantity = Decimal(_digits(item.get("content_quantity")))
            except (InvalidOperation, TypeError, ValueError):
                raise CatalogValidationError("مقدار محتویات هر بسته‌بندی معتبر نیست.")
            if not content_quantity.is_finite() or content_quantity <= 0 or content_quantity > Decimal("1000000000000"):
                raise CatalogValidationError("مقدار محتویات هر بسته باید عددی مثبت و در محدودهٔ مجاز باشد.")
            base_quantity = self._package_base_quantity(base_unit_id, content_unit_id, content_quantity, unit_options)
            content_unit = self.get_unit(content_unit_id)
            package_name = normalize_persian_display(item.get("package_name") or "").strip()
            if not package_name:
                qty_text = format(content_quantity.normalize(), "f")
                package_name = "{} {} {}".format(package_type["name"], to_persian_digits(qty_text), content_unit.get("name", ""))
            key = (flow, package_name.casefold())
            if key in seen:
                raise CatalogValidationError("نام بسته‌بندی در فهرست همان بخش تکراری است.")
            seen.add(key)
            normalized.append({
                "id": str(item.get("id") or _new_id()), "flow_type": flow,
                "packaging_type_id": type_id, "content_quantity": format(content_quantity.normalize(), "f"),
                "content_unit_id": content_unit_id, "content_base_quantity": format(base_quantity.normalize(), "f"),
                "base_unit_id_snapshot": str(base_unit_id), "package_name": package_name,
            })
        return normalized

    def _save_product_packages(self, conn, product_id, packages, actor_user_id, now):
        conn.execute("UPDATE product_packages SET is_active=0,updated_at=?,updated_by_user_id=? WHERE product_id=?",
                     (now, str(actor_user_id or ""), str(product_id)))
        for item in packages:
            existing = conn.execute("SELECT id FROM product_packages WHERE id=? AND product_id=?",
                                    (item["id"], str(product_id))).fetchone()
            if existing:
                conn.execute("""UPDATE product_packages SET flow_type=?,packaging_type_id=?,content_quantity=?,content_unit_id=?,
                                content_base_quantity=?,base_unit_id_snapshot=?,package_name=?,is_active=1,updated_at=?,updated_by_user_id=? WHERE id=?""",
                             (item["flow_type"], item["packaging_type_id"], item["content_quantity"], item["content_unit_id"],
                              item["content_base_quantity"], item["base_unit_id_snapshot"], item["package_name"], now, str(actor_user_id or ""), item["id"]))
            else:
                conn.execute("""INSERT INTO product_packages(id,product_id,flow_type,packaging_type_id,content_quantity,content_unit_id,
                                content_base_quantity,base_unit_id_snapshot,package_name,is_active,created_at,updated_at,created_by_user_id,updated_by_user_id)
                                VALUES(?,?,?,?,?,?,?,?,?,1,?,?,?,?)""",
                             (item["id"], str(product_id), item["flow_type"], item["packaging_type_id"], item["content_quantity"],
                              item["content_unit_id"], item["content_base_quantity"], item["base_unit_id_snapshot"], item["package_name"],
                              now, now, str(actor_user_id or ""), str(actor_user_id or "")))

    @staticmethod
    def _validate_unit_options(options, base_unit_id, base_dimension=None):
        seen = set()
        normalized = []
        base_found = False
        for item in options or ():
            unit_id = str(item.get("unit_id") or "")
            if not unit_id or unit_id in seen:
                raise CatalogValidationError("واحدهای کالا تکراری یا ناقص هستند.")
            seen.add(unit_id)
            mode = str(item.get("conversion_mode") or "ثابت")
            if mode not in CONVERSION_MODES:
                raise CatalogValidationError("روش تبدیل واحد معتبر نیست.")
            factor = item.get("factor_to_base")
            if mode == "ثابت":
                try:
                    value = Decimal(_digits(factor))
                except (InvalidOperation, TypeError):
                    raise CatalogValidationError("ضریب تبدیل ثابت را به‌درستی وارد کنید.")
                if value <= 0 or value > Decimal("1000000000"):
                    raise CatalogValidationError("ضریب تبدیل باید بزرگ‌تر از صفر باشد.")
                factor_text = format(value.normalize(), "f")
            else:
                factor_text = None
            # Package quantity and measured weight are now independent fields
            # on every purchase/sales document. The legacy checkbox no longer
            # controls whether a line can capture its actual weight.
            if unit_id == base_unit_id:
                base_found = True
                mode, factor_text = "ثابت", "1"
            normalized.append({
                "unit_id": unit_id, "conversion_mode": mode,
                "factor_to_base": factor_text,
                "is_purchase_unit": 1 if item.get("is_purchase_unit") else 0,
                "is_sales_unit": 1 if item.get("is_sales_unit") else 0,
            })
        if not base_found:
            normalized.insert(0, {"unit_id": base_unit_id, "conversion_mode": "ثابت", "factor_to_base": "1", "is_purchase_unit": 1, "is_sales_unit": 1})
        return normalized

    def create_product(self, payload, actor_user_id, reserved_code=None):
        data = dict(payload or {})
        name = normalize_persian_display(data.get("name", "")).strip()
        # Operators do not supply product codes. Legacy/import payload values
        # are deliberately ignored; every newly created product gets a code.
        category_id = data.get("category_id") or None
        base_unit_id = str(data.get("base_unit_id") or "")
        description = normalize_persian_display(data.get("description", "")).strip()
        if not name:
            raise CatalogValidationError("نام کالا را وارد کنید.")
        unit = self.database.connection.execute("SELECT 1 FROM units WHERE id=? AND is_active=1", (base_unit_id,)).fetchone()
        if not unit:
            raise CatalogValidationError("واحد پایهٔ فعال کالا را انتخاب کنید.")
        if category_id and not self.database.connection.execute("SELECT 1 FROM product_categories WHERE id=? AND is_active=1", (category_id,)).fetchone():
            raise CatalogValidationError("گروه کالا معتبر نیست.")
        base_unit_row = self.database.connection.execute("SELECT dimension FROM units WHERE id=?", (base_unit_id,)).fetchone()
        base_dimension = base_unit_row["dimension"] if base_unit_row else None
        options = self._validate_unit_options(data.get("units") or [], base_unit_id, base_dimension)
        packages = self._normalize_product_packages("", base_unit_id, options, data.get("packages") or [])
        now, item_id = _now(), _new_id()
        try:
            with self.database.transaction() as conn:
                number = self._next_number(conn, "products", "product_number")
                code = str(reserved_code or "").strip()
                if code and not code.startswith("KAL-"):
                    raise CatalogValidationError("کد رزروشده کالا معتبر نیست.")
                if not code:
                    code = self.numbering.allocate_in_transaction(conn, "product")
                # Skip any code already present from a legacy/manual installation.
                while conn.execute("SELECT 1 FROM products WHERE product_code=?", (code,)).fetchone():
                    code = self.numbering.allocate_in_transaction(conn, "product")
                conn.execute("INSERT INTO products(id,product_number,product_code,name,category_id,base_unit_id,description,created_at,updated_at,created_by_user_id,updated_by_user_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                             (item_id, number, code, name, category_id, base_unit_id, description, now, now, actor_user_id, actor_user_id))
                for option in options:
                    conn.execute("INSERT INTO product_units(id,product_id,unit_id,conversion_mode,factor_to_base,is_purchase_unit,is_sales_unit) VALUES(?,?,?,?,?,?,?)",
                                 (_new_id(), item_id, option["unit_id"], option["conversion_mode"], option["factor_to_base"], option["is_purchase_unit"], option["is_sales_unit"]))
                self._save_product_packages(conn, item_id, packages, actor_user_id, now)
                self._audit(conn, "product", item_id, actor_user_id, "create", {"name": name, "product_code": code, "unit_count": len(options), "package_count": len(packages)}, now)
        except sqlite3.IntegrityError:
            raise CatalogValidationError("نام یا کد کالا تکراری است؛ اطلاعات را بررسی کنید.")
        return self.get_product(item_id)

    def update_product(self, item_id, payload, actor_user_id):
        current = self.get_product(item_id)
        if not current:
            raise CatalogValidationError("کالا پیدا نشد.")
        data = dict(payload or {})
        name = normalize_persian_display(data.get("name", current["name"])).strip()
        code = current["product_code"]
        category_id = data.get("category_id", current["category_id"]) or None
        base_unit_id = str(data.get("base_unit_id", current["base_unit_id"]))
        description = normalize_persian_display(data.get("description", current["description"])).strip()
        if not name or not self.database.connection.execute("SELECT 1 FROM units WHERE id=? AND is_active=1", (base_unit_id,)).fetchone():
            raise CatalogValidationError("نام کالا یا واحد پایه معتبر نیست.")
        base_unit_row = self.database.connection.execute("SELECT dimension FROM units WHERE id=?", (base_unit_id,)).fetchone()
        base_dimension = base_unit_row["dimension"] if base_unit_row else None
        options = self._validate_unit_options(data.get("units", current["units"]), base_unit_id, base_dimension)
        packages = self._normalize_product_packages(item_id, base_unit_id, options, data.get("packages", current.get("packages", [])))
        now = _now()
        try:
            with self.database.transaction() as conn:
                conn.execute("UPDATE products SET product_code=?,name=?,category_id=?,base_unit_id=?,description=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                             (code, name, category_id, base_unit_id, description, now, actor_user_id, item_id))
                conn.execute("UPDATE product_units SET is_active=0 WHERE product_id=?", (item_id,))
                for option in options:
                    existing = conn.execute("SELECT id FROM product_units WHERE product_id=? AND unit_id=?", (item_id, option["unit_id"])).fetchone()
                    if existing:
                        conn.execute("UPDATE product_units SET conversion_mode=?,factor_to_base=?,is_purchase_unit=?,is_sales_unit=?,is_active=1 WHERE id=?",
                                     (option["conversion_mode"], option["factor_to_base"], option["is_purchase_unit"], option["is_sales_unit"], existing[0]))
                    else:
                        conn.execute("INSERT INTO product_units(id,product_id,unit_id,conversion_mode,factor_to_base,is_purchase_unit,is_sales_unit) VALUES(?,?,?,?,?,?,?)",
                                     (_new_id(), item_id, option["unit_id"], option["conversion_mode"], option["factor_to_base"], option["is_purchase_unit"], option["is_sales_unit"]))
                self._save_product_packages(conn, item_id, packages, actor_user_id, now)
                self._audit(conn, "product", item_id, actor_user_id, "update", {"name": name, "unit_count": len(options), "package_count": len(packages)}, now)
        except sqlite3.IntegrityError:
            raise CatalogValidationError("نام یا کد کالا تکراری است؛ اطلاعات را بررسی کنید.")
        return self.get_product(item_id)

    def set_product_active(self, item_id, active, actor_user_id):
        if not self.get_product(item_id):
            raise CatalogValidationError("کالا پیدا نشد.")
        now = _now()
        with self.database.transaction() as conn:
            conn.execute("UPDATE products SET is_active=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (1 if active else 0, now, actor_user_id, item_id))
            self._audit(conn, "product", item_id, actor_user_id, "activate" if active else "deactivate", {}, now)

    # ---- انبارها ----
    def ensure_system_waste_warehouse(self, actor_user_id="system"):
        """Create or return the dedicated non-editable waste warehouse.

        Repair the system_role column/index if a prior startup advanced user_version
        but left the column absent. This is an idempotent catalog-schema repair;
        it does not touch inventory or financial ledgers.
        """
        with self.database.transaction() as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(warehouses)").fetchall()}
            if "system_role" not in columns:
                conn.execute("ALTER TABLE warehouses ADD COLUMN system_role TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_warehouses_system_role ON warehouses(system_role) WHERE system_role<>''")
            now_repair = _now()
            conn.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(5,?,?)",
                         (now_repair, "ترمیم ستون و شاخص انبار سیستمی ضایعات"))
            row = conn.execute("SELECT * FROM warehouses WHERE system_role='waste' LIMIT 1").fetchone()
            if row:
                if not int(row["is_active"] or 0):
                    conn.execute("UPDATE warehouses SET is_active=1,updated_at=?,updated_by_user_id=? WHERE id=?",
                                 (_now(), str(actor_user_id or "system"), str(row["id"])))
                    row = conn.execute("SELECT * FROM warehouses WHERE id=?", (str(row["id"]),)).fetchone()
                return dict(row)
            conflicting = conn.execute("SELECT id FROM warehouses WHERE name='انبار ضایعات' AND is_active=1 LIMIT 1").fetchone()
            if conflicting:
                raise CatalogValidationError("انبار فعالی با نام «انبار ضایعات» وجود دارد ولی انبار سیستمی نیست؛ ابتدا نام انبار معمولی را تغییر دهید.")
            now, item_id = _now(), _new_id()
            code = self.numbering.allocate_in_transaction(conn, "warehouse")
            while conn.execute("SELECT 1 FROM warehouses WHERE code=?", (code,)).fetchone():
                code = self.numbering.allocate_in_transaction(conn, "warehouse")
            number = self._next_number(conn, "warehouses", "warehouse_number")
            conn.execute("""INSERT INTO warehouses(
                id,warehouse_number,code,name,address,description,is_active,created_at,updated_at,
                created_by_user_id,updated_by_user_id,system_role
            ) VALUES(?,?,?,?,?,?,1,?,?,?,?, 'waste')""",
                (item_id, number, code, "انبار ضایعات", "", "انبار سیستمی؛ فقط برای اقلام غیرقابل فروش",
                 now, now, str(actor_user_id or "system"), str(actor_user_id or "system")))
            self._audit(conn, "warehouse", item_id, actor_user_id, "create_system_waste_warehouse", {"system_role": "waste"}, now)
            return dict(conn.execute("SELECT * FROM warehouses WHERE id=?", (item_id,)).fetchone())
    def list_warehouses(self, active_only=True):
        sql = "SELECT * FROM warehouses" + (" WHERE is_active=1" if active_only else "") + " ORDER BY warehouse_number"
        return [dict(row) for row in self.database.connection.execute(sql).fetchall()]

    def get_warehouse(self, item_id):
        row = self.database.connection.execute("SELECT * FROM warehouses WHERE id=?", (item_id,)).fetchone()
        return dict(row) if row else None

    def create_warehouse(self, payload, actor_user_id, reserved_code=None):
        data = dict(payload or {})
        name = normalize_persian_display(data.get("name", "")).strip()
        # Warehouse codes are system-generated; ignore any legacy/manual payload.
        code = ""
        address = normalize_persian_display(data.get("address", "")).strip()
        description = normalize_persian_display(data.get("description", "")).strip()
        if not name:
            raise CatalogValidationError("نام انبار را وارد کنید.")
        now, item_id = _now(), _new_id()
        try:
            with self.database.transaction() as conn:
                number = self._next_number(conn, "warehouses", "warehouse_number")
                code = str(reserved_code or "").strip()
                if code and not code.startswith("ANB-"):
                    raise CatalogValidationError("کد رزروشده انبار معتبر نیست.")
                if not code:
                    code = self.numbering.allocate_in_transaction(conn, "warehouse")
                while conn.execute("SELECT 1 FROM warehouses WHERE code=?", (code,)).fetchone():
                    code = self.numbering.allocate_in_transaction(conn, "warehouse")
                conn.execute("INSERT INTO warehouses(id,warehouse_number,code,name,address,description,created_at,updated_at,created_by_user_id,updated_by_user_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (item_id, number, code, name, address, description, now, now, actor_user_id, actor_user_id))
                audit_data = dict(data)
                audit_data["code"] = code
                self._audit(conn, "warehouse", item_id, actor_user_id, "create", audit_data, now)
        except sqlite3.IntegrityError:
            raise CatalogValidationError("نام یا کد انبار تکراری است.")
        return self.get_warehouse(item_id)

    def update_warehouse(self, item_id, payload, actor_user_id):
        current = self.get_warehouse(item_id)
        if not current:
            raise CatalogValidationError("انبار پیدا نشد.")
        data = dict(payload or {})
        name = normalize_persian_display(data.get("name", current["name"])).strip()
        # Existing generated or legacy codes are immutable after creation.
        code = current["code"]
        address = normalize_persian_display(data.get("address", current["address"])).strip()
        description = normalize_persian_display(data.get("description", current["description"])).strip()
        if not name:
            raise CatalogValidationError("نام انبار را وارد کنید.")
        now = _now()
        try:
            with self.database.transaction() as conn:
                conn.execute("UPDATE warehouses SET code=?,name=?,address=?,description=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                             (code, name, address, description, now, actor_user_id, item_id))
                self._audit(conn, "warehouse", item_id, actor_user_id, "update", data, now)
        except sqlite3.IntegrityError:
            raise CatalogValidationError("نام یا کد انبار تکراری است.")
        return self.get_warehouse(item_id)

    def set_warehouse_active(self, item_id, active, actor_user_id):
        current = self.get_warehouse(item_id)
        if not current:
            raise CatalogValidationError("انبار پیدا نشد.")
        now = _now()
        with self.database.transaction() as conn:
            conn.execute("UPDATE warehouses SET is_active=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (1 if active else 0, now, actor_user_id, item_id))
            self._audit(conn, "warehouse", item_id, actor_user_id, "activate" if active else "deactivate", {}, now)

    def audit_for(self, entity_type, entity_id):
        return [dict(row) for row in self.database.connection.execute(
            "SELECT * FROM catalog_audit WHERE entity_type=? AND entity_id=? ORDER BY occurred_at DESC,id DESC",
            (entity_type, entity_id),
        ).fetchall()]
