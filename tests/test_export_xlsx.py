"""Tests for Excel (.xlsx) listing export."""

from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook

from counteroffer.export import ListingExportItem, build_listing_xlsx
from counteroffer.export.xlsx import COLUMNS


def test_build_listing_xlsx_writes_exact_columns_formulas_and_totals() -> None:
    items = [
        ListingExportItem(
            name="Czujnik DHT22",
            quantity=Decimal("3"),
            price_a=Decimal("19.90"),
            link_a="https://botland.com.pl/dht22",
            price_b=Decimal("25.02"),
            link_b="https://elektroweb.pl/dht22",
            vat_rate=Decimal("0.23"),
            checked_at="2026-12-03",
        ),
        ListingExportItem(
            name="=CMD('calc') Zestaw śrub",
            quantity=Decimal("2"),
            price_a=Decimal("10.00"),
            link_a="kamami.pl",
            price_b=Decimal("12.50"),
            link_b="https://gotronik.pl/sruby",
            vat_rate=Decimal("0.08"),
            checked_at="2026-12-03",
        ),
    ]

    raw_bytes = build_listing_xlsx(items)
    wb = load_workbook(BytesIO(raw_bytes), data_only=False)
    ws = wb.active

    assert ws.title == "Rozeznanie rynku"
    assert tuple(ws.cell(row=1, column=i).value for i in range(1, 15)) == COLUMNS

    # Row 2 formulas and values
    assert ws["A2"].value == "Czujnik DHT22"
    assert ws["B2"].value == 3
    assert ws["C2"].value == pytest.approx(19.90)
    assert ws["D2"].value == "=C2*B2"
    assert ws["E2"].value == "https://botland.com.pl/dht22"
    assert ws["E2"].hyperlink is not None
    assert ws["E2"].hyperlink.target == "https://botland.com.pl/dht22"
    assert ws["F2"].value == pytest.approx(25.02)
    assert ws["G2"].value == "=F2*B2"
    assert ws["H2"].value == "https://elektroweb.pl/dht22"
    assert ws["H2"].hyperlink is not None
    assert ws["I2"].value == "=C2/(1+M2)"
    assert ws["J2"].value == "=F2/(1+M2)"
    assert ws["K2"].value == "=AVERAGE(I2:J2)"
    assert ws["L2"].value == "=K2*B2"
    assert ws["M2"].value == pytest.approx(0.23)
    assert ws["M2"].number_format == "0%"
    assert ws["N2"].value == "2026-12-03"

    # Row 3 checks: formula-like text stays string, domain-only link_a has no hyperlink, 8% VAT
    assert ws["A3"].data_type == "s"
    assert ws["A3"].value == "=CMD('calc') Zestaw śrub"
    assert ws["E3"].value == "kamami.pl"
    assert ws["E3"].hyperlink is None
    assert ws["M3"].value == pytest.approx(0.08)

    # Summary row at row 4
    assert ws["A4"].value == "SUMA"
    assert ws["D4"].value == "=SUM(D2:D3)"
    assert ws["G4"].value == "=SUM(G2:G3)"
    assert ws["L4"].value == "=SUM(L2:L3)"


def test_build_listing_xlsx_rejects_empty_items() -> None:
    with pytest.raises(ValueError):
        build_listing_xlsx([])
