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
  has_source_facts(facts)      True only with a description paragraph or detail lines (the JSON-LD
                               properties alone are the thin facts we already used)
  percentages(text)            sorted numbers next to a % sign ('%64' and '64%', '.' or ',' decimals)
"""
import json
import re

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
    """True only when the page gave a description paragraph or detail lines."""
    try:
        return bool((facts or {}).get("description")) or bool((facts or {}).get("details"))
    except Exception:
        return False


def describe_facts(facts):
    """'description, 5 detail line(s), composition, 4 care line(s)' or 'none'. Never raises."""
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
