"""
M&S Turkey "all products" listing: https://www.marksandspencer.com.tr/tum-urunler/ -- the one place the
03:00 new-products job (run_new_products.py) finds M&S products since 2026-12-14. Owner: "here are all
products in MS ... use this url for MS". Before, the job walked the M&S site sections of each planned
category (category_inventory.json / category_priority.csv): 67 minutes a night, wandering into unrelated
sections, and it found almost nothing, because every product of those sections was already in
product_urls.txt.

A listing page holds 40 product cards (?page=N; the first page says "<N> ürün", 9,438 on 2026-12-14).
Each card carries what the plan needs without opening the product: the page url, the parent SKU
(data-sku), the M&S article code (data-base-code), colour, name, price (the sale price when on sale) and
the sizes, the ones in stock marked "-selectable". So the job reads the listing first (cheap) and opens
only the products it will add.

Read-only toward M&S. parse_page() is pure; scan() takes the page fetcher, sleep and clock as arguments.
"""
import html as html_lib
import random
import re
import time
from urllib.parse import urljoin

ALL_PRODUCTS_URL = "https://www.marksandspencer.com.tr/tum-urunler/"
BASE_URL = "https://www.marksandspencer.com.tr/"
PER_PAGE = 40
MAX_PAGES = 400          # 236 pages on 2026-12-14; a safety stop, not the normal end
PAUSE_S = (1.0, 2.0)     # between pages, like crawler.discover_category_products
FAILS_IN_A_ROW_STOP = 3  # this many unreadable pages in a row -> the scan stops (what was read is kept)

_CARD_START = re.compile(r'class="js-product-wrapper product-item"')   # the card's <div ... > attributes follow
_ATTR = {k: re.compile(rf'\b{k}="([^"]*)"') for k in ("data-sku", "data-base-code", "data-color", "data-url")}
_NAME = re.compile(r'<a class="product-item__name[^"]*"[^>]*>(.*?)</a>', re.S)
_PRICE = re.compile(r'<pz-price([^>]*)>\s*([\d.,]+)\s*</pz-price>')
_SIZE = re.compile(r'<div class="([^"]*)product-item__quick-list-wrapper-item js-product-quick-list-item"'
                   r'[^>]*>\s*<p[^>]*>([^<]*)</p>')
_TOTAL = re.compile(r'(\d[\d.]*)\s*ürün\b')
_TAGGED_DIV = re.compile(r'<div\b[^>]*>.*?</div>', re.S)
_TAG = re.compile(r'<[^>]+>')


def page_url(page):
    return ALL_PRODUCTS_URL if page <= 1 else f"{ALL_PRODUCTS_URL}?page={page}"


def _price(text):
    try:
        return float(text.replace(",", ""))
    except ValueError:
        return None


def _name(card):
    m = _NAME.search(card)
    if not m:
        return ""
    inner = _TAGGED_DIV.sub(" ", m.group(1))          # the "%32" discount badge sits inside the link
    return " ".join(html_lib.unescape(_TAG.sub(" ", inner)).split())


def parse_card(card):
    """One card's HTML (from its class="js-product-wrapper product-item" on) -> dict or None:
    {url, sku, article, colour, name, price, sizes: [(label, in_stock)], offers (in-stock sizes)}."""
    head = card[:card.find(">") + 1]
    attrs = {k: (rx.search(head).group(1) if rx.search(head) else "") for k, rx in _ATTR.items()}
    if not attrs["data-url"]:
        return None
    prices = _PRICE.findall(card)
    sale = [_price(p) for cls, p in prices if "-on-sale" in cls]
    first = [_price(p) for _cls, p in prices[:1]]
    price = next((p for p in sale + first if p), None)
    sizes = [(" ".join(html_lib.unescape(label).split()), "-selectable" in cls) for cls, label in _SIZE.findall(card)]
    return {"url": urljoin(BASE_URL, attrs["data-url"]), "sku": attrs["data-sku"],
            "article": attrs["data-base-code"].strip(), "colour": html_lib.unescape(attrs["data-color"]),
            "name": _name(card), "price": price, "sizes": sizes, "offers": sum(1 for _l, ok in sizes if ok)}


def parse_page(text):
    """A listing page -> (cards in page order, products on the site or None). Pure."""
    starts = [m.start() for m in _CARD_START.finditer(text or "")]
    cards = []
    for s, e in zip(starts, starts[1:] + [len(text)]):
        c = parse_card(text[s:e])
        if c:
            cards.append(c)
    m = _TOTAL.search(text or "")
    total = int(m.group(1).replace(".", "")) if m else None
    return cards, total


