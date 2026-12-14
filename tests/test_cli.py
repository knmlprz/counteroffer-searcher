"""Tests for the counteroffer CLI (manual, single --url, multi --url, and --urls-file modes)."""

import io
import json
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

from counteroffer.cli import main
from counteroffer.domain.models import CounterofferQuery, SearchReport
from counteroffer.service import load_urls_from_file, parse_urls_text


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


def test_parse_urls_text_and_load_file_handles_comments_lists_commas_and_dedup(
    tmp_path: Path,
) -> None:
    raw = (
        "\ufeff# Lista zakupów\n"
        "\n"
        "https://botland.com.pl/dht22?utm_source=fb # czujnik\n"
        "- https://botland.com.pl/dht22\n"
        "1. https://empik.com/produkt,123,p#opis\n"
        "2) <https://kamami.pl/rpi5> https://x-kom.pl/dysk\n"
    )
    parsed = parse_urls_text(raw)
    assert parsed == [
        "https://botland.com.pl/dht22?utm_source=fb",
        "https://empik.com/produkt,123,p#opis",
        "https://kamami.pl/rpi5",
        "https://x-kom.pl/dysk",
    ]

    links_file = tmp_path / "links.txt"
    links_file.write_text(raw, encoding="utf-8-sig")
    assert load_urls_from_file(links_file) == parsed

    with pytest.raises(FileNotFoundError):
        load_urls_from_file(tmp_path / "missing.txt")


def test_cli_batch_multiple_urls_and_file_with_partial_failure(tmp_path: Path, capsys) -> None:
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
        return (url, None, "HTTP 404")

    links_file = tmp_path / "zakupy.txt"
    links_file.write_text(
        "# Zakupy koła\n"
        "https://botland.com.pl/dht22\n"
        "https://allegro.pl/oferta/blocked-123\n",
        encoding="utf-8",
    )

    with (
        patch("counteroffer.service.fetch_html_page", side_effect=fake_fetch),
        patch("counteroffer.service.find_counteroffers") as mock_find,
    ):
        mock_find.side_effect = lambda query, **_: SearchReport(
            query=query,
            provider="serper",
            queries_sent=[f"{query.product_name} cena"],
        )

        # Combine --urls-file with extra --url
        exit_code = main(
            [
                "--urls-file",
                str(links_file),
                "--url",
                "https://kamami.pl/rpi5",
                "--json",
            ]
        )
        assert exit_code == 0
        out = json.loads(capsys.readouterr().out)
        assert out["total"] == 3
        assert out["succeeded"] == 2
        assert out["failed"] == 1
        assert out["items"][0]["ok"] is True
        assert out["items"][0]["report"]["query"]["product_name"] == "Czujnik DHT22"
        assert out["items"][1]["ok"] is False
        assert "marketplace" in out["items"][1]["error"].lower()
        assert out["items"][2]["ok"] is True
        assert out["items"][2]["report"]["query"]["product_name"] == "Raspberry Pi 5 8GB"

        # Multiple URLs via repeated --url and space-separated --url (rich text output)
        exit_multi = main(
            [
                "--url",
                "https://botland.com.pl/dht22",
                "https://kamami.pl/rpi5",
            ]
        )
        assert exit_multi == 0
        text_out = capsys.readouterr().out
        assert "Podsumowanie" in text_out
        assert "Przetworzono linków: 2" in text_out

        # Reading URLs from stdin via --urls-file -
        with patch("sys.stdin", io.StringIO("https://botland.com.pl/dht22\n")):
            exit_stdin = main(["--urls-file", "-", "--json"])
        assert exit_stdin == 0
        stdin_out = json.loads(capsys.readouterr().out)
        assert stdin_out["total"] == 1
        assert stdin_out["succeeded"] == 1


def test_cli_batch_validation_and_error_cases(tmp_path: Path, capsys) -> None:
    empty_file = tmp_path / "empty.txt"
    empty_file.write_text("# tylko komentarz\n\n", encoding="utf-8")
    assert main(["--urls-file", str(empty_file)]) == 1
    assert "nie zawiera" in capsys.readouterr().err.lower()

    assert main(["--urls-file", str(tmp_path / "nope.txt")]) == 1
    assert "nie znaleziono pliku" in capsys.readouterr().err.lower()

    # Conflicting single-product flag with multiple URLs
    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--url",
                "https://botland.com.pl/a",
                "https://kamami.pl/b",
                "--base-price",
                "19.90",
            ]
        )
    assert exc_info.value.code == 2

    # All items failing returns exit code 1
    exit_all_failed = main(
        [
            "--url",
            "https://allegro.pl/oferta/1",
            "https://temu.com/item/2",
            "--json",
        ]
    )
    assert exit_all_failed == 1
    out = json.loads(capsys.readouterr().out)
    assert out["total"] == 2
    assert out["succeeded"] == 0
    assert out["failed"] == 2
