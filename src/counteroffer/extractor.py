"""HTML fetching and structured product offer extraction (JSON-LD, OpenGraph, microdata)."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from typing import Any

import requests
from bs4 import BeautifulSoup
from curl_cffi import requests as curl_requests

from .models import Availability, ExtractedOffer, SearchHit
from .stores import is_hybrid_marketplace, is_outlet_or_used_text

DEFAULT_HEADERS: dict[str, str] = {
    "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8",
}

_PRICE_NUMBER_RE = re.compile(r"[-+]?\d[\d\s\xa0.,]*\d|\d")


def parse_price(raw_value: Any) -> Decimal | None:
    """Parse Polish and international price strings into a positive Decimal."""
    if raw_value is None or isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, Decimal):
        return raw_value if raw_value > 0 else None
    if isinstance(raw_value, (int, float)):
        try:
            value = Decimal(str(raw_value))
            return value if value > 0 else None
        except InvalidOperation:
            return None

    text = str(raw_value).replace("\xa0", " ").strip()
    match = _PRICE_NUMBER_RE.search(text)
    if not match:
        return None

    num_str = match.group(0).replace(" ", "")
    if "," in num_str and "." in num_str:
        # Decide decimal separator by whichever appears last.
        if num_str.rfind(",") > num_str.rfind("."):
            num_str = num_str.replace(".", "").replace(",", ".")
        else:
            num_str = num_str.replace(",", "")
    elif "," in num_str:
        parts = num_str.split(",")
        if len(parts[-1]) in (1, 2):
            num_str = "".join(parts[:-1]) + "." + parts[-1]
        else:
            num_str = num_str.replace(",", "")

    try:
        value = Decimal(num_str)
    except InvalidOperation:
        return None
    return value if value > 0 else None


def normalize_currency(raw_currency: Any, fallback_text: str = "") -> str:
    """Normalize currency symbols and codes to ISO-like uppercase codes."""
    text = f"{raw_currency or ''} {fallback_text}".strip().upper()
    if any(token in text for token in ("PLN", "ZŁ", "ZL")):
        return "PLN"
    if "EUR" in text or "€" in text:
        return "EUR"
    if "USD" in text or "$" in text:
        return "USD"
    if "GBP" in text or "£" in text:
        return "GBP"
    cleaned = str(raw_currency or "").strip().upper()
    if len(cleaned) == 3 and cleaned.isalpha():
        return cleaned
    return "PLN"


def parse_availability(raw_value: Any) -> Availability:
    """Normalize schema.org or meta availability strings."""
    if not raw_value:
        return Availability.UNKNOWN
    compact = re.sub(r"[\s_-]+", "", str(raw_value).strip().lower())
    if any(
        tok in compact
        for tok in ("outofstock", "soldout", "discontinued", "unavailable", "niedostepny", "niedostępny")
    ):
        return Availability.OUT_OF_STOCK
    if any(tok in compact for tok in ("preorder", "backorder", "przedsprzedaz", "przedsprzedaż")):
        return Availability.PREORDER
    if any(tok in compact for tok in ("instock", "available", "dostepny", "dostępny")):
        return Availability.IN_STOCK
    return Availability.UNKNOWN


def _is_type(node: dict[str, Any], expected: str) -> bool:
    node_type = node.get("@type")
    if isinstance(node_type, str):
        return node_type.split("/")[-1].lower() == expected.lower()
    if isinstance(node_type, list):
        return any(
            isinstance(t, str) and t.split("/")[-1].lower() == expected.lower()
            for t in node_type
        )
    return False


def _iter_jsonld_nodes(data: Any):
    """Yield every dict node recursively in a JSON-LD structure."""
    if isinstance(data, list):
        for item in data:
            yield from _iter_jsonld_nodes(item)
    elif isinstance(data, dict):
        yield data
        for key in ("@graph", "object", "mainEntity"):
            if key in data:
                yield from _iter_jsonld_nodes(data[key])


_LIST_PRICE_TYPES: tuple[str, ...] = (
    "listprice",
    "strikethroughprice",
    "regularprice",
    "srp",
)
_IGNORED_PRICE_TYPES: tuple[str, ...] = (
    "lowestprice",
    "minimumadvertisedprice",
    "omnibus",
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
_IGNORED_CONTAINER_SELECTORS: str = (
    "aside, footer, nav, .related, .upsells, .cross-sells, "
    ".recommendations, .similar-products, .omnibus, .lowest-price, .history-price"
)
_IGNORED_CONTAINER_CLASSES: frozenset[str] = frozenset(
    {
        "related",
        "upsells",
        "cross-sells",
        "recommendations",
        "similar-products",
        "omnibus",
        "carousel",
        "slider",
        "mini-cart",
        "modal",
    }
)
_UNAVAILABLE_SELECTORS: tuple[str, ...] = (
    ".product-show-offer-unavailable",
    "[data-test='mms-cofr-delivery_NOT_AVAILABLE']",
    "[data-test='mms-cofr-pickup_NOT_AVAILABLE_ANYWHERE']",
    ".summary .out-of-stock",
    ".product .stock.out-of-stock",
    "p.stock.out-of-stock",
    ".product-unavailable",
    ".availability-unavailable",
    "#product-availability .unavailable",
    "button.notify-button",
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
_HIDDEN_STYLE_RE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)


def _spec_price_kind(spec: dict[str, Any]) -> str:
    """Classify a schema.org PriceSpecification as 'regular', 'ignored', or 'active'."""
    price_type = str(spec.get("priceType") or "").split("/")[-1].lower()
    desc = f"{spec.get('name', '')} {spec.get('description', '')}"
    if any(tok in price_type for tok in _IGNORED_PRICE_TYPES) or _OMNIBUS_RE.search(desc):
        return "ignored"
    if any(tok in price_type for tok in _LIST_PRICE_TYPES):
        return "regular"
    return "active"


def _extract_prices_from_specs(
    price_spec: Any,
    default_currency: Any,
) -> tuple[tuple[Decimal, str] | None, tuple[Decimal, str] | None]:
    """Return ((active_price, currency), (regular_price, currency)) from priceSpecification."""
    specs = price_spec if isinstance(price_spec, list) else [price_spec]
    active_candidates: list[tuple[Decimal, str]] = []
    regular_candidates: list[tuple[Decimal, str]] = []

    for spec in specs:
        if not isinstance(spec, dict):
            continue
        kind = _spec_price_kind(spec)
        if kind == "ignored":
            continue

        raw_price = spec.get("price") or spec.get("minPrice")
        price = parse_price(raw_price)
        if price is None:
            continue
        currency = normalize_currency(
            spec.get("priceCurrency") or default_currency,
            str(raw_price or ""),
        )
        if kind == "regular":
            regular_candidates.append((price, currency))
        else:
            active_candidates.append((price, currency))

    active = min(active_candidates, key=lambda item: item[0]) if active_candidates else None
    regular = max(regular_candidates, key=lambda item: item[0]) if regular_candidates else None
    return active, regular


def _is_used_condition(raw_condition: Any) -> bool:
    if not raw_condition:
        return False
    text = str(raw_condition).strip().lower()
    return any(tok in text for tok in ("usedcondition", "refurbishedcondition", "damagedcondition"))


def _extract_offer_candidates(
    offer_node: Any,
) -> list[tuple[Decimal, str, Availability, Decimal | None, bool]]:
    """Extract (effective_price, currency, availability, promo_price, is_used) tuples."""
    results: list[tuple[Decimal, str, Availability, Decimal | None, bool]] = []
    if isinstance(offer_node, list):
        for item in offer_node:
            results.extend(_extract_offer_candidates(item))
        return results
    if not isinstance(offer_node, dict):
        return results

    nested = offer_node.get("offers")
    if nested is not None:
        results.extend(_extract_offer_candidates(nested))

    price_spec = offer_node.get("priceSpecification")
    raw_price = offer_node.get("price") or offer_node.get("lowPrice")
    raw_currency = offer_node.get("priceCurrency")

    spec_active: tuple[Decimal, str] | None = None
    spec_regular: tuple[Decimal, str] | None = None
    if price_spec is not None:
        spec_active, spec_regular = _extract_prices_from_specs(price_spec, raw_currency)

    active_price = parse_price(raw_price)
    active_currency = (
        normalize_currency(raw_currency, str(raw_price or "")) if active_price is not None else None
    )
    if active_price is None and spec_active is not None:
        active_price, active_currency = spec_active

    availability = parse_availability(offer_node.get("availability"))
    is_used = _is_used_condition(offer_node.get("itemCondition"))

    if spec_regular is not None:
        reg_price, reg_currency = spec_regular
        if active_price is not None and active_currency == reg_currency and reg_price > active_price:
            results.append((reg_price, reg_currency, availability, active_price, is_used))
            return results
        if active_price is None:
            results.append((reg_price, reg_currency, availability, None, is_used))
            return results

    if active_price is not None and active_currency is not None:
        results.append((active_price, active_currency, availability, None, is_used))

    return results


def _pick_best_offer(
    candidates: list[tuple[Decimal, str, Availability, Decimal | None, bool]],
) -> tuple[Decimal, str, Availability, Decimal | None, bool] | None:
    """Prefer in-stock and new offers, picking the lowest price among equal tiers."""
    if not candidates:
        return None
    rank = {
        Availability.IN_STOCK: 0,
        Availability.PREORDER: 1,
        Availability.UNKNOWN: 2,
        Availability.OUT_OF_STOCK: 3,
    }
    return min(candidates, key=lambda item: (1 if item[4] else 0, rank[item[2]], item[0]))


def _extract_from_jsonld(soup: BeautifulSoup, url: str, domain: str) -> ExtractedOffer | None:
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw_json = script.string or script.get_text()
        if not raw_json or not raw_json.strip():
            continue
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError:
            continue

        for node in _iter_jsonld_nodes(parsed):
            if not _is_type(node, "Product"):
                continue
            offers = node.get("offers")
            best = _pick_best_offer(_extract_offer_candidates(offers))
            if best is None:
                continue

            price, currency, availability, promo_price, is_used = best
            title = str(node.get("name") or "").strip() or _fallback_title(soup)
            sku_raw = node.get("mpn") or node.get("sku") or node.get("gtin13") or node.get("gtin")
            sku = str(sku_raw).strip() if sku_raw else None
            prod_used = is_used or _is_used_condition(node.get("itemCondition")) or is_outlet_or_used_text(title)

            return ExtractedOffer(
                url=url,
                domain=domain,
                title=title,
                price=price,
                currency=currency,
                availability=availability,
                source="json-ld",
                sku=sku,
                hybrid_marketplace_warning=is_hybrid_marketplace(domain),
                promo_price=promo_price,
                is_promotional=promo_price is not None,
                is_used_or_outlet=prod_used,
            )
    return None


def _extract_from_opengraph(soup: BeautifulSoup, url: str, domain: str) -> ExtractedOffer | None:
    price_meta = soup.find(
        "meta",
        attrs={"property": re.compile(r"^(og:price:amount|product:price:amount)$", re.I)},
    )
    if not price_meta or not price_meta.get("content"):
        return None

    raw_price = price_meta["content"]
    price = parse_price(raw_price)
    if price is None:
        return None

    currency_meta = soup.find(
        "meta",
        attrs={"property": re.compile(r"^(og:price:currency|product:price:currency)$", re.I)},
    )
    availability_meta = soup.find(
        "meta",
        attrs={"property": re.compile(r"^(og:availability|product:availability)$", re.I)},
    )
    title_meta = soup.find("meta", attrs={"property": "og:title"})

    currency = normalize_currency(
        currency_meta.get("content") if currency_meta else None,
        str(raw_price),
    )
    availability = parse_availability(
        availability_meta.get("content") if availability_meta else None
    )
    title = (
        str(title_meta.get("content")).strip()
        if title_meta and title_meta.get("content")
        else _fallback_title(soup)
    )

    return ExtractedOffer(
        url=url,
        domain=domain,
        title=title,
        price=price,
        currency=currency,
        availability=availability,
        source="opengraph",
        hybrid_marketplace_warning=is_hybrid_marketplace(domain),
    )


def _extract_from_microdata(soup: BeautifulSoup, url: str, domain: str) -> ExtractedOffer | None:
    price_tag = soup.find(attrs={"itemprop": "price"})
    if not price_tag:
        return None

    raw_price = price_tag.get("content") or price_tag.get_text(" ", strip=True)
    price = parse_price(raw_price)
    if price is None:
        return None

    currency_tag = soup.find(attrs={"itemprop": "priceCurrency"})
    raw_currency = (
        currency_tag.get("content") or currency_tag.get_text(" ", strip=True)
        if currency_tag
        else None
    )
    avail_tag = soup.find(attrs={"itemprop": "availability"})
    raw_avail = (
        avail_tag.get("href") or avail_tag.get("content") or avail_tag.get_text(" ", strip=True)
        if avail_tag
        else None
    )
    name_tag = soup.find(attrs={"itemprop": "name"})
    title = name_tag.get_text(" ", strip=True) if name_tag else _fallback_title(soup)

    return ExtractedOffer(
        url=url,
        domain=domain,
        title=title,
        price=price,
        currency=normalize_currency(raw_currency, str(raw_price)),
        availability=parse_availability(raw_avail),
        source="microdata",
        hybrid_marketplace_warning=is_hybrid_marketplace(domain),
    )


def _fallback_title(soup: BeautifulSoup) -> str:
    h1 = soup.find("h1")
    if h1 and h1.get_text(strip=True):
        return h1.get_text(" ", strip=True)
    if soup.title and soup.title.string:
        return soup.title.string.strip()
    return ""


def _extract_jsonld_product_metadata(soup: BeautifulSoup) -> tuple[str | None, str | None, bool]:
    """Read Product name, SKU/MPN/GTIN, and used-condition flag from JSON-LD even without offers."""
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw_json = script.string or script.get_text()
        if not raw_json or not raw_json.strip():
            continue
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        for node in _iter_jsonld_nodes(parsed):
            if not _is_type(node, "Product"):
                continue
            name = str(node.get("name") or "").strip() or None
            sku_raw = node.get("mpn") or node.get("sku") or node.get("gtin13") or node.get("gtin")
            sku = str(sku_raw).strip() if sku_raw else None
            is_used = _is_used_condition(node.get("itemCondition"))
            return name, sku, is_used
    return None, None, False


def _extract_from_html_selectors(soup: BeautifulSoup, url: str, domain: str) -> ExtractedOffer | None:
    """Fallback price extractor for common Polish e-commerce DOM selectors."""
    for selector in _HTML_PRICE_SELECTORS:
        for tag in soup.select(selector):
            if _is_ignored_or_hidden(tag):
                continue
            raw_text = tag.get("content") or tag.get_text(" ", strip=True)
            if not raw_text:
                continue
            price = parse_price(raw_text)
            if price is None:
                continue

            jsonld_name, sku, jsonld_used = _extract_jsonld_product_metadata(soup)
            title = jsonld_name or _fallback_title(soup)
            currency = normalize_currency(None, str(raw_text))
            return ExtractedOffer(
                url=url,
                domain=domain,
                title=title,
                price=price,
                currency=currency,
                availability=Availability.UNKNOWN,
                source="html-selector",
                sku=sku,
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
            if tag.find_parent(
                lambda parent: parent.name in {"aside", "footer", "nav"}
                or any(
                    cls in ("related", "upsells", "cross-sells", "recommendations", "omnibus")
                    for cls in (parent.get("class") or [])
                )
            ):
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


def _is_ignored_or_hidden(tag: Any) -> bool:
    """Return True if tag is hidden, non-rendered, or inside navigation/related widgets."""
    cur = tag
    while cur is not None and getattr(cur, "name", None):
        if cur.name in {"aside", "footer", "nav", "script", "style", "noscript", "template"}:
            return True
        if cur.has_attr("hidden"):
            return True
        style = str(cur.get("style") or "")
        if style and _HIDDEN_STYLE_RE.search(style):
            return True
        classes = set(cur.get("class") or [])
        if classes & _IGNORED_CONTAINER_CLASSES:
            return True
        cur = getattr(cur, "parent", None)
    return False


def detect_html_unavailability(soup: BeautifulSoup) -> bool:
    """Detect visible out-of-stock signals in HTML when JSON-LD caches stale InStock."""
    for selector in _UNAVAILABLE_SELECTORS:
        for tag in soup.select(selector):
            if not _is_ignored_or_hidden(tag):
                return True

    for match in soup.find_all(string=_UNAVAILABLE_PHRASE_RE):
        parent = getattr(match, "parent", None)
        if parent is None or _is_ignored_or_hidden(parent):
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


def _apply_html_availability_override(
    soup: BeautifulSoup,
    offer: ExtractedOffer,
) -> ExtractedOffer:
    """Downgrade misleading InStock/Unknown status when visible HTML says unavailable."""
    if offer.availability == Availability.OUT_OF_STOCK:
        return offer
    if detect_html_unavailability(soup):
        return replace(offer, availability=Availability.OUT_OF_STOCK)
    return offer


def _apply_regular_price_override(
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


def extract_offer_from_html(url: str, domain: str, html: bytes | str) -> ExtractedOffer | None:
    """Extract a product offer from raw HTML using JSON-LD, OpenGraph, microdata, or HTML selectors."""
    soup = BeautifulSoup(html, "lxml")
    for extractor in (
        _extract_from_jsonld,
        _extract_from_opengraph,
        _extract_from_microdata,
        _extract_from_html_selectors,
    ):
        offer = extractor(soup, url, domain)
        if offer is not None:
            offer = _apply_regular_price_override(soup, offer)
            return _apply_html_availability_override(soup, offer)
    return None


def fetch_and_extract(
    hit: SearchHit,
    timeout: float = 10.0,
    session: Any | None = None,
) -> tuple[ExtractedOffer | None, str | None]:
    """Fetch a candidate URL using Chrome TLS impersonation and extract a structured offer."""
    try:
        if session is not None:
            response = session.get(
                hit.url,
                headers=DEFAULT_HEADERS,
                timeout=timeout,
                allow_redirects=True,
            )
        else:
            response = curl_requests.get(
                hit.url,
                impersonate="chrome",
                headers=DEFAULT_HEADERS,
                timeout=timeout,
                allow_redirects=True,
            )
    except (curl_requests.RequestsError, requests.RequestException) as exc:
        return None, f"błąd pobierania: {exc.__class__.__name__}"

    if response.status_code >= 400:
        return None, f"HTTP {response.status_code}"

    content_type = (response.headers.get("Content-Type") or "").lower()
    if content_type and "html" not in content_type and "xhtml" not in content_type:
        return None, f"nieobsługiwany Content-Type ({content_type.split(';')[0]})"

    offer = extract_offer_from_html(response.url or hit.url, hit.domain, response.content)
    if offer is None:
        return None, "brak ceny w JSON-LD / OpenGraph / microdata"

    if not offer.title and hit.title:
        offer = replace(offer, title=hit.title)

    return offer, None
