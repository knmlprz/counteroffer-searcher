"""Data models for counteroffer search."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum


class Availability(str, Enum):
    """Normalized product availability status."""

    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"
    PREORDER = "preorder"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class CounterofferQuery:
    """Input parameters for finding a more expensive counteroffer."""

    product_name: str
    base_store: str
    base_price: Decimal
    base_currency: str = "PLN"
    product_code: str | None = None
    base_url: str | None = None
    max_candidates: int = 15
    include_unavailable: bool = False
    allow_hybrid_marketplaces: bool = True
    allow_used: bool = False


@dataclass(frozen=True, slots=True)
class BaseProductExtraction:
    """Result of extracting base product parameters from a user-supplied offer URL."""

    url: str
    base_store: str
    product_name: str | None = None
    base_price: Decimal | None = None
    base_currency: str = "PLN"
    product_code: str | None = None
    availability: Availability = Availability.UNKNOWN
    hybrid_marketplace_warning: bool = False
    warnings: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass(frozen=True, slots=True)
class SearchHit:
    """Single result returned by a search provider."""

    url: str
    domain: str
    title: str
    snippet: str = ""
    engine: str = ""
    offer: ExtractedOffer | None = None


@dataclass(frozen=True, slots=True)
class ExtractedOffer:
    """Structured product offer extracted from a store web page."""

    url: str
    domain: str
    title: str
    price: Decimal
    currency: str
    availability: Availability = Availability.UNKNOWN
    source: str = "unknown"
    sku: str | None = None
    price_pln: Decimal | None = None
    hybrid_marketplace_warning: bool = False
    promo_price: Decimal | None = None
    is_promotional: bool = False
    is_used_or_outlet: bool = False


@dataclass(frozen=True, slots=True)
class RankedCounteroffer:
    """Accepted counteroffer with matching score and price comparison."""

    offer: ExtractedOffer
    match_score: float
    code_matched: bool
    price_diff_pln: Decimal
    price_ratio: float


@dataclass(frozen=True, slots=True)
class RejectedCandidate:
    """Candidate skipped or rejected during filtering, with reason for diagnostics."""

    url: str
    domain: str
    reason: str


@dataclass(slots=True)
class SearchReport:
    """Full result of a counteroffer search run."""

    query: CounterofferQuery
    provider: str = "searxng"
    queries_sent: list[str] = field(default_factory=list)
    counteroffers: list[RankedCounteroffer] = field(default_factory=list)
    rejected: list[RejectedCandidate] = field(default_factory=list)
    unresponsive_engines: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class BatchItemResult:
    """Result of processing a single base URL inside a batch counteroffer search."""

    url: str
    report: SearchReport | None = None
    error: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class BatchSearchReport:
    """Aggregated result of searching counteroffers for multiple base URLs."""

    items: list[BatchItemResult] = field(default_factory=list)
