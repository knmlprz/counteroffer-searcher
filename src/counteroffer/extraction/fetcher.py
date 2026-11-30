"""HTTP fetching with Chrome TLS impersonation and unified HTML extraction pipeline."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import requests
from bs4 import BeautifulSoup
from curl_cffi import requests as curl_requests

from ..domain.models import ExtractedOffer, SearchHit
from .html_rules import (
    apply_html_availability_override,
    apply_regular_price_override,
    extract_from_html_selectors,
)
from .structured import (
    extract_from_jsonld,
    extract_from_microdata,
    extract_from_opengraph,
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
