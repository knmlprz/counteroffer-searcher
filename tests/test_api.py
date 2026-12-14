"""Tests for the FastAPI web layer and HTML UI."""

from decimal import Decimal
from unittest.mock import patch

from fastapi.testclient import TestClient

from counteroffer.domain.matcher import evaluate_candidate
from counteroffer.domain.models import (
    Availability,
    CounterofferQuery,
    ExtractedOffer,
    RejectedCandidate,
    SearchReport,
)
from counteroffer.search import SearchError
from counteroffer.web.app import app


def test_health_endpoint_reports_ok() -> None:
    with TestClient(app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["default_provider"] in {"serper", "brave", "searxng"}


def test_index_serves_html_form() -> None:
    with TestClient(app) as client:
        resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "/api/counteroffers" in resp.text
    assert "/api/extract-base" in resp.text
    assert "/api/export/xlsx" in resp.text
    assert 'id="base_url"' in resp.text
    assert 'id="detected-code-hint"' in resp.text
    assert 'id="listing-card"' in resp.text
    assert 'id="default_quantity"' in resp.text
    assert 'id="default_vat"' in resp.text
    assert "counteroffer_listing_v1" in resp.text
    assert 'id="tab-batch"' in resp.text
    assert 'id="batch-single-url"' in resp.text
    assert 'id="batch-urls-text"' in resp.text
    assert 'id="batch-file-input"' in resp.text
    assert 'id="batch-results-card"' in resp.text
    assert 'id="batch-add-best-btn"' in resp.text


def test_post_counteroffers_returns_serialized_report() -> None:
    query = CounterofferQuery(
        product_name="Czujnik DHT22",
        base_store="botland.com.pl",
        base_price=Decimal("19.90"),
        product_code="AM2302",
    )
    ranked, _ = evaluate_candidate(
        ExtractedOffer(
            url="https://kamami.pl/dht22",
            domain="kamami.pl",
            title="Czujnik DHT22 AM2302",
            price=Decimal("26.50"),
            currency="PLN",
            availability=Availability.IN_STOCK,
            source="json-ld",
            sku="AM2302",
            promo_price=Decimal("24.00"),
            is_promotional=True,
        ),
        query,
    )
    assert ranked is not None
    report = SearchReport(
        query=query,
        provider="serper",
        queries_sent=['Czujnik DHT22 "AM2302" cena'],
        counteroffers=[ranked],
        rejected=[
            RejectedCandidate(
                url="https://electro.pl/dht22",
                domain="electro.pl",
                reason="produkt niedostępny (OutOfStock)",
            )
        ],
    )

    with patch("counteroffer.web.app.find_counteroffers", return_value=report) as mock_find:
        with TestClient(app) as client:
            resp = client.post(
                "/api/counteroffers",
                json={
                    "product_name": "Czujnik DHT22",
                    "base_store": "botland.com.pl",
                    "base_price": "19.90",
                    "product_code": "AM2302",
                    "provider": "serper",
                    "strict_no_hybrid": False,
                },
            )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["provider"] == "serper"
    assert len(payload["counteroffers"]) == 1
    assert payload["counteroffers"][0]["domain"] == "kamami.pl"
    assert payload["counteroffers"][0]["price"] == "26.50"
    assert payload["counteroffers"][0]["promo_price"] == "24.00"
    assert payload["counteroffers"][0]["code_matched"] is True
    assert len(payload["rejected"]) == 1
    assert mock_find.call_args.kwargs["provider"] == "serper"


def test_post_counteroffers_validates_price_and_maps_search_error() -> None:
    with TestClient(app) as client:
        bad = client.post(
            "/api/counteroffers",
            json={
                "product_name": "Czujnik DHT22",
                "base_store": "botland.com.pl",
                "base_price": "-5",
            },
        )
        assert bad.status_code == 422

        with patch(
            "counteroffer.web.app.find_counteroffers",
            side_effect=SearchError("Brak połączenia z backendem"),
        ):
            upstream = client.post(
                "/api/counteroffers",
                json={
                    "product_name": "Czujnik DHT22",
                    "base_store": "botland.com.pl",
                    "base_price": "19.90",
                },
            )
        assert upstream.status_code == 502
        assert "Brak połączenia z backendem" in upstream.json()["detail"]


def test_extract_base_uses_regular_price_and_cleans_title() -> None:
    html = b"""
    <html><head>
      <meta property="og:site_name" content="Botland" />
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "Czujnik DHT22 - Sklep Botland",
        "mpn": "AM2302",
        "offers": {
          "@type": "Offer",
          "priceCurrency": "PLN",
          "priceSpecification": [
            {"@type": "UnitPriceSpecification", "priceType": "https://schema.org/SalePrice", "price": "17.50"},
            {"@type": "UnitPriceSpecification", "priceType": "https://schema.org/ListPrice", "price": "24.90"}
          ]
        }
      }
      </script>
    </head><body></body></html>
    """
    with patch(
        "counteroffer.service.fetch_html_page",
        return_value=("https://botland.com.pl/dht22", html, None),
    ):
        with TestClient(app) as client:
            resp = client.post(
                "/api/extract-base",
                json={"url": "https://botland.com.pl/dht22?utm_source=test"},
            )

    assert resp.status_code == 200
    data = resp.json()
    assert data["url"] == "https://botland.com.pl/dht22"
    assert data["base_store"] == "botland.com.pl"
    assert data["product_name"] == "Czujnik DHT22"
    assert data["base_price"] == "24.90"
    assert data["base_currency"] == "PLN"
    assert data["product_code"] == "AM2302"
    assert data["error"] is None


def test_extract_base_rejects_marketplace_and_handles_hybrid_and_partial() -> None:
    with TestClient(app) as client:
        blocked = client.post(
            "/api/extract-base",
            json={"url": "https://allegro.pl/oferta/czujnik-dht22-123"},
        )
        assert blocked.status_code == 400
        assert "marketplace" in blocked.json()["detail"].lower()

        hybrid_blocked = client.post(
            "/api/extract-base",
            json={"url": "https://empik.com/produkt,123,p", "allow_hybrid_marketplaces": False},
        )
        assert hybrid_blocked.status_code == 400
        assert "hybrydow" in hybrid_blocked.json()["detail"].lower()

        partial_html = b"""
        <html><head>
          <meta property="og:title" content="Czujnik DHT22 | Empik" />
          <meta name="mpn" content="AM2302" />
        </head><body><p>Cena ladowana przez JS</p></body></html>
        """
        with patch(
            "counteroffer.service.fetch_html_page",
            return_value=("https://empik.com/produkt,123,p", partial_html, None),
        ):
            partial = client.post(
                "/api/extract-base",
                json={"url": "https://empik.com/produkt,123,p", "allow_hybrid_marketplaces": True},
            )
        assert partial.status_code == 200
        pdata = partial.json()
        assert pdata["base_store"] == "empik.com"
        assert pdata["product_name"] == "Czujnik DHT22"
        assert pdata["product_code"] == "AM2302"
        assert pdata["base_price"] is None
        assert pdata["hybrid_marketplace_warning"] is True
        assert pdata["warnings"]
        assert pdata["error"] is not None

        with patch(
            "counteroffer.service.fetch_html_page",
            return_value=("https://sklep.pl/p/1", None, "HTTP 403"),
        ):
            forbidden = client.post("/api/extract-base", json={"url": "https://sklep.pl/p/1"})
        assert forbidden.status_code == 200
        fdata = forbidden.json()
        assert fdata["base_store"] == "sklep.pl"
        assert fdata["base_price"] is None
        assert "HTTP 403" in fdata["error"]


def test_extract_base_reports_unavailable_product_warning() -> None:
    unavailable_html = b"""
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "Czujnik DHT22",
        "mpn": "AM2302",
        "offers": {
          "@type": "Offer",
          "price": "19.90",
          "priceCurrency": "PLN",
          "availability": "https://schema.org/OutOfStock"
        }
      }
      </script>
    </head><body></body></html>
    """
    with patch(
        "counteroffer.service.fetch_html_page",
        return_value=("https://botland.com.pl/dht22", unavailable_html, None),
    ):
        with TestClient(app) as client:
            resp = client.post(
                "/api/extract-base",
                json={"url": "https://botland.com.pl/dht22"},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["availability"] == "out_of_stock"
            assert data["product_code"] == "AM2302"
            assert any("niedostępny" in w.lower() for w in data["warnings"])

            with patch("counteroffer.web.app.find_counteroffers") as mock_find:
                mock_find.side_effect = lambda query, **_: SearchReport(
                    query=query,
                    provider="serper",
                    queries_sent=["Czujnik DHT22 cena"],
                )
                search_resp = client.post(
                    "/api/counteroffers",
                    json={"base_url": "https://botland.com.pl/dht22"},
                )
            assert search_resp.status_code == 200
            search_data = search_resp.json()
            assert search_data["query"]["product_code"] is None
            assert any("niedostępny" in w.lower() for w in search_data["warnings"])


def test_post_counteroffers_accepts_base_url_with_and_without_overrides() -> None:
    html = b"""
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "Czujnik DHT22",
        "mpn": "AM2302",
        "offers": {"@type": "Offer", "price": "19.90", "priceCurrency": "PLN"}
      }
      </script>
    </head><body></body></html>
    """
    with patch(
        "counteroffer.service.fetch_html_page",
        return_value=("https://botland.com.pl/dht22", html, None),
    ):
        with patch("counteroffer.web.app.find_counteroffers") as mock_find:
            mock_find.side_effect = lambda query, **_: SearchReport(
                query=query,
                provider="serper",
                queries_sent=['Czujnik DHT22 "AM2302" cena'],
            )
            with TestClient(app) as client:
                resp = client.post(
                    "/api/counteroffers",
                    json={"base_url": "https://botland.com.pl/dht22"},
                )
                assert resp.status_code == 200
                body = resp.json()
                assert body["query"]["product_name"] == "Czujnik DHT22"
                assert body["query"]["base_store"] == "botland.com.pl"
                assert body["query"]["base_price"] == "19.90"
                assert body["query"]["base_url"] == "https://botland.com.pl/dht22"

                override_resp = client.post(
                    "/api/counteroffers",
                    json={
                        "base_url": "https://botland.com.pl/dht22",
                        "base_price": "25.00",
                    },
                )
                assert override_resp.status_code == 200
                assert override_resp.json()["query"]["base_price"] == "25.00"

                missing_manual = client.post(
                    "/api/counteroffers",
                    json={"product_name": "Czujnik DHT22"},
                )
                assert missing_manual.status_code == 422


def test_post_counteroffers_includes_base_price_pln_for_foreign_currency() -> None:
    query = CounterofferQuery(
        product_name="Czujnik DHT22",
        base_store="tme.eu",
        base_price=Decimal("10.00"),
        base_currency="EUR",
    )
    report = SearchReport(query=query, provider="serper", queries_sent=["Czujnik DHT22 cena"])
    with patch("counteroffer.web.app.find_counteroffers", return_value=report):
        with TestClient(app) as client:
            resp = client.post(
                "/api/counteroffers",
                json={
                    "product_name": "Czujnik DHT22",
                    "base_store": "tme.eu",
                    "base_price": "10.00",
                    "base_currency": "EUR",
                },
            )
    assert resp.status_code == 200
    assert resp.json()["query"]["base_price_pln"] == "43.00"


def test_post_export_xlsx_streams_valid_workbook_and_validates_payload() -> None:
    from io import BytesIO

    from openpyxl import load_workbook

    with TestClient(app) as client:
        bad = client.post("/api/export/xlsx", json={"items": []})
        assert bad.status_code == 422

        resp = client.post(
            "/api/export/xlsx",
            json={
                "filename": "zakup/../koło 2026!",
                "items": [
                    {
                        "name": "Dysk WD Red Plus 4TB",
                        "quantity": "2",
                        "price_a": "999.00",
                        "link_a": "https://x-kom.pl/dysk",
                        "price_b": "1121.00",
                        "link_b": "https://proshop.pl/dysk",
                        "vat_percent": "23",
                        "checked_at": "2026-12-03",
                    }
                ],
            },
        )

    assert resp.status_code == 200
    assert (
        resp.headers["content-type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert 'attachment; filename="zakup_.._ko_o_2026.xlsx"' == resp.headers["content-disposition"]

    wb = load_workbook(BytesIO(resp.content), data_only=False)
    ws = wb.active
    assert ws["A2"].value == "Dysk WD Red Plus 4TB"
    assert ws["D2"].value == "=C2*B2"
    assert ws["I2"].value == "=C2/(1+M2)"
    assert ws["L3"].value == "=SUM(L2:L2)"


def test_post_counteroffers_batch_handles_list_text_dedup_and_partial_errors() -> None:
    html_a = b"""
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "Czujnik DHT22",
        "offers": {"@type": "Offer", "price": "19.90", "priceCurrency": "PLN"}
      }
      </script>
    </head><body></body></html>
    """
    html_b = b"""
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "Raspberry Pi 5 8GB",
        "offers": {"@type": "Offer", "price": "369.00", "priceCurrency": "PLN"}
      }
      </script>
    </head><body></body></html>
    """

    def fake_fetch(url: str, timeout: float = 10.0):
        if "botland.com.pl" in url:
            return (url, html_a, None)
        if "kamami.pl" in url:
            return (url, html_b, None)
        return (url, None, "HTTP 403")

    with (
        patch("counteroffer.service.fetch_html_page", side_effect=fake_fetch),
        patch("counteroffer.service.find_counteroffers") as mock_find,
    ):
        mock_find.side_effect = lambda query, **_: SearchReport(
            query=query,
            provider="serper",
            queries_sent=[f"{query.product_name} cena"],
        )

        with TestClient(app) as client:
            empty_resp = client.post("/api/counteroffers/batch", json={"urls": [], "urls_text": "  # comment\n"})
            assert empty_resp.status_code == 422

            resp = client.post(
                "/api/counteroffers/batch",
                json={
                    "urls": ["https://botland.com.pl/dht22?utm_source=test"],
                    "urls_text": (
                        "# Lista z pliku\n"
                        "https://botland.com.pl/dht22\n"
                        "https://allegro.pl/oferta/blocked-1\n"
                        "https://kamami.pl/rpi5\n"
                    ),
                    "provider": "serper",
                },
            )

    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 3
    assert body["succeeded"] == 2
    assert body["failed"] == 1
    assert body["items"][0]["ok"] is True
    assert body["items"][0]["report"]["query"]["product_name"] == "Czujnik DHT22"
    assert body["items"][1]["ok"] is False
    assert "marketplace" in body["items"][1]["error"].lower()
    assert body["items"][2]["ok"] is True
    assert body["items"][2]["report"]["query"]["product_name"] == "Raspberry Pi 5 8GB"
