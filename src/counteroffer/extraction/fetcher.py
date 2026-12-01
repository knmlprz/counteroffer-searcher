"""HTTP fetching with Chrome TLS impersonation and unified HTML extraction pipeline."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import requests
from bs4 import BeautifulSoup
from curl_cffi import requests as curl_requests

from ..domain.models import Availability, ExtractedOffer, SearchHit
from .html_rules import (
    apply_html_availability_override,
    apply_regular_price_override,
    detect_html_unavailability,
    extract_from_html_selectors,
)
from .parsers import clean_product_title
from .structured import (
    extract_from_jsonld,
    extract_from_microdata,
    extract_from_opengraph,
    extract_partial_product_metadata,
    extract_site_name,
)

DEFAULT_HEADERS: dict[str, str] = {
    "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8",
}


def extract_offer_from_html(url: str, domain: str, html: bytes | str) -> ExtractedOffer | None:
    """Extract a product offer from raw HTML using JSON-LD, OpenGraph, microdata, or HTML selectors."""
    soup = BeautifulSoup(html, "lxml")
    for extractor in (
        extract_from_jsonld,
        extract_from_opengraph,
        extract_from_microdata,
        extract_from_html_selectors,
    ):
        offer = extractor(soup, url, domain)
        if offer is not None:
            offer = apply_regular_price_override(soup, offer)
            return apply_html_availability_override(soup, offer)
    return None


def extract_partial_from_html(
    domain: str,
    html: bytes | str,
) -> tuple[str | None, str | None, Availability]:
    """Extract cleaned (product_name, product_code, availability) when price extraction fails."""
    soup = BeautifulSoup(html, "lxml")
    raw_title, sku, site_name = extract_partial_product_metadata(soup)
    cleaned_title = clean_product_title(raw_title, domain=domain, site_name=site_name) if raw_title else None
    availability = (
        Availability.OUT_OF_STOCK if detect_html_unavailability(soup) else Availability.UNKNOWN
    )
    return (cleaned_title or None), sku, availability


def fetch_html_page(
    url: str,
    timeout: float = 10.0,
    session: Any | None = None,
) -> tuple[str, bytes | None, str | None]:
    """Fetch a URL using Chrome TLS impersonation and return (final_url, html_bytes, error)."""
    try:
        if session is not None:
            response = session.get(
                url,
                headers=DEFAULT_HEADERS,
                timeout=timeout,
                allow_redirects=True,
            )
        else:
            response = curl_requests.get(
                url,
                impersonate="chrome",
                headers=DEFAULT_HEADERS,
                timeout=timeout,
                allow_redirects=True,
            )
    except (curl_requests.RequestsError, requests.RequestException) as exc:
        return url, None, f"błąd pobierania: {exc.__class__.__name__}"

    final_url = response.url or url
    if response.status_code >= 400:
        return final_url, None, f"HTTP {response.status_code}"

    content_type = (response.headers.get("Content-Type") or "").lower()
    if content_type and "html" not in content_type and "xhtml" not in content_type:
        return final_url, None, f"nieobsługiwany Content-Type ({content_type.split(';')[0]})"

    return final_url, response.content, None


def extract_clean_title_from_html(html: bytes | str, domain: str, fallback: str = "") -> str:
    """Extract and clean a product title from HTML using og:site_name and domain hints."""
    soup = BeautifulSoup(html, "lxml")
    site_name = extract_site_name(soup)
    raw = fallback or ""
    if not raw:
        raw_title, _, _ = extract_partial_product_metadata(soup)
        raw = raw_title or ""
    return clean_product_title(raw, domain=domain, site_name=site_name)


def fetch_and_extract(
    hit: SearchHit,
    timeout: float = 10.0,
    session: Any | None = None,
) -> tuple[ExtractedOffer | None, str | None]:
    """Fetch a candidate URL using Chrome TLS impersonation and extract a structured offer."""
    final_url, content, fetch_error = fetch_html_page(hit.url, timeout=timeout, session=session)
    if fetch_error or content is None:
        return None, fetch_error or "błąd pobierania"

    offer = extract_offer_from_html(final_url, hit.domain, content)
    if offer is None:
        return None, "brak ceny w JSON-LD / OpenGraph / microdata"

    if not offer.title and hit.title:
        offer = replace(offer, title=hit.title)

    return offer, None
