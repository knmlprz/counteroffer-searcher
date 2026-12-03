"""Tests for SearXNG query construction, caching, tracking cleanup, and pre-filtering."""

from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

from counteroffer.domain.models import CounterofferQuery
from counteroffer.search import DEFAULT_ENGINES, SearxngClient, build_queries


def test_build_queries_quotes_product_code_in_name_or_appends() -> None:
    q_in_name = CounterofferQuery(
        product_name="monitor AOC 25G42E",
        base_store="mediaexpert.pl",
        base_price=Decimal("300.00"),
        product_code="25G42E",
    )
    assert build_queries(q_in_name) == [
        'monitor AOC "25G42E" cena',
        'monitor AOC "25G42E" sklep',
        '"25G42E" sklep',
    ]

    q_separate = CounterofferQuery(
        product_name="Czujnik DHT22",
        base_store="botland.com.pl",
        base_price=Decimal("19.90"),
        product_code="AM2302",
    )
    assert build_queries(q_separate) == [
        'Czujnik DHT22 "AM2302" cena',
        "Czujnik DHT22 sklep",
        '"AM2302" sklep',
    ]

    q_no_code = CounterofferQuery(
        product_name="Czujnik DHT22",
        base_store="botland.com.pl",
        base_price=Decimal("19.90"),
    )
    assert build_queries(q_no_code) == ["Czujnik DHT22 cena", "Czujnik DHT22 sklep"]

    q_ean = CounterofferQuery(
        product_name="Arduino Uno R4 WiFi - ABX00087",
        base_store="kamami.pl",
        base_price=Decimal("118.99"),
        product_code="7630049204591",
    )
    assert build_queries(q_ean) == [
        "Arduino Uno R4 WiFi ABX00087 cena",
        "Arduino Uno R4 WiFi ABX00087 sklep",
        '"7630049204591" sklep',
    ]


def test_gather_hits_deduplicates_tracking_params_and_skips_fallback_when_enough_hits() -> None:
    mock_session = MagicMock()
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "results": [
            {"url": "https://elecena.pl/product/123?msockid=aaa", "title": "Elecena"},
            {"url": "https://www.voltnova.pl/kategoria-produktu/czujniki/", "title": "Kategoria"},
            {"url": "https://elty.pl/pl/c/Czujniki-wilgotnosci/105", "title": "Shoper cat"},
            {"url": "https://deltaterm.pl/info/poradnik-123", "title": "Artykuł"},
            {"url": "https://www.x-kom.pl/p/1527925-monitor-led-24-235-264-aoc-outlet-25g42e.html", "title": "AOC Outlet 25G42E"},
            {"url": "https://botland.com.pl/czujnik-dht22?msockid=111", "title": "Base"},
            {"url": "https://botland.com.pl/czujnik-dht22?msockid=222", "title": "Base dup"},
            {"url": "https://shop1.pl/p/1?msockid=a", "title": "P1"},
            {"url": "https://shop1.pl/p/1?msockid=b", "title": "P1 dup"},
            {"url": "https://shop2.pl/p/2", "title": "P2"},
            {"url": "https://shop3.pl/p/3", "title": "P3"},
            {"url": "https://shop4.pl/p/4", "title": "P4"},
            {"url": "https://shop5.pl/p/5", "title": "P5"},
            {"url": "https://shop6.pl/p/6", "title": "P6"},
            {"url": "https://shop7.pl/p/7", "title": "P7"},
            {"url": "https://shop8.pl/p/8", "title": "P8"},
            {"url": "https://shop9.pl/p/9", "title": "P9"},
            {"url": "https://shop10.pl/p/10", "title": "P10"},
        ],
        "unresponsive_engines": [
            ["duckduckgo", "CAPTCHA"],
            ["google cse", "Suspended: too many requests"],
        ],
    }
    mock_session.get.return_value = mock_response

    client = SearxngClient(session=mock_session)
    query = CounterofferQuery(
        product_name="Czujnik DHT22",
        base_store="botland.com.pl",
        base_price=Decimal("19.90"),
        product_code="AM2302",
    )
    queries_sent, hits, rejected, unresponsive = client.gather_hits(query)

    # Fallback queries must not be called because primary query already found 10 clean hits.
    assert len(queries_sent) == 1
    assert mock_session.get.call_count == 1
    called_params = mock_session.get.call_args.kwargs["params"]
    assert called_params["engines"] == ",".join(DEFAULT_ENGINES)
    assert [h.url for h in hits] == [f"https://shop{i}.pl/p/{i}" for i in range(1, 11)]
    assert unresponsive == [
        ("duckduckgo", "CAPTCHA"),
        ("google cse", "Suspended: too many requests"),
    ]
    # Duplicate base URL with different msockid was deduplicated.
    assert sum(1 for r in rejected if r.domain == "botland.com.pl") == 1
    assert any(r.domain == "x-kom.pl" and r.reason == "oferta outlet / używana" for r in rejected)


def test_gather_hits_runs_fallback_query_when_primary_yields_few_hits() -> None:
    resp1 = MagicMock(status_code=200)
    resp1.json.return_value = {
        "results": [{"url": "https://shop1.pl/p/1", "title": "P1"}],
        "unresponsive_engines": [],
    }
    resp2 = MagicMock(status_code=200)
    resp2.json.return_value = {
        "results": [{"url": "https://shop2.pl/p/2", "title": "P2"}],
        "unresponsive_engines": [],
    }
    resp3 = MagicMock(status_code=200)
    resp3.json.return_value = {
        "results": [{"url": "https://shop3.pl/p/3", "title": "P3"}],
        "unresponsive_engines": [],
    }
    mock_session = MagicMock()
    mock_session.get.side_effect = [resp1, resp2, resp3]

    client = SearxngClient(session=mock_session)
    query = CounterofferQuery(
        product_name="monitor AOC 25G42E",
        base_store="mediaexpert.pl",
        base_price=Decimal("300.00"),
        product_code="25G42E",
    )
    queries_sent, hits, _, _ = client.gather_hits(query)

    assert queries_sent == ['monitor AOC "25G42E" cena', 'monitor AOC "25G42E" sklep', '"25G42E" sklep']
    assert [h.domain for h in hits] == ["shop1.pl", "shop2.pl", "shop3.pl"]


def test_searxng_cache_hits_and_skips_transient_empty_failures(tmp_path: Path) -> None:
    cache_db = tmp_path / "cache.sqlite3"
    ok_resp = MagicMock(status_code=200)
    ok_resp.json.return_value = {
        "results": [{"url": "https://shop1.pl/p/1", "title": "P1"}],
        "unresponsive_engines": [],
    }
    mock_session = MagicMock()
    mock_session.get.return_value = ok_resp

    client = SearxngClient(session=mock_session, cache_path=cache_db, cache_ttl_seconds=1800)
    first = client.search_with_meta("AOC 25G42E cena")
    second = client.search_with_meta("AOC 25G42E cena")
    assert first == second
    assert mock_session.get.call_count == 1

    # Transient empty failure with unresponsive engines must NOT be cached.
    fail_resp = MagicMock(status_code=200)
    fail_resp.json.return_value = {
        "results": [],
        "unresponsive_engines": [["duckduckgo", "CAPTCHA"]],
    }
    mock_session.get.return_value = fail_resp
    client.search_with_meta("failing query")
    client.search_with_meta("failing query")
    assert mock_session.get.call_count == 3
