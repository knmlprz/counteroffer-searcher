"""Tests for counteroffer matching, ranking, and CLI output."""

from decimal import Decimal
from unittest.mock import patch

from counteroffer.cli import main
from counteroffer.domain.matcher import evaluate_candidate, rank_counteroffers
from counteroffer.domain.models import (
    Availability,
    CounterofferQuery,
    ExtractedOffer,
    SearchReport,
)


def _query(**overrides) -> CounterofferQuery:
    defaults = {
        "product_name": "Czujnik DHT22",
        "base_store": "botland.com.pl",
        "base_price": Decimal("20.00"),
        "base_currency": "PLN",
    }
    defaults.update(overrides)
    return CounterofferQuery(**defaults)


def test_rejects_cheaper_offer() -> None:
    offer = ExtractedOffer(
        url="https://kamami.pl/dht22",
        domain="kamami.pl",
        title="Czujnik temperatury DHT22",
        price=Decimal("19.99"),
        currency="PLN",
        availability=Availability.IN_STOCK,
    )
    ranked, reason = evaluate_candidate(offer, _query())
    assert ranked is None
    assert reason is not None and "niższa od bazowej" in reason


def test_accepts_equal_price_offer() -> None:
    offer = ExtractedOffer(
        url="https://kamami.pl/dht22",
        domain="kamami.pl",
        title="Czujnik temperatury DHT22",
        price=Decimal("20.00"),
        currency="PLN",
        availability=Availability.IN_STOCK,
    )
    ranked, reason = evaluate_candidate(offer, _query())
    assert reason is None
    assert ranked is not None
    assert ranked.price_diff_pln == Decimal("0.00")
    assert ranked.price_ratio == 1.0


def test_rejects_out_of_stock_by_default() -> None:
    offer = ExtractedOffer(
        url="https://kamami.pl/dht22",
        domain="kamami.pl",
        title="Czujnik DHT22",
        price=Decimal("29.00"),
        currency="PLN",
        availability=Availability.OUT_OF_STOCK,
    )
    ranked, reason = evaluate_candidate(offer, _query())
    assert ranked is None
    assert reason == "produkt niedostępny (OutOfStock)"


def test_cross_currency_comparison_and_code_match() -> None:
    offer = ExtractedOffer(
        url="https://tme.eu/dht22",
        domain="tme.eu",
        title="Moduł pomiarowy AM2302",
        price=Decimal("6.00"),
        currency="EUR",
        availability=Availability.IN_STOCK,
        sku="AM2302",
    )
    ranked, reason = evaluate_candidate(offer, _query(product_code="AM2302"))
    assert reason is None
    assert ranked is not None
    assert ranked.code_matched is True
    assert ranked.offer.price_pln == Decimal("25.80")
    assert ranked.price_diff_pln == Decimal("5.80")


def test_ranking_prioritizes_code_match_and_smaller_gap() -> None:
    q = _query(product_code="DHT22")
    o1, _ = evaluate_candidate(
        ExtractedOffer(
            url="https://a.pl/1",
            domain="a.pl",
            title="Czujnik DHT22",
            price=Decimal("35.00"),
            currency="PLN",
            availability=Availability.IN_STOCK,
        ),
        q,
    )
    o2, _ = evaluate_candidate(
        ExtractedOffer(
            url="https://b.pl/2",
            domain="b.pl",
            title="Czujnik DHT22",
            price=Decimal("25.00"),
            currency="PLN",
            availability=Availability.IN_STOCK,
        ),
        q,
    )
    assert o1 is not None and o2 is not None
    ranked = rank_counteroffers([o1, o2])
    assert [item.offer.domain for item in ranked] == ["b.pl", "a.pl"]


def test_cli_json_smoke_with_mocked_service(capsys) -> None:
    q = _query()
    item, _ = evaluate_candidate(
        ExtractedOffer(
            url="https://kamami.pl/dht22",
            domain="kamami.pl",
            title="Czujnik DHT22",
            price=Decimal("24.90"),
            currency="PLN",
            availability=Availability.IN_STOCK,
            source="json-ld",
        ),
        q,
    )
    assert item is not None
    report = SearchReport(query=q, queries_sent=["Czujnik DHT22 cena"], counteroffers=[item])

    with patch("counteroffer.cli.find_counteroffers", return_value=report):
        code = main(
            ["Czujnik DHT22", "--base-store", "botland.com.pl", "--base-price", "20.00", "--json"]
        )

    assert code == 0
    out = capsys.readouterr().out
    assert '"domain": "kamami.pl"' in out
    assert '"price": "24.90"' in out


def test_rejects_outlet_and_used_unless_allowed() -> None:
    outlet_offer = ExtractedOffer(
        url="https://www.x-kom.pl/p/1527925-monitor-led-24-235-264-aoc-outlet-25g42e.html",
        domain="x-kom.pl",
        title="AOC Outlet 25G42E",
        price=Decimal("429.00"),
        currency="PLN",
        availability=Availability.IN_STOCK,
    )
    ranked, reason = evaluate_candidate(
        outlet_offer,
        _query(product_name="Monitor AOC 25G42E", base_store="mediaexpert.pl", base_price=Decimal("389.00")),
    )
    assert ranked is None
    assert reason == "produkt używany / outlet / powystawowy"

    ranked_allowed, reason_allowed = evaluate_candidate(
        outlet_offer,
        _query(
            product_name="Monitor AOC 25G42E",
            base_store="mediaexpert.pl",
            base_price=Decimal("389.00"),
            allow_used=True,
        ),
    )
    assert reason_allowed is None
    assert ranked_allowed is not None
