"""Obserwowane zdarzenia i parametry według publicznej referencji GA4."""

import json
import math
import re
from collections import Counter, defaultdict
from urllib.parse import urldefrag

# https://developers.google.com/analytics/devguides/collection/ga4/reference/events
ECOM_EVENTS = {"view_item_list", "select_item", "view_item", "add_to_wishlist", "add_to_cart", "remove_from_cart",
               "view_cart", "begin_checkout", "add_shipping_info", "add_payment_info", "purchase", "refund",
               "view_promotion", "select_promotion"}
VALUE_EVENTS = ECOM_EVENTS - {"view_item_list", "select_item", "view_promotion", "select_promotion"}
UA_KEYS = {"impressions", "detail", "add", "remove", "checkout", "purchase", "promoView", "promoClick", "click", "currencyCode"}
NUMERIC = ("price", "discount", "quantity", "index")
SHOP_STEPS = (("lista", "view_item_list"), ("lista", "select_item"), ("produkt", "view_item"),
              ("produkt", "add_to_cart"), ("koszyk", "view_cart"), ("checkout", "begin_checkout"))
PAGE_TYPES = {"home": "główna", "list": "lista", "product": "produkt", "cart": "koszyk", "checkout": "checkout", "unknown": "nieustalony"}
PROMOTION_FIELDS = ("promotion_id", "promotion_name", "creative_name", "creative_slot")
LIST_FIELDS = ("item_list_id", "item_list_name")
ITEM_CODES = {"id": "item_id", "nm": "item_name", "pr": "price", "qt": "quantity", "ds": "discount",
              "li": "item_list_id", "ln": "item_list_name", "pi": "promotion_id", "pn": "promotion_name",
              "cn": "creative_name", "cs": "creative_slot"}


def is_num(value) -> bool:
    return (isinstance(value, int) and not isinstance(value, bool)) or (isinstance(value, float) and math.isfinite(value))


def layer_events(layer) -> list[tuple[str, dict]]:
    events = []
    for push in layer if isinstance(layer, list) else []:
        if isinstance(push, dict) and isinstance(push.get("event"), str):
            ecommerce = push.get("ecommerce")
            events.append((push["event"], {**push, **ecommerce} if isinstance(ecommerce, dict) else push))
        elif isinstance(push, list) and len(push) >= 2 and push[0] == "event" and isinstance(push[1], str):
            events.append((push[1], push[2] if len(push) > 2 and isinstance(push[2], dict) else {}))
    return events


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else value
    except (ValueError, TypeError):
        return value


def measurement_params(params: dict) -> dict:
    """Dekodowanie obserwowanego formatu collect (ep/epn, cu, prN); Google nie dokumentuje go jako kontraktu."""
    result = {"_page_location": params.get("dl")}
    for key, value in params.items():
        if key.startswith("ep."):
            result[key[3:]] = value
        elif key.startswith("epn."):
            result[key[4:]] = number(value)
    if "cu" in params:
        result["currency"] = params["cu"]
    items = []
    for key, value in sorted(params.items(), key=lambda pair: int(pair[0][2:]) if re.fullmatch(r"pr\d+", pair[0]) else 0):
        if not re.fullmatch(r"pr\d+", key):
            continue
        item = {}
        for part in value.split("~"):
            field = ITEM_CODES.get(part[:2])
            if field:
                item[field] = number(part[2:]) if field in NUMERIC else part[2:]
        items.append(item)
    if items:
        result["items"] = items
    return result


def url_key(url: str) -> str:
    return urldefrag(url).url.rstrip("/")


def page_type(page: dict, hits: list[dict], index: int) -> str:
    if page.get("page_type") in PAGE_TYPES and page["page_type"] != "unknown":
        return PAGE_TYPES[page["page_type"]]
    # W starych raw/ typ bywa jawnym polem dataLayer lub content_group; sama nazwa zdarzenia go nie dowodzi.
    candidates = [v for push in (page.get("datalayer") or []) if isinstance(push, dict)
                  for k, v in push.items() if isinstance(k, str) and k.lower().replace("_", "") in ("pagetype", "contentgroup")]
    candidates += [h["params"].get("ep.content_group") for h in hits]
    names = {"homepage": "główna", "home": "główna", "listingpage": "lista", "categorypage": "lista", "list": "lista",
             "productpage": "produkt", "product": "produkt", "cartpage": "koszyk", "cart": "koszyk", "checkout": "checkout", "checkoutpage": "checkout"}
    kinds = {names[v.lower().replace("_", "").replace(" ", "")] for v in candidates if isinstance(v, str) and v.lower().replace("_", "").replace(" ", "") in names}
    if len(kinds) == 1:
        return kinds.pop()
    return "główna" if index == 0 else "nieustalony"


