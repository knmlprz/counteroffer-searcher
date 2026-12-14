"""Pydantic request and response schemas for the FastAPI layer."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from ..service import parse_urls_text


class BaseExtractRequest(BaseModel):
    """Request payload for extracting base product details from a store URL."""

    url: str = Field(..., min_length=1, max_length=2000)
    allow_hybrid_marketplaces: bool = True

    @field_validator("url")
    @classmethod
    def _strip_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Pole nie może być puste.")
        return cleaned


class BaseExtractResponse(BaseModel):
    """Extracted base product metadata (partial or complete) for form autofill."""

    url: str
    base_store: str
    product_name: str | None = None
    base_price: str | None = None
    base_currency: str = "PLN"
    product_code: str | None = None
    availability: str = "unknown"
    hybrid_marketplace_warning: bool = False
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None


class CounterofferRequest(BaseModel):
    """Request payload for searching higher-priced counteroffers."""

    base_url: str | None = Field(None, max_length=2000)
    product_name: str | None = Field(None, max_length=200)
    base_store: str | None = Field(None, max_length=200)
    base_price: Decimal | None = Field(None, gt=0)
    base_currency: str | None = Field(None, min_length=3, max_length=3)
    product_code: str | None = Field(None, max_length=80)
    provider: Literal["auto", "searxng", "brave", "serper", "serper-shopping"] = "auto"
    max_results: int = Field(15, ge=1, le=50)
    include_unavailable: bool = False
    allow_hybrid_marketplaces: bool = True
    allow_used: bool = False
    use_cache: bool = True

    @field_validator("base_url", "product_name", "base_store", "base_currency", "product_code")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("base_currency")
    @classmethod
    def _upper_currency(cls, value: str | None) -> str | None:
        return value.upper() if value is not None else None

    @model_validator(mode="after")
    def _require_manual_fields_without_url(self) -> "CounterofferRequest":
        if not self.base_url:
            if not self.product_name or not self.base_store or self.base_price is None:
                raise ValueError(
                    "Podaj nazwę przedmiotu, sklep bazowy i cenę bazową albo wklej link bazowy."
                )
        return self


class QuerySummaryResponse(BaseModel):
    product_name: str
    base_store: str
    base_price: str
    base_currency: str
    base_price_pln: str | None = None
    product_code: str | None
    base_url: str | None = None


class UnresponsiveEngineResponse(BaseModel):
    engine: str
    reason: str


class CounterofferItemResponse(BaseModel):
    domain: str
    title: str
    price: str
    currency: str
    price_pln: str | None
    price_diff_pln: str
    price_ratio: float
    availability: str
    match_score: float
    code_matched: bool
    source: str
    is_promotional: bool
    promo_price: str | None
    hybrid_marketplace_warning: bool
    url: str


class RejectedCandidateResponse(BaseModel):
    domain: str
    reason: str
    url: str


class SearchReportResponse(BaseModel):
    query: QuerySummaryResponse
    provider: str
    queries_sent: list[str]
    warnings: list[str] = Field(default_factory=list)
    unresponsive_engines: list[UnresponsiveEngineResponse]
    counteroffers: list[CounterofferItemResponse]
    rejected: list[RejectedCandidateResponse]


class BatchCounterofferRequest(BaseModel):
    """Request payload for searching counteroffers across multiple base URLs."""

    urls: list[str] = Field(default_factory=list, max_length=100)
    urls_text: str | None = Field(None, max_length=50000)
    provider: Literal["auto", "searxng", "brave", "serper", "serper-shopping"] = "auto"
    max_results: int = Field(15, ge=1, le=50)
    include_unavailable: bool = False
    allow_hybrid_marketplaces: bool = True
    allow_used: bool = False
    use_cache: bool = True

    @model_validator(mode="after")
    def _merge_and_validate_urls(self) -> "BatchCounterofferRequest":
        chunks: list[str] = []
        if self.urls:
            chunks.append("\n".join(self.urls))
        if self.urls_text:
            chunks.append(self.urls_text)
        merged = parse_urls_text("\n".join(chunks), deduplicate=True)
        if not merged:
            raise ValueError("Podaj co najmniej jeden link w polu urls lub urls_text.")
        if len(merged) > 100:
            raise ValueError("Maksymalna liczba linków w jednym zapytaniu wsadowym to 100.")
        self.urls = merged
        return self


class BatchCounterofferItemResponse(BaseModel):
    url: str
    ok: bool
    error: str | None = None
    warnings: list[str] = Field(default_factory=list)
    report: SearchReportResponse | None = None


class BatchCounterofferResponse(BaseModel):
    total: int
    succeeded: int
    failed: int
    items: list[BatchCounterofferItemResponse]


class ExportListingItemRequest(BaseModel):
    """Single item row submitted for Excel listing export."""

    name: str = Field(..., min_length=1, max_length=300)
    quantity: Decimal = Field(..., gt=0, le=100000)
    price_a: Decimal = Field(..., gt=0)
    link_a: str = Field(..., min_length=1, max_length=2000)
    price_b: Decimal = Field(..., gt=0)
    link_b: str = Field(..., min_length=1, max_length=2000)
    vat_percent: Decimal = Field(Decimal("23"), ge=0, le=100)
    checked_at: str | None = Field(None, max_length=32)

    @field_validator("name", "link_a", "link_b", "checked_at")
    @classmethod
    def _strip_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def _require_non_empty_links_and_name(self) -> "ExportListingItemRequest":
        if not self.name or not self.link_a or not self.link_b:
            raise ValueError("Nazwa oraz pola Link A i Link B nie mogą być puste.")
        return self


class ExportXlsxRequest(BaseModel):
    """Request payload for stateless Excel (.xlsx) listing export."""

    items: list[ExportListingItemRequest] = Field(..., min_length=1, max_length=500)
    filename: str | None = Field(None, max_length=120)
