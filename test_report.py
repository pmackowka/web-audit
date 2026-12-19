"""Test renderowania raportu z danych bez uruchamiania przeglądarki."""

import json
import tempfile
import unittest
from pathlib import Path

from audit import build_report, make_masker
from report import render_report


class ReportRenderer(unittest.TestCase):
    def test_findings_order_and_html_escaping(self):
        url = "https://example.com/"
        passes = {"A": {"final_url": url, "click": None, "buttons": {"reject": None, "accept": None},
                        "requests": [], "ga4": [], "leaks": [], "globals": {}, "datalayer": [],
                        "cookies": [], "storage": {}}}
        passes["B"] = {**passes["A"], "click": "Ustawienia → zapis bez zgód"}
        report = build_report(url, "<script>automatyczny</script>", "2026-01-01", passes, [], [])
        findings = {"findings": [
            {"severity": "niska", "title": "Niska"},
            {"severity": "wysoka", "title": "Wysoka pierwsza"},
            {"severity": "średnia", "title": "Średnia"},
            {"severity": "krytyczna", "title": "<script>krytyczna</script>"},
            {"severity": "wysoka", "title": "Wysoka druga"},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "report.json").write_text(json.dumps(report), encoding="utf-8")
            path = out / "findings.json"
            source = json.dumps(findings)
            path.write_text(source, encoding="utf-8")
            render_report(out, make_masker([]))
            html = (out / "report.html").read_text(encoding="utf-8")
            self.assertNotIn("<script>", html)
            self.assertIn("Ustawienia → zapis bez zgód (odmowa, 2 kliknięcia)", html)
            self.assertIn("&lt;script&gt;automatyczny&lt;/script&gt;", html)
            self.assertIn('<h2>Podsumowanie audytora <span class="origin agent">', html)
            self.assertIn('<h2>Consent Mode <span class="origin">', html)
            positions = [html.index(title) for title in (
                "&lt;script&gt;krytyczna&lt;/script&gt;", "Wysoka pierwsza", "Wysoka druga", "Średnia", "Niska")]
            self.assertEqual(positions, sorted(positions))
            self.assertEqual(path.read_text(encoding="utf-8"), source)
            findings["findings"][0]["severity"] = "nieznana"
            path.write_text(json.dumps(findings), encoding="utf-8")
            with self.assertRaises(ValueError):
                render_report(out, make_masker([]))
            path.unlink()
            render_report(out, make_masker([]))
            plain = (out / "report.html").read_text(encoding="utf-8")
            self.assertNotIn("Podsumowanie audytora", plain)
            self.assertNotIn('class="origin agent"', plain)

    def test_decision_relevant_recipients_and_cookies(self):
        url = "https://shop.example/"
        base = {"final_url": url, "click": None, "buttons": {"reject": None, "accept": None},
                "requests": [], "ga4": [], "leaks": [], "globals": {}, "datalayer": [], "cookies": [], "storage": {}}
        def req(host, kind, path):
            return {"host": host, "url": f"https://{host}/{path}", "type": kind, "phase": "przed", "referer": url, "post_body": None}
        def cookie(name):
            return {"name": name, "domain": "shop.example", "expires": -1}
        a = {**base, "requests": [req("static.example", "image", "logo.png"), req("pixel.example", "fetch", "event?cid=abc")],
             "cookies": [cookie("_ga")]}
        c = {**base, "requests": [{**req("json.example", "fetch", "event"), "phase": "po", "post_body": '{"user_id":"identyfikator"}'}],
             "cookies": [cookie("_ga"), cookie("_fbp")]}
        report = build_report(url, "shop", "2026-01-01", {"A": a, "C": c}, [], [])
        self.assertEqual({row[0] for row in report["recipients"]["rows"]}, {"pixel.example", "json.example"})
        self.assertEqual(report["recipients"]["omitted"], 1)
        self.assertEqual([row[0] for row in report["cookies"]["table"]["rows"]], ["_ga"])
        self.assertEqual(report["cookies"]["accepted"]["rows"], [["Google Analytics 4", 1, 0], ["Meta", 1, 1]])
