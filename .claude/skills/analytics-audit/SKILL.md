---
name: analytics-audit
description: Audyt analityki i prywatności strony (GA4, GTM, Consent Mode v2, ciasteczka, wycieki danych, dataLayer, macierz zdarzeń i parametry GA4). Uruchamia audit.py i przygotowuje ocenę audytora w findings.json oraz raport HTML. Użyj, gdy użytkownik wpisze /analytics-audit <url> [firma].
argument-hint: <url> [firma] [url-kategorii url-produktu…]
disable-model-invocation: true
---

Przeprowadź audyt strony. W rozpoznanym sklepie dozwolona jest jedna ścieżka zakupowa w C po akceptacji, do pierwszego checkoutu. Bez wypełniania pól, logowania, rejestracji, płatności, kup teraz ani składania zamówienia. Argumenty: `$ARGUMENTS` — pierwszy to URL, drugi (opcjonalny) to slug firmy (bez niego pomiń `--slug`, folder dostanie nazwę domeny), kolejne (opcjonalne) to adresy zastępujące automatyczny wybór listy i produktu.

1. Przeczytaj `CLAUDE.md` i stosuj jego zasady oraz procedurę.
2. Z katalogu głównego uruchom `uv run audit.py <URL> --slug <firma>`, dodając `--extra-url <adres>` dla każdej dodatkowej strony oraz `--mask <tekst>` dla danych osobowych audytującego.
3. Wykonaj kroki 3–8 procedury w `CLAUDE.md`: zweryfikuj dane i dowody, zapisz ocenę w `findings.json`, odbuduj i otwórz raport HTML w Chrome.
