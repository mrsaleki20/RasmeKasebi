"""Safe, preview-first XLSX import for master data (Python 3.8+)."""
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from .persian_text import normalize_persian_display, to_standard_digits, fold_search_text
from .parties import PARTY_ROLES


_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_Q = lambda name: "{{{}}}{}".format(_NS_MAIN, name)

PARTY_TEMPLATE_NAME = "قالب_اشخاص_و_طرف_حساب_ها.xlsx"
PRODUCT_TEMPLATE_NAME = "قالب_کالاها.xlsx"
MAX_IMPORT_FILE_BYTES = 25 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 120 * 1024 * 1024
MAX_IMPORT_ROWS = 10000

PARTY_COLUMNS = (
    "نوع شخص", "نام شخص / شرکت", "نقش‌ها", "کد ملی / شناسه ملی", "کد اقتصادی",
    "شماره ثبت", "تلفن اصلی", "تلفن دوم", "تلفن همراه", "رایانامه",
    "استان", "شهر", "کد پستی", "نشانی", "توضیحات",
)
PRODUCT_COLUMNS = ("نام کالا", "گروه کالا", "واحد پایه", "توضیحات")

def _role_key(value):
    """Canonicalize role labels, including Persian/Arabic spelling variants.

    The import file is user-authored, so common variants such as
    «تأمین‌کننده»، «تأمین کننده» and «تامین کننده» must resolve to the same
    internal role code without changing how the role is displayed in the app.
    """
    return "".join(fold_search_text(str(value or "")).split())


ROLE_TITLE_TO_CODE = {_role_key(title): code for code, title in PARTY_ROLES.items()}


class XlsxImportError(ValueError):
    """Invalid or unsupported workbook input."""


def _normal_text(value):
    return normalize_persian_display(str(value or "")).strip()


def _normal_header(value):
    text = _normal_text(value)
    text = re.sub(r"\s*\(الزامی\)\s*$", "", text)
    text = text.rstrip(" *:：")
    return text.strip()


def _column_index(cell_reference):
    letters = "".join(ch for ch in str(cell_reference or "") if ch.isalpha()).upper()
    number = 0
    for char in letters:
        number = number * 26 + (ord(char) - 64)
    return max(0, number - 1)


def _shared_strings(archive):
    try:
        raw = archive.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    root = ET.fromstring(raw)
    result = []
    for item in root.findall(_Q("si")):
        result.append("".join((node.text or "") for node in item.findall(".//" + _Q("t"))))
    return result


def _sheet_path(archive, sheet_name):
    try:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    except (KeyError, ET.ParseError) as exc:
        raise XlsxImportError("ساختار فایل اکسل معتبر نیست.") from exc
    relation_targets = {}
    for item in rels.findall("{{{}}}Relationship".format(_NS_PKG_REL)):
        relation_targets[item.attrib.get("Id")] = item.attrib.get("Target", "")
    for sheet in workbook.findall(".//" + _Q("sheet")):
        if sheet.attrib.get("name") != sheet_name:
            continue
        relation_id = sheet.attrib.get("{{{}}}id".format(_NS_REL))
        target = relation_targets.get(relation_id)
        if not target:
            break
        if target.startswith("/"):
            return target.lstrip("/")
        return posixpath.normpath(posixpath.join("xl", target))
    raise XlsxImportError("برگهٔ «{}» در فایل پیدا نشد. از قالب نمونهٔ رسم کاسبی استفاده کنید.".format(sheet_name))


def _cell_value(cell, shared_strings):
    cell_type = cell.attrib.get("t", "")
    if cell_type == "inlineStr":
        return "".join((node.text or "") for node in cell.findall(".//" + _Q("t")))
    value = cell.find(_Q("v"))
    if value is None or value.text is None:
        return ""
    raw = value.text
    if cell_type == "s":
        try:
            return shared_strings[int(raw)]
        except (IndexError, ValueError):
            return ""
    return raw


