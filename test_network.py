"""Test CSV z HAR: kolumny, cid, zdarzenia z batcha GA4, rozmiar z Content-Length i maskowanie kluczy."""

import csv
import json
import tempfile
import unittest
from pathlib import Path

from audit import make_masker
from network import COLUMNS, har_rows, write_network

GA4 = "https://region1.google-analytics.com/g/collect?v=2&cid=123.456&en=page_view"
REPLAY = "https://browser-intake-datadoghq.eu/api/v2/replay?dd-api-key=pub1234567890abcdef&ddsource=browser"


def entry(url, started, method="GET", body=None, headers=None, size=0, status=200):
    request = {"method": method, "url": url, "bodySize": size, "headers": headers or []}
    if body:
        request["postData"] = {"text": body}
    return {"startedDateTime": started, "request": request, "response": {"status": status}, "_resourceType": "fetch"}


class NetworkCsv(unittest.TestCase):
    def test_columns_masking_and_sizes(self):
        har = {"log": {"entries": [
            entry(GA4, "2026-12-21T10:00:00.000Z", "POST", "v=2&en=scroll\r\nv=2&en=click", size=40, status=204),
            entry(REPLAY, "2026-12-21T10:00:00.500Z", "POST", headers=[{"name": "Content-Length", "value": "2048"}]),
        ]}}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "raw" / "A").mkdir(parents=True)
            (out / "raw" / "A" / "network.har").write_text(json.dumps(har))
            requests = [{"t": 0.1, "url": GA4, "phase": "przed"}]
            rows = har_rows(out / "raw" / "A" / "network.har", "A", requests)
            write_network(out, {"A": rows}, make_masker([]))

            full = list(csv.DictReader((out / "raw" / "A" / "network.csv").read_text(encoding="utf-8").splitlines()))
            masked = list(csv.DictReader((out / "network.csv").read_text(encoding="utf-8").splitlines()))

        self.assertEqual(list(full[0]), COLUMNS)
        self.assertEqual((full[0]["lp"], full[0]["sekundy"], full[0]["kod"], full[0]["bajtow"]), ("1", "0.0", "204", "40"))
        self.assertEqual((full[0]["cid"], full[0]["zdarzenie"], full[0]["faza"]), ("123.456", "page_view; scroll; click", "przed"))
        self.assertEqual((full[1]["sekundy"], full[1]["bajtow"], full[1]["faza"]), ("0.5", "2048", ""))
        self.assertIn("pub1234567890abcdef", full[1]["url"])  # pełny CSV w raw/ bez maskowania
        self.assertIn("dd-api-key=pub1…", masked[1]["url"])
        self.assertNotIn("pub1234567890abcdef", json.dumps(masked))


if __name__ == "__main__":
    unittest.main()
