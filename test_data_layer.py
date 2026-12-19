"""Macierz i agregacja parametrów z danych lokalnych, również starszego raw/."""

import unittest

from data_layer import build_data_layer


def hit(event, url, **params):
    return {"phase": "po", "params": {"en": event, "dl": url, "tid": "G-LOCAL", **params}}


class DataLayerReport(unittest.TestCase):
    def test_matrix_uses_page_types_and_marks_duplicates_and_unchecked(self):
        listing = "https://shop.example/list"
        product = "https://shop.example/product"
        pages = [
            {"url": listing, "datalayer": [{"PageType": "Listingpage"}, {"event": "view_item_list"}, {"event": "custom_event"}]},
            {"url": product, "datalayer": [{"PageType": "ProductPage"}, {"event": "view_item"}]},
        ]
        ga = [hit("view_item", product, pr1="idX~nmProduct~pr10", **{"epn.timestamp": str(i)}) for i in range(2)]
        model = build_data_layer({"A": {}, "C": {"datalayer": pages, "ga4": ga}})
        rows = {(row[0], row[1]): row[2:] for row in model["matrix"]}
        self.assertEqual(rows["lista", "view_item_list"], ["dataLayer, brak przypisanego żądania", 1, 0, 0, 0])
        self.assertEqual(rows["produkt", "view_item"], ["wysłane do GA4", 1, 2, 0, 1])
        self.assertEqual(rows["produkt", "page_view"][0], "brak")
        self.assertEqual(rows["produkt", "add_to_cart"][0], "niesprawdzone")
        self.assertEqual(rows["checkout", "purchase"][0], "niesprawdzone")
        self.assertEqual(model["custom"], [["custom_event", 1, 0]])

    def test_page_view_sent_before_consent_counts(self):
        url = "https://shop.example/"
        ping = {**hit("page_view", url), "phase": "przed"}
        model = build_data_layer({"A": {}, "C": {"datalayer": [{"url": url, "datalayer": []}], "ga4": [ping]}})
        self.assertEqual(model["matrix"][0][:3], ["główna", "page_view", "wysłane do GA4"])

    def test_aggregate_parameters_across_products_and_pages(self):
        url1, url2 = "https://shop.example/p1", "https://shop.example/p2"
        product = {"event": "view_item", "ecommerce": {"currency": "PLN", "value": 30, "items": [
            {"item_id": "A", "price": 10, "item_list_name": "List"}, {"item_id": "B", "price": 20, "item_list_name": "List"}]}}
        pages = [{"url": url, "datalayer": [product]} for url in (url1, url2)]
        ga = [hit("view_item", url1, cu="PLN", pr1="idA~pr10~lnList", pr2="idB~pr20~lnList", **{"epn.value": "30"}),
              hit("view_item", url2, pr1="idA~pr15~lnList", pr2="idB~pr20~lnList", **{"epn.value": "30"})]
        model = build_data_layer({"A": {}, "C": {"datalayer": pages, "ga4": ga}})
        rows = {(row[0], row[1]): row[2:] for row in model["parameters"]}
        self.assertEqual(len(rows), len(model["parameters"]))
        self.assertEqual(rows["view_item", "items[].price"][1:4], ["4/4 poprawnych", "4/4 poprawnych", "1/4 różnych"])
        self.assertEqual(rows["view_item", "currency"][2:], ["1/2 poprawnych; 1 brak", "1/2 różnych", "wysoka"])
        self.assertIn("niespójna suma", rows["view_item", "value"][2])
        self.assertEqual(rows["view_item", "item_list_name"][3], "0/4 różnych")
