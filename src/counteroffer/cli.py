"""Command-line interface for finding higher-priced counteroffers via SearXNG."""

from __future__ import annotations

import argparse
import json
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from rich.console import Console
from rich.table import Table

from .models import Availability, CounterofferQuery, SearchReport
from .search import DEFAULT_ENGINES, SearchError
from .service import find_counteroffers

_AVAILABILITY_LABELS: dict[Availability, str] = {
    Availability.IN_STOCK: "[green]dostępny[/green]",
    Availability.PREORDER: "[yellow]przedsprzedaż[/yellow]",
    Availability.UNKNOWN: "[dim]nieznana[/dim]",
    Availability.OUT_OF_STOCK: "[red]niedostępny[/red]",
}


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


def _parse_decimal(raw: str) -> Decimal:
    normalized = raw.strip().replace(",", ".")
    try:
        value = Decimal(normalized)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(f"Nieprawidłowa cena: {raw}") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError("Cena bazowa musi być większa od zera.")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="counteroffer",
        description="Wyszukiwarka kontrofert (>= cena bazowa) dla kół naukowych (SearXNG).",
    )
    parser.add_argument("product", help="Nazwa przedmiotu, np. 'Czujnik DHT22'")
    parser.add_argument(
        "--base-store",
        required=True,
        help="Domena lub URL wybranego sklepu bazowego, np. botland.com.pl",
    )
    parser.add_argument(
        "--base-price",
        required=True,
        type=_parse_decimal,
        help="Cena w sklepie bazowym (np. 19.90)",
    )
    parser.add_argument(
        "--currency",
        default="PLN",
        help="Waluta ceny bazowej (domyślnie PLN)",
    )
    parser.add_argument(
        "--code",
        "--mpn",
        dest="product_code",
        default=None,
        help="Opcjonalny kod producenta / MPN / EAN",
    )
    parser.add_argument(
        "--provider",
        choices=("auto", "searxng", "brave", "serper", "serper-shopping"),
        default=os.environ.get("COUNTEROFFER_PROVIDER", "auto"),
        help=(
            "Źródło wyszukiwania: auto (Serper -> Brave -> SearXNG wg dostępnych kluczy), "
            "searxng, brave, serper albo serper-shopping"
        ),
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="Klucz API dla Brave (BRAVE_API_KEY) lub Serper (SERPER_API_KEY)",
    )
    parser.add_argument(
        "--searxng-url",
        default=os.environ.get("SEARXNG_URL", "http://localhost:8080"),
        help="Adres instancji SearXNG (domyślnie http://localhost:8080)",
    )
    parser.add_argument(
        "--engines",
        default=",".join(DEFAULT_ENGINES),
        help=(
            "Lista silników SearXNG oddzielona przecinkami "
            f"(domyślnie: {','.join(DEFAULT_ENGINES)})"
        ),
    )
    parser.add_argument(
        "--max-results",
        type=int,
        default=15,
        help="Maksymalna liczba kandydatów do sprawdzenia (domyślnie 15)",
    )
    parser.add_argument(
        "--include-unavailable",
        action="store_true",
        help="Uwzględniaj także produkty oznaczone jako OutOfStock",
    )
    parser.add_argument(
        "--strict-no-hybrid",
        action="store_true",
        help="Odrzucaj sklepy posiadające także zewnętrznych sprzedawców (np. Empik, Morele)",
    )
    parser.add_argument(
        "--allow-used",
        action="store_true",
        help="Uwzględniaj także oferty outletowe, powystawowe i używane",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Pomiń lokalny cache wyników SearXNG",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Wypisz wynik w formacie JSON",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Pokaż zapytania wysłane do SearXNG oraz odrzucone linki",
    )
    return parser


def _report_to_dict(report: SearchReport) -> dict:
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


