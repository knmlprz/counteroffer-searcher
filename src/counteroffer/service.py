"""Orchestration service reusable by both the CLI and a future FastAPI layer."""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

from curl_cffi import requests as curl_requests

from .domain.matcher import evaluate_candidate, rank_counteroffers, to_pln
from .domain.models import (
    Availability,
    BaseProductExtraction,
    BatchItemResult,
    BatchSearchReport,
    CounterofferQuery,
    RankedCounteroffer,
    RejectedCandidate,
    SearchReport,
)
from .domain.stores import (
    extract_domain,
    is_blocked_domain,
    is_hybrid_marketplace,
    strip_tracking_params,
)
from .extraction import (
    extract_clean_title_from_html,
    extract_offer_from_html,
    extract_partial_from_html,
    fetch_and_extract,
    fetch_html_page,
)
from .search import (
    DEFAULT_CACHE_PATH,
    DEFAULT_CACHE_TTL_SECONDS,
    DEFAULT_ENGINES,
    SearchError,
    create_search_client,
)

_LIST_PREFIX_RE = re.compile(r"^(?:[-*•]\s+|\d+[.)]\s+)")
_INLINE_COMMENT_RE = re.compile(r"\s+#.*$")


class BaseUrlValidationError(ValueError):
    """Raised when a base offer URL is invalid or points to a disallowed marketplace."""


