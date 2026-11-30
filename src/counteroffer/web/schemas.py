"""Pydantic request and response schemas for the FastAPI layer."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class CounterofferRequest(BaseModel):
    """Request payload for searching higher-priced counteroffers."""

    product_name: str = Field(..., min_length=1, max_length=200)
    base_store: str = Field(..., min_length=1, max_length=200)
    base_price: Decimal = Field(..., gt=0)
    base_currency: str = Field("PLN", min_length=3, max_length=3)
    product_code: str | None = Field(None, max_length=80)
    provider: Literal["auto", "searxng", "brave", "serper", "serper-shopping"] = "auto"
    max_results: int = Field(15, ge=1, le=50)
    include_unavailable: bool = False
    allow_hybrid_marketplaces: bool = True
    allow_used: bool = False
    use_cache: bool = True

    @field_validator("product_name", "base_store", "base_currency")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Pole nie może być puste.")
        return cleaned

    @field_validator("base_currency")
    @classmethod
    def _upper_currency(cls, value: str) -> str:
        return value.upper()

    @field_validator("product_code")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class QuerySummaryResponse(BaseModel):
    product_name: str
    base_store: str
    base_price: str
    base_currency: str
    product_code: str | None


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
    unresponsive_engines: list[UnresponsiveEngineResponse]
    counteroffers: list[CounterofferItemResponse]
    rejected: list[RejectedCandidateResponse]
