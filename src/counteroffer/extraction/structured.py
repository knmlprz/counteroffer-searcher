"""Structured product offer extractors (JSON-LD, OpenGraph, microdata)."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any

from bs4 import BeautifulSoup

from ..domain.models import Availability, ExtractedOffer
from ..domain.stores import is_hybrid_marketplace, is_outlet_or_used_text
from .parsers import normalize_currency, parse_availability, parse_price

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


def fallback_title(soup: BeautifulSoup) -> str:
    """Extract a reasonable title fallback from <h1> or <title>."""
    h1 = soup.find("h1")
    if h1 and h1.get_text(strip=True):
        return h1.get_text(" ", strip=True)
    if soup.title and soup.title.string:
        return soup.title.string.strip()
    return ""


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


def extract_jsonld_product_metadata(soup: BeautifulSoup) -> tuple[str | None, str | None, bool]:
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


def extract_from_jsonld(soup: BeautifulSoup, url: str, domain: str) -> ExtractedOffer | None:
    """Extract offer data from schema.org JSON-LD Product nodes."""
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
            title = str(node.get("name") or "").strip() or fallback_title(soup)
            sku_raw = node.get("mpn") or node.get("sku") or node.get("gtin13") or node.get("gtin")
            sku = str(sku_raw).strip() if sku_raw else None
            prod_used = (
                is_used
                or _is_used_condition(node.get("itemCondition"))
                or is_outlet_or_used_text(title)
            )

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


def extract_from_opengraph(soup: BeautifulSoup, url: str, domain: str) -> ExtractedOffer | None:
    """Extract offer data from OpenGraph / product meta tags."""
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
        else fallback_title(soup)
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


def extract_from_microdata(soup: BeautifulSoup, url: str, domain: str) -> ExtractedOffer | None:
    """Extract offer data from schema.org microdata itemprop attributes."""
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
    title = name_tag.get_text(" ", strip=True) if name_tag else fallback_title(soup)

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