def collect_observations(p: dict, mode: str) -> list[dict]:
    pages = p.get("datalayer", [])
    hits = p.get("ga4", [])  # także pingi sprzed zgody: page_view wychodzi przed kliknięciem w baner
    observations = []
    used = set()
    legacy_counts = Counter(url_key(pg["url"]) for pg in pages if "request_start" not in pg)
    for index, pg in enumerate(pages):
        if "request_start" in pg and "request_end" in pg:
            matched = [(i, h) for i, h in enumerate(hits) if i not in used and h.get("request_index") is not None
                       and pg["request_start"] <= h["request_index"] < pg["request_end"]]
        else:
            matched = [(i, h) for i, h in enumerate(hits) if i not in used and h["params"].get("dl") and url_key(h["params"]["dl"]) == url_key(pg["url"])]
        used.update(i for i, _ in matched)
        page_hits = [h for _, h in matched]
        observations.append({"url": pg["url"], "type": page_type(pg, page_hits, index), "step": pg.get("step"),
                             "source_url": pg.get("source_url"), "visit": pg.get("visit", index), "source_visit": pg.get("source_visit"), "complete": pg.get("data_layer_complete", isinstance(pg.get("datalayer"), list)),
                             "precise": legacy_counts[url_key(pg["url"])] <= 1,
                             "dl": layer_events(pg.get("datalayer")), "ga": [(h["params"].get("en"), measurement_params(h["params"]), h["params"].get("tid", "")) for h in page_hits if h["params"].get("en")]})
    remaining = [h for i, h in enumerate(hits) if i not in used and h["params"].get("en")]
    if remaining:
        observations.append({"url": "—", "type": "nieustalony", "step": None, "source_url": None, "visit": len(pages), "source_visit": None, "complete": False, "precise": False,
                             "dl": [], "ga": [(h["params"]["en"], measurement_params(h["params"]), h["params"].get("tid", "")) for h in remaining]})
    return observations


def duplicate_key(params: dict) -> str:
    # Pomijamy czas, numer żądania i inne techniczne parametry, zachowujemy treść pomiaru.
    relevant = {"_page_location", "currency", "value", "items", *LIST_FIELDS, *PROMOTION_FIELDS}
    return json.dumps({key: value for key, value in params.items() if key in relevant}, sort_keys=True, ensure_ascii=False)


def event_matrix(observations: list[dict], mode: str, journey: dict) -> list[list]:
    completed = {step["event"] for step in journey.get("steps", [])}
    rows = defaultdict(lambda: {"dl": 0, "ga": 0, "dl_duplicates": Counter(), "ga_duplicates": Counter(), "status": Counter()})
    observed_shop = journey.get("status") in ("zatrzymana", "ukończona do checkoutu") or any(o["type"] in ("lista", "produkt", "koszyk", "checkout") for o in observations)
    step_types = {event: kind for kind, event in SHOP_STEPS}
    untested_actions = {"select_item", "add_to_cart", "view_cart", "begin_checkout", "purchase", "refund", "add_shipping_info", "add_payment_info", "remove_from_cart", "add_to_wishlist", "select_promotion"}
    for obs in observations:
        kind, step = obs["type"], obs["step"]
        expected = set()
        if obs["url"] != "—" and not step:
            expected.add("page_view")
            expected |= {"lista": {"view_item_list"}, "produkt": {"view_item"}}.get(kind, set())
        elif step:
            if step in completed:
                expected.add(step)
            if step == "select_item" and "view_item" in completed:
                expected.add("view_item")
            if kind == "koszyk" and "view_cart" in completed:
                expected.add("view_cart")
            if obs["source_url"] != obs["url"] and kind in ("produkt", "koszyk", "checkout"):
                expected.add("page_view")
        names = {event for event, _ in obs["dl"]} | {event for event, _, _ in obs["ga"]}
        names = expected | (names & (ECOM_EVENTS | {"page_view"}))
        for event in sorted(names):
            row_kind = "checkout" if event == "purchase" else step_types.get(event, kind) if step == event else kind
            dl = sum(name == event for name, _ in obs["dl"])
            ga = sum(name == event for name, _, _ in obs["ga"])
            if event == "purchase" or (event in untested_actions and event not in completed):
                status = "niesprawdzone"
            elif ga:
                status = "wysłane do GA4"
            elif dl:
                status = "dataLayer, brak przypisanego żądania"
            elif mode != "C" or not obs["complete"] or not obs["precise"]:
                status = "nieustalone"
            else:
                status = "brak"
            row = rows[(row_kind, event)]
            row["dl"] += dl
            row["ga"] += ga
            if obs["precise"]:
                visit = obs["source_visit"] if step == event and obs["source_visit"] is not None else obs["visit"]
                row["dl_duplicates"].update((visit, duplicate_key(params)) for name, params in obs["dl"] if name == event)
                row["ga_duplicates"].update((visit, tid, duplicate_key(params)) for name, params, tid in obs["ga"] if name == event and tid)
            row["status"][status] += 1
    if observed_shop:
        for key in SHOP_STEPS:
            if key not in rows:
                rows[key]["status"]["niesprawdzone"] += 1
        for event in ("add_shipping_info", "add_payment_info"):
            rows[("checkout", event)]["status"].setdefault("niesprawdzone", 1)
    # Zakup jest zawsze poza zakresem, także jeśli tag wysłał taki event przypadkowo.
    if ("checkout", "purchase") not in rows:
        rows[("checkout", "purchase")]["status"]["niesprawdzone"] = 1
    order = {"główna": 0, "lista": 1, "produkt": 2, "koszyk": 3, "checkout": 4, "nieustalony": 5}
    return [[kind, event, ", ".join(f"{status} ({n})" if len(row["status"]) > 1 or n > 1 else status for status, n in row["status"].items()),
             row["dl"], row["ga"], sum(n - 1 for n in row["dl_duplicates"].values()), sum(n - 1 for n in row["ga_duplicates"].values())] for (kind, event), row in sorted(rows.items(), key=lambda pair: (order.get(pair[0][0], 6), pair[0][1]))]


