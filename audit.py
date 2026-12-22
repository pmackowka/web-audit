"""Audyt wdrożenia analityki i prywatności na stronie WWW.

Uruchomienie:
    uv run audit.py <url> --slug <firma> [--mask "Jan Kowalski" --mask jan@example.com]

Trzy przebiegi tej samej strony, każdy w świeżym kontekście przeglądarki:
    A – bez interakcji z banerem zgód,
    B – po kliknięciu „odrzuć / tylko niezbędne”,
    C – po kliknięciu „akceptuj wszystkie”; w sklepie jedna ścieżka do pierwszego checkoutu.
B i C są pomijane, gdy w przebiegu A nie znaleziono odpowiedniego przycisku.

Wynik: reports/RRRR-MM-DD-<firma>/ z report.json, report.html, screenshots/ (plansze dowodowe) i raw/.
Audytor uzupełnia findings.json wg CLAUDE.md.
"""

import argparse
import base64
import datetime as dt
import json
import re
import shutil
import time
import zlib
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urldefrag, urlsplit

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from network import har_rows, summary, write_network

from evidence import render_evidence
from data_layer import ECOM_EVENTS, VALUE_EVENTS, UA_KEYS, NUMERIC, build_data_layer, is_num
from report import render_report
from shop import LINKS_JS, PAGE_KIND_JS, PRODUCT_HINT, UNSAFE_ACTION_URL, find_action, find_guest_checkout, find_product_link, link_candidates, page_stage, same_origin

ROOT = Path(__file__).parent
REPORTS = ROOT / "reports"
VIEWPORT = {"width": 1440, "height": 900}

# Znane CMP: (nazwa, selektor „odrzuć”, selektor „akceptuj”).
KNOWN_CMPS = [
    ("OneTrust", "#onetrust-reject-all-handler", "#onetrust-accept-btn-handler"),
    ("Cookiebot", "#CybotCookiebotDialogBodyButtonDecline", "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll"),
    ("CookieYes", ".cky-btn-reject", ".cky-btn-accept"),
    ("Didomi", "#didomi-notice-disagree-button", "#didomi-notice-agree-button"),
    # Baner z panelem ustawień: odmowa wymaga otwarcia ustawień i zapisania wyłączonych zgód.
    ("Panel ustawień zgód", ("[data-ta=cookie-btn-more]", "button:has-text('Zapisz ustawienia')"), None),
]

# Rozpoznawanie przycisków po tekście, gdy CMP nie jest znane.
REJECT_RE = re.compile(r"odrzu|tylko (niezb|wymagan|konieczn)|niezbędne|odmawiam|nie zgadzam|reject|decline|deny|necessary only|only necessary", re.I)
ACCEPT_RE = re.compile(r"akceptuj|zaakceptuj|zgadzam się|zgoda na wszystk|zezwól|przyjmuj|accept|allow all|agree|ok, rozumiem", re.I)
# Nigdy nie klikamy przycisków, które mogą rozpocząć proces, wysłać formularz albo zużyć link.
FORBIDDEN_RE = re.compile(r"rozpocz|start|zacznij|wyślij|wysyłam|submit|zaloguj|login|log in|sign|zarejestr|kup|zamów|zapłać|dalej|next|test|regulamin|warunk|terms|kontynuuj|continue", re.I)
# Kontener przycisku musi wyglądać na baner cookies (samo „RODO”/„zgoda” nie wystarcza — to bywa formularz).
BANNER_TEXT_RE = r"cookie|ciasteczk|consent"

# Rozpoznawanie narzędzi po URL żądania: (wzorzec, narzędzie, firma, kategoria). Kolejność ma znaczenie.
TOOLS = [
    (r"googletagmanager\.com/gtm\.js", "Google Tag Manager", "Google", "tag-manager"),
    (r"googletagmanager\.com/gtag/js", "Google tag (gtag.js)", "Google", "tag-manager"),
    (r"/g/collect", "Google Analytics 4", "Google", "analytics"),
    (r"google-analytics\.com|analytics\.google\.com", "Google Analytics", "Google", "analytics"),
    (r"recaptcha", "reCAPTCHA", "Google", "security"),
    (r"googleadservices\.com|googleads\.g\.doubleclick\.net|/pagead/|google\.[a-z.]+/ccm/", "Google Ads", "Google", "ads"),
    (r"doubleclick\.net", "Google DoubleClick / Floodlight", "Google", "ads"),
    (r"connect\.facebook\.net|facebook\.com/tr", "Meta Pixel", "Meta", "ads"),
    (r"analytics\.tiktok\.com", "TikTok Pixel", "TikTok", "ads"),
    (r"snap\.licdn\.com|px\.ads\.linkedin\.com|linkedin\.com/(px|collect)", "LinkedIn Insight Tag", "LinkedIn", "ads"),
    (r"hotjar\.(com|io)", "Hotjar", "Hotjar / Contentsquare", "analytics"),
    (r"clarity\.ms", "Microsoft Clarity", "Microsoft", "analytics"),
    (r"bat\.bing\.com", "Microsoft Advertising UET", "Microsoft", "ads"),
    (r"browser-intake-datadoghq[^/]*/api/v2/replay", "Datadog Session Replay", "Datadog", "analytics"),
    (r"browser-intake-datadoghq|datadoghq-browser-agent\.com", "Datadog RUM / Logs", "Datadog", "monitoring"),
    (r"sentry\.io|sentry-cdn\.com", "Sentry", "Sentry", "monitoring"),
    (r"cookielaw\.org|onetrust\.com", "OneTrust", "OneTrust", "cmp"),
    (r"cookiebot\.com", "Cookiebot", "Usercentrics", "cmp"),
    (r"cookieyes\.com", "CookieYes", "CookieYes", "cmp"),
    (r"privacy-center\.org|didomi\.io", "Didomi", "Didomi", "cmp"),
    (r"usercentrics\.eu", "Usercentrics", "Usercentrics", "cmp"),
    (r"criteo\.(com|net)", "Criteo", "Criteo", "ads"),
    (r"hubspot|hs-scripts\.com|hs-analytics\.net|hsforms", "HubSpot", "HubSpot", "marketing"),
    (r"intercom", "Intercom", "Intercom", "marketing"),
    (r"amplitude\.com", "Amplitude", "Amplitude", "analytics"),
    (r"mixpanel\.com", "Mixpanel", "Mixpanel", "analytics"),
    (r"segment\.(com|io)", "Segment", "Twilio", "analytics"),
    (r"youtube\.com|ytimg\.com", "YouTube", "Google", "embed"),
    (r"fonts\.(googleapis|gstatic)\.com", "Google Fonts", "Google", "cdn"),
    (r"gstatic\.com|googleapis\.com", "Google (CDN/API)", "Google", "cdn"),
    (r"cloudflare|cdnjs|jsdelivr|unpkg", "CDN", "—", "cdn"),
]
TRACKING = {"analytics", "ads", "marketing", "monitoring", "tag-manager"}

# Ciasteczka → narzędzie (heurystyka po nazwie).
COOKIE_TOOLS = [
    (r"^_ga($|_)", "Google Analytics 4"), (r"^_gid$|^_gat", "Google Analytics"),
    (r"^_gcl_", "Google Ads (Conversion Linker)"), (r"^(IDE|test_cookie|DSID)$", "Google DoubleClick"),
    (r"^(NID|AEC|SOCS|CONSENT)$", "Google"), (r"^_fb[pc]$|^fr$", "Meta"), (r"^_tt|^ttwid", "TikTok"),
    (r"^(li_|bcookie|lidc|bscookie|UserMatchHistory|AnalyticsSyncHistory)", "LinkedIn"), (r"^_hj", "Hotjar"),
    (r"^_cl(ck|sk)$|^(CLID|ANONCHK|MUID)$", "Microsoft Clarity / Bing"), (r"^_uet", "Microsoft Advertising"),
    (r"^_dd_s$", "Datadog RUM"), (r"^Optanon", "OneTrust"), (r"^CookieConsent$", "Cookiebot"),
    (r"^cookieyes", "CookieYes"), (r"^didomi", "Didomi"), (r"^euconsent", "IAB TCF"),
    (r"^__cf|^cf_", "Cloudflare"), (r"^_hs|^hubspot", "HubSpot"),
]

# E-mail: TLD z liter, bez plików typu logo@2x.webp i wersji pakietów typu rum@5.23.3.
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.(?!(?:png|jpe?g|webp|gif|svg|avif|js|css)\b)[A-Za-z]{2,}\b")
JWT_RE = re.compile(r"eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+")  # tokeny dostępowe (JWT)
# Telefon: z separatorami albo z prefiksem +48/0048 bez separatorów (gołe 9 cyfr to częściej ID niż telefon).
PHONE_RE = re.compile(r"(?<![\d.])(?:(?:\+?48[\s-]?)?\d{3}[\s-]\d{3}[\s-]\d{3}|(?:\+|00)48\d{9})(?![\d.])")
GA4_STANDARD = ["tid", "cid", "sid", "sct", "seg", "dl", "dr", "dt", "en", "gcs", "gcd", "npa", "dma", "_ss", "_fv", "_nsi"]

# Serializacja dataLayer: obiekty Arguments z gtag() → tablice, bez cykli i elementów DOM.
DATALAYER_JS = """() => {
  const seen = new WeakSet();
  const rep = (k, v) => {
    if (typeof v === 'function') return '[Function]';
    if (v && typeof v === 'object') {
      if (v === window) return '[Window]';
      if (typeof Element !== 'undefined' && v instanceof Element) return '[Element]';
      if (Object.prototype.toString.call(v) === '[object Arguments]') v = Array.from(v);
      if (seen.has(v)) return '[Circular]';
      seen.add(v);
    }
    return v;
  };
  try { return JSON.parse(JSON.stringify(window.dataLayer ?? null, rep)); }
  catch (e) { return {error: String(e)}; }
}"""

