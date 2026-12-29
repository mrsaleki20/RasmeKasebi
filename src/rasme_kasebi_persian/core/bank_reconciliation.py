"""Read-only bank statement import and matching helpers.

CSV/XLSX/XLS use the bundled readers. PDF text extraction is optional and
uses PyMuPDF or pypdf when installed; scanned/image-only PDFs need conversion
to a text-based statement before import.
"""
from __future__ import absolute_import

import csv
import datetime
import os
import re
import json
import tempfile
import zipfile
import struct
import xml.etree.ElementTree as ET

from rasme_shared_core.persian_text import (
    to_standard_digits, normalize_persian_display, to_persian_digits, rtl_money_text,
)
from rasme_kasebi_persian.core.jalali import jalali_to_gregorian


def _text(value):
    return str(value if value is not None else "").replace("\u200c", " ").strip().casefold()


def _currency_code_from_text(value):
    """Detect an explicit Rial/Toman marker in a bank header or cell."""
    raw = _text(value)
    if any(token in raw for token in ("ریال", "rial", "riyal", "rials")):
        return "IRR"
    if any(token in raw for token in ("تومان", "toman")):
        return "IRT"
    if re.search(r"(?<![a-z])irr(?![a-z])", raw):
        return "IRR"
    if re.search(r"(?<![a-z])irt(?![a-z])", raw):
        return "IRT"
    return ""


def _number(value):
    """Parse integer bank amounts across common Persian/Arabic/Excel formats.

    Thousands separators are accepted in Persian and western forms. Decimal
    fractions are accepted only when they are zero; the importer never rounds
    a fractional currency unit into a different financial amount.
    """
    if value is None:
        return 0
    raw = to_standard_digits(str(value)).strip()
    raw = raw.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    raw = raw.replace("\u00a0", "").replace("\u202f", "").replace("\u2009", "")
    raw = re.sub(r"(?:ریال|تومان|rial|riyal|rials|toman|irr|irt)", "", raw, flags=re.IGNORECASE)
    raw = raw.replace(" ", "").replace("_", "")
    if not raw or raw in ("-", "—", "–"):
        return 0
    negative = raw.startswith("-") or (raw.startswith("(") and raw.endswith(")"))
    raw = raw.strip("()")
    raw = raw.lstrip("+-")
    if not raw:
        return 0
    # Some CSV exports serialize large Excel numeric cells in scientific form.
    if re.match(r"^\d+(?:\.\d+)?[eE][+-]?\d+$", raw):
        try:
            from decimal import Decimal, InvalidOperation
            numeric = Decimal(raw)
            if not numeric.is_finite() or numeric != numeric.to_integral_value():
                raise ValueError("مبلغ علمی فایل بانک عدد صحیح نیست: {}".format(value))
            amount = int(numeric)
            return -amount if negative else amount
        except (InvalidOperation, OverflowError):
            raise ValueError("مبلغ علمی فایل بانک قابل تشخیص نیست: {}".format(value))

    # Persian decimal separator is explicit; Arabic thousands separator and
    # Arabic comma are treated as grouping marks.
    if "٫" in raw:
        if raw.count("٫") != 1:
            raise ValueError("قالب اعشار مبلغ بانکی معتبر نیست: {}".format(value))
        whole, fraction = raw.split("٫", 1)
        whole = re.sub(r"[,٬،.]", "", whole)
        if fraction and not fraction.isdigit():
            raise ValueError("قالب مبلغ بانکی معتبر نیست: {}".format(value))
        if fraction.strip("0"):
            raise ValueError("مبلغ اعشاری پشتیبانی نمی‌شود؛ مبلغ ردیف را بررسی کنید: {}".format(value))
        raw = whole
    else:
        raw = raw.replace("٬", "").replace("،", "")
        if "." in raw and "," in raw:
            # In mixed notation, the rightmost separator is the decimal mark;
            # all earlier separators group thousands.
            decimal_mark = "." if raw.rfind(".") > raw.rfind(",") else ","
            whole, fraction = raw.rsplit(decimal_mark, 1)
            whole = whole.replace(".", "").replace(",", "")
            if fraction and not fraction.isdigit():
                raise ValueError("قالب مبلغ بانکی معتبر نیست: {}".format(value))
            if fraction.strip("0"):
                raise ValueError("مبلغ اعشاری پشتیبانی نمی‌شود؛ مبلغ ردیف را بررسی کنید: {}".format(value))
            raw = whole
        elif "." in raw or "," in raw:
            mark = "." if "." in raw else ","
            parts = raw.split(mark)
            if len(parts) > 2:
                # Repeated three-digit groups are thousands separators.
                if not all(part.isdigit() for part in parts) or any(len(part) != 3 for part in parts[1:]):
                    raise ValueError("قالب مبلغ بانکی معتبر نیست: {}".format(value))
                raw = "".join(parts)
            else:
                whole, fraction = parts
                if not whole.isdigit() or not fraction.isdigit():
                    raise ValueError("قالب مبلغ بانکی معتبر نیست: {}".format(value))
                if len(fraction) == 3:
                    # Bank statements commonly use 1,234 or 1.234 for grouping.
                    raw = whole + fraction
                elif fraction.strip("0"):
                    raise ValueError("مبلغ اعشاری پشتیبانی نمی‌شود؛ مبلغ ردیف را بررسی کنید: {}".format(value))
                else:
                    raw = whole
    if not raw.isdigit():
        raise ValueError("مبلغ یکی از ردیف‌های فایل گردش بانک قابل تشخیص نیست: {}".format(value))
    amount = int(raw)
    return -amount if negative else amount


def _date(value):
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.date().isoformat() if isinstance(value, datetime.datetime) else value.isoformat()
    raw = to_standard_digits(str(value or "")).strip()
    if not raw:
        raise ValueError("تاریخ یکی از ردیف‌های فایل گردش بانک خالی است.")
    # Bank exports sometimes append a time range to the date cell. Keep the
    # leading date token and ignore the non-accounting time portion.
    date_match = re.match(r"^(\d{3,4}[./-]\d{1,2}[./-]\d{1,2})", raw)
    if date_match:
        raw = date_match.group(1)
    raw = raw.replace("-", "/").replace(".", "/")
    if re.match(r"^\d+(\.\d+)?$", raw):
        # Excel's 1900 date system (including its historical leap-year quirk).
        serial = float(raw)
        if serial > 20000:
            return (datetime.datetime(1899, 12, 30) + datetime.timedelta(days=serial)).date().isoformat()
    parts = raw.split("/")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError("قالب تاریخ گردش بانک شناخته نشد: {}".format(value))
    year, month, day = [int(part) for part in parts]
    if year >= 1700:
        return datetime.date(year, month, day).isoformat()
    return jalali_to_gregorian(year, month, day).isoformat()


