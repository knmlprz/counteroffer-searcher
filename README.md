# Counteroffer Search (MVP CLI)

Proste narzędzie CLI wyszukujące **droższą kontrofertę** dla wybranego produktu z koła naukowego za pomocą lokalnej instancji **SearXNG**, z wykluczeniem platform typu Allegro, Temu, AliExpress czy Amazon.

Logika wyszukiwania, ekstrakcji cen i dopasowania jest oddzielona w pakiecie `counteroffer` (`service.find_counteroffers`), dzięki czemu łatwo podpiąć ją później pod endpointy **FastAPI**.

## Uruchomienie

Upewnij się, że SearXNG działa (np. z katalogu `searxng/` przez `docker compose up -d`) i ma włączony format `json`.

Środowisko i zależności zarządzane są przez `uv`:

```bash
uv sync --extra dev
uv run counteroffer "Czujnik DHT22" \
  --base-store botland.com.pl \
  --base-price 19.90 \
  -v
```

Przykład z kodem producenta (`--code`):

```bash
uv run counteroffer "Raspberry Pi 5 8GB" --base-store kamami.pl --base-price 369.00 --code SC1112 -v
```

### Wyszukiwanie po linku lub dla wielu linków naraz
Możesz podać jeden link (`--url`), kilka linków kolejno po spacji albo wielokrotnie `--url`, lub wczytać listę z pliku tekstowego (`--urls-file` / `-f`, 1 link w linii; puste linie i komentarze `#` są pomijane; `-` czyta ze `stdin`):

```bash
# Kilka linków podanych kolejno:
uv run counteroffer --url https://botland.com.pl/produkt-1 https://kamami.pl/produkt-2

# Lista linków z pliku tekstowego:
uv run counteroffer --urls-file linki.txt

# Połączenie pliku z dodatkowym linkiem oraz eksport wyniku jako JSON:
uv run counteroffer -f linki.txt --url https://x-kom.pl/produkt-3 --json
```

### Źródła wyszukiwania (SearXNG / Brave Search API / Serper / Serper Shopping)
Domyślnie `--provider auto` wybiera automatycznie `serper` (jeśli ustawiono `SERPER_API_KEY`) -> `brave` (jeśli ustawiono `BRAVE_API_KEY`) -> lokalny `searxng`. Przy `serper`, jeśli zwykłe wyniki odpadną np. przez blokady WAF (HTTP 403), automatycznie dopytuje też Google Shopping; możesz też użyć samego `--provider serper-shopping` (bezpośrednie ceny bez pobierania HTML-a). Klucze API możesz wpisać bezpośrednio do lokalnego pliku `.env` (wczytywanego automatycznie przy starcie przez `uv run counteroffer ...`):

```bash
# W pliku .env wpisz wybrany klucz (np. BRAVE_API_KEY=... lub SERPER_API_KEY=...)
uv run counteroffer "monitor AOC 25G42E" --base-store mediaexpert.pl --base-price 300.0 --code 25G42E -v

# Bezpośrednio Google Shopping przez Serper (omija 403 Akamai/Cloudflare):
uv run counteroffer "monitor AOC 25G42E" --provider serper-shopping --base-store mediaexpert.pl --base-price 300.0 -v
```

### Przydatne flagi
- `--url` / `--urls` — jeden lub więcej linków do ofert bazowych (można powtarzać lub podać kilka po spacji).
- `--urls-file` / `-f` — ścieżka do pliku tekstowego z listą linków (1 link w linii; `-` czyta ze `stdin`).
- `--provider` — źródło wyszukiwania (`auto`, `searxng`, `brave`, `serper`).
- `--api-key` — opcjonalny klucz API (zamiast zmiennych `BRAVE_API_KEY` / `SERPER_API_KEY`).
- `--code` / `--mpn` — kod producenta lub EAN (mocno poprawia trafność wyszukiwania).
- `--strict-no-hybrid` — odrzuca sklepy mogące mieć zewnętrznych sprzedawców (np. `morele.net`, `empik.com`).
- `--include-unavailable` — pokazuje również oferty oznaczone jako `OutOfStock`.
- `--no-cache` — pomija lokalny cache wyników wyszukiwania (domyślnie ważny 30 min w `.cache/`).
- `--json` — zwraca wynik w formacie JSON.
- `-v` / `--verbose` — wypisuje wysłane zapytania i powody odrzucenia pozostałych linków.

## Testy

```bash
uv run pytest
```

## Aplikacja webowa (FastAPI)

Zainstaluj zależności API i uruchom serwer lokalnie:

```bash
uv sync --extra api --extra dev
uv run counteroffer-api
# lub w trybie developerskim z przeładowaniem:
uv run uvicorn counteroffer.web.app:app --reload
```

Dostępne adresy:
- `http://127.0.0.1:8000/` — formularz WWW (tryb pojedynczego produktu oraz zakładka **Wiele linków** z dodawaniem kolejnych linków, wklejaniem listy i wczytywaniem z pliku `.txt`, tabelą wyników i eksportem do `.xlsx`)
- `http://127.0.0.1:8000/docs` — dokumentacja OpenAPI (Swagger)
- `POST /api/counteroffers` — endpoint JSON dla pojedynczej oferty
- `POST /api/counteroffers/batch` — endpoint JSON dla wielu linków naraz (`urls` i/lub `urls_text`)
- `GET /health` — status serwisu i aktywnego providera
