# web-audit

```bash
make audit-open URL=https://www.example.com
```

Jedna komenda: audyt strony, raport `reports/<data>-<domena>/report.html` i otwarcie go w Chrome (przed pierwszym uruchomieniem `make setup`). Raport z oceną audytora — lista poprawek od najważniejszej — powstaje w Claude Code: `/analytics-audit https://www.example.com`.

Audyt wdrożenia analityki i prywatności na stronie WWW: tagi, Consent Mode v2, zgody, ciasteczka, odbiorcy danych, wycieki tokenów i danych osobowych.

Diagramy (⚙️ kod, 🤖 agent AI): [`uml-diagram.md`](uml-diagram.md) (sekwencja UML), [`bpmn-diagram.svg`](bpmn-diagram.svg) (proces, BPMN 2.0; źródło do otwarcia w [demo.bpmn.io](https://demo.bpmn.io): [`bpmn-diagram.bpmn`](bpmn-diagram.bpmn)).

## Uruchomienie audytu

```bash
make setup                                          # raz: środowisko i przeglądarka
make audit URL=https://example.com SLUG=example     # audyt i raport (SLUG = nazwa folderu, opcjonalny)
# SLUG to sama nazwa folderu raportu (datę audyt dodaje sam), np. dla księgarni:
#   make audit URL=https://www.ksiegarnia.example SLUG=ksiegarnia   ->  reports/<data>-ksiegarnia/
# bez SLUG folder nazywa się jak domena: reports/<data>-ksiegarnia.example/
make open-report SLUG=example                       # otwiera raport w Chrome
```

Pozostałe skróty:

```bash
make help                                           # lista komend
make test                                           # testy kodu, bez wchodzenia na strony
make audit-open URL=https://example.com             # audyt i od razu raport w Chrome
# audyt z dodatkowymi stronami sklepu (kategoria, produkt)
make audit URL=https://example.com EXTRA="https://example.com/kategoria https://example.com/produkt"
make rebuild SLUG=example                           # raport od nowa z zebranych danych, bez wchodzenia na stronę
make har URL=https://example.com                    # samo HAR i CSV żądań jednej strony: wczytanie i przewinięcie, bez klikania
```

Bezpośrednie uruchomienie skryptu pozwala podać opcje maskowania `--mask "Jan Kowalski"` i `--headed`:

```bash
uv run audit.py https://example.com --slug example --mask "Jan Kowalski"
```

W Claude Code: `/analytics-audit <url> <firma>` — uruchamia skrypt i uzupełnia ocenę audytora.

## Co sprawdza

Trzy wczytania strony w świeżym kontekście Chromium (pl-PL, 1440×900):

| Przebieg | Interakcja |
|---|---|
| A | brak — stan przed zgodą |
| B | klik „odrzuć / tylko niezbędne” lub otwarcie rozpoznanego panelu ustawień i zapis wyłączonych zgód |
| C | klik „akceptuj wszystkie”; w rozpoznanym sklepie jedna ograniczona ścieżka do pierwszego kroku checkoutu |

Każdy przebieg: networkidle + 8 s, przewinięcie do dołu, 4 s. Zbierane: HAR z treścią, log żądań z body POST, ciasteczka, localStorage/sessionStorage, `window.dataLayer`.

W A skrypt rozpoznaje jedną listę i jeden produkt na podstawie treści stron (m.in. JSON-LD `Product`, `ItemList` oraz jawny typ strony w dataLayer). Sprawdza do sześciu kandydatów z istniejących linków strony wejściowej, w tej samej domenie. Preferuje parę listy i produktu, gdy lista rzeczywiście zawiera link do tego produktu. B i C korzystają z wyboru A. `--extra-url` / `EXTRA` zastępuje automatyczny wybór podanymi adresami. Brak rozpoznania oznacza brak podstaw do oceny oczekiwanego zdarzenia.

W C, po akceptacji, rozpoznany sklep przechodzi jeden raz ścieżkę: lista → klik w rozpoznany produkt → karta produktu → dodanie do koszyka → koszyk → pierwsza karta checkoutu. Skrypt zatrzymuje się na niej albo wcześniej, gdy brakuje jednoznacznego przycisku, pojawia się wymóg wariantu, logowania lub inna blokada. Używa wyłącznie linku do rozpoznanego produktu i dokładnych dozwolonych etykiet w `shop.py`. Gdy przed kasą stoi ekran logowania, wybiera tylko wejście jako gość (np. „Kup bez rejestracji”). Nie wypełnia pól, nie loguje się, nie rejestruje, nie wybiera płatności, nie składa zamówienia i nie klika „Kup teraz” ani „Zamawiam i płacę”.

Poza tą ścieżką interakcje ograniczają się do przewijania i banera zgód. Gdy odmowa wymaga dwóch kliknięć, zapisuje ten fakt w raporcie i uznaje decyzję dopiero przy zapisie ustawień. Pomija odmowę, jeżeli panel ma włączone opcjonalne przełączniki.

## Dowody (`screenshots/`)

- `00-strona.png` — jedyny zrzut strony: pasek adresu (token zamaskowany), czas pierwszego żądania z HAR.
- `E01…png` — plansza na każde znalezisko, w układzie panelu Network: adres strony, czas wysłania, numer wpisu w `raw/<przebieg>/network.har`, General / Query String / Payload z podświetlonymi danymi. Wycieki: jedna plansza na narzędzie (żądanie z najwięcej trafieniami); tagi bez zgody: przebieg A, po odrzuceniu: przebieg B.

Plansze są renderowane z przechwyconego ruchu, a nie zrzucane z DevTools — dzięki temu są powtarzalne i zamaskowane. Weryfikacja: „wpis #n” = n-te żądanie w `raw/<przebieg>/network.har` (liczone od 1); po imporcie HAR do DevTools (Network → Import HAR) szukaj po URL i czasie z planszy.

## Zapis żądań (HAR i CSV)

- `raw/<przebieg>/network.har` — pełny HAR z treścią. **Niesanitized**: zawiera cookies, `Set-Cookie`, nagłówki i ciała odpowiedzi, więc zostaje lokalnie (Chrome w trybie sanitized usuwa tylko cookies i nagłówki `authorization`/`cookie`, [Log.ts](https://github.com/chromedevtools/devtools-frontend/blob/main/front_end/models/har/Log.ts)).
- `raw/<przebieg>/network.csv` — jeden wiersz na wpis HAR (`lp` = „wpis #n” z plansz), pełny URL bez maskowania.
- `network.csv` obok raportu — wszystkie przebiegi, zamaskowany (tokeny, e-maile, telefony, klucze `dd-api-key`/`token`/`key` w query). Bez nagłówków i ciał.
- Kolumna `bajtow` to rozmiar body wysłanego żądania (`bodySize`, a gdy HAR go nie ma — `Content-Length`). `faza` (przed/po banerze) tylko w pełnym audycie.
- `make har` zapisuje to samo dla jednego wczytania w `reports/<data>-<slug>-har/` (przebieg `A`, bez klikania i bez raportu).
- Zrzuty nie mają nałożonego tekstu; datę niesie nazwa katalogu i `startedDateTime` w HAR.

## Jak czytać raport

`reports/RRRR-MM-DD-<firma>/report.html` (cały katalog `reports/` jest ignorowany przez Git):
- **Wynik prywatności i zgód (nagłówek)** — 0–100 liczony przez `privacy_score()` z ruchu, do porównywania domen: 100 minus kary — narzędzie śledzące przed zgodą 10 pkt (maks. 40), po odrzuceniu 10 pkt (maks. 25), brak odmowy na pierwszej warstwie banera 10 pkt; pingi Google bez ciasteczek (GA4 i Ads przy storage denied) bez kary, kontrola Consent Mode wysoka 5 / średnia 3 (maks. 15), host z wyciekiem 10 pkt (maks. 20). Loader GTM/gtag.js bez kary. Strona bez śledzenia ma 100 — wynik mierzy prywatność, nie jakość pomiaru.
- **Faza przed/po** — żądanie wysłane przed/po kliknięciu w baner. Tag analityczny w B/„po” = odpala mimo odmowy.
- **Tryb Consent Mode** — [basic / advanced](https://developers.google.com/tag-platform/security/concepts/consent-mode). `basic` wymaga braku ruchu pomiarowego Google przed decyzją i po odmowie (B), pomiaru po akceptacji (C) oraz sygnału Consent Mode. `advanced` potwierdza ping z odpowiednim storage denied przed decyzją. `brak Consent Mode` oznacza wykryty ruch pomiarowy bez `gcs` i jawnego stanu zgód. W innych przypadkach wynik jest `nieustalony`, np. gdy B został pominięty, żaden ping nie wystąpił lub nie można potwierdzić trybu za pomocą zebranych sygnałów. Kontrole stanu granted/denied wskazują też błędy niezależnie od trybu.
- **Wersja Consent Mode** — [v2](https://developers.google.com/tag-platform/security/guides/consent#upgrade_to_consent_mode_v2) wymaga jawnego potwierdzenia wszystkich czterech parametrów (`ad_storage`, `analytics_storage`, `ad_user_data`, `ad_personalization`), `v1` potwierdzenia tylko pierwszych dwóch. Przy niepełnym zestawie wynik jest `nieustalona`. Samo `gcs` ani `gcd` nie rozstrzyga wersji.
- **Źródła zgód** — komendy `consent default` i `consent update` w dataLayer oraz zrzuty jawnych wartości `default` i `update` z `window.google_tag_data.ics.entries`, zapisywane w `raw/<przebieg>/consent.json` przed i po decyzji. To nieudokumentowana, wewnętrzna struktura Google, która może się zmienić. Uzupełnia komendy dataLayer, których może brakować przy użyciu [API zgód szablonów GTM](https://developers.google.com/tag-platform/tag-manager/templates/consent-apis). Starsze dane bez tego pliku nadal obsługuje rebuild. Jeżeli `gcs` potwierdza odmowę storage przed decyzją (`G100`) albo zgodę po akceptacji (`G111`), brak jawnej komendy nie jest sam w sobie karany.
- **gcs** — `G1xy`, gdzie x = ad_storage, y = analytics_storage (1 granted, 0 denied). `gcd` raportujemy jako surową wartość.
- **Warstwa danych i zdarzenia** — punktem odniesienia jest [aktualna publiczna referencja zdarzeń GA4](https://developers.google.com/analytics/devguides/collection/ga4/reference/events) i [pomiar e-commerce](https://developers.google.com/analytics/devguides/collection/ga4/ecommerce). Tracking planu firmy nie mamy. Macierz porównuje typ strony i zdarzenie z obserwacjami dataLayer oraz żądań collect w C po akceptacji, a przy braku C w A. Typ pochodzi z treści lub jawnej deklaracji w dataLayer; starsze raw/ bez potwierdzonego typu pozostaje nieustalone. Brak danych nie jest zarzutem. Ścieżka rejestruje osiągnięte kroki; `purchase` oraz kroki poza zakresem lub niewykonane są niesprawdzone.
- **Parametry** — jeden wiersz na zdarzenie × parametr, z liczbą poprawnych, brakujących i błędnych wystąpień w dataLayer i w żądaniach. Sprawdzamy `items`, identyfikator lub nazwę produktu, `price`, `value` i warunkowo `currency`, parametry list i promocji. Porównujemy zaobserwowane wartości w obrębie strony i identyfikatora pomiaru, gdy da się dopasować liczbę wystąpień. Krótki format `prN`/`ep`/`epn`/`cu` w collect odczytujemy heurystycznie, bo nie jest publicznym kontraktem API. Waga dotyczy potwierdzonego braku parametru wymaganego przez referencję lub jednoznacznego skutku dla raportowania. Pozostałe zdarzenia, w tym własne, są informacyjne.
- **Odbiorcy i ciasteczka** — skrócone, zwijane tabele pokazują istotny ruch i identyfikatory oraz ciasteczka w A lub B. Przebieg C ma podsumowanie liczby ciasteczek na narzędzie; pełne dane zostają w raw/.
- **Żądania sieciowe** — pierwsza sekunda przebiegu A (żądania do rozpoznanych narzędzi), największe wysłane paczki i liczba żądań `/replay` (Session Replay). Pełna lista w `network.csv`.
- **Wycieki** — token z URL, e-mail lub telefon w URL, Refererze albo body żądania do obcej domeny.
- Tokeny i dane osobowe w raporcie są zamaskowane (`abcd…`). Surowe dane zostają lokalnie w `raw/` (w `.gitignore`).


## Pliki raportu

- `report.json` — automatyczny wynik analizy i dane tabel.
- `report.html` — raport do otwarcia w przeglądarce, wygenerowany z JSON-a przez Jinja2.
- `findings.json` — ocena audytora. Opcjonalna, wyświetlana pod wynikiem z najpoważniejszymi znaleziskami na początku. Raport oznacza sekcje: „⚙️ z kodu” i „🤖 wnioski agenta”.
- `screenshots/` — zwijane plansze w raporcie; kliknięcie otwiera pełny obraz.
- `raw/` — pełne dane źródłowe z przebiegów, w tym niezamaskowane dane, z wyborem stron i osiągniętymi krokami w `pass.json`.

Po zmianie oceny audytora lub kodu analizy uruchom `make rebuild SLUG=example` (lub `uv run audit.py --slug example --rebuild`). Skrypt odbuduje raport z `raw/` najnowszego audytu o tym slugu bez wejścia na stronę. Zachowa `findings.json`.
