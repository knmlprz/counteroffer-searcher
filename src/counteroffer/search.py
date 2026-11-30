"""Search backends (SearXNG, Brave Search API, Serper), query builder, and SQLite TTL cache."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from abc import ABC, abstractmethod
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import requests

from .extractor import normalize_currency, parse_price
from .models import Availability, CounterofferQuery, ExtractedOffer, RejectedCandidate, SearchHit
from .stores import (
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
_MIN_PRIMARY_HITS = 5

BRAVE_SEARCH_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
SERPER_SEARCH_ENDPOINT = "https://google.serper.dev/search"
SERPER_SHOPPING_ENDPOINT = "https://google.serper.dev/shopping"


class SearchError(RuntimeError):
    """Raised when a search provider cannot be queried or rejects the request."""


class SearxngError(SearchError):
    """Backwards-compatible alias for SearXNG-specific or general search errors."""


def build_queries(query: CounterofferQuery) -> list[str]:
    """Build search queries quoting short model codes while deferring long numeric EANs to fallback."""
    name = query.product_name.strip()
    code = query.product_code.strip() if query.product_code else ""
    if not code:
        return [f"{name} cena"]

    # Long numeric barcodes (EAN/GTIN) are often absent on major store pages; keep them for fallback.
    is_numeric_barcode = code.isdigit() and len(code) >= 8
    if is_numeric_barcode and code not in name:
        return [f"{name} cena", f'"{code}" sklep']

    pattern = re.compile(rf'(?<!")(?<!\w){re.escape(code)}(?!\w)(?!")', re.I)
    if pattern.search(name):
        primary_name = pattern.sub(f'"{code}"', name, count=1)
        primary = f"{primary_name} cena"
    elif f'"{code.lower()}"' in name.lower():
        primary = f"{name} cena"
    else:
        primary = f'{name} "{code}" cena'

    return [primary, f'"{code}" sklep']


class _SearchCache:
    """Lightweight SQLite TTL cache for normalized search provider responses."""

    def __init__(self, db_path: Path, ttl_seconds: int) -> None:
        self.db_path = db_path
        self.ttl_seconds = ttl_seconds

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS search_cache (
                cache_key TEXT PRIMARY KEY,
                created_at REAL NOT NULL,
                results_json TEXT NOT NULL,
                unresponsive_json TEXT NOT NULL
            )
            """
        )
        return conn

    @staticmethod
    def make_key(namespace: str, language: str, query_text: str) -> str:
        raw = json.dumps([namespace, language, query_text], ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get(
        self,
        cache_key: str,
    ) -> tuple[list[dict], list[tuple[str, str]]] | None:
        if self.ttl_seconds <= 0 or not self.db_path.exists():
            return None
        cutoff = time.time() - self.ttl_seconds
        with self._connect() as conn:
            row = conn.execute(
                "SELECT created_at, results_json, unresponsive_json FROM search_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if row is None:
                return None
            created_at, results_json, unresponsive_json = row
            if created_at < cutoff:
                conn.execute("DELETE FROM search_cache WHERE cache_key = ?", (cache_key,))
                return None
            results = json.loads(results_json)
            unresponsive = [(str(item[0]), str(item[1])) for item in json.loads(unresponsive_json)]
            return results, unresponsive

    def set(
        self,
        cache_key: str,
        results: list[dict],
        unresponsive: list[tuple[str, str]],
    ) -> None:
        if self.ttl_seconds <= 0:
            return
        # Never cache transient empty responses when engines failed on CAPTCHA / rate limit.
        if not results and unresponsive:
            return
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO search_cache (cache_key, created_at, results_json, unresponsive_json)
                VALUES (?, ?, ?, ?)
                """,
                (
                    cache_key,
                    time.time(),
                    json.dumps(results, ensure_ascii=False),
                    json.dumps(unresponsive, ensure_ascii=False),
                ),
            )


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
            _SearchCache(cache_path, cache_ttl_seconds)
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
            cache_key = _SearchCache.make_key(self._cache_namespace(), language, prepared_query)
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


class SearxngClient(BaseSearchClient):
    """HTTP client for a local or remote SearXNG instance."""

    provider_name = "searxng"

    def __init__(
        self,
        base_url: str = "http://localhost:8080",
        timeout: float = 10.0,
        engines: tuple[str, ...] | list[str] | None = DEFAULT_ENGINES,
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
        self.base_url = base_url.rstrip("/") + "/"
        self.engines = tuple(e.strip() for e in engines if e.strip()) if engines else ()

    def _cache_namespace(self) -> str:
        return f"searxng:{self.base_url}:{','.join(self.engines)}"

    def _fetch_uncached(
        self,
        query_text: str,
        language: str,
    ) -> tuple[list[dict], list[tuple[str, str]]]:
        endpoint = urljoin(self.base_url, "search")
        params: dict[str, str] = {
            "q": query_text,
            "format": "json",
            "language": language,
        }
        if self.engines:
            params["engines"] = ",".join(self.engines)

        try:
            response = self._session.get(endpoint, params=params, timeout=self.timeout)
        except requests.RequestException as exc:
            raise SearxngError(
                f"Nie udało się połączyć z SearXNG pod {endpoint}: {exc}"
            ) from exc

        if response.status_code == 403:
            raise SearxngError(
                "SearXNG zwrócił 403 Forbidden. Sprawdź, czy w core-config/settings.yml "
                "w sekcji search.formats dodano 'json'."
            )
        if response.status_code >= 400:
            raise SearxngError(
                f"SearXNG zwrócił błąd HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise SearxngError("Odpowiedź SearXNG nie jest poprawnym JSON-em.") from exc

        raw_results = payload.get("results", [])
        results = raw_results if isinstance(raw_results, list) else []
        raw_unresponsive = payload.get("unresponsive_engines", [])
        unresponsive: list[tuple[str, str]] = []
        if isinstance(raw_unresponsive, list):
            for entry in raw_unresponsive:
                if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                    unresponsive.append((str(entry[0]), str(entry[1])))
        return results, unresponsive


class BraveSearchClient(BaseSearchClient):
    """HTTP client for the official Brave Web Search API."""

    provider_name = "brave"

    def __init__(
        self,
        api_key: str | None = None,
        country: str = "PL",
        count: int = 20,
        endpoint: str = BRAVE_SEARCH_ENDPOINT,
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
        self.api_key = (api_key or os.environ.get("BRAVE_API_KEY") or "").strip()
        self.country = country
        self.count = max(1, min(count, 20))
        self.endpoint = endpoint

    def _cache_namespace(self) -> str:
        return f"brave-api:{self.country}:{self.count}"

    def _fetch_uncached(
        self,
        query_text: str,
        language: str,
    ) -> tuple[list[dict], list[tuple[str, str]]]:
        if not self.api_key:
            raise SearchError(
                "Brak klucza Brave Search API. Ustaw zmienną BRAVE_API_KEY albo przekaż --api-key."
            )

        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "X-Subscription-Token": self.api_key,
        }
        params = {
            "q": query_text,
            "country": self.country,
            "search_lang": language,
            "count": str(self.count),
        }
        try:
            response = self._session.get(
                self.endpoint,
                headers=headers,
                params=params,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise SearchError(f"Błąd połączenia z Brave Search API: {exc}") from exc

        if response.status_code in (401, 403):
            raise SearchError(
                f"Brave Search API odrzucił klucz (HTTP {response.status_code}). Sprawdź BRAVE_API_KEY."
            )
        if response.status_code == 429:
            raise SearchError("Brave Search API zwrócił 429 (przekroczony limit zapytań).")
        if response.status_code >= 400:
            raise SearchError(
                f"Brave Search API zwrócił błąd HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise SearchError("Odpowiedź Brave Search API nie jest poprawnym JSON-em.") from exc

        web_block = payload.get("web") or {}
        raw_results = web_block.get("results", []) if isinstance(web_block, dict) else []
        normalized = [
            {
                "url": item.get("url", ""),
                "title": item.get("title", ""),
                "content": item.get("description", ""),
                "engine": "brave-api",
            }
            for item in raw_results
            if isinstance(item, dict)
        ]
        return normalized, []


class SerperClient(BaseSearchClient):
    """HTTP client for the Serper.dev Google Search API."""

    provider_name = "serper"

    def __init__(
        self,
        api_key: str | None = None,
        country: str = "pl",
        num: int = 10,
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
        return f"serper:{self.country}:{self.num}"

    def _prepare_query(self, query_text: str) -> str:
        # Serper free accounts reject exact-match quotes ("...") and certain operators.
        return " ".join(query_text.replace('"', "").split())

    def _fetch_uncached(
        self,
        query_text: str,
        language: str,
    ) -> tuple[list[dict], list[tuple[str, str]]]:
        if not self.api_key:
            raise SearchError(
                "Brak klucza Serper API. Ustaw zmienną SERPER_API_KEY albo przekaż --api-key."
            )

        headers = {
            "X-API-KEY": self.api_key,
            "Content-Type": "application/json",
        }
        body = {
            "q": query_text,
            "gl": self.country,
            "hl": language,
            "num": self.num,
        }
        try:
            response = self._session.post(
                self.endpoint,
                headers=headers,
                json=body,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise SearchError(f"Błąd połączenia z Serper API: {exc}") from exc

        if response.status_code in (401, 403):
            raise SearchError(
                f"Serper API odrzucił klucz (HTTP {response.status_code}). Sprawdź SERPER_API_KEY."
            )
        if response.status_code == 429:
            raise SearchError("Serper API zwrócił 429 (przekroczony limit zapytań).")
        if response.status_code >= 400:
            raise SearchError(
                f"Serper API zwrócił błąd HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise SearchError("Odpowiedź Serper API nie jest poprawnym JSON-em.") from exc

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


class SerperShoppingClient(BaseSearchClient):
    """HTTP client for the Serper.dev Google Shopping API (direct merchant prices, no HTML scraping)."""

    provider_name = "serper-shopping"

    def __init__(
        self,
        api_key: str | None = None,
        country: str = "pl",
        num: int = 10,
        endpoint: str = SERPER_SHOPPING_ENDPOINT,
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
        return f"serper-shopping:{self.country}:{self.num}"

    def _prepare_query(self, query_text: str) -> str:
        return " ".join(query_text.replace('"', "").split())

    def _fetch_uncached(
        self,
        query_text: str,
        language: str,
    ) -> tuple[list[dict], list[tuple[str, str]]]:
        if not self.api_key:
            raise SearchError(
                "Brak klucza Serper API. Ustaw zmienną SERPER_API_KEY albo przekaż --api-key."
            )

        headers = {
            "X-API-KEY": self.api_key,
            "Content-Type": "application/json",
        }
        body = {
            "q": query_text,
            "gl": self.country,
            "hl": language,
            "num": self.num,
        }
        try:
            response = self._session.post(
                self.endpoint,
                headers=headers,
                json=body,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise SearchError(f"Błąd połączenia z Serper Shopping API: {exc}") from exc

        if response.status_code in (401, 403):
            raise SearchError(
                f"Serper API odrzucił klucz (HTTP {response.status_code}). Sprawdź SERPER_API_KEY."
            )
        if response.status_code == 429:
            raise SearchError("Serper API zwrócił 429 (przekroczony limit zapytań).")
        if response.status_code >= 400:
            raise SearchError(
                f"Serper Shopping API zwrócił błąd HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise SearchError("Odpowiedź Serper Shopping API nie jest poprawnym JSON-em.") from exc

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

    def gather_hits(
        self,
        query: CounterofferQuery,
    ) -> tuple[list[str], list[SearchHit], list[RejectedCandidate], list[tuple[str, str]]]:
        """Query Google Shopping via Serper and return pre-extracted offers directly."""
        # Strip trailing 'cena'/'sklep' helper words for cleaner Google Shopping matching.
        raw_queries = build_queries(query)
        shopping_queries = [
            re.sub(r"\s+(cena|sklep)$", "", q, flags=re.I).strip() for q in raw_queries
        ]
        queries_sent: list[str] = []
        seen_keys: set[str] = set()
        hits: list[SearchHit] = []
        rejected: list[RejectedCandidate] = []
        fallback_threshold = min(_MIN_PRIMARY_HITS, query.max_candidates)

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
                is_google_link = domain in ("google.com", "google.pl") or domain.endswith(
                    (".google.com", ".google.pl")
                )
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


def resolve_provider_name(provider: str = "auto") -> str:
    """Resolve 'auto' to serper -> brave -> searxng based on configured API keys."""
    normalized = provider.strip().lower()
    if normalized != "auto":
        return normalized
    if os.environ.get("SERPER_API_KEY", "").strip():
        return "serper"
    if os.environ.get("BRAVE_API_KEY", "").strip():
        return "brave"
    return "searxng"


def create_search_client(
    provider: str = "auto",
    api_key: str | None = None,
    searxng_url: str = "http://localhost:8080",
    engines: tuple[str, ...] | list[str] | None = DEFAULT_ENGINES,
    timeout: float = 10.0,
    cache_path: Path | None = None,
    cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
) -> BaseSearchClient:
    """Instantiate the configured search backend client."""
    resolved = resolve_provider_name(provider)
    if resolved == "brave":
        return BraveSearchClient(
            api_key=api_key,
            timeout=timeout,
            cache_path=cache_path,
            cache_ttl_seconds=cache_ttl_seconds,
        )
    if resolved == "serper":
        return SerperClient(
            api_key=api_key,
            timeout=timeout,
            cache_path=cache_path,
            cache_ttl_seconds=cache_ttl_seconds,
        )
    if resolved == "serper-shopping":
        return SerperShoppingClient(
            api_key=api_key,
            timeout=timeout,
            cache_path=cache_path,
            cache_ttl_seconds=cache_ttl_seconds,
        )
    if resolved == "searxng":
        return SearxngClient(
            base_url=searxng_url,
            timeout=timeout,
            engines=engines,
            cache_path=cache_path,
            cache_ttl_seconds=cache_ttl_seconds,
        )
    raise ValueError(f"Nieznany dostawca wyszukiwania: {provider}")
