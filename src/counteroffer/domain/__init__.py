"""Domain models, store policies, and counteroffer matching rules."""

from .matcher import compute_match_score, evaluate_candidate, rank_counteroffers, to_pln
from .models import (
    Availability,
    CounterofferQuery,
    ExtractedOffer,
    RankedCounteroffer,
    RejectedCandidate,
    SearchHit,
    SearchReport,
)
from .stores import (
    BLOCKED_DOMAINS,
    HYBRID_MARKETPLACE_DOMAINS,
    classify_non_product_url,
    extract_domain,
    is_blocked_domain,
    is_blocked_store_name,
    is_hybrid_marketplace,
    is_hybrid_store_name,
    is_outlet_or_used_text,
    is_same_store,
    is_same_store_name,
    strip_tracking_params,
)

__all__ = [
    "Availability",
    "BLOCKED_DOMAINS",
    "CounterofferQuery",
    "ExtractedOffer",
    "HYBRID_MARKETPLACE_DOMAINS",
    "RankedCounteroffer",
    "RejectedCandidate",
    "SearchHit",
    "SearchReport",
    "classify_non_product_url",
    "compute_match_score",
    "evaluate_candidate",
    "extract_domain",
    "is_blocked_domain",
    "is_blocked_store_name",
    "is_hybrid_marketplace",
    "is_hybrid_store_name",
    "is_outlet_or_used_text",
    "is_same_store",
    "is_same_store_name",
    "rank_counteroffers",
    "strip_tracking_params",
    "to_pln",
]