GLOBALS_JS = """() => ({
  gtm_keys: Object.keys(window.google_tag_manager || {}),
  onetrust: !!window.OneTrust, cookiebot: !!window.Cookiebot, didomi: !!window.Didomi,
  cookieyes: !!document.querySelector('.cky-consent-container'),
  tcf: typeof window.__tcfapi === 'function', datadog_rum: !!window.DD_RUM, datadog_logs: !!window.DD_LOGS,
  fbq: typeof window.fbq === 'function', ttq: !!window.ttq, hj: typeof window.hj === 'function',
  clarity: typeof window.clarity === 'function'
})"""

# Struktura wewnętrzna Google: odczyt wyłącznie jawnych wartości default/update dla czterech zgód.
CONSENT_STATE_JS = """() => {
  const entries = window.google_tag_data?.ics?.entries;
  if (!entries || typeof entries !== 'object') return null;
  const result = {};
  for (const key of ['ad_storage', 'analytics_storage', 'ad_user_data', 'ad_personalization']) {
    const entry = entries[key];
    if (!entry || typeof entry !== 'object') continue;
    const state = {};
    for (const field of ['default', 'update']) {
      if (typeof entry[field] === 'boolean') state[field] = entry[field];
    }
    if (Object.keys(state).length) result[key] = state;
  }
  return result;
}"""

STORAGE_JS = """() => {
  const dump = s => { try { return Object.assign({}, s); } catch (e) { return {error: String(e)}; } };
  return {localStorage: dump(window.localStorage), sessionStorage: dump(window.sessionStorage)};
}"""

PRIVACY_LINKS_JS = """() => Array.from(document.querySelectorAll('a[href]'))
  .map(a => ({text: (a.innerText || a.getAttribute('aria-label') || '').trim().slice(0, 80), href: a.href}))
  .filter(l => /prywatno|privacy|cookie|rodo|gdpr|dane osobowe|polityk/i.test(l.text + ' ' + l.href))"""

# Kontener banera = najbliższy przodek fixed/sticky. Przycisk w formularzu (także spoza niego przez atrybut form="id") albo typu submit → null (nie klikamy).
BANNER_OF_JS = """el => {
  if (el.closest('form') || el.form || (el.getAttribute('type') || '').toLowerCase() === 'submit') return null;
  let n = el;
  while (n && n !== document.body) {
    const p = getComputedStyle(n).position;
    if (p === 'fixed' || p === 'sticky') return n;
    n = n.parentElement;
  }
  return null;
}"""

# Wysokość liczona raz i maks. 40 kroków — infinite scroll nie zawiesi przebiegu.
SCROLL_JS = """async () => {
  const h = document.body.scrollHeight;
  for (let y = 0, i = 0; y < h && i < 40; y += 600, i++) {
    window.scrollTo(0, y); await new Promise(r => setTimeout(r, 250));
  }
  window.scrollTo(0, h);
}"""


# ---------- maskowanie ----------

def is_token(c: str) -> bool:
    """Token = ≥8 znaków, cyfra, bez spacji; slug typu „buty-nike-air-max-90-123456” (≥2 słowa) to nie token."""
    if len(c) < 8 or not re.search(r"\d", c) or not re.fullmatch(r"[\w.~+/=-]+", c):
        return False
    return sum(1 for w in c.split("-") if w.isalpha() and len(w) >= 3) < 2


def find_secrets(url: str, extra: list[str]) -> list[str]:
    """Tokeny z URL (ścieżka, wartości query, fragment #…) + dane podane przez --mask."""
    parts = urlsplit(url)
    values = [q.split("=", 1)[1] for q in parts.query.split("&") if "=" in q]  # bez parse_qsl: „+” w base64 zostaje
    candidates = parts.path.split("/") + [unquote(v) for v in values] + re.split(r"[/?&=#]", parts.fragment)
    found = [c for c in candidates if is_token(c)]
    return sorted(set(found + [e for e in extra if e]), key=len, reverse=True)


def secret_re(s: str) -> re.Pattern:
    """Wielkość liter bez znaczenia; spacja i „+” są wymienne (Jan+Kowalski, token base64 z „+” po parse_qsl → spacja)."""
    return re.compile(r"[\s+]+".join(map(re.escape, re.split(r"[\s+]+", s.strip()))), re.I)


def make_masker(secrets: list[str]):
    patterns = [(secret_re(s), re.sub(r"\s", "", s)[:4] + "…") for s in secrets if s.strip()]

    def mask(text) -> str:
        text = unquote(unquote("" if text is None else str(text)))  # %40, %20 itd. → postać jawna
        for rx, repl in patterns:
            text = rx.sub(repl, text)
        text = JWT_RE.sub("eyJ…(JWT)", text)
        text = EMAIL_RE.sub(lambda m: m.group()[:2] + "…@" + m.group().split("@")[1], text)
        return PHONE_RE.sub(lambda m: m.group()[:3] + "…", text)
    return mask


# ---------- przechwytywanie ----------

def decode_body(buf: bytes | None) -> str | None:
    """Body POST jako tekst; skompresowane (np. Datadog) próbujemy rozpakować."""
    if not buf:
        return None
    try:
        return buf.decode("utf-8")
    except UnicodeDecodeError:
        pass
    for wbits in (15, -15, 31):
        try:
            return "[zdekompresowane] " + zlib.decompress(buf, wbits).decode("utf-8", "replace")
        except zlib.error:
            continue
    return "[binarne, base64] " + base64.b64encode(buf).decode()


def find_consent_buttons(page) -> dict:
    """Szuka przycisków „odrzuć” i „akceptuj” banera zgód, niczego nie klika."""
    result = {"cmp": None, "reject": None, "accept": None}
    settings_reject = None
    for frame in page.frames:
        for name, reject_sel, accept_sel in KNOWN_CMPS:
            for kind, sel in (("reject", reject_sel), ("accept", accept_sel)):
                if not sel:
                    continue
                first, then = sel if isinstance(sel, tuple) else (sel, None)
                loc = frame.locator(f"{first} >> visible=true").first
                try:
                    if not result[kind] and loc.is_visible():
                        text = loc.inner_text().strip()[:60]
                        button = {"locator": loc, "text": text, "how": f"{name}: {first}"}
                        if then:
                            button["text"] = f"{text} → Zapisz ustawienia (odmowa, 2 kliknięcia)"
                            button["then"] = frame.locator(f"{then} >> visible=true").first
                            if settings_reject is None:
                                settings_reject = button
                        else:
                            result[kind] = button
                            result["cmp"] = name
                except Exception:
                    continue
    # Fallback: przyciski po tekście, tylko w kontenerze wyglądającym na baner zgód.
    for frame in page.frames:
        for kind, rx in (("reject", REJECT_RE), ("accept", ACCEPT_RE)):
            if result[kind]:
                continue
            try:
                candidates = frame.get_by_role("button").all() + frame.locator("a[role=button], [class*=cookie] a").all()
            except Exception:
                continue
            for loc in candidates:
                try:
                    text = (loc.inner_text(timeout=1000) or "").strip()
                    if not text or len(text) > 60 or not rx.search(text) or FORBIDDEN_RE.search(text):
                        continue
                    if kind == "accept" and REJECT_RE.search(text):
                        continue
                    if not loc.is_visible():
                        continue
                    banner = loc.evaluate_handle(BANNER_OF_JS).as_element()
                    if banner is None or not re.search(BANNER_TEXT_RE, banner.inner_text(), re.I):
                        continue
                    result[kind] = {"locator": loc, "text": text, "how": "tekst przycisku"}
                    break
                except Exception:
                    continue
    if not result["reject"] and settings_reject:
        result["reject"] = settings_reject
        result["cmp"] = result["cmp"] or "Panel ustawień zgód"
    return result


# Przycisk zapisu musi należeć do panelu zgód. Włączone opcjonalne przełączniki wykluczają odmowę.
SETTINGS_OFF_JS = """el => {
  const consentText = /cookie|ciastecz|consent|zg[oó]d|prywatno|privacy/i;
  let panel = el.closest('[role=dialog], dialog, [aria-modal=true]');
  if (!panel) {
    for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
      if (consentText.test(n.innerText)) { panel = n; break; }
    }
  }
  if (!panel || !consentText.test(panel.innerText)) return false;
  const toggles = panel.querySelectorAll('input[type=checkbox], [role=switch], [role=checkbox]');
  return !Array.from(toggles).some(toggle =>
    (toggle.checked || toggle.getAttribute('aria-checked') === 'true') &&
    !toggle.matches(':disabled, [disabled], [aria-disabled=true]'));
}"""


def click_consent_button(page, button: dict, phase: list[str]) -> str | None:
    """Kliknij znany przycisk banera, a w panelu ustawień zapisz tylko wyłączone zgody."""
    target = button["locator"]
    if button.get("then"):
        try:
            target.click(timeout=5000)
            page.wait_for_timeout(2000)
            target = button["then"]
            target.wait_for(state="visible", timeout=5000)
        except PWTimeout:
            return None
        if not target.evaluate(SETTINGS_OFF_JS):
            return None
    # Dopiero zapis ustawień stanowi decyzję. Ruch po otwarciu panelu nadal jest fazą „przed”.
    phase[0] = "po"
    target.click(timeout=5000)
    return button["text"]


def wait_idle(page, extra_s: float):
    try:
        page.wait_for_load_state("networkidle", timeout=30_000)
    except PWTimeout:
        pass
    page.wait_for_timeout(extra_s * 1000)


def shot(page, path: Path, mask_texts: list[str]):
    """Zrzut widoku z zamaskowanymi elementami zawierającymi dane osobowe/tokeny."""
    try:
        page.screenshot(path=path, mask=[page.get_by_text(t) for t in mask_texts if t])
    except Exception as e:
        print(f"  ! zrzut {path.name} nieudany: {e}")


def safe_eval(page, js):
    """evaluate odporny na nawigację (np. CMP przeładowuje stronę po kliknięciu)."""
    try:
        return page.evaluate(js)
    except Exception:
        try:
            page.wait_for_load_state("load", timeout=30_000)
            return page.evaluate(js)
        except Exception as e:
            print(f"  ! evaluate nieudany: {type(e).__name__}")
            return None


