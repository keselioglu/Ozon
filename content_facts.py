"""
Source facts for Ozon descriptions (task #396): the M&S product page's own texts, normalized for the
content job (improve_content.py) and the description / label writers (content_text.py).

The M&S page carries far more than the JSON-LD properties we always had (Renk, Materyal, Desen,
Cinsiyet, Kol Boyu): the "Ürün Açıklaması" paragraph, the "Ürün Detayı" bullet lines, the fabric
composition line ('%64 polyester, %30 viskon ve %6 elastan (aksesuarlar hariç) Astarlama - %100
polyester') and the care lines ('40°C'de yıkayınız', ...). crawler.extract_page_facts() reads them and
extract_product() stores them in specs_json under the keys below.

Pure, stdlib only, no network. The loaders never raise: a strange value gives an empty field.
  ms_facts_from_specs(specs)   specs_json (dict or JSON text) -> {colour, description, details[],
                               composition, care[], other{...}}
  has_source_facts(facts)      True only with a description paragraph or detail lines (M&S; the JSON-LD
                               properties alone are the thin facts we already used), or (H&M) a
                               description or product attributes
  percentages(text)            sorted numbers next to a % sign ('%64' and '64%', '.' or ',' decimals)

H&M (task #397). The 02:00 H&M stock job (refresh_hm_stock.py) already opens every live H&M product page;
its page script also returns, per colour article, the variation's description, compositions,
careInstructions, name (the colour) and the whitelisted productAttributes values (HM_ATTR_KEYS: fit,
length, sleeve, neckline, rise, style, weight, materials; never HM_ATTR_SKIP: per-size measurements, the
model's height, the long detailed descriptions). No extra H&M request. The job saves them with
save_hm_facts() in HM_FACTS_FILE (hm_product_facts.json, gitignored):
  {"version": 1, "updated_at": ..., "articles": {"<10-digit article>": {"read_at": ..., "facts": {...},
   "attributes_raw": {...}, "attribute_keys": [...]}}}
facts = hm_facts_from_variation() (description, composition[], care[], colour, attributes{});
attributes_raw = the whitelisted raw values as H&M sent them, so a parser fix needs no new H&M read
(load_hm_facts() parses them again); attribute_keys = the names found at productAttributes' top level
(diagnosis only). Entries not refreshed for FACTS_KEEP_DAYS (30) are dropped. The 07:30 content job
(improve_content_hm.py --only annotation) reads the file with load_hm_facts() and never opens H&M.
The real shape of productAttributes has not been seen yet: hm_attribute_facts() takes the keys at the
top, nested up to HM_ATTR_DEPTH (3) levels, or as a list of {key|id|name|code, values|value} items.
"""
import html
import json
import os
import re
from datetime import datetime, timedelta

# specs_json keys written by crawler.extract_product() (task #396)
MS_DESC_KEY = "Ürün Açıklaması"            # str: the description paragraph
MS_DETAILS_KEY = "Ürün Detayı"             # list of str: the detail bullet lines
MS_COMPOSITION_KEY = "Kumaş İçeriği"       # str: '%64 polyester, %30 viskon ve %6 elastan ...'
MS_CARE_KEY = "Bakım Talimatları"          # list of str: '40°C'de yıkayınız', ...
MS_COLOUR_KEY = "Renk"                     # JSON-LD property (as before)
PAGE_KEYS = (MS_DESC_KEY, MS_DETAILS_KEY, MS_COMPOSITION_KEY, MS_CARE_KEY)

MAX_STR = 1000       # characters per text
MAX_ITEMS = 25       # lines per list (and keys in "other")

# A detail line with a measurement applies to one size only ("Boy: 65 cm (beden 12)"): never used.
MEASUREMENT_RE = re.compile(r"\d+\s*(?:cm|mm|см|мм)", re.IGNORECASE)
_PERCENT_RE = re.compile(r"%\s*(\d+(?:[.,]\d+)?)|(\d+(?:[.,]\d+)?)\s*%")
_SPACES_RE = re.compile(r"\s+")


