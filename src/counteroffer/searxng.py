"""Backwards-compatible exports for SearXNG and search backends."""

from .search import (
    DEFAULT_CACHE_PATH,
    DEFAULT_CACHE_TTL_SECONDS,
    DEFAULT_ENGINES,
    BaseSearchClient,
    BraveSearchClient,
    SearchError,
    SearxngClient,
    SearxngError,
    SerperClient,
    SerperShoppingClient,
    build_queries,
    create_search_client,
)

__all__ = [
    "BaseSearchClient",
    "BraveSearchClient",
    "DEFAULT_CACHE_PATH",
    "DEFAULT_CACHE_TTL_SECONDS",
    "DEFAULT_ENGINES",
    "SearchError",
    "SearxngClient",
    "SearxngError",
    "SerperClient",
    "SerperShoppingClient",
    "build_queries",
    "create_search_client",
]