def run_pass(browser, url: str, mode: str, out: Path, mask_texts: list[str], extra_urls: list[str], selection=None, headed=False) -> dict:
    raw = out / "raw" / mode
    raw.mkdir(parents=True, exist_ok=True)
    context = browser.new_context(locale="pl-PL", viewport=VIEWPORT, record_har_path=raw / "network.har",
                                  record_har_content="embed")
    t0 = time.monotonic()
    phase = ["przed"]
    requests = []

    def on_request(req):
        if not req.url.startswith("http"):  # data:, blob: — nie opuszczają przeglądarki
            return
        requests.append({
            "t": round(time.monotonic() - t0, 3), "phase": phase[0], "method": req.method,
            "host": urlsplit(req.url).hostname, "url": req.url, "type": req.resource_type,
            "referer": req.headers.get("referer"), "post_body": decode_body(req.post_data_buffer),
        })

    context.on("request", on_request)
    page = context.new_page()
    res = {"mode": mode, "final_url": url, "click": None, "buttons": {"reject": None, "accept": None}, "cmp_ui": None,
           "headed": headed, "datalayer": [], "globals": {}, "storage": {}, "cookies": [], "requests": requests, "errors": [],
           "consent": {"before": None, "after": None}, "selection": selection or {"list": None, "product": None}}
    try:
        _run_steps(page, context, url, mode, raw, mask_texts, extra_urls, res, phase)
    finally:  # dane częściowe i HAR zapisują się także po błędzie
        try:
            res["cookies"] = context.cookies()
        except Exception:
            pass
        context.close()
        for name in ("requests", "cookies", "storage", "datalayer", "consent"):
            (raw / f"{name}.json").write_text(json.dumps(res[name], ensure_ascii=False, indent=2))
        (raw / "pass.json").write_text(json.dumps({k: v for k, v in res.items() if k not in ("requests", "cookies", "storage", "datalayer", "consent")}, ensure_ascii=False, indent=2))
    return res


def is_challenge(response) -> bool:
    return bool(response) and response.headers.get("cf-mitigated") == "challenge"


def pass_challenge(page, response, headed: bool) -> None:
    """Weryfikację Cloudflare potwierdza wyłącznie człowiek w oknie --headed; bez tego audyt nie ma czego oceniać."""
    if not is_challenge(response):
        return
    if headed:
        print("  Cloudflare: potwierdź weryfikację w oknie przeglądarki (czekam 3 min)")
        try:  # czekamy na pierwszy dokument strony, który nie jest już weryfikacją
            page.wait_for_event("response", lambda r: r.request.is_navigation_request()
                                and r.frame == page.main_frame and r.ok and not is_challenge(r), timeout=180_000)
            page.wait_for_load_state("load")
            return
        except PlaywrightError:
            pass
    raise SystemExit("Audyt przerwany: weryfikacja Cloudflare, raport bez punktacji. Uruchom z --headed i potwierdź ją ręcznie.")


def _run_steps(page, context, url, mode, raw, mask_texts, extra_urls, res, phase):
    unloaded = []
    if mode == "C" and res["selection"]["product"]:
        # Lokalny zrzut przy opuszczaniu dokumentu; select_item może zniknąć przy nawigacji.
        marker = "__web_audit_pagehide__"
        def on_console(message):
            if message.text.startswith(marker):
                try:
                    record = json.loads(message.text[len(marker):])
                    if isinstance(record, dict):
                        unloaded.append(record)
                except ValueError:
                    pass
        page.on("console", on_console)
        page.add_init_script(f"""(() => {{
          if (window !== window.top) return;
          const emit = console.debug.bind(console);
          const snapshot = kind => {{ try {{ emit('{marker}' + JSON.stringify({{kind, url: location.href, layer: ({DATALAYER_JS})()}})); }} catch (_) {{}} }};
          window.addEventListener('click', () => snapshot('click'));
          window.addEventListener('pagehide', () => snapshot('pagehide'));
        }})()""")
    pass_challenge(page, page.goto(url, wait_until="load", timeout=60_000), res["headed"])
    wait_idle(page, 8)
    res["final_url"] = page.url
    if mode == "A":  # jeden zrzut strony — tło planszy kontekstowej 00-strona.png
        shot(page, raw / "page.png", mask_texts)
    res["consent"]["before"] = safe_eval(page, CONSENT_STATE_JS)
    buttons = find_consent_buttons(page)
    res["cmp_ui"] = buttons["cmp"]
    res["buttons"] = {k: (buttons[k]["text"] + f" ({buttons[k]['how']})") if buttons[k] else None
                      for k in ("reject", "accept")}

    target = {"B": "reject", "C": "accept"}.get(mode)
    if target and buttons[target]:
        res["click"] = click_consent_button(page, buttons[target], phase)
        if not res["click"]:
            res["errors"].append("Odmowa pominięta: panel nie potwierdził wyłączonych zgód")
        wait_idle(page, 4)  # po kliknięciu CMP bywa przeładowuje stronę — safe_eval to obsługuje

    scroll_and_settle(page)

    page_type = safe_eval(page, PAGE_KIND_JS) or "unknown"
    if page_type == "list" and urlsplit(page.url).path in ("", "/"):
        page_type = "unknown"  # karuzele na stronie głównej nie czynią z niej listingu
    record_page(page, res, 0, page_type if page_type != "unknown" else "home")
    if mode == "A" and not extra_urls and page_type in ("list", "product"):
        res["selection"][page_type] = page.url
    candidates = list(extra_urls)
    list_links = set()
    automatic = mode == "A" and not extra_urls
    if automatic:
        links = safe_eval(page, LINKS_JS) or []
        candidates = link_candidates(links, page.url, mask_texts)
        if page_type == "list":
            list_links = {urldefrag(link["url"]).url for link in links}
    if res["click"]:
        res["consent"]["after"] = safe_eval(page, CONSENT_STATE_JS)
    else:
        state = safe_eval(page, CONSENT_STATE_JS)
        if state is not None:
            res["consent"]["before"] = state
    res["globals"] = safe_eval(page, GLOBALS_JS) or {}
    if mode == "A":
        res["privacy"] = check_privacy(page, context, mask_texts)
    selection = res["selection"]
    shopping = mode == "C" and res["click"] and selection["product"] and selection["list"]
    if shopping and not all(same_origin(selection[k], res["final_url"]) for k in ("list", "product")):
        shopping = False
    if shopping:
        candidates = [extra for extra in candidates if extra not in selection.values()]
    # Tylko A rozpoznaje typy stron. Preferuj parę, w której lista rzeczywiście linkuje produkt.
    while candidates:
        if automatic and selection["product"] in list_links:
            break
        if automatic and list_links:
            candidates.sort(key=lambda candidate: candidate not in list_links)
        extra = candidates.pop(0)
        kind = visit_page(page, res, extra, res["final_url"] if automatic else None)
        if mode != "A" or kind not in ("list", "product"):
            continue
        if automatic and kind == "list":
            found = safe_eval(page, LINKS_JS) or []
            links = {urldefrag(link["url"]).url for link in found}
            if not selection["list"] or selection["product"] in links:
                selection["list"] = page.url
                list_links = links
                if selection["product"] not in links:  # sprawdź też produkt z samego listingu
                    products = [link for link in found if link["product"] or PRODUCT_HINT.search(link["url"])]
                    candidates[:0] = link_candidates(products, page.url, mask_texts)
        elif not selection[kind] or (automatic and kind == "product" and page.url in list_links):
            selection[kind] = page.url
    if mode == "C":
        if shopping:
            res["journey"] = shopping_path(page, res, unloaded)
        elif selection["product"]:
            res["journey"] = {"status": "zatrzymana", "steps": [], "reason": "Nie rozpoznano listy i produktu w tej samej domenie lub brak akceptacji"}
        else:
            res["journey"] = {"status": "nie dotyczy", "steps": [], "reason": "Nie rozpoznano strony produktu"}
    res["storage"] = safe_eval(page, STORAGE_JS) or {}



def scroll_and_settle(page):
    safe_eval(page, SCROLL_JS)
    page.wait_for_timeout(4000)


def record_page(page, res, start: int, kind: str) -> None:
    res["datalayer"].append({"url": page.url, "page_type": kind, "visit": len(res["datalayer"]), "request_start": start,
                             "request_end": len(res["requests"]), "datalayer": safe_eval(page, DATALAYER_JS)})


def visit_page(page, res, url: str, origin: str | None = None) -> str:
    start = len(res["requests"])
    def navigation_guard(route):
        request = route.request
        if request.is_navigation_request() and request.frame == page.main_frame and not same_origin(request.url, origin):
            route.abort()
        else:
            route.continue_()
    if origin:
        page.route("**/*", navigation_guard)
    try:
        page.goto(url, wait_until="load", timeout=60_000)
        wait_idle(page, 8)
        scroll_and_settle(page)
        kind = safe_eval(page, PAGE_KIND_JS) or "unknown"
        record_page(page, res, start, kind)
        return kind
    except Exception as e:
        res["errors"].append(f"{url}: {type(e).__name__}")
        return "unknown"
    finally:
        if origin:
            page.unroute("**/*", navigation_guard)



