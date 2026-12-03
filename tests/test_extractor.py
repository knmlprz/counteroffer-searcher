"""Tests for price parsing and structured offer extraction."""

from decimal import Decimal
from unittest.mock import MagicMock, patch

from curl_cffi import requests as curl_requests

from counteroffer.domain.models import Availability, SearchHit
from counteroffer.extraction import (
    clean_product_title,
    extract_offer_from_html,
    extract_partial_from_html,
    fetch_and_extract,
    parse_price,
)


def test_parse_price_handles_polish_and_english_formats() -> None:
    assert parse_price("1 299,00 zł") == Decimal("1299.00")
    assert parse_price("1\xa0299,50 PLN") == Decimal("1299.50")
    assert parse_price("49.90") == Decimal("49.90")
    assert parse_price("1,299.99") == Decimal("1299.99")
    assert parse_price("0,00 zł") is None
    assert parse_price("brak ceny") is None


def test_extract_from_jsonld_graph_prefers_in_stock_lowest_offer() -> None:
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@graph": [
          {"@type": "WebPage", "name": "Ignored"},
          {
            "@type": ["Product"],
            "name": "Czujnik temperatury DHT22",
            "mpn": "DHT22-MOD",
            "offers": [
              {"@type": "Offer", "price": "19.90", "priceCurrency": "PLN", "availability": "https://schema.org/OutOfStock"},
              {"@type": "Offer", "price": "24,50", "priceCurrency": "PLN", "availability": "https://schema.org/InStock"}
            ]
          }
        ]
      }
      </script>
    </head><body></body></html>
    """
    offer = extract_offer_from_html("https://kamami.pl/dht22", "kamami.pl", html)
    assert offer is not None
    assert offer.source == "json-ld"
    assert offer.price == Decimal("24.50")
    assert offer.currency == "PLN"
    assert offer.availability == Availability.IN_STOCK
    assert offer.sku == "DHT22-MOD"


def test_extract_from_opengraph_fallback() -> None:
    html = """
    <html><head>
      <meta property="og:title" content="Czujnik DHT22" />
      <meta property="product:price:amount" content="29,99" />
      <meta property="product:price:currency" content="PLN" />
      <meta property="product:availability" content="in stock" />
    </head><body></body></html>
    """
    offer = extract_offer_from_html("https://sklep.avt.pl/dht22", "sklep.avt.pl", html)
    assert offer is not None
    assert offer.source == "opengraph"
    assert offer.price == Decimal("29.99")
    assert offer.availability == Availability.IN_STOCK


def test_extract_from_microdata_fallback() -> None:
    html = """
    <html><body>
      <div itemscope itemtype="http://schema.org/Product">
        <span itemprop="name">Czujnik DHT22</span>
        <span itemprop="price" content="31.00">31,00</span>
        <meta itemprop="priceCurrency" content="PLN" />
        <link itemprop="availability" href="http://schema.org/InStock" />
      </div>
    </body></html>
    """
    offer = extract_offer_from_html("https://msalamon.pl/dht22", "msalamon.pl", html)
    assert offer is not None
    assert offer.source == "microdata"
    assert offer.price == Decimal("31.00")
    assert offer.title == "Czujnik DHT22"


def test_jsonld_price_specification_prefers_list_price_over_sale_and_omnibus() -> None:
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "Czujnik DHT22",
        "offers": {
          "@type": "Offer",
          "priceCurrency": "PLN",
          "availability": "https://schema.org/InStock",
          "priceSpecification": [
            {"@type": "UnitPriceSpecification", "priceType": "https://schema.org/SalePrice", "price": "19.90"},
            {"@type": "UnitPriceSpecification", "priceType": "https://schema.org/ListPrice", "price": "27.50"},
            {"@type": "UnitPriceSpecification", "priceType": "https://schema.org/LowestPrice", "price": "17.00"}
          ]
        }
      }
      </script>
    </head><body></body></html>
    """
    offer = extract_offer_from_html("https://kamami.pl/dht22", "kamami.pl", html)
    assert offer is not None
    assert offer.price == Decimal("27.50")
    assert offer.promo_price == Decimal("19.90")
    assert offer.is_promotional is True


