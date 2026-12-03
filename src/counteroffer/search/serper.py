"""Serper.dev organic search and Google Shopping backends."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

from ..domain.matcher import compute_match_score, to_pln
from ..domain.models import (
    Availability,
    CounterofferQuery,
    ExtractedOffer,
    RejectedCandidate,
    SearchHit,
)
from ..domain.stores import (
    classify_non_product_url,
    extract_domain,
    is_blocked_domain,
    is_blocked_store_name,
    is_hybrid_marketplace,
    is_hybrid_store_name,
    is_outlet_or_used_text,
    is_same_store,
    is_same_store_name,
    strip_tracking_params,
)
from ..extraction.parsers import normalize_currency, parse_price
from .base import (
    _MIN_PRIMARY_HITS,
    DEFAULT_CACHE_TTL_SECONDS,
    BaseSearchClient,
    SearchError,
    build_queries,
)

SERPER_SEARCH_ENDPOINT = "https://google.serper.dev/search"
SERPER_SHOPPING_ENDPOINT = "https://google.serper.dev/shopping"
_logger = logging.getLogger(__name__)


def _is_google_domain(domain: str) -> bool:
    """Return True if domain belongs to Google Search / Google Shopping."""
    return domain in ("google.com", "google.pl") or domain.endswith(
        (".google.com", ".google.pl")
    )


def _post_serper(
    session: requests.Session,
    endpoint: str,
    api_key: str,
    query_text: str,
    country: str,
    language: str,
    num: int,
    timeout: float,
    label: str,
) -> dict:
    """Send a POST query to a Serper endpoint and validate the JSON response."""
    if not api_key:
        raise SearchError(
            "Brak klucza Serper API. Ustaw zmienną SERPER_API_KEY albo przekaż --api-key."
        )

    headers = {
        "X-API-KEY": api_key,
        "Content-Type": "application/json",
    }
    body = {
        "q": query_text,
        "gl": country,
        "hl": language,
        "num": num,
    }
    try:
        response = session.post(endpoint, headers=headers, json=body, timeout=timeout)
    except requests.RequestException as exc:
        raise SearchError(f"Błąd połączenia z {label}: {exc}") from exc

    if response.status_code in (401, 403):
        raise SearchError(
            f"Serper API odrzucił klucz (HTTP {response.status_code}). Sprawdź SERPER_API_KEY."
        )
    if response.status_code == 429:
        raise SearchError("Serper API zwrócił 429 (przekroczony limit zapytań).")
    if response.status_code >= 400:
        raise SearchError(
            f"{label} zwrócił błąd HTTP {response.status_code}: {response.text[:200]}"
        )

    try:
        return response.json()
    except ValueError as exc:
        raise SearchError(f"Odpowiedź {label} nie jest poprawnym JSON-em.") from exc


def _unwrap_google_redirect(url: str) -> str:
    """Extract target merchant URL from google.com/url?q=... or ?url=... redirects when present."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.endswith("google.com") or host.endswith("google.pl"):
        if parsed.path == "/url":
            qs = parse_qs(parsed.query)
            target = (qs.get("q") or qs.get("url") or [""])[0].strip()
            if target.startswith(("http://", "https://")):
                return target
    return url


class _BaseSerperClient(BaseSearchClient):
    """Shared initialization and query preparation for Serper.dev endpoints."""

    def __init__(
        self,
        api_key: str | None = None,
        country: str = "pl",
        num: int = 20,
        endpoint: str = SERPER_SEARCH_ENDPOINT,
        timeout: float = 10.0,
        session: requests.Session | None = None,
        cache_path: Path | None = None,
        cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    ) -> None:
        super().__init__(
            timeout=timeout,
            session=session,
            cache_path=cache_path,
            cache_ttl_seconds=cache_ttl_seconds,
        )
        self.api_key = (api_key or os.environ.get("SERPER_API_KEY") or "").strip()
        self.country = country
        self.num = max(1, min(num, 100))
        self.endpoint = endpoint

    def _cache_namespace(self) -> str:
        return f"{self.provider_name}:{self.country}:{self.num}"

    def _prepare_query(self, query_text: str) -> str:
        # Serper free accounts reject exact-match quotes ("...") and certain operators.
        return " ".join(query_text.replace('"', "").split())


class SerperClient(_BaseSerperClient):
    """HTTP client for the Serper.dev Google Search API."""

    provider_name = "serper"

    def _fetch_uncached(
        self,
        query_text: str,
        language: str,
    ) -> tuple[list[dict], list[tuple[str, str]]]:
        payload = _post_serper(
            session=self._session,
            endpoint=self.endpoint,
            api_key=self.api_key,
            query_text=query_text,
            country=self.country,
            language=language,
            num=self.num,
            timeout=self.timeout,
            label="Serper API",
        )
        raw_results = payload.get("organic", [])
        normalized = [
            {
                "url": item.get("link", ""),
                "title": item.get("title", ""),
                "content": item.get("snippet", ""),
                "engine": "serper",
            }
            for item in raw_results
            if isinstance(item, dict)
        ]
        return normalized, []