def _xlsx_rows(path):
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
          "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
          "p": "http://schemas.openxmlformats.org/package/2006/relationships"}
    with zipfile.ZipFile(path, "r") as book:
        names = set(book.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(book.read("xl/sharedStrings.xml"))
            for item in root.findall("m:si", ns):
                shared.append("".join(node.text or "" for node in item.findall(".//m:t", ns)))
        sheet_path = "xl/worksheets/sheet1.xml"
        if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
            wb = ET.fromstring(book.read("xl/workbook.xml"))
            first = wb.find("m:sheets/m:sheet", ns)
            if first is not None:
                rid = first.attrib.get("{%s}id" % ns["r"])
                rels = ET.fromstring(book.read("xl/_rels/workbook.xml.rels"))
                for rel in rels.findall("p:Relationship", ns):
                    if rel.attrib.get("Id") == rid:
                        target = rel.attrib.get("Target", "worksheets/sheet1.xml").lstrip("/")
                        sheet_path = target if target.startswith("xl/") else "xl/" + target
                        break
        root = ET.fromstring(book.read(sheet_path))
        result = []
        for row in root.findall(".//m:sheetData/m:row", ns):
            try:
                row_number = int(row.attrib.get("r") or (len(result) + 1))
            except (TypeError, ValueError):
                row_number = len(result) + 1
            if row_number < 1 or row_number > 1048576:
                raise ValueError("شماره یکی از ردیف‌های فایل XLSX خارج از محدودهٔ مجاز است.")
            while len(result) < row_number:
                result.append([])
            values = []
            for cell in row.findall("m:c", ns):
                ref = cell.attrib.get("r", "A1")
                match = re.match(r"([A-Z]+)", ref)
                if not match:
                    continue
                letters = match.group(1)
                col = 0
                for char in letters:
                    col = col * 26 + ord(char) - 64
                while len(values) < col:
                    values.append("")
                value_node = cell.find("m:v", ns)
                value = value_node.text if value_node is not None else ""
                if cell.attrib.get("t") == "s" and value:
                    value = shared[int(value)]
                elif cell.attrib.get("t") == "inlineStr":
                    value = "".join(node.text or "" for node in cell.findall(".//m:t", ns))
                values[col - 1] = value
            result[row_number - 1] = values
        return result



# Compound File Binary (OLE2) constants used by legacy Excel 97-2003 files.
_CFB_FREE = 0xFFFFFFFF
_CFB_END = 0xFFFFFFFE
_CFB_FAT = 0xFFFFFFFD
_CFB_DIF = 0xFFFFFFFC
_CFB_SIGNATURE = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"


def _u16(data, offset=0):
    return struct.unpack_from("<H", data, offset)[0]


def _u32(data, offset=0):
    return struct.unpack_from("<I", data, offset)[0]


def _u64(data, offset=0):
    return struct.unpack_from("<Q", data, offset)[0]


def _ole_workbook_stream(path):
    """Extract Workbook/Book stream from an unencrypted OLE2 .xls file."""
    with open(path, "rb") as handle:
        data = handle.read()
    if len(data) < 512 or data[:8] != _CFB_SIGNATURE:
        raise ValueError("فایل XLS انتخاب‌شده ساختار استاندارد Excel 97–2003 ندارد یا خراب است.")
    major_version = _u16(data, 26)
    sector_size = 1 << _u16(data, 30)
    mini_sector_size = 1 << _u16(data, 32)
    if sector_size not in (512, 4096) or mini_sector_size != 64:
        raise ValueError("نسخهٔ ساختار فایل XLS پشتیبانی نمی‌شود.")

    def sector(sector_id):
        if sector_id in (_CFB_FREE, _CFB_END, _CFB_FAT, _CFB_DIF):
            return b""
        start = (int(sector_id) + 1) * sector_size
        end = start + sector_size
        if start < 0 or end > len(data):
            raise ValueError("ساختار سکتورهای فایل XLS ناقص است.")
        return data[start:end]

    # Header DIFAT plus chained DIFAT sectors identify all FAT sectors.
    fat_sector_ids = [value for value in struct.unpack_from("<109I", data, 76)
                      if value not in (_CFB_FREE, _CFB_END)]
    next_difat = _u32(data, 68)
    difat_count = _u32(data, 72)
    for _index in range(difat_count):
        block = sector(next_difat)
        if not block:
            break
        entries = struct.unpack_from("<{}I".format(sector_size // 4), block, 0)
        fat_sector_ids.extend(value for value in entries[:-1]
                              if value not in (_CFB_FREE, _CFB_END))
        next_difat = entries[-1]
        if next_difat in (_CFB_FREE, _CFB_END):
            break
    fat_count = _u32(data, 44)
    fat_sector_ids = fat_sector_ids[:fat_count]
    if len(fat_sector_ids) != fat_count:
        raise ValueError("جدول تخصیص سکتورهای فایل XLS کامل نیست.")
    fat = []
    for sector_id in fat_sector_ids:
        block = sector(sector_id)
        fat.extend(struct.unpack_from("<{}I".format(sector_size // 4), block, 0))

    def read_chain(start_sector, table, max_bytes=None, unit_size=None, source=None):
        if start_sector in (_CFB_FREE, _CFB_END):
            return b""
        result = bytearray()
        current = int(start_sector)
        visited = set()
        size = unit_size or sector_size
        while current not in (_CFB_FREE, _CFB_END, _CFB_FAT, _CFB_DIF):
            if current in visited or current < 0 or current >= len(table):
                raise ValueError("زنجیرهٔ سکتورهای فایل XLS خراب یا حلقوی است.")
            visited.add(current)
            if source is None:
                result.extend(sector(current))
            else:
                offset = current * size
                result.extend(source[offset:offset + size])
            if max_bytes is not None and len(result) >= max_bytes:
                return bytes(result[:max_bytes])
            current = table[current]
        return bytes(result if max_bytes is None else result[:max_bytes])

    directory_stream = read_chain(_u32(data, 48), fat)
    directory_entries = []
    for offset in range(0, len(directory_stream) - 127, 128):
        entry = directory_stream[offset:offset + 128]
        name_length = _u16(entry, 64)
        if name_length < 2 or name_length > 64:
            name = ""
        else:
            name = entry[:name_length - 2].decode("utf-16le", "replace")
        entry_type = entry[66]
        directory_entries.append({
            "name": name, "type": entry_type, "start": _u32(entry, 116),
            "size": _u64(entry, 120) if major_version >= 4 else _u32(entry, 120),
        })
    root = next((entry for entry in directory_entries if entry["type"] == 5), None)
    workbook = next((entry for entry in directory_entries
                     if entry["type"] == 2 and entry["name"] in ("Workbook", "Book")), None)
    if workbook is None:
        raise ValueError("بخش کاربرگ Excel در فایل XLS پیدا نشد؛ ممکن است فایل رمزگذاری شده باشد.")
    size = int(workbook["size"] or 0)
    mini_cutoff = _u32(data, 56)
    if size < mini_cutoff:
        if root is None:
            raise ValueError("بخش ریشهٔ فایل XLS پیدا نشد.")
        mini_stream = read_chain(root["start"], fat, int(root["size"] or 0))
        mini_fat_count = _u32(data, 64)
        mini_fat_start = _u32(data, 60)
        mini_fat_bytes = read_chain(mini_fat_start, fat, mini_fat_count * sector_size)
        mini_fat = list(struct.unpack_from("<{}I".format(len(mini_fat_bytes) // 4), mini_fat_bytes, 0)) if mini_fat_bytes else []
        if not mini_fat:
            raise ValueError("جدول سکتورهای کوچک فایل XLS ناقص است.")
        return read_chain(workbook["start"], mini_fat, size,
                          unit_size=mini_sector_size, source=mini_stream)
    return read_chain(workbook["start"], fat, size)


class _SegmentReader(object):
    """Read SST strings across BIFF CONTINUE records."""
    def __init__(self, segments):
        self.segments = [bytes(item) for item in segments]
        self.segment_index = 0
        self.offset = 0

    def _advance(self):
        self.segment_index += 1
        self.offset = 0
        if self.segment_index >= len(self.segments):
            raise ValueError("جدول رشته‌های فایل XLS ناقص است.")

    def read_bytes(self, count):
        needed = int(count)
        chunks = []
        while needed > 0:
            if self.segment_index >= len(self.segments):
                raise ValueError("رشته‌های فایل XLS ناقص هستند.")
            current = self.segments[self.segment_index]
            available = len(current) - self.offset
            if available <= 0:
                self._advance()
                continue
            take = min(needed, available)
            chunks.append(current[self.offset:self.offset + take])
            self.offset += take
            needed -= take
        return b"".join(chunks)

    def read_u16(self):
        return _u16(self.read_bytes(2))

    def read_u32(self):
        return _u32(self.read_bytes(4))

    def read_chars(self, count, wide):
        remaining = int(count)
        chunks = []
        wide = bool(wide)
        while remaining > 0:
            if self.segment_index >= len(self.segments):
                raise ValueError("متن یکی از سلول‌های فایل XLS ناقص است.")
            current = self.segments[self.segment_index]
            available = len(current) - self.offset
            if available <= 0:
                self._advance()
                # BIFF8 inserts a new compression flag when a character array
                # continues in the next CONTINUE record.
                wide = bool(self.read_bytes(1)[0] & 0x01)
                continue
            unit = 2 if wide else 1
            take_chars = min(remaining, available // unit)
            if take_chars <= 0:
                self._advance()
                wide = bool(self.read_bytes(1)[0] & 0x01)
                continue
            raw = self.read_bytes(take_chars * unit)
            chunks.append(raw.decode("utf-16le" if wide else "latin1", "replace"))
            remaining -= take_chars
        return "".join(chunks)


def _biff_records(stream, start=0):
    offset = int(start)
    while offset + 4 <= len(stream):
        record_id, length = struct.unpack_from("<HH", stream, offset)
        payload_start = offset + 4
        payload_end = payload_start + length
        if payload_end > len(stream):
            raise ValueError("یکی از رکوردهای فایل XLS ناقص است.")
        yield record_id, stream[payload_start:payload_end], offset
        offset = payload_end
        if record_id == 0x000A:  # EOF
            break


def _parse_sst(segments):
    if not segments or len(segments[0]) < 8:
        return []
    reader = _SegmentReader(segments)
    _total_count = reader.read_u32()
    unique_count = reader.read_u32()
    strings = []
    for _index in range(unique_count):
        char_count = reader.read_u16()
        flags = reader.read_bytes(1)[0]
        rich_runs = reader.read_u16() if flags & 0x08 else 0
        extension_size = reader.read_u32() if flags & 0x04 else 0
        value = reader.read_chars(char_count, bool(flags & 0x01))
        if rich_runs:
            reader.read_bytes(4 * rich_runs)
        if extension_size:
            reader.read_bytes(extension_size)
        strings.append(value)
    return strings


def _biff_label_text(payload):
    if len(payload) < 9:
        return ""
    char_count = _u16(payload, 6)
    flags = payload[8]
    raw = payload[9:]
    width = 2 if flags & 0x01 else 1
    raw = raw[:char_count * width]
    return raw.decode("utf-16le" if width == 2 else "latin1", "replace")


def _decode_rk(raw):
    value = _u32(raw)
    if value & 0x02:
        signed = value >> 2
        if signed & (1 << 29):
            signed -= 1 << 30
        number = signed
    else:
        number = struct.unpack("<d", struct.pack("<II", 0, value & 0xFFFFFFFC))[0]
    if value & 0x01:
        number = number / 100.0
    if int(number) == number:
        return int(number)
    return number


def _xls_biff8_rows(path):
    """Read the first worksheet of a standard unencrypted BIFF8 .xls file."""
    stream = _ole_workbook_stream(path)
    global_records = list(_biff_records(stream, 0))
    sheet_offset = None
    sst_segments = []
    for index, (record_id, payload, _offset) in enumerate(global_records):
        if record_id == 0x0085 and len(payload) >= 8:  # BOUNDSHEET8
            if payload[5] == 0 and sheet_offset is None:  # worksheet, not chart/macro
                sheet_offset = _u32(payload, 0)
        if record_id == 0x00FC:  # SST followed by zero or more CONTINUE records
            sst_segments.append(payload)
            for next_id, next_payload, _next_offset in global_records[index + 1:]:
                if next_id != 0x003C:
                    break
                sst_segments.append(next_payload)
            break
    if sheet_offset is None:
        raise ValueError("هیچ برگهٔ اطلاعاتی در فایل XLS پیدا نشد.")
    shared_strings = _parse_sst(sst_segments) if sst_segments else []
    cells = {}
    pending_formula_string = None
    for record_id, payload, _offset in _biff_records(stream, sheet_offset):
        if record_id == 0x00FD and len(payload) >= 10:  # LABELSST
            row, col = _u16(payload, 0), _u16(payload, 2)
            index = _u32(payload, 6)
            value = shared_strings[index] if index < len(shared_strings) else ""
            cells[(row, col)] = value
        elif record_id == 0x0203 and len(payload) >= 14:  # NUMBER
            row, col = _u16(payload, 0), _u16(payload, 2)
            number = struct.unpack_from("<d", payload, 6)[0]
            cells[(row, col)] = int(number) if int(number) == number else number
        elif record_id == 0x027E and len(payload) >= 10:  # RK
            row, col = _u16(payload, 0), _u16(payload, 2)
            cells[(row, col)] = _decode_rk(payload[6:10])
        elif record_id == 0x00BD and len(payload) >= 12:  # MULRK
            row, first_col = _u16(payload, 0), _u16(payload, 2)
            position = 4
            col = first_col
            while position + 6 <= len(payload) - 2:
                cells[(row, col)] = _decode_rk(payload[position + 2:position + 6])
                position += 6
                col += 1
        elif record_id == 0x0204 and len(payload) >= 9:  # LABEL
            row, col = _u16(payload, 0), _u16(payload, 2)
            cells[(row, col)] = _biff_label_text(payload)
        elif record_id == 0x00D6 and len(payload) >= 9:  # RSTRING
            row, col = _u16(payload, 0), _u16(payload, 2)
            cells[(row, col)] = _biff_label_text(payload)
        elif record_id == 0x0205 and len(payload) >= 8:  # BOOLERR
            row, col = _u16(payload, 0), _u16(payload, 2)
            cells[(row, col)] = bool(payload[6]) if not payload[7] else ""
        elif record_id == 0x0006 and len(payload) >= 14:  # FORMULA cached numeric result
            row, col = _u16(payload, 0), _u16(payload, 2)
            cached = payload[6:14]
            if cached[6:8] != b"\xff\xff":
                number = struct.unpack("<d", cached)[0]
                cells[(row, col)] = int(number) if int(number) == number else number
            elif cached[0] == 0:
                pending_formula_string = (row, col)
        elif record_id == 0x0207 and pending_formula_string is not None:  # STRING after FORMULA
            row, col = pending_formula_string
            if len(payload) >= 3:
                count, flags = _u16(payload, 0), payload[2]
                width = 2 if flags & 1 else 1
                cells[(row, col)] = payload[3:3 + count * width].decode(
                    "utf-16le" if width == 2 else "latin1", "replace")
            pending_formula_string = None
    if not cells:
        raise ValueError("هیچ سلول قابل‌خواندنی در برگهٔ اول فایل XLS پیدا نشد.")
    max_row = max(key[0] for key in cells)
    max_col = max(key[1] for key in cells)
    if max_row > 100000 or max_col > 255:
        raise ValueError("ابعاد برگهٔ اول فایل XLS خارج از محدودهٔ مجاز است.")
    rows = []
    for row_index in range(max_row + 1):
        values = [""] * (max_col + 1)
        for (cell_row, cell_col), value in cells.items():
            if cell_row == row_index:
                values[cell_col] = value
        rows.append(values)
    return rows

def _header_text(value):
    text = _text(value).replace("ي", "ی").replace("ك", "ک")
    return re.sub(r"[\s\u200c\-_:/\\()\[\]،,٫]+", "", text)


_STATEMENT_SUMMARY_EXACT = {
    "جمع", "مجموع", "جمعکل", "مجموعکل", "جمعکلی", "مجموعکلی",
    "جمعواریز", "جمعبرداشت", "مجموعواریز", "مجموعبرداشت",
    "جمعمبالغ", "مجموعمبالغ", "جمعگردش", "مجموعگردش",
    "جمعکلگردش", "مجموعکلگردش", "جمععملیات", "مجموععملیات",
    "جمعکلعملیات", "جمعکلریزگردش", "مجموعکلریزگردش",
    "total", "grandtotal", "totalamount", "totalamounts",
    "totalcredit", "totaldebit", "totaldeposit", "totalwithdrawal",
    "creditotal", "debittotal", "sum", "sumoftransactions",
}
_STATEMENT_SUMMARY_PREFIXES = (
    "جمعکل", "مجموعکل", "جمعواریز", "جمعبرداشت", "مجموعواریز",
    "مجموعبرداشت", "جمعمبالغ", "مجموعمبالغ", "جمعگردش", "مجموعگردش",
    "جمععملیات", "مجموععملیات", "grandtotal", "totalcredit", "totaldebit",
    "totaldeposit", "totalwithdrawal", "sumoftransactions",
)


def _is_statement_summary_row(row):
    """Return True for explicit statement footer/summary labels, not transactions.

    Bank exports commonly place total credits and total debits side by side in
    a final row. Such a row is a report summary, not a single bank movement.
    Only explicit summary labels are accepted; a dated movement containing
    both a debit and credit still fails validation.
    """
    for value in row or ():
        key = _header_text(value)
        if not key:
            continue
        if key in _STATEMENT_SUMMARY_EXACT:
            return True
        if any(key.startswith(prefix) for prefix in _STATEMENT_SUMMARY_PREFIXES):
            return True
        # Some statements use expanded labels such as «مجموع جمع مبالغ واریز
        # و برداشت» rather than a canonical single token. Require both a total
        # marker and a movement/amount marker to avoid swallowing ordinary
        # transaction descriptions that happen to contain «جمع».
        has_total_marker = any(token in key for token in (
            "جمع", "مجموع", "grandtotal", "total", "sum",
        ))
        has_movement_marker = any(token in key for token in (
            "واریز", "برداشت", "بستانکار", "بدهکار", "گردش", "مبلغ",
            "تراکنش", "عملیات", "deposit", "withdraw", "credit", "debit",
            "transaction", "movement",
        ))
        if has_total_marker and has_movement_marker:
            return True
    return False


def _find_statement_header(raw_rows):
    """Find the true column header even when a bank places metadata above it."""
    best = None
    for index, row in enumerate(raw_rows[:50]):
        headers = [_header_text(value) for value in row]

        def find(*terms):
            for term in terms:
                key = _header_text(term)
                for column, header in enumerate(headers):
                    if key and key in header:
                        return column
            return None

        date_col = find("تاریخ تراکنش", "تاریخ عملیات", "تاریخ", "transactiondate", "date")
        debit_col = find("برداشت", "بدهکار", "debit", "withdrawal", "withdraw")
        credit_col = find("واریز", "بستانکار", "credit", "deposit")
        amount_col = find("مبلغ تراکنش", "مبلغ", "amount")
        if date_col is None or (amount_col is None and debit_col is None and credit_col is None):
            continue
        reference_col = find("شماره پیگیری", "شماره تراکنش", "شماره مرجع", "کد رهگیری",
                             "trace number", "reference", "trace", "شماره سند")
        description_col = find("شرح تراکنش", "شرح", "توضیحات", "description", "details")
        operation_col = find("عنوان عملیات", "عملیات", "transaction category", "transaction operation", "operation")
        direction_col = find("جهت گردش", "نوع تراکنش", "نوع عملیات", "جهت", "direction", "type")
        active_amount_columns = ((debit_col, credit_col) if debit_col is not None or credit_col is not None
                                 else (amount_col,))
        active_amount_columns = tuple(column for column in active_amount_columns if column is not None)
        amount_currency_by_column = {}
        for column in active_amount_columns:
            if column < len(row):
                code = _currency_code_from_text(row[column])
                if code:
                    amount_currency_by_column[column] = code
        unit_codes = set(amount_currency_by_column.values())
        has_unmarked_amount_column = len(amount_currency_by_column) < len(active_amount_columns)
        if len(unit_codes) > 1 or (unit_codes and has_unmarked_amount_column):
            amount_currency_code = "MIXED"
        else:
            amount_currency_code = next(iter(unit_codes), "")
        score = 10 + (3 if debit_col is not None and credit_col is not None else 0)
        score += 2 if reference_col is not None else 0
        score += 1 if description_col is not None else 0
        score += 1 if direction_col is not None else 0
        score += 1 if operation_col is not None else 0
        candidate = {
            "index": index, "date": date_col, "amount": amount_col,
            "debit": debit_col, "credit": credit_col, "reference": reference_col,
            "description": description_col, "operation": operation_col,
            "direction": direction_col, "amount_currency_code": amount_currency_code,
            "amount_currency_by_column": amount_currency_by_column,
            "score": score,
        }
        if best is None or candidate["score"] > best["score"]:
            best = candidate
    return best


def _normalized_account_number(value):
    """Normalize a bank account number without dropping meaningful leading zeroes."""
    raw = to_standard_digits(str(value or "")).strip()
    if raw.upper().startswith("IR"):
        return ""
    digits = "".join(char for char in raw if char.isdigit())
    return digits if len(digits) >= 6 else ""


def _normalized_sheba(value):
    raw = to_standard_digits(str(value or "")).upper()
    raw = re.sub(r"[\s\-]", "", raw)
    if raw.startswith("IR") and re.match(r"^IR[0-9]{24}$", raw):
        return raw
    if raw.isdigit() and len(raw) == 24:
        return "IR" + raw
    return ""


def _extract_statement_identity(raw_rows, header_index):
    """Extract account number/IBAN from bank-export metadata rows above headers."""
    metadata_rows = list(raw_rows or ())[:max(0, int(header_index))]
    result = {"account_number": "", "sheba": ""}
    account_labels = (
        "شمارهحساب", "شمارهسپرده", "شمارهحساببانکی", "accountnumber",
        "accountno", "accountnum", "depositaccount",
    )
    deposit_title_labels = ("صورتحسابسپرده", "statementofdeposit", "depositstatement")

    for row in metadata_rows:
        for column, value in enumerate(row):
            raw = str(value or "").strip()
            if not raw:
                continue
            normalized = _normalized_sheba(raw)
            if not normalized:
                match = re.search(r"IR[\s\-]*([0-9\s\-]{24,})", to_standard_digits(raw).upper())
                if match:
                    digits = "".join(char for char in match.group(1) if char.isdigit())
                    if len(digits) == 24:
                        normalized = "IR" + digits
            if normalized and not result["sheba"]:
                result["sheba"] = normalized

            key = _header_text(raw)
            has_account_label = any(label in key for label in account_labels)
            has_deposit_title = any(label in key for label in deposit_title_labels)
            if not (has_account_label or has_deposit_title):
                inline_match = re.search(
                    r"(?:شماره\s*(?:حساب|سپرده)|account\s*(?:number|no\.?))\s*[:：]?\s*([0-9۰-۹][0-9۰-۹\s.\-]{5,})",
                    raw, re.IGNORECASE,
                )
                if inline_match and not result["account_number"]:
                    result["account_number"] = _normalized_account_number(inline_match.group(1))
                continue

            candidate_values = [raw]
            if column + 1 < len(row):
                candidate_values.extend(row[column + 1:])
            for candidate in candidate_values:
                account_number = _normalized_account_number(candidate)
                # Avoid treating an IBAN or a date/time string as an account number.
                candidate_sheba = _normalized_sheba(candidate)
                if account_number and not candidate_sheba:
                    result["account_number"] = account_number
                    break
            if result["account_number"]:
                continue

    return result


def _excel_column_label(index):
    """Return a one-based Excel column label for a zero-based index."""
    number = int(index) + 1
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _extract_statement_scope_metadata(raw_rows, header_index):
    """Read statement-period and transaction-direction filters above headers."""
    metadata_rows = list(raw_rows or ())[:max(0, int(header_index))]
    texts = []
    for row in metadata_rows:
        texts.extend(str(value or "").strip() for value in row if str(value or "").strip())
    combined = " ".join(texts)
    combined = to_standard_digits(combined).replace("\u200c", " ")
    date_pattern = r"(\d{3,4}[./-]\d{1,2}[./-]\d{1,2})"
    start_date = end_date = ""
    period_match = re.search(
        r"(?:از|from)\s*" + date_pattern + r".{0,100}?(?:تا|to)\s*" + date_pattern,
        combined, re.IGNORECASE,
    )
    if period_match:
        try:
            start_date = _date(period_match.group(1))
            end_date = _date(period_match.group(2))
        except (TypeError, ValueError):
            start_date = end_date = ""

    filter_text = ""
    direction_filter = ""
    for row in metadata_rows:
        for column, value in enumerate(row):
            raw = str(value or "").strip()
            key = _header_text(raw)
            if not any(token in key for token in (
                "نوعتراکنش", "نوعگردش", "transactiontype", "transactionfilter", "movementtype",
            )):
                continue
            inline = re.split(r"[:：]", raw, maxsplit=1)
            candidate = inline[1].strip() if len(inline) > 1 else ""
            if not candidate:
                candidate = next((str(item or "").strip() for item in row[column + 1:]
                                  if str(item or "").strip()), "")
            if not candidate:
                continue
            filter_text = candidate
            normalized = _text(candidate).replace("ي", "ی").replace("ك", "ک")
            has_in = any(token in normalized for token in (
                "واریز", "بستانکار", "دریافت", "deposit", "credit", "incoming", "inflow",
            ))
            has_out = any(token in normalized for token in (
                "برداشت", "بدهکار", "پرداخت", "withdraw", "debit", "outgoing", "outflow",
            ))
            if has_in and not has_out:
                direction_filter = "inflow"
            elif has_out and not has_in:
                direction_filter = "outflow"
            else:
                direction_filter = ""
            break
        if filter_text:
            break
    return {
        "statement_period_start": start_date,
        "statement_period_end": end_date,
        "transaction_filter_text": filter_text,
        "transaction_direction_filter": direction_filter,
    }


def statement_reconciliation_scope(statement_data):
    """Return bounded comparison dates and an explicit one-direction filter.

    When the bank omits a statement-period header, the imported rows define the
    safe fallback window. A direction filter is applied only when the file
    itself explicitly declares one (e.g. «نوع تراکنش: واریز»).
    """
    statement = dict(statement_data or {})
    rows = list(statement.get("rows") or ())
    dates = sorted(str(row.get("date") or "")[:10] for row in rows if row.get("date"))
    start = str(statement.get("statement_period_start") or "").strip()
    end = str(statement.get("statement_period_end") or "").strip()
    source = "دوره درج‌شده در سربرگ فایل بانک"
    if not start and dates:
        start = dates[0]
        source = "بازه اولین تا آخرین گردش فایل"
    if not end and dates:
        end = dates[-1]
        source = "بازه اولین تا آخرین گردش فایل"
    if start and end and start > end:
        raise ValueError("بازه تاریخ درج‌شده در فایل بانک معتبر نیست.")
    direction = str(statement.get("transaction_direction_filter") or "")
    if direction not in ("", "inflow", "outflow"):
        direction = ""
    observed_directions = set(
        str(row.get("direction") or "") for row in rows
        if str(row.get("direction") or "") in ("inflow", "outflow")
    )
    direction_conflict = bool(direction and any(value != direction for value in observed_directions))
    warning = ""
    if direction_conflict:
        # Do not silently hide ledger movements when the bank's own header
        # filter conflicts with the directions actually present in its rows.
        direction = ""
        warning = "فیلتر نوع تراکنش در سربرگ با جهت ردیف‌های فایل سازگار نیست؛ هر دو جهت برای بررسی نگه داشته شد."
    return {"start_date": start, "end_date": end,
            "direction": direction, "source": source,
            "direction_conflict": direction_conflict, "warning": warning}


def ensure_complete_account_statement(statement_data):
    """Reject a silently truncated ledger statement before reconciliation.

    AccountingService.get_account_statement returns at most 20,000 display rows
    and exposes a ``truncated`` flag when more posted rows exist.  Reconciliation
    must not present a partial ledger as a complete comparison because omitted
    rows can turn a real match into a false discrepancy (or hide competing rows).
    """
    statement = dict(statement_data or {})
    if statement.get("truncated"):
        raise ValueError(
            "دفترکل حساب بانکی بیش از سقف ۲۰٬۰۰۰ ردیف دارد؛ برای جلوگیری از "
            "نتیجه ناقص، بازه تاریخ را محدودتر و مغایرت‌گیری را دوباره اجرا کنید."
        )
    return statement


def filter_ledger_rows_for_statement(statement_data, ledger_rows, scope=None):
    """Defensively restrict ledger candidates to the file period and direction."""
    comparison_scope = scope or statement_reconciliation_scope(statement_data)
    start = str(comparison_scope.get("start_date") or "")
    end = str(comparison_scope.get("end_date") or "")
    direction = str(comparison_scope.get("direction") or "")
    filtered = []
    for row in ledger_rows or ():
        item = dict(row)
        row_date = str(item.get("date") or item.get("gregorian_date") or "")[:10]
        if start and row_date and row_date < start:
            continue
        if end and row_date and row_date > end:
            continue
        if direction and str(item.get("direction") or "") != direction:
            continue
        filtered.append(item)
    return filtered


def filter_ledger_rows_for_statement_scopes(statement_parts, ledger_rows):
    """Filter ledger rows to the union of each imported file's own date/direction scope.

    This prevents gaps between separately imported statement periods from being
    reported as unmatched movements. Overlapping files do not duplicate a ledger row.
    """
    scopes = []
    for part in statement_parts or ():
        scope = statement_reconciliation_scope(part)
        scopes.append((part, scope))
    if not scopes:
        return [dict(row) for row in ledger_rows or ()]

    filtered = []
    seen = set()
    for raw_row in ledger_rows or ():
        item = dict(raw_row)
        included = False
        for part, scope in scopes:
            if filter_ledger_rows_for_statement(part, (item,), scope=scope):
                included = True
                break
        if not included:
            continue
        try:
            key = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            key = repr(sorted((str(k), repr(v)) for k, v in item.items()))
        if key in seen:
            continue
        seen.add(key)
        filtered.append(item)
    return filtered


def _group_positioned_pdf_cells(page_fragments, reverse_numeric=False, inherited_anchors=None, return_anchors=False):
    """Group positioned PDF text fragments into stable table rows and columns.

    ``page_fragments`` contains (x0, x1, y, text) tuples. Coordinates may
    originate from PyMuPDF spans or pypdf text visitors. The header's physical
    column centers are used to keep empty cells in their correct positions;
    this is important for separate deposit/withdrawal columns.
    """
    fragments = [item for item in (page_fragments or ())
                 if len(item) >= 4 and str(item[3] or "").strip()]
    if not fragments:
        return []

    fragments.sort(key=lambda item: (float(item[2]), float(item[0])))
    y_groups = []
    for fragment in fragments:
        y = float(fragment[2])
        if not y_groups or abs(y - sum(float(item[2]) for item in y_groups[-1]) / len(y_groups[-1])) > 2.6:
            y_groups.append([fragment])
        else:
            y_groups[-1].append(fragment)

    rows_with_cells = []
    for group in y_groups:
        ordered = sorted(group, key=lambda item: float(item[0]))
        cells = []
        index = 0
        while index < len(ordered):
            x0, x1, _y, raw = ordered[index][:4]
            value = str(raw or "").strip()
            if re.fullmatch(r"[0-9۰-۹٠-٩/.,٬،:\-]+", value):
                # PDF writers may store a date or grouped amount as several
                # adjacent positioned fragments. Rejoin only nearby numeric
                # fragments so neighboring numeric columns remain separate.
                parts = [value]
                left = float(x0)
                right = float(x1)
                j = index + 1
                while j < len(ordered):
                    nx0, nx1, _ny, nraw = ordered[j][:4]
                    nvalue = str(nraw or "").strip()
                    if not re.fullmatch(r"[0-9۰-۹٠-٩/.,٬،:\-]+", nvalue):
                        break
                    gap = float(nx0) - right
                    if gap > 5.0:
                        break
                    parts.append(nvalue)
                    right = max(right, float(nx1))
                    j += 1
                value = "".join(parts)
                if reverse_numeric:
                    # pypdf visitors can expose the visual glyph order for
                    # right-to-left numeric runs. Reversing the run restores
                    # the logical value without reversing Persian descriptions.
                    if re.fullmatch(r"[0-9۰-۹٠-٩٬,،]+", value):
                        value = value[::-1]
                    else:
                        value = re.sub(
                            r"[0-9۰-۹٠-٩]+",
                            lambda match: match.group(0)[::-1],
                            value,
                        )
                cells.append((left, right, value))
                index = j
                continue
            if re.fullmatch(r"[()\[\]{}]+", value):
                index += 1
                continue
            cells.append((float(x0), float(x1), value))
            index += 1
        if cells:
            rows_with_cells.append(cells)

    # Find the header on this page before aligning any transaction rows.
    raw_rows = [[cell[2] for cell in row] for row in rows_with_cells]
    header = _find_statement_header(raw_rows)
    if header is not None:
        header_cells = rows_with_cells[header["index"]]
        anchors = [((cell[0] + cell[1]) / 2.0) for cell in header_cells]
        header_index = int(header["index"])
        description_column = header.get("description")
    elif inherited_anchors:
        anchors = list(inherited_anchors)
        header_index = -1
        description_column = 1 if len(anchors) > 1 else 0
    else:
        return None
    if len(anchors) < 2:
        return None

    aligned = []
    for row_index, row_cells in enumerate(rows_with_cells):
        if row_index <= header_index:
            aligned.append([cell[2] for cell in row_cells])
            continue
        row = [""] * len(anchors)
        for x0, x1, text_value in row_cells:
            value = str(text_value or "").strip()
            if not value:
                continue
            # A total/footer line may be exported as a single wide text span.
            # Keep it in the description column so the normal summary-row
            # guard can discard it instead of mistaking its totals for a move.
            if any(term in _header_text(value) for term in ("جمعکل", "مجموع", "جمعصورت")):
                if description_column is None:
                    description_column = 1 if len(row) > 1 else 0
                target = max(0, min(int(description_column), len(row) - 1))
            else:
                center = (float(x0) + float(x1)) / 2.0
                target = min(range(len(anchors)), key=lambda column: abs(anchors[column] - center))
            if row[target]:
                row[target] = (row[target] + " " + value).strip()
            else:
                row[target] = value
        aligned.append(row)

    # Retain this page's column map for the caller; the header is already in
    # the row data and read_bank_statement_with_metadata will rediscover it.
    return (aligned, anchors, header_index) if return_anchors else aligned


def _pdf_rows_from_fitz_spans(path):
    """Extract table cells from PyMuPDF spans, preserving column alignment."""
    try:
        import fitz
    except Exception:
        return None
    document = None
    try:
        document = fitz.open(path)
        output = []
        anchors = None
        header_written = False
        for page in document:
            fragments = []
            for block in (page.get_text("dict") or {}).get("blocks", ()):
                for line in block.get("lines", ()):
                    spans = []
                    for span in line.get("spans", ()):
                        value = str(span.get("text") or "").strip()
                        if not value or re.fullmatch(r"[()\[\]{}]+", value):
                            continue
                        bbox = span.get("bbox") or ()
                        if len(bbox) != 4:
                            continue
                        x0, y0, x1, y1 = [float(part) for part in bbox]
                        spans.append((x0, x1, (y0 + y1) / 2.0, value))
                    if not spans:
                        continue
                    spans.sort(key=lambda item: item[0])
                    # Keep numeric spans separate here. The shared grouper
                    # joins only adjacent fragments; two distinct amount
                    # columns on the same baseline must remain separate cells.
                    fragments.extend(spans)
            if not fragments:
                continue
            page_data = _group_positioned_pdf_cells(
                fragments, reverse_numeric=False, inherited_anchors=anchors, return_anchors=True
            )
            if page_data is None:
                continue
            page_rows, page_anchors, page_header_index = page_data
            if page_header_index >= 0:
                anchors = page_anchors
                if not header_written:
                    output.extend(page_rows)
                    header_written = True
                else:
                    output.extend(page_rows[page_header_index + 1:])
            else:
                output.extend(page_rows)
        if header_written and _find_statement_header(output) is not None:
            return output
    except Exception:
        return None
    finally:
        if document is not None:
            try:
                document.close()
            except Exception:
                pass
    return None


def _pypdf_numeric_runs_need_reversal(rows, header_index):
    """Detect visual-order numeric runs using the first plausible date column."""
    header = _find_statement_header(rows)
    if header is None:
        return False
    date_column = header.get("date")
    if date_column is None:
        return False
    for row in rows[int(header_index) + 1:]:
        value = row[date_column] if date_column < len(row) else ""
        value = to_standard_digits(str(value or "").strip())
        if not value:
            continue
        match = re.match(r"^(\d{1,4})[./-](\d{1,2})[./-](\d{1,4})$", value)
        if not match:
            continue
        year = int(match.group(1))
        # Jalali years and contemporary Gregorian years are plausible. A
        # leading 4-digit year outside these ranges is commonly a reversed
        # visual-order run from a right-to-left PDF text stream.
        if 1200 <= year <= 1600 or 1900 <= year <= 2200:
            return False
        if len(match.group(1)) >= 3:
            return True
    return False


def _pdf_rows_from_pypdf_positions(path):
    """Fallback table reconstruction using pypdf's positioned text visitor."""
    try:
        try:
            from pypdf import PdfReader
        except ImportError:
            from PyPDF2 import PdfReader
    except Exception:
        return None
    try:
        reader = PdfReader(path)
        if getattr(reader, "is_encrypted", False):
            raise ValueError("فایل PDF رمزگذاری شده است و قابل خواندن نیست.")
        output = []
        has_header = False
        anchors = None
        reverse_numeric_state = False
        for page in reader.pages:
            fragments = []

            def collect(text, _cm, tm, _font, font_size):
                value = str(text or "").replace("\r", "").strip()
                if not value:
                    return
                try:
                    x = float(tm[4])
                    # pypdf coordinates originate at the bottom of the page;
                    # negate Y so the shared grouping helper reads top-to-bottom.
                    y = -float(tm[5])
                    size = float(font_size or 10)
                except (TypeError, ValueError, IndexError):
                    return
                width = max(size * 0.35, len(value) * size * 0.48)
                fragments.append((x, x + width, y, value))

            try:
                page.extract_text(visitor_text=collect)
            except TypeError:
                return None
            if not fragments:
                continue
            raw_page_data = _group_positioned_pdf_cells(
                fragments, reverse_numeric=False, inherited_anchors=anchors, return_anchors=True
            )
            if raw_page_data is None:
                continue
            raw_page_rows, raw_page_anchors, raw_header_index = raw_page_data
            if raw_header_index >= 0:
                page_reverse_numeric = _pypdf_numeric_runs_need_reversal(raw_page_rows, raw_header_index)
                anchors = raw_page_anchors
            else:
                page_reverse_numeric = reverse_numeric_state
            page_data = (_group_positioned_pdf_cells(
                fragments, reverse_numeric=True, inherited_anchors=anchors, return_anchors=True
            ) if page_reverse_numeric else raw_page_data)
            if page_data is None:
                continue
            page_rows, page_anchors, page_header_index = page_data
            if page_header_index >= 0:
                anchors = page_anchors
                has_header = True
                reverse_numeric_state = page_reverse_numeric
                if len(output) == 0:
                    output.extend(page_rows)
                else:
                    output.extend(page_rows[page_header_index + 1:])
            elif has_header:
                output.extend(page_rows)
        if has_header and _find_statement_header(output) is not None:
            return output
    except ValueError:
        raise
    except Exception:
        return None
    return None


def _pdf_rows(path):
    """Extract a best-effort table from a text PDF without OCR."""
    # Span/visitor based reconstruction preserves tight adjacent columns and
    # inserts empty cells from the header's physical column anchors. The older
    # word/whitespace paths remain as compatibility fallbacks for unusual PDFs.
    positioned = _pdf_rows_from_fitz_spans(path)
    if positioned is not None:
        return positioned
    positioned = _pdf_rows_from_pypdf_positions(path)
    if positioned is not None:
        return positioned

    # PyMuPDF preserves word coordinates, allowing us to rebuild table cells.
    try:
        import fitz
        document = fitz.open(path)
        rows = []
        for page in document:
            words = page.get_text("words") or []
            lines = {}
            for word in words:
                x0, y0, x1, y1, value = word[:5]
                key = int(round(float(y0) / 3.0))
                lines.setdefault(key, []).append((float(x0), float(x1), str(value)))
            for key in sorted(lines):
                ordered = sorted(lines[key], key=lambda item: item[0])
                cells = []
                current = []
                previous_right = None
                for x0, x1, value in ordered:
                    if previous_right is not None and x0 - previous_right > 18:
                        if current:
                            # Words in Persian cells are read from right to left.
                            cells.append(" ".join(item[2] for item in reversed(current)))
                        current = []
                    current.append((x0, x1, value))
                    previous_right = x1
                if current:
                    cells.append(" ".join(item[2] for item in reversed(current)))
                if cells and any(str(cell).strip() for cell in cells):
                    rows.append(cells)
        document.close()
        # Do not stop at an arbitrary text layout: accept this extraction only
        # when the bank-statement header can be recognized. Otherwise let the
        # pypdf coordinate/linear fallback try before reporting unsupported PDF.
        if len(rows) >= 2 and _find_statement_header(rows) is not None:
            return rows
    except Exception:
        pass

    # pypdf fallback. First use text coordinates to rebuild columns in PDFs
    # whose content stream stores every table cell as a separate text object.
    # This is common in digitally-generated bank statements and is more
    # reliable than depending on whitespace in extract_text().
    try:
        try:
            from pypdf import PdfReader
        except ImportError:
            from PyPDF2 import PdfReader
        reader = PdfReader(path)
        if getattr(reader, "is_encrypted", False):
            raise ValueError("فایل PDF رمزگذاری شده است و قابل خواندن نیست.")

        positioned_rows = []
        plain_rows = []
        for page in reader.pages:
            fragments_by_line = {}

            def collect_positioned_text(text, _cm, tm, _font, font_size):
                value = str(text or "").replace("\r", "")
                if not value.strip():
                    return
                try:
                    x = float(tm[4])
                    y = float(tm[5])
                    size = float(font_size or 10)
                except (TypeError, ValueError, IndexError):
                    return
                for part in value.splitlines():
                    part = part.strip()
                    if part:
                        key = int(round(y / 3.0))
                        fragments_by_line.setdefault(key, []).append((x, size, part))

            try:
                page.extract_text(visitor_text=collect_positioned_text)
            except TypeError:
                # Older PdfReader versions do not expose visitor_text.
                fragments_by_line = {}
            for line_key in sorted(fragments_by_line, reverse=True):
                fragments = sorted(fragments_by_line[line_key], key=lambda item: item[0])
                cells = []
                current = []
                previous_end = None
                for x, size, value in fragments:
                    estimated_width = max(size * 0.35, len(value) * size * 0.48)
                    gap = x - previous_end if previous_end is not None else 0
                    if previous_end is not None and gap > max(12.0, size * 1.5):
                        if current:
                            cell_parts = [item[2] for item in current]
                            joined = " ".join(cell_parts)
                            if re.search(r"[\u0600-\u06ff]", joined) and len(cell_parts) > 1:
                                joined = " ".join(reversed(cell_parts))
                            cells.append(joined.strip())
                        current = []
                    current.append((x, size, value))
                    previous_end = x + estimated_width
                if current:
                    cell_parts = [item[2] for item in current]
                    joined = " ".join(cell_parts)
                    if re.search(r"[\u0600-\u06ff]", joined) and len(cell_parts) > 1:
                        joined = " ".join(reversed(cell_parts))
                    cells.append(joined.strip())
                if cells and any(cells):
                    positioned_rows.append(cells)

            # Whitespace-delimited text remains a useful fallback for PDFs
            # generated with one text line per statement row.
            page_text = page.extract_text() or ""
            for line in page_text.splitlines():
                line = line.strip()
                if not line:
                    continue
                cells = [part.strip() for part in re.split(r"\t+|\s{2,}|\s*\|\s*", line) if part.strip()]
                plain_rows.append(cells if len(cells) > 1 else [line])

        positioned_header = _find_statement_header(positioned_rows) if len(positioned_rows) >= 2 else None
        if positioned_header is not None:
            key_columns = [positioned_header.get("date"), positioned_header.get("debit"),
                           positioned_header.get("credit"), positioned_header.get("amount")]
            key_columns = [value for value in key_columns if value is not None]
            # A single positioned text block can contain the whole line. It is
            # not a reconstructed table and must fall back to whitespace parsing.
            if len(set(key_columns)) >= 2:
                return positioned_rows
        if len(plain_rows) >= 2:
            return plain_rows
    except ValueError:
        raise
    except Exception:
        pass
    raise ValueError(
        "متن جدول از PDF استخراج نشد. فقط PDF متنی پشتیبانی می‌شود؛ "
        "برای PDF اسکن‌شده یا جدولی با چیدمان نامعمول، خروجی Excel یا CSV بانک را انتخاب کنید."
    )


def _statement_currency_summary(rows, header_code=""):
    codes = set(str(row.get("amount_currency_code") or "").upper()
                for row in (rows or ()) if row.get("amount_currency_code") in ("IRR", "IRT"))
    has_unknown = any(not row.get("amount_currency_code") for row in (rows or ()))
    if len(codes) > 1 or header_code == "MIXED" or (codes and has_unknown):
        return "MIXED"
    if len(codes) == 1:
        return next(iter(codes))
    return header_code or ""


def read_bank_statement_with_metadata(path):
    """Read CSV, Excel or digitally-generated text PDF bank statements."""
    extension = os.path.splitext(str(path))[1].lower()
    if extension == ".csv":
        content = None
        for encoding in ("utf-8-sig", "cp1256", "utf-8"):
            try:
                with open(path, "r", encoding=encoding, newline="") as handle:
                    content = list(csv.reader(handle))
                break
            except UnicodeDecodeError:
                continue
        if content is None:
            raise ValueError("کدگذاری فایل CSV قابل تشخیص نیست.")
        raw_rows = content
    elif extension == ".xlsx":
        raw_rows = _xlsx_rows(path)
    elif extension == ".xls":
        raw_rows = _xls_biff8_rows(path)
    elif extension == ".pdf":
        raw_rows = _pdf_rows(path)
    else:
        raise ValueError("فقط فایل‌های CSV، Excel (XLSX/XLS) و PDF متنی پشتیبانی می‌شوند.")

    # Preserve the physical source row number for useful error messages while
    # ignoring completely blank rows produced by some bank exporters.
    source_rows = [(index + 1, list(row)) for index, row in enumerate(raw_rows)
                   if any(str(value or "").strip() for value in row)]
    if len(source_rows) < 2:
        raise ValueError("فایل گردش بانک باید حداقل یک سطر عنوان و یک ردیف تراکنش داشته باشد.")
    header = _find_statement_header([row for _number, row in source_rows])
    if header is None:
        raise ValueError("ردیف عنوان ستون‌ها پیدا نشد. وجود ستون تاریخ و مبلغ یا واریز/برداشت را بررسی کنید.")

    date_col = header["date"]
    amount_col = header["amount"]
    debit_col = header["debit"]
    credit_col = header["credit"]
    ref_col = header["reference"]
    direction_col = header["direction"]
    description_col = header["description"]
    operation_col = header.get("operation")
    all_source_rows = [row for _number, row in source_rows]
    metadata = _extract_statement_identity(all_source_rows, header["index"])
    scope_metadata = _extract_statement_scope_metadata(all_source_rows, header["index"])
    normalized = []
    for source_row_number, row in source_rows[header["index"] + 1:]:
        def cell(column):
            return row[column] if column is not None and column < len(row) else ""

        raw_date = str(cell(date_col) or "").strip()
        # Do not mistake the bank's footer totals (often total deposit and total
        # withdrawal in adjacent columns) for an individual transaction. This
        # check must precede the debit+credit validation below.
        if _is_statement_summary_row(row):
            # Summary/footer rows are never individual movements, even when
            # the bank repeats the statement-end date in the date column.
            continue
        debit_raw = cell(debit_col)
        credit_raw = cell(credit_col)
        debit = _number(debit_raw) if debit_col is not None else 0
        credit = _number(credit_raw) if credit_col is not None else 0
        if debit_col is not None or credit_col is not None:
            if debit and credit:
                raise ValueError("در ردیف {} هم‌زمان مبلغ واریز و برداشت درج شده است؛ اگر این ردیف جمع کل صورت‌حساب است، باید برچسب «جمع/مجموع» داشته باشد.".format(source_row_number))
            direction = "outflow" if debit else "inflow"
            amount = abs(debit or credit)
            active_column = debit_col if debit else credit_col
            active_cell = debit_raw if debit else credit_raw
        else:
            active_column = amount_col
            active_cell = cell(amount_col)
            signed = _number(active_cell)
            direction_value = _text(cell(direction_col))
            is_out = signed < 0 or any(word in direction_value for word in
                                       ("برداشت", "بدهکار", "debit", "withdraw", "خروج"))
            direction = "outflow" if is_out else "inflow"
            amount = abs(signed)
        row_currency_code = _currency_code_from_text(active_cell)
        if not row_currency_code and active_column is not None:
            row_currency_code = (header.get("amount_currency_by_column") or {}).get(active_column, "")
        if not row_currency_code and header.get("amount_currency_code") in ("IRR", "IRT"):
            row_currency_code = header.get("amount_currency_code")
        if amount <= 0:
            continue
        if not raw_date:
            row_text = " ".join(_text(value) for value in row)
            if "مجموع" in row_text or "جمع کل" in row_text:
                continue
            raise ValueError("تاریخ ردیف {} خالی است؛ ردیف جمع یا عنوان را از فایل جدا کنید.".format(source_row_number))
        date_value = _date(raw_date)
        normalized.append({
            "date": date_value, "amount_minor": amount, "direction": direction,
            "amount_currency_code": row_currency_code,
            "reference": str(cell(ref_col) or "").strip(),
            "description": str(cell(description_col) or "").strip(),
            "bank_operation": str(cell(operation_col) or "").strip(),
            "operation_text": str(cell(operation_col) or "").strip(),
            "source_row": source_row_number,
        })
    if not normalized:
        raise ValueError("هیچ تراکنش دارای مبلغ معتبر در فایل پیدا نشد.")
    header_cells = all_source_rows[header["index"]]
    column_map = {}
    for key in ("date", "amount", "debit", "credit", "reference", "description", "operation"):
        column = header.get(key)
        if column is not None and column < len(header_cells):
            column_map[key] = "{} — {}".format(
                _excel_column_label(column), str(header_cells[column] or "").strip() or key,
            )
    direction_counts = {"inflow": 0, "outflow": 0}
    direction_totals = {"inflow": 0, "outflow": 0}
    for item in normalized:
        direction_counts[item["direction"]] += 1
        direction_totals[item["direction"]] += int(item["amount_minor"] or 0)
    result = {
        "account_number": metadata.get("account_number", ""),
        "sheba": metadata.get("sheba", ""),
        "rows": normalized,
        "header_row": source_rows[header["index"]][0],
        "amount_currency_code": _statement_currency_summary(
            normalized, header.get("amount_currency_code", "")),
        "amount_currency_by_column": dict(header.get("amount_currency_by_column") or {}),
        "amount_column_map": column_map,
        "imported_row_count": len(normalized),
        "imported_inflow_count": direction_counts["inflow"],
        "imported_outflow_count": direction_counts["outflow"],
        "imported_inflow_total": direction_totals["inflow"],
        "imported_outflow_total": direction_totals["outflow"],
    }
    result.update(scope_metadata)
    return result


def normalize_statement_amount_currency(statement_data, target_currency_code):
    """Convert explicit row-level Rial/Toman values to the app base currency.

    Currency markers may appear in amount headers or individual cells. Mixed
    files are supported safely: unknown rows and non-exact Rial-to-toman
    conversions are retained for review but excluded from numeric matching.
    """
    statement = dict(statement_data or {})
    target = str(target_currency_code or "").upper()
    source = str(statement.get("amount_currency_code") or "").upper()
    if target not in ("IRR", "IRT"):
        raise ValueError("واحد پول پایه نرم‌افزار برای تطبیق مشخص نیست.")

    rows = [dict(row) for row in (statement.get("rows") or ())]
    row_codes = set(str(row.get("amount_currency_code") or "").upper()
                    for row in rows if row.get("amount_currency_code") in ("IRR", "IRT"))
    if source not in ("IRR", "IRT", "MIXED", ""):
        raise ValueError("واحد پول فایل گردش بانک قابل تشخیص نیست.")
    if source == "" and len(row_codes) == 1:
        source = next(iter(row_codes))
    elif source == "" and len(row_codes) > 1:
        source = "MIXED"

    if source == "" and not row_codes:
        statement["currency_conversion_note"] = (
            "واحد پول فایل مشخص نشد؛ مبلغ‌ها بدون تبدیل نگه داشته شدند تا واحد آن‌ها بررسی شود."
        )
        return statement

    converted_rows = []
    unconvertible = 0
    unknown_unit = 0
    for original in rows:
        row = dict(original)
        amount = int(row.get("amount_minor") or 0)
        row_source = str(row.get("amount_currency_code") or "").upper()
        if row_source not in ("IRR", "IRT") and source in ("IRR", "IRT"):
            row_source = source
        row["original_amount_minor"] = amount
        row["bank_file_currency_code"] = row_source or "نامشخص"
        if row_source not in ("IRR", "IRT"):
            row["amount_minor"] = 0
            row["amount_unit_conversion_error"] = True
            row["amount_conversion_explanation"] = "واحد این ردیف مشخص نیست؛ فقط بررسی دستی مجاز است."
            unknown_unit += 1
        elif row_source == target:
            row["amount_minor"] = amount
            row["amount_unit_conversion_error"] = False
        elif row_source == "IRR" and target == "IRT":
            if amount % 10:
                row["amount_minor"] = 0
                row["amount_unit_conversion_error"] = True
                row["amount_conversion_explanation"] = (
                    "مبلغ ریالی بر ۱۰ بخش‌پذیر نیست؛ برای جلوگیری از گرد کردن، فقط بررسی دستی مجاز است."
                )
                unconvertible += 1
            else:
                row["amount_minor"] = amount // 10
                row["amount_unit_conversion_error"] = False
        else:
            row["amount_minor"] = amount * 10
            row["amount_unit_conversion_error"] = False
        converted_rows.append(row)

    statement["rows"] = converted_rows
    statement["original_amount_currency_code"] = source
    statement["amount_currency_code"] = target
    statement["unconvertible_amount_rows"] = unconvertible
    statement["unknown_unit_rows"] = unknown_unit
    inflow_total = sum(int(row.get("amount_minor") or 0) for row in converted_rows
                       if row.get("direction") == "inflow")
    outflow_total = sum(int(row.get("amount_minor") or 0) for row in converted_rows
                        if row.get("direction") == "outflow")
    statement["imported_inflow_total"] = inflow_total
    statement["imported_outflow_total"] = outflow_total
    if source == "MIXED":
        note = "واحد هر ردیف جداگانه تشخیص داده و به {} تبدیل شد.".format(
            "ریال" if target == "IRR" else "تومان")
    elif source == target:
        note = "واحد مبالغ فایل با واحد پول نرم‌افزار یکسان بود؛ تبدیلی لازم نشد."
    else:
        note = "مبالغ فایل از {} به {} تبدیل شدند.".format(
            "ریال" if source == "IRR" else "تومان",
            "ریال" if target == "IRR" else "تومان")
    if unconvertible:
        note += " {} ردیف به‌دلیل کسری از تومان فقط برای بررسی دستی نگه داشته شد.".format(unconvertible)
    if unknown_unit:
        note += " واحد {} ردیف مشخص نبود و از تطبیق عددی کنار گذاشته شد.".format(unknown_unit)
    statement["currency_conversion_note"] = note
    return statement


def read_bank_statement(path):
    """Backward-compatible row-only reader for existing callers."""
    return read_bank_statement_with_metadata(path)["rows"]


def validate_statement_account(statement_metadata, selected_account):
    """Fail closed unless a statement identity matches the selected bank account."""
    metadata = dict(statement_metadata or {})
    account = dict(selected_account or {})
    file_number = _normalized_account_number(metadata.get("account_number"))
    selected_number = _normalized_account_number(account.get("account_number"))
    file_sheba = _normalized_sheba(metadata.get("sheba"))
    selected_sheba = _normalized_sheba(account.get("sheba"))

    comparisons = []
    if file_number and selected_number:
        comparisons.append(("شماره حساب", file_number == selected_number))
    if file_sheba and selected_sheba:
        comparisons.append(("شماره شبا", file_sheba == selected_sheba))

    if not comparisons:
        raise ValueError(
            "هویت حساب داخل فایل قابل تأیید نیست. برای جلوگیری از تطبیق فایل حساب دیگر، "
            "فقط فایلی پذیرفته می‌شود که شماره حساب یا شبای آن با مشخصات حساب انتخاب‌شده "
            "در رسم کاسبی قابل مقایسه باشد."
        )
    mismatches = [title for title, matches in comparisons if not matches]
    if mismatches:
        file_identity = file_number or file_sheba or "نامشخص"
        selected_identity = selected_number or selected_sheba or "نامشخص"
        raise ValueError(
            "این فایل متعلق به حساب بانکی انتخاب‌شده نیست؛ تطبیق متوقف شد. "
            "مغایرت در {} وجود دارد. شناسه فایل: {} | شناسه حساب انتخاب‌شده: {}".format(
                " و ".join(mismatches), file_identity, selected_identity,
            )
        )
    return tuple(title for title, _matches in comparisons)



def _detail_text(value):
    """Normalize one user-facing reconciliation detail without inventing data."""
    return " ".join(normalize_persian_display(value or "").split()).strip(" |/؛،")


def _append_unique(parts, value):
    value = _detail_text(value)
    if not value:
        return
    folded = value.casefold()
    if not any(existing.casefold() == folded for existing in parts):
        parts.append(value)


def _transaction_context(transaction):
    """Collect factual party, document, expense and cheque details from a voucher."""
    transaction = dict(transaction or {})
    parties = []
    documents = []
    reasons = []
    references = []

    _append_unique(parties, transaction.get("party_name_snapshot"))

    allocations = list(transaction.get("allocations") or ())
    for allocation in allocations:
        kind = str(allocation.get("allocation_type") or "")
        number = allocation.get("document_no_snapshot")
        if number:
            if kind == "sales_invoice":
                label = "فاکتور فروش شماره {}".format(_detail_text(number))
            elif kind == "purchase_invoice":
                label = "فاکتور خرید شماره {}".format(_detail_text(number))
            elif kind == "cargo_owner_balance":
                label = "سند مرتبط شماره {}".format(_detail_text(number))
            else:
                label = "سند مرتبط شماره {}".format(_detail_text(number))
            _append_unique(documents, label)
        _append_unique(parties, allocation.get("party_name_snapshot"))

    for allocation in transaction.get("owner_allocations") or ():
        _append_unique(parties, allocation.get("party_name_snapshot"))
        waybill = allocation.get("source_document_no_snapshot")
        if waybill:
            _append_unique(documents, "بارنامه شماره {}".format(_detail_text(waybill)))
        invoice_no = allocation.get("invoice_no_snapshot")
        if invoice_no:
            _append_unique(documents, "فاکتور شماره {}".format(_detail_text(invoice_no)))

    owner_cost = dict(transaction.get("owner_cost_deduction") or {})
    cost_history = list(owner_cost.get("history") or ())
    if not cost_history and owner_cost:
        cost_history = [owner_cost]
    for cost in cost_history:
        _append_unique(parties, cost.get("party_name_snapshot"))
        _append_unique(reasons, cost.get("title_snapshot"))
        waybill = cost.get("consignment_no_snapshot")
        if waybill:
            _append_unique(documents, "بارنامه شماره {}".format(_detail_text(waybill)))

    expense_title = transaction.get("expense_account_title_snapshot")
    if expense_title:
        _append_unique(reasons, expense_title)

    for component in transaction.get("components") or ():
        cheque_number = component.get("cheque_number_snapshot")
        if cheque_number:
            bank = _detail_text(component.get("bank_name_snapshot"))
            label = "چک شماره {}".format(_detail_text(cheque_number))
            if bank:
                label += " بانک {}".format(bank)
            _append_unique(references, label)

    description = _detail_text(transaction.get("description"))
    try:
        transaction_amount = abs(int(transaction.get("amount_minor") or 0))
    except (TypeError, ValueError, OverflowError):
        transaction_amount = 0
    return {
        "description": description,
        "parties": parties,
        "documents": documents,
        "reasons": reasons,
        "references": references,
        "transaction_no": _detail_text(transaction.get("transaction_no")),
        "transaction_type": str(transaction.get("transaction_type") or ""),
        "transaction_amount_minor": transaction_amount,
        "component_count": len(transaction.get("components") or ()),
    }


def build_reconciliation_description(ledger_row, cash_transaction=None, cheque=None,
                                      linked_transaction=None, currency_title=""):
    """Build a factual, human-readable history line for a matched bank movement.

    This is a presentation snapshot for the reconciliation result/session only.
    It never edits the original immutable receipt, payment, cheque or journal.
    """
    ledger_row = dict(ledger_row or {})
    cash_transaction = dict(cash_transaction or {})
    cheque = dict(cheque or {})
    linked_transaction = dict(linked_transaction or {})

    try:
        amount = abs(int(ledger_row.get("amount_minor") or 0))
    except (TypeError, ValueError, OverflowError):
        amount = 0
    amount_text = to_persian_digits("{:,}".format(amount).replace(",", "٬"))
    currency = _detail_text(currency_title)
    money = rtl_money_text(amount_text, currency) if amount_text else ""

    source_type = str(ledger_row.get("source_type") or "")
    source_module = str(ledger_row.get("source_module") or "")
    direction = str(ledger_row.get("direction") or "")
    inflow = direction == "inflow"
    verb = "دریافت" if inflow else "پرداخت"

    # Cheque settlement journals point to the cheque register rather than to
    # the original receipt/payment voucher. Follow the immutable cheque link
    # to recover the original invoice allocations and counterparty.
    is_cheque_settlement = source_module == "cheques" or source_type in (
        "cheque_bank_collection", "cheque_cash_collection", "cheque_issued_pass")
    context_transaction = linked_transaction if is_cheque_settlement and linked_transaction else cash_transaction
    # For a composite receipt/payment, the bank statement row belongs to one
    # specific ledger-account component. Do not copy cheque numbers from a
    # different tender component into the description of this bank movement.
    # Keep allocations/party/document context from the full voucher, while
    # restricting only component-level references to the matching ledger line.
    description_transaction = dict(context_transaction)
    target_ledger_account = str(ledger_row.get("ledger_account_id") or "").strip()
    if not is_cheque_settlement and target_ledger_account:
        all_components = [dict(item or {}) for item in context_transaction.get("components") or ()]
        scoped_components = [item for item in all_components
                             if str(item.get("ledger_account_id") or "").strip() == target_ledger_account]
        if scoped_components:
            description_transaction["components"] = scoped_components
    context = _transaction_context(description_transaction)
    voucher_amount = int(context.get("transaction_amount_minor") or 0)
    movement_is_partial = bool(voucher_amount and amount and voucher_amount != amount)
    voucher_has_multiple_components = int(context.get("component_count") or 0) > 1
    allocation_scope_is_voucher = movement_is_partial or voucher_has_multiple_components

    if is_cheque_settlement:
        cheque_number = _detail_text(cheque.get("cheque_number") or
                                     ledger_row.get("source_document_no_snapshot"))
        cheque_direction = str(cheque.get("direction") or ("received" if inflow else "issued"))
        bank_name = _detail_text(cheque.get("bank_name"))
        if source_type == "cheque_bank_collection":
            headline = "وصول چک بانکی شماره {}".format(cheque_number or "—")
        elif source_type == "cheque_cash_collection":
            headline = "وصول نقدی چک شماره {}".format(cheque_number or "—")
        elif source_type == "cheque_issued_pass":
            headline = "پاس شدن چک پرداختی شماره {}".format(cheque_number or "—")
        elif source_type == "cheque_return_received":
            headline = "برگشت چک دریافتی شماره {}".format(cheque_number or "—")
        elif source_type == "cheque_return_issued":
            headline = "برگشت چک پرداختی شماره {}".format(cheque_number or "—")
        elif source_type.startswith("cheque_return_"):
            headline = "برگشت چک شماره {}".format(cheque_number or "—")
        else:
            headline = "عملیات چک شماره {}".format(cheque_number or "—")
        pieces = [money, headline]
        if bank_name:
            pieces.append("بانک {}".format(bank_name))
        parties = list(context["parties"])
        _append_unique(parties, cheque.get("party_name_snapshot"))
        if parties:
            party = parties[0]
            if cheque_direction == "received":
                pieces.append("بابت طلب از {}".format(party))
            else:
                pieces.append("بابت بدهی به {}".format(party))
        if allocation_scope_is_voucher and context.get("transaction_no"):
            voucher_label = "دریافت" if context.get("transaction_type") == "receipt" else "پرداخت"
            pieces.append("مرتبط با سند {} شماره {}".format(voucher_label, context["transaction_no"]))
        # If the original voucher has an explicit purpose, preserve it, but do
        # not repeat a generic description such as "دریافت" or "پرداخت وجه".
        reason = context.get("description") or ""
        generic = {"دریافت", "دریافت وجه", "پرداخت", "پرداخت وجه", "چک دریافتی", "چک پرداختی",
                   "طلب", "بدهی", "تسویه طلب", "تسویه بدهی"}
        for prefix in ("دریافت وجه بابت ", "دریافت بابت ", "پرداخت وجه بابت ",
                       "پرداخت بابت ", "دریافت وجه ", "دریافت ", "پرداخت وجه ", "پرداخت "):
            if reason.startswith(prefix):
                reason = reason[len(prefix):].strip()
                break
        if reason and reason.casefold() not in {item.casefold() for item in generic}:
            if reason not in pieces:
                pieces.append("شرح سند: {}".format(reason))
        if allocation_scope_is_voucher and context["documents"]:
            pieces.append("تخصیص‌های کل سند: {}".format("، ".join(context["documents"])))
        else:
            for document in context["documents"]:
                pieces.append(document)
        for reference in context["references"]:
            if cheque_number and cheque_number in reference:
                continue
            pieces.append(reference)
        # Only use a bank reference explicitly stored in the cheque pass event;
        # the ledger's fallback journal/document number is not a bank reference.
        cheque_reference = _detail_text(cheque.get("bank_reference_snapshot"))
        if cheque_reference and cheque_reference != cheque_number:
            pieces.append("شماره پیگیری بانک {}".format(cheque_reference))
        settlement_note = _detail_text(cheque.get("settlement_note_snapshot"))
        if settlement_note:
            note_label = "توضیح پاس شدن" if source_type == "cheque_issued_pass" else "توضیح وصول"
            pieces.append("{}: {}".format(note_label, settlement_note))
        return " / ".join(_detail_text(item) for item in pieces if _detail_text(item))

    transaction_type = str(context_transaction.get("transaction_type") or "")
    if transaction_type == "receipt":
        verb = "دریافت"
    elif transaction_type == "payment":
        verb = "پرداخت"

    reason = context.get("description") or ""
    generic_reasons = {"دریافت", "دریافت وجه", "پرداخت", "پرداخت وجه", "واریز", "برداشت"}
    if reason.casefold() in generic_reasons:
        reason = ""
    counterpart_descriptions = []
    for line in ledger_row.get("counterpart_lines") or ():
        _append_unique(context["parties"], line.get("party_name_snapshot"))
        _append_unique(counterpart_descriptions, line.get("line_description"))
    if not reason and counterpart_descriptions:
        reason = "؛ ".join(counterpart_descriptions)
    for prefix in ("دریافت وجه بابت ", "دریافت بابت ", "دریافت وجه ", "دریافت ",
                   "پرداخت وجه بابت ", "پرداخت بابت ", "پرداخت وجه ", "پرداخت "):
        if reason.startswith(prefix):
            reason = reason[len(prefix):].strip()
            break
    if not reason and context.get("reasons"):
        reason = "، ".join(context["reasons"])
    if not reason and context.get("documents"):
        allocation_kinds = {str(item.get("allocation_type") or "")
                            for item in context_transaction.get("allocations") or ()}
        if "sales_invoice" in allocation_kinds:
            reason = "تسویه فاکتور فروش"
        elif "purchase_invoice" in allocation_kinds:
            reason = "تسویه فاکتور خرید"
        elif "cargo_owner_balance" in allocation_kinds:
            reason = "تسویه طلب صاحب بار"

    pieces = [money, verb + (" بابت " + reason if reason else "")]
    if context.get("parties"):
        pieces.append(context["parties"][0])
    if allocation_scope_is_voucher and context.get("transaction_no"):
        voucher_label = "دریافت" if context.get("transaction_type") == "receipt" else "پرداخت"
        pieces.append("مرتبط با سند {} شماره {}".format(voucher_label, context["transaction_no"]))
    if allocation_scope_is_voucher and context["documents"]:
        pieces.append("تخصیص‌های کل سند: {}".format("، ".join(context["documents"])))
    else:
        for document in context["documents"]:
            pieces.append(document)
    for reference in context["references"]:
        pieces.append(reference)

    if not reason and not context.get("description") and not context.get("documents") and not context.get("references"):
        fallback = (_detail_text(ledger_row.get("description")) or
                    _detail_text(ledger_row.get("line_description")) or
                    _detail_text(ledger_row.get("journal_description")))
        if fallback and fallback.casefold() not in generic_reasons:
            pieces[1] = verb + " بابت " + fallback
    return " / ".join(_detail_text(item) for item in pieces if _detail_text(item))

def reconcile_statement(bank_rows, ledger_rows):
    """Match by date, amount and direction; prefer exact reference when supplied."""
    remaining = list(ledger_rows or ())
    results = []
    for bank_row in bank_rows or ():
        candidates = [item for item in remaining
                      if str(item.get("date") or "") == str(bank_row.get("date") or "")
                      and int(item.get("amount_minor") or 0) == int(bank_row.get("amount_minor") or 0)
                      and str(item.get("direction") or "") == str(bank_row.get("direction") or "")]
        ref = str(bank_row.get("reference") or "").strip()
        if ref:
            exact = [item for item in candidates if ref.casefold() in str(item.get("reference") or "").casefold()]
            if exact:
                candidates = exact
        # Do not silently select the first of several equally valid rows.
        # Duplicate same-day/same-amount movements need a human decision.
        if len(candidates) == 1:
            matched = candidates[0]
            remaining.remove(matched)
            results.append({"status": "matched", "bank": bank_row, "ledger": matched})
        elif len(candidates) > 1:
            results.append({"status": "review", "bank": bank_row,
                            "ledger": None, "candidate_count": len(candidates)})
        else:
            results.append({"status": "bank_only", "bank": bank_row, "ledger": None})
    for item in remaining:
        results.append({"status": "ledger_only", "bank": None, "ledger": item})
    return results


def manually_match(results, bank_result_index, ledger_result_index):
    """Join one bank-only row with one ledger-only row after exact key validation."""
    rows = list(results or ())
    try:
        bank_item = rows[int(bank_result_index)]
        ledger_item = rows[int(ledger_result_index)]
    except (IndexError, TypeError, ValueError):
        raise ValueError("دو ردیف معتبر برای تطبیق دستی انتخاب کنید.")
    if bank_item.get("status") not in ("bank_only", "review") or ledger_item.get("status") != "ledger_only":
        if ledger_item.get("status") in ("bank_only", "review") and bank_item.get("status") == "ledger_only":
            bank_item, ledger_item = ledger_item, bank_item
        else:
            raise ValueError("برای تطبیق دستی باید یک ردیف بانک (فقط بانک یا نیازمند بررسی) و یک ردیف فقط در نرم‌افزار انتخاب شود.")
    bank_row = bank_item.get("bank") or {}
    ledger_row = ledger_item.get("ledger") or {}
    keys = ("date", "amount_minor", "direction")
    if any(str(bank_row.get(key)) != str(ledger_row.get(key)) for key in keys):
        raise ValueError("تطبیق دستی فقط برای تاریخ، مبلغ و جهت کاملاً یکسان مجاز است.")
    merged = {"status": "matched_manual", "bank": bank_row, "ledger": ledger_row,
              "manual_reviewed_at": _utc_timestamp_z()}
    low, high = sorted((int(bank_result_index), int(ledger_result_index)))
    rows[high] = merged
    rows.pop(low)
    return rows


def _utc_timestamp_z():
    """Return an ISO-8601 UTC timestamp compatible with Python 3.8+."""
    return datetime.datetime.now(datetime.timezone.utc).replace(
        microsecond=0).isoformat().replace("+00:00", "Z")


def _session_store_path(database_path):
    database_path = str(database_path or "")
    if not database_path or database_path == ":memory:":
        return ""
    return os.path.join(os.path.dirname(os.path.abspath(database_path)), "attachments",
                        "bank_reconciliation_sessions.json")


def _safe_reconciliation_statement_metadata(statement_metadata):
    """Persist report metadata only; account numbers and IBANs are excluded."""
    source = dict(statement_metadata or {})
    allowed = (
        "account_title", "bank_name", "file_name", "file_names", "source_files", "imported_file_count",
        "file_scopes", "statement_period_start", "statement_period_end",
        "transaction_filter_text", "transaction_direction_filter", "amount_currency_code",
        "application_currency_code", "amount_column_map", "header_row", "imported_row_count",
        "imported_inflow_count", "imported_outflow_count", "imported_inflow_total",
        "imported_outflow_total", "converted_inflow_total", "converted_outflow_total",
        "unconvertible_amount_count", "scope_start_date", "scope_end_date", "scope_source",
        "direction_filter_warning",
    )
    result = {}
    for key in allowed:
        value = source.get(key)
        if isinstance(value, dict):
            result[key] = {str(k): str(v) for k, v in value.items()}
        elif value is not None:
            result[key] = value
    return result


def _latest_reconciliation_result_path(database_path):
    """Path for the one current result snapshot, separate from the accounting database."""
    database_path = str(database_path or "")
    if not database_path or database_path == ":memory:":
        return ""
    return os.path.join(os.path.dirname(os.path.abspath(database_path)), "attachments",
                        "bank_reconciliation_last_result.json")


def save_latest_reconciliation_result(database_path, account_id, file_name, results,
                                      statement_metadata=None, user_decisions=None):
    """Atomically store only the latest result (not a user-managed session history)."""
    path = _latest_reconciliation_result_path(database_path)
    if not path:
        raise ValueError("ذخیره آخرین نتیجه برای پایگاه داده موقت نمی‌شود.")
    result = {
        "account_id": str(account_id or ""),
        "file_name": os.path.basename(str(file_name or "")),
        "saved_at": _utc_timestamp_z(),
        "results": list(results or ()),
        "statement_metadata": _safe_reconciliation_statement_metadata(statement_metadata),
        "user_decisions": {
            str(key): str(value) for key, value in (user_decisions or {}).items()
            if str(key).isdigit() and value in ("مرتبط", "نامرتبط", "نیازمند پیگیری")
        },
    }
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".bank-reconciliation-last-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return path


def load_latest_reconciliation_result(database_path):
    """Read the single latest result; transparently fall back to Stage150 history."""
    path = _latest_reconciliation_result_path(database_path)
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                result = json.load(handle)
        except (ValueError, OSError):
            result = None
        if isinstance(result, dict) and isinstance(result.get("results"), list) and result.get("results"):
            return result
    # One-time compatibility path for data already created by versions <= 0.16.80.
    return load_latest_reconciliation_session(database_path)


def save_reconciliation_session(database_path, account_id, file_name, results, statement_metadata=None,
                                 user_decisions=None):
    """Persist the latest reconciliation session beside (not inside) the DB."""
    path = _session_store_path(database_path)
    if not path:
        raise ValueError("ذخیرهٔ جلسهٔ تطبیق برای پایگاه دادهٔ موقت نمی‌شود.")
    try:
        existing = json.loads(open(path, "r", encoding="utf-8").read()) if os.path.exists(path) else []
    except (ValueError, OSError):
        existing = []
    if not isinstance(existing, list):
        existing = []
    session = {
        "account_id": str(account_id or ""),
        "file_name": os.path.basename(str(file_name or "")),
        "saved_at": _utc_timestamp_z(),
        "results": list(results or ()),
        "statement_metadata": _safe_reconciliation_statement_metadata(statement_metadata),
        "user_decisions": {
            str(key): str(value) for key, value in (user_decisions or {}).items()
            if str(key).isdigit() and value in ("مرتبط", "نامرتبط", "نیازمند پیگیری")
        },
    }
    existing = [item for item in existing if str(item.get("account_id") or "") != session["account_id"]]
    existing.append(session)
    existing = existing[-20:]
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".bank-reconciliation-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(existing, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return path


def load_reconciliation_session(database_path, account_id):
    """Load the latest saved session for the selected bank account."""
    path = _session_store_path(database_path)
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            sessions = json.load(handle)
    except (ValueError, OSError):
        return None
    for session in reversed(sessions if isinstance(sessions, list) else []):
        if str(session.get("account_id") or "") == str(account_id or ""):
            return session
    return None


def load_latest_reconciliation_session(database_path):
    """Return the most recently saved reconciliation session across bank accounts."""
    path = _session_store_path(database_path)
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            sessions = json.load(handle)
    except (ValueError, OSError):
        return None
    valid = [item for item in (sessions if isinstance(sessions, list) else ())
             if isinstance(item, dict) and item.get("results")]
    if not valid:
        return None
    # ISO-8601 UTC timestamps sort lexically; old records without a timestamp
    # remain recoverable but rank behind fully timestamped sessions.
    _latest_index, latest = max(
        enumerate(valid),
        key=lambda pair: (str(pair[1].get("saved_at") or ""), pair[0]),
    )
    return latest
