"""SearXNG HTTP search backend."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urljoin

import requests

from .base import (
    DEFAULT_CACHE_TTL_SECONDS,
    DEFAULT_ENGINES,
    BaseSearchClient,
    SearxngError,
)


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
