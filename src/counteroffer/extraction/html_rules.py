"""HTML DOM fallbacks and overrides (e-commerce selectors, Omnibus regular price, stock checks)."""

from __future__ import annotations

import re
from dataclasses import replace
from decimal import Decimal
from typing import Any

from bs4 import BeautifulSoup

from ..domain.models import Availability, ExtractedOffer
from ..domain.stores import is_hybrid_marketplace, is_outlet_or_used_text
from .parsers import is_ignored_or_hidden, normalize_currency, parse_price
from .structured import (
    extract_jsonld_product_metadata,
    extract_product_code_from_soup,
    fallback_title,
)

_OMNIBUS_RE = re.compile(
    r"(omnibus|pricehistory|najni[żz]sza\s+cena|z\s+(?:ostatnich\s+)?30\s+dni|30\s+dni\s+przed)",
    re.I,
)
_EXPLICIT_CURRENCY_RE = re.compile(r"(pln|zł|zl|eur|€|usd|\$|gbp|£)", re.I)

_REGULAR_PRICE_SELECTORS: tuple[str, ...] = (
    ".summary .price del .woocommerce-Price-amount",
    ".product .price del .woocommerce-Price-amount",
    ".price del .woocommerce-Price-amount",
    ".price del",
    ".regular-price",
    ".price--regular",
    ".price-regular",
    "[aria-label*='Cena podstawowa' i]",
    "[aria-label*='Cena regularna' i]",
    "[aria-label*='Regular price' i]",
    ".price-old",
    ".old-price",
    ".price--old",
    ".base-price",
    "#projector_price_old",
    ".product-discount .regular-price",
    "del .price",
    "s .price",
    "del",
    "s",
)

_HTML_PRICE_SELECTORS: tuple[str, ...] = (
    "[data-test='cofr-price mms-price']",
    "[data-test='cofr-price mms-branded-price']",
    ".summary .price ins .woocommerce-Price-amount",
    ".summary .price > .woocommerce-Price-amount",
    ".product .price ins .woocommerce-Price-amount",
    ".product .price > .woocommerce-Price-amount",
    ".main-price",
    "#box_productfull .price em",
    ".current-price [content]",
    ".current-price .price",
    ".product-prices .current-price-value",
    "#projector_price_value",
    ".projector_prices .price",
)

_UNAVAILABLE_SELECTORS: tuple[str, ...] = (
    ".product-show-offer-unavailable",
    "[data-test='mms-cofr-delivery_NOT_AVAILABLE']",
    "[data-test='mms-cofr-pickup_NOT_AVAILABLE_ANYWHERE']",
    ".summary .out-of-stock",
    ".product .stock.out-of-stock",
    "p.stock.out-of-stock",
    "#product-availability .product-unavailable",
    ".product-unavailable:not(i):not(.material-icons)",
    ".availability-unavailable",
    "#product-availability .unavailable",
    "button.notify-button",
)

_UNAVAILABLE_PHRASE_RE = re.compile(
    r"("
    r"(?:produkt|towar|artykuł|artykul)\s+(?:jest\s+)?(?:chwilowo\s+|tymczasowo\s+|obecnie\s+)?niedost[ęe]pn[yae]"
    r"|(?:chwilowo|tymczasowo|obecnie|aktualnie)\s+niedost[ęe]pn[yae]"
    r"|(?:produkt|towar)\s+(?:archiwalny|wycofany)"
    r"|powiadom\s+(?:mnie,?\s*je[śs]li\s+produkt\s+b[ęe]dzie\s+dost[ęe]pny|o\s+dost[ęe]pno[śs]ci)"
    r"|brak\s+(?:w\s+magazynie|na\s+stanie|towaru)"
    r"|niestety\s+dostawa\s+nie\s+jest\s+mo[żz]liwa"
    r"|wyprzedan[yeo]"
    r"|currently\s+unavailable"
    r")",
    re.I,
)
_IN_STORE_ONLY_RE = re.compile(r"(salon(?:ach|ie)|sklep(?:ie|ach)\s+stacjonarn|odbi[oó]r\s+osobist)", re.I)


