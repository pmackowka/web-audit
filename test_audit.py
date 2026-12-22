"""Testy parserów audit.py (bez przeglądarki): uv run python -m unittest test_audit.py"""
import json
import tempfile
import unittest
from pathlib import Path

from audit import (default_slug, CONSENT_STATE_JS, EMAIL_RE, check_privacy, click_consent_button, find_consent_buttons, find_secrets, ga4_hits, har_entries, leak_hits,
                   load_passes, make_masker, pass_challenge, validate_ecommerce, classify_consent, privacy_score)
from evidence import _snippets

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl"


class AuditParsers(unittest.TestCase):
    def test_cloudflare_challenge_stops_headless_audit(self):
        class Response:
            headers = {"cf-mitigated": "challenge"}
        with self.assertRaises(SystemExit):
            pass_challenge(None, Response(), headed=False)

    def test_find_secrets_takes_token_not_slug(self):
        self.assertEqual(find_secrets("https://x.pl/psychometry-test/0a1b2c3d4e?lang=pl", []), ["0a1b2c3d4e"])

    def test_mask_token_email_jwt(self):
        mask = make_masker(["0a1b2c3d4e"])
        self.assertEqual(mask("/t/0a1b2c3d4e jan@example.com " + JWT), "/t/0a1b… ja…@example.com eyJ…(JWT)")

    def test_ga4_batch_post_splits_events(self):
        req = {"t": 1, "phase": "przed", "host": "region1.google-analytics.com",
               "url": "https://region1.google-analytics.com/g/collect?v=2&tid=G-TEST&dl=https%3A%2F%2Fx.pl%2F",
               "post_body": "en=scroll&epn.percent_scrolled=90\r\nen=page_view&dr=https%3A%2F%2Fx.pl%2Fa"}
        hits = ga4_hits([req])
        self.assertEqual([h["params"]["en"] for h in hits], ["scroll", "page_view"])
        self.assertEqual(hits[1]["params"]["tid"], "G-TEST")

    def test_leak_detects_token_and_jwt_only_on_third_party(self):
        reqs = [
            {"t": 1, "phase": "przed", "host": "api.x.pl", "url": "https://api.x.pl/t/0a1b2c3d4e", "referer": None, "post_body": None},
            {"t": 2, "phase": "przed", "host": "intake.dd.eu", "url": "https://intake.dd.eu/rum", "referer": None,
             "post_body": '{"url":"https://x.pl/t/0a1b2c3d4e","referrer":"https://api.x.pl/' + JWT + '"}'},
        ]
        leaks = leak_hits(reqs, "www.x.pl", ["0a1b2c3d4e"])
        self.assertEqual(len(leaks), 1)
        self.assertIn("token 0a1b… (pola: url)", leaks[0]["what"])
        self.assertTrue(any(w.startswith("JWT") for w in leaks[0]["what"]))

    def test_mask_percent_encoded_email(self):
        self.assertEqual(make_masker([])("x?email=jan%40example.com"), "x?email=ja…@example.com")

    def test_snippets_never_cut_token_open(self):
        # JWT tuż przed tokenem: okno fragmentu zaczyna się w środku JWT — nie może zostać jawny
        body = '{"url":"https://x.pl/t/' + JWT + '/pl","referrer":"https://x.pl/t/0a1b2c3d4e"}'
        frags = _snippets(body, make_masker(["0a1b2c3d4e"]))
        self.assertTrue(frags)
        self.assertFalse(any("eyJzdWIi" in f or "c2lnbmF0dXJl" in f for f in frags))

    def test_har_numbering_from_one_and_load_skips_files(self):
        with tempfile.TemporaryDirectory() as d:
            har = Path(d) / "network.har"
            har.write_text(json.dumps({"log": {"entries": [
                {"request": {"url": "https://a"}, "startedDateTime": "2026-01-01T00:00:00Z", "response": {"status": 200}}]}}))
            idx, start = har_entries(har)
            self.assertEqual((idx["https://a"][0]["n"], start), (1, "2026-01-01T00:00:00Z"))
            (Path(d) / "raw").mkdir()
            (Path(d) / "raw" / ".DS_Store").write_text("")
            self.assertEqual(load_passes(Path(d)), {})
            raw = Path(d) / "raw" / "A"
            raw.mkdir()
            (raw / "pass.json").write_text("{}")
            for name in ("requests", "cookies", "storage", "datalayer"):
                (raw / f"{name}.json").write_text("[]")
            self.assertEqual(load_passes(Path(d))["A"]["consent"], {})
            state = {"before": {"ad_storage": {"default": False}}, "after": None}
            (raw / "consent.json").write_text(json.dumps(state))
            self.assertEqual(load_passes(Path(d))["A"]["consent"], state)

    def test_validate_ecommerce_rules(self):
        dl = [
            {"ecommerce": None},
            {"event": "view_item", "ecommerce": {"value": "10", "items": [{"item_id": "A", "price": "10"}]}},
            {"event": "view_item_list", "ecommerce": {"currency": "PLN", "items": [{"price": 5}]}},
            {"event": "productImpression", "ecommerce": {"impressions": [{"id": "A"}]}},
        ]
        ga4 = [{"params": {"en": "view_item", "pr1": "idA"}}]
        rows, seen = validate_ecommerce([{"url": "https://x.pl/p", "datalayer": dl}], ga4)
        problems = {(r[1], r[2].split(" (")[0]) for r in rows}
        self.assertIn(("view_item", "`value` bez `currency`"), problems)
        self.assertIn(("view_item", "`items[].price` nie jest liczbą"), problems)
        self.assertIn(("view_item_list", "1 z 1 produktów bez `item_id` i `item_name`"), problems)
        self.assertIn(("view_item_list", "brak `dataLayer.push({ecommerce: null})` przed zdarzeniem — dziedziczy poprzedni obiekt"), problems)
        self.assertIn(("view_item_list", "zdarzenie w dataLayer, ale brak żądania GA4 z tym `en`"), problems)
        self.assertTrue(any(r[1] == "productImpression" and "Universal Analytics" in r[2] for r in rows))
        # null wcześniej + push bez klucza `ecommerce` pomiędzy = model czysty, bez zgłoszenia
        rows2, _ = validate_ecommerce([{"url": "u", "datalayer": [{"ecommerce": None}, {"event": "pageview"},
                                        {"event": "view_item_list", "ecommerce": {"items": [{"item_id": "A"}]}}]}], [])
        self.assertFalse(any("ecommerce: null" in r[2] for r in rows2))
        self.assertEqual(seen["view_item"], 1)

    def test_secrets_fragment_base64_and_slug(self):
        self.assertEqual(find_secrets("https://app.x.pl/#/test/0a1b2c3d4e11", []), ["0a1b2c3d4e11"])
        self.assertEqual(find_secrets("https://x.pl/t?k=ab12+cd/ef==", []), ["ab12+cd/ef=="])
        self.assertEqual(find_secrets("https://shop.pl/p/buty-nike-air-max-90-123456", []), [])

    def test_mask_name_variants_and_bare_phone(self):
        mask = make_masker(["Jan Kowalski"])
        self.assertEqual(mask("q=Jan+Kowalski&n=JAN KOWALSKI"), "q=JanK…&n=JanK…")
        self.assertEqual(mask("tel=+48500600700"), "tel=+48…")

    def test_email_regex_skips_versions_and_images(self):
        self.assertEqual(EMAIL_RE.findall("rum@5.23.3 logo@2x.webp jan@example.com"), ["jan@example.com"])

    def test_custom_ecommerce_events_are_informational(self):
        dl = [{"event": "wlasne_zdarzenie", "ecommerce": {"value": "10", "currency": "abc"}},
              {"event": "productImpression", "ecommerce": {"impressions": []}}]
        rows, seen = validate_ecommerce([{"url": "u", "datalayer": dl}], [])
        self.assertEqual(dict(seen), {"wlasne_zdarzenie": 1, "productImpression": 1})
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r[3] == "info" and "zdarzenie własne" in r[2] for r in rows))
        self.assertIn("Universal Analytics", rows[1][2])

    def test_ecommerce_gtag_refund_and_value_events(self):
        dl = [["event", "view_item", {"items": [{"item_id": "A"}]}],
              {"ecommerce": None}, {"event": "refund", "ecommerce": {"transaction_id": "T1", "value": 5, "currency": "PLN"}},
              {"ecommerce": None}, {"event": "begin_checkout", "ecommerce": {"items": [{"item_id": "A"}]}}]
        rows, seen = validate_ecommerce([{"url": "u", "datalayer": dl}], [])
        problems = {(r[1], r[2]) for r in rows}
        self.assertEqual(seen["view_item"], 1)  # gtag() też jest walidowany
        self.assertIn(("view_item", "brak `value` (zalecane do raportowania)"), problems)
        self.assertIn(("begin_checkout", "brak `value` (zalecane do raportowania)"), problems)
        self.assertFalse(any(r[1] == "refund" and "items" in r[2] for r in rows))
        self.assertFalse(any(r[1] == "view_item" and "ecommerce: null" in r[2] for r in rows))


    def test_classify_consent_modes(self):
        v2 = {"ad_storage": "denied", "analytics_storage": "denied", "ad_user_data": "denied", "ad_personalization": "denied"}
        def p(cmds=(), **hits):  # hits: przed=[gcs…], po=[gcs…]; None = żądanie bez gcs
            return {"datalayer": [{"datalayer": [list(c) for c in cmds]}],
                    "ga4": [{"phase": ph, "params": {} if g is None else {"gcs": g}} for ph, gs in hits.items() for g in gs]}
        default = ["consent", "default", v2]
        grant = ["consent", "update", {k: "granted" for k in v2}]
        # Advanced z komendami dataLayer oraz poprawnymi stanami w A/B/C.
        info, rows = classify_consent({"A": p([default], przed=["G100"]),
                                       "B": p([default], przed=["G100"], po=["G100"]),
                                       "C": p([default, grant], przed=["G100"], po=["G111"])})
        self.assertEqual((info["mode"], info["version"]), ("advanced", "v2"))
        self.assertEqual([r[2] for r in rows], ["info"])
        # Basic wymaga obserwacji B bez pomiaru i C z pomiarem po akceptacji.
        info, rows = classify_consent({"A": p(), "B": p(), "C": p([default, grant], po=["G111"])})
        self.assertEqual((info["mode"], info["version"]), ("basic", "v2"))
        self.assertFalse(any(r[2] in {"wysoka", "średnia"} for r in rows))
        info, rows = classify_consent({"A": p(), "B": p(po=["G100"]), "C": p([grant], po=["G111"])})
        self.assertEqual(info["mode"], "nieustalony")
        self.assertTrue(any("mimo odmowy" in r[1] for r in rows))
        self.assertEqual(classify_consent({"A": p(), "C": p([grant], po=["G111"])})[0]["mode"], "nieustalony")
        # Default v1 z granted i brak Consent Mode w ogóle.
        info, rows = classify_consent({"A": p([["consent", "default", {"ad_storage": "denied", "analytics_storage": "granted"}]], przed=["G101"])})
        self.assertEqual((info["mode"], info["version"]), ("nieustalony", "v1"))
        self.assertTrue(any("ad_user_data" in r[1] for r in rows) and any("granted" in r[1] for r in rows))
        self.assertEqual(classify_consent({"A": p(przed=[None])})[0]["mode"], "brak Consent Mode")
        self.assertEqual(classify_consent({"A": p()})[0]["mode"], "nieustalony")
        self.assertEqual(classify_consent({"A": p(przed=["G100"])})[0]["version"], "nieustalona")

    def test_consent_template_state_without_datalayer(self):
        keys = ("ad_storage", "analytics_storage", "ad_user_data", "ad_personalization")
        before = {k: {"default": False} for k in keys}
        after = {k: {"default": False, "update": True} for k in keys}
        a = {"datalayer": [], "ga4": [{"phase": "przed", "params": {"gcs": "G100"}}],
             "consent": {"before": before}}
        c = {"datalayer": [], "ga4": [{"phase": "po", "params": {"gcs": "G111"}}],
             "consent": {"before": before, "after": after}}
        info, rows = classify_consent({"A": a, "C": c})
        self.assertEqual((info["mode"], info["version"]), ("advanced", "v2"))
        self.assertTrue(any("ics.entries" in item for item in info["version_evidence"]))
        self.assertFalse(any(r[2] in {"wysoka", "średnia"} for r in rows))
        # Również starsze raw bez pliku consent.json: gcs potwierdza tylko storage, bez wersji.
        a.pop("consent")
        c.pop("consent")
        info, rows = classify_consent({"A": a, "C": c})
        self.assertEqual((info["mode"], info["version"]), ("advanced", "nieustalona"))
        self.assertFalse(any(r[2] in {"wysoka", "średnia"} for r in rows))

    def test_review_fixes_region_plus_token_globals(self):
        # Region PL ma pierwszeństwo przed komendą bez regionu (osobno dla każdego parametru).
        v2 = {"ad_storage": "denied", "analytics_storage": "denied", "ad_user_data": "denied", "ad_personalization": "denied"}
        cmds = [["consent", "default", {k: "granted" for k in v2}], ["consent", "default", {**v2, "region": ["PL", "DE"]}]]
        a = {"datalayer": [{"datalayer": cmds}], "ga4": [{"phase": "przed", "params": {"gcs": "G100"}}]}
        mode, rows = classify_consent({"A": a})
        self.assertEqual(mode["mode"], "advanced")
        self.assertFalse(any("granted" in r[1] for r in rows))
        # Token z „+” po parse_qsl (spacja) nadal maskowany.
        self.assertNotIn("cd/ef", make_masker(["ab12+cd/ef=="])("u=https://x.pl/?k=ab12 cd/ef=="))


