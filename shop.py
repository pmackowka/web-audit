"""Rozpoznawanie stron sklepu na podstawie zawartości i linków."""

import re
from urllib.parse import parse_qsl, urldefrag, urlsplit

from playwright.sync_api import Error as PWError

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
  // Jawna deklaracja typu w warstwie danych, niezależna od wystąpienia zdarzenia.
  const declared = new Set();
  for (const push of Array.isArray(window.dataLayer) ? window.dataLayer : []) {
    if (!push || typeof push !== 'object') continue;
    for (const [key, value] of Object.entries(push)) {
      if (!/^(page_?type|content_?group)$/i.test(key) || typeof value !== 'string') continue;
      if (/^(product|productpage|product_page)$/i.test(value)) declared.add('product');
      if (/^(list|listingpage|listing_page|categorypage|category_page)$/i.test(value)) declared.add('list');
    }
  }
  if (declared.size === 1) return [...declared][0];
  if (products.length === 1 && !lists.length) return 'product';
  const productList = lists.some(node => Array.isArray(node.itemListElement) && node.itemListElement.some(item => types(item?.item?.['@type'] || item?.['@type']).includes('Product')));
  if (productList || products.length > 1 || productCards.length > 1) return 'list';
  if (productCards.length === 1 && Array.from(document.querySelectorAll('button')).some(button => /^(dodaj do koszyka|add to cart)$/i.test(button.innerText.trim()))) return 'product';
  return 'unknown';
}"""

LINKS_JS = """() => Array.from(document.querySelectorAll('a[href]:not([download]):not([role=button])')).map(a => ({
  url: a.href,
  product: !!a.closest('[itemtype$="/Product"], [data-product-id]') || /(?:zł|pln|eur|usd)\\b/i.test(a.innerText || a.parentElement?.innerText || ''),
  navigation: !!a.closest('nav,[role=navigation]'),
  text: (a.innerText || a.getAttribute('aria-label') || '').trim().slice(0, 100)
}))"""

# Adresy działań, konta i jednorazowe linki są poza zakresem automatycznej nawigacji.
UNSAFE_SHOP_LINK = re.compile(r"withdraw|wycofa|revoke|delete|remove|unsubscribe|wypisz|logout|wyloguj|token|confirm|potwierd|login|logowanie|register|rejestr|checkout|koszyk|cart|basket|konto|account|sponsored=true|add.to.cart|buy.now|kup.teraz|payment|platnosc|zamowienie|order", re.I)
PRODUCT_HINT = re.compile(r"(?:/p/|/produkt(?:y)?/|/product(?:s)?/|/dp/|/item/)", re.I)
LIST_HINT = re.compile(r"(?:kategor|category|catalog|kolekcj|collection|listing)", re.I)


def same_origin(url: str, origin: str) -> bool:
    try:
        a, b = urlsplit(url), urlsplit(origin)
    except ValueError:
        return False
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
        parts = urlsplit(url)
        path = parts.path
        if re.search(r"\.(?:pdf|zip|jpg|jpeg|png|svg|mp4|docx?|xlsx?)$", path, re.I) or any(k.lower() in {"action", "session", "token", "add-to-cart", "add_to_cart"} for k, _ in parse_qsl(parts.query)):
            continue
        if link.get("product") or PRODUCT_HINT.search(path):
            groups["product"].append(url)
        elif link.get("navigation") or LIST_HINT.search(path):
            groups["list"].append(url)
        else:
            groups["other"].append(url)
    return [url for i in range(2) for kind in ("list", "product", "other") for url in groups[kind][i:i + 1]]

# Etykiety są dokładne. Nie rozszerzamy słownika na „dalej”, „kup” ani „potwierdź”.
ACTION_LABELS = {
    "add_to_cart": ("Dodaj do koszyka", "Do koszyka", "Add to cart", "Add to basket"),
    "view_cart": ("Przejdź do koszyka", "Zobacz koszyk", "View cart", "Go to cart", "View basket", "Koszyk"),
    "begin_checkout": ("Przejdź do kasy", "Do kasy", "Przejdź do dostawy", "Wybierz sposób dostawy", "Przejdź do danych zamówienia", "Checkout", "Proceed to checkout"),
}
MAIN_CTA = ("Dodaj do koszyka", "Add to cart", "Add to basket")
UNSAFE_ACTION_URL = re.compile(r"(?:buy.now|place.order|confirm.order|complete.order|pay.now|purchase.now|submit.order|kup.teraz|zamawiam|zloz.zamowienie|zaplac|(?:^|/)(?:purchase|pay|payment|finalize|confirm)(?:/|$))", re.I)
UNSAFE_ACTION = re.compile(r"kup teraz|kupuj[eę]|zamawiam|zł[oó]ż zam[oó]wienie|zapłać|potwierdz|buy now|place order|pay now|one.click|zaloguj|log in|sign in|rejestr|register", re.I)


def _safe_target(locator, origin: str) -> bool:
    if not locator.is_visible() or not locator.is_enabled():
        return False
    attrs = locator.evaluate("""el => ({text: el.innerText || '', label: el.getAttribute('aria-label') || '', title: el.title || '', href: el.href || '', target: el.target || '', action: (el.hasAttribute('formaction') ? el.formAction : el.form?.action) || '', invalid: !!el.form?.querySelector(':invalid')})""")
    if UNSAFE_ACTION.search(" ".join((attrs["text"], attrs["label"], attrs["title"]))) or attrs["invalid"]:
        return False
    if attrs["target"] not in ("", "_self"):
        return False
    return all(not url or (same_origin(url, origin) and not UNSAFE_ACTION_URL.search(urlsplit(url).path)) for url in (attrs["href"], attrs["action"]))


def find_action(page, step: str, origin: str):
    """Etykiety od najbardziej jednoznacznej; dwa różne cele o tej samej etykiecie przerywają."""
    for label in ACTION_LABELS[step]:
        exact = re.compile(r"^" + re.escape(label) + r"$", re.I)
        found = [loc for role in ("button", "link") for loc in page.get_by_role(role, name=exact).all()
                 if _safe_target(loc, origin)]
        if not found:
            continue
        hrefs = {loc.get_attribute("href") for loc in found}
        # Karta produktu powtarza główne CTA (np. w przyklejonym nagłówku); pierwsze w DOM to główne.
        if len(found) == 1 or label in MAIN_CTA or (len(hrefs) == 1 and None not in hrefs):
            return found[0]
        return None
    return None


# Bramka logowania przed kasą: tylko wejście jako gość, bez wpisywania i zakładania konta.
GUEST_LABELS = re.compile(r"^(?:kup bez rejestracji|kontynuuj bez rejestracji|zakupy bez rejestracji|continue as guest|checkout as guest|guest checkout)$", re.I)


def find_guest_checkout(page, origin: str):
    gate = page.get_by_role("button", name=GUEST_LABELS).or_(page.get_by_role("link", name=GUEST_LABELS))
    try:
        gate.first.wait_for(timeout=8000)  # ekran logowania bywa dorysowywany po załadowaniu
    except PWError:
        return None
    found = [loc for role in ("link", "button") for loc in page.get_by_role(role, name=GUEST_LABELS).all()
             if loc.is_visible() and loc.is_enabled() and not loc.evaluate("el => !!el.form?.querySelector(':invalid')")
             and same_origin(loc.evaluate("el => el.href || el.formAction || location.href"), origin)]
    return found[0] if found else None  # każda z tych etykiet to wejście jako gość; link ma jawny adres


def find_product_link(page, product: str, origin: str):
    """Dopuszczony produkt to dokładny URL zweryfikowany w A i etykieta jego linku."""
    links = page.locator("a[href]")
    indices = links.evaluate_all("""(nodes, target) => nodes.flatMap((link, index) => {
      const url = new URL(link.href, location.href); url.hash = '';
      return url.href === target ? [index] : [];
    })""", urldefrag(product).url)
    for index in indices:
        link = links.nth(index)
        if not link.is_visible():
            continue
        label = link.evaluate("el => (el.getAttribute('aria-label') || el.innerText || el.querySelector('img')?.alt || el.title || '').trim()")
        if label and not UNSAFE_ACTION.search(label) and _safe_target(link, origin):
            try:
                link.click(trial=True, timeout=2000)  # bez klikania: odrzuca linki przykryte inną warstwą
            except PWError:
                continue
            return link
    return None


def page_stage(page) -> str:
    """Potwierdzenie etapu z treści lub adresu; logowanie i pusty koszyk przerywają ścieżkę."""
    path = urlsplit(page.url).path.lower()
    headings = " ".join(page.get_by_role("heading").all_text_contents()).lower()
    text = page.locator("body").inner_text().lower()
    if re.search(r"(?:^|/)(?:login|logowanie|signin|sign-in|register)(?:/|\.|$)", path) or re.search(r"^(?:zaloguj się|logowanie|sign in|login)\b", headings):
        return "login"
    if re.search(r"(?:koszyk (?:jest )?pusty|pusty koszyk|cart is empty|empty cart)", text):
        return "empty_cart"
    if re.search(r"(?:^|/)(?:checkout|dostawa|shipping|delivery|delivery-and-payment|zamowienie)(?:/|\.|$)", path) or re.search(r"\b(?:dane zamówienia|adres dostawy|checkout|shipping address)\b", headings):
        return "checkout"
    if re.search(r"(?:^|/)(?:cart|koszyk|basket)(?:/|\.|$)", path) or re.search(r"\b(?:koszyk|shopping cart|your basket)\b", headings):
        return "cart"
    return "unknown"
