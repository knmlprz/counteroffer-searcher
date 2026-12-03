"""Search provider factory and public exports."""

from __future__ import annotations

import os
from pathlib import Path

from .base import (
    DEFAULT_CACHE_PATH,
    DEFAULT_CACHE_TTL_SECONDS,
    DEFAULT_ENGINES,
    BaseSearchClient,
    SearchError,
    SearxngError,
    build_queries,
)
from .brave import BRAVE_SEARCH_ENDPOINT, BraveSearchClient
from .cache import SearchCache
from .searxng import SearxngClient
from .serper import (
    SERPER_SEARCH_ENDPOINT,
    SERPER_SHOPPING_ENDPOINT,
    SerperClient,
    SerperShoppingClient,
)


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


__all__ = [
    "BRAVE_SEARCH_ENDPOINT",
    "BaseSearchClient",
    "BraveSearchClient",
    "DEFAULT_CACHE_PATH",
    "DEFAULT_CACHE_TTL_SECONDS",
    "DEFAULT_ENGINES",
    "SERPER_SEARCH_ENDPOINT",
    "SERPER_SHOPPING_ENDPOINT",
    "SearchCache",
    "SearchError",
    "SearxngClient",
    "SearxngError",
    "SerperClient",
    "SerperShoppingClient",
    "build_queries",
    "create_search_client",
    "resolve_provider_name",
]
