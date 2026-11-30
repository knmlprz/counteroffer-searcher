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