def _clean(value, limit=MAX_STR):
    """A scalar as one stripped line of at most `limit` characters; '' for None / lists / dicts."""
    if value is None or isinstance(value, (bool, list, dict, tuple, set)):
        return ""
    if isinstance(value, float) and value != value:  # NaN from pandas
        return ""
    text = _SPACES_RE.sub(" ", str(value)).strip()
    return text[:limit].rstrip()


def _lines(value):
    """A list (or a single text) as at most MAX_ITEMS clean, non-empty lines."""
    if isinstance(value, (list, tuple)):
        items = value
    elif isinstance(value, str):
        items = [value]
    else:
        items = []
    out = []
    for item in items:
        text = _clean(item)
        if text:
            out.append(text)
        if len(out) >= MAX_ITEMS:
            break
    return out


def _parse(specs):
    if isinstance(specs, dict):
        return specs
    if isinstance(specs, (str, bytes)) and specs:
        try:
            data = json.loads(specs)
        except (ValueError, TypeError):
            return {}
        return data if isinstance(data, dict) else {}
    return {}


def empty_facts():
    return {"colour": "", "description": "", "details": [], "composition": "", "care": [], "other": {}}


def ms_facts_from_specs(specs):
    """Normalized facts from an M&S specs_json (dict or JSON text). Never raises."""
    facts = empty_facts()
    try:
        data = _parse(specs)
        facts["colour"] = _clean(data.get(MS_COLOUR_KEY))
        desc = data.get(MS_DESC_KEY)
        facts["description"] = _clean(" ".join(_lines(desc)) if isinstance(desc, list) else desc)
        facts["details"] = [line for line in _lines(data.get(MS_DETAILS_KEY)) if not MEASUREMENT_RE.search(line)]
        comp = data.get(MS_COMPOSITION_KEY)
        facts["composition"] = _clean(" ".join(_lines(comp)) if isinstance(comp, list) else comp)
        facts["care"] = _lines(data.get(MS_CARE_KEY))
        other = {}
        for key, value in data.items():
            if key in PAGE_KEYS or key == MS_COLOUR_KEY or not isinstance(key, str):
                continue
            text = _clean(value)
            if text:
                other[key] = text
            if len(other) >= MAX_ITEMS:
                break
        facts["other"] = other
    except Exception:
        return empty_facts()
    return facts


def merge_facts(base, over):
    """`over`'s non-empty fields win over `base`'s (page facts over the products.csv ones). Never raises."""
    out = empty_facts()
    try:
        for key in ("colour", "description", "composition", "details", "care"):
            out[key] = (over or {}).get(key) or (base or {}).get(key) or out[key]
        out["other"] = {**((base or {}).get("other") or {}), **((over or {}).get("other") or {})}
    except Exception:
        return empty_facts()
    return out


def has_source_facts(facts):
    """True only when the page gave a description paragraph or detail lines (M&S), or a description or
    product attributes (H&M, task #397)."""
    try:
        facts = facts or {}
        return bool(facts.get("description")) or bool(facts.get("details")) or bool(facts.get("attributes"))
    except Exception:
        return False


def describe_facts(facts):
    """'description, 5 detail line(s), composition, 4 care line(s)' (H&M: '..., 5 attribute(s)') or 'none'.
    Never raises."""
    try:
        facts = facts or {}
        parts = []
        if facts.get("description"):
            parts.append("description")
        if facts.get("details"):
            parts.append(f"{len(facts['details'])} detail line(s)")
        if facts.get("composition"):
            parts.append("composition")
        if facts.get("care"):
            parts.append(f"{len(facts['care'])} care line(s)")
        if facts.get("attributes"):
            parts.append(f"{len(facts['attributes'])} attribute(s)")
        return ", ".join(parts) or "none"
    except Exception:
        return "none"


def percentages(text):
    """Sorted list of the numbers next to a % sign: '%64' and '64%' alike, '.' or ',' as the decimal
    mark (6,5% -> 6.5). Never raises."""
    if not isinstance(text, str):
        return []
    out = []
    for m in _PERCENT_RE.finditer(text):
        raw = (m.group(1) or m.group(2)).replace(",", ".")
        try:
            out.append(float(raw))
        except ValueError:
            continue
    return sorted(out)