class BrowserSafety(unittest.TestCase):
    """Lokalny HTML (set_content), bez ruchu sieciowego poza 127.0.0.1:9 (odrzucane połączenie)."""

    HTML = """
    <form action="/start-test"><p>Wyrażam zgodę na przetwarzanie danych (RODO).</p>
      <button type="submit">Zgadzam się</button></form>
    <div style="position:fixed;bottom:0">Ta strona używa plików cookie.
      <button>Akceptuję wszystkie</button><button>Odrzuć</button></div>
    <a href="http://127.0.0.1:9/polityka-prywatnosci">Polityka prywatności</a>
    <a href="http://127.0.0.1:9/rodo/withdraw/abc">Polityka — wycofaj zgodę</a>
    <a href="http://127.0.0.1:9/polityka/0a1b2c3d4e">Polityka z tokenem</a>"""

    def test_clicks_only_cookie_banner_and_skips_unsafe_links(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            context = browser.new_context()
            page = context.new_page()
            page.set_content(self.HTML)
            buttons = find_consent_buttons(page)
            self.assertEqual(buttons["accept"]["text"], "Akceptuję wszystkie")
            self.assertEqual(buttons["reject"]["text"], "Odrzuć")
            page.set_content(self.HTML.replace("<div style=\"position:fixed;bottom:0\">", "<div>"))
            self.assertIsNone(find_consent_buttons(page)["accept"])  # sam formularz RODO → brak kliknięcia
            checked = check_privacy(page, context, ["0a1b2c3d4e"])["checked"]
            self.assertEqual([c["href"] for c in checked], ["http://127.0.0.1:9/polityka-prywatnosci"])
            browser.close()


    def test_reject_in_two_clicks_only_with_optional_switches_off(self):
        from playwright.sync_api import sync_playwright
        html = """<div style="position:fixed;bottom:0">Używamy plików cookie.
          <button data-ta="cookie-btn-more" onclick="document.querySelector('section').hidden = false">Ustawienia</button>
          </div><section role="dialog" hidden><p>Ustawienia ciasteczek i zgód</p>
          <input type="checkbox" checked disabled aria-label="Niezbędne">
          <input type="checkbox" id="optional" aria-label="Analityka">
          <button onclick="document.body.dataset.saved = 'true'">Zapisz ustawienia</button></section>"""
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.set_content(html)
            button = find_consent_buttons(page)["reject"]
            phase = ["przed"]
            self.assertIn("2 kliknięcia", click_consent_button(page, button, phase))
            self.assertEqual(phase, ["po"])
            self.assertEqual(page.locator("body").get_attribute("data-saved"), "true")
            page.set_content(html.replace('id="optional"', 'id="optional" checked'))
            phase = ["przed"]
            self.assertIsNone(click_consent_button(page, find_consent_buttons(page)["reject"], phase))
            self.assertEqual(phase, ["przed"])
            self.assertIsNone(page.locator("body").get_attribute("data-saved"))
            browser.close()

    def test_read_consent_state_from_google_tag(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            self.assertIsNone(page.evaluate(CONSENT_STATE_JS))
            page.set_content("<script>window.google_tag_data = {ics: {entries: {ad_storage: {default: false, update: true}, ad_user_data: {default: 'denied'}, other: {default: true}}}};</script>")
            self.assertEqual(page.evaluate(CONSENT_STATE_JS), {"ad_storage": {"default": False, "update": True}})
            browser.close()

    def test_privacy_score_penalties(self):
        def req(url, phase):
            return {"t": 1, "phase": phase, "host": "x", "url": url, "post_body": None, "referer": None}
        def pas(reqs):
            return {"requests": reqs, "ga4": ga4_hits(reqs), "leaks": [], "datalayer": []}
        clean = {"A": pas([req("https://www.googletagmanager.com/gtm.js?id=GTM-X", "przed")])}
        self.assertEqual(privacy_score(clean), (100, "bez kar"))
        ga = "https://region1.google-analytics.com/g/collect?v=2&tid=G-T&gcs={}"
        dirty = {"A": pas([req(ga.format("G111"), "przed"), req("https://connect.facebook.net/fbevents.js", "przed")]),
                 "B": pas([req(ga.format("G100"), "po")])}  # ping bez ciasteczek po odmowie — bez kary
        score, detail = privacy_score(dirty)
        self.assertEqual((score, detail), (72, "przed zgodą −20, Consent Mode −8"))  # granted przed zgodą (5) + brak default (3)
    def test_privacy_score_cookieless_pings_and_two_step_reject(self):
        def pas(urls, reject):
            reqs = [{"t": 1, "phase": "przed", "host": "x", "url": u, "post_body": None, "referer": None} for u in urls]
            return {"requests": reqs, "ga4": ga4_hits(reqs), "leaks": [], "datalayer": [], "buttons": {"reject": reject}}
        urls = ["https://region1.google-analytics.com/g/collect?v=2&tid=G-T&gcs=G100",
                "https://shop.pl/gs/pagead/conversion/1/?gcs=G100"]
        self.assertEqual(privacy_score({"A": pas(urls, None)})[0], 100)
        self.assertEqual(privacy_score({"A": pas(urls, "Dostosuj → Zapisz (odmowa, 2 kliknięcia)")}),
                         (90, "brak „odrzuć” na 1. warstwie −10"))

    def test_default_slug_from_domain(self):
        self.assertEqual(default_slug("https://www.example.com/kategoria?x=1"), "example.com")


if __name__ == "__main__":
    unittest.main()
