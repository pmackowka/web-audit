"""Zapis wszystkich żądań z HAR jako CSV i podsumowanie do raportu.

HAR (raw/<przebieg>/network.har) zawiera nagłówki, cookies i treść odpowiedzi bez sanityzacji, więc zostaje
lokalnie. CSV nie ma nagłówków ani ciał; pełny trafia do raw/, zamaskowany do katalogu raportu.
"""

import csv
import datetime as dt
import json
import re
from collections import defaultdict
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

COLUMNS = ["przebieg", "lp", "sekundy", "czas_utc", "faza", "metoda", "domena", "sciezka", "kod", "typ",
           "bajtow", "cid", "zdarzenie", "url"]

# Klucze publiczne i tokeny w query (np. Datadog dd-api-key / clientToken) — maskujemy niezależnie od secrets.
KEY_PARAM_RE = re.compile(r"(?i)([?&](?:dd-api-key|client[_-]?token|api[_-]?key|access[_-]?token|token|key)=)([^&#]+)")


def mask_keys(text: str) -> str:
    return KEY_PARAM_RE.sub(lambda m: m.group(1) + m.group(2)[:4] + "…", text)


def _iso(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def _body_bytes(request: dict) -> int:
    """bodySize z HAR; gdy Playwright nie zapisał treści (np. multipart), nagłówek Content-Length."""
    size = max(request.get("bodySize") or 0, 0)
    if size:
        return size
    for header in request.get("headers", []):
        if header["name"].lower() == "content-length" and header["value"].isdigit():
            return int(header["value"])
    return 0


def har_rows(har_path: Path, mode: str, requests: list[dict] | None = None) -> list[dict]:
    """Jeden wiersz na wpis HAR; lp = numer wpisu (jak „wpis #n” na planszach dowodowych).
    Faza przed/po pochodzi z log żądań (requests.json), dopasowana po URL w kolejności wysłania."""
    if not har_path.exists():
        return []
    entries = json.loads(har_path.read_text())["log"]["entries"]
    phases = defaultdict(list)
    for r in sorted(requests or [], key=lambda r: r["t"]):
        phases[r["url"]].append(r["phase"])
    start = _iso(entries[0]["startedDateTime"]) if entries else None
    rows = []
    for n, e in enumerate(entries, 1):
        req, url = e["request"], e["request"]["url"]
        parts = urlsplit(url)
        params = dict(parse_qsl(parts.query))
        events = [params["en"]] if "en" in params else []
        if "/collect" in url:  # POST GA4 z batchem: jedna linia body = jedno zdarzenie
            for line in (req.get("postData", {}).get("text") or "").split("\r\n"):
                if "en" in (p := dict(parse_qsl(line))):
                    events.append(p["en"])
        started = _iso(e["startedDateTime"])
        rows.append({
            "przebieg": mode, "lp": n, "sekundy": round((started - start).total_seconds(), 3),
            "czas_utc": started.astimezone(dt.timezone.utc).strftime("%H:%M:%S.%f")[:-3],
            "faza": phases[url].pop(0) if phases.get(url) else "", "metoda": req["method"],
            "domena": parts.hostname or "", "sciezka": parts.path, "kod": e["response"]["status"],
            "typ": e.get("_resourceType", ""), "bajtow": _body_bytes(req), "cid": params.get("cid", ""),
            "zdarzenie": "; ".join(events), "url": url,
        })
    return rows


def _masked(text: str, mask) -> str:
    """mask() dekoduje %xx; gdy poza dekodowaniem nic nie zamaskował, zostaje oryginał (adres jako dowód)."""
    result = mask(mask_keys(text))
    return text if result == unquote(unquote(text)) else result


def _write(path: Path, rows: list[dict], mask=None) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        for row in rows:
            w.writerow({k: _masked(v, mask) if mask and isinstance(v, str) else v for k, v in row.items()})


def write_network(out: Path, nets: dict[str, list[dict]], mask) -> None:
    """Pełny CSV w raw/<przebieg>/, zamaskowany (wszystkie przebiegi razem) w katalogu raportu."""
    for mode, rows in nets.items():
        if rows:
            _write(out / "raw" / mode / "network.csv", rows)
    all_rows = [row for rows in nets.values() for row in rows]
    if all_rows:
        _write(out / "network.csv", all_rows, mask)


def _short(path: str, limit: int = 70) -> str:
    return path if len(path) <= limit else path[:limit] + "…"


def summary(nets: dict[str, list[dict]], tool_of) -> dict:
    """Dane sekcji raportu: pierwsza sekunda przebiegu A (żądania do rozpoznanych narzędzi), największe paczki, /replay.
    tool_of(url) → nazwa narzędzia albo None."""
    all_rows = [row for rows in nets.values() for row in rows]
    first = [(r, tool_of(r["url"])) for r in nets.get("A", []) if r["sekundy"] <= 1]
    first = [(r, tool) for r, tool in first if tool]
    biggest = sorted((r for r in all_rows if r["bajtow"]), key=lambda r: -r["bajtow"])[:10]
    replay = [r for r in all_rows if "/replay" in r["sciezka"]]
    return {
        "counts": {m: len(rows) for m, rows in nets.items()},
        "first_total": len(first),
        "first": [[r["sekundy"], tool, r["domena"], _short(r["sciezka"]), r["kod"], r["bajtow"]] for r, tool in first[:25]],
        "biggest": [[r["przebieg"], r["faza"], r["domena"], _short(r["sciezka"]), r["bajtow"]] for r in biggest],
        "replay": {"count": len(replay), "bytes": sum(r["bajtow"] for r in replay)},
    }