# ---------------------------------------------------------------------------
# H&M (task #397): facts from the pages the 02:00 H&M stock job already reads
# ---------------------------------------------------------------------------

HM_FACTS_FILE = "hm_product_facts.json"
HM_FACTS_VERSION = 1
FACTS_KEEP_DAYS = 30          # an article not read again for this long is dropped from the file
HM_ATTR_KEYS = ("fits", "garmentLength", "sleeveLength", "neckLineStyle", "waistRise", "clothingStyle",
                "weight", "materials")
HM_ATTR_SKIP = ("detailedDescriptions", "modelHeightGarmentSize", "measurement")
HM_ATTR_MAX = 300             # characters per attribute text
HM_ATTR_DEPTH = 3             # productAttributes levels searched below the top
HM_RAW_MAX = 4000             # JSON characters per raw attribute value kept in attributes_raw
HM_KEYS_MAX = 40              # attribute_keys names kept per article

_HM_KEY_BY_LOWER = {k.lower(): k for k in HM_ATTR_KEYS}
_HM_SKIP_LOWER = {k.lower() for k in HM_ATTR_SKIP}
_ID_FIELDS = ("key", "id", "name", "code")
_TEXT_FIELDS = ("values", "value", "text", "title", "name")
_PERCENT_FIELDS = ("percentage", "percent", "amount")
_LABEL_FIELDS = ("compositionType", "type", "part", "title")
_TAG_RE = re.compile(r"<[^>]+>")
_ARTICLE_RE = re.compile(r"\d{10}")


def empty_hm_facts():
    return {"description": "", "composition": [], "care": [], "colour": "", "attributes": {}}


def _plain(text):
    """A str without HTML tags / entities, as one stripped line."""
    return _SPACES_RE.sub(" ", html.unescape(_TAG_RE.sub(" ", text))).strip()


def _number_text(value):
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return "" if value != value or value in (float("inf"), float("-inf")) else f"{value:g}"
    if isinstance(value, str) and re.fullmatch(r"\s*\d+(?:[.,]\d+)?\s*%?\s*", value):
        return value.strip().rstrip("%").strip()
    return ""


def _hm_text(value, depth=0):
    """An H&M value as text: str / number as is (tags stripped), a list joined with '; ', a dict -> its
    values / value / text / title / name (a {name, percentage} material -> 'name %N'). '' when empty."""
    if depth > 4 or value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        return _number_text(value)
    if isinstance(value, str):
        return _plain(value)
    if isinstance(value, (list, tuple)):
        parts = []
        for item in list(value)[:MAX_ITEMS]:
            text = _hm_text(item, depth + 1)
            if text and text not in parts:
                parts.append(text)
        return "; ".join(parts)
    if isinstance(value, dict):
        name = value.get("name")
        pct = next((_number_text(value.get(f)) for f in _PERCENT_FIELDS if _number_text(value.get(f))), "")
        if isinstance(name, str) and name.strip() and pct:
            return f"{_plain(name)} %{pct}"
        for field in _TEXT_FIELDS:
            if field in value:
                text = _hm_text(value[field], depth + 1)
                if text:
                    return text
    return ""


def _canon(key):
    return _HM_KEY_BY_LOWER.get(key.lower()) if isinstance(key, str) else None


def _skipped(key):
    return isinstance(key, str) and key.lower() in _HM_SKIP_LOWER


def _item_key(node):
    """The whitelisted key a {key|id|name|code, values|value} item names, else None."""
    if not isinstance(node, dict) or not ("values" in node or "value" in node):
        return None
    for field in _ID_FIELDS:
        canon = _canon(node.get(field))
        if canon:
            return canon
    return None


def _item_value(node):
    return node.get("values") if "values" in node else node.get("value")


def _raw_is_empty(value):
    return value is None or value == "" or value == [] or value == {}


