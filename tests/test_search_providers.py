"""Tests for Brave Search API, Serper API, and provider selection."""

from decimal import Decimal
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from counteroffer.domain.models import CounterofferQuery, ExtractedOffer, SearchHit
from counteroffer.search import (
    BraveSearchClient,
    SearchError,
    SearxngClient,
    SerperClient,
    SerperShoppingClient,
    create_search_client,
    resolve_provider_name,
)
from counteroffer.service import find_counteroffers, load_env_file


def test_resolve_provider_auto_prefers_serper_then_brave_then_searxng(monkeypatch) -> None:
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    assert resolve_provider_name("auto") == "searxng"

    monkeypatch.setenv("BRAVE_API_KEY", "brave-key")
    assert resolve_provider_name("auto") == "brave"

    monkeypatch.setenv("SERPER_API_KEY", "serper-key")
    assert resolve_provider_name("auto") == "serper"
    assert resolve_provider_name("searxng") == "searxng"


def test_create_search_client_returns_expected_backend(monkeypatch) -> None:
    monkeypatch.setenv("BRAVE_API_KEY", "b-key")
    monkeypatch.setenv("SERPER_API_KEY", "s-key")
    assert isinstance(create_search_client("brave"), BraveSearchClient)
    assert isinstance(create_search_client("serper"), SerperClient)
    assert isinstance(create_search_client("serper-shopping"), SerperShoppingClient)
    assert isinstance(create_search_client("searxng"), SearxngClient)
    with pytest.raises(ValueError):
        create_search_client("unknown")


def test_brave_client_requires_api_key(monkeypatch) -> None:
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    client = BraveSearchClient()
    with pytest.raises(SearchError, match="BRAVE_API_KEY"):
        client.search("Czujnik DHT22 cena")


def test_brave_client_parses_web_results_and_filters_stores() -> None:
    resp = MagicMock(status_code=200)
    resp.json.return_value = {
        "web": {
            "results": [
                {
                    "title": "Allegro DHT22",
                    "url": "https://allegro.pl/oferta/dht22",
                    "description": "Marketplace",
                },
                {
                    "title": "Kamami DHT22",
                    "url": "https://kamami.pl/czujniki/dht22.html?utm_source=brave",
                    "description": "Czujnik",
                },
            ]
        }
    }
    session = MagicMock()
    session.get.return_value = resp

    client = BraveSearchClient(api_key="test-brave-token", session=session)
    query = CounterofferQuery(
        product_name="Czujnik DHT22",
        base_store="botland.com.pl",
        base_price=Decimal("19.90"),
    )
    _, hits, rejected, _ = client.gather_hits(query)

    call_kwargs = session.get.call_args.kwargs
    assert call_kwargs["headers"]["X-Subscription-Token"] == "test-brave-token"
    assert call_kwargs["params"]["country"] == "PL"
    assert [h.url for h in hits] == ["https://kamami.pl/czujniki/dht22.html"]
    assert hits[0].engine == "brave-api"
    assert rejected[0].domain == "allegro.pl"


def test_serper_client_posts_json_and_parses_organic_results() -> None:
    resp = MagicMock(status_code=200)
    resp.json.return_value = {
        "organic": [
            {
                "title": "MediaExpert",
                "link": "https://www.mediaexpert.pl/monitory/aoc-25g42e",
                "snippet": "Base",
            },
            {
                "title": "Morele AOC 25G42E",
                "link": "https://www.morele.net/monitor-aoc-25g42e-12345/?gclid=999",
                "snippet": "Monitor",
            },
        ]
    }
    session = MagicMock()
    session.post.return_value = resp

    client = SerperClient(api_key="test-serper-key", session=session)
    query = CounterofferQuery(
        product_name="monitor AOC 25G42E",
        base_store="mediaexpert.pl",
        base_price=Decimal("300.00"),
        product_code="25G42E",
    )
    _, hits, rejected, _ = client.gather_hits(query)

    call_kwargs = session.post.call_args.kwargs
    assert call_kwargs["headers"]["X-API-KEY"] == "test-serper-key"
    assert call_kwargs["json"]["gl"] == "pl"
    assert call_kwargs["json"]["num"] == 10
    assert '"' not in call_kwargs["json"]["q"]
    assert [h.url for h in hits] == ["https://www.morele.net/monitor-aoc-25g42e-12345/"]
    assert hits[0].engine == "serper"
    assert rejected[0].reason == "sklep bazowy"


