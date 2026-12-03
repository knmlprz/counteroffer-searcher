"""Brave Web Search API backend."""

from __future__ import annotations

import os
from pathlib import Path

import requests

from .base import DEFAULT_CACHE_TTL_SECONDS, BaseSearchClient, SearchError

BRAVE_SEARCH_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"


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
