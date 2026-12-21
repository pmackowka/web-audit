# Diagram sekwencji UML: uruchomienie → audyt → raport

Cały przebieg: trzy wczytania audytowanej strony, raport z kodu i opcjonalna ocena agenta AI. Opis projektu: [README](README.md).

- ⚙️ **kod, deterministycznie:** te same dane w `raw/` dają ten sam wynik. Sam zapis ruchu zależy od
  strony, więc dwa audyty mogą się różnić.
- 🤖 **agent AI, niedeterministycznie:** ocena i znaleziska mogą się różnić między sesjami.

```mermaid
sequenceDiagram
    autonumber
    actor A as Analityk
    participant AG as 🤖 :AgentAI
    participant AU as ⚙️ :Audit
    participant BR as :Przegladarka
    participant WWW as :AudytowanaStrona
    participant SH as ⚙️ :Shop
    participant DL as ⚙️ :DataLayer
    participant EV as ⚙️ :Evidence
    participant R as ⚙️ :Report
    participant RP as :Reports

    Note over A,RP: Etap 1: uruchomienie

    alt w terminalu
        A->>AU: make audit-open z URL (audyt, ocena, raport)
    else w Claude Code
        A->>AG: /analytics-audit URL
        AG->>AU: uv run audit.py URL
    end

    Note over A,RP: Etap 2: ⚙️ przebiegi w przeglądarce

    AU->>BR: przebieg A w świeżym kontekście
    BR->>WWW: pobierz stronę
    WWW--)BR: HTML, tagi, baner zgód
    BR--)AU: żądania, cookies, dataLayer, stan zgód
    AU->>BR: poszukaj przycisków banera
    BR--)AU: odrzuć, akceptuj albo brak
    AU->>SH: linki ze strony wejściowej
    SH--)AU: kandydaci na listę i produkt
    loop kandydaci, dopóki brak pary listy i produktu
        AU->>BR: goto
        BR->>WWW: pobierz stronę
        WWW--)BR: strona
        AU->>SH: rozpoznaj typ strony
        SH--)AU: lista, produkt albo nieznany
    end
    AU->>RP: raw/A

    opt jest przycisk odrzucenia
        AU->>BR: przebieg B w świeżym kontekście i klik „odrzuć”
        BR->>WWW: pobierz stronę, potem wybraną listę i produkt
        WWW--)BR: ruch po odmowie
        AU->>RP: raw/B
    end

    opt jest przycisk akceptacji
        AU->>BR: przebieg C w świeżym kontekście i klik „akceptuj”
        BR->>WWW: pobierz stronę
        WWW--)BR: ruch po akceptacji
        opt rozpoznana lista i produkt
            AU->>BR: otwórz listę i kliknij produkt
            BR->>WWW: karta produktu
            AU->>BR: dodaj do koszyka, otwórz koszyk
            AU->>BR: przejdź do kasy
            opt ekran logowania
                AU->>BR: wejście jako gość, bez wpisywania danych
            end
            alt pierwszy krok kasy potwierdzony
                WWW--)BR: strona dostawy
            else brak przycisku albo blokada
                SH--)AU: zatrzymaj ścieżkę i zapisz powód
            end
        end
        AU->>RP: raw/C
    end

    Note over A,RP: Etap 3: ⚙️ analiza i raport z raw, deterministycznie

    AU->>AU: tryb i wersja Consent Mode, wycieki, wynik prywatności
    AU->>DL: zdarzenia i parametry z dataLayer i GA4
    DL--)AU: macierz zdarzeń i tabele parametrów
    AU->>EV: plansze dowodowe z HAR
    EV->>RP: screenshots
    AU->>RP: report.json
    AU->>RP: network.csv (pełny w raw, zamaskowany obok raportu)
    AU->>R: render_report
    R->>RP: odczytaj findings.json, jeśli istnieje
    RP--)R: ocena agenta albo brak pliku
    R->>RP: report.html

    Note over A,RP: Etap 4: 🤖 ocena agenta, niedeterministycznie

    opt ocena agenta (make audit-open, make review albo /analytics-audit)
        AU->>AG: make review: claude -p, tylko Read, Glob, Grep i zapis findings.json
        AG->>RP: 🤖 odczytaj i zweryfikuj raport, plansze i raw
        RP--)AG: dane z trzech przebiegów
        AG->>RP: 🤖 zapisz findings.json
        AG->>AU: ⚙️ make rebuild, bez wchodzenia na stronę
        AU->>R: render_report
        R->>RP: report.html z wnioskami agenta
        AG--)A: 🤖 ścieżka raportu i najważniejsze znaleziska
    end

    Note over A,RP: Etap 5: przegląd

    A->>RP: make open-report
    RP--)A: raport HTML w Chrome
    opt są wnioski agenta
        A->>RP: sprawdź je w planszach i raw
    end
```

- **Kod liczy, agent ocenia.** W raporcie te same ikony stoją przy sekcjach z kodu i przy
  wnioskach agenta.
- **Ścieżka zakupowa jest jedna,** tylko w przebiegu C po akceptacji, i kończy się przed wpisaniem
  jakichkolwiek danych.