def _walk_attrs(node, depth, out):
    """Collects {canonical key: raw value} into out: at each level the whitelisted keys first, then the
    other values one level down (at most HM_ATTR_DEPTH), never into an HM_ATTR_SKIP key. The first
    non-empty raw value of a key wins."""
    if depth > HM_ATTR_DEPTH or len(out) >= len(HM_ATTR_KEYS):
        return

    def put(key, value):
        if key not in out and not _raw_is_empty(value):
            out[key] = value

    if isinstance(node, (list, tuple)):
        for item in list(node)[:200]:
            if not isinstance(item, dict) or any(_skipped(item.get(f)) for f in _ID_FIELDS):
                continue
            key = _item_key(item)
            if key:
                put(key, _item_value(item))
            else:
                _walk_attrs(item, depth + 1, out)
        return
    if not isinstance(node, dict) or any(_skipped(node.get(f)) for f in _ID_FIELDS):
        return
    key = _item_key(node)
    if key:
        put(key, _item_value(node))
        return
    rest = []
    for k, value in node.items():
        if _skipped(k):
            continue
        canon = _canon(k)
        if canon:
            put(canon, value)
        else:
            rest.append(value)
    for value in rest:
        _walk_attrs(value, depth + 1, out)


def hm_attribute_raw(product_attributes):
    """{key: raw value} of the HM_ATTR_KEYS found in an H&M productAttributes value (top-level keys, nested
    up to HM_ATTR_DEPTH levels, or a list of {key|id|name|code, values|value}); never descends into the
    HM_ATTR_SKIP keys. Values whose JSON is over HM_RAW_MAX characters are left out. Never raises."""
    found = {}
    try:
        _walk_attrs(product_attributes, 0, found)
    except Exception:
        found = {}
    out = {}
    for key in HM_ATTR_KEYS:
        if key not in found:
            continue
        try:
            if len(json.dumps(found[key], ensure_ascii=False)) <= HM_RAW_MAX:
                out[key] = found[key]
        except (TypeError, ValueError):
            continue
    return out


def hm_attribute_facts(product_attributes):
    """{key: text} of the whitelisted H&M product attributes (HM_ATTR_KEYS order): values as text (str /
    number as is, a list joined with '; ', a dict -> values / value / text / title / name), tags stripped,
    at most HM_ATTR_MAX characters, empty ones dropped. Never raises."""
    out = {}
    try:
        for key, raw in hm_attribute_raw(product_attributes).items():
            text = _hm_text(raw)[:HM_ATTR_MAX].rstrip()
            if text:
                out[key] = text
    except Exception:
        return {}
    return out


def _hm_lines(value):
    """compositions / careInstructions -> at most MAX_ITEMS clean lines (a dict item as text; a composition
    part {compositionType, materials: [{name, percentage}]} -> 'Type: name %N; ...')."""
    items = value if isinstance(value, (list, tuple)) else ([value] if value not in (None, "") else [])
    out = []
    for item in items:
        text = ""
        if isinstance(item, dict):
            label = next((_plain(item[f]) for f in _LABEL_FIELDS if isinstance(item.get(f), str) and item[f].strip()), "")
            body = _hm_text(item.get("materials")) or _hm_text(item)
            text = f"{label}: {body}" if label and body and body != label else (body or label)
        else:
            text = _hm_text(item)
        text = _clean(text)
        if text and text not in out:
            out.append(text)
        if len(out) >= MAX_ITEMS:
            break
    return out


def hm_facts_from_variation(variation, details=None):
    """Normalized facts of one H&M colour article -> {description, composition[], care[], colour,
    attributes{}} from its variation (productArticleDetails.variations[<article>], or the 02:00 job's
    facts entry with the same keys); the description and productAttributes fall back to `details`
    (productArticleDetails). Never raises."""
    facts = empty_hm_facts()
    try:
        v = variation if isinstance(variation, dict) else {}
        d = details if isinstance(details, dict) else {}
        facts["description"] = _clean(_hm_text(v.get("description")) or _hm_text(d.get("description")))
        facts["composition"] = _hm_lines(v.get("compositions"))
        facts["care"] = _hm_lines(v.get("careInstructions"))
        facts["colour"] = _clean(_hm_text(v.get("name")), 200)
        facts["attributes"] = hm_attribute_facts(v.get("productAttributes")) or \
            hm_attribute_facts(d.get("productAttributes"))
    except Exception:
        return empty_hm_facts()
    return facts