def extract_from_html_selectors(soup: BeautifulSoup, url: str, domain: str) -> ExtractedOffer | None:
    """Fallback price extractor for common Polish e-commerce DOM selectors."""
    for selector in _HTML_PRICE_SELECTORS:
        for tag in soup.select(selector):
            if is_ignored_or_hidden(tag):
                continue
            raw_text = tag.get("content") or tag.get_text(" ", strip=True)
            if not raw_text:
                continue
            price = parse_price(raw_text)
            if price is None:
                continue

            jsonld_name, sku, jsonld_used = extract_jsonld_product_metadata(soup)
            title = jsonld_name or fallback_title(soup)
            resolved_sku = sku or extract_product_code_from_soup(soup)
            currency = normalize_currency(None, str(raw_text))
            return ExtractedOffer(
                url=url,
                domain=domain,
                title=title,
                price=price,
                currency=currency,
                availability=Availability.UNKNOWN,
                source="html-selector",
                sku=resolved_sku,
                hybrid_marketplace_warning=is_hybrid_marketplace(domain),
                is_used_or_outlet=jsonld_used or is_outlet_or_used_text(title),
            )
    return None


def _has_omnibus_context(tag: Any) -> bool:
    """Return True if the element or its immediate wrapper looks like an Omnibus notice."""
    parts = [
        tag.get_text(" ", strip=True),
        " ".join(tag.get("class") or []),
        str(tag.get("id") or ""),
    ]
    prev = getattr(tag, "previous_sibling", None)
    if isinstance(prev, str):
        parts.append(prev)
    parent = getattr(tag, "parent", None)
    if parent is not None:
        parts.extend([" ".join(parent.get("class") or []), str(parent.get("id") or "")])
        if parent.name in {"p", "span", "small", "li"} and parent.find("ins") is None:
            parts.append(parent.get_text(" ", strip=True)[:160])
    return bool(_OMNIBUS_RE.search(" ".join(parts)))


def extract_regular_price_from_html(
    soup: BeautifulSoup,
    current_price: Decimal,
    current_currency: str,
) -> Decimal | None:
    """Extract a crossed-out / regular price from HTML when current_price is promotional.

    Ignores Omnibus 30-day lowest price notices and unrelated recommendation widgets.
    """
    max_plausible = current_price * Decimal("5")
    for selector in _REGULAR_PRICE_SELECTORS:
        for tag in soup.select(selector):
            if is_ignored_or_hidden(tag):
                continue
            if _has_omnibus_context(tag):
                continue

            raw_text = tag.get("content") or tag.get_text(" ", strip=True)
            if not raw_text:
                continue
            if selector in ("del", "s") and not _EXPLICIT_CURRENCY_RE.search(str(raw_text)):
                continue

            candidate = parse_price(raw_text)
            if candidate is None:
                continue
            if _EXPLICIT_CURRENCY_RE.search(str(raw_text)):
                cand_currency = normalize_currency(None, str(raw_text))
                if cand_currency != current_currency:
                    continue

            if current_price < candidate <= max_plausible:
                return candidate
    return None


def detect_html_unavailability(soup: BeautifulSoup) -> bool:
    """Detect visible out-of-stock signals in HTML when JSON-LD caches stale InStock."""
    for selector in _UNAVAILABLE_SELECTORS:
        for tag in soup.select(selector):
            if not is_ignored_or_hidden(tag):
                return True

    for match in soup.find_all(string=_UNAVAILABLE_PHRASE_RE):
        parent = getattr(match, "parent", None)
        if parent is None or is_ignored_or_hidden(parent):
            continue
        block = parent.parent if parent.name in {"span", "strong", "em", "b", "small"} else parent
        block_text = (block or parent).get_text(" ", strip=True)
        if len(block_text) > 220:
            continue
        if _IN_STORE_ONLY_RE.search(block_text):
            continue
        if _UNAVAILABLE_PHRASE_RE.search(block_text):
            return True

    return False


def apply_html_availability_override(
    soup: BeautifulSoup,
    offer: ExtractedOffer,
) -> ExtractedOffer:
    """Downgrade misleading InStock/Unknown status when visible HTML says unavailable."""
    if offer.availability == Availability.OUT_OF_STOCK:
        return offer
    if detect_html_unavailability(soup):
        return replace(offer, availability=Availability.OUT_OF_STOCK)
    return offer


def apply_regular_price_override(
    soup: BeautifulSoup,
    offer: ExtractedOffer,
) -> ExtractedOffer:
    """Replace promotional price with HTML regular price when a higher base price is found."""
    if offer.is_promotional and offer.promo_price is not None:
        return offer
    regular_price = extract_regular_price_from_html(soup, offer.price, offer.currency)
    if regular_price is None:
        return offer
    return replace(
        offer,
        price=regular_price,
        promo_price=offer.price,
        is_promotional=True,
    )
