"""
Read-only access to Oysho Turkey (www.oysho.com/tr), owner 2026-12-22: "we continue with Oysho ... daily product add,
stock update, price management, campaigns all same".

Oysho is an Inditex shop. A plain HTTP request gets a 2 KB JavaScript shell, so this opens the shop's home page in a
headless Chrome (the installed Chrome, Playwright's own browser is not installed) and calls the shop's own JSON API
("itxrest") with a same-origin fetch from inside that page, the way the page itself does:

    with OyshoBrowser() as oy:
        tree = oy.category_tree()
        ids = oy.category_product_ids(1010211502)
        products = oy.products(1010211502, ids)

Never the H&M Chrome (port 9333, hm_chrome_profile): its own throwaway browser context, nothing saved.

Pace and blocks (the H&M lessons): every request waits PAUSE_S (2-3.5 s) after the previous one; an HTTP 403 or 429
raises OyshoBlocked at once (no retry: a blocked site gets no second request) and the caller stops reading Oysho for
the run. Other errors (status 0, 5xx) are retried once after 10 s.

Product data (productsArray, one entry per product = one style in every colour):
  - prices in kuruş (179000 = 1,790.00 TL), per size; `oldPrice` = the crossed-out price, else None;
  - a size's availability is `visibilityValue`: SHOW = in stock, SOLD_OUT / COMING_SOON = not
    (`isBuyable` is True for sold-out sizes too: never use it);
  - `detail.colors[]`: colour id (3 digits, part of the article), name, sizes, composition, care;
  - photos: `detail.xmedia[]` per colour code, `medias[].extraInfo.deliveryUrl` (static.oysho.net; Ozon's downloader
    is refused there, so new_products copies them to our media host);
  - article = displayReference "7593/896" + colour id "800" -> "7593896800" (the offer_id's middle part).
"""
import json
import random
import re
import time

STORE_ID = 64009621
CATALOG_ID = 60361115
LANGUAGE_ID = -43
HOME = "https://www.oysho.com/tr/"
API = f"/itxrest/3/catalog/store/{STORE_ID}/{CATALOG_ID}"
API2 = f"/itxrest/2/catalog/store/{STORE_ID}/{CATALOG_ID}"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
# Without a desktop Chrome user agent the Inditex pages did not render (Bershka, 2026-12-22)
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0.0.0 Safari/537.36")
PAUSE_S = (2.0, 3.5)
HOME_WAIT_S = 8
BATCH = 30                 # product ids per productsArray call
BLOCK_STATUSES = (403, 429)
IN_STOCK = "SHOW"
STATIC_HOST = "static.oysho.net"

JS_FETCH = """async u => {
  try {
    const r = await fetch(u, {headers: {'Accept': 'application/json'}, credentials: 'include'});
    return [r.status, await r.text()];
  } catch (e) { return [0, String(e)]; }
}"""


class OyshoError(RuntimeError):
    pass


class OyshoBlocked(OyshoError):
    def __init__(self, status, path):
        super().__init__(f"Oysho answered HTTP {status} on {path} (blocked)")
        self.status = status


class OyshoBrowser:
    """Headless Chrome on the Oysho home page; get(path) = same-origin fetch of the shop's JSON API."""

    def __init__(self, log=print, pause_s=PAUSE_S, headless=True):
        self.log = log
        self.pause_s = pause_s
        self.headless = headless
        self.requests = 0
        self._last = 0.0
        self._pw = self._browser = self.page = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.launch(headless=self.headless, executable_path=CHROME)
            ctx = self._browser.new_context(locale="tr-TR", viewport={"width": 1400, "height": 900},
                                            user_agent=USER_AGENT)
            self.page = ctx.new_page()
            resp = self.page.goto(HOME, wait_until="domcontentloaded", timeout=60000)
            status = resp.status if resp else 0
            if status in BLOCK_STATUSES:
                raise OyshoBlocked(status, HOME)
            self.page.wait_for_timeout(HOME_WAIT_S * 1000)
            self._last = time.monotonic()
            self.log(f"Oysho: home page HTTP {status}")
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc):
        for closer in (lambda: self._browser and self._browser.close(), lambda: self._pw and self._pw.stop()):
            try:
                closer()
            except Exception:
                pass
        self._browser = self._pw = self.page = None
        return False

    def _wait(self):
        lo, hi = self.pause_s
        gap = random.uniform(lo, hi) - (time.monotonic() - self._last)
        if gap > 0:
            time.sleep(gap)

    def get(self, path):
        """-> parsed JSON of a same-origin GET. OyshoBlocked on 403/429; OyshoError after one retry otherwise."""
        last = None
        for attempt in range(2):
            self._wait()
            status, text = self.page.evaluate(JS_FETCH, path)
            self._last = time.monotonic()
            self.requests += 1
            if status in BLOCK_STATUSES:
                raise OyshoBlocked(status, path)
            if status == 200:
                try:
                    return json.loads(text)
                except ValueError as e:
                    last = f"HTTP 200, not JSON ({e})"
            elif status == 404:
                raise OyshoError(f"HTTP 404 on {path}")
            else:
                last = f"HTTP {status}: {str(text)[:150]}"
            if attempt == 0:
                time.sleep(10)
        raise OyshoError(f"{path}: {last}")

    # --- API calls --------------------------------------------------------------------------------------------

    def category_tree(self):
        return self.get(f"{API2}/category?languageId={LANGUAGE_ID}&typeCatalog=1&appId=1").get("categories") or []

    def category_product_ids(self, category_id):
        d = self.get(f"{API}/category/{category_id}/product?showProducts=false&priceFilter=true&showNoStock=false"
                     f"&appId=1&languageId={LANGUAGE_ID}&locale=tr_TR")
        return [int(i) for i in (d.get("sortedProductIds") or d.get("productIds") or [])]

    def products(self, category_id, ids, batch=BATCH):
        """-> productsArray entries for ids (batches of `batch`)."""
        out = []
        ids = list(dict.fromkeys(int(i) for i in ids))
        for i in range(0, len(ids), batch):
            part = ",".join(str(x) for x in ids[i:i + batch])
            d = self.get(f"{API}/productsArray?categoryId={category_id}&productIds={part}&appId=1"
                         f"&languageId={LANGUAGE_ID}&locale=tr_TR")
            out += d.get("products") or []
        return out