def normalize_base_url(raw_url: str) -> str:
    """Validate and normalize a user-supplied base product URL."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise BaseUrlValidationError("Podaj poprawny adres URL oferty bazowej.")

    if "://" in cleaned:
        parsed = urlparse(cleaned)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise BaseUrlValidationError("Obsługiwane są wyłącznie linki http:// oraz https://.")
        normalized = cleaned
    else:
        normalized = f"https://{cleaned}"
        parsed = urlparse(normalized)

    domain = extract_domain(normalized)
    if not domain or "." not in domain:
        raise BaseUrlValidationError("Podaj pełny, poprawny adres URL oferty bazowej.")

    return strip_tracking_params(normalized)


def _dedup_url_key(raw_url: str) -> str:
    try:
        return normalize_base_url(raw_url)
    except BaseUrlValidationError:
        return raw_url.strip()


def parse_urls_text(raw_text: str, *, deduplicate: bool = True) -> list[str]:
    """Parse one or more URLs from plain text (one per line or whitespace-separated).

    Ignores blank lines, lines starting with `#`, inline comments preceded by whitespace,
    and common bullet/numbered list prefixes (`- `, `* `, `1. `). Commas inside URLs
    (such as `empik.com/produkt,123,p`) are preserved.
    """
    urls: list[str] = []
    seen: set[str] = set()

    for raw_line in raw_text.splitlines():
        line = raw_line.lstrip("\ufeff").strip()
        if not line or line.startswith("#"):
            continue
        line = _INLINE_COMMENT_RE.sub("", line).strip()
        if not line:
            continue
        line = _LIST_PREFIX_RE.sub("", line).strip()
        if not line:
            continue

        for token in line.split():
            cleaned = token.strip().strip("<>\"'")
            if not cleaned:
                continue
            if deduplicate:
                key = _dedup_url_key(cleaned)
                if key in seen:
                    continue
                seen.add(key)
            urls.append(cleaned)

    return urls


def load_urls_from_file(path: Path, *, deduplicate: bool = True) -> list[str]:
    """Load and parse a list of base product URLs from a UTF-8 text file."""
    if not path.is_file():
        raise FileNotFoundError(f"Nie znaleziono pliku z linkami: {path}")
    return parse_urls_text(path.read_text(encoding="utf-8-sig"), deduplicate=deduplicate)


def _validate_base_store_domain(domain: str, allow_hybrid_marketplaces: bool) -> list[str]:
    """Validate base store domain against marketplace blocklist and hybrid rules."""
    if is_blocked_domain(domain):
        raise BaseUrlValidationError(
            f"Link pochodzi z marketplace lub agregatora ofert ({domain}). "
            "Wybierz ofertę z innego, bezpośredniego sklepu."
        )
    if is_hybrid_marketplace(domain):
        if not allow_hybrid_marketplaces:
            raise BaseUrlValidationError(
                f"Sklep {domain} jest sklepem hybrydowym (zawiera oferty zewnętrznych sprzedawców). "
                "Wybierz inny sklep lub odznacz opcję odrzucania sklepów hybrydowych."
            )
        return [
            f"Sklep {domain} jest sklepem hybrydowym — upewnij się, że oferta bazowa pochodzi "
            "bezpośrednio od sklepu, a nie od zewnętrznego sprzedawcy."
        ]
    return []


def extract_base_product_from_url(
    raw_url: str,
    timeout: float = 10.0,
    allow_hybrid_marketplaces: bool = True,
) -> BaseProductExtraction:
    """Fetch a base product URL and extract regular price, cleaned title, store, and code."""
    url = normalize_base_url(raw_url)
    domain = extract_domain(url)
    warnings = _validate_base_store_domain(domain, allow_hybrid_marketplaces)

    final_url, content, fetch_error = fetch_html_page(url, timeout=timeout)
    final_domain = extract_domain(final_url) or domain
    if final_domain != domain:
        warnings = _validate_base_store_domain(final_domain, allow_hybrid_marketplaces)
        domain = final_domain

    if fetch_error or content is None:
        return BaseProductExtraction(
            url=final_url,
            base_store=domain,
            hybrid_marketplace_warning=is_hybrid_marketplace(domain),
            warnings=warnings,
            error=(
                f"Nie udało się pobrać strony ({fetch_error or 'brak odpowiedzi'}). "
                "Uzupełnij brakujące pola ręcznie."
            ),
        )

    offer = extract_offer_from_html(final_url, domain, content)
    if offer is not None:
        cleaned_title = extract_clean_title_from_html(content, domain, fallback=offer.title) or offer.title
        missing_title_err = None if cleaned_title else "Nie udało się odczytać nazwy produktu — wpisz ją ręcznie."
        offer_warnings = list(warnings)
        if offer.availability == Availability.OUT_OF_STOCK:
            offer_warnings.append("Produkt na podanej stronie jest oznaczony jako niedostępny.")
        elif offer.availability == Availability.PREORDER:
            offer_warnings.append("Produkt na podanej stronie ma status przedsprzedaży.")
        return BaseProductExtraction(
            url=final_url,
            base_store=domain,
            product_name=cleaned_title or None,
            base_price=offer.price,
            base_currency=offer.currency,
            product_code=offer.sku,
            availability=offer.availability,
            hybrid_marketplace_warning=offer.hybrid_marketplace_warning,
            warnings=offer_warnings,
            error=missing_title_err,
        )

    partial_name, partial_sku, partial_avail = extract_partial_from_html(domain, content)
    partial_warnings = list(warnings)
    if partial_avail == Availability.OUT_OF_STOCK:
        partial_warnings.append("Produkt na podanej stronie jest oznaczony jako niedostępny.")
    return BaseProductExtraction(
        url=final_url,
        base_store=domain,
        product_name=partial_name,
        base_price=None,
        base_currency="PLN",
        product_code=partial_sku,
        availability=partial_avail,
        hybrid_marketplace_warning=is_hybrid_marketplace(domain),
        warnings=partial_warnings,
        error=(
            "Nie udało się odczytać ceny ze strony (np. cena ładowana przez JavaScript). "
            "Uzupełnij brakujące pola ręcznie."
        ),
    )


def resolve_query_from_inputs(
    *,
    base_url: str | None = None,
    product_name: str | None = None,
    base_store: str | None = None,
    base_price: Decimal | None = None,
    base_currency: str | None = None,
    product_code: str | None = None,
    max_candidates: int = 15,
    include_unavailable: bool = False,
    allow_hybrid_marketplaces: bool = True,
    allow_used: bool = False,
    request_timeout: float = 10.0,
) -> tuple[CounterofferQuery, list[str]]:
    """Build a CounterofferQuery from manual fields, a base URL, or a combination of both."""
    cleaned_url = (base_url or "").strip() or None
    cleaned_name = (product_name or "").strip() or None
    cleaned_store = (base_store or "").strip() or None
    cleaned_currency = (base_currency or "").strip().upper() or None
    cleaned_code = (product_code or "").strip() or None

    warnings: list[str] = []
    resolved_url: str | None = None

    if cleaned_url is not None:
        resolved_url = normalize_base_url(cleaned_url)
        url_domain = extract_domain(resolved_url)
        warnings = _validate_base_store_domain(url_domain, allow_hybrid_marketplaces)

        # Avoid redundant network fetch (and preserve manual edits like clearing product_code)
        # when all required base fields are already provided by the caller.
        if not (cleaned_name and cleaned_store and base_price is not None):
            extracted = extract_base_product_from_url(
                resolved_url,
                timeout=request_timeout,
                allow_hybrid_marketplaces=allow_hybrid_marketplaces,
            )
            resolved_url = extracted.url
            warnings = list(extracted.warnings)
            cleaned_name = cleaned_name or extracted.product_name
            cleaned_store = cleaned_store or extracted.base_store
            if base_price is None:
                base_price = extracted.base_price
            cleaned_currency = cleaned_currency or extracted.base_currency or "PLN"

            missing: list[str] = []
            if not cleaned_name:
                missing.append("nazwę produktu")
            if not cleaned_store:
                missing.append("sklep bazowy")
            if base_price is None:
                missing.append("cenę bazową")
            if missing:
                prefix = extracted.error or "Nie udało się pobrać wszystkich danych z linku."
                raise ValueError(f"{prefix} Brakuje pól: {', '.join(missing)}.")
        else:
            cleaned_currency = cleaned_currency or "PLN"
    else:
        if not cleaned_name or not cleaned_store or base_price is None:
            raise ValueError(
                "Podaj nazwę przedmiotu, sklep bazowy i cenę bazową albo wklej link do oferty."
            )
        cleaned_currency = cleaned_currency or "PLN"

    if base_price <= 0:
        raise ValueError("Cena bazowa musi być większa od zera.")

    return (
        CounterofferQuery(
            product_name=cleaned_name,
            base_store=cleaned_store,
            base_price=base_price,
            base_currency=cleaned_currency,
            product_code=cleaned_code,
            base_url=resolved_url,
            max_candidates=max_candidates,
            include_unavailable=include_unavailable,
            allow_hybrid_marketplaces=allow_hybrid_marketplaces,
            allow_used=allow_used,
        ),
        warnings,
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


def find_counteroffers_batch(
    urls: Sequence[str],
    *,
    max_candidates: int = 15,
    include_unavailable: bool = False,
    allow_hybrid_marketplaces: bool = True,
    allow_used: bool = False,
    provider: str = "auto",
    api_key: str | None = None,
    searxng_url: str = "http://localhost:8080",
    max_workers: int = 6,
    request_timeout: float = 10.0,
    engines: tuple[str, ...] | list[str] | None = DEFAULT_ENGINES,
    use_cache: bool = True,
    cache_path: Path = DEFAULT_CACHE_PATH,
    cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
) -> BatchSearchReport:
    """Resolve and search counteroffers for multiple base URLs sequentially."""
    items: list[BatchItemResult] = []
    for raw_url in urls:
        cleaned_url = raw_url.strip()
        if not cleaned_url:
            continue
        try:
            query, warnings = resolve_query_from_inputs(
                base_url=cleaned_url,
                max_candidates=max_candidates,
                include_unavailable=include_unavailable,
                allow_hybrid_marketplaces=allow_hybrid_marketplaces,
                allow_used=allow_used,
                request_timeout=request_timeout,
            )
        except ValueError as exc:
            items.append(BatchItemResult(url=cleaned_url, error=str(exc)))
            continue

        resolved_url = query.base_url or cleaned_url
        try:
            report = find_counteroffers(
                query=query,
                provider=provider,
                api_key=api_key,
                searxng_url=searxng_url,
                max_workers=max_workers,
                request_timeout=request_timeout,
                engines=engines,
                use_cache=use_cache,
                cache_path=cache_path,
                cache_ttl_seconds=cache_ttl_seconds,
            )
        except SearchError as exc:
            items.append(
                BatchItemResult(url=resolved_url, error=str(exc), warnings=list(warnings))
            )
            continue

        if warnings:
            report.warnings = [*warnings, *report.warnings]
        items.append(
            BatchItemResult(
                url=resolved_url,
                report=report,
                warnings=list(report.warnings),
            )
        )

    return BatchSearchReport(items=items)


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


def base_product_to_dict(extracted: BaseProductExtraction) -> dict:
    """Serialize a BaseProductExtraction into a JSON-compatible dictionary."""
    return {
        "url": extracted.url,
        "base_store": extracted.base_store,
        "product_name": extracted.product_name,
        "base_price": str(extracted.base_price) if extracted.base_price is not None else None,
        "base_currency": extracted.base_currency,
        "product_code": extracted.product_code,
        "availability": extracted.availability.value,
        "hybrid_marketplace_warning": extracted.hybrid_marketplace_warning,
        "warnings": list(extracted.warnings),
        "error": extracted.error,
    }


def report_to_dict(report: SearchReport) -> dict:
    """Serialize a SearchReport into a JSON-compatible dictionary."""
    base_price_pln = to_pln(report.query.base_price, report.query.base_currency)
    return {
        "query": {
            "product_name": report.query.product_name,
            "base_store": report.query.base_store,
            "base_price": str(report.query.base_price),
            "base_currency": report.query.base_currency,
            "base_price_pln": str(base_price_pln) if base_price_pln is not None else None,
            "product_code": report.query.product_code,
            "base_url": report.query.base_url,
        },
        "provider": report.provider,
        "queries_sent": report.queries_sent,
        "warnings": list(report.warnings),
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


def batch_report_to_dict(batch_report: BatchSearchReport) -> dict:
    """Serialize a BatchSearchReport into a JSON-compatible dictionary."""
    succeeded = sum(1 for item in batch_report.items if item.report is not None and item.error is None)
    failed = len(batch_report.items) - succeeded
    return {
        "total": len(batch_report.items),
        "succeeded": succeeded,
        "failed": failed,
        "items": [
            {
                "url": item.url,
                "ok": item.report is not None and item.error is None,
                "error": item.error,
                "warnings": list(item.warnings),
                "report": report_to_dict(item.report) if item.report is not None else None,
            }
            for item in batch_report.items
        ],
    }
