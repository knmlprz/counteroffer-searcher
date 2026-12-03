"""Tests for store domain normalization and filtering."""

from counteroffer.domain.stores import (
    classify_non_product_url,
    extract_domain,
    is_blocked_domain,
    is_hybrid_marketplace,
    is_outlet_or_used_text,
    is_same_store,
    strip_tracking_params,
)


def test_extract_domain_normalizes_url_and_www() -> None:
    assert extract_domain("https://www.Botland.com.pl/czujniki/123.html") == "botland.com.pl"
    assert extract_domain("tme.eu") == "tme.eu"


def test_blocked_domains_include_subdomains() -> None:
    assert is_blocked_domain("allegro.pl")
    assert is_blocked_domain("m.allegro.pl")
    assert is_blocked_domain("pl.aliexpress.com")
    assert is_blocked_domain("www.temu.com")
    assert is_blocked_domain("www.google.com")
    assert is_blocked_domain("google.pl")
    assert not is_blocked_domain("botland.com.pl")


def test_is_same_store_handles_urls_and_subdomains() -> None:
    assert is_same_store("sklep.botland.com.pl", "https://botland.com.pl/dht22")
    assert not is_same_store("kamami.pl", "botland.com.pl")


def test_hybrid_marketplace_detection() -> None:
    assert is_hybrid_marketplace("www.morele.net")
    assert is_hybrid_marketplace("empik.com")
    assert not is_hybrid_marketplace("kamami.pl")


def test_classify_non_product_urls_filters_categories_and_articles() -> None:
    assert (
        classify_non_product_url(
            "https://www.voltnova.pl/kategoria-produktu/czujniki/czujniki-temperatury/"
        )
        == "strona kategorii / wyszukiwania"
    )
    assert (
        classify_non_product_url("https://elty.pl/pl/c/Czujniki-wilgotnosci/105")
        == "strona kategorii / wyszukiwania"
    )
    assert (
        classify_non_product_url(
            "https://deltaterm.pl/info/jaki-sklep-elektroniczny-w-poznaniu-ma-czujniki-temperatury-3210c5"
        )
        == "strona informacyjna / artykuł"
    )
    assert classify_non_product_url("https://sklep.pl/") == "strona główna sklepu"
    assert classify_non_product_url("https://sklep.led.com.pl/datasheet.pdf") == "dokument PDF"
    assert (
        classify_non_product_url("https://elektroweb.pl/pl/logowanie?back=https%3A%2F%2Felektroweb.pl")
        == "strona logowania / koszyka"
    )


def test_classify_non_product_urls_keeps_real_product_pages() -> None:
    assert (
        classify_non_product_url(
            "https://elektroweb.pl/pl/czujniki-temperatury/2-dht22-czujnik-temperatury-i-wilgotnosci.html"
        )
        is None
    )
    assert (
        classify_non_product_url(
            "https://mikrobot.pl/pl/p/Czujnik-DHT22-temperatury-i-wilgotnosci-AM2302/368"
        )
        is None
    )
    assert (
        classify_non_product_url(
            "https://www.jacktronic.pl/towar.php?kat=1&katnad=307&art=16344"
        )
        is None
    )


def test_strip_tracking_params_keeps_product_params_and_drops_trackers() -> None:
    assert (
        strip_tracking_params(
            "https://www.euro.com.pl/monitory.bhtml?msockid=12345&utm_source=bing#top"
        )
        == "https://www.euro.com.pl/monitory.bhtml"
    )
    assert (
        strip_tracking_params(
            "https://www.jacktronic.pl/towar.php?kat=1&msockid=abc&art=16344&fbclid=xyz"
        )
        == "https://www.jacktronic.pl/towar.php?kat=1&art=16344"
    )


def test_is_outlet_or_used_text_detects_outlet_and_used_items() -> None:
    assert is_outlet_or_used_text(
        "https://www.x-kom.pl/p/1527925-monitor-led-24-235-264-aoc-outlet-25g42e.html"
    )
    assert is_outlet_or_used_text("Monitor AOC 25G42E (Powystawowy)")
    assert is_outlet_or_used_text("Czujnik używany po zwrocie")
    assert not is_outlet_or_used_text(
        "https://www.x-kom.pl/p/1317876-monitor-led-24-235-264-aoc-25g42e.html"
    )
    assert not is_outlet_or_used_text("Monitor AOC 25G42E 24.5 IPS 180Hz")
