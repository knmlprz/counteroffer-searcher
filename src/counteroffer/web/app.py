"""FastAPI web API and lightweight browser UI for counteroffer search."""

from __future__ import annotations

import asyncio
import os
import re
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, Response

from ..domain.models import CounterofferQuery
from ..export import ListingExportItem, build_listing_xlsx
from ..search import DEFAULT_ENGINES, SearchError, resolve_provider_name
from ..service import (
    BaseUrlValidationError,
    base_product_to_dict,
    batch_report_to_dict,
    extract_base_product_from_url,
    find_counteroffers,
    find_counteroffers_batch,
    load_env_file,
    report_to_dict,
    resolve_query_from_inputs,
)
from .schemas import (
    BaseExtractRequest,
    BaseExtractResponse,
    BatchCounterofferRequest,
    BatchCounterofferResponse,
    CounterofferRequest,
    ExportXlsxRequest,
    SearchReportResponse,
)

_INDEX_HTML_PATH = Path(__file__).with_name("templates") / "index.html"


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    load_env_file()
    yield


app = FastAPI(
    title="Counteroffer Search API",
    version="0.1.0",
    description="Wyszukiwarka kontrofert zakupowych dla kół naukowych.",
    lifespan=_lifespan,
)


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness endpoint reporting active default search provider."""
    load_env_file()
    configured = os.environ.get("COUNTEROFFER_PROVIDER", "auto")
    return {
        "status": "ok",
        "default_provider": resolve_provider_name(configured),
    }


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    """Serve the single-page HTML interface."""
    return HTMLResponse(content=_INDEX_HTML_PATH.read_text(encoding="utf-8"))


@app.post("/api/extract-base", response_model=BaseExtractResponse)
async def extract_base_product(payload: BaseExtractRequest) -> dict:
    """Fetch a base store URL and extract product metadata for form pre-filling."""
    load_env_file()
    try:
        extracted = await asyncio.to_thread(
            extract_base_product_from_url,
            payload.url,
            allow_hybrid_marketplaces=payload.allow_hybrid_marketplaces,
        )
    except (BaseUrlValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return base_product_to_dict(extracted)


def _resolve_search_runtime(requested_provider: str) -> tuple[str, str, tuple[str, ...]]:
    provider = requested_provider
    if provider == "auto":
        provider = os.environ.get("COUNTEROFFER_PROVIDER", "auto")
    searxng_url = os.environ.get("SEARXNG_URL", "http://localhost:8080")
    engines_env = os.environ.get("SEARXNG_ENGINES", "")
    engines = (
        tuple(e.strip() for e in engines_env.split(",") if e.strip())
        if engines_env
        else DEFAULT_ENGINES
    )
    return provider, searxng_url, engines


@app.post("/api/counteroffers", response_model=SearchReportResponse)
async def search_counteroffers(payload: CounterofferRequest) -> dict:
    """Run counteroffer discovery in a worker thread without blocking the event loop."""
    load_env_file()
    provider, searxng_url, engines = _resolve_search_runtime(payload.provider)

    try:
        query, warnings = await asyncio.to_thread(
            resolve_query_from_inputs,
            base_url=payload.base_url,
            product_name=payload.product_name,
            base_store=payload.base_store,
            base_price=payload.base_price,
            base_currency=payload.base_currency,
            product_code=payload.product_code,
            max_candidates=payload.max_results,
            include_unavailable=payload.include_unavailable,
            allow_hybrid_marketplaces=payload.allow_hybrid_marketplaces,
            allow_used=payload.allow_used,
        )
        report = await asyncio.to_thread(
            find_counteroffers,
            query=query,
            provider=provider,
            searxng_url=searxng_url,
            engines=engines,
            use_cache=payload.use_cache,
        )
    except SearchError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if warnings:
        report.warnings = [*warnings, *report.warnings]
    return report_to_dict(report)


@app.post("/api/counteroffers/batch", response_model=BatchCounterofferResponse)
async def search_counteroffers_batch(payload: BatchCounterofferRequest) -> dict:
    """Run counteroffer discovery for multiple base URLs in a worker thread."""
    load_env_file()
    provider, searxng_url, engines = _resolve_search_runtime(payload.provider)

    batch_report = await asyncio.to_thread(
        find_counteroffers_batch,
        payload.urls,
        max_candidates=payload.max_results,
        include_unavailable=payload.include_unavailable,
        allow_hybrid_marketplaces=payload.allow_hybrid_marketplaces,
        allow_used=payload.allow_used,
        provider=provider,
        searxng_url=searxng_url,
        engines=engines,
        use_cache=payload.use_cache,
    )
    return batch_report_to_dict(batch_report)


def _sanitize_xlsx_filename(raw_name: str | None) -> str:
    stem = (raw_name or f"rozeznanie-rynku-{date.today().isoformat()}").strip()
    if stem.lower().endswith(".xlsx"):
        stem = stem[:-5]
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    return f"{safe or 'rozeznanie-rynku'}.xlsx"


@app.post("/api/export/xlsx")
async def export_listing_xlsx(payload: ExportXlsxRequest) -> Response:
    """Generate and stream an Excel (.xlsx) listing from submitted items."""
    export_items = [
        ListingExportItem(
            name=item.name,
            quantity=item.quantity,
            price_a=item.price_a,
            link_a=item.link_a,
            price_b=item.price_b,
            link_b=item.link_b,
            vat_rate=(item.vat_percent / Decimal("100")),
            checked_at=item.checked_at,
        )
        for item in payload.items
    ]
    xlsx_bytes = build_listing_xlsx(export_items)
    filename = _sanitize_xlsx_filename(payload.filename)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def run() -> None:
    """Console script entrypoint for `counteroffer-api`."""
    load_env_file()
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("counteroffer.web.app:app", host=host, port=port, reload=False)