def test_html_regular_price_overrides_jsonld_promo_and_ignores_omnibus_and_related() -> None:
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "Czujnik DHT22",
        "offers": {
          "@type": "Offer",
          "price": "19.90",
          "priceCurrency": "PLN",
          "availability": "https://schema.org/InStock"
        }
      }
      </script>
    </head><body>
      <div class="summary">
        <p class="price">
          <del><span class="woocommerce-Price-amount">26,90 zł</span></del>
          <ins><span class="woocommerce-Price-amount">19,90 zł</span></ins>
        </p>
        <p class="omnibus">Najniższa cena z 30 dni: <del>17,50 zł</del></p>
      </div>
      <div class="related">
        <del><span class="woocommerce-Price-amount">99,00 zł</span></del>
      </div>
    </body></html>
    """
    offer = extract_offer_from_html("https://sklep.pl/dht22", "sklep.pl", html)
    assert offer is not None
    assert offer.price == Decimal("26.90")
    assert offer.promo_price == Decimal("19.90")
    assert offer.is_promotional is True


def test_html_regular_price_works_with_opengraph_and_ignores_lower_or_foreign_del() -> None:
    html = """
    <html><head>
      <meta property="og:title" content="Czujnik DHT22" />
      <meta property="product:price:amount" content="22.00" />
      <meta property="product:price:currency" content="PLN" />
    </head><body>
      <p>Najniższa cena z 30 dni: <del>18,00 zł</del></p>
      <del>10,00 EUR</del>
      <span class="regular-price">29,50 zł</span>
    </body></html>
    """
    offer = extract_offer_from_html("https://sklep.pl/dht22", "sklep.pl", html)
    assert offer is not None
    assert offer.source == "opengraph"
    assert offer.price == Decimal("29.50")
    assert offer.promo_price == Decimal("22.00")
    assert offer.is_promotional is True


def test_html_regular_price_handles_prestashop_bem_and_aria_label() -> None:
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "http://schema.org/",
        "@type": "Product",
        "name": "DHT22 czujnik temperatury i wilgotności AM2302",
        "offers": {
          "@type": "Offer",
          "price": 25.02,
          "priceCurrency": "PLN",
          "availability": "http://schema.org/InStock"
        }
      }
      </script>
    </head><body>
      <div class="product-prices">
        <div class="product-price">
          <span class="price" aria-label="Cena">25 02 zł</span>
          <div class="product-price-column-disc">
            <span class="price price--regular" aria-label="Cena podstawowa">27,80\xa0zł</span>
          </div>
        </div>
        <p class="x13pricehistory__text">Najniższa cena produktu 25,02 zł z dnia 30.11.2026</p>
      </div>
    </body></html>
    """
    offer = extract_offer_from_html(
        "https://elektroweb.pl/pl/czujniki-temperatury/2-dht22.html",
        "elektroweb.pl",
        html,
    )
    assert offer is not None
    assert offer.price == Decimal("27.80")
    assert offer.promo_price == Decimal("25.02")
    assert offer.is_promotional is True


def test_fetch_and_extract_uses_curl_cffi_impersonation_and_handles_errors() -> None:
    hit = SearchHit(url="https://x-kom.pl/p/1", domain="x-kom.pl", title="Monitor")
    ok_resp = MagicMock(
        status_code=200,
        url="https://x-kom.pl/p/1",
        headers={"Content-Type": "text/html; charset=utf-8"},
        content=b'<meta property="og:title" content="Monitor" /><meta property="product:price:amount" content="499.00" />',
    )
    with patch("counteroffer.extraction.fetcher.curl_requests.get", return_value=ok_resp) as mock_get:
        offer, err = fetch_and_extract(hit)

    assert err is None
    assert offer is not None
    assert offer.price == Decimal("499.00")
    assert mock_get.call_args.kwargs["impersonate"] == "chrome"

    with patch(
        "counteroffer.extraction.fetcher.curl_requests.get",
        side_effect=curl_requests.RequestsError("timeout"),
    ):
        offer2, err2 = fetch_and_extract(hit)

    assert offer2 is None
    assert err2 is not None and "błąd pobierania:" in err2


def test_jsonld_prefers_new_offer_over_used_and_flags_used_condition() -> None:
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "Monitor AOC 25G42E",
        "offers": {
          "@type": "Offer",
          "price": "419.00",
          "priceCurrency": "PLN",
          "availability": "https://schema.org/InStock",
          "itemCondition": "https://schema.org/UsedCondition"
        }
      }
      </script>
    </head><body></body></html>
    """
    offer = extract_offer_from_html("https://sklep.pl/aoc", "sklep.pl", html)
    assert offer is not None
    assert offer.is_used_or_outlet is True


def test_html_unavailability_overrides_stale_jsonld_instock() -> None:
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org/",
        "@type": "Product",
        "name": "Dysk WD Red Plus 4TB HDD",
        "offers": {
          "@type": "Offer",
          "priceCurrency": "PLN",
          "price": "999.99",
          "availability": "https://schema.org/InStock"
        }
      }
      </script>
    </head><body>
      <div class="product-show-offer-unavailable">
        <h6 class="header"><span>Produkt chwilowo</span><span class="unavailable">niedostępny</span></h6>
        <span class="text is-small">Powiadom mnie, jeśli produkt będzie dostępny.</span>
        <button class="spark-button notify-button">Powiadom mnie</button>
      </div>
    </body></html>
    """
    offer = extract_offer_from_html(
        "https://www.electro.pl/komputery/dysk-wd-red-plus-4tb-hdd",
        "electro.pl",
        html,
    )
    assert offer is not None
    assert offer.availability == Availability.OUT_OF_STOCK