def test_cache_isolates_providers_on_same_query(tmp_path: Path) -> None:
    cache_db = tmp_path / "shared_cache.sqlite3"

    brave_resp = MagicMock(status_code=200)
    brave_resp.json.return_value = {
        "web": {"results": [{"url": "https://brave-shop.pl/p/1", "title": "B1", "description": ""}]}
    }
    serper_resp = MagicMock(status_code=200)
    serper_resp.json.return_value = {
        "organic": [{"link": "https://serper-shop.pl/p/1", "title": "S1", "snippet": ""}]
    }

    brave_session = MagicMock()
    brave_session.get.return_value = brave_resp
    serper_session = MagicMock()
    serper_session.post.return_value = serper_resp

    brave_client = BraveSearchClient(api_key="k1", session=brave_session, cache_path=cache_db)
    serper_client = SerperClient(api_key="k2", session=serper_session, cache_path=cache_db)

    assert brave_client.search("AOC 25G42E cena")[0]["url"] == "https://brave-shop.pl/p/1"
    assert serper_client.search("AOC 25G42E cena")[0]["url"] == "https://serper-shop.pl/p/1"


def test_load_env_file_sets_non_empty_values_without_overwriting_shell(
    tmp_path: Path,
    monkeypatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        '# comment\nBRAVE_API_KEY="from-dotenv"\nSERPER_API_KEY=\nexport COUNTEROFFER_PROVIDER=brave\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    monkeypatch.setenv("COUNTEROFFER_PROVIDER", "serper")

    load_env_file(env_file)

    assert os.environ["BRAVE_API_KEY"] == "from-dotenv"
    assert "SERPER_API_KEY" not in os.environ
    assert os.environ["COUNTEROFFER_PROVIDER"] == "serper"


def test_serper_shopping_client_extracts_offers_and_filters_merchants() -> None:
    shopping_resp = MagicMock(status_code=200)
    shopping_resp.json.return_value = {
        "shopping": [
            {
                "title": "Monitor AOC 25G42E",
                "source": "Allegro",
                "link": "https://allegro.pl/oferta/123",
                "price": "449,00 zł",
            },
            {
                "title": "Monitor AOC 25G42E",
                "source": "x-kom.pl",
                "link": "https://www.x-kom.pl/p/1317876",
                "price": "389,00 zł",
            },
            {
                "title": "Monitor AOC 25G42E 24.5",
                "source": "Media Expert",
                "link": "https://www.google.com/url?q=https://www.mediaexpert.pl/monitory/aoc-25g42e",
                "price": "449,00 zł",
            },
            {
                "title": "Monitor AOC 25G42E",
                "source": "RTV EURO AGD",
                "link": "https://www.google.com/shopping/product/999",
                "price": "459,00 zł",
            },
        ]
    }
    organic_resp = MagicMock(status_code=200)
    organic_resp.json.return_value = {
        "organic": [
            {
                "title": "Monitor AOC 25G42E 24.5 cala",
                "link": "https://www.euro.com.pl/monitory-led-i-lcd/aoc-25g42e.bhtml",
            }
        ]
    }
    session = MagicMock()
    session.post.side_effect = [shopping_resp, organic_resp, shopping_resp, organic_resp]

    client = SerperShoppingClient(api_key="test-serper-key", session=session)
    query = CounterofferQuery(
        product_name="monitor AOC 25G42E",
        base_store="x-kom.pl",
        base_price=Decimal("389.00"),
        product_code="25G42E",
    )
    queries_sent, hits, rejected, _ = client.gather_hits(query)

    assert queries_sent == ["monitor AOC 25G42E", "25G42E"]
    assert [h.domain for h in hits] == ["mediaexpert.pl", "euro.com.pl"]
    assert hits[0].url == "https://www.mediaexpert.pl/monitory/aoc-25g42e"
    assert hits[1].url == "https://www.euro.com.pl/monitory-led-i-lcd/aoc-25g42e.bhtml"
    assert hits[0].offer is not None
    assert hits[0].offer.price == Decimal("449.00")
    assert hits[0].offer.hybrid_marketplace_warning is True
    assert hits[1].offer is not None and hits[1].offer.price == Decimal("459.00")
    reasons = {r.domain: r.reason for r in rejected}
    assert reasons["allegro.pl"] == "wykluczony marketplace / agregator"
    assert reasons["x-kom.pl"] == "sklep bazowy"


def test_serper_shopping_resolves_ibp_oshop_link_and_rejects_unresolved() -> None:
    ibp_url = (
        "https://www.google.com/search?ibp=oshop"
        "&q=%C5%81adowarka+2-kan.+SkyRC+T200+2x100W+AC%2FDC+DUO+12A"
        "&prds=localAnnotatedOfferId%3A1%2Ccatalogid%3A12154358179293124327"
        "&gl=pl&udm=28&pvorigin=2"
    )
    shopping_resp = MagicMock(status_code=200)
    shopping_resp.json.return_value = {
        "shopping": [
            {
                "title": "Ładowarka 2-kan. SkyRC T200 2x100W AC/DC DUO 12A",
                "source": "Tani Sklep",
                "link": ibp_url + "&offer=cheap",
                "price": "199,00 zł",
            },
            {
                "title": "Ładowarka 2-kan. SkyRC T200 2x100W AC/DC DUO 12A",
                "source": "Sklep RCForever",
                "link": ibp_url,
                "price": "349,00 zł",
            },
            {
                "title": "Ładowarka 2-kan. SkyRC T200 2x100W AC/DC DUO 12A",
                "source": "Tajemniczy Sklep",
                "link": ibp_url + "&offer=unknown",
                "price": "399,00 zł",
            },
        ]
    }
    organic_rcforever = MagicMock(status_code=200)
    organic_rcforever.json.return_value = {
        "organic": [
            {
                "title": "Ładowarka 2-kan. SkyRC T200 2x100W AC/DC DUO 12A - RCForever",
                "link": "https://www.rcforever.pl/product-pol-123-Ladowarka-SkyRC-T200.html",
            }
        ]
    }
    organic_empty = MagicMock(status_code=200)
    organic_empty.json.return_value = {"organic": []}

    session = MagicMock()
    session.post.side_effect = [shopping_resp, organic_rcforever, organic_empty]

    client = SerperShoppingClient(api_key="test-serper-key", session=session)
    query = CounterofferQuery(
        product_name="Ładowarka 2-kan. SkyRC T200 2x100W AC/DC DUO 12A",
        base_store="botland.com.pl",
        base_price=Decimal("299.00"),
    )
    _, hits, rejected, _ = client.gather_hits(query)

    # Cheaper item was filtered before calling organic resolution: 1 shopping + 2 organic calls.
    assert session.post.call_count == 3
    assert len(hits) == 1
    assert hits[0].domain == "rcforever.pl"
    assert hits[0].url == "https://www.rcforever.pl/product-pol-123-Ladowarka-SkyRC-T200.html"
    assert hits[0].offer is not None and hits[0].offer.price == Decimal("349.00")

    rejected_reasons = {r.domain: r.reason for r in rejected}
    assert "cena jest niższa od bazowej" in rejected_reasons["Tani Sklep"]
    assert "brak bezpośredniego adresu oferty sklepu" in rejected_reasons["Tajemniczy Sklep"]


def test_find_counteroffers_enriches_serper_with_shopping_when_organic_finds_none(
    tmp_path: Path,
) -> None:
    organic_client = MagicMock()
    organic_client.provider_name = "serper"
    organic_client.gather_hits.return_value = (
        ["monitor AOC 25G42E cena"],
        [SearchHit(url="https://euro.com.pl/p/1", domain="euro.com.pl", title="AOC 25G42E")],
        [],
        [],
    )

    shopping_offer = ExtractedOffer(
        url="https://www.mediaexpert.pl/monitory/aoc-25g42e",
        domain="mediaexpert.pl",
        title="Monitor AOC 25G42E",
        price=Decimal("449.00"),
        currency="PLN",
        source="serper-shopping",
    )
    shopping_client = MagicMock()
    shopping_client.provider_name = "serper-shopping"
    shopping_client.gather_hits.return_value = (
        ["monitor AOC 25G42E"],
        [
            SearchHit(
                url=shopping_offer.url,
                domain="mediaexpert.pl",
                title=shopping_offer.title,
                engine="serper-shopping",
                offer=shopping_offer,
            )
        ],
        [],
        [],
    )

    query = CounterofferQuery(
        product_name="monitor AOC 25G42E",
        base_store="x-kom.pl",
        base_price=Decimal("389.00"),
    )
    with (
        patch("counteroffer.service.create_search_client", side_effect=[organic_client, shopping_client]),
        patch("counteroffer.service.fetch_and_extract", return_value=(None, "HTTP 403")),
    ):
        report = find_counteroffers(query, provider="serper", use_cache=False, cache_path=tmp_path / "c.db")

    assert report.provider == "serper+shopping"
    assert len(report.counteroffers) == 1
    assert report.counteroffers[0].offer.domain == "mediaexpert.pl"
    assert report.counteroffers[0].offer.price == Decimal("449.00")
