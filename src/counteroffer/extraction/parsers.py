"""Primitive parsers and shared DOM visibility helpers."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from unidecode import unidecode

from ..domain.models import Availability

_PRICE_NUMBER_RE = re.compile(r"[-+]?\d[\d\s\xa0.,]*\d|\d")
_HIDDEN_STYLE_RE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
_TITLE_SPLIT_RE = re.compile(r"\s+(?:\||—|–|-|::|•)\s+")
_TITLE_BOILERPLATE_RE = re.compile(
    r"\b("
    r"sklep(?:\s+internetowy|\s+online)?|oficjalny\s+sklep|kup\s+teraz|sprawd[źz]\s+cen[ęe]|"
    r"najnizsz[ae]\s+cen[ay]|najni[żz]sz[ae]\s+cen[ay]|darmowa\s+dostawa|raty\s+0%|"
    r"opinie|dane\s+techniczne|specyfikacja|cena"
    r")\b",
    re.I,
)

_IGNORED_CONTAINER_CLASSES: frozenset[str] = frozenset(
    {
        "related",
        "upsells",
        "cross-sells",
        "recommendations",
        "similar-products",
        "omnibus",
        "lowest-price",
        "history-price",
        "carousel",
        "owl-carousel",
        "product-carousel",
        "slider",
        "slick-slider",
        "swiper-wrapper",
        "product-miniature",
        "js-product-miniature",
        "same-category-products",
        "product-accessories",
        "featured-products",
        "mini-cart",
        "modal",
    }
)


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


def is_ignored_or_hidden(tag: Any) -> bool:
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


def _compact_alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", unidecode(text).lower())


def _is_store_or_seo_segment(segment: str, domain: str, site_name: str | None) -> bool:
    """Return True if a title segment looks like a store name, domain, or SEO suffix."""
    cleaned = segment.strip()
    if not cleaned:
        return True
    compact = _compact_alnum(cleaned)
    if not compact:
        return True

    if domain:
        norm_domain = domain.lower().removeprefix("www.")
        domain_label = norm_domain.split(".")[0]
        if compact == _compact_alnum(norm_domain) or (
            len(domain_label) >= 3 and _compact_alnum(domain_label) in compact and len(cleaned) <= 45
        ):
            return True

    if site_name:
        compact_site = _compact_alnum(site_name)
        if compact_site and (compact == compact_site or (len(compact_site) >= 3 and compact_site in compact and len(cleaned) <= 45)):
            return True

    return bool(_TITLE_BOILERPLATE_RE.search(cleaned))


def clean_product_title(title: str, domain: str = "", site_name: str | None = None) -> str:
    """Strip store-name suffixes and SEO boilerplate from extracted page titles."""
    collapsed = re.sub(r"\s+", " ", title or "").strip()
    if not collapsed:
        return ""

    parts = _TITLE_SPLIT_RE.split(collapsed)
    if len(parts) <= 1:
        return collapsed

    seps = _TITLE_SPLIT_RE.findall(collapsed)
    start = 0
    end = len(parts)

    while end - start > 1 and _is_store_or_seo_segment(parts[end - 1], domain, site_name):
        end -= 1
    while end - start > 1 and _is_store_or_seo_segment(parts[start], domain, site_name):
        start += 1

    result = parts[start]
    for idx in range(start + 1, end):
        result += seps[idx - 1] + parts[idx]
    return result.strip()
