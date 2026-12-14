import json
import re
import sys
import time
import random
from html import unescape

import cloudscraper
import pandas as pd

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

URLS_FILE = "product_urls.txt"
CATEGORY_URLS_FILE = "category_urls.txt"
CATEGORY_LOG_FILE = "category_processed_log.txt"
OUTPUT_FILE = "products.csv"
LOG_FILE = "processed_log.txt"
FAILED_FILE = "failed_urls.txt"

# Product detail pages end in a long numeric M&S SKU, e.g. ".../kadin-...-10000001379295/"
PRODUCT_LINK_RE = re.compile(r'href="(/[^"]*\d{9,}[^"]*/)"')

JSONLD_RE = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.DOTALL)

# Size variants are rendered as custom <pz-variant-option> elements inside the
# key="integration_size" block, one per size, each carrying its own SKU/stock/label.
SIZE_BLOCK_RE = re.compile(
    r'<pz-variant\s+(?:class="[^"]*"\s+)?key="integration_size".*?</pz-variant>', re.DOTALL
)
SIZE_OPTION_RE = re.compile(r'<pz-variant-option\b(.*?)>(.*?)</pz-variant-option>', re.DOTALL)
ATTR_RE = re.compile(r'''(\w[\w-]*)=["']([^"']*)["']''')

# The M&S global article code (e.g. "T81006849L") — shared across all color/size
# variants of the same product — lives in the size-guide widget's data attribute.
# This is what the business uses as "the product code", distinct from the Turkish
# site's own numeric SKU (e.g. "10000001457042").
MS_ARTICLE_CODE_RE = re.compile(r'data-unique-product-id="([^"]+)"')

# Fallbacks when a page lacks data-unique-product-id (2026-12-02..12-08: ~510 pages lost it and
# their offers were zeroed as "wrong URL"). (2) the inline script's productBaseCode: "T53001347U",
# key quoted or not, value in single or double quotes; (3) the brand line under the title,
# <div class="product-info__brand"><span>Per Una | T53001347U</span></div>, code after the last '|'.
# window.SOPHI_PDP_ITEM_ID is never read: it carries a 2-character colour suffix.
PRODUCT_BASE_CODE_RE = re.compile(r'''["']?\bproductBaseCode\b["']?\s*:\s*(["'])([^"'\n]*)\1''')
BRAND_LINE_RE = re.compile(
    r'''class=["'][^"']*product-info__brand[^"']*["'][^>]*>\s*<span\b[^>]*>(.*?)</span>''',
    re.DOTALL,
)
TAG_RE = re.compile(r"<[^>]+>")
# A fallback code must look like an M&S T-code, the same shape as
# ozon_mapping.ARTICLE_CODE_IN_OFFER_ID_RE: a garbage code would turn an unverifiable page into a
# "wrong URL" page and zero its offers.
ARTICLE_CODE_SHAPE_RE = re.compile(r"T\d{5,9}[A-Z]{0,2}")

# Page facts (task #396): the texts under the size picker, which the JSON-LD doesn't carry.
#   <pz-expandable title="Ürün Açıklaması" ...> the description paragraph </pz-expandable>
#   <div class="product-info__description"> the same paragraph (used when the block is missing)
#   <pz-expandable title="Ürün Detayı" ...> boxes of lines: detail bullets ("Normal kesim<br>Bisiklet yaka"),
#       "<name> - <sku>", the composition ("%100 merino kuzu yünü") and the care lines ("40°C'de yıkayınız")
EXPANDABLE_RE = re.compile(r"<pz-expandable\b([^>]*)>(.*?)</pz-expandable>", re.DOTALL | re.IGNORECASE)
TITLE_ATTR_RE = re.compile(r'''\btitle\s*=\s*(["'])(.*?)\1''', re.DOTALL)
DESCRIPTION_DIV_RE = re.compile(
    r'''<div\b[^>]*\bclass=["'](?:[^"']*\s)?product-info__description(?:\s[^"']*)?["'][^>]*>(.*?)</div>''',
    re.DOTALL | re.IGNORECASE,
)
LINE_BREAK_RE = re.compile(r"<br\s*/?>|</?(?:p|li|div|ul|ol)\b[^>]*>", re.IGNORECASE)
LI_RE = re.compile(r"<li\b[^>]*>(.*?)</li>", re.DOTALL | re.IGNORECASE)
SKU_LINE_RE = re.compile(r"^.+\s[-–]\s*\d{6,}$")          # "Detaylı Kadın Tailored Ceket - 10000001435191"
PERCENT_LINE_RE = re.compile(r"%\s*\d|\d\s*%")
CARE_WORD_RE = re.compile(r"yıka|yika|ütü|kurut|ağart|temizle|°\s*c", re.IGNORECASE)
PAGE_DESC_TITLE = "Ürün Açıklaması"
PAGE_DETAILS_TITLE = "Ürün Detayı"
PAGE_FACTS_MAX_STR = 1000
PAGE_FACTS_MAX_LINES = 25