def _render_report(report: SearchReport, verbose: bool, console: Console) -> None:
    if verbose:
        console.print(f"[bold]Zapytania ({report.provider}):[/bold]")
        for q in report.queries_sent:
            console.print(f"  • {q}")
        console.print()

    if report.unresponsive_engines and (verbose or not report.counteroffers):
        engines_msg = ", ".join(
            f"{engine} ({reason})" for engine, reason in report.unresponsive_engines
        )
        console.print(f"[yellow]Uwaga — niedziałające silniki SearXNG:[/yellow] {engines_msg}\n")

    if not report.counteroffers:
        console.print(
            "[yellow]Nie znaleziono pasujących kontrofert (>= cena bazowa).[/yellow] "
            "Spróbuj dodać --code (EAN/MPN), zwiększyć --max-results lub uruchomić z -v."
        )
    else:
        table = Table(
            title=(
                f"Kontroferty dla: {report.query.product_name} "
                f"(baza: {report.query.base_price} {report.query.base_currency} @ {report.query.base_store})"
            )
        )
        table.add_column("#", justify="right", style="cyan", no_wrap=True)
        table.add_column("Sklep", style="bold")
        table.add_column("Cena", justify="right", no_wrap=True)
        table.add_column("Różnica", justify="right", no_wrap=True)
        table.add_column("Dostępność", no_wrap=True)
        table.add_column("Dopasowanie", justify="right", no_wrap=True)
        table.add_column("Nazwa i link")

        for idx, item in enumerate(report.counteroffers, start=1):
            offer = item.offer
            price_str = f"{offer.price} {offer.currency}"
            if offer.currency != "PLN" and offer.price_pln is not None:
                price_str += f" (~{offer.price_pln} PLN)"
            if offer.is_promotional and offer.promo_price is not None:
                price_str += f"\n[dim](promo: {offer.promo_price} {offer.currency})[/dim]"

            sign = "+" if item.price_diff_pln > 0 else ""
            diff_str = f"{sign}{item.price_diff_pln} PLN ({item.price_ratio:.2f}x)"
            match_str = f"{int(item.match_score * 100)}%"
            if item.code_matched:
                match_str += " [green](kod)[/green]"

            store_label = offer.domain
            if offer.hybrid_marketplace_warning:
                store_label += "\n[yellow]uwaga: sprawdź sprzedawcę[/yellow]"

            table.add_row(
                str(idx),
                store_label,
                price_str,
                diff_str,
                _AVAILABILITY_LABELS[offer.availability],
                match_str,
                f"{offer.title}\n[dim]{offer.url}[/dim]",
            )

        console.print(table)

    if verbose and report.rejected:
        console.print(f"\n[bold]Odrzucone / pominięte ({len(report.rejected)}):[/bold]")
        for item in report.rejected:
            console.print(f"  • [dim]{item.domain}[/dim] — {item.reason} ({item.url})")


def main(argv: list[str] | None = None) -> int:
    load_env_file()
    parser = build_parser()
    args = parser.parse_args(argv)
    console = Console()
    err_console = Console(stderr=True)

    query = CounterofferQuery(
        product_name=args.product,
        base_store=args.base_store,
        base_price=args.base_price,
        base_currency=args.currency.upper(),
        product_code=args.product_code,
        max_candidates=args.max_results,
        include_unavailable=args.include_unavailable,
        allow_hybrid_marketplaces=not args.strict_no_hybrid,
        allow_used=args.allow_used,
    )

    engines = tuple(e.strip() for e in args.engines.split(",") if e.strip())

    try:
        report = find_counteroffers(
            query=query,
            provider=args.provider,
            api_key=args.api_key,
            searxng_url=args.searxng_url,
            engines=engines,
            use_cache=not args.no_cache,
        )
    except SearchError as exc:
        err_console.print(f"[red]Błąd:[/red] {exc}")
        return 1

    if args.as_json:
        print(json.dumps(_report_to_dict(report), ensure_ascii=False, indent=2))
    else:
        _render_report(report, verbose=args.verbose, console=console)
    return 0


if __name__ == "__main__":
    sys.exit(main())