def record_shop_action(page, res, unloaded, locator, event: str) -> dict:
    start = len(res["requests"])
    source_url = page.url
    before = safe_eval(page, DATALAYER_JS)
    before_document = safe_eval(page, "() => performance.timeOrigin")
    source_visit = res["datalayer"][-1].get("visit", len(res["datalayer"]) - 1)
    unloaded.clear()
    locator.click(timeout=5000)
    wait_idle(page, 4)
    if event == "select_item":
        scroll_and_settle(page)
    current = safe_eval(page, DATALAYER_JS)
    after_document = safe_eval(page, "() => performance.timeOrigin")
    navigated = (before_document != after_document or any(record.get("kind") == "pagehide" for record in unloaded))
    if navigated:
        previous = next((record.get("layer") for record in reversed(unloaded) if record.get("url") == source_url), None)
        delta = previous[len(before):] if isinstance(previous, list) and isinstance(before, list) else []
        layer = delta + (current if isinstance(current, list) else [])
        complete = isinstance(previous, list) and isinstance(current, list)
    else:
        layer = current[len(before):] if isinstance(current, list) and isinstance(before, list) and len(current) >= len(before) else current
        complete = isinstance(layer, list)
    kind = safe_eval(page, PAGE_KIND_JS) or "unknown"
    stage = page_stage(page)
    entry = {"url": page.url, "source_url": source_url, "page_type": stage if stage in ("cart", "checkout") else kind,
             "step": event, "visit": len(res["datalayer"]) if navigated or page.url != source_url else source_visit,
             "source_visit": source_visit, "request_start": start, "request_end": len(res["requests"]),
             "datalayer": layer, "data_layer_complete": complete}
    res["datalayer"].append(entry)
    return entry


def shopping_path(page, res, unloaded) -> dict:
    """Jedna ścieżka po akceptacji. Każdy następny klik wymaga potwierdzenia poprzedniego kroku."""
    journey = {"status": "zatrzymana", "steps": [], "reason": ""}
    selection = res["selection"]
    origin = res["final_url"]

    def stop(reason):
        journey["reason"] = reason
        return journey

    def done(event):
        journey["steps"].append({"event": event, "url": page.url})

    def guard(route):
        request = route.request
        if request.is_navigation_request() and request.frame == page.main_frame and (not same_origin(request.url, origin) or UNSAFE_ACTION_URL.search(urlsplit(request.url).path)):
            route.abort()
        else:
            route.continue_()

    page.route("**/*", guard)
    try:
        if page.url != selection["list"] and visit_page(page, res, selection["list"], origin) != "list":
            return stop("Nie udało się potwierdzić strony listy")
        if safe_eval(page, PAGE_KIND_JS) != "list":
            return stop("Nie potwierdzono strony listy")
        done("view_item_list")
        product = find_product_link(page, selection["product"], origin)
        if not product:
            return stop("Brak jednoznacznego linku do wybranego produktu na liście")
        record_shop_action(page, res, unloaded, product, "select_item")
        if not same_origin(page.url, origin) or safe_eval(page, PAGE_KIND_JS) != "product":
            return stop("Kliknięcie produktu nie doprowadziło do rozpoznanej karty produktu")
        done("select_item")
        done("view_item")
        add = find_action(page, "add_to_cart", origin)
        if not add:
            return stop("Brak jednoznacznego aktywnego przycisku dodawania; możliwy wymóg wariantu")
        record_shop_action(page, res, unloaded, add, "add_to_cart")
        if not same_origin(page.url, origin) or page_stage(page) in ("login", "empty_cart", "checkout"):
            return stop("Dodawanie do koszyka wymaga dodatkowego kroku lub nie zostało potwierdzone")
        added = bool(re.search(r"dodano do koszyka|dodany do koszyka|added to (?:your )?(?:cart|basket)", page.locator("body").inner_text(), re.I))
        if added:
            done("add_to_cart")
        cart = find_action(page, "view_cart", origin)
        if page_stage(page) != "cart" or (cart and not find_action(page, "begin_checkout", origin)):
            if not cart:
                return stop("Brak jednoznacznego przejścia do koszyka po dodaniu produktu")
            record_shop_action(page, res, unloaded, cart, "view_cart")
        if not same_origin(page.url, origin) or page_stage(page) != "cart":
            return stop("Nie potwierdzono koszyka z produktem")
        checkout = find_action(page, "begin_checkout", origin)
        if not checkout:
            done("view_cart")
            return stop("Brak aktywnego przejścia do pierwszego kroku checkoutu")
        if not added:
            done("add_to_cart")
        done("view_cart")
        record_shop_action(page, res, unloaded, checkout, "begin_checkout")
        if same_origin(page.url, origin) and page_stage(page) == "login":
            guest = find_guest_checkout(page, origin)
            if guest:
                record_shop_action(page, res, unloaded, guest, "begin_checkout")
        if not same_origin(page.url, origin) or page_stage(page) != "checkout":
            return stop("Nie potwierdzono pierwszego kroku checkoutu (np. logowanie lub blokada)")
        done("begin_checkout")
        journey["status"] = "ukończona do checkoutu"
        return journey
    except Exception as e:
        return stop(f"Przerwano bez dalszych kliknięć: {type(e).__name__}")
    finally:
        page.unroute("**/*", guard)


# Linki, których nie otwieramy nawet GET-em: mogą zmienić stan albo zużyć jednorazowy link.
UNSAFE_LINK_RE = re.compile(r"withdraw|wycofa|revoke|usu[nń]|delete|remove|unsubscribe|wypisz|logout|wyloguj|token|confirm|potwierd", re.I)


def check_privacy(page, context, secrets: list[str]) -> dict:
    """Linki do polityki prywatności/cookies + czy się otwierają (GET tylko na bezpieczne linki, maks. 3)."""
    links = page.evaluate(PRIVACY_LINKS_JS)
    body = page.inner_text("body")
    checked, seen = [], set()
    for link in links:
        href = link["href"].split("#")[0]
        safe = (re.search(r"polityk|privacy|cookie", link["text"], re.I) and not UNSAFE_LINK_RE.search(href)
                and not any(s.lower() in href.lower() for s in secrets) and not find_secrets(href, []))
        if href in seen or not href.startswith("http") or len(seen) >= 3 or not safe:
            continue
        seen.add(href)
        try:
            r = context.request.get(href, timeout=15_000)
            text = r.text() if r.ok else ""
            checked.append({**link, "status": r.status, "mentions_administrator": bool(re.search(r"administrator", text, re.I))})
        except Exception as e:
            checked.append({**link, "status": f"błąd: {type(e).__name__}", "mentions_administrator": None})
    return {"links": links, "checked": checked,
            "page_mentions_administrator": bool(re.search(r"administrator(em)? (danych|twoich danych)", body, re.I))}


# ---------- analiza ----------

def classify(url: str):
    for pattern, tool, company, cat in TOOLS:
        if re.search(pattern, url, re.I):
            return tool, company, cat
    return None, None, "other"


def base_domain(host: str) -> str:
    parts = (host or "").split(".")
    n = 3 if len(parts) > 2 and parts[-2] in {"com", "co", "org", "net", "gov", "edu"} else 2
    return ".".join(parts[-n:])


def ga4_hits(requests: list[dict]) -> list[dict]:
    """Rozpisuje żądania GA4 /g/collect; POST z batchem = kilka zdarzeń, parametry wspólne w URL."""
    hits = []
    for index, r in enumerate(requests):
        if "/g/collect" not in r["url"]:
            continue
        shared = dict(parse_qsl(urlsplit(r["url"]).query))
        lines = [l for l in (r["post_body"] or "").split("\r\n") if l.strip()] or [""]
        for line in lines:
            params = {**shared, **dict(parse_qsl(line))}
            hits.append({"t": r["t"], "phase": r["phase"], "host": r["host"], "params": params, "request_index": index})
    return hits


def leak_hits(requests, site_host, secrets):
    """Żądania do zewnętrznych hostów zawierające token z URL, e-mail lub telefon (URL, referer, body)."""
    out = []
    for r in requests:
        if base_domain(r["host"]) == base_domain(site_host):
            continue
        for where, val in (("URL", r["url"]), ("Referer", r["referer"]), ("body", r["post_body"])):
            if not val:
                continue
            text = unquote(unquote(val))
            what = []
            for s in secrets:
                if secret_re(s).search(text):
                    keys = set(re.findall(r'["&?]?([\w.\-]+)["]?[=:]"?[^"&\s]*' + secret_re(s).pattern, text, re.I))
                    short = re.sub(r"\s", "", s)[:4]  # poza f-stringiem: backslash w f-stringu wymaga Pythona 3.12+
                    what.append(f"token {short}… (pola: {', '.join(sorted(keys)) or '?'})")
            if JWT_RE.search(text):
                keys = set(re.findall(r'"?([\w.\-]+)"?[=:]"?[^"&\s]*eyJ[\w-]+\.eyJ', text))
                what.append(f"JWT (pola: {', '.join(sorted(keys)) or '?'})")
            what += [f"e-mail {e[:2]}…" for e in set(EMAIL_RE.findall(text)) if not e.endswith((".png", ".js", ".css"))]
            what += [f"telefon {p[:3]}…" for p in set(PHONE_RE.findall(text))]
            if what:
                out.append({"t": r["t"], "phase": r["phase"], "host": r["host"], "where": where, "what": what, "req": r})
    return out


def har_entries(path: Path) -> tuple[dict, str | None]:
    """URL → lista wpisów HAR (numer od 1, czas wysłania, status) w kolejności wysłania + czas pierwszego wpisu."""
    idx = defaultdict(list)
    entries = json.loads(path.read_text())["log"]["entries"] if path.exists() else []
    for i, e in enumerate(entries, 1):
        idx[e["request"]["url"]].append({"n": i, "time": e["startedDateTime"], "status": e["response"]["status"]})
    return idx, (entries[0]["startedDateTime"] if entries else None)


