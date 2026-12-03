"""Shared search client base, query builder, and errors."""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from pathlib import Path

import requests

from ..domain.models import CounterofferQuery, RejectedCandidate, SearchHit
from ..domain.stores import (
    classify_non_product_url,
    extract_domain,
    is_blocked_domain,
    is_outlet_or_used_text,
    is_same_store,
    strip_tracking_params,
)
from .cache import SearchCache

logger = logging.getLogger(__name__)

# Includes backup general engines (bing, brave) alongside SearXNG defaults.
DEFAULT_ENGINES: tuple[str, ...] = (
    "bing",
    "brave",
    "duckduckgo",
    "google cse",
)
DEFAULT_CACHE_PATH = Path(".cache/search_cache.sqlite3")
DEFAULT_CACHE_TTL_SECONDS = 1800
_MIN_PRIMARY_HITS = 10
_QUERY_SEPARATOR_RE = re.compile(r"\s+(?:\||—|–|-|::|•)\s+")


class SearchError(RuntimeError):
    """Raised when a search provider cannot be queried or rejects the request."""


class SearxngError(SearchError):
    """Backwards-compatible alias for SearXNG-specific or general search errors."""


def _normalize_query_name(name: str) -> str:
    """Replace standalone title separators (' - ', ' | ') with spaces for cleaner search matching."""
    cleaned = _QUERY_SEPARATOR_RE.sub(" ", name.strip())
    return " ".join(cleaned.split())


def build_queries(query: CounterofferQuery) -> list[str]:
    """Build complementary 'cena' and 'sklep' search queries with clean product naming."""
    name = _normalize_query_name(query.product_name)
    code = query.product_code.strip() if query.product_code else ""
    if not code:
        return [f"{name} cena", f"{name} sklep"]

    # Long numeric barcodes (EAN/GTIN) are often absent on major store pages; keep them for fallback.
    is_numeric_barcode = code.isdigit() and len(code) >= 8
    if is_numeric_barcode and code not in name:
        return [f"{name} cena", f"{name} sklep", f'"{code}" sklep']

    pattern = re.compile(rf'(?<!")(?<!\w){re.escape(code)}(?!\w)(?!")', re.I)
    if pattern.search(name):
        primary_name = pattern.sub(f'"{code}"', name, count=1)
        queries = [f"{primary_name} cena", f"{primary_name} sklep", f'"{code}" sklep']
    elif f'"{code.lower()}"' in name.lower():
        queries = [f"{name} cena", f"{name} sklep", f'"{code}" sklep']
    else:
        # Keep a clean name-only 'sklep' query so store-specific SKUs cannot hide cross-store matches.
        queries = [f'{name} "{code}" cena', f"{name} sklep", f'"{code}" sklep']

    return list(dict.fromkeys(queries))


class BaseSearchClient(ABC):
    """Shared TTL caching, query execution, and hit-filtering pipeline for search providers."""

    provider_name: str = "base"

    def __init__(
        self,
        timeout: float = 10.0,
        session: requests.Session | None = None,
        cache_path: Path | None = None,
        cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    ) -> None:
        self.timeout = timeout
        self._session = session or requests.Session()
        self._cache = (
            SearchCache(cache_path, cache_ttl_seconds)
            if cache_path is not None and cache_ttl_seconds > 0
            else None
        )

    @abstractmethod
    def _cache_namespace(self) -> str:
        """Return a unique namespace string isolating this backend's cache keys."""

    @abstractmethod
    def _fetch_uncached(
        self,
        query_text: str,
        language: str,
    ) -> tuple[list[dict], list[tuple[str, str]]]:
        """Execute an uncached search request and return normalized (results, unresponsive)."""

    def _prepare_query(self, query_text: str) -> str:
        """Transform a planned query before sending/caching (e.g. strip operators for Serper)."""
        return query_text

    def search_with_meta(
        self,
        query_text: str,
        language: str = "pl",
    ) -> tuple[list[dict], list[tuple[str, str]]]:
        """Execute a JSON search query (with optional TTL cache) and return (results, unresponsive)."""
        prepared_query = self._prepare_query(query_text)
        cache_key = ""
        if self._cache is not None:
            cache_key = SearchCache.make_key(self._cache_namespace(), language, prepared_query)
            cached = self._cache.get(cache_key)
            if cached is not None:
                logger.debug("Search cache hit (%s) for: %s", self.provider_name, prepared_query)
                return cached

        results, unresponsive = self._fetch_uncached(prepared_query, language)
        if self._cache is not None and cache_key:
            self._cache.set(cache_key, results, unresponsive)
        return results, unresponsive

    def search(self, query_text: str, language: str = "pl") -> list[dict]:
        """Execute a search query and return normalized result items."""
        results, _ = self.search_with_meta(query_text, language=language)
        return results

    def gather_hits(
        self,
        query: CounterofferQuery,
    ) -> tuple[list[str], list[SearchHit], list[RejectedCandidate], list[tuple[str, str]]]:
        """Run primary query and fallback query only if needed, returning filtered hits."""
        planned_queries = build_queries(query)
        queries_sent: list[str] = []
        seen_urls: set[str] = set()
        hits: list[SearchHit] = []
        rejected: list[RejectedCandidate] = []
        unresponsive_seen: dict[str, str] = {}
        fallback_threshold = min(_MIN_PRIMARY_HITS, query.max_candidates)

        for idx, raw_q in enumerate(planned_queries):
            if idx > 0 and len(hits) >= fallback_threshold:
                break

            q = self._prepare_query(raw_q)
            logger.debug("Querying %s: %s", self.provider_name, q)
            queries_sent.append(q)
            raw_results, unresponsive = self.search_with_meta(q)
            for engine_name, reason in unresponsive:
                unresponsive_seen.setdefault(engine_name, reason)

            for item in raw_results:
                raw_url = str(item.get("url", "")).strip()
                url = strip_tracking_params(raw_url)
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)

                domain = extract_domain(url)
                if not domain:
                    continue

                if is_same_store(domain, query.base_store):
                    rejected.append(
                        RejectedCandidate(url=url, domain=domain, reason="sklep bazowy")
                    )
                    continue

                if is_blocked_domain(domain):
                    rejected.append(
                        RejectedCandidate(
                            url=url,
                            domain=domain,
                            reason="wykluczony marketplace / agregator",
                        )
                    )
                    continue

                non_product_reason = classify_non_product_url(url)
                if non_product_reason is not None:
                    rejected.append(
                        RejectedCandidate(
                            url=url,
                            domain=domain,
                            reason=non_product_reason,
                        )
                    )
                    continue

                hit_title = str(item.get("title", "")).strip()
                if (
                    not query.allow_used
                    and not is_outlet_or_used_text(query.product_name)
                    and (is_outlet_or_used_text(url) or is_outlet_or_used_text(hit_title))
                ):
                    rejected.append(
                        RejectedCandidate(
                            url=url,
                            domain=domain,
                            reason="oferta outlet / używana",
                        )
                    )
                    continue

                hits.append(
                    SearchHit(
                        url=url,
                        domain=domain,
                        title=hit_title,
                        snippet=str(item.get("content", "")).strip(),
                        engine=str(item.get("engine", "")).strip(),
                    )
                )

                if len(hits) >= query.max_candidates:
                    return queries_sent, hits, rejected, list(unresponsive_seen.items())

        return queries_sent, hits, rejected, list(unresponsive_seen.items())
