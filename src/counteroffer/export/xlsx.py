"""Excel (.xlsx) exporter for market research counteroffer listings."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

_CURRENCY_FORMAT = '#,##0.00 "zł"'
_VAT_FORMAT = "0%"

_HEADER_FILL = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
_HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
_SUMMARY_FILL = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
_SUMMARY_FONT = Font(name="Calibri", size=11, bold=True, color="0F172A")
_LINK_FONT = Font(name="Calibri", size=11, color="0369A1", underline="single")
_BODY_FONT = Font(name="Calibri", size=11, color="0F172A")

_THIN_BORDER_SIDE = Side(style="thin", color="CBD5E1")
_DOUBLE_BOTTOM_SIDE = Side(style="double", color="0F172A")
_TOP_DARK_SIDE = Side(style="thin", color="0F172A")

_CELL_BORDER = Border(
    left=_THIN_BORDER_SIDE,
    right=_THIN_BORDER_SIDE,
    top=_THIN_BORDER_SIDE,
    bottom=_THIN_BORDER_SIDE,
)
_SUMMARY_BORDER = Border(
    top=_TOP_DARK_SIDE,
    bottom=_DOUBLE_BOTTOM_SIDE,
    left=_THIN_BORDER_SIDE,
    right=_THIN_BORDER_SIDE,
)

COLUMNS: tuple[str, ...] = (
    "Nazwa",
    "Liczba sztuk",
    "Cena A",
    "iloczyn A",
    "Link A",
    "Cena B",
    "iloczyn B",
    "Link B",
    "netto A",
    "netto B",
    "netto średnia",
    "śr netto iloczyn",
    "VAT",
    "Data sprawdzenia",
)


@dataclass(frozen=True, slots=True)
class ListingExportItem:
    """Single row in a counteroffer procurement listing."""

    name: str
    quantity: Decimal
    price_a: Decimal
    link_a: str
    price_b: Decimal
    link_b: str
    vat_rate: Decimal = Decimal("0.23")
    checked_at: str | None = None


def _is_http_url(value: str) -> bool:
    low = value.strip().lower()
    return low.startswith("http://") or low.startswith("https://")


def _set_text_cell(cell, text: str, *, as_hyperlink: bool = False) -> None:
    cleaned = text.strip()
    cell.value = cleaned
    cell.data_type = "s"
    if as_hyperlink and _is_http_url(cleaned):
        cell.hyperlink = cleaned
        cell.font = _LINK_FONT
    else:
        cell.font = _BODY_FONT


def _number_value(value: Decimal) -> int | float:
    if value == value.to_integral_value():
        return int(value)
    return float(value)


def build_listing_xlsx(
    items: Sequence[ListingExportItem],
    sheet_title: str = "Rozeznanie rynku",
) -> bytes:
    """Build an .xlsx workbook with dynamic Excel formulas and a totals row."""
    if not items:
        raise ValueError("Lista pozycji do eksportu nie może być pusta.")

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title[:31]
    ws.freeze_panes = "A2"

    for col_idx, header in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = _CELL_BORDER
    ws.row_dimensions[1].height = 26

    today_str = date.today().isoformat()

    for offset, item in enumerate(items):
        row = 2 + offset
        checked_str = (item.checked_at or "").strip() or today_str

        c_name = ws.cell(row=row, column=1)
        _set_text_cell(c_name, item.name)
        c_name.alignment = Alignment(vertical="center", wrap_text=True)

        c_qty = ws.cell(row=row, column=2, value=_number_value(item.quantity))
        c_qty.font = _BODY_FONT
        c_qty.number_format = "0" if item.quantity == item.quantity.to_integral_value() else "0.##"
        c_qty.alignment = Alignment(horizontal="right", vertical="center")

        c_price_a = ws.cell(row=row, column=3, value=float(item.price_a))
        c_price_a.font = _BODY_FONT
        c_price_a.number_format = _CURRENCY_FORMAT

        c_prod_a = ws.cell(row=row, column=4, value=f"=C{row}*B{row}")
        c_prod_a.font = _BODY_FONT
        c_prod_a.number_format = _CURRENCY_FORMAT

        c_link_a = ws.cell(row=row, column=5)
        _set_text_cell(c_link_a, item.link_a, as_hyperlink=True)
        c_link_a.alignment = Alignment(vertical="center")

        c_price_b = ws.cell(row=row, column=6, value=float(item.price_b))
        c_price_b.font = _BODY_FONT
        c_price_b.number_format = _CURRENCY_FORMAT

        c_prod_b = ws.cell(row=row, column=7, value=f"=F{row}*B{row}")
        c_prod_b.font = _BODY_FONT
        c_prod_b.number_format = _CURRENCY_FORMAT

        c_link_b = ws.cell(row=row, column=8)
        _set_text_cell(c_link_b, item.link_b, as_hyperlink=True)
        c_link_b.alignment = Alignment(vertical="center")

        c_net_a = ws.cell(row=row, column=9, value=f"=C{row}/(1+M{row})")
        c_net_a.font = _BODY_FONT
        c_net_a.number_format = _CURRENCY_FORMAT

        c_net_b = ws.cell(row=row, column=10, value=f"=F{row}/(1+M{row})")
        c_net_b.font = _BODY_FONT
        c_net_b.number_format = _CURRENCY_FORMAT

        c_net_avg = ws.cell(row=row, column=11, value=f"=AVERAGE(I{row}:J{row})")
        c_net_avg.font = _BODY_FONT
        c_net_avg.number_format = _CURRENCY_FORMAT

        c_net_avg_prod = ws.cell(row=row, column=12, value=f"=K{row}*B{row}")
        c_net_avg_prod.font = _BODY_FONT
        c_net_avg_prod.number_format = _CURRENCY_FORMAT

        c_vat = ws.cell(row=row, column=13, value=float(item.vat_rate))
        c_vat.font = _BODY_FONT
        c_vat.number_format = _VAT_FORMAT
        c_vat.alignment = Alignment(horizontal="right", vertical="center")

        c_date = ws.cell(row=row, column=14)
        _set_text_cell(c_date, checked_str)
        c_date.alignment = Alignment(horizontal="center", vertical="center")

        for col_idx in range(1, len(COLUMNS) + 1):
            ws.cell(row=row, column=col_idx).border = _CELL_BORDER

    last_data_row = 1 + len(items)
    summary_row = last_data_row + 1

    for col_idx in range(1, len(COLUMNS) + 1):
        cell = ws.cell(row=summary_row, column=col_idx)
        cell.fill = _SUMMARY_FILL
        cell.font = _SUMMARY_FONT
        cell.border = _SUMMARY_BORDER

    ws.cell(row=summary_row, column=1, value="SUMA")
    for sum_col in (4, 7, 12):
        col_letter = get_column_letter(sum_col)
        cell = ws.cell(
            row=summary_row,
            column=sum_col,
            value=f"=SUM({col_letter}2:{col_letter}{last_data_row})",
        )
        cell.number_format = _CURRENCY_FORMAT

    ws.auto_filter.ref = f"A1:N{last_data_row}"

    preferred_widths = {
        1: 36,  # Nazwa
        2: 14,  # Liczba sztuk
        3: 14,  # Cena A
        4: 15,  # iloczyn A
        5: 38,  # Link A
        6: 14,  # Cena B
        7: 15,  # iloczyn B
        8: 38,  # Link B
        9: 14,  # netto A
        10: 14,  # netto B
        11: 15,  # netto średnia
        12: 17,  # śr netto iloczyn
        13: 10,  # VAT
        14: 18,  # Data sprawdzenia
    }
    for col_idx, width in preferred_widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