def select_evidence(passes: dict, out: Path) -> list[dict]:
    """Jedna plansza na (przebieg, narzędzie): najpierw wycieki (żądanie z największą liczbą trafień),
    potem tracking przed zgodą (A) i po odrzuceniu (B) dla narzędzi bez planszy wycieku."""
    items, covered = [], set()
    for m, p in passes.items():
        reqs = sorted(p["requests"], key=lambda r: r["t"])
        har, p["har_start"] = har_entries(out / "raw" / m / "network.har")
        har_of = {id(r): (har[r["url"]].pop(0) if har.get(r["url"]) else None) for r in reqs}

        best = {}
        by_req = defaultdict(list)
        for l in p["leaks"]:
            by_req[id(l["req"])].append(l)
        for leaks in by_req.values():
            r = leaks[0]["req"]
            key = classify(r["url"])[0] or r["host"]
            score = sum(len(l["what"]) for l in leaks)
            if key not in best or score > best[key][0]:
                best[key] = (score, r, leaks)
        for tool, (_, r, leaks) in sorted(best.items(), key=lambda kv: kv[1][1]["t"]):
            items.append({"mode": m, "tool": tool, "kind": "leak", "req": r, "har": har_of[id(r)],
                          "what": [w for l in leaks for w in l["what"]]})
            covered.add((m, tool))

        want = {"A": "przed", "B": "po"}.get(m)
        for r in reqs:
            tool, _, cat = classify(r["url"])
            if want and r["phase"] == want and cat in TRACKING - {"tag-manager"} and (m, tool) not in covered:
                covered.add((m, tool))
                storage = {"Google Analytics 4": "analytics_storage", "Google Ads": "ad_storage", "Google DoubleClick / Floodlight": "ad_storage"}.get(tool)
                denied = storage and _storage_denied(storage, dict(parse_qsl(urlsplit(r["url"]).query)).get("gcs"))
                kind = "ping" if denied else "consent"
                items.append({"mode": m, "tool": tool, "kind": kind, "req": r, "har": har_of[id(r)], "what": []})
    for n, it in enumerate(items, 1):
        labels = {"token": "token z URL", "JWT": "JWT", "e-mail": "e-mail", "telefon": "telefon"}
        found = sorted({labels[w.split(" ")[0]] for w in it["what"]})
        it["title"] = (f"{it['tool']} otrzymuje: {', '.join(found)}" if it["kind"] == "leak" else
                       f"{it['tool']} wysyła dane " + ("przed jakąkolwiek zgodą" if it["mode"] == "A" else "po odrzuceniu zgód"))
        if it["kind"] == "ping":
            it["title"] = f"{it['tool']} — ping bez storage, zgodny z trybem advanced"
        it["file"] = f"E{n:02d}-{it['mode']}-{re.sub(r'[^a-z0-9]+', '-', it['tool'].lower()).strip('-')}.png"
    return items


def validate_ecommerce(pages: list[dict], ga4: list[dict]) -> tuple[list[list], Counter]:
    """Struktura pushy `ecommerce` w dataLayer vs wytyczne GA4 + czy zdarzenie dotarło do GA4.
    Zwraca wiersze [url, zdarzenie, problem, waga] i licznik zdarzeń e-commerce w dataLayer."""
    rows, seen = [], Counter()
    sent = Counter(h["params"].get("en") for h in ga4)
    no_items = {h["params"].get("en") for h in ga4 if h["params"].get("en") in ECOM_EVENTS - {"refund"}
                and not any(k.startswith("pr") and k[2:].isdigit() for k in h["params"])}
    for pg in pages:
        # gtag('event', 'view_item', {...}) trafia do dataLayer jako tablica — normalizujemy do postaci pushy GTM
        dl = []
        for e in pg["datalayer"] or []:
            if isinstance(e, dict):
                dl.append(e)
            elif isinstance(e, list) and len(e) >= 3 and e[0] == "event" and e[1] in ECOM_EVENTS and isinstance(e[2], dict):
                dl.append({"event": e[1], "ecommerce": e[2], "_gtag": True})
        for i, e in enumerate(dl):
            ec = e.get("ecommerce")
            if not isinstance(ec, dict):
                continue
            ev = e.get("event") or "—"
            seen[ev] += 1
            add = lambda problem, weight: rows.append([pg["url"], ev, problem, weight])
            if ev not in ECOM_EVENTS:
                detail = "zdarzenie własne spoza zalecanych zdarzeń e-commerce GA4"
                if UA_KEYS & ec.keys():
                    detail += f"; pola formatu Universal Analytics: {', '.join(sorted(UA_KEYS & ec.keys()))}"
                add(detail, "info")
                continue
            if UA_KEYS & ec.keys():
                add(f"format Universal Analytics (`{', '.join(sorted(UA_KEYS & ec.keys()))}`) zamiast GA4 `items`", "wysoka")
                continue
            items = ec.get("items")
            if (not isinstance(items, list) or not items) and ev != "refund":
                add("brak tablicy `items` albo jest pusta", "wysoka")
            if not isinstance(items, list):
                items = []
            bad = [n for n, it in enumerate(items) if not isinstance(it, dict) or not (it.get("item_id") or it.get("item_name"))]
            if bad:
                add(f"{len(bad)} z {len(items)} produktów bez `item_id` i `item_name`", "wysoka")
            for key in NUMERIC:
                wrong = [it[key] for it in items if isinstance(it, dict) and key in it and not is_num(it[key])]
                if wrong:
                    add(f"`items[].{key}` nie jest liczbą (np. {json.dumps(wrong[0], ensure_ascii=False)})", "średnia")
            if "value" in ec and not is_num(ec["value"]):
                add(f"`value` nie jest liczbą ({json.dumps(ec['value'], ensure_ascii=False)})", "średnia")
            if "value" in ec and not ec.get("currency"):
                add("`value` bez `currency`", "wysoka")
            if ec.get("currency") and not re.fullmatch(r"[A-Z]{3}", str(ec["currency"])):
                add(f"`currency` nie w formacie ISO 4217 ({ec['currency']})", "średnia")
            if ev in VALUE_EVENTS and "value" not in ec:
                add("brak `value` (zalecane do raportowania)", "niska")
            if ev in {"purchase", "refund"} and not ec.get("transaction_id"):
                add("brak `transaction_id`", "wysoka")
            if is_num(ec.get("value")) and items and all(isinstance(it, dict) and is_num(it.get("price")) for it in items):
                total = sum(it["price"] * (it.get("quantity") if is_num(it.get("quantity")) else 1) for it in items)
                if abs(total - ec["value"]) > 0.01:
                    add(f"`value` {ec['value']} ≠ suma price×quantity {round(total, 2)}", "niska")
            # Model danych GTM pamięta ostatnią wartość `ecommerce`: problem tylko, gdy poprzedni push z tym kluczem nie był null.
            # gtag() nie używa modelu danych GTM, więc tam reguła nie dotyczy.
            prev = next((d for d in reversed(dl[:i]) if "ecommerce" in d and not d.get("_gtag")), None)
            if not e.get("_gtag") and prev is not None and prev["ecommerce"] is not None:
                add("brak `dataLayer.push({ecommerce: null})` przed zdarzeniem — dziedziczy poprzedni obiekt", "niska")
    for ev in seen:
        if ev in ECOM_EVENTS and not sent[ev]:
            rows.append(["—", ev, "zdarzenie w dataLayer, ale brak żądania GA4 z tym `en`", "średnia"])
        if ev in no_items:
            rows.append(["—", ev, "żądanie GA4 bez parametrów produktów `pr1…`", "wysoka"])
    grouped = Counter(tuple(r) for r in rows)  # identyczne problemy z powtórzonych pushy jako jeden wiersz
    return [[*r[:2], r[2] + (f" (×{n})" if n > 1 else ""), r[3]] for r, n in grouped.items()], seen


def cookie_tool(name: str) -> str:
    for pattern, tool in COOKIE_TOOLS:
        if re.search(pattern, name):
            return tool
    return "?"


def expiry(c, now) -> str:
    if c.get("expires", -1) in (-1, None) or c["expires"] < 0:
        return "sesja"
    days = (c["expires"] - now) / 86400
    return f"{days:.0f} dni" if days >= 1 else f"{days * 24:.1f} h"


# Consent Mode — tryb wg https://developers.google.com/tag-platform/security/concepts/consent-mode:
# podstawowy = tagi zablokowane do zgody (zero żądań GA4 przed kliknięciem), zaawansowany = tagi ładują się
# z domyślnym denied i wysyłają pingi bez cookies (gcs z analytics_storage=0). gcd idzie zawsze, więc nie świadczy o CM.
CONSENT_V2_KEYS = ("ad_storage", "analytics_storage", "ad_user_data", "ad_personalization")


def _consent_cmds(p: dict, kind: str) -> list[dict]:
    """Parametry komend gtag('consent', kind, {...}) ze wszystkich zrzutów dataLayer przebiegu."""
    return [e[2] for pg in p["datalayer"] for e in pg["datalayer"] or []
            if isinstance(e, list) and len(e) > 2 and e[:2] == ["consent", kind] and isinstance(e[2], dict)]


def _effective_default(defaults: list[dict], country: str = "PL") -> dict:
    """Stan domyślny dla odwiedzającego z `country`: komenda z regionem obejmującym kraj (PL albo PL-xx) wygrywa
    z komendą bez regionu, osobno dla każdego parametru („most specific takes precedence” w dokumentacji Google)."""
    def covers(d):
        return any(str(r).upper() == country or str(r).upper().startswith(country + "-") for r in d.get("region") or [])
    generic = [d for d in defaults if not d.get("region")]
    regional = [d for d in defaults if covers(d)]
    eff = {}
    for d in generic + regional:  # późniejsze (bardziej szczegółowe) nadpisują
        eff.update({k: v for k, v in d.items() if k != "region"})
    return eff


def _tag_consent(p: dict, phase: str, kind: str) -> dict:
    """Zwraca wyłącznie jawne stany z wewnętrznej struktury Google."""
    entries = (p.get("consent") or {}).get(phase) or {}
    return {key: "granted" if entries[key][kind] else "denied" for key in CONSENT_V2_KEYS
            if isinstance(entries.get(key), dict) and isinstance(entries[key].get(kind), bool)}


def _google_measurements(p: dict) -> list[tuple[str, str, str | None]]:
    """Faza, rodzaj storage i gcs dla żądań GA4 oraz ruchu pomiarowego Google Ads/Floodlight."""
    hits = [(h["phase"], "analytics_storage", h["params"].get("gcs")) for h in p["ga4"]]
    for r in p.get("requests", []):
        _, company, category = classify(r["url"])
        if company != "Google" or category not in ("analytics", "ads") or "/g/collect" in r["url"]:
            continue
        if r.get("type") == "script":
            continue
        params = dict(parse_qsl(urlsplit(r["url"]).query))
        hits.append((r["phase"], "ad_storage" if category == "ads" else "analytics_storage", params.get("gcs")))
    return hits


