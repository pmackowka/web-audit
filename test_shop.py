"""Lokalny sklep testowy, bez żądań do zewnętrznych witryn."""

import functools
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from audit import run_pass


@contextmanager
def local_site(pages):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, html in pages.items():
            (root / name).write_text(html, encoding="utf-8")
        class Handler(SimpleHTTPRequestHandler):
            def log_message(self, *_):
                pass
        handler = functools.partial(Handler, directory=tmp)
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}"
            finally:
                server.shutdown()
                thread.join()


class ShopSelection(unittest.TestCase):
    def test_selects_product_and_list_from_real_links(self):
        pages = {
            "index.html": '<nav><a href="/category.html">Kategoria</a></nav><a href="/product.html">Produkt 10 PLN</a><a href="/checkout.html">Zamówienie</a>',
            "category.html": '<script type="application/ld+json">{"@type":"ItemList","itemListElement":[{"item":{"@type":"Product"}}]}</script><a href="/product.html">Produkt</a>',
            "product.html": '<script type="application/ld+json">{"@type":"Product","name":"Produkt"}</script>',
        }
        with local_site(pages) as origin, tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            browser = pw.chromium.launch()
            with patch("audit.wait_idle"), patch("audit.scroll_and_settle"):
                found = run_pass(browser, origin + "/index.html", "A", Path(tmp), [], [])
                self.assertEqual(found["selection"], {"list": origin + "/category.html", "product": origin + "/product.html"})
                self.assertEqual([p["page_type"] for p in found["datalayer"]], ["home", "list", "product"])
                self.assertTrue(all("request_start" in p and "request_end" in p for p in found["datalayer"]))
                self.assertFalse(any("checkout.html" in r["url"] for r in found["requests"]))
                explicit = run_pass(browser, origin + "/index.html", "A", Path(tmp), [], [origin + "/product.html"])
                self.assertEqual(explicit["selection"], {"list": None, "product": origin + "/product.html"})
            browser.close()