def read_xlsx_rows(path, sheet_name="ورود اطلاعات", expected_columns=()):
    """Read one data sheet without external spreadsheet packages or formula evaluation."""
    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        raise XlsxImportError("فقط فایل اکسل با پسوند .xlsx پذیرفته می‌شود.")
    if not path.is_file():
        raise XlsxImportError("فایل انتخاب‌شده پیدا نشد.")
    if path.stat().st_size > MAX_IMPORT_FILE_BYTES:
        raise XlsxImportError("حجم فایل بیش از حد مجاز است. حداکثر حجم فایل ۲۵ مگابایت است.")
    try:
        with zipfile.ZipFile(str(path), "r") as archive:
            if sum(item.file_size for item in archive.infolist()) > MAX_UNCOMPRESSED_BYTES:
                raise XlsxImportError("حجم محتوای بازشدهٔ فایل بیش از حد مجاز است.")
            bad = archive.testzip()
            if bad:
                raise XlsxImportError("ساختار فایل اکسل آسیب‌دیده است.")
            strings = _shared_strings(archive)
            sheet_xml = archive.read(_sheet_path(archive, sheet_name))
    except XlsxImportError:
        raise
    except (OSError, zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
        raise XlsxImportError("فایل اکسل قابل خواندن نیست یا ساختار آن معتبر نیست.") from exc

    try:
        root = ET.fromstring(sheet_xml)
    except ET.ParseError as exc:
        raise XlsxImportError("محتوای برگهٔ اکسل معتبر نیست.") from exc

    rows = []
    for row_node in root.findall(".//" + _Q("row")):
        row_number = int(row_node.attrib.get("r", "0") or 0)
        cells = {}
        for cell in row_node.findall(_Q("c")):
            cells[_column_index(cell.attrib.get("r"))] = _cell_value(cell, strings)
        if cells:
            max_col = max(cells)
            rows.append((row_number, [cells.get(index, "") for index in range(max_col + 1)]))

    expected = {_normal_header(x) for x in expected_columns}
    header_idx = None
    headers = []
    for index, (_row_no, values) in enumerate(rows):
        candidate = [_normal_header(x) for x in values]
        found = expected.intersection(set(candidate))
        if len(found) >= min(2, len(expected)) and ("نام شخص / شرکت" in found or "نام کالا" in found):
            header_idx = index
            headers = candidate
            break
    if header_idx is None:
        raise XlsxImportError("ردیف عنوان ستون‌ها شناسایی نشد. فایل را با قالب نمونهٔ رسم کاسبی تکمیل کنید.")

    header_map = {}
    for index, header in enumerate(headers):
        if header:
            header_map.setdefault(header, index)
    missing = [name for name in expected_columns if _normal_header(name) not in header_map]
    if missing:
        raise XlsxImportError("ستون‌های زیر در فایل وجود ندارند: {}".format("، ".join(missing)))

    result = []
    for row_number, values in rows[header_idx + 1:]:
        mapped = {name: (values[header_map[_normal_header(name)]] if header_map[_normal_header(name)] < len(values) else "")
                  for name in expected_columns}
        if not any(_normal_text(value) for value in mapped.values()):
            continue
        mapped["_row_number"] = row_number
        result.append(mapped)
        if len(result) > MAX_IMPORT_ROWS:
            raise XlsxImportError("تعداد ردیف‌های فایل بیش از حد مجاز است. حداکثر ۱۰٬۰۰۰ ردیف قابل بررسی است.")
    if not result:
        raise XlsxImportError("در برگهٔ «ورود اطلاعات» هیچ ردیف اطلاعاتی پیدا نشد.")
    return result


class BulkMasterDataImporter(object):
    """Validates complete import batches, then creates only valid non-duplicate records."""

    def __init__(self, party_service, catalog_service, actor_user_id):
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.actor_user_id = str(actor_user_id or "")

    @staticmethod
    def _roles(raw):
        values = [part.strip() for part in re.split(r"[؛;،,|]+", _normal_text(raw)) if part.strip()]
        codes = []
        for title in values:
            normalized_role = _role_key(title)
            if normalized_role in ROLE_TITLE_TO_CODE:
                codes.append(ROLE_TITLE_TO_CODE[normalized_role])
            elif title.strip() in PARTY_ROLES:
                # Keep the stable internal codes accepted for backwards compatibility.
                codes.append(title.strip())
            else:
                raise ValueError("نقش «{}» شناخته‌شده نیست. نقش‌های مجاز: مشتری، تأمین‌کننده (یا تامین کننده)، صاحب بار.".format(title))
        codes = sorted(set(codes))
        if not codes:
            raise ValueError("حداقل یک نقش وارد کنید: مشتری، تأمین‌کننده یا صاحب بار.")
        return codes

    def preview_parties(self, path):
        rows = read_xlsx_rows(path, expected_columns=PARTY_COLUMNS)
        # Use the public service API, not its internal database connection.
        # A non-filter status returns both active and inactive records so an old
        # party is not silently imported again after being deactivated.
        existing = self.party_service.list_parties(status="همه")
        identities = {to_standard_digits(str(row.get("national_or_company_id") or "")).strip()
                      for row in existing if str(row.get("national_or_company_id") or "").strip()}
        existing_name_keys = {fold_search_text(row.get("display_name"))
                              for row in existing if fold_search_text(row.get("display_name"))}
        weak_keys = {
            (_normal_text(row.get("party_type")), _normal_text(row.get("display_name")),
             to_standard_digits(str(row.get("mobile") or row.get("phone_primary") or "")))
            for row in existing if not str(row.get("national_or_company_id") or "").strip()
            and (row.get("mobile") or row.get("phone_primary"))
        }
        seen_names = set()
        seen_file = set()
        preview = []
        for raw in rows:
            row_number = raw.pop("_row_number")
            try:
                # Name duplicate checks run before validating other cells: a repeated
                # name must be recognized even if unrelated cells in that row are blank.
                raw_name = _normal_text(raw.get("نام شخص / شرکت"))
                name_key = fold_search_text(raw_name)
                if name_key and name_key in existing_name_keys:
                    raise _DuplicateRow("شخصی با همین نام قبلاً در نرم‌افزار ثبت شده است؛ دوباره وارد نمی‌شود.")
                if name_key and name_key in seen_names:
                    raise _DuplicateRow("این نام در ردیف دیگری از همین فایل اکسل تکرار شده است.")
                roles = self._roles(raw["نقش‌ها"])
                payload = {
                    "party_type": _normal_text(raw["نوع شخص"]),
                    "display_name": _normal_text(raw["نام شخص / شرکت"]),
                    "roles": roles,
                    "national_or_company_id": to_standard_digits(_normal_text(raw["کد ملی / شناسه ملی"])),
                    "economic_code": to_standard_digits(_normal_text(raw["کد اقتصادی"])),
                    "registration_number": to_standard_digits(_normal_text(raw["شماره ثبت"])),
                    "phone_primary": to_standard_digits(_normal_text(raw["تلفن اصلی"])),
                    "phone_secondary": to_standard_digits(_normal_text(raw["تلفن دوم"])),
                    "mobile": to_standard_digits(_normal_text(raw["تلفن همراه"])),
                    "email": _normal_text(raw["رایانامه"]),
                    "province": _normal_text(raw["استان"]), "city": _normal_text(raw["شهر"]),
                    "postal_code": to_standard_digits(_normal_text(raw["کد پستی"])),
                    "address": _normal_text(raw["نشانی"]), "notes": _normal_text(raw["توضیحات"]),
                }
                validated = self.party_service.validate(payload)
                name_key = fold_search_text(validated["display_name"])
                identity = validated["national_or_company_id"]
                if identity:
                    key = ("identity", identity)
                    if identity in identities:
                        raise _DuplicateRow("این کد ملی/شناسه ملی قبلاً ثبت شده است.")
                else:
                    contact = validated["mobile"] or validated["phone_primary"]
                    key = ("contact", validated["party_type"], name_key, contact) if contact else None
                    if key and (validated["party_type"], validated["display_name"], contact) in weak_keys:
                        raise _DuplicateRow("شخصی با همین نام و شماره تماس قبلاً ثبت شده است.")
                if key and key in seen_file:
                    raise _DuplicateRow("این شخص در ردیف دیگری از همین فایل تکرار شده است.")
                if key:
                    seen_file.add(key)
                seen_names.add(name_key)
                preview.append({"row": row_number, "label": validated["display_name"], "status": "آماده ورود",
                                "message": "معتبر؛ نقش‌ها: {}".format("، ".join(PARTY_ROLES[x] for x in validated["roles"])),
                                "party_type": validated["party_type"],
                                "roles": "، ".join(PARTY_ROLES[x] for x in validated["roles"]),
                                "identity": normalize_persian_display(validated["national_or_company_id"]),
                                "mobile": normalize_persian_display(validated["mobile"]),
                                "payload": validated})
            except _DuplicateRow as exc:
                preview.append({"row": row_number, "label": _normal_text(raw.get("نام شخص / شرکت")),
                                "status": "تکراری", "message": str(exc),
                                "party_type": _normal_text(raw.get("نوع شخص")),
                                "roles": _normal_text(raw.get("نقش‌ها")),
                                "identity": normalize_persian_display(to_standard_digits(raw.get("کد ملی / شناسه ملی", ""))),
                                "mobile": normalize_persian_display(to_standard_digits(raw.get("تلفن همراه", ""))),
                                "payload": None})
            except Exception as exc:
                preview.append({"row": row_number, "label": _normal_text(raw.get("نام شخص / شرکت")),
                                "status": "خطا", "message": str(exc),
                                "party_type": _normal_text(raw.get("نوع شخص")),
                                "roles": _normal_text(raw.get("نقش‌ها")),
                                "identity": normalize_persian_display(to_standard_digits(raw.get("کد ملی / شناسه ملی", ""))),
                                "mobile": normalize_persian_display(to_standard_digits(raw.get("تلفن همراه", ""))),
                                "payload": None})
        return preview

    def preview_products(self, path):
        rows = read_xlsx_rows(path, expected_columns=PRODUCT_COLUMNS)
        products = self.catalog_service.list_products(active_only=False)
        existing_names = {fold_search_text(row.get("name")) for row in products if fold_search_text(row.get("name"))}
        categories = {fold_search_text(row.get("name")): row["id"]
                      for row in self.catalog_service.list_categories(active_only=True) if fold_search_text(row.get("name"))}
        units = {}
        for unit in self.catalog_service.list_units(active_only=True):
            units[fold_search_text(unit.get("name"))] = unit["id"]
            if unit.get("symbol"):
                units[fold_search_text(unit.get("symbol"))] = unit["id"]
        seen_names = set()
        preview = []
        for raw in rows:
            row_number = raw.pop("_row_number")
            name = _normal_text(raw["نام کالا"])
            category_name = _normal_text(raw["گروه کالا"])
            unit_name = _normal_text(raw["واحد پایه"])
            description = _normal_text(raw["توضیحات"])
            key = fold_search_text(name)
            try:
                if not name:
                    raise ValueError("نام کالا الزامی است.")
                if key in existing_names:
                    raise _DuplicateRow("کالایی با همین نام در نرم‌افزار وجود دارد.")
                if key in seen_names:
                    raise _DuplicateRow("این نام کالا در ردیف دیگری از همین فایل تکرار شده است.")
                unit_id = units.get(fold_search_text(unit_name))
                if not unit_id:
                    raise ValueError("واحد پایه «{}» در فهرست واحدهای فعال پیدا نشد.".format(unit_name or "(خالی)"))
                category_id = None
                if category_name:
                    category_id = categories.get(fold_search_text(category_name))
                    if not category_id:
                        raise ValueError("گروه کالا «{}» در فهرست گروه‌های فعال پیدا نشد.".format(category_name))
                payload = {"name": name, "base_unit_id": unit_id, "category_id": category_id,
                           "description": description, "units": []}
                seen_names.add(key)
                preview.append({"row": row_number, "label": name, "category": category_name,
                                "unit": unit_name, "description": description, "status": "آماده ورود",
                                "message": "معتبر؛ واحد پایه: {}".format(unit_name), "payload": payload})
            except _DuplicateRow as exc:
                preview.append({"row": row_number, "label": name, "category": category_name,
                                "unit": unit_name, "description": description,
                                "status": "تکراری", "message": str(exc), "payload": None})
            except Exception as exc:
                preview.append({"row": row_number, "label": name, "category": category_name,
                                "unit": unit_name, "description": description,
                                "status": "خطا", "message": str(exc), "payload": None})
        return preview

    def import_valid(self, kind, preview):
        created, errors, skipped, duplicates = 0, [], 0, []
        if kind == "parties":
            current_names = {fold_search_text(row.get("display_name"))
                             for row in self.party_service.list_parties(status="همه")
                             if fold_search_text(row.get("display_name"))}
        elif kind == "products":
            current_names = {fold_search_text(row.get("name"))
                             for row in self.catalog_service.list_products(active_only=False)
                             if fold_search_text(row.get("name"))}
        else:
            raise ValueError("نوع اطلاعات برای ورود گروهی معتبر نیست.")

        for item in preview:
            if item.get("status") != "آماده ورود" or not item.get("payload"):
                skipped += 1
                continue
            try:
                name_field = "display_name" if kind == "parties" else "name"
                name_key = fold_search_text(item["payload"].get(name_field))
                if name_key and name_key in current_names:
                    skipped += 1
                    duplicates.append("ردیف {} — {}: نام هنگام ثبت دوباره بررسی شد و در نرم‌افزار موجود بود؛ وارد نشد.".format(
                        item.get("row"), item.get("label")))
                    continue
                if kind == "parties":
                    self.party_service.create_party(self.actor_user_id, item["payload"])
                else:
                    self.catalog_service.create_product(item["payload"], self.actor_user_id)
                created += 1
                if name_key:
                    current_names.add(name_key)
            except Exception as exc:
                errors.append("ردیف {} — {}: {}".format(item.get("row"), item.get("label"), exc))
        return {"created": created, "skipped": skipped, "errors": errors, "duplicates": duplicates}


class _DuplicateRow(Exception):
    pass