def _storage_denied(storage: str, gcs: str | None) -> bool | None:
    return gcs[2 if storage == "ad_storage" else 3] == "0" if gcs and re.fullmatch(r"G1[01]{2}", gcs) else None


def classify_consent(passes: dict) -> tuple[dict, list[list]]:
    """Klasyfikacja trybu, wersji i osobne kontrole stanu zgód."""
    rows = []
    def add(check, result, weight):
        rows.append([check, result, weight])

    hits = {(m, ph): [(storage, gcs) for phase, storage, gcs in _google_measurements(p) if phase == ph]
            for m, p in passes.items() for ph in ("przed", "po")}
    before = [hit for (m, ph), group in hits.items() if ph == "przed" for hit in group]
    b_after = hits.get(("B", "po"), [])
    c_after = hits.get(("C", "po"), [])
    all_hits = [hit for group in hits.values() for hit in group]
    any_gcs = any(_storage_denied(*hit) is not None for hit in all_hits)

    # Komendy ze wszystkich zrzutów i jawne default/update z tagu są niezależnymi źródłami.
    cmds = {kind: [d for p in passes.values() for d in _consent_cmds(p, kind)] for kind in ("default", "update")}
    command_keys = {k for ds in cmds.values() for d in ds for k in CONSENT_V2_KEYS if d.get(k) in ("granted", "denied")}
    tag_keys = {k for p in passes.values() for phase in ("before", "after") for kind in ("default", "update")
                for k in _tag_consent(p, phase, kind)}
    keys = command_keys | tag_keys
    signal = any_gcs or bool(command_keys or tag_keys)
    if keys == set(CONSENT_V2_KEYS):
        version = "v2"
    elif keys == set(CONSENT_V2_KEYS[:2]):
        version = "v1"
    else:
        version = "nieustalona"
    version_evidence = [
        "Komendy consent w dataLayer: " + (", ".join(k for k in CONSENT_V2_KEYS if k in command_keys) or "brak jawnych wartości"),
        "Stan google_tag_data.ics.entries: " + (", ".join(k for k in CONSENT_V2_KEYS if k in tag_keys) or "brak jawnych wartości"),
    ]
    if version == "nieustalona":
        version_evidence.append("Niepełny zestaw jawnych parametrów. Samo gcs ani gcd nie rozstrzyga wersji.")

    mode_evidence = []
    for m in "ABC":
        if m not in passes:
            mode_evidence.append(f"{m}: przebieg pominięty")
            continue
        for ph in ("przed", "po") if m != "A" else ("przed",):
            group = hits[(m, ph)]
            gcs_values = sorted({gcs if _storage_denied(storage, gcs) is not None else "brak/nieznany" for storage, gcs in group})
            mode_evidence.append(f"{m} {ph}: {len(group)} żądań/pingów Google" +
                                 (f" (gcs: {', '.join(gcs_values)})" if group else ""))
    if command_keys:
        mode_evidence.append("W dataLayer wykryto komendy consent z jawnym stanem zgód.")
    if tag_keys:
        mode_evidence.append("W google_tag_data.ics.entries wykryto jawny stan zgód.")

    # W trybie basic sam kontener GTM może się ładować, ale tag Google i żądania pomiarowe są wstrzymane.
    early_tag = any("/gtag/js" in urlsplit(r["url"]).path
                    for m, p in passes.items() for r in p.get("requests", []) if m != "C" or r["phase"] == "przed")
    if any(_storage_denied(*hit) is True for hit in before):
        mode = "advanced"
        mode_evidence.append("Przed decyzją wykryto ping z odmową odpowiedniego typu storage.")
    elif not before and "B" in passes and not b_after and c_after and signal and not early_tag:
        mode = "basic"
        mode_evidence.append("Pomiar wystąpił dopiero po akceptacji w C, przy obecnych sygnałach Consent Mode.")
    elif all_hits and not signal and not any(gcs for _, gcs in all_hits):
        mode = "brak Consent Mode"
        mode_evidence.append("Ruch pomiarowy bez znanego gcs, jawnych komend ani stanu zgód tagu.")
    else:
        mode = "nieustalony"
        mode_evidence.append("Przebiegi nie potwierdzają pełnego wzorca basic ani pingu denied przed decyzją.")
        if early_tag:
            mode_evidence.append("Tag Google (gtag.js) był ładowany przed akceptacją.")

    classification = {"mode": mode, "mode_evidence": mode_evidence, "version": version, "version_evidence": version_evidence}
    if not all_hits and not signal:
        return classification, rows

    if mode == "brak Consent Mode":
        if before:
            add("Consent Mode", "brak sygnałów zgód — Google wysyła dane przed decyzją", "wysoka")
        return classification, rows

    if any(_storage_denied(*hit) is False for hit in before):
        add("Stan przed zgodą", "Google wysyła storage granted przed decyzją użytkownika", "wysoka")
    if any(_storage_denied(*hit) is None for hit in before):
        add("Stan przed zgodą", "część żądań Google bez rozpoznanego gcs", "wysoka")

    defaults = _effective_default(cmds["default"])
    # Wybieramy pierwszy jawny default z tagu, w kolejności przebiegów i zrzutów.
    tag_defaults = {}
    for p in passes.values():
        for phase in ("before", "after"):
            for key, value in _tag_consent(p, phase, "default").items():
                tag_defaults.setdefault(key, value)
    defaults.update(tag_defaults)
    if not defaults:
        if any(gcs == "G100" for _, gcs in before):
            add("Stan domyślny", "gcs=G100 potwierdza odmowę storage przed decyzją; brak jawnej komendy default", "info")
        else:
            add("`consent default`", "nie potwierdzono w dataLayer ani w stanie tagu", "średnia")
    else:
        missing = [k for k in CONSENT_V2_KEYS if k not in defaults]
        if missing:
            add("`consent default` — parametry v2", "nie potwierdzono: " + ", ".join(missing), "wysoka")
        granted = [k for k in CONSENT_V2_KEYS if defaults.get(k) == "granted"]
        if granted:
            add("`consent default` — wartości", "domyślnie granted: " + ", ".join(granted), "wysoka")
        if cmds["default"]:
            add("`wait_for_update`", f"{defaults['wait_for_update']} ms" if "wait_for_update" in defaults else "brak", "info")
        elif tag_defaults:
            add("`consent default`", "stan domyślny potwierdzony w google_tag_data.ics.entries", "info")

    if b_after and not before:
        add("Po odrzuceniu (B)", "Google wysyła żądania mimo odmowy przy braku ruchu przed decyzją", "wysoka")
    if any(_storage_denied(*hit) is False for hit in b_after):
        add("Po odrzuceniu (B)", "Google wysyła storage granted mimo odmowy", "wysoka")
    if "C" in passes:
        updates = {}
        for d in _consent_cmds(passes["C"], "update"):
            updates.update(d)
        updates.update(_tag_consent(passes["C"], "after", "update"))
        if not updates:
            if c_after and all(gcs == "G111" for _, gcs in c_after):
                add("Po akceptacji (C)", "gcs=G111 potwierdza zgodę storage; brak jawnej komendy update", "info")
            else:
                add("Po akceptacji (C)", "nie potwierdzono consent update w dataLayer ani w stanie tagu", "średnia")
        else:
            if c_after and all(gcs == "G111" for _, gcs in c_after):
                for key in CONSENT_V2_KEYS[:2]:
                    updates.setdefault(key, "granted")
            missing = [k for k in CONSENT_V2_KEYS if updates.get(k) != "granted"]
            if missing:
                add("Po akceptacji (C)", "nie potwierdzono granted dla: " + ", ".join(missing), "średnia")
        if any(_storage_denied(*hit) is True for hit in c_after):
            add("Po akceptacji (C)", "Google nadal wysyła storage denied", "wysoka")
    return classification, rows


def privacy_score(passes: dict) -> tuple[int, str]:
    """Wynik 0–100 do porównywania domen: 100 minus kary liczone wyłącznie z przechwyconego ruchu.
    Kary (maksima sumują się do 100):
    - przed zgodą (A, faza „przed”): 10 pkt za każde narzędzie śledzące, maks. 40;
    - po odrzuceniu (B, faza „po”): 10 pkt za narzędzie, maks. 25;
    - w obu fazach ping Google bez ciasteczek (tryb zaawansowany: GA4 z `analytics_storage` denied,
      Google Ads z `ad_storage` denied) nie jest karany;
    - brak odmowy na pierwszej warstwie banera (potwierdzona ścieżka przez panel ustawień): 10 pkt;
    - Consent Mode (`classify_consent`): 5 pkt za kontrolę o wadze wysokiej, 3 za średnią, maks. 15;
    - wycieki tokenów i danych osobowych: 10 pkt za każdy host odbiorcy, maks. 20.
    Tag manager (GTM, gtag.js) nie jest karany — sam loader nie wysyła danych, a Consent Mode wymaga go przed zgodą."""
    def tools(p, phase):
        found = set()
        for r in p["requests"]:
            name, _, cat = classify(r["url"])
            if r["phase"] != phase or cat not in TRACKING - {"tag-manager"}:
                continue
            # gcs jest w query stringu żądania, wspólny dla wszystkich zdarzeń batcha
            storage = {"Google Analytics 4": "analytics_storage", "Google Ads": "ad_storage"}.get(name)
            if storage and _storage_denied(storage, dict(parse_qsl(urlsplit(r["url"]).query)).get("gcs")):
                continue
            found.add(name)
        return found

    before = tools(passes["A"], "przed")
    after = tools(passes["B"], "po") if "B" in passes else set()
    cm_rows = classify_consent(passes)[1]
    leak_hosts = {l["host"] for p in passes.values() for l in p["leaks"]}
    two_step = "2 kliknięcia" in ((passes["A"].get("buttons") or {}).get("reject") or "")
    penalties = [
        ("brak „odrzuć” na 1. warstwie", 10 if two_step else 0),
        ("przed zgodą", min(40, 10 * len(before))),
        ("po odrzuceniu", min(25, 10 * len(after))),
        ("Consent Mode", min(15, sum({"wysoka": 5, "średnia": 3}.get(r[2], 0) for r in cm_rows))),
        ("wycieki", min(20, 10 * len(leak_hosts))),
    ]
    detail = ", ".join(f"{name} −{pts}" for name, pts in penalties if pts) or "bez kar"
    return max(0, 100 - sum(pts for _, pts in penalties)), detail


