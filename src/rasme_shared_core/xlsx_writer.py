"""Minimal, dependency-free XLSX writer for legacy/offline Windows installs.

The generated workbook is a normal Office Open XML spreadsheet. It uses inline
strings so no shared-string table is required and keeps RTL, fonts, borders,
header fills, alternating rows, freeze panes and print footer in the workbook.
"""
import os
import re
import zipfile
from xml.sax.saxutils import escape


def _xml_text(value):
    raw = str(value if value is not None else "")
    # Strip XML 1.0 control characters while retaining tab/newline/CR.
    raw = "".join(
        char for char in raw
        if char in "\t\n\r" or (ord(char) >= 0x20 and not 0xD800 <= ord(char) <= 0xDFFF)
    )
    return escape(raw)


def _column_name(index):
    """Convert a 1-based column number to the Excel A1 column name."""
    result = ""
    number = int(index)
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _clean_sheet_name(name):
    value = re.sub(r"[\\/*?:\[\]]", "_", str(name or "Sheet1")).strip("'")
    return (value or "Sheet1")[:31]


def _hex_color(value, fallback):
    text = str(value or fallback).strip().lstrip("#").upper()
    if len(text) != 6 or any(char not in "0123456789ABCDEF" for char in text):
        text = fallback
    return text


def _cell_xml(reference, value, style_id):
    text = _xml_text(value)
    preserve = ' xml:space="preserve"' if text.startswith(" ") or text.endswith(" ") else ""
    return '<c r="{}" s="{}" t="inlineStr"><is><t{}>{}</t></is></c>'.format(
        reference, style_id, preserve, text
    )


def _display_caption(value):
    """Translate static report labels at export time, never business-row values."""
    try:
        from rasme_kasebi_persian.ui.language_style import translate_caption
        return translate_caption(value)
    except Exception:
        return str(value if value is not None else "")


def write_xlsx(path, sheet_title, headers, data_rows, palette, footer_text=""):
    """Write one formatted, RTL worksheet using only Python's standard library."""
    headers = tuple(_display_caption(value) for value in (headers or ()))
    sheet_title = _display_caption(sheet_title)
    footer_text = _display_caption(footer_text) if footer_text else footer_text
    if not headers:
        raise ValueError("At least one column header is required.")
    rows = [tuple(row) for row in (data_rows or ())]
    width = len(headers)
    for row in rows:
        if len(row) != width:
            raise ValueError("Every spreadsheet row must have the same number of columns as the header.")

    navy = _hex_color(palette.get("navy"), "17365D")
    border = _hex_color(palette.get("border"), "CBD5E1")
    text = _hex_color(palette.get("text"), "263445")
    alternate = _hex_color(palette.get("row_alt"), "F2F6FA")
    title = _clean_sheet_name(sheet_title)
    last_col = _column_name(width)
    last_row = len(rows) + 1

    # Measure content without relying on third-party spreadsheet libraries.
    column_widths = []
    for index, header in enumerate(headers):
        longest = len(str(header or ""))
        for row in rows:
            longest = max(longest, len(str(row[index] if row[index] is not None else "")))
        column_widths.append(min(42, max(12, longest + 3)))

    column_xml = "".join(
        '<col min="{0}" max="{0}" width="{1}" customWidth="1"/>'.format(i, width_value)
        for i, width_value in enumerate(column_widths, 1)
    )
    sheet_rows = []
    header_cells = "".join(
        _cell_xml("{}1".format(_column_name(index)), value, 1)
        for index, value in enumerate(headers, 1)
    )
    sheet_rows.append('<row r="1" ht="28" customHeight="1">{}</row>'.format(header_cells))
    for row_index, values in enumerate(rows, 2):
        style_id = 3 if row_index % 2 == 0 else 2
        cells = "".join(
            _cell_xml("{}{}".format(_column_name(column_index), row_index), value, style_id)
            for column_index, value in enumerate(values, 1)
        )
        sheet_rows.append('<row r="{}" ht="24" customHeight="1">{}</row>'.format(row_index, cells))

    footer = _xml_text(footer_text)
    if footer:
        footer_xml = '<oddFooter>&amp;C{}</oddFooter>'.format(footer)
        header_footer = '<headerFooter differentOddEven="0" differentFirst="0">{}</headerFooter>'.format(footer_xml)
    else:
        header_footer = ""

    worksheet_xml = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheetPr><pageSetUpPr fitToPage="1" autoPageBreaks="0"/></sheetPr>
  <dimension ref="A1:{last_col}{last_row}"/>
  <sheetViews><sheetView showGridLines="0" rightToLeft="1" workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/><selection pane="bottomLeft" activeCell="A2" sqref="A2"/></sheetView></sheetViews>
  <sheetFormatPr defaultRowHeight="20"/>
  <cols>{column_xml}</cols>
  <sheetData>{sheet_rows}</sheetData>
  <autoFilter ref="A1:{last_col}{last_row}"/>
  <pageMargins left="0.25" right="0.25" top="0.5" bottom="0.5" header="0.2" footer="0.25"/>
  <pageSetup paperSize="9" orientation="landscape" fitToWidth="1" fitToHeight="0"/>
  {header_footer}
