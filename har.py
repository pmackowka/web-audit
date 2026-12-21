"""Samo HAR jednej strony: wczytanie, 8 s ciszy sieci, przewinięcie. Bez klikania, bez raportu.

Uruchomienie:
    uv run har.py <url> [--slug <nazwa>] [--mask "Jan Kowalski"]

Wynik: reports/RRRR-MM-DD-<slug>-har/ z raw/A/network.har (niesanitized, lokalnie), raw/A/network.csv
(pełny) i network.csv (zamaskowany). Osobny katalog, żeby nie nadpisać raportu z tego samego dnia.
"""

import argparse
import datetime as dt
import re

from playwright.sync_api import sync_playwright

from audit import REPORTS, VIEWPORT, default_slug, find_secrets, make_masker, scroll_and_settle, wait_idle
from network import har_rows, write_network


def main():
    ap = argparse.ArgumentParser(description="Zapis HAR i CSV żądań jednej strony (bez klikania)")
    ap.add_argument("url")
    ap.add_argument("--slug", help="nazwa w ścieżce wyniku; domyślnie domena z adresu")
    ap.add_argument("--mask", action="append", default=[], help="tekst do zamaskowania w CSV; można powtarzać")
    ap.add_argument("--headed", action="store_true", help="pokaż okno przeglądarki")
    args = ap.parse_args()
    url = args.url if "://" in args.url else "https://" + args.url
    slug = args.slug or default_slug(url)
    if not re.fullmatch(r"[\w.-]+", slug) or slug in (".", ".."):
        ap.error("Slug może zawierać tylko litery, cyfry, kropki, myślniki i podkreślenia")
    out = REPORTS / f"{dt.date.today().isoformat()}-{slug}-har"
    raw = out / "raw" / "A"
    raw.mkdir(parents=True, exist_ok=True)
    har = raw / "network.har"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not args.headed)
        context = browser.new_context(locale="pl-PL", viewport=VIEWPORT, record_har_path=har, record_har_content="embed")
        try:
            page = context.new_page()
            page.goto(url, wait_until="load", timeout=60_000)
            wait_idle(page, 8)
            scroll_and_settle(page)
        finally:  # HAR zapisuje się przy zamknięciu kontekstu, także po błędzie
            context.close()
            browser.close()
    write_network(out, {"A": har_rows(har, "A")}, make_masker(find_secrets(url, args.mask)))
    print(f"Gotowe: {har}\n        {out / 'network.csv'} (zamaskowany)")


if __name__ == "__main__":
    main()
