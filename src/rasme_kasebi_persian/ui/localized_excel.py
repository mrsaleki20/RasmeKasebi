"""Language-aware XLSX exports with unchanged business data rows.

The shared writer already localizes worksheet titles, column headers and footers
through the approved display-language layer. These thin UI adapters provide one
stable import path for single- and multi-sheet exports; rows are passed through
unchanged and are never translated.
"""
from rasme_shared_core.xlsx_writer import (
    write_xlsx as _write_xlsx,
    write_xlsx_multi as _write_xlsx_multi,
)


def write_xlsx(path, title, headers, rows, palette, footer_text=""):
    return _write_xlsx(
        path, title, headers, rows, palette, footer_text=footer_text,
    )


def write_xlsx_multi(path, sheets, palette, footer_text=""):
    return _write_xlsx_multi(
        path, sheets, palette, footer_text=footer_text,
    )
