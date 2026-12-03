"""Store domain normalization and marketplace filtering rules."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from unidecode import unidecode

# Domains excluded because they are marketplaces, classifieds, price aggregators, or non-stores.
BLOCKED_DOMAINS: frozenset[str] = frozenset(
    {
        "allegro.pl",
        "allegrolokalnie.pl",
        "temu.com",
        "aliexpress.com",
        "aliexpress.ru",
        "alibaba.com",
        "amazon.pl",
        "amazon.de",
        "amazon.com",
        "amazon.co.uk",
        "ebay.pl",
        "ebay.com",
        "ebay.de",
        "olx.pl",
        "erli.pl",
        "vinted.pl",
        "shein.com",
        "wish.com",
        "ceneo.pl",
        "skapiec.pl",
        "okazje.info.pl",
        "cenowarka.pl",
        "geizhals.eu",
        "idealo.de",
        "youtube.com",
        "facebook.com",
        "instagram.com",
        "tiktok.com",
        "reddit.com",
        "wikipedia.org",
        "elektroda.pl",
        "elecena.pl",
        "google.com",
        "taniomania.pl",
        "google.pl",
    }
)

_CATEGORY_PATH_SEGMENTS: frozenset[str] = frozenset(
    {
        "kategoria",
        "kategorie",
        "kategoria-produktu",
        "category",
        "categories",
        "product-category",
        "product-tag",
        "tag",
        "szukaj",
        "search",
        "c",
    }
)

_ARTICLE_PATH_SEGMENTS: frozenset[str] = frozenset(
    {
        "info",
        "blog",
        "artykul",
        "artykuly",
        "article",
        "articles",
        "poradnik",
        "poradniki",
        "news",
        "aktualnosci",
        "wiki",
        "forum",
    }
)

_UTILITY_PATH_SEGMENTS: frozenset[str] = frozenset(
    {
        "logowanie",
        "login",
        "authentication",
        "rejestracja",
        "register",
        "koszyk",
        "cart",
        "checkout",
    }
)

# Polish shops that operate their own store alongside third-party marketplace sellers.
HYBRID_MARKETPLACE_DOMAINS: frozenset[str] = frozenset(
    {
        "empik.com",
        "morele.net",
        "decathlon.pl",
        "kaufland.pl",
        "carrefour.pl",
    }
)


def extract_domain(url_or_domain: str) -> str:
    """Normalize a URL or bare domain string into a lowercase hostname without 'www.'."""
    raw = url_or_domain.strip().lower()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"https://{raw}"
    parsed = urlparse(raw)
    host = parsed.hostname or ""
    if host.startswith("www."):
        host = host[4:]
    return host


def matches_domain_set(domain: str, domain_set: frozenset[str] | set[str]) -> bool:
    """Return True if domain equals or is a subdomain of any entry in domain_set."""
    normalized = extract_domain(domain)
    if not normalized:
        return False
    return any(
        normalized == blocked or normalized.endswith(f".{blocked}")
        for blocked in domain_set
    )


def is_blocked_domain(domain: str) -> bool:
    """Check whether a domain belongs to the marketplace/aggregator blocklist."""
    return matches_domain_set(domain, BLOCKED_DOMAINS)


def is_hybrid_marketplace(domain: str) -> bool:
    """Check whether a domain is a store known to also host third-party sellers."""
    return matches_domain_set(domain, HYBRID_MARKETPLACE_DOMAINS)


_BLOCKED_STORE_NAMES: tuple[str, ...] = (
    "allegro",
    "temu",
    "aliexpress",
    "alibaba",
    "amazon",
    "ebay",
    "olx",
    "erli",
    "vinted",
    "shein",
    "wish",
    "ceneo",
    "skapiec",
    "elecena",
    "okazje",
    "cenowarka",
    "geizhals",
    "idealo",
)

_HYBRID_STORE_NAMES: tuple[str, ...] = (
    "empik",
    "morele",
    "mediaexpert",
    "mediamarkt",
    "decathlon",
    "leroymerlin",
    "castorama",
    "kaufland",
    "carrefour",
)


def normalize_store_label(name_or_domain: str) -> str:
    """Normalize a store display name or domain to compact lowercase alphanumeric text."""
    stripped = name_or_domain.strip()
    is_domain_or_url = "://" in stripped or ("." in stripped and " " not in stripped)
    domain = extract_domain(stripped) if is_domain_or_url else stripped
    base = domain.split(".")[0] if "." in domain else domain
    return re.sub(r"[^a-z0-9]+", "", unidecode(base).lower())


def is_blocked_store_name(store_name: str) -> bool:
    """Check whether a merchant display name (e.g. from Google Shopping) is blocked."""
    normalized = normalize_store_label(store_name)
    if not normalized:
        return False
    return any(blocked in normalized for blocked in _BLOCKED_STORE_NAMES)


def is_hybrid_store_name(store_name: str) -> bool:
    """Check whether a merchant display name corresponds to a hybrid marketplace."""
    normalized = normalize_store_label(store_name)
    if not normalized:
        return False
    return any(hybrid in normalized for hybrid in _HYBRID_STORE_NAMES)


_GENERIC_STORE_TOKENS: frozenset[str] = frozenset(
    {"sklep", "shop", "store", "online", "internetowy", "centrum", "hurtownia", "official", "oficjalny"}
)


def is_same_store_name(store_name: str, base_store: str) -> bool:
    """Check whether a merchant display name matches a store domain or label."""
    norm_merchant = normalize_store_label(store_name)
    norm_base = normalize_store_label(base_store)
    if not norm_merchant or not norm_base:
        return False
    if norm_merchant == norm_base:
        return True
    if min(len(norm_merchant), len(norm_base)) >= 3 and (
        norm_base in norm_merchant or norm_merchant in norm_base
    ):
        return True

    tokens_a = {
        tok
        for tok in re.findall(r"[a-z0-9]+", unidecode(store_name).lower())
        if len(tok) >= 3 and tok not in _GENERIC_STORE_TOKENS
    }
    tokens_b = {
        tok
        for tok in re.findall(r"[a-z0-9]+", unidecode(base_store).lower())
        if len(tok) >= 3 and tok not in _GENERIC_STORE_TOKENS
    }
    return any(tok in norm_base for tok in tokens_a) or any(tok in norm_merchant for tok in tokens_b)


def is_same_store(candidate_domain: str, base_store: str) -> bool:
    """Check whether a candidate domain matches the base store (including subdomains)."""
    base_domain = extract_domain(base_store)
    if not base_domain:
        return False
    return matches_domain_set(candidate_domain, {base_domain})


_TRACKING_QUERY_PARAMS: frozenset[str] = frozenset(
    {
        "msockid",
        "fbclid",
        "gclid",
        "dclid",
        "yclid",
        "mc_cid",
        "mc_eid",
        "srsltid",
        "_ga",
        "_gl",
    }
)


def strip_tracking_params(url: str) -> str:
    """Remove tracking query parameters (msockid, utm_*, fbclid, etc.) and fragments."""
    raw = url.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if not parsed.query and not parsed.fragment:
        return raw
    filtered_params = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in _TRACKING_QUERY_PARAMS and not key.lower().startswith("utm_")
    ]
    cleaned_query = urlencode(filtered_params, doseq=True)
    return urlunparse(parsed._replace(query=cleaned_query, fragment=""))


def classify_non_product_url(url: str) -> str | None:
    """Return a Polish rejection reason if URL looks like a category, article, utility, or PDF page."""
    parsed = urlparse(url.strip().lower())
    if parsed.path.endswith(".pdf"):
        return "dokument PDF"

    segments = [seg for seg in parsed.path.split("/") if seg]
    if not segments:
        return "strona główna sklepu"

    for seg in segments:
        if seg in _CATEGORY_PATH_SEGMENTS:
            return "strona kategorii / wyszukiwania"
        if seg in _ARTICLE_PATH_SEGMENTS:
            return "strona informacyjna / artykuł"
        if seg in _UTILITY_PATH_SEGMENTS:
            return "strona logowania / koszyka"
    return None


_OUTLET_OR_USED_RE = re.compile(
    r"(?:^|[^a-z0-9])("
    r"outlet|powystawow\w*|uzywan\w*|refurbished|odnowion\w*|"
    r"rozpakowan\w*|uszkodzon\w*|po[\s_-]+zwrocie|klasa[\s_-]+b|grade[\s_-]+b"
    r")(?:$|[^a-z0-9])",
    re.I,
)


def is_outlet_or_used_text(text: str) -> bool:
    """Return True if a URL, title, or condition string indicates outlet/used/refurbished goods."""
    if not text:
        return False
    normalized = unidecode(text).lower()
    return bool(_OUTLET_OR_USED_RE.search(normalized))