</worksheet>'''.format(
        last_col=last_col, last_row=last_row, column_xml=column_xml,
        sheet_rows="".join(sheet_rows), header_footer=header_footer,
    )

    styles_xml = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <fonts count="2">
    <font><sz val="10"/><color rgb="FF{txt}"/><name val="Vazirmatn"/><family val="2"/></font>
    <font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Vazirmatn"/><family val="2"/></font>
  </fonts>
  <fills count="4">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF{navy}"/><bgColor indexed="64"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF{alternate}"/><bgColor indexed="64"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border><left style="thin"><color rgb="FF{border}"/></left><right style="thin"><color rgb="FF{border}"/></right><top style="thin"><color rgb="FF{border}"/></top><bottom style="thin"><color rgb="FF{border}"/></bottom><diagonal/></border>
  </borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="4">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyAlignment="1"><alignment horizontal="right" vertical="center" wrapText="1" readingOrder="2"/></xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyAlignment="1"><alignment horizontal="right" vertical="center" wrapText="1" readingOrder="2"/></xf>
    <xf numFmtId="0" fontId="0" fillId="3" borderId="1" xfId="0" applyAlignment="1"><alignment horizontal="right" vertical="center" wrapText="1" readingOrder="2"/></xf>
  </cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>'''.format(navy=navy, alternate=alternate, border=border, txt=text)

    workbook_xml = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <bookViews><workbookView xWindow="0" yWindow="0" windowWidth="24000" windowHeight="12000" activeTab="0"/></bookViews>
  <sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets>
  <calcPr calcId="191029"/>
</workbook>'''.format(sheet_name=_xml_text(title))

    content_types = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>'''
    root_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>'''
    workbook_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>'''

    path = os.fspath(path)
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook_xml)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/worksheets/sheet1.xml", worksheet_xml)
        archive.writestr("xl/styles.xml", styles_xml)
    return path


def write_xlsx_multi(path, sheets, palette, footer_text=""):
    """Write multiple formatted, RTL worksheets without external dependencies.

    ``sheets`` is an iterable of dictionaries containing ``title``, ``headers``,
    ``rows`` and optional ``footer_text``. Every sheet is validated before the
    destination file is opened so a malformed second sheet cannot truncate an
    existing workbook.
    """
    sheet_specs = []
    for spec in (sheets or ()):
        spec = dict(spec or {})
        headers = tuple(_display_caption(value) for value in (spec.get("headers") or ()))
        if not headers:
            raise ValueError("At least one column header is required for every worksheet.")
        rows = [tuple(row) for row in (spec.get("rows") or ())]
        width = len(headers)
        for row in rows:
            if len(row) != width:
                raise ValueError("Every spreadsheet row must have the same number of columns as the header.")
        sheet_specs.append({
            "title": _clean_sheet_name(_display_caption(spec.get("title") or "Sheet{}".format(len(sheet_specs) + 1))),
            "headers": headers,
            "rows": rows,
            "footer": _display_caption(spec.get("footer_text", footer_text)) if spec.get("footer_text", footer_text) else "",
        })
    if not sheet_specs:
        raise ValueError("At least one worksheet is required.")

    navy = _hex_color(palette.get("navy"), "17365D")
    border = _hex_color(palette.get("border"), "CBD5E1")
    text_color = _hex_color(palette.get("text"), "263445")
    alternate = _hex_color(palette.get("row_alt"), "F2F6FA")
    worksheet_xmls = []
    content_overrides = []
    sheet_links = []
    sheet_defs = []
    for sheet_index, spec in enumerate(sheet_specs, 1):
        headers, rows = spec["headers"], spec["rows"]
        width = len(headers)
        last_col = _column_name(width)
        last_row = len(rows) + 1
        column_widths = []
        for col_index, header in enumerate(headers):
            longest = len(str(header or ""))
            for row in rows:
                longest = max(longest, len(str(row[col_index] if row[col_index] is not None else "")))
            column_widths.append(min(42, max(12, longest + 3)))
        column_xml = "".join(
            '<col min="{0}" max="{0}" width="{1}" customWidth="1"/>'.format(i, col_width)
            for i, col_width in enumerate(column_widths, 1)
        )
        xml_rows = []
        header_cells = "".join(
            _cell_xml("{}1".format(_column_name(index)), value, 1)
            for index, value in enumerate(headers, 1)
        )
        xml_rows.append('<row r="1" ht="28" customHeight="1">{}</row>'.format(header_cells))
        for row_index, values in enumerate(rows, 2):
            style_id = 3 if row_index % 2 == 0 else 2
            cells = "".join(
                _cell_xml("{}{}".format(_column_name(column_index), row_index), value, style_id)
                for column_index, value in enumerate(values, 1)
            )
            xml_rows.append('<row r="{}" ht="24" customHeight="1">{}</row>'.format(row_index, cells))
        footer = _xml_text(spec.get("footer") or "")
        header_footer = ('<headerFooter differentOddEven="0" differentFirst="0">'
                         '<oddFooter>&amp;C{}</oddFooter></headerFooter>'.format(footer)) if footer else ""
        worksheet_xml = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheetPr><pageSetUpPr fitToPage="1" autoPageBreaks="0"/></sheetPr>
  <dimension ref="A1:{last_col}{last_row}"/>
  <sheetViews><sheetView showGridLines="0" rightToLeft="1" workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/><selection pane="bottomLeft" activeCell="A2" sqref="A2"/></sheetView></sheetViews>
  <sheetFormatPr defaultRowHeight="20"/>
  <cols>{column_xml}</cols>
  <sheetData>{sheet_rows}</sheetData>
  <autoFilter ref="A1:{last_col}{last_row}"/>
  <pageMargins left="0.25" right="0.25" top="0.5" bottom="0.5" header="0.2" footer="0.25"/>
  <pageSetup paperSize="9" orientation="landscape" fitToWidth="1" fitToHeight="0"/>
  {header_footer}