def test_html_unavailability_phrase_overrides_instock_without_related_false_positives() -> None:
    unavailable_html = """
    <html><head>
      <meta property="og:title" content="Dysk WD Red Plus 4TB" />
      <meta property="product:price:amount" content="1050.00" />
      <meta property="product:availability" content="in stock" />
    </head><body>
      <div class="buy-box"><p>Brak w magazynie — powiadom o dostępności</p></div>
    </body></html>
    """
    offer = extract_offer_from_html("https://sklep.pl/dysk", "sklep.pl", unavailable_html)
    assert offer is not None
    assert offer.availability == Availability.OUT_OF_STOCK

    available_html = """
    <html><head>
      <meta property="og:title" content="Dysk WD Red Plus 4TB" />
      <meta property="product:price:amount" content="1050.00" />
      <meta property="product:availability" content="in stock" />
    </head><body>
      <div class="buy-box"><p>Produkt chwilowo niedostępny w salonach stacjonarnych, dostępny online</p></div>
      <div style="display: none"><span>Produkt chwilowo niedostępny</span></div>
      <div class="related"><p>Brak w magazynie</p></div>
    </body></html>
    """
    offer_ok = extract_offer_from_html("https://sklep.pl/dysk", "sklep.pl", available_html)
    assert offer_ok is not None
    assert offer_ok.availability == Availability.IN_STOCK


def test_extract_from_mediamarkt_html_selectors_and_buyaction_jsonld() -> None:
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org/",
        "@type": "BuyAction",
        "object": {
          "@type": "Product",
          "sku": "1278283",
          "name": "Dysk zewnętrzny SEAGATE Expansion Portable 1 TB Czarny STEA1000400"
        }
      }
      </script>
    </head><body>
      <div data-test="cofr-price mms-price">
        <span>187,99\xa0zł</span>
      </div>
      <section data-test="mms-pdp-details-availability">
        <div data-test="mms-cofr-delivery_NOT_AVAILABLE">Niestety dostawa nie jest możliwa</div>
        <div data-test="mms-cofr-pickup_NOT_AVAILABLE_ANYWHERE">Brak możliwości odbioru</div>
      </section>
    </body></html>
    """
    offer = extract_offer_from_html(
        "https://mediamarkt.pl/pl/product/_dysk-zewnetrzny-seagate-1278283.html",
        "mediamarkt.pl",
        html,
    )
    assert offer is not None
    assert offer.source == "html-selector"
    assert offer.price == Decimal("187.99")
    assert offer.currency == "PLN"
    assert offer.sku == "1278283"
    assert offer.availability == Availability.OUT_OF_STOCK


def test_clean_product_title_strips_store_suffixes_and_preserves_specs() -> None:
    assert (
        clean_product_title(
            "WD Red Plus 4TB - 5400obr. 128MB | Sklep internetowy x-kom.pl",
            domain="x-kom.pl",
            site_name="x-kom.pl",
        )
        == "WD Red Plus 4TB - 5400obr. 128MB"
    )
    assert (
        clean_product_title(
            "Czujnik DHT22 AM2302 - Botland.com.pl - Najniższe ceny",
            domain="botland.com.pl",
        )
        == "Czujnik DHT22 AM2302"
    )


def test_extract_sku_from_microdata_and_meta_and_partial_without_price() -> None:
    html = """
    <html><head>
      <meta property="og:site_name" content="Sklep Testowy" />
      <meta property="og:title" content="Oscyloskop Rigol DS1054Z | Sklep Testowy" />
      <meta name="mpn" content="DS1054Z" />
    </head><body>
      <h1>Oscyloskop Rigol DS1054Z</h1>
    </body></html>
    """
    assert extract_offer_from_html("https://sklep.pl/rigol", "sklep.pl", html) is None
    name, sku, avail = extract_partial_from_html("sklep.pl", html)
    assert name == "Oscyloskop Rigol DS1054Z"
    assert sku == "DS1054Z"
    assert avail == Availability.UNKNOWN

    unavailable_no_price = """
    <html><head><title>Oscyloskop Rigol DS1054Z</title></head>
    <body><div class="buy-box"><p>Brak w magazynie</p></div></body></html>
    """
    _, _, avail_oos = extract_partial_from_html("sklep.pl", unavailable_no_price)
    assert avail_oos == Availability.OUT_OF_STOCK

    micro_html = """
    <html><body>
      <div itemscope itemtype="http://schema.org/Product">
        <span itemprop="name">Czujnik DHT22</span>
        <meta itemprop="sku" content="DHT22-PRO" />
        <span itemprop="price" content="35.00">35,00 zł</span>
      </div>
    </body></html>
    """
    offer = extract_offer_from_html("https://sklep.pl/dht22", "sklep.pl", micro_html)
    assert offer is not None
    assert offer.sku == "DHT22-PRO"


def test_kamami_prestashop_delivery_icon_and_miniature_oos_do_not_override_instock() -> None:
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org/",
        "@type": "Product",
        "name": "Arduino Uno R4 WiFi - ABX00087",
        "sku": "1185670",
        "offers": {
          "@type": "Offer",
          "priceCurrency": "PLN",
          "price": "118.99",
          "availability": "https://schema.org/InStock"
        }
      }
      </script>
    </head><body>
      <div id="main" class="product-details">
        <div class="product-actions">
          <div class="delivery-prod">
            <i class="material-icons product-unavailable">&#xe558;</i> 24h
          </div>
          <span id="product-availability" class="js-product-availability">
            <i class="material-icons product-available">&#xe5ca;</i> Dostępny
          </span>
        </div>
      </div>
      <section class="products same-category-products">
        <div class="owl-carousel">
          <article class="product-miniature js-product-miniature">
            <span class="regular-price">199,00 zł</span>
            <div class="product-availability">
              <p class="stock-available-counter"><i class="material-icons product-unavailable">&#xe14b;</i> Brak towaru</p>
            </div>
          </article>
        </div>
      </section>
    </body></html>
    """
    offer = extract_offer_from_html(
        "https://kamami.pl/arduino-oryginalne-plytki/1185670-arduino-uno-rev4-wifi.html",
        "kamami.pl",
        html,
    )
    assert offer is not None
    assert offer.availability == Availability.IN_STOCK
    assert offer.price == Decimal("118.99")
    assert offer.is_promotional is False


