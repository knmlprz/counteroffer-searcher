"""Orchestration service reusable by both the CLI and a future FastAPI layer."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed

from pathlib import Path

from curl_cffi import requests as curl_requests

from .extractor import fetch_and_extract
from .matcher import evaluate_candidate, rank_counteroffers
from .models import (
    CounterofferQuery,
    RankedCounteroffer,
    RejectedCandidate,
    SearchReport,
)
from .search import (
    DEFAULT_CACHE_PATH,
    DEFAULT_CACHE_TTL_SECONDS,
    DEFAULT_ENGINES,
    create_search_client,
)


def find_counteroffers(
    query: CounterofferQuery,
    provider: str = "auto",
    api_key: str | None = None,
    searxng_url: str = "http://localhost:8080",
    max_workers: int = 6,
    request_timeout: float = 10.0,
    engines: tuple[str, ...] | list[str] | None = DEFAULT_ENGINES,
    use_cache: bool = True,
    cache_path: Path = DEFAULT_CACHE_PATH,
    cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
) -> SearchReport:
    """Search configured provider, fetch candidate pages, extract prices, and rank counteroffers."""
    client = create_search_client(
        provider=provider,
        api_key=api_key,
        searxng_url=searxng_url,
        engines=engines,
        timeout=request_timeout,
        cache_path=cache_path if use_cache else None,
        cache_ttl_seconds=cache_ttl_seconds,
    )
    queries_sent, hits, rejected, unresponsive_engines = client.gather_hits(query)

    accepted: list[RankedCounteroffer] = []
    if not hits:
        return SearchReport(
            query=query,
            provider=client.provider_name,
            queries_sent=queries_sent,
            counteroffers=[],
            rejected=rejected,
            unresponsive_engines=unresponsive_engines,
        )

    def _process_hit(hit):
        if hit.offer is not None:
            return hit, (hit.offer, None)
        with curl_requests.Session(impersonate="chrome") as session:
            return hit, fetch_and_extract(hit, timeout=request_timeout, session=session)

    def _collect_offers(hit_list) -> None:
        if not hit_list:
            return
        with ThreadPoolExecutor(max_workers=min(max_workers, len(hit_list))) as pool:
            futures = [pool.submit(_process_hit, hit) for hit in hit_list]
            for future in as_completed(futures):
                hit, (offer, extract_error) = future.result()
                if offer is None:
                    rejected.append(
                        RejectedCandidate(
                            url=hit.url,
                            domain=hit.domain,
                            reason=extract_error or "nieznany błąd ekstrakcji",
                        )
                    )
                    continue

                ranked, reject_reason = evaluate_candidate(offer, query)
                if ranked is None:
                    rejected.append(
                        RejectedCandidate(
                            url=offer.url,
                            domain=offer.domain,
                            reason=reject_reason or "odrzucono",
                        )
                    )
                    continue

                accepted.append(ranked)

    _collect_offers(hits)

    # When Serper organic search yields 0 valid offers (e.g. WAF 403s), enrich from Serper Shopping.
    provider_used = client.provider_name
    if not accepted and client.provider_name == "serper":
        shopping_client = create_search_client(
            provider="serper-shopping",
            api_key=api_key,
            timeout=request_timeout,
            cache_path=cache_path if use_cache else None,
            cache_ttl_seconds=cache_ttl_seconds,
        )
        s_queries, s_hits, s_rejected, s_unresponsive = shopping_client.gather_hits(query)
        queries_sent.extend(s_queries)
        rejected.extend(s_rejected)
        unresponsive_engines.extend(s_unresponsive)
        _collect_offers(s_hits)
        if accepted or s_hits:
            provider_used = "serper+shopping"

    return SearchReport(
        query=query,
        provider=provider_used,
        queries_sent=queries_sent,
        counteroffers=rank_counteroffers(accepted),
        rejected=rejected,
        unresponsive_engines=unresponsive_engines,
    )