class SerperShoppingClient(_BaseSerperClient):
    """HTTP client for the Serper.dev Google Shopping API (direct merchant prices, no HTML scraping)."""

    provider_name = "serper-shopping"

    def __init__(
        self,
        api_key: str | None = None,
        country: str = "pl",
        num: int = 20,
        endpoint: str = SERPER_SHOPPING_ENDPOINT,
        timeout: float = 10.0,
        session: requests.Session | None = None,
        cache_path: Path | None = None,
        cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    ) -> None:
        super().__init__(
            api_key=api_key,
            country=country,
            num=num,
            endpoint=endpoint,
            timeout=timeout,
            session=session,
            cache_path=cache_path,
            cache_ttl_seconds=cache_ttl_seconds,
        )

    def _fetch_uncached(
        self,
        query_text: str,
        language: str,
    ) -> tuple[list[dict], list[tuple[str, str]]]:
        payload = _post_serper(
            session=self._session,
            endpoint=self.endpoint,
            api_key=self.api_key,
            query_text=query_text,
            country=self.country,
            language=language,
            num=self.num,
            timeout=self.timeout,
            label="Serper Shopping API",
        )
        raw_results = payload.get("shopping", [])
        normalized = [
            {
                "url": item.get("link", ""),
                "title": item.get("title", ""),
                "content": item.get("delivery", ""),
                "merchant": item.get("source", ""),
                "raw_price": item.get("price", ""),
                "engine": "serper-shopping",
            }
            for item in raw_results
            if isinstance(item, dict)
        ]
        return normalized, []

    def _get_organic_resolver(self) -> SerperClient:
        """Return a SerperClient sharing this client's API key, HTTP session, and cache."""
        resolver = getattr(self, "_organic_resolver", None)
        if resolver is None:
            resolver = SerperClient(
                api_key=self.api_key,
                country=self.country,
                num=10,
                timeout=self.timeout,
                session=self._session,
                cache_path=None,
            )
            resolver._cache = self._cache
            self._organic_resolver = resolver
        return resolver

    def _resolve_google_shopping_url(
        self,
        title: str,
        merchant: str,
        query: CounterofferQuery,
    ) -> str | None:
        """Resolve a google.com Shopping link to the merchant's direct product page URL."""
        cleaned_merchant = merchant.strip()
        cleaned_title = title.strip()
        if not cleaned_merchant or not cleaned_title:
            return None

        if "." in cleaned_merchant and " " not in cleaned_merchant:
            search_q = f"site:{extract_domain(cleaned_merchant)} {cleaned_title}"
        else:
            search_q = f"{cleaned_title} {cleaned_merchant}"

        try:
            organic_results, _ = self._get_organic_resolver().search_with_meta(search_q)
        except SearchError as exc:
            _logger.debug("Google Shopping URL resolution failed for %s: %s", cleaned_merchant, exc)
            return None

        for item in organic_results:
            cand_url = strip_tracking_params(
                _unwrap_google_redirect(str(item.get("url", "")).strip())
            )
            if not cand_url:
                continue
            cand_domain = extract_domain(cand_url)
            if not cand_domain or _is_google_domain(cand_domain):
                continue
            if is_blocked_domain(cand_domain) or is_same_store(cand_domain, query.base_store):
                continue
            if classify_non_product_url(cand_url) is not None:
                continue

            cand_title = str(item.get("title", "")).strip()
            if (
                not query.allow_used
                and not is_outlet_or_used_text(query.product_name)
                and (is_outlet_or_used_text(cand_url) or is_outlet_or_used_text(cand_title))
            ):
                continue

            if not is_same_store_name(cand_domain, cleaned_merchant):
                continue

            score, code_matched = compute_match_score(
                cleaned_title,
                cand_title,
                product_code=query.product_code,
            )
            if not code_matched and score < 0.35:
                continue

            return cand_url

        return None

    def gather_hits(
        self,
        query: CounterofferQuery,
    ) -> tuple[list[str], list[SearchHit], list[RejectedCandidate], list[tuple[str, str]]]:
        """Query Google Shopping via Serper and return pre-extracted offers directly."""
        # Strip trailing 'cena'/'sklep' helper words for cleaner Google Shopping matching.
        raw_queries = build_queries(query)
        shopping_queries = list(
            dict.fromkeys(
                re.sub(r"\s+(cena|sklep)$", "", q, flags=re.I).strip() for q in raw_queries
            )
        )
        queries_sent: list[str] = []
        seen_keys: set[str] = set()
        hits: list[SearchHit] = []
        rejected: list[RejectedCandidate] = []
        fallback_threshold = min(_MIN_PRIMARY_HITS, query.max_candidates)
        base_pln = to_pln(query.base_price, query.base_currency)

        for idx, raw_q in enumerate(shopping_queries):
            if idx > 0 and len(hits) >= fallback_threshold:
                break

            q = self._prepare_query(raw_q)
            queries_sent.append(q)
            raw_results, _ = self.search_with_meta(q)

            for item in raw_results:
                raw_url = str(item.get("url", "")).strip()
                url = strip_tracking_params(_unwrap_google_redirect(raw_url))
                merchant = str(item.get("merchant", "")).strip()
                title = str(item.get("title", "")).strip()
                if not url:
                    continue

                domain = extract_domain(url)
                is_google_link = _is_google_domain(domain)
                store_label = merchant or domain if is_google_link else domain

                dedup_key = f"{store_label.lower()}::{url}"
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                if is_same_store(domain, query.base_store) or (
                    merchant and is_same_store_name(merchant, query.base_store)
                ):
                    rejected.append(
                        RejectedCandidate(url=url, domain=store_label, reason="sklep bazowy")
                    )
                    continue

                if (not is_google_link and is_blocked_domain(domain)) or (
                    merchant and is_blocked_store_name(merchant)
                ):
                    rejected.append(
                        RejectedCandidate(
                            url=url,
                            domain=store_label,
                            reason="wykluczony marketplace / agregator",
                        )
                    )
                    continue

                if not is_google_link:
                    non_product_reason = classify_non_product_url(url)
                    if non_product_reason is not None:
                        rejected.append(
                            RejectedCandidate(
                                url=url,
                                domain=store_label,
                                reason=non_product_reason,
                            )
                        )
                        continue

                if (
                    not query.allow_used
                    and not is_outlet_or_used_text(query.product_name)
                    and (is_outlet_or_used_text(url) or is_outlet_or_used_text(title))
                ):
                    rejected.append(
                        RejectedCandidate(
                            url=url,
                            domain=store_label,
                            reason="oferta outlet / używana",
                        )
                    )
                    continue

                raw_price = item.get("raw_price", "")
                price = parse_price(raw_price)
                if price is None:
                    rejected.append(
                        RejectedCandidate(
                            url=url,
                            domain=store_label,
                            reason="brak ceny w wyniku Google Shopping",
                        )
                    )
                    continue

                currency = normalize_currency(None, str(raw_price))
                hybrid_warning = is_hybrid_marketplace(domain) or (
                    bool(merchant) and is_hybrid_store_name(merchant)
                )
                if not query.allow_hybrid_marketplaces and hybrid_warning:
                    rejected.append(
                        RejectedCandidate(
                            url=url,
                            domain=store_label,
                            reason="wykluczony sklep hybrydowy (ryzyko marketplace)",
                        )
                    )
                    continue

                offer_pln = to_pln(price, currency)
                if base_pln is not None and offer_pln is not None and offer_pln < base_pln:
                    rejected.append(
                        RejectedCandidate(
                            url=url,
                            domain=store_label,
                            reason=f"cena jest niższa od bazowej ({offer_pln} PLN < {base_pln} PLN)",
                        )
                    )
                    continue

                score, code_matched = compute_match_score(
                    query.product_name,
                    title,
                    product_code=query.product_code,
                )
                if not code_matched and score < 0.35:
                    rejected.append(
                        RejectedCandidate(
                            url=url,
                            domain=store_label,
                            reason=f"niskie dopasowanie nazwy ({score:.2f})",
                        )
                    )
                    continue

                if is_google_link:
                    resolved_url = self._resolve_google_shopping_url(
                        title=title,
                        merchant=merchant,
                        query=query,
                    )
                    if resolved_url is None:
                        rejected.append(
                            RejectedCandidate(
                                url=url,
                                domain=store_label,
                                reason="link Google Shopping — brak bezpośredniego adresu oferty sklepu",
                            )
                        )
                        continue

                    url = resolved_url
                    domain = extract_domain(url)
                    store_label = domain
                    hybrid_warning = is_hybrid_marketplace(domain) or (
                        bool(merchant) and is_hybrid_store_name(merchant)
                    )
                    if not query.allow_hybrid_marketplaces and hybrid_warning:
                        rejected.append(
                            RejectedCandidate(
                                url=url,
                                domain=store_label,
                                reason="wykluczony sklep hybrydowy (ryzyko marketplace)",
                            )
                        )
                        continue
                    resolved_dedup = f"{store_label.lower()}::{url}"
                    if resolved_dedup in seen_keys:
                        continue
                    seen_keys.add(resolved_dedup)

                offer = ExtractedOffer(
                    url=url,
                    domain=store_label,
                    title=title,
                    price=price,
                    currency=currency,
                    availability=Availability.IN_STOCK,
                    source="serper-shopping",
                    hybrid_marketplace_warning=hybrid_warning,
                )
                hits.append(
                    SearchHit(
                        url=url,
                        domain=store_label,
                        title=title,
                        snippet=str(item.get("content", "")).strip(),
                        engine="serper-shopping",
                        offer=offer,
                    )
                )
                if len(hits) >= query.max_candidates:
                    return queries_sent, hits, rejected, []

        return queries_sent, hits, rejected, []