scraper = cloudscraper.create_scraper()


def find_product_jsonld(html):
    """The page can carry multiple JSON-LD blocks (breadcrumbs, website, product).
    Pick the one with @type == Product."""
    for block in JSONLD_RE.findall(html):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("@type") == "Product":
                    return item
        elif isinstance(data, dict) and data.get("@type") == "Product":
            return data
    return None


def extract_size_variants(html):
    """Returns a list of {sku, size_value, size_label, stock, in_stock} per size option."""
    block_match = SIZE_BLOCK_RE.search(html)
    if not block_match:
        return []

    variants = []
    for attrs_str, _inner in SIZE_OPTION_RE.findall(block_match.group(0)):
        attrs = dict(ATTR_RE.findall(attrs_str))
        if not attrs.get("data-sku"):
            continue
        stock = attrs.get("data-stock")
        variants.append({
            "variant_sku": attrs.get("data-sku"),
            "size_value": attrs.get("value"),
            "size_label": attrs.get("label"),
            "stock_count": int(stock) if stock and stock.isdigit() else None,
            "in_stock": bool(stock) and stock != "0",
        })
    return variants


def _code_shape_ok(code):
    return bool(code) and ARTICLE_CODE_SHAPE_RE.fullmatch(code) is not None


def extract_ms_article_code(page_html):
    """(code, source) for the page's M&S article code, or (None, None). Pure.
    Sources, first wins: "unique_product_id" (data-unique-product-id, as before, no shape check),
    "product_base_code" (inline productBaseCode), "brand_line" (product-info__brand span text after
    the last '|'). Fallback codes must pass the T-code shape check."""
    page_html = page_html or ""
    match = MS_ARTICLE_CODE_RE.search(page_html)
    if match:
        return match.group(1), "unique_product_id"
    for match in PRODUCT_BASE_CODE_RE.finditer(page_html):
        code = match.group(2).strip()
        if _code_shape_ok(code):
            return code, "product_base_code"
    for match in BRAND_LINE_RE.finditer(page_html):
        text = unescape(TAG_RE.sub("", match.group(1)))
        if "|" not in text:
            continue
        code = text.rsplit("|", 1)[1].strip()
        if _code_shape_ok(code):
            return code, "brand_line"
    return None, None


def _clean_text(fragment):
    """HTML fragment -> one line: tags stripped, entities unescaped, whitespace collapsed."""
    return re.sub(r"\s+", " ", unescape(TAG_RE.sub(" ", fragment or ""))).strip()


def _html_lines(fragment):
    """HTML fragment -> its non-empty text lines (split at <br>, <p>, <li>, <div> boundaries)."""
    out = []
    for part in LINE_BREAK_RE.split(fragment or ""):
        text = _clean_text(part)
        if text:
            out.append(text[:PAGE_FACTS_MAX_STR])
    return out


def _title_key(attrs):
    match = TITLE_ATTR_RE.search(attrs or "")
    return _clean_text(match.group(2)).casefold() if match else ""