# --- pure helpers (no browser) ---------------------------------------------------------------------------------

def walk_tree(categories, path=()):
    """Yields (category, path names) for every node of category_tree()."""
    for c in categories or []:
        p = path + (c.get("name") or "",)
        yield c, p
        yield from walk_tree(c.get("subcategories") or [], p)


def clean(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def article_of(display_reference, colour_id):
    """'7593/896' + '800' -> '7593896800' (digits only)."""
    return re.sub(r"\D", "", str(display_reference or "")) + re.sub(r"\D", "", str(colour_id or ""))


def kurus_to_try(v):
    try:
        return round(int(str(v)) / 100.0, 2)
    except (TypeError, ValueError):
        return None


def _summary(entry):
    """The product summary that carries `detail` (a bundle's first summary, else the entry itself)."""
    for s in entry.get("bundleProductSummaries") or []:
        if isinstance(s.get("detail"), dict):
            return s
    return entry


def photos_of(detail, colour_id, limit=10):
    out = []
    for xm in detail.get("xmedia") or []:
        if str(xm.get("colorCode")) != str(colour_id):
            continue
        for item in xm.get("xmediaItems") or []:
            for m in item.get("medias") or []:
                info = m.get("extraInfo") or {}
                u = info.get("deliveryUrl") or m.get("url") or ""
                if u.startswith("https://") and re.search(r"\.(jpe?g|png|webp)(\?|$)", u, re.I) and u not in out:
                    out.append(u)
    # The shop's main shots first: the "-o1".."-o11" / "-r" / "-x1" suffixes keep the site order; videos are left out
    return out[:limit]


def composition_text(colour):
    parts = []
    cd = colour.get("compositionDetail") or {}
    for part in cd.get("parts") or []:
        comps = ", ".join(f"%{str(c.get('percentage') or '').rstrip('%')} {c.get('material')}"
                          for c in part.get("components") or [] if c.get("material"))
        if comps:
            label = clean(part.get("description"))
            parts.append(f"{label}: {comps}" if label and len(cd.get('parts') or []) > 1 else comps)
    if parts:
        return "; ".join(parts)
    for part in colour.get("composition") or []:
        comps = ", ".join(f"%{c.get('percentage')} {c.get('name')}" for c in part.get("composition") or []
                          if c.get("name"))
        if comps:
            parts.append(comps)
    return "; ".join(parts)


def colour_records(entry):
    """productsArray entry -> one record per colour (= one Ozon product page):
    {product_id, article, display_reference, colour_id, colour, name, name_en, family, subfamily, product_type,
     sizes [{label, in_stock, price_try, old_price_try, sku}], price_try (lowest in-stock), old_price_try,
     photos, description, composition, care, attributes, url}. Never raises: a broken entry gives []."""
    try:
        s = _summary(entry)
        detail = s.get("detail") or {}
        fam = (detail.get("familyInfo") or {}).get("familyName") or entry.get("familyName")
        out = []
        for c in detail.get("colors") or []:
            sizes = []
            for z in c.get("sizes") or []:
                sizes.append({"label": clean(z.get("name")), "in_stock": z.get("visibilityValue") == IN_STOCK,
                              "price_try": kurus_to_try(z.get("price")), "old_price_try": kurus_to_try(z.get("oldPrice")),
                              "sku": z.get("sku")})
            live = [z for z in sizes if z["in_stock"] and z["price_try"]]
            price = min((z["price_try"] for z in live), default=None)
            old = max((z["old_price_try"] or 0 for z in live), default=0) or None
            care = [clean(x.get("description")) for x in detail.get("care") or c.get("care") or [] if x.get("description")]
            attrs = {}
            for a in entry.get("attributes") or []:
                if a.get("type") in ("XCATFILTER", "XTYPEFILTER", "XESTFILTER", "XCALFILTER") and a.get("value"):
                    attrs.setdefault(a["type"], []).append(clean(a["value"]))
            url = ""
            if entry.get("productUrl"):
                url = f"https://www.oysho.com/tr/{entry['productUrl']}"
                url += ("&" if "?" in url else "?") + f"colorId={c.get('id')}"
            out.append({
                "product_id": entry.get("id"), "article": article_of(detail.get("displayReference"), c.get("id")),
                "display_reference": detail.get("displayReference"), "colour_id": str(c.get("id")),
                "colour": clean(c.get("name")), "name": clean(entry.get("name")), "name_en": clean(entry.get("nameEn")),
                "family": clean(fam), "subfamily": clean((detail.get("subfamilyInfo") or {}).get("subFamilyName")),
                "product_type": entry.get("productType"), "sizes": sizes, "price_try": price, "old_price_try": old,
                "photos": photos_of(detail, c.get("id")),
                "description": clean(detail.get("longDescription") or detail.get("description")),
                "composition": composition_text(c), "care": care,
                "attributes": {k: ", ".join(v) for k, v in attrs.items()}, "url": url,
            })
        return out
    except Exception:
        return []
