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

from .domain.models import Availability, BatchSearchReport, SearchReport
from .search import DEFAULT_ENGINES, SearchError
from .service import (
    batch_report_to_dict,
    find_counteroffers,
    find_counteroffers_batch,
    load_env_file,
    load_urls_from_file,
    parse_urls_text,
    report_to_dict,
    resolve_query_from_inputs,
)

_AVAILABILITY_LABELS: dict[Availability, str] = {
    Availability.IN_STOCK: "[green]dostępny[/green]",
    Availability.PREORDER: "[yellow]przedsprzedaż[/yellow]",
    Availability.UNKNOWN: "[dim]nieznana[/dim]",
    Availability.OUT_OF_STOCK: "[red]niedostępny[/red]",
}

_report_to_dict = report_to_dict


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
    parser.add_argument(
        "product",
        nargs="?",
        default=None,
        help="Nazwa przedmiotu, np. 'Czujnik DHT22' (opcjonalna przy użyciu --url)",
    )
    parser.add_argument(
        "--url",
        "--urls",
        dest="base_urls",
        nargs="+",
        action="extend",
        default=[],
        help=(
            "Jeden lub więcej linków do artykułów w sklepach bazowych "
            "(można podać kilka po spacji lub powtórzyć --url)"
        ),
    )
    parser.add_argument(
        "--urls-file",
        "-f",
        dest="urls_file",
        default=None,
        help="Plik tekstowy z listą linków (jeden link w linii; '-' wczytuje ze stdin)",
    )
    parser.add_argument(
        "--base-store",
        required=False,
        default=None,
        help="Domena lub URL wybranego sklepu bazowego, np. botland.com.pl",
    )
    parser.add_argument(
        "--base-price",
        required=False,
        default=None,
        type=_parse_decimal,
        help="Cena w sklepie bazowym (np. 19.90)",
    )
    parser.add_argument(
        "--currency",
        default=None,
        help="Waluta ceny bazowej (domyślnie pobrana z linku lub PLN)",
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


def _render_report(report: SearchReport, verbose: bool, console: Console) -> None:
    if verbose:
        console.print(f"[bold]Zapytania ({report.provider}):[/bold]")
        for q in report.queries_sent:
            console.print(f"  • {q}")
        console.print()

    if report.warnings:
        for warn in report.warnings:
            console.print(f"[yellow]Uwaga:[/yellow] {warn}")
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


def _render_batch_report(batch_report: BatchSearchReport, verbose: bool, console: Console) -> None:
    total = len(batch_report.items)
    succeeded = 0
    total_offers = 0

    for idx, item in enumerate(batch_report.items, start=1):
        console.rule(f"[bold cyan][{idx}/{total}][/bold cyan] {item.url}")
        if item.error or item.report is None:
            for warn in item.warnings:
                console.print(f"[yellow]Uwaga:[/yellow] {warn}")
            console.print(f"[red]Błąd:[/red] {item.error or 'nieznany błąd'}\n")
            continue

        succeeded += 1
        total_offers += len(item.report.counteroffers)
        _render_report(item.report, verbose=verbose, console=console)
        console.print()

    failed = total - succeeded
    console.rule("[bold]Podsumowanie[/bold]")
    console.print(
        f"Przetworzono linków: [bold]{total}[/bold] | "
        f"Sukces: [green]{succeeded}[/green] | "
        f"Błędy: [red]{failed}[/red] | "
        f"Łącznie kontrofert: [cyan]{total_offers}[/cyan]"
    )


def _collect_cli_urls(base_urls: list[str], urls_file: str | None) -> list[str]:
    chunks: list[str] = []
    if urls_file is not None:
        if urls_file == "-":
            chunks.append(sys.stdin.read())
        else:
            file_urls = load_urls_from_file(Path(urls_file), deduplicate=False)
            chunks.append("\n".join(file_urls))
    if base_urls:
        chunks.append("\n".join(base_urls))
    return parse_urls_text("\n".join(chunks), deduplicate=True)


def main(argv: list[str] | None = None) -> int:
    load_env_file()
    parser = build_parser()
    args = parser.parse_args(argv)
    console = Console()
    err_console = Console(stderr=True)

    try:
        collected_urls = _collect_cli_urls(args.base_urls, args.urls_file)
    except OSError as exc:
        err_console.print(f"[red]Błąd:[/red] {exc}")
        return 1

    if args.urls_file is not None and not collected_urls:
        err_console.print("[red]Błąd:[/red] Plik z linkami nie zawiera żadnych adresów URL.")
        return 1

    is_batch_mode = args.urls_file is not None or len(collected_urls) > 1
    if is_batch_mode:
        if (
            args.product
            or args.base_store
            or args.base_price is not None
            or args.product_code
            or args.currency
        ):
            parser.error(
                "Opcje pojedynczego produktu (nazwa, --base-store, --base-price, --currency, --code) "
                "nie mogą być używane z wieloma linkami ani z --urls-file."
            )
        engines = tuple(e.strip() for e in args.engines.split(",") if e.strip())
        batch_report = find_counteroffers_batch(
            collected_urls,
            max_candidates=args.max_results,
            include_unavailable=args.include_unavailable,
            allow_hybrid_marketplaces=not args.strict_no_hybrid,
            allow_used=args.allow_used,
            provider=args.provider,
            api_key=args.api_key,
            searxng_url=args.searxng_url,
            engines=engines,
            use_cache=not args.no_cache,
        )
        if args.as_json:
            print(json.dumps(batch_report_to_dict(batch_report), ensure_ascii=False, indent=2))
        else:
            _render_batch_report(batch_report, verbose=args.verbose, console=console)
        has_success = any(item.report is not None and item.error is None for item in batch_report.items)
        return 0 if has_success else 1

    single_url = collected_urls[0] if collected_urls else None
    if not single_url and (not args.product or not args.base_store or args.base_price is None):
        parser.error("Podaj nazwę produktu, --base-store i --base-price albo użyj --url / --urls-file.")

    try:
        query, warnings = resolve_query_from_inputs(
            base_url=single_url,
            product_name=args.product,
            base_store=args.base_store,
            base_price=args.base_price,
            base_currency=args.currency,
            product_code=args.product_code,
            max_candidates=args.max_results,
            include_unavailable=args.include_unavailable,
            allow_hybrid_marketplaces=not args.strict_no_hybrid,
            allow_used=args.allow_used,
        )
    except ValueError as exc:
        err_console.print(f"[red]Błąd:[/red] {exc}")
        return 1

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

    if warnings:
        report.warnings = [*warnings, *report.warnings]

    if args.as_json:
        print(json.dumps(_report_to_dict(report), ensure_ascii=False, indent=2))
    else:
        _render_report(report, verbose=args.verbose, console=console)
    return 0


if __name__ == "__main__":
    sys.exit(main())