def extract_page_facts(html):
    """{specs key: value} for the page texts found (task #396), only the keys found; pure, never raises.
    Keys (content_facts): MS_DESC_KEY (paragraph), MS_DETAILS_KEY (bullet lines), MS_COMPOSITION_KEY
    (the %-line(s) of the detail block, joined with ' '), MS_CARE_KEY (lines after the composition, or
    with a care word: yıka, ütü, kurut, ağart, temizle, °C). The '<name> - <sku>' line is skipped."""
    try:
        from content_facts import MS_CARE_KEY, MS_COMPOSITION_KEY, MS_DESC_KEY, MS_DETAILS_KEY
        html = html if isinstance(html, str) else ""
        desc_block, detail_block = None, None
        for attrs, inner in EXPANDABLE_RE.findall(html):
            title = _title_key(attrs)
            if title == PAGE_DESC_TITLE.casefold() and desc_block is None:
                desc_block = inner
            elif title == PAGE_DETAILS_TITLE.casefold() and detail_block is None:
                detail_block = inner
        facts = {}
        if desc_block is None:
            match = DESCRIPTION_DIV_RE.search(html)
            desc_block = match.group(1) if match else None
        if desc_block is not None:
            paragraph = " ".join(_html_lines(desc_block))[:PAGE_FACTS_MAX_STR].strip()
            if paragraph:
                facts[MS_DESC_KEY] = paragraph
        if detail_block is not None:
            li_items = {_clean_text(x) for x in LI_RE.findall(detail_block)}
            details, composition, care = [], [], []
            for line in _html_lines(detail_block):
                if SKU_LINE_RE.match(line):
                    continue
                if PERCENT_LINE_RE.search(line):
                    composition.append(line)
                elif line in li_items:
                    details.append(line)
                elif composition or CARE_WORD_RE.search(line):
                    care.append(line)
                else:
                    details.append(line)
            if details:
                facts[MS_DETAILS_KEY] = details[:PAGE_FACTS_MAX_LINES]
            if composition:
                facts[MS_COMPOSITION_KEY] = " ".join(composition)[:PAGE_FACTS_MAX_STR].strip()
            if care:
                facts[MS_CARE_KEY] = care[:PAGE_FACTS_MAX_LINES]
        return facts
    except Exception:
        return {}


def extract_product(url):
    response = scraper.get(url, timeout=20)
    response.raise_for_status()
    html = response.text

    product = find_product_jsonld(html)
    if not product:
        return None

    offer = product.get("offers", {})
    if isinstance(offer, list):
        offer = offer[0] if offer else {}
    price_spec = offer.get("priceSpecification", {})

    rating = product.get("aggregateRating", {})

    specs = {}
    for prop in product.get("additionalProperty", []) or []:
        name = prop.get("name")
        value = prop.get("value", prop.get("unitText"))
        if name:
            specs[name] = value

    # Task #396: the page texts (description paragraph, detail lines, composition, care) join specs_json.
    # This also runs in the 01:00 stock and 05:00 price jobs, so any problem leaves specs as before.
    try:
        page_facts = {k: v for k, v in extract_page_facts(html).items() if k not in specs}
        json.dumps(page_facts, ensure_ascii=False)
        specs.update(page_facts)
    except Exception:
        pass

    images = product.get("image", [])
    if isinstance(images, str):
        images = [images]

    ms_article_code, ms_article_code_source = extract_ms_article_code(html)

    base_fields = {
        "url": url,
        "parent_sku": product.get("sku"),
        "ms_article_code": ms_article_code,
        "ms_article_code_source": ms_article_code_source,
        "gtin": product.get("gtin"),
        "name": product.get("name"),
        "brand": (product.get("brand") or {}).get("name"),
        "description": product.get("description"),
        "color": specs.get("Renk"),
        "price": price_spec.get("price") or offer.get("price"),
        "currency": price_spec.get("priceCurrency") or offer.get("priceCurrency"),
        "availability": offer.get("availability"),
        "rating_value": rating.get("ratingValue"),
        "review_count": rating.get("reviewCount"),
        "image_urls": " | ".join(images),
        "specs_json": json.dumps(specs, ensure_ascii=False),
    }

    size_variants = extract_size_variants(html)
    if not size_variants:
        # No size-variant block found — still emit one row so the product isn't silently dropped.
        return [{**base_fields, "variant_sku": base_fields["parent_sku"], "size_value": None,
                  "size_label": None, "stock_count": None, "in_stock": None}]

    return [{**base_fields, **variant} for variant in size_variants]