def samples(params: dict, field: str) -> list[tuple[str, object]]:
    items = params.get("items")
    if field == "items":
        return [("", len(items) if isinstance(items, list) else None if items is None else "nie jest tablicą")]
    if field in ("currency", "value"):
        return [("", params.get(field))]
    if not isinstance(items, list):
        return [("", params.get(field))] if field in LIST_FIELDS + PROMOTION_FIELDS else []
    result = []
    for i, item in enumerate(items):
        item = item if isinstance(item, dict) else {}
        identity = str(item.get("item_id") or item.get("item_name") or f"#{i + 1}")
        if field == "items[].item_id|item_name":
            choices = (item.get("item_id"), item.get("item_name"))
            value = next((v for v in choices if isinstance(v, str) and v.strip()), choices[0] or choices[1])
            identity = ""
        elif field == "items[].price":
            value = item.get("price")
        else:
            value = item.get(field) if item.get(field) not in (None, "") else params.get(field)
        result.append((identity, value))
    if not result and field in LIST_FIELDS + PROMOTION_FIELDS:
        result.append(("", params.get(field)))
    return result


def valid_value(field: str, value) -> bool:
    if field == "items":
        return isinstance(value, int) and not isinstance(value, bool) and value > 0
    if field in ("value", "items[].price"):
        return is_num(value)
    if field == "currency":
        return isinstance(value, str) and bool(re.fullmatch(r"[A-Z]{3}", value))
    return isinstance(value, str) and bool(value.strip())


def parameter_stats(events: list[dict], field: str) -> tuple[Counter, int]:
    stats = Counter()
    defects = 0
    for params in events:
        for _, value in samples(params, field):
            if value is None or value == "":
                state = "brak"
            elif not valid_value(field, value):
                state = "błędny"
            else:
                state = "poprawny"
            # value musi odpowiadać sumie cen i ilości, jeśli dane są dostępne.
            if field == "value" and state == "poprawny":
                items = params.get("items")
                if isinstance(items, list) and items and all(isinstance(item, dict) and is_num(item.get("price")) and ("quantity" not in item or is_num(item["quantity"])) for item in items):
                    if abs(value - sum(item["price"] * item.get("quantity", 1) for item in items)) > 0.01:
                        state = "niespójna suma"
            stats[state] += 1
            if state != "poprawny" and (field in ("items", "items[].item_id|item_name") or (field == "currency" and params.get("value") is not None)):
                defects += 1
    return stats, defects


def describe_stats(stats: Counter) -> str:
    total = sum(stats.values())
    if not total:
        return "—"
    notes = [f"{stats['poprawny']}/{total} poprawnych"]
    notes += [f"{stats[k]} {k}" for k in ("brak", "błędny", "niespójna suma") if stats[k]]
    return "; ".join(notes)


def comparable(params: dict, field: str) -> Counter:
    # Porównanie ilości i wartości w obrębie strony, po identyfikatorze produktu gdy jest dostępny.
    return Counter((identity, ("number", value) if is_num(value) else ("other", json.dumps(value, sort_keys=True, ensure_ascii=False)))
                   for identity, value in samples(params, field))