def scan(get, log=print, max_pages=MAX_PAGES, deadline=None, clock=time.monotonic, sleep=time.sleep,
         pause=PAUSE_S):
    """Reads the all-products listing page by page. get(url) -> page text (raises on failure).
    -> (cards in site order, each url once; stats {pages_read, pages_failed, products_on_site,
    total_pages, complete, stopped}). Stops after the last page (from "<N> ürün"), at an empty page,
    after FAILS_IN_A_ROW_STOP unreadable pages in a row, or once clock() reaches `deadline`.
    A failed page is tried once more after 5 s. Never raises for a page error."""
    cards, seen = [], set()
    stats = {"pages_read": 0, "pages_failed": 0, "products_on_site": None, "total_pages": None,
             "complete": False, "stopped": None}
    fails = 0
    page = 1
    while page <= max_pages:
        if stats["total_pages"] and page > stats["total_pages"]:
            stats["complete"] = True
            break
        if deadline is not None and clock() >= deadline:
            stats["stopped"] = "time limit"
            break
        text, err = None, None
        for attempt in (1, 2):
            try:
                text = get(page_url(page))
                break
            except Exception as e:
                err = e
                if attempt == 1:
                    sleep(5)
        if text is None:
            stats["pages_failed"] += 1
            fails += 1
            log(f"  ! M&S all products page {page} unreadable: {str(err)[:160]}")
            if fails >= FAILS_IN_A_ROW_STOP:
                stats["stopped"] = f"{fails} pages in a row unreadable"
                break
            page += 1
            continue
        fails = 0
        found, total = parse_page(text)
        stats["pages_read"] += 1
        if total and not stats["products_on_site"]:
            stats["products_on_site"] = total
            stats["total_pages"] = -(-total // PER_PAGE)
        if not found:
            stats["complete"] = True    # past the last page
            break
        for c in found:
            if c["url"] not in seen:
                seen.add(c["url"])
                cards.append(c)
        if page % 25 == 0:
            log(f"  M&S all products: page {page}/{stats['total_pages'] or '?'}, {len(cards)} product(s) so far")
        page += 1
        if pause:
            sleep(random.uniform(*pause))
    else:
        stats["stopped"] = f"page limit {max_pages}"
    return cards, stats


class OzonTokens(set):
    """The article codes / SKUs on Ozon (a plain set, as before) plus `colours`: the offers' colours per
    T-code (colour_on_ozon.ColourIndex), so on_ozon() can answer per colour. `colours` None = T-code level."""
    colours = None


def ozon_tokens(offer_ids):
    """Article codes / SKUs of the M&S offers on Ozon (any prefix, archived ones too):
    product_rules.live_ms_tokens(), plus each token without its trailing colour letters
    (T61004006B -> T61004006), because a card's article code sometimes has none.
    Owner 2026-12-22: the result also carries the offers' colours per T-code (`colours`), built from the same
    offer ids, every offer family counted as live (the stricter reading; see with_colours)."""
    import product_rules as pr
    tokens = pr.live_ms_tokens(offer_ids)
    out = OzonTokens(tokens | {re.sub(r"[A-Z]+$", "", t) for t in tokens if re.search(r"\d[A-Z]+$", t)})
    return with_colours(out, offer_ids)


def with_colours(tokens, offer_ids, live_ids=None, known=None):
    """The tokens with the offers' colours per T-code (colour_on_ozon.ColourIndex) built from offer_ids;
    live_ids (the non-archived ones, when the caller has them) tells which offer families are live; known =
    extra M&S colour names on top of the saved ones. Tokens that are not an OzonTokens (a plain set) come back
    unchanged = the T-code-level answer; a problem leaves `colours` None. Never raises."""
    try:
        if isinstance(tokens, OzonTokens):
            import colour_on_ozon as co
            tokens.colours = None
            tokens.colours = co.ColourIndex(offer_ids, live_ids, co.load_known() | {
                t for t in (co.colour_token(c) for c in known or ()) if t})
    except Exception:
        pass
    return tokens


def ozon_verdict(card, tokens):
    """-> (on_ozon, reason) of a card / list entry / candidate (colour_on_ozon.ms_verdict). Per colour when the
    tokens carry the offers' colours, else the T-code-level answer. A candidate judged a new colour when the
    list was read (`new_colour`) is only put back on Ozon by its own colour or SKU. Never raises."""
    import colour_on_ozon as co
    return co.ms_verdict(card.get("article"), card.get("sku"), card.get("colour"),
                         getattr(tokens, "colours", None), tokens, strict=not card.get("new_colour"))


def on_ozon(card, tokens):
    """True when THIS COLOUR of the product is on Ozon (colour_on_ozon.RULE_TEXT, owner 2026-12-22); before,
    any offer of the T-code was enough, so colours that were never listed were never offered."""
    return ozon_verdict(card, tokens)[0]


def _label(label_for_name, name, url):
    """label_for_name(name, url) when it takes the page address (kids are told by it too), else (name)."""
    try:
        return label_for_name(name, url)
    except TypeError:
        return label_for_name(name)


def candidates(cards, tokens, label_for_name):
    """Cards -> (plan candidates in site order, skip counts). A candidate is an M&S product with a
    category we list (label_for_name), whose own colour is not on Ozon (owner 2026-12-22), with an in-stock size. The price
    limits and the priorities are applied later by product_rules.build_plan, so 'never' categories
    still show their numbers in the app."""
    out, skips = [], {}

    def skip(why):
        skips[why] = skips.get(why, 0) + 1

    try:
        tokens.colours.learn(c.get("colour") for c in cards)     # the colour names of this read are M&S names
    except Exception:
        pass
    for c in cards:
        on, why = ozon_verdict(c, tokens)
        if on:
            skip("already on Ozon")
            continue
        label = _label(label_for_name, c["name"], c.get("url")) if c.get("name") else None
        if not label:
            skip("category not mapped")
            continue
        if c["offers"] <= 0:
            skip("no size in stock")
            continue
        out.append({"brand": "M&S", "key": c["url"], "url": c["url"], "article": c["article"], "sku": c["sku"],
                    "name": c["name"], "label": label, "cost_try": c["price"], "offers": c["offers"]}
                   | new_colour_keys(c, why))
    return out, skips


def new_colour_keys(card, reason):
    """The extra keys of a candidate that is a new colour of a product already on Ozon ({} for any other):
    its colour and `new_colour`, so later checks (product_rules.load_candidates) keep judging it per colour."""
    import colour_on_ozon as co
    return {"colour": card.get("colour"), "new_colour": True} if reason == co.NEW_COLOUR else {}
