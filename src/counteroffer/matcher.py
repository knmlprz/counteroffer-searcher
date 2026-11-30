"""Product matching, currency normalization, and counteroffer ranking."""

from __future__ import annotations

import re
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP

from unidecode import unidecode

from .models import (
    Availability,
    CounterofferQuery,
    ExtractedOffer,
    RankedCounteroffer,
)
from .stores import is_outlet_or_used_text

# Approximate FX rates used only to compare cross-currency offers on a common PLN scale.
APPROX_PLN_RATES: dict[str, Decimal] = {
    "PLN": Decimal("1.00"),
    "EUR": Decimal("4.30"),
    "USD": Decimal("4.00"),
    "GBP": Decimal("5.05"),
    "CZK": Decimal("0.17"),
}

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS: frozenset[str] = frozenset(
    {"i", "w", "z", "do", "na", "dla", "od", "oraz", "lub", "the", "and", "for", "with"}
)


def to_pln(amount: Decimal, currency: str) -> Decimal | None:
    """Convert an amount to approximate PLN using static reference rates."""
    rate = APPROX_PLN_RATES.get(currency.upper())
    if rate is None:
        return None
    return (amount * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def tokenize(text: str) -> list[str]:
    """Normalize text with Unidecode and extract meaningful alphanumeric tokens."""
    normalized = unidecode(text).lower()
    tokens = _TOKEN_RE.findall(normalized)
    return [tok for tok in tokens if tok not in _STOPWORDS and len(tok) > 1]


def compute_match_score(
    query_name: str,
    candidate_title: str,
    product_code: str | None = None,
    candidate_sku: str | None = None,
) -> tuple[float, bool]:
    """Compute a [0.0, 1.0] match score and whether an explicit MPN/EAN matched."""
    code_matched = False
    if product_code and product_code.strip():
        norm_code = unidecode(product_code).strip().lower()
        haystack = unidecode(f"{candidate_title} {candidate_sku or ''}").lower()
        if norm_code and norm_code in haystack:
            code_matched = True

    q_tokens = set(tokenize(query_name))
    c_tokens = set(tokenize(candidate_title))
    if not q_tokens or not c_tokens:
        return (1.0 if code_matched else 0.0), code_matched

    overlap = len(q_tokens & c_tokens)
    query_recall = overlap / len(q_tokens)
    jaccard = overlap / len(q_tokens | c_tokens)
    score = 0.75 * query_recall + 0.25 * jaccard
    if code_matched:
        score = max(score, 0.85)
    return round(min(score, 1.0), 3), code_matched


def evaluate_candidate(
    offer: ExtractedOffer,
    query: CounterofferQuery,
    min_match_score: float = 0.35,
) -> tuple[RankedCounteroffer | None, str | None]:
    """Validate whether an extracted offer qualifies as a valid higher counteroffer."""
    if not query.allow_hybrid_marketplaces and offer.hybrid_marketplace_warning:
        return None, "wykluczony sklep hybrydowy (ryzyko marketplace)"

    if (
        not query.allow_used
        and not is_outlet_or_used_text(query.product_name)
        and (
            offer.is_used_or_outlet
            or is_outlet_or_used_text(offer.url)
            or is_outlet_or_used_text(offer.title)
        )
    ):
        return None, "produkt używany / outlet / powystawowy"

    if not query.include_unavailable and offer.availability == Availability.OUT_OF_STOCK:
        return None, "produkt niedostępny (OutOfStock)"

    base_pln = to_pln(query.base_price, query.base_currency)
    offer_pln = to_pln(offer.price, offer.currency)
    if base_pln is None or offer_pln is None:
        return None, f"nieobsługiwana waluta ({offer.currency})"

    if offer_pln < base_pln:
        return None, f"cena jest niższa od bazowej ({offer_pln} PLN < {base_pln} PLN)"

    score, code_matched = compute_match_score(
        query.product_name,
        offer.title,
        product_code=query.product_code,
        candidate_sku=offer.sku,
    )
    if not code_matched and score < min_match_score:
        return None, f"niskie dopasowanie nazwy ({score:.2f})"

    diff_pln = (offer_pln - base_pln).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    ratio = float((offer_pln / base_pln).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    enriched_offer = replace(offer, price_pln=offer_pln)
    return (
        RankedCounteroffer(
            offer=enriched_offer,
            match_score=score,
            code_matched=code_matched,
            price_diff_pln=diff_pln,
            price_ratio=ratio,
        ),
        None,
    )


def rank_counteroffers(items: list[RankedCounteroffer]) -> list[RankedCounteroffer]:
    """Sort counteroffers by match confidence tier, then smallest positive price gap."""
    return sorted(
        items,
        key=lambda item: (
            0 if item.code_matched else 1,
            0 if item.match_score >= 0.7 else 1,
            item.price_diff_pln,
        ),
    )