</worksheet>'''.format(
            last_col=last_col, last_row=last_row, column_xml=column_xml,
            sheet_rows="".join(xml_rows), header_footer=header_footer,
        )
        worksheet_xmls.append(("xl/worksheets/sheet{}.xml".format(sheet_index), worksheet_xml))
        content_overrides.append(
            '<Override PartName="/xl/worksheets/sheet{}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'.format(sheet_index)
        )
        sheet_links.append('<sheet name="{}" sheetId="{}" r:id="rId{}"/>'.format(
            _xml_text(spec["title"]), sheet_index, sheet_index))
        sheet_defs.append('<Relationship Id="rId{}" '
                          'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                          'Target="worksheets/sheet{}.xml"/>'.format(sheet_index, sheet_index))

    styles_xml = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <fonts count="2"><font><sz val="10"/><color rgb="FF{txt}"/><name val="Vazirmatn"/><family val="2"/></font><font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Vazirmatn"/><family val="2"/></font></fonts>
  <fills count="4"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF{navy}"/><bgColor indexed="64"/></patternFill></fill><fill><patternFill patternType="solid"><fgColor rgb="FF{alternate}"/><bgColor indexed="64"/></patternFill></fill></fills>
  <borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border><border><left style="thin"><color rgb="FF{border}"/></left><right style="thin"><color rgb="FF{border}"/></right><top style="thin"><color rgb="FF{border}"/></top><bottom style="thin"><color rgb="FF{border}"/></bottom><diagonal/></border></borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyAlignment="1"><alignment horizontal="right" vertical="center" wrapText="1" readingOrder="2"/></xf><xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyAlignment="1"><alignment horizontal="right" vertical="center" wrapText="1" readingOrder="2"/></xf><xf numFmtId="0" fontId="0" fillId="3" borderId="1" xfId="0" applyAlignment="1"><alignment horizontal="right" vertical="center" wrapText="1" readingOrder="2"/></xf></cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>'''.format(navy=navy, alternate=alternate, border=border, txt=text_color)
    workbook_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<bookViews><workbookView xWindow="0" yWindow="0" windowWidth="24000" windowHeight="12000" activeTab="0"/></bookViews>'
        '<sheets>{}</sheets><calcPr calcId="191029"/></workbook>').format("".join(sheet_links))
    content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        + "".join(content_overrides) +
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    workbook_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(sheet_defs) +
        '<Relationship Id="rId{}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>'.format(len(sheet_specs) + 1))

    path = os.fspath(path)
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook_xml)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/styles.xml", styles_xml)
        for archive_name, worksheet in worksheet_xmls:
            archive.writestr(archive_name, worksheet)
    return path
