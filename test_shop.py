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

from audit import ga4_hits, run_pass
from data_layer import build_data_layer
from shop import find_action, find_product_link


@contextmanager
def local_site(pages):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, html in pages.items():
            (root / name).write_text('<meta charset="utf-8">' + html, encoding="utf-8")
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
            "index.html": '<nav><a href="/category.html">Kategoria</a></nav><a href="/wrong.html">Inny produkt 20 PLN</a><a href="/product.html">Produkt 10 PLN</a><a href="/checkout.html">Zamówienie</a>',
            "category.html": '<script type="application/ld+json">{"@type":"ItemList","itemListElement":[{"item":{"@type":"Product"}}]}</script><a href="/product.html">Produkt</a>',
            "product.html": '<script type="application/ld+json">{"@type":"Product","name":"Produkt"}</script>',
            "wrong.html": '<script type="application/ld+json">{"@type":"Product","name":"Inny produkt"}</script>',
        }
        with local_site(pages) as origin, tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            browser = pw.chromium.launch()
            with patch("audit.wait_idle"), patch("audit.scroll_and_settle"):
                found = run_pass(browser, origin + "/index.html", "A", Path(tmp), [], [])
                self.assertEqual(found["selection"], {"list": origin + "/category.html", "product": origin + "/product.html"})
                self.assertEqual([p["page_type"] for p in found["datalayer"]], ["home", "list", "product"])
                self.assertTrue(all("request_start" in p and "request_end" in p for p in found["datalayer"]))
                self.assertFalse(any("checkout.html" in r["url"] or "wrong.html" in r["url"] for r in found["requests"]))
                explicit = run_pass(browser, origin + "/index.html", "A", Path(tmp), [], [origin + "/product.html"])
                self.assertEqual(explicit["selection"], {"list": None, "product": origin + "/product.html"})
            browser.close()

    def test_home_is_not_a_listing_and_sticky_cta_is_not_ambiguous(self):
        pages = {
            "index.html": '<div data-product-id="1"><a href="/product.html">A 1 PLN</a></div><div data-product-id="2">B</div><nav><a href="/category.html">Kategoria</a></nav>',
            "category.html": '<div data-product-id="1"><a href="/other.html">C 2 PLN</a></div><div data-product-id="2">D</div>',
            "product.html": '<script type="application/ld+json">{"@type":"Product"}</script>',
            "other.html": '<script type="application/ld+json">{"@type":"Product"}</script><button id="main">Dodaj do koszyka</button><button>Dodaj do koszyka</button><button>Do koszyka</button><button>Do koszyka</button>',
        }
        with local_site(pages) as origin, tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            browser = pw.chromium.launch()
            with patch("audit.wait_idle"), patch("audit.scroll_and_settle"):
                found = run_pass(browser, origin + "/", "A", Path(tmp), [], [])
            self.assertEqual(found["selection"], {"list": origin + "/category.html", "product": origin + "/other.html"})
            page = browser.new_page()
            page.goto(origin + "/other.html")
            self.assertEqual(find_action(page, "add_to_cart", origin).get_attribute("id"), "main")
            page.set_content('<div style="position:relative"><a href="https://x.example/p">Obrazek</a><a href="https://x.example/p" title="Produkt" style="position:absolute;inset:0"></a></div>')
            self.assertEqual(find_product_link(page, "https://x.example/p", "https://x.example/").get_attribute("title"), "Produkt")
            page.set_content("<button>Do koszyka</button><button>Do koszyka</button>")
            self.assertIsNone(find_action(page, "add_to_cart", origin))
            browser.close()

    def test_shopping_stops_at_checkout_and_skips_non_shop(self):
        banner = '<div style="position:fixed;bottom:0">Pliki cookie <button onclick="this.parentElement.remove()">Akceptuję wszystkie</button></div>'
        pages = {
            "index.html": banner + '<nav><a href="/category.html">Kategoria</a></nav><a href="/product.html">Produkt 10 PLN</a>',
            "category.html": '<script type="application/ld+json">{"@type":"ItemList","itemListElement":[{"item":{"@type":"Product"}}]}</script><a href="/product.html" onclick="window.dataLayer.push({event:\'select_item\'})">Produkt</a><script>window.dataLayer=[{event:"view_item_list"}]</script>',
            "product.html": '<script type="application/ld+json">{"@type":"Product","name":"Produkt"}</script><script>window.dataLayer=[{event:"view_item"}];fetch("/g/collect?en=view_item&tid=G-LOCAL&dl="+encodeURIComponent(location.href))</script><a href="/cart.html" onclick="window.dataLayer.push({event:\'add_to_cart\'})">Dodaj do koszyka</a><button onclick="location.href=\'/danger.html\'">Kup teraz</button>',
            "cart.html": '<h1>Koszyk</h1><p>Produkt</p><a href="/login.html">Przejdź do kasy</a><script>window.dataLayer=[{event:"view_cart"}]</script>',
            "login.html": '<h1>Zaloguj się</h1><form action="/danger.html"><input name="email" required><button>Zaloguj</button></form><button type="button" onclick="location.href=\'/checkout.html\'">Kup bez rejestracji</button><a href="/checkout.html">Kup bez rejestracji</a>',
            "checkout.html": '<h1>Adres dostawy</h1><form action="/danger.html"><input name="email"><button>Zamawiam i płacę</button></form><button onclick="location.href=\'/danger.html\'">Kup teraz</button><script>window.dataLayer=[{event:"begin_checkout"}]</script>',
            "variant-list.html": '<script type="application/ld+json">{"@type":"ItemList","itemListElement":[{"item":{"@type":"Product"}}]}</script><a href="/variant.html">Wariant</a>',
            "variant.html": '<script type="application/ld+json">{"@type":"Product","name":"Wariant"}</script><button disabled>Dodaj do koszyka</button><button onclick="location.href=\'/danger.html\'">Kup teraz</button>',
            "about.html": banner + '<h1>O nas</h1><button onclick="location.href=\'/danger.html\'">Kup teraz</button>',
            "danger.html": '<h1>Nie powinno zostać otwarte</h1>',
        }
        with local_site(pages) as origin, tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            browser = pw.chromium.launch()
            selection = {"list": origin + "/category.html", "product": origin + "/product.html"}
            with patch("audit.wait_idle"), patch("audit.scroll_and_settle"):
                res = run_pass(browser, origin + "/index.html", "C", Path(tmp), [], list(selection.values()), selection)
                self.assertEqual(res["journey"]["status"], "ukończona do checkoutu", res["journey"])
                self.assertEqual([step["event"] for step in res["journey"]["steps"]], ["view_item_list", "select_item", "view_item", "add_to_cart", "view_cart", "begin_checkout"])
                self.assertFalse(any("danger.html" in req["url"] for req in res["requests"]))
                self.assertEqual(res["datalayer"][-1]["step"], "begin_checkout")
                select = next(entry for entry in res["datalayer"] if entry.get("step") == "select_item")
                self.assertEqual({event.get("event") for event in select["datalayer"] if isinstance(event, dict)}, {"select_item", "view_item"})
                res["ga4"] = ga4_hits(res["requests"])
                matrix = build_data_layer({"A": {"selection": selection}, "C": res})["matrix"]
                self.assertTrue(any(row[:3] == ["produkt", "view_item", "wysłane do GA4"] for row in matrix))
                self.assertTrue(any(row[:3] == ["lista", "select_item", "dataLayer, brak przypisanego żądania"] for row in matrix))
                variant = {"list": origin + "/variant-list.html", "product": origin + "/variant.html"}
                blocked = run_pass(browser, origin + "/index.html", "C", Path(tmp), [], list(variant.values()), variant)
                self.assertEqual(blocked["journey"]["status"], "zatrzymana")
                self.assertFalse(any("danger.html" in req["url"] or "checkout.html" in req["url"] for req in blocked["requests"]))
                blocked["ga4"] = ga4_hits(blocked["requests"])
                matrix = build_data_layer({"A": {"selection": variant}, "C": blocked})["matrix"]
                self.assertTrue(any(row[:3] == ["produkt", "add_to_cart", "niesprawdzone"] for row in matrix))
                non_shop = run_pass(browser, origin + "/about.html", "C", Path(tmp), [], [])
                self.assertEqual(non_shop["journey"]["status"], "nie dotyczy")
                self.assertFalse(any("danger.html" in req["url"] for req in non_shop["requests"]))
            browser.close()
