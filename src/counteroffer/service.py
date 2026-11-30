"""Orchestration service reusable by both the CLI and a future FastAPI layer."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from curl_cffi import requests as curl_requests

from .domain.matcher import evaluate_candidate, rank_counteroffers
from .domain.models import (
    CounterofferQuery,
    RankedCounteroffer,
    RejectedCandidate,
    SearchReport,
)
from .extraction import fetch_and_extract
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


def load_env_file(env_path: Path = Path(".env")) -> None:
    """Load non-empty KEY=VALUE pairs from a local .env file without overriding shell env."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and value:
            os.environ.setdefault(key, value)


def report_to_dict(report: SearchReport) -> dict:
    """Serialize a SearchReport into a JSON-compatible dictionary."""
    return {
        "query": {
            "product_name": report.query.product_name,
            "base_store": report.query.base_store,
            "base_price": str(report.query.base_price),
            "base_currency": report.query.base_currency,
            "product_code": report.query.product_code,
        },
        "provider": report.provider,
        "queries_sent": report.queries_sent,
        "unresponsive_engines": [
            {"engine": engine, "reason": reason}
            for engine, reason in report.unresponsive_engines
        ],
        "counteroffers": [
            {
                "domain": item.offer.domain,
                "title": item.offer.title,
                "price": str(item.offer.price),
                "currency": item.offer.currency,
                "price_pln": str(item.offer.price_pln),
                "price_diff_pln": str(item.price_diff_pln),
                "price_ratio": item.price_ratio,
                "availability": item.offer.availability.value,
                "match_score": item.match_score,
                "code_matched": item.code_matched,
                "source": item.offer.source,
                "is_promotional": item.offer.is_promotional,
                "promo_price": str(item.offer.promo_price) if item.offer.promo_price else None,
                "hybrid_marketplace_warning": item.offer.hybrid_marketplace_warning,
                "url": item.offer.url,
            }
            for item in report.counteroffers
        ],
        "rejected": [
            {"domain": r.domain, "reason": r.reason, "url": r.url}
            for r in report.rejected
        ],
    }
