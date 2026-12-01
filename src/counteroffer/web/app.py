"""FastAPI web API and lightweight browser UI for counteroffer search."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from ..domain.models import CounterofferQuery
from ..search import DEFAULT_ENGINES, SearchError, resolve_provider_name
from ..service import (
    BaseUrlValidationError,
    base_product_to_dict,
    extract_base_product_from_url,
    find_counteroffers,
    load_env_file,
    report_to_dict,
    resolve_query_from_inputs,
)
from .schemas import (
    BaseExtractRequest,
    BaseExtractResponse,
    CounterofferRequest,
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


@app.post("/api/counteroffers", response_model=SearchReportResponse)
async def search_counteroffers(payload: CounterofferRequest) -> dict:
    """Run counteroffer discovery in a worker thread without blocking the event loop."""
    load_env_file()
    provider = payload.provider
    if provider == "auto":
        provider = os.environ.get("COUNTEROFFER_PROVIDER", "auto")

    searxng_url = os.environ.get("SEARXNG_URL", "http://localhost:8080")
    engines_env = os.environ.get("SEARXNG_ENGINES", "")
    engines = (
        tuple(e.strip() for e in engines_env.split(",") if e.strip())
        if engines_env
        else DEFAULT_ENGINES
    )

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


def run() -> None:
    """Console script entrypoint for `counteroffer-api`."""
    load_env_file()
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("counteroffer.web.app:app", host=host, port=port, reload=False)