def _norm_hm_facts(facts):
    """A stored facts dict with the right types (a damaged one -> empty fields). Never raises."""
    out = empty_hm_facts()
    try:
        f = facts if isinstance(facts, dict) else {}
        out["description"] = _clean(f.get("description"))
        out["composition"] = _lines(f.get("composition"))
        out["care"] = _lines(f.get("care"))
        out["colour"] = _clean(f.get("colour"), 200)
        attrs = f.get("attributes") if isinstance(f.get("attributes"), dict) else {}
        out["attributes"] = {k: _clean(attrs[k], HM_ATTR_MAX) for k in HM_ATTR_KEYS
                             if k in attrs and _clean(attrs[k], HM_ATTR_MAX)}
    except Exception:
        return empty_hm_facts()
    return out


def _parse_stamp(value):
    try:
        stamp = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return stamp.replace(tzinfo=None) if stamp.tzinfo else stamp


def _load_hm_articles(path):
    """The raw "articles" dict of a facts file of HM_FACTS_VERSION; {} when missing / corrupt."""
    try:
        with open(path or HM_FACTS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("version") != HM_FACTS_VERSION or not isinstance(data.get("articles"), dict):
        return {}
    return data["articles"]


def load_hm_facts(path=HM_FACTS_FILE):
    """{10-digit article: facts} from the facts file. The attributes are parsed again from attributes_raw
    (so a fix of hm_attribute_facts needs no new H&M read); the stored ones are the fallback. A missing,
    corrupt or other-version file gives {}; a malformed entry is dropped. Never raises."""
    out = {}
    try:
        for article, entry in _load_hm_articles(path).items():
            if not isinstance(article, str) or not _ARTICLE_RE.fullmatch(article) or not isinstance(entry, dict):
                continue
            facts = _norm_hm_facts(entry.get("facts"))
            attrs = hm_attribute_facts(entry.get("attributes_raw"))
            if attrs:
                facts["attributes"] = attrs
            out[article] = facts
    except Exception:
        return {}
    return out


def save_hm_facts(entries, path=HM_FACTS_FILE, now=None):
    """Merges this run's H&M page facts into the facts file -> (articles saved now, of those with
    attributes). entries: {10-digit article: the page script's facts entry (description, compositions,
    careInstructions, name, productAttributes, productAttributeKeys)}. Earlier entries are kept unless
    not refreshed for FACTS_KEEP_DAYS days (or their read_at is unreadable). Written to a .tmp file, then
    os.replace. Raises OSError when the file can't be written."""
    now = now if isinstance(now, datetime) else datetime.now()
    stamp = now.isoformat(timespec="seconds")
    cutoff = now - timedelta(days=FACTS_KEEP_DAYS)
    articles = {}
    for article, entry in _load_hm_articles(path).items():
        read_at = _parse_stamp(entry.get("read_at")) if isinstance(entry, dict) else None
        if isinstance(article, str) and _ARTICLE_RE.fullmatch(article) and read_at is not None and read_at >= cutoff:
            articles[article] = entry
    saved = with_attributes = 0
    for article, raw in (entries or {}).items():
        if not isinstance(article, str) or not _ARTICLE_RE.fullmatch(article) or not isinstance(raw, dict):
            continue
        facts = hm_facts_from_variation(raw)
        entry = {"read_at": stamp, "facts": facts, "attributes_raw": hm_attribute_raw(raw.get("productAttributes"))}
        keys = raw.get("productAttributeKeys")
        if isinstance(keys, list):
            entry["attribute_keys"] = [k[:60] for k in keys if isinstance(k, str) and k.strip()][:HM_KEYS_MAX]
        articles[article] = entry
        saved += 1
        with_attributes += 1 if facts["attributes"] else 0
    payload = {"version": HM_FACTS_VERSION, "updated_at": stamp, "articles": dict(sorted(articles.items()))}
    target = path or HM_FACTS_FILE
    tmp = f"{target}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, target)
    return saved, with_attributes
