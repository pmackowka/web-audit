"""Rozpoznawanie stron sklepu na podstawie zawartości i linków."""

import re
from urllib.parse import urldefrag, urlsplit

PAGE_KIND_JS = """() => {
  const types = value => (Array.isArray(value) ? value : [value]).map(v => typeof v === 'string' ? v.split('/').pop() : v);
  const roots = [];
  for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
    try {
      const data = JSON.parse(script.textContent);
      roots.push(...(Array.isArray(data) ? data : [data]));
    } catch (_) {}
  }
  const entities = roots.flatMap(node => [node, ...(Array.isArray(node?.['@graph']) ? node['@graph'] : [])]).filter(Boolean);
  const products = entities.filter(node => types(node['@type']).includes('Product'));
  const lists = entities.filter(node => types(node['@type']).includes('ItemList'));
  if (entities.some(node => types(node.mainEntity?.['@type']).includes('Product'))) return 'product';
  const productCards = document.querySelectorAll('[itemtype$="/Product"], [data-product-id]');
  if (products.length === 1 && !lists.length) return 'product';
  const productList = lists.some(node => Array.isArray(node.itemListElement) && node.itemListElement.some(item => types(item?.item?.['@type'] || item?.['@type']).includes('Product')));
  if (productList || products.length > 1 || productCards.length > 1) return 'list';
  if (productCards.length === 1 && Array.from(document.querySelectorAll('button')).some(button => /^(dodaj do koszyka|add to cart)$/i.test(button.innerText.trim()))) return 'product';
  return 'unknown';
}"""

LINKS_JS = """() => Array.from(document.querySelectorAll('a[href]')).map(a => ({
  url: a.href,
  product: !!a.closest('[itemtype$="/Product"], [data-product-id]') || /\\b(?:zł|pln|eur|usd)\\b/i.test(a.innerText),
  navigation: !!a.closest('nav,[role=navigation]'),
  text: (a.innerText || a.getAttribute('aria-label') || '').trim().slice(0, 100)
}))"""

# Adresy działań, konta i jednorazowe linki są poza zakresem automatycznej nawigacji.
UNSAFE_SHOP_LINK = re.compile(r"withdraw|wycofa|revoke|delete|remove|unsubscribe|wypisz|logout|wyloguj|token|confirm|potwierd|login|logowanie|register|rejestr|checkout|koszyk|cart|basket|add.to.cart|buy.now|kup.teraz|payment|platnosc|zamowienie|order", re.I)
PRODUCT_HINT = re.compile(r"(?:/p/|/produkt(?:y)?/|/product(?:s)?/|/dp/|/item/)", re.I)
LIST_HINT = re.compile(r"(?:kategor|category|catalog|kolekcj|collection|listing)", re.I)


def same_origin(url: str, origin: str) -> bool:
    a, b = urlsplit(url), urlsplit(origin)
    return a.scheme in ("http", "https") and (a.scheme, a.netloc) == (b.scheme, b.netloc)


def link_candidates(links: list[dict], origin: str, secrets: list[str]) -> list[str]:
    """Ograniczona kolejka kandydatów z odkrytych linków; wzorce tylko ustalają kolejność."""
    groups = {"list": [], "product": [], "other": []}
    seen = {urldefrag(origin).url}
    for link in links:
        url = urldefrag(link["url"]).url
        if url in seen or not same_origin(url, origin) or UNSAFE_SHOP_LINK.search(url):
            continue
        if any(secret and secret.lower() in url.lower() for secret in secrets):
            continue
        seen.add(url)
        path = urlsplit(url).path
        if link.get("product") or PRODUCT_HINT.search(path):
            groups["product"].append(url)
        elif link.get("navigation") or LIST_HINT.search(path):
            groups["list"].append(url)
        else:
            groups["other"].append(url)
    return [url for i in range(2) for kind in ("list", "product", "other") for url in groups[kind][i:i + 1]]