def build_report(url, slug, date, passes, secrets, evidence) -> dict:
    mask = make_masker(secrets)
    site_host = urlsplit(passes["A"]["final_url"]).hostname
    now = time.time()
    v = {"slug": mask(slug), "date": date, "url": mask(url), "site_host": mask(site_host)}
    v["score"], v["score_detail"] = privacy_score(passes)

    def table(headers, rows):
        return {"headers": headers, "rows": [[mask(c) if isinstance(c, str) else c for c in r] for r in rows]}

    # Przebiegi
    rows = []
    for m, p in passes.items():
        click = p["click"] or "—"
        # Starsze raw/ z panelem ustawień zapisywało ścieżkę odmowy bez liczby kliknięć.
        if m == "B" and "→ zapis bez zgód" in click:
            click += " (odmowa, 2 kliknięcia)"
        rows.append([m, click, len(p["requests"])])
    v["passes"] = table(["Przebieg", "Decyzja", "Żądania"], rows)
    v["skipped"] = [m for m in "BC" if m not in passes]

    # Zgody
    g = passes["A"]["globals"]
    cmp_found = [n for n, k in (("OneTrust", "onetrust"), ("Cookiebot", "cookiebot"), ("CookieYes", "cookieyes"),
                                ("Didomi", "didomi")) if any(p["globals"].get(k) for p in passes.values())]
    cmp_found += [classify(r["url"])[0] for p in passes.values() for r in p["requests"] if classify(r["url"])[2] == "cmp"]
    tcf = any(p["globals"].get("tcf") for p in passes.values())
    consent_cmds = defaultdict(set)
    for m, p in passes.items():
        for e in (e for pg in p["datalayer"] for e in pg["datalayer"] or []):
            if isinstance(e, list) and e and e[0] == "consent":
                consent_cmds[json.dumps(e, ensure_ascii=False, sort_keys=True)].add(m)
    gcs_rows = []
    for m, p in passes.items():
        for ph in ("przed", "po"):
            hits = [h["params"] for h in p["ga4"] if h["phase"] == ph]
            if hits:
                gcs_rows.append([m, ph, ", ".join(sorted({h.get("gcs", "—") for h in hits})),
                                 ", ".join(sorted({h.get("gcd", "—") for h in hits})), len(hits)])
    track_rows = []
    for m, p in passes.items():
        for ph in ("przed", "po"):
            cnt = Counter(classify(r["url"])[0] for r in p["requests"]
                          if r["phase"] == ph and classify(r["url"])[2] in TRACKING)
            if cnt and (m, ph) in (("A", "przed"), ("B", "po")):
                track_rows.append([m, ph, "; ".join(f"{t} ×{n}" for t, n in cnt.most_common())])
    cm, cm_rows = classify_consent(passes)
    tag_states = defaultdict(list)
    for m, p in passes.items():
        for phase in ("before", "after"):
            defaults = _tag_consent(p, phase, "default")
            updates = _tag_consent(p, phase, "update")
            for key in CONSENT_V2_KEYS:
                if key in defaults or key in updates:
                    tag_states[(key, defaults.get(key, "—"), updates.get(key, "—"))].append(f"{m} {'przed' if phase == 'before' else 'po'}")
    v["consent"] = {
        "cmp": ", ".join(sorted(set(filter(None, cmp_found)))) or "nie wykryto",
        "tcf": tcf,
        **cm,
        "checks": table(["Kontrola", "Wynik", "Waga"], cm_rows),
        "commands": table(["Przebiegi", "Komenda"], [[", ".join(sorted(modes)), cmd] for cmd, modes in consent_cmds.items()]),
        "tag_state": table(["Przebiegi / moment", "Parametr", "Default", "Update"], [
            [", ".join(where), key, default, update] for (key, default, update), where in tag_states.items()
        ]),
        "parameters": table(["Przebieg", "Faza", "gcs", "gcd", "Zdarzenia GA4"], gcs_rows),
        "tracking": table(["Przebieg", "Faza", "Narzędzie × żądania"], track_rows),
    }

    # Tagi
    all_urls = [(m, r) for m, p in passes.items() for r in p["requests"]]
    ids = defaultdict(set)
    for m, r in all_urls:
        u = r["url"]
        for rx, label in ((r"[?&]id=(GTM-[A-Z0-9]+)", "GTM"), (r"(GTM-[A-Z0-9]{4,})", "GTM"),
                          (r"[?&](?:id|tid)=(G-[A-Z0-9]+)", "GA4"), (r"[?&]id=(AW-\d+)", "Google Ads"),
                          (r"/(?:viewthroughconversion|conversion)/(\d{9,11})/", "Google Ads"), (r"facebook\.com/tr/?\?id=(\d+)", "Meta Pixel"),
                          (r"sdkid=([A-Z0-9]+)", "TikTok"), (r"[?&]pid=(\d+)", "LinkedIn"),
                          (r"hotjar-(\d+)\.js", "Hotjar"), (r"clarity\.ms/tag/(\w+)", "Clarity")):
            for found in re.findall(rx, u):
                ids[label].add(found)
    for k in (k for k in g.get("gtm_keys") or [] if re.match(r"(GTM|G|AW|DC|GT)-", k)):
        ids["GTM" if k.startswith("GTM-") else "GA4" if k.startswith("G-") else "Google tag"].add(k)
    gtm_loads = Counter(re.search(r"id=([\w-]+)", r["url"]).group(1) for m, r in all_urls
                        if m == "A" and re.search(r"(gtm|gtag/js)\.?j?s?\?id=", r["url"]) and re.search(r"id=([\w-]+)", r["url"]))
    sgtm = sorted({r["host"] for m, r in all_urls if "/g/collect" in r["url"]
                   and not re.search(r"google-analytics\.com|analytics\.google\.com", r["host"])}
                  | {r["host"] for m, r in all_urls if re.search(r"/gtm\.js\?id=", r["url"]) and "googletagmanager.com" not in r["host"]})
    pv = Counter((h["params"].get("tid"), h["phase"]) for h in passes["A"]["ga4"] if h["params"].get("en") == "page_view")
    v["tags"] = {
        "ids": table(["Typ", "Identyfikatory"], [[k, ", ".join(sorted(s))] for k, s in sorted(ids.items())]),
        "gtm_loads": mask(", ".join(f"{k} ×{n}" for k, n in gtm_loads.items())) or "brak",
        "page_views": mask(", ".join(f"{t} ×{n}" for (t, _), n in pv.items())) or "brak",
        "sgtm": mask(", ".join(sgtm)) or "nie wykryto",
        "datadog_replay": any("/api/v2/replay" in r["url"] for _, r in all_urls),
    }

    # Warstwa danych: obserwacje jednej sesji z akceptacją, albo A przy braku C.
    layer = build_data_layer(passes)
    journey = layer["journey"]
    v["data_layer"] = {
        "mode": layer["mode"],
        "selection": {k: mask(value) if value else "nieustalone" for k, value in layer["selection"].items()},
        "journey": {"status": journey["status"], "reason": mask(journey.get("reason", "")),
                    "steps": table(["Krok", "Adres"], [[step["event"], step["url"]] for step in journey.get("steps", [])])},
        "pages": table(["Typ", "Adres"], layer["pages"]),
        "matrix": table(["Typ strony", "Zdarzenie", "Obserwacja", "dataLayer", "GA4", "Powtórzenia DL", "Duplikaty GA4"], layer["matrix"]),
        "parameters": table(["Zdarzenie", "Parametr", "Referencja", "dataLayer", "GA4", "Rozjazd DL ↔ GA4", "Waga"], layer["parameters"]),
        "custom": table(["Zdarzenie", "dataLayer", "GA4"], layer["custom"]),
    }

    # Wycieki
    leak_rows = []
    for m, p in passes.items():
        for l in p["leaks"]:
            tool = classify(l["req"]["url"])[0] or l["host"]
            proof = next((f"screenshots/{e['file']}" for e in evidence if e["mode"] == m and e["tool"] == tool), "—")
            leak_rows.append([m, l["phase"], l["t"], l["host"], l["where"], "; ".join(l["what"]), proof])
    v["leaks"] = table(["Przebieg", "Faza", "t [s]", "Host", "Gdzie", "Co", "Dowód"], leak_rows)

    # Odbiorcy
    rec = defaultdict(lambda: {"cnt": Counter(), "data": set(), "active": False, "identifiers": False})
    for m, p in passes.items():
        leaks_by_host = defaultdict(set)
        for l in p["leaks"]:
            leaks_by_host[l["host"]] |= {w.split(" (")[0].split(" ")[0] for w in l["what"]}
        for r in p["requests"]:
            if base_domain(r["host"]) == base_domain(site_host):
                continue
            e = rec[r["host"]]
            e["cnt"][m] += 1
            _, _, category = classify(r["url"])
            if (m, r["phase"]) in (("A", "przed"), ("B", "po")) and (category in TRACKING or r.get("type") in {"xhr", "fetch", "ping", "beacon"}):
                e["active"] = True
            body = r["post_body"] or ""
            fields = dict(parse_qsl(urlsplit(r["url"]).query)) | dict(parse_qsl(body)) | dict(parse_qsl(urlsplit(r["referer"] or "").query))
            id_keys = ("cid", "sid", "uid", "client_id", "user_id", "device_id", "session_id", "visitor_id", "clientid", "userid", "gclid", "fbp", "fbc")
            json_id = re.search(r'"(?:' + "|".join(id_keys) + r')"\s*:\s*(?:"[^"\s]+"|\d+)', body, re.I)
            if any(value for key, value in fields.items() if key.lower() in id_keys) or json_id:
                e["identifiers"] = True
                e["data"].add("identyfikatory")
            if r["referer"] and site_host in r["referer"]:
                e["data"].add("Referer ze stroną")
            if site_host in unquote(r["url"].split("?", 1)[-1] if "?" in r["url"] else "") or site_host in (r["post_body"] or ""):
                e["data"].add("URL strony w parametrach/body")
            if "/g/collect" in r["url"] and fields.keys() & {"cid", "sid"}:
                e["data"].add("cid/sid (identyfikatory GA)")
            e["data"] |= {f"⚠ {x}" for x in leaks_by_host[r["host"]]}
    rec_rows = []
    omitted = 0
    for host, e in sorted(rec.items(), key=lambda kv: -sum(kv[1]["cnt"].values())):
        if not (e["active"] or e["identifiers"] or any(d.startswith("⚠") for d in e["data"])):
            omitted += 1
            continue
        tool, company, _ = classify("https://" + host + "/")
        if not tool:
            tool, company, _ = classify(next(r["url"] for p in passes.values() for r in p["requests"] if r["host"] == host))
        rec_rows.append([host, f"{company or '?'} / {tool or '?'}", *[e["cnt"].get(m, 0) if m in passes else "—" for m in "ABC"],
                         ", ".join(sorted(e["data"])) or "ruch przed decyzją / po odmowie"])
    v["recipients"] = table(["Host", "Firma / narzędzie", "A", "B", "C", "Jakie dane"], rec_rows)
    v["recipients"]["omitted"] = omitted

    # Ciasteczka
    ck = {}
    for m, p in passes.items():
        for c in p["cookies"]:
            key = (c["name"], c["domain"])
            ck.setdefault(key, {"c": c, "modes": set()})["modes"].add(m)
    ck_rows = [[n, d, expiry(e["c"], now), cookie_tool(n), *[("✔" if m in e["modes"] else "—") if m in passes else "n/d" for m in "AB"]]
               for (n, d), e in sorted(ck.items()) if e["modes"] & {"A", "B"}]
    accepted = Counter(cookie_tool(n) for (n, _), e in ck.items() if "C" in e["modes"])
    accepted_only = Counter(cookie_tool(n) for (n, _), e in ck.items() if e["modes"] == {"C"})
    v["cookies"] = {
        "table": table(["Nazwa", "Domena", "Ważność", "Narzędzie", "A", "B"], ck_rows),
        "accepted": table(["Narzędzie", "Ciasteczka w C", "Tylko w C"], [[name, count, accepted_only[name]] for name, count in accepted.most_common()]),
    }

    # Prywatność
    pr = passes["A"].get("privacy") or {"links": [], "checked": [], "page_mentions_administrator": False}
    v["privacy"] = {
        "links": len(pr["links"]),
        "page_mentions_administrator": pr["page_mentions_administrator"],
        "checked": table(["Dokument", "HTTP", "Wzmianka o administratorze"],
                         [[c["href"], c["status"], c["mentions_administrator"]] for c in pr["checked"]]),
    }

    nets = {m: p["net"] for m, p in passes.items() if p.get("net")}
    if nets:
        net = summary(nets, lambda u: classify(u)[0])
        v["network"] = {
            "counts": net["counts"], "first_total": net["first_total"], "replay": net["replay"],
            "first": table(["s", "narzędzie", "domena", "ścieżka", "kod", "bajty"], net["first"]),
            "biggest": table(["przebieg", "faza", "domena", "ścieżka", "bajty"], net["biggest"]),
        }
    v["evidence"] = [{"file": "screenshots/00-strona.png", "title": "Strona i adres (przebieg A)"}]
    v["evidence"] += [{"file": f"screenshots/{e['file']}", "title": mask(e["title"])} for e in evidence]
    return v