def load_line_set(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return set(line.strip() for line in f if line.strip())
    except FileNotFoundError:
        return set()


def discover_category_products(category_url, max_pages=50):
    """Walks a category listing's ?page=N pagination and returns the set of
    absolute product detail page URLs found. Stops when a page yields nothing new."""
    from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qs, urlencode

    base = category_url.rstrip("/")
    split = urlsplit(category_url)
    query = parse_qs(split.query)

    found = set()
    for page in range(1, max_pages + 1):
        query["page"] = [str(page)]
        page_url = urlunsplit((split.scheme, split.netloc, split.path, urlencode(query, doseq=True), ""))
        try:
            resp = scraper.get(page_url, timeout=20)
            resp.raise_for_status()
        except Exception as e:
            print(f"    ! page {page} fetch error: {e}")
            break

        links = PRODUCT_LINK_RE.findall(resp.text)
        page_products = {urljoin("https://www.marksandspencer.com.tr/", link) for link in links}
        new_products = page_products - found

        print(f"    page {page}: {len(page_products)} product link(s), {len(new_products)} new")
        if not new_products and page > 1:
            break
        found |= new_products
        time.sleep(random.uniform(1.0, 2.0))

    return found


def run_category_discovery():
    all_categories = list(load_line_set(CATEGORY_URLS_FILE))
    if not all_categories:
        return

    processed_categories = load_line_set(CATEGORY_LOG_FILE)
    new_categories = [c for c in all_categories if c not in processed_categories]
    if not new_categories:
        return

    existing_product_urls = load_line_set(URLS_FILE)
    all_found = set()

    print(f"--- Category discovery: {len(new_categories)} new categor(y/ies) ---")
    for cat_url in new_categories:
        print(f"  {cat_url}")
        found = discover_category_products(cat_url)
        print(f"  -> {len(found)} product(s) found\n")
        all_found |= found
        with open(CATEGORY_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(cat_url + "\n")

    new_urls = all_found - existing_product_urls
    if new_urls:
        with open(URLS_FILE, "a", encoding="utf-8") as f:
            for url in sorted(new_urls):
                f.write(url + "\n")
        print(f"Added {len(new_urls)} new product URL(s) to {URLS_FILE}.\n")
    else:
        print("No new product URLs beyond what's already queued.\n")


def main():
    run_category_discovery()

    with open(URLS_FILE, "r", encoding="utf-8") as f:
        all_urls = [line.strip() for line in f if line.strip()]

    if not all_urls:
        return print(f"{URLS_FILE} is empty. Add one product URL per line, or a category URL to {CATEGORY_URLS_FILE}.")

    processed = load_line_set(LOG_FILE)
    urls_to_process = [u for u in all_urls if u not in processed]

    try:
        rows = pd.read_csv(OUTPUT_FILE, encoding="utf-8-sig").to_dict("records")
    except (FileNotFoundError, pd.errors.EmptyDataError):
        rows = []

    print(f"{len(all_urls)} total URLs | {len(processed)} already processed | {len(urls_to_process)} left.\n")

    if not urls_to_process:
        print("Nothing to do. Add more URLs to product_urls.txt to continue.")
        return

    try:
        for i, url in enumerate(urls_to_process, 1):
            print(f"[{i}/{len(urls_to_process)}] {url}")
            try:
                variant_rows = extract_product(url)
            except Exception as e:
                print(f"  ! Fetch error: {e}")
                variant_rows = None

            with open(LOG_FILE, "a", encoding="utf-8") as lf:
                lf.write(url + "\n")

            if variant_rows:
                rows.extend(variant_rows)
                name = variant_rows[0]["name"]
                print(f"  -> {name} | {len(variant_rows)} size variant(s)")
                for v in variant_rows:
                    stock_note = f"stock={v['stock_count']}" if v["size_value"] else ""
                    print(f"       {v['size_label'] or '(no size)'} | sku={v['variant_sku']} {stock_note}")
            else:
                print("  -> No product data found (no matching JSON-LD block).")
                with open(FAILED_FILE, "a", encoding="utf-8") as ff:
                    ff.write(url + "\n")

            if rows:
                pd.DataFrame(rows).drop_duplicates(subset=["url", "variant_sku"], keep="last").to_csv(
                    OUTPUT_FILE, index=False, encoding="utf-8-sig"
                )

            time.sleep(random.uniform(1.0, 2.0))

    except KeyboardInterrupt:
        print("\nPaused. Progress saved — re-run to resume.")
        sys.exit(0)

    print("\nDone.")


if __name__ == "__main__":
    main()