def aggregate_parameters(observations: list[dict]) -> list[list]:
    rows = []
    names = sorted({event for obs in observations for event, _ in obs["dl"]} | {event for obs in observations for event, _, _ in obs["ga"]})
    for name in names:
        if name not in ECOM_EVENTS or name == "purchase":
            continue
        dl = [params for obs in observations for event, params in obs["dl"] if event == name]
        ga = [params for obs in observations for event, params, _ in obs["ga"] if event == name]
        fields = [("items", "wymagany" if name not in ("refund", "select_promotion") else "warunkowy"),
                  ("items[].item_id|item_name", "wymagany w pozycji"), ("items[].price", "zalecany")]
        if name in VALUE_EVENTS or any(p.get("value") is not None for p in dl + ga):
            fields.append(("value", "zalecany do wartości"))
        if name in VALUE_EVENTS or name == "view_item_list" or any(p.get("value") is not None or p.get("currency") is not None for p in dl + ga):
            fields.append(("currency", "wymagany przy value"))
        if name not in ("view_promotion", "select_promotion") or any(any(p.get(k) for k in LIST_FIELDS) for p in dl + ga):
            fields += [(field, "zalecany (lista)") for field in LIST_FIELDS]
        if name in ("view_promotion", "select_promotion"):
            fields += [(field, "zalecany (promocja)") for field in PROMOTION_FIELDS]
        for field, reference in fields:
            dl_stats, _ = parameter_stats(dl, field)
            ga_stats, defects = parameter_stats(ga, field)
            checked, different, unmatched = 0, 0, 0
            for obs in observations:
                d = [p for event, p in obs["dl"] if event == name]
                by_destination = defaultdict(list)
                for event, params, tid in obs["ga"]:
                    if event == name:
                        by_destination[tid].append(params)
                if not d or not by_destination or not obs["precise"]:
                    if d or by_destination:
                        unmatched += 1
                    continue
                for g in by_destination.values():
                    if len(d) != len(g):
                        unmatched += 1
                        continue
                    left, right = Counter(), Counter()
                    for params in d:
                        left.update(comparable(params, field))
                    for params in g:
                        right.update(comparable(params, field))
                    checked += max(sum(left.values()), sum(right.values()))
                    different += max(sum((left - right).values()), sum((right - left).values()))
            difference = f"{different}/{checked} różnych" if checked else "nieustalone"
            if unmatched:
                difference += f"; {unmatched} bez jednoznacznej pary"
            weight = "wysoka" if defects and reference.startswith("wymagany") else "—"
            if weight == "wysoka" and name in ("view_promotion", "select_promotion") and field.startswith("items[]") \
                    and all(any(item.get(k) for item in p.get("items", []) for k in ("promotion_id", "promotion_name")) for p in ga):
                weight = "niska"  # promocja bez produktu: raport promocji i tak ma jej id/nazwę
            if weight == "—" and field == "items" and name == "select_promotion" and defects:
                weight = "średnia"  # Brak items ogranicza raport promocji (referencja GA4).
            if weight == "—" and field in ("value", "items[].price") and (ga_stats["błędny"] or ga_stats["niespójna suma"]):
                weight = "średnia"  # Wysłana niepoprawna wartość wpływa na raporty wartości/ceny.
            rows.append([name, field, reference, describe_stats(dl_stats), describe_stats(ga_stats), difference, weight])
    return rows


def build_data_layer(passes: dict) -> dict:
    mode = "C" if "C" in passes else "A"
    p = passes[mode]
    observations = collect_observations(p, mode)
    journey = p.get("journey") or {"status": "niesprawdzona", "steps": [], "reason": "raw/ zebrane bez potwierdzonej ścieżki zakupowej"}
    selection = passes["A"].get("selection") or {}
    if not selection:
        selection = {"list": next((o["url"] for o in observations if o["type"] == "lista"), None),
                     "product": next((o["url"] for o in observations if o["type"] == "produkt"), None)}
    custom_dl = Counter(event for obs in observations for event, _ in obs["dl"] if event not in ECOM_EVENTS | {"page_view"} and not event.startswith("gtm."))
    custom_ga = Counter(event for obs in observations for event, _, _ in obs["ga"] if event not in ECOM_EVENTS | {"page_view"})
    return {"mode": mode, "selection": selection, "journey": journey,
            "pages": [[obs["type"], obs["url"]] for obs in observations if obs["url"] != "—"],
            "matrix": event_matrix(observations, mode, journey), "parameters": aggregate_parameters(observations),
            "custom": [[event, custom_dl[event], custom_ga[event]] for event in sorted(custom_dl.keys() | custom_ga.keys())]}