def test_prestashop_main_product_availability_unavailable_still_overrides_instock() -> None:
    html_icon = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org/",
        "@type": "Product",
        "name": "Arduino Nano 33 BLE Sense Rev2",
        "offers": {
          "@type": "Offer",
          "priceCurrency": "PLN",
          "price": "269.00",
          "availability": "https://schema.org/InStock"
        }
      }
      </script>
    </head><body>
      <div class="product-actions">
        <span id="product-availability" class="js-product-availability">
          <i class="material-icons product-unavailable">&#xe14b;</i> Oczekiwanie na dostawę
        </span>
      </div>
    </body></html>
    """
    offer = extract_offer_from_html("https://kamami.pl/oos.html", "kamami.pl", html_icon)
    assert offer is not None
    assert offer.availability == Availability.OUT_OF_STOCK

    html_box = """
    <html><head>
      <meta property="og:title" content="Czujnik" />
      <meta property="product:price:amount" content="50.00" />
      <meta property="product:availability" content="in stock" />
    </head><body>
      <div class="product-unavailable">Chwilowo brak</div>
    </body></html>
    """
    offer_box = extract_offer_from_html("https://sklep.pl/czujnik", "sklep.pl", html_box)
    assert offer_box is not None
    assert offer_box.availability == Availability.OUT_OF_STOCK


def test_prefers_gtin_over_store_internal_url_id_sku_on_kamami_and_botland() -> None:
    kamami_html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org/",
        "@type": "Product",
        "name": "Arduino Uno R4 WiFi - ABX00087",
        "sku": "1185670",
        "mpn": "1185670",
        "gtin13": "7630049204591",
        "offers": {"@type": "Offer", "price": "118.99", "priceCurrency": "PLN"}
      }
      </script>
    </head><body></body></html>
    """
    offer_k = extract_offer_from_html(
        "https://kamami.pl/arduino-oryginalne-plytki/1185670-arduino-uno-rev4-wifi-7630049204591.html",
        "kamami.pl",
        kamami_html,
    )
    assert offer_k is not None
    assert offer_k.sku == "7630049204591"

    botland_html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org/",
        "@type": "Product",
        "name": "Przewody połączeniowe żeńsko-męskie 20cm czarne - 10szt.",
        "sku": "KAB-01020",
        "gtin13": "5904422304430",
        "offers": {"@type": "Offer", "price": "3.90", "priceCurrency": "PLN"}
      }
      </script>
    </head><body></body></html>
    """
    offer_b = extract_offer_from_html(
        "https://botland.com.pl/przewody/1020-przewody-polaczeniowe-5904422304430.html",
        "botland.com.pl",
        botland_html,
    )
    assert offer_b is not None
    assert offer_b.sku == "5904422304430"
