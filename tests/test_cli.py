"""Tests for the counteroffer CLI (manual and --url modes)."""

import json
from decimal import Decimal
from unittest.mock import patch

import pytest

from counteroffer.cli import main
from counteroffer.domain.models import CounterofferQuery, SearchReport


def test_cli_url_mode_resolves_base_product_and_supports_overrides(capsys) -> None:
    html = b"""
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "Czujnik DHT22 - Sklep Botland",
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
        with patch("counteroffer.cli.find_counteroffers") as mock_find:
            mock_find.side_effect = lambda query, **_: SearchReport(
                query=query,
                provider="serper",
                queries_sent=['Czujnik DHT22 "AM2302" cena'],
            )
            exit_code = main(["--url", "https://botland.com.pl/dht22", "--json"])
            assert exit_code == 0
            out = json.loads(capsys.readouterr().out)
            assert out["query"]["product_name"] == "Czujnik DHT22"
            assert out["query"]["base_store"] == "botland.com.pl"
            assert out["query"]["base_price"] == "19.90"
            assert out["query"]["product_code"] is None

            exit_override = main(
                [
                    "--url",
                    "https://botland.com.pl/dht22",
                    "--base-price",
                    "29.00",
                    "--code",
                    "AM2302",
                    "--json",
                ]
            )
            assert exit_override == 0
            out2 = json.loads(capsys.readouterr().out)
            assert out2["query"]["base_price"] == "29.00"
            assert out2["query"]["product_code"] == "AM2302"


def test_cli_url_rejects_marketplace_and_manual_mode_still_works(capsys) -> None:
    exit_blocked = main(["--url", "https://allegro.pl/oferta/czujnik-123"])
    assert exit_blocked == 1
    assert "marketplace" in capsys.readouterr().err.lower()

    with pytest.raises(SystemExit) as exc_info:
        main(["Czujnik DHT22", "--base-store", "botland.com.pl"])
    assert exc_info.value.code == 2

    with patch("counteroffer.cli.find_counteroffers") as mock_find:
        mock_find.side_effect = lambda query, **_: SearchReport(
            query=query,
            provider="searxng",
            queries_sent=["Czujnik DHT22 cena"],
        )
        exit_manual = main(
            [
                "Czujnik DHT22",
                "--base-store",
                "botland.com.pl",
                "--base-price",
                "19.90",
                "--json",
            ]
        )
    assert exit_manual == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["query"]["base_price"] == "19.90"
    assert payload["query"]["base_url"] is None