def default_slug(url: str) -> str:
    """Nazwa folderu raportu z domeny, gdy nie podano --slug."""
    return (urlsplit(url).hostname or "").removeprefix("www.")


def main():
    ap = argparse.ArgumentParser(description="Audyt analityki i prywatności strony WWW z ograniczoną ścieżką koszyka")
    ap.add_argument("url", nargs="?", help="adres strony (przy rebuildzie odczytywany z raw/, jeśli pominięty)")
    ap.add_argument("--slug", help="nazwa w ścieżce raportu; domyślnie domena z adresu")
    ap.add_argument("--mask", action="append", default=[], help="tekst do zamaskowania (imię, e-mail); można powtarzać")
    ap.add_argument("--rebuild", action="store_true", help="zbuduj raport z istniejącego raw/ bez wczytywania strony")
    ap.add_argument("--extra-url", action="append", default=[],
                    help="kolejna strona w tym samym przebiegu, np. kategoria/produkt (walidacja e-commerce); można powtarzać")
    ap.add_argument("--headed", action="store_true", help="pokaż okno przeglądarki")
    args = ap.parse_args()

    # Sekrety tylko z głównego URL (adresy --extra-url to publiczne strony sklepu, slug produktu to nie token).
    if not args.rebuild and not args.url:
        ap.error("Podaj URL audytowanej strony")
    if args.url and "://" not in args.url:
        args.url = "https://" + args.url
    args.slug = args.slug or default_slug(args.url or "")
    if not re.fullmatch(r"[\w.-]+", args.slug) or args.slug in (".", ".."):
        ap.error("Slug może zawierać tylko litery, cyfry, kropki, myślniki i podkreślenia")
    secrets = find_secrets(args.url, args.mask) if args.url else args.mask
    if args.rebuild:  # najnowszy istniejący audyt tej firmy, niezależnie od dzisiejszej daty
        found = sorted(p for p in REPORTS.glob(f"????-??-??-{args.slug}") if (p / "raw" / "A" / "pass.json").is_file())
        if not found:
            raise SystemExit(f"Brak audytu dla slug „{args.slug}” w reports/")
        out = found[-1]
        saved = out / "raw" / "secrets.json"  # --mask z przechwycenia działa też przy rebuildzie
        passes = load_passes(out)
        if not args.url:
            first = passes["A"]["requests"]
            args.url = first[0]["url"] if first else passes["A"]["final_url"]
        # Tokeny także z adresów faktycznie wczytanych (pierwsze żądanie przebiegu i final_url) — rebuild z innym URL-em
        # albo bez secrets.json nie może zdjąć maskowania w raporcie.
        seen = [u for p in passes.values() for u in (p["requests"][0]["url"] if p["requests"] else None, p["final_url"]) if u]
        secrets = sorted(set(secrets).union(json.loads(saved.read_text()) if saved.exists() else [],
                                            *(find_secrets(u, []) for u in seen)), key=len, reverse=True)
        saved.write_text(json.dumps(secrets, ensure_ascii=False))
    else:
        out = REPORTS / f"{dt.date.today().isoformat()}-{args.slug}"
        shutil.rmtree(out / "raw", ignore_errors=True)  # bez resztek B/C z wcześniejszego przebiegu tego dnia
        (out / "raw").mkdir(parents=True)
        (out / "raw" / "secrets.json").write_text(json.dumps(secrets, ensure_ascii=False))
        passes = capture(args.url, out, secrets, args.headed, args.extra_url)

    site_host = urlsplit(passes["A"]["final_url"]).hostname
    for p in passes.values():  # liczone raz na przebieg, używane w planszach i raporcie
        p["ga4"] = ga4_hits(p["requests"])
        p["leaks"] = leak_hits(p["requests"], site_host, secrets)
    for m, p in passes.items():
        p["net"] = har_rows(out / "raw" / m / "network.har", m, p["requests"])
    write_network(out, {m: p["net"] for m, p in passes.items()}, make_masker(secrets))
    evidence = select_evidence(passes, out)
    render_evidence(evidence, passes, args.url, out, make_masker(secrets))
    report = build_report(args.url, args.slug, out.name[:10], passes, secrets, evidence)
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    render_report(out, make_masker(secrets))
    print(f"Gotowe: {out / 'report.html'}")


def load_passes(out: Path) -> dict:
    passes = {}
    for d in sorted(d for d in (out / "raw").iterdir() if (d / "pass.json").exists()):  # pomija .DS_Store itp.
        p = json.loads((d / "pass.json").read_text())
        for name in ("requests", "cookies", "storage", "datalayer"):
            p[name] = json.loads((d / f"{name}.json").read_text())
        consent_path = d / "consent.json"
        p["consent"] = json.loads(consent_path.read_text()) if consent_path.exists() else {}
        p["requests"] = [r for r in p["requests"] if r["url"].startswith("http")]
        passes[d.name] = p
    return passes


def capture(url: str, out: Path, secrets: list[str], headed: bool, extra_urls: list[str]) -> dict:
    passes = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not headed)
        print("Przebieg A: bez interakcji")
        passes["A"] = run_pass(browser, url, "A", out, secrets, extra_urls, headed=headed)
        for mode, kind in (("B", "reject"), ("C", "accept")):
            if passes["A"]["buttons"][kind]:
                print(f"Przebieg {mode}: klik „{kind}”")
                chosen = extra_urls or [u for u in passes["A"]["selection"].values() if u and u != passes["A"]["final_url"]]
                res = run_pass(browser, url, mode, out, secrets, chosen, passes["A"]["selection"], headed)
                if res["click"]:
                    passes[mode] = res
                else:  # przycisk nie pojawił się w tym przebiegu — nie udajemy „po odrzuceniu/akceptacji”
                    print(f"  ! przebieg {mode} pominięty: nie potwierdzono decyzji")
                    shutil.rmtree(out / "raw" / mode, ignore_errors=True)
            else:
                print(f"Przebieg {mode}: pominięty (brak przycisku „{kind}”)")
        browser.close()
    return passes


if __name__ == "__main__":
    main()
