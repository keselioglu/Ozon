"""
Maps M&S product attributes onto Ozon's controlled dictionaries
(category: Clothing > Underwear > Underwear Trunks/Panties).
"""
import contextlib
import difflib
import json
import os
import re
from datetime import datetime

from ozon_client import call

# Matches the M&S article code embedded in an offer_id regardless of naming
# convention/prefix (MS-, MAR-, SML-MAR-, SMLMS-, etc. all embed it the same
# way — confirmed live, see upload_to_ozon.py's duplicate-prevention check).
# Does NOT match legacy numeric-SKU offer_ids (e.g. "MS-10000000601019-S") —
# those are identified by parent_sku substring match instead, see
# extract_article_code_from_offer_id below.
ARTICLE_CODE_IN_OFFER_ID_RE = re.compile(r"T\d{5,9}[A-Z]{0,2}")

# Ozon rule BR_hashtags_symbols_validation: only letters, digits, '#' and '_'. Real run 2026-11-27:
# a cached tag "#трусысприн�ом" (broken character) got the card refused at moderation.
HASHTAG_RE = re.compile(r"#[0-9_а-яё]+")
_HASHTAG_BRAND_RE = re.compile(r"marks|spencer|марк|спенсер|эйчэндэм", re.IGNORECASE)
# Ozon refuses a card whose hashtag mentions goods banned from sale (FB_hashtag_prohibited, real run
# 2026-11-30: "#брюкисигареты" = cigarette trousers, a fashion term). Stems of such goods; a tag that
# contains one is dropped. Stems are chosen not to hit clothing words (e.g. no "нож", "пиво" alone).
_HASHTAG_PROHIBITED_RE = re.compile(
    r"сигар|табак|табач|никотин|кальян|вейп|курени|курит|алкогол|водк|виски|коньяк|пивн|пиво"
    r"|винн|вино|ликер|ликёр|наркот|марихуан|каннабис|конопл|оружи|пистолет|патрон|казино",
    re.IGNORECASE)


def clean_hashtags(hashtags):
    """Hashtags as sent to Ozon: only well-formed lowercase Cyrillic tags, no brand words, no
    duplicates. Bad tags are dropped (the card is valid with fewer). Cached translations are
    never re-validated, so every item builder sends its hashtags through this."""
    out = []
    for tag in (hashtags or "").split():
        tag = tag.lower()
        if (HASHTAG_RE.fullmatch(tag) and not _HASHTAG_BRAND_RE.search(tag)
                and not _HASHTAG_PROHIBITED_RE.search(tag) and tag not in out):
            out.append(tag)
    return " ".join(out)


def hashtag_attribute(attr_id, hashtags):
    """[attribute] for the hashtags field, or [] when nothing valid is left."""
    tags = clean_hashtags(hashtags)
    return [{"id": attr_id, "values": [{"value": tags}]}] if tags else []


def extract_article_code_from_offer_id(offer_id):
    """Returns the M&S article code embedded in offer_id (e.g. 'T61008800T'),
    or None if this offer_id uses the legacy numeric-SKU convention instead
    (caller should fall back to matching on parent_sku in that case)."""
    m = ARTICLE_CODE_IN_OFFER_ID_RE.search(offer_id)
    return m.group(0) if m else None

CATEGORY_ID = 200001517
TYPE_ID_PANTIES = 93238          # "Underwear Trunks/Panties" — single-item briefs/knickers
TYPE_ID_PANTIES_SET = 970617577  # "Underwear Trunks/Panties Set" — multi-packs ("3'lü", "5'li")

CATEGORY_ID_CLOTHING = 200000933
TYPE_ID_TANK_TOP = 93150         # "Tank Top" — matches M&S "atlet"
TYPE_ID_PAJAMA = 93176           # "Pajama" — matches M&S "pijama" (confirmed live, 2026-09-01:
                                 # same required-attribute set as tank top -- 9163/10096/31/4295/8292/8229)
TYPE_ID_TSHIRT = 93244           # "T-Shirt" — matches M&S "t-shirt"/"tişört" (confirmed live,
                                 # 2026-09-04: same required-attribute set as tank top/pajama,
                                 # same RU size dictionary as existing clothing sizes -- added to
                                 # give category discovery more categories to fill daily quota
                                 # after every existing supported category was exhausted)
TYPE_ID_TOP = 93236              # "Top" — matches M&S "üst"/"ust" (added 2026-09-05, second-largest
                                 # untranslated cluster at 108 articles: a generic women's top/blouse
                                 # item, distinct from t-shirt/tank-top. Same required attributes and
                                 # standard clothing size dictionary as every other Clothing type here,
                                 # no size-mapping complications.
TYPE_ID_SOCKS = 93157            # "Socks" — matches M&S "çorap"/"corap" (added 2026-09-05: the
                                 # single largest untranslated cluster, 94 distinct articles, once
                                 # Ozon's quota jumped 250->2000. Same required-attribute set as
                                 # every other type here, but sizing is genuinely different -- M&S
                                 # gives shoe-size RANGES ("35.5-38 (UK 3-5)"), not one exact size,
                                 # so the RU size ATTRIBUTE always resolves to "universal" (a real
                                 # dictionary value, id 35646) for range-style labels rather than
                                 # picking an arbitrary single number from the range. Plain letter
                                 # labels (S/M/L/XL, also seen on real sock listings) still use the
                                 # existing LETTER_TO_RU_SIZE chart, unaffected.
TYPE_ID_SWEATER = 93214          # "Sweater" — matches M&S "kazak" (added 2026-09-07, business
                                 # instruction to continue adding categories, starting with
                                 # kadin-kazaklar/women's sweaters. Confirmed live: same required-
                                 # attribute set as every other type here (9163/10096/31/4295/8292/
                                 # 8229) and standard letter/UK clothing sizes, no mapping
                                 # complications. Ozon also has a distinct "Jumper" type (93079)
                                 # with the identical attribute set -- Sweater was chosen as the
                                 # more literal/unambiguous match for "Kazak".
TYPE_ID_DRESS = 93182            # "Dress" — matches M&S "elbise" (added 2026-09-07, business
                                 # instruction to continue with kadin-elbiseler/women's dresses.
                                 # Same required-attribute set as every other type here. Ozon also
                                 # has "Sundress" (93211, identical attributes) and "Go-Go Dress"
                                 # (93183, not valid for this description_category_id at all) --
                                 # Dress was chosen as the general-purpose match; M&S's own
                                 # sub-category naming (Midi/Desenli/Gömlek/Mini Elbiseler) doesn't
                                 # cleanly separate "sundress" from ordinary dress, so no attempt is
                                 # made to route "Plaj Elbiseleri" (beach dresses) to Sundress
                                 # separately -- can revisit if that distinction turns out to matter.
TYPE_ID_TROUSERS = 93055         # "Trousers" — matches M&S "pantolon" (added 2026-09-10, business
                                 # instruction to add 2000 products from kadin-giyim/all women's
                                 # clothing; the single largest unsupported cluster there, 49 of 280
                                 # sampled articles). Same required-attribute set as every other
                                 # type here. Must be checked AFTER SOCKS_KEYWORDS -- "Pantolon
                                 # Çorabı" (tights/pantyhose 3-packs) contains "pantolon" as a
                                 # substring but is a real sock-family product, not trousers.
TYPE_ID_BLOUSE = 93048           # "Blouse" — matches M&S "bluz" (added 2026-09-10, second-largest
                                 # unsupported cluster in kadin-giyim, 42 of 280 sampled articles).
                                 # Same required-attribute set as every other type here.
TYPE_ID_SKIRT = 93283            # "Skirt" — matches M&S "etek" (added 2026-09-10). Same required-
                                 # attribute set as every other type here.
TYPE_ID_JACKET = 93137           # "Jacket" — matches M&S "ceket" (added 2026-09-10). Same
                                 # required-attribute set as every other type here. Ozon also has
                                 # "Suit Jacket" (93175) and "Down Jacket" (93205) for more specific
                                 # cases -- plain Jacket chosen as the general-purpose match, same
                                 # reasoning as Dress vs Sundress.

# --- More clothing types (owner 2026-12-15: "all categories priority editable and planned numbers active") ---
# Read from Ozon on 2026-12-15 (/v1/description-category/tree + /attribute): every type below sits in Clothing
# (200000933) or Underwear (200001517) and requires exactly the set the first 13 types need (gender 9163,
# colour 10096, brand 31, RU size 4295 -- not required for Poncho / Pareo --, type 8229). A product name
# reaches them only when the keyword cascade in resolve_category_and_type() finds nothing: then
# site_categories.rule_type() (the product list's RULES, first match) names the type.
# label -> (description_category_id, type_id). The label is the plan / priority category
# (daily_plan.CATEGORY_LABELS); a new label starts at priority "never" (product_rules.default_level).
EXTRA_TYPES = {
    "Shirt": (200000933, 93209), "Polo": (200000933, 93194), "Shorts": (200000933, 93272),
    "Jeans": (200000933, 93080), "Leggings": (200000933, 93144), "Blazer": (200000933, 93175),
    "Cardigan": (200000933, 93092), "Coat": (200000933, 93186), "Parka": (200000933, 97010),
    "Windbreaker": (200000933, 93067), "Down Jacket": (200000933, 93205), "Waistcoat": (200000933, 93086),
    "Dungarees": (200000933, 970590515), "Jumpsuit": (200000933, 93103), "Hoodie": (200000933, 93253),
    "Sweatshirt": (200000933, 93216), "Clothing Set": (200000933, 93112), "Nightgown": (200000933, 970960142),
    "Bathrobe": (200000933, 93251), "Underskirt": (200000933, 971107305), "Poncho": (200000933, 97151),
    "Pareo": (200000933, 93168), "Bodysuit": (200001517, 93049), "Swimwear": (200001517, 93134),
    "Swim Shorts": (200001517, 93179), "Bra": (200001517, 93065), "Tights": (200001517, 93100),
}
TYPE_ID_BRA = 93065
# types whose size attribute takes "universal" for a one-size product (H&M "ONESIZE" / "NOSIZE")
ONE_SIZE_TYPE_IDS = frozenset({97151, 93168})
# EU bra sizes ("75B") are values of the Bra type's own size dictionary (read 2026-12-15)
BRA_SIZE_RE = re.compile(r"^(\d{2,3})(AA|BB|DD|[A-J])$")

ATTR_SIZE = 4295
ATTR_GENDER = 9163
ATTR_COLOR = 10096
ATTR_BRAND = 31
ATTR_TYPE = 8229  # required for tank top (93150) and pajama (93176); its
                  # dictionary value id equals the type_id itself for both
                  # (confirmed live, 2026-09-01) -- not previously set in
                  # uploads despite being is_required=True, apparently
                  # non-enforced by Ozon's API for tank tops, but set
                  # explicitly here anyway now that pajama needs it too.

# Confirmed against the live dictionary for both 93238 (panties) and 93176
# (pajama) category/type pairs -- same IDs across at least these two types.
GENDER_FEMALE_ID = 22881
GENDER_MALE_ID = 22880

# Verified via /v1/description-category/attribute/values/search — several near-duplicate
# brand entries exist (e.g. "Marks&Spencer", "Marks & Spenser" misspelling), so this is
# hardcoded to the one confirmed-correct entry rather than left to fuzzy matching.
BRAND_MARKS_AND_SPENCER_ID = 971843743

# UK -> RU women's underwear size, as given by the business (verified against
# Ozon's live size dictionary — every RU value below has a matching entry).
# This is used ONLY for the Ozon size ATTRIBUTE (the dictionary value shown to
# buyers on the PDP) — never for the offer_id. See UK_TO_EU_SIZE below for that.
UK_TO_RU_SIZE = {
    "6": "40", "8": "42", "10": "44", "12": "46", "14": "48",
    "16": "50", "18": "52", "20": "54", "22": "56", "24": "58", "26": "60", "28": "62",
}

# UK -> EU women's size, the number M&S actually displays on its own page
# (e.g. label "40 (UK 12)" — "40" is the EU number, "12" is the UK number).
# This is the number embedded in every offer_id on this account, confirmed
# against live legacy listings (MAR-, SML-, MARKS-, MARK- all use this, not
# the UK->RU value) — see build_sku() in upload_to_ozon.py. Business-confirmed
# chart (2026-08-26): UK 6/8/10/12/14/16/18/20/22 -> EU 34/36/38/40/42/44/46/48/50,
# and separately UK 24 -> EU 52 -> RU 58 (confirmed via the 5XL row below).
# UK 26/28 (EU 54/56) remain an extrapolation of the chart's own +2-per-step
# pattern, not yet independently confirmed by the business.
UK_TO_EU_SIZE = {
    "6": "34", "8": "36", "10": "38", "12": "40", "14": "42",
    "16": "44", "18": "46", "20": "48", "22": "50", "24": "52", "26": "54", "28": "56",
}

# Letter size -> RU size, per the business's confirmed chart (2026-08-26):
# XXS/XS/S/M/L/XL/XXL/3XL/4XL/5XL -> EU 34/36/38/40/42/44/46/48/50/52
# -> RUS 40/42/44/46/48/50/52/54/56/58. This is the RU ATTRIBUTE value only —
# see LETTER_TO_EU_SIZE for the offer_id number. Confirmed: EU 58 (seen on
# some live offer_ids) is NOT part of this chart — those are stale/discontinued
# sizes, handled by archiving rather than a size mapping (see
# archive_by_offer_id_pattern.py / conversation history, 2026-08-26).
LETTER_TO_RU_SIZE = {
    "XXS": "40", "XS": "42", "S": "44", "M": "46", "L": "48",
    "XL": "50", "XXL": "52", "3XL": "54", "4XL": "56", "5XL": "58",
}

# Letter size -> EU size (the number shown on M&S's page / embedded in offer_ids),
# per the same business-confirmed chart.
LETTER_TO_EU_SIZE = {
    "XXS": "34", "XS": "36", "S": "38", "M": "40", "L": "42",
    "XL": "44", "XXL": "46", "3XL": "48", "4XL": "50", "5XL": "52",
}

# Manual overrides for M&S color names that don't have a clean automatic match
# against Ozon's dictionary (checked once against the live 200-value list).
COLOR_OVERRIDES = {
    "OPALINE": "white",       # opaline is a milky-white tone; closest available dictionary value
    "ROSE QUARTZ": "pink",    # rose quartz is a pale pink; closest available dictionary value
}

_size_dict_cache = None
_color_dict_cache = None

# --- local copy of Ozon's dictionaries (task #439) --------------------------------------------------------
# product_mapping.py works out every product's map status without a request to Ozon, so the dictionaries a job
# loads live are also saved to gitignored ozon_dictionaries.json: {version, saved_at, sizes {value: id},
# colours {value: id}, type_sizes {type_id: {value: id}}}. use_cached_dictionaries() fills the in-process caches
# from it; inside `with offline_dictionaries():` no loader calls Ozon (a dictionary not on file is empty).
DICT_CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ozon_dictionaries.json")
_OFFLINE = False


def _read_dictionaries(path=None):
    try:
        with open(path or DICT_CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_dictionaries(path=None):
    """What this process loaded from Ozon, merged into the file (.tmp, then os.replace). Never raises."""
    try:
        path = path or DICT_CACHE_FILE
        data = _read_dictionaries(path)
        data["version"] = 1
        data["saved_at"] = datetime.now().isoformat(timespec="seconds")
        if _size_dict_cache:
            data["sizes"] = dict(_size_dict_cache)
        if _color_dict_cache:
            data["colours"] = dict(_color_dict_cache)
        types = data.get("type_sizes") if isinstance(data.get("type_sizes"), dict) else {}
        types.update({str(t): dict(d) for t, d in _type_size_dict_cache.items() if d})
        data["type_sizes"] = types
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def use_cached_dictionaries(path=None):
    """Fill the size / colour / per-type size caches this process has not loaded yet from ozon_dictionaries.json.
    -> True when the size and the colour dictionary are then known. No request to Ozon; never raises."""
    global _size_dict_cache, _color_dict_cache
    try:
        data = _read_dictionaries(path)
        if _size_dict_cache is None and isinstance(data.get("sizes"), dict) and data["sizes"]:
            _size_dict_cache = dict(data["sizes"])
        if _color_dict_cache is None and isinstance(data.get("colours"), dict) and data["colours"]:
            _color_dict_cache = dict(data["colours"])
        for tid, d in (data.get("type_sizes") or {}).items():
            if isinstance(d, dict) and d and str(tid).isdigit():
                _type_size_dict_cache.setdefault(int(tid), dict(d))
    except Exception:
        pass
    return bool(_size_dict_cache) and bool(_color_dict_cache)


@contextlib.contextmanager
def offline_dictionaries():
    """No dictionary loader calls Ozon inside this block: one not in memory (use_cached_dictionaries) is {}."""
    global _OFFLINE
    before, _OFFLINE = _OFFLINE, True
    try:
        yield
    finally:
        _OFFLINE = before


def _load_size_dict():
    global _size_dict_cache
    if _size_dict_cache is None:
        if _OFFLINE:
            return {}
        resp = call("/v1/description-category/attribute/values", {
            "description_category_id": CATEGORY_ID,
            "type_id": TYPE_ID_PANTIES,
            "attribute_id": ATTR_SIZE,
            "language": "EN",
            "limit": 200,
        })
        _size_dict_cache = {v["value"]: v["id"] for v in resp.get("result", [])}
        _save_dictionaries()
    return _size_dict_cache


_type_size_dict_cache = {}


def load_size_dict_for(type_id):
    """value -> id of the RU size dictionary as Ozon offers it for one type (the Bra type lists cup sizes the
    panties' list doesn't). Cached per type; an unknown type or a failed read -> {} (the caller skips)."""
    if type_id not in _type_size_dict_cache:
        cat = TYPE_CATEGORY.get(type_id)
        if not cat or _OFFLINE:
            return {}
        out, last = {}, 0
        try:
            while True:
                resp = call("/v1/description-category/attribute/values", {
                    "description_category_id": cat, "type_id": type_id, "attribute_id": ATTR_SIZE,
                    "language": "EN", "limit": 2000, "last_value_id": last})
                res = resp.get("result", [])
                out.update({v["value"]: v["id"] for v in res})
                if not resp.get("has_next") or not res:
                    break
                last = res[-1]["id"]
        except Exception:
            return {}
        _type_size_dict_cache[type_id] = out
        if out:
            _save_dictionaries()
    return _type_size_dict_cache[type_id]


def _load_color_dict():
    global _color_dict_cache
    if _color_dict_cache is None:
        if _OFFLINE:
            return {}
        resp = call("/v1/description-category/attribute/values", {
            "description_category_id": CATEGORY_ID,
            "type_id": TYPE_ID_PANTIES,
            "attribute_id": ATTR_COLOR,
            "language": "EN",
            "limit": 200,
        })
        _color_dict_cache = {v["value"]: v["id"] for v in resp.get("result", [])}
        _save_dictionaries()
    return _color_dict_cache


# --- fit sizes (task #439): petite and leg lengths ---------------------------------------------------------
# M&S sells one size in several fits on the same colour page: "36 (UK 8REG)", "36 (UK 8SHT) - Short",
# "34 (UK 6LNG) - Long", "20 (UK 20PET)", "M (UK MSHT)", " (UK MLNG)". Until task #439 only REG was read, so
# about 600 products a night were skipped ("no size could be mapped"). A fit size is the SAME Russian size as
# the regular one; the fit goes into the offer_id token ("36SHT", "MLNG": map_size_to_eu), the maker size 9533
# (the label as written) and the product name (upload_to_ozon.FIT_NAME_RU), never into the Russian size.
# REG is the regular size: no fit, exactly as before. XL = extra long, only after a NUMBER ("38 (UK 10XL)");
# a letter + XL, "6XL (UK 6XL)" and "XL (UK XLNG)" are never read as a fit (skip rather than guess).
FIT_CODES = ("PET", "SHT", "XSH", "MID", "LNG", "TAL", "XL")
_UK_NUM_RE = re.compile(r"UK\s*(\d+)(REG|PET|SHT|XSH|MID|LNG|TAL|XL)?\b")
_UK_LETTER_RE = re.compile(r"UK\s*(XXS|XXL|XS|S|M|L|XL|3XL|4XL|5XL)(REG|PET|SHT|XSH|MID|LNG|TAL)?\b")


def split_fit(size_label):
    """-> (regular size, fit code) of a fit label: ('8', 'SHT') for '36 (UK 8SHT) - Short', ('20', 'PET') for
    '20 (UK 20PET)', ('M', 'LNG') for ' (UK MLNG)'. (None, None) for a label without a fit (REG included) and
    for every label whose fit or size is not clear: a UK number outside the chart ('36 (UK 819) - 19 in',
    ' (UK 36XL)'), text before the bracket that is neither the size's EU number, its UK number nor the letter
    ('6XL (UK 6XL) - Extra Long', kids' '9-10 Yas (UK 9-10YLNG)'), an XL whose label neither starts with
    the EU number nor is ' (UK 12XL) - Extra Long' ('6 (UK 6XL) - Extra Long' may be a 6XL). Pure, never raises."""
    try:
        label = size_label or ""
        lead = label.split("(")[0].strip()
        m = _UK_NUM_RE.search(label)
        if m and m.group(2) in FIT_CODES:
            uk, fit = m.group(1), m.group(2)
            eu = UK_TO_EU_SIZE.get(uk)
            if not eu or lead not in ("", eu, uk):
                return None, None
            if fit == "XL" and not (lead == eu or (not lead and "extra long" in label.lower())):
                return None, None
            return uk, fit
        m = _UK_LETTER_RE.search(label)
        if m and m.group(2) in FIT_CODES:
            letter, fit = m.group(1), m.group(2)
            return (letter, fit) if lead.upper() in ("", letter) else (None, None)
    except Exception:
        pass
    return None, None


def extract_uk_size(size_label):
    """'34 (UK 6)' -> '6', '42 (UK 14REG)' -> '14'. The optional trailing
    "REG" (confirmed live, 2026-09-05: a fit qualifier for "Regular fit",
    seen on 158 distinct t-shirt/top articles, e.g. "42 (UK 14REG)" and
    "XL (UK XLREG) - Regular") is a suffix on the size code itself, not a
    separate token -- stripped here rather than requiring a word boundary
    right after the digits, which would otherwise fail to match at all.
    Task #439: a fit suffix split_fit() accepts is stripped the same way
    ('36 (UK 8SHT)' -> '8', '20 (UK 20PET)' -> '20'); one it refuses -> None.
    Returns None if no numeric UK size found."""
    if not size_label:
        return None
    m = _UK_NUM_RE.search(size_label)
    if not m:
        return None
    if m.group(2) in FIT_CODES:
        base, fit = split_fit(size_label)
        return base if fit and base == m.group(1) else None
    return m.group(1)


def extract_letter_size(size_label):
    """'S (UK S)' -> 'S', 'S (UK SREG)' -> 'S'. Same "REG" fit-qualifier
    suffix as extract_uk_size -- see that function's docstring. Task #439: 'M (UK MSHT)' / ' (UK MLNG)' -> 'M'."""
    if not size_label:
        return None
    m = _UK_LETTER_RE.search(size_label)
    if not m:
        return None
    if m.group(2) in FIT_CODES:
        base, fit = split_fit(size_label)
        return base if fit and base == m.group(1) else None
    return m.group(1)


def extract_eu_size(size_label):
    """'40 (UK 12)' -> '40' — the EU number M&S displays directly on the page,
    i.e. the leading number before the parenthesized UK size. Returns None if
    the label has no leading number (observed on real data: M&S sometimes omits
    it, e.g. label ' (UK 8)' with nothing before the space — a real gap on
    M&S's own page, not a parsing bug; callers should treat None as "can't
    resolve this size" rather than guessing)."""
    if not size_label:
        return None
    import re
    m = re.match(r"^\s*(\d+)\s*\(", size_label)
    return m.group(1) if m else None


def map_size_to_ozon(size_label):
    """Returns (dictionary_value_id, ru_size_str, warning_or_None) — the Ozon
    size ATTRIBUTE value, shown to buyers on the PDP. Handles both numeric UK
    sizes ('34 (UK 6)') and letter sizes ('S (UK S)'). NOT for building the
    offer_id — see map_size_to_eu for that."""
    uk = extract_uk_size(size_label)
    ru_size = UK_TO_RU_SIZE.get(uk) if uk else None

    if not ru_size:
        letter = extract_letter_size(size_label)
        ru_size = LETTER_TO_RU_SIZE.get(letter) if letter else None
        if not ru_size:
            return None, None, f"Could not extract a known UK numeric or letter size from label {size_label!r}"

    size_dict = _load_size_dict()
    value_id = size_dict.get(ru_size)
    if not value_id:
        return None, ru_size, f"RU size {ru_size!r} not found in Ozon's live size dictionary"

    return value_id, ru_size, None


# UK and EU cups read the same only up to D; "DD" is taken as written when Ozon's list has it (75DD, 80DD, ...).
# E and above differ between the two systems (UK E = EU F), so they are skipped, never guessed.
_MS_BRA_LABEL_RE = re.compile(r"^\s*(\d{2,3})\s*[A-Z]{0,2}\s*\(UK\s*\d{2}(A|B|C|D|DD)\)")   # "80 D (UK 36D)" too


def map_bra_size_to_ozon(size_label):
    """M&S bra label '75 (UK 34B)' -> (dictionary_value_id, '75B', None): the EU band M&S shows + the cup,
    a value of the Bra type's own size list. Anything else -> (None, None, warning)."""
    m = _MS_BRA_LABEL_RE.match(size_label or "")
    if not m:
        return None, None, f"Not a band + cup (A-DD) bra size: {size_label!r}"
    value = m.group(1) + m.group(2)
    vid = load_size_dict_for(TYPE_ID_BRA).get(value)
    if not vid:
        return None, None, f"Bra size {value!r} is not in Ozon's size list"
    return vid, value, None


def is_letter_only_size_label(size_label):
    """True when M&S's own label is letter-to-letter, e.g. 'M (UK M)' —
    NOT a numeric UK size in parentheses (e.g. 'M (UK 12)', which DOES have
    a real EU equivalent via the letter->EU chart). Confirmed live,
    2026-09-03 (business report on MS-T14002558F-BLUEMIX-*): M&S shows some
    products with no numeric size at all anywhere on the page (label exactly
    'M (UK M)', 'L (UK L)', etc.) -- for these there is no real EU number to
    convert to, and fabricating one via LETTER_TO_EU_SIZE produced a wrong
    offer_id size (e.g. '-42' for a product M&S only ever calls 'M'),
    confirmed against products.csv: 296 distinct articles / 3,566 size rows
    use this exact pattern, not a rare edge case."""
    if not size_label:
        return False
    letter = extract_letter_size(size_label)
    if not letter:
        return False
    return bool(re.fullmatch(rf"{letter}\s*\(UK\s*{letter}\)", size_label.strip()))


def map_size_to_eu(size_label):
    """Returns (eu_size_str, warning_or_None) — the EU number (or, for
    genuinely letter-only products, the letter itself) embedded in every
    offer_id on this account.

    Order matters and is deliberate:
      1. Letter-only label ('M (UK M)') -> the letter verbatim. M&S shows NO
         numeric size anywhere on the page for these -- there is nothing to
         convert to, so the offer_id must use 'M', not a fabricated EU
         number (business-confirmed, 2026-09-03; see
         is_letter_only_size_label docstring). Checked FIRST, before the
         leading-number extraction below, since a letter-only label has no
         leading number to find anyway, but ordering this first keeps the
         intent explicit rather than relying on that being a no-op.
      2. The label's own leading EU number ('40 (UK 12)' -> '40') — most
         direct and always correct when present.
      3. UK->EU chart, for labels that give a numeric UK size but omit the
         leading EU number.
      4. Letter->EU chart, for labels like 'S (UK 6)' -- a LETTER size that
         nonetheless has a real numeric UK equivalent in the parentheses,
         unlike case 1's letter-to-letter labels.
    Matches the business's confirmed size chart (2026-08-26) for cases 3/4."""
    # Task #439: a fit size (petite, short / long leg ...) gets the regular size's token + the fit code, so it
    # never shares an offer_id with the regular size: '36 (UK 8SHT)' -> '36SHT', '20 (UK 20PET)' -> '48PET'
    # (never the label's leading number: on petite labels that is the UK number), ' (UK MLNG)' -> 'MLNG'.
    base, fit = split_fit(size_label)
    if fit:
        return (UK_TO_EU_SIZE[base] if base.isdigit() else base) + fit, None

    if is_letter_only_size_label(size_label):
        return extract_letter_size(size_label), None

    eu_from_label = extract_eu_size(size_label)
    if eu_from_label:
        return eu_from_label, None

    uk = extract_uk_size(size_label)
    eu_size = UK_TO_EU_SIZE.get(uk) if uk else None
    if eu_size:
        return eu_size, None

    letter = extract_letter_size(size_label)
    eu_size = LETTER_TO_EU_SIZE.get(letter) if letter else None
    if eu_size:
        return eu_size, None

    return None, f"Could not resolve an EU size from label {size_label!r}"


RU_SIZE_UNIVERSAL_ID = 35646  # confirmed live, 2026-09-05, against the Socks (93157) size dictionary

_SHOE_SIZE_RANGE_RE = re.compile(r"^\s*[\d.]+\+?\s*-\s*[\d.]+\+?")


def is_shoe_size_range_label(size_label):
    """True for M&S sock labels like '35.5-38 (UK 3-5)' or '43-47 (UK 9-12)'
    -- a genuine RANGE of shoe sizes for one multi-pack, not one exact size.
    False for plain letter labels (S/M/L/XL, also seen on real sock
    listings, e.g. offer T60007575's 'S (UK S)') and for a single leading
    number with no range (handled by the normal numeric-size path)."""
    if not size_label:
        return False
    return bool(_SHOE_SIZE_RANGE_RE.match(size_label.strip()))


def map_sock_size_to_ozon(size_label):
    """Returns (dictionary_value_id, ru_size_str, warning_or_None) for the
    Socks (93157) type specifically. A shoe-size RANGE label always maps to
    Ozon's "universal" dictionary value (id 35646) -- confirmed live,
    2026-09-05: a 5-pack marked "39.5-42.5" isn't one exact shoe size, so
    picking either end of the range would misrepresent the product;
    "universal" is a real, valid dictionary entry for exactly this case.
    Falls back to the normal map_size_to_ozon() (letter/UK chart) for
    plain letter-labeled socks, which some M&S sock listings use instead
    of a shoe-size range."""
    if is_shoe_size_range_label(size_label):
        return RU_SIZE_UNIVERSAL_ID, "universal", None
    return map_size_to_ozon(size_label)


def map_sock_size_to_offer_id_token(size_label):
    """Returns (token_str, warning_or_None) -- the size token embedded in a
    sock offer_id. Since the Ozon size ATTRIBUTE always collapses to
    "universal" for range labels (see map_sock_size_to_ozon), the raw range
    itself must be preserved here instead, or every range-sized variant of
    one color would collide on the same offer_id (business-confirmed
    approach, 2026-09-05). Digits from BOTH ends of the range are kept
    (periods and the leading UK-side parenthetical dropped) so
    '35.5-38 (UK 3-5)' -> '355-38', distinct from '39.5-42 (UK 6-8)' ->
    '395-42'. Plain letter labels fall back to map_size_to_eu() as usual."""
    if is_shoe_size_range_label(size_label):
        range_part = size_label.split("(")[0].strip()
        token = range_part.replace(".", "").replace(" ", "")
        return token, None
    return map_size_to_eu(size_label)


def map_color_to_ozon(mands_color):
    """Returns (dictionary_value_id, matched_ozon_value, warning_or_None).
    Uses manual overrides first, then closest-match fuzzy matching as a fallback."""
    if not mands_color:
        return None, None, "No color value provided"

    color_dict = _load_color_dict()
    color_upper = mands_color.strip().upper()

    if color_upper in COLOR_OVERRIDES:
        target = COLOR_OVERRIDES[color_upper]
        value_id = color_dict.get(target)
        return value_id, target, None if value_id else f"Override target {target!r} not in dictionary"

    # Try each word in the M&S color name against dictionary values (case-insensitive),
    # e.g. "PINK MIX" -> "pink" is a direct substring/word match.
    lower_words = color_upper.lower().split()
    for dict_value in color_dict:
        if dict_value.lower() in lower_words:
            return color_dict[dict_value], dict_value, None

    # Fall back to fuzzy string matching across the full color name.
    candidates = list(color_dict.keys())
    best = difflib.get_close_matches(color_upper.lower(), candidates, n=1, cutoff=0.3)
    if best:
        matched = best[0]
        return color_dict[matched], matched, f"Fuzzy-matched {mands_color!r} -> {matched!r} (no exact/override match)"

    return None, None, f"No match found for color {mands_color!r} — needs a manual override"


# Single source of truth for which M&S product-name keywords map to a known
# Ozon category/type -- category_priority.py's is_supported_category() must
# use the SAME keyword groups (via KNOWN_PRODUCT_TYPE_KEYWORDS below), not
# its own separately-maintained list. Confirmed live, 2026-09-04: an
# earlier version of category_priority.py hardcoded its own, much shorter
# keyword list ("kulot", "külot", "tanga", "atlet" only) that was never
# updated when boxer/trunk/brief/slip/hipster/pijama support was added
# here, silently causing discovery to skip categories this pipeline could
# actually translate and upload -- the drift was only caught when adding
# t-shirt support and finding discovery still reported "0 categories
# checked" for it.
# type_id -> description_category_id of every type the job builds (the 13 cascade types + EXTRA_TYPES)
TYPE_CATEGORY = {t: CATEGORY_ID for t in (TYPE_ID_PANTIES, TYPE_ID_PANTIES_SET, TYPE_ID_SOCKS)}
TYPE_CATEGORY.update({t: CATEGORY_ID_CLOTHING for t in (
    TYPE_ID_TANK_TOP, TYPE_ID_PAJAMA, TYPE_ID_TSHIRT, TYPE_ID_TOP, TYPE_ID_SWEATER, TYPE_ID_DRESS,
    TYPE_ID_TROUSERS, TYPE_ID_BLOUSE, TYPE_ID_SKIRT, TYPE_ID_JACKET)})
TYPE_CATEGORY.update({tid: cat for cat, tid in EXTRA_TYPES.values()})

UNDERWEAR_KEYWORDS = ("kulot", "külot", "tanga", "boxer", "trunk", "brief", "slip", "hipster")
TANK_TOP_KEYWORDS = ("atlet",)
PAJAMA_KEYWORDS = ("pijama", "pyjama")
TSHIRT_KEYWORDS = ("t-shirt", "tshirt", "tişört", "tisort")
# Task #424 (2026-12-18): M&S "T-Shirt Sütyeni" (a T-shirt bra, 54 of the 89 T-Shirt candidates that night) held
# "t-shirt" and no bra word, so it was planned as a T-Shirt and its cup sizes never mapped. A bra word in the
# last-noun-wins cascade sends it to Bra (EXTRA_TYPES["Bra"]). The same words as site_categories' Bra rule; the
# English "bra" only as a whole word (BRA_WORD_RE: never inside "bralet", "brace", ...). Names of a lingerie
# accessory (BRA_ACCESSORY_RE, site_categories' rule before the Bra one) are left to the product list's rules.
BRA_KEYWORDS = ("sütyen", "sutyen", "bralet", "büstiyer", "bustiyer")
BRA_WORD_RE = re.compile(r"(?<![a-zçğıöşü])bra(?![a-zçğıöşü])")
BRA_ACCESSORY_RE = re.compile(r"meme protezi|sütyen desteği|sutyen destegi|göğüs|bel bandı|vücut bandı|bukle")
SOCKS_KEYWORDS = ("çorap", "corap", "çorab", "corab")  # added 2026-09-05 -- see TYPE_ID_SOCKS.
# "çorab"/"corab" added 2026-09-10: Turkish possessive suffixing softens the final
# consonant (çorap -> çorabı, "Pantolon Çorabı" = tights/pantyhose 3-pack), so the bare
# nominative stem alone missed 16 real, already-crawled products (confirmed live via
# products.csv) -- silently skipped as "unknown category" rather than resolving to
# Socks. Caught while adding Trousers support: "pantolon" alone would otherwise have
# misrouted these same 16 products to Trousers instead of leaving them correctly
# unmapped/skipped -- socks must be checked (and matched) before that ever applies.
SWEATER_KEYWORDS = ("kazak",)  # added 2026-09-07 -- see TYPE_ID_SWEATER
DRESS_KEYWORDS = ("elbise",)  # added 2026-09-07 -- see TYPE_ID_DRESS. NOTE: "elbise" alone is
# ambiguous with "takım elbise" (men's suit, a completely different garment, e.g. M&S category
# "Takım Elbiseler"/https://www.marksandspencer.com.tr/takim-elbiseler/) -- is_dress_word() below
# excludes that compound explicitly rather than doing a plain substring check.
TROUSERS_KEYWORDS = ("pantolon",)  # added 2026-09-10 -- see TYPE_ID_TROUSERS. Checked AFTER
# SOCKS_KEYWORDS in resolve_category_and_type() -- "Pantolon Çorabı" must resolve to Socks.
BLOUSE_KEYWORDS = ("bluz",)  # added 2026-09-10 -- see TYPE_ID_BLOUSE
SKIRT_KEYWORDS = ("etek",)  # added 2026-09-10 -- see TYPE_ID_SKIRT
JACKET_KEYWORDS = ("ceket",)  # added 2026-09-10 -- see TYPE_ID_JACKET
# "üst"/"ust" as a STANDALONE word only -- confirmed live, 2026-09-05, that
# a plain substring check ("üst" in name) would also match inside "üstü"
# (as in "Pijama Üstü"/pajama top), which must resolve to Pajama, not Top.
# resolve_category_and_type() already checks PAJAMA_KEYWORDS first so this
# never actually misfires there, but is_known_product_type() (used by
# category_priority.py) checks "does ANY keyword match" without preserving
# that order, so the substring bug would have made it treat pajama-top
# category pages as "top" pages too. is_top_word() below does a real
# word-boundary check instead of a plain substring test.
TOP_KEYWORDS = ("üst", "ust")

KNOWN_PRODUCT_TYPE_KEYWORDS_NO_DRESS = (
    UNDERWEAR_KEYWORDS + TANK_TOP_KEYWORDS + PAJAMA_KEYWORDS + TSHIRT_KEYWORDS + SOCKS_KEYWORDS
    + SWEATER_KEYWORDS + TROUSERS_KEYWORDS + BLOUSE_KEYWORDS + SKIRT_KEYWORDS + JACKET_KEYWORDS
)  # TOP_KEYWORDS and DRESS_KEYWORDS deliberately excluded -- see is_known_product_type()


def is_top_word(name):
    """True if `name` contains 'üst'/'ust' as a standalone word OR its
    possessive-suffixed form 'üstü'/'ustu' (Turkish "X üstü" = "the top of
    X", e.g. "Ev Giyim Üstü" = "homewear top") -- but NOT as an arbitrary
    substring inside an unrelated word (e.g. 'üstün'/'küstah', confirmed
    live, 2026-09-05, must NOT match).

    'üstü' is included deliberately even though 'Pijama Üstü' (pajama top)
    also matches this pattern -- resolve_category_and_type() checks
    PAJAMA_KEYWORDS before this check, so a real pajama-top name is
    already resolved to Pajama by the time this would apply; excluding
    'üstü' entirely (an earlier version of this function did) produced a
    false NEGATIVE instead, silently failing to match legitimate non-pajama
    tops like "Ev Giyim Üstü" that use the same suffix for an unrelated
    reason (confirmed live: found while checking why that exact name
    still didn't translate after Top support was added)."""
    lower = (name or "").lower()
    return bool(re.search(r"(?<![a-zçğıöşü])(üst|ust)(ü|u)?(?![a-zçğıöşü])", lower))


def is_dress_word(name):
    """True if `name` contains 'elbise' as a dress reference, EXCLUDING the
    compound 'takım elbise' (men's suit -- a completely different garment,
    M&S category "Takım Elbiseler"). Confirmed live, 2026-09-07: a plain
    substring check on DRESS_KEYWORDS would have made is_known_product_type()
    mark the men's suit category as a supported dress category, and
    resolve_category_and_type() would map real suit jackets/trousers to
    Dress -- caught before either ever ran against real suit product names."""
    lower = (name or "").lower()
    if "elbise" not in lower:
        return False
    return not re.search(r"tak[iı]m\s+elbise", lower)


def is_known_product_type(name):
    """True if `name` contains a keyword resolve_category_and_type() can
    actually map to a category/type -- used by category_priority.py to
    decide whether a category is worth crawling at all, so the two stay
    in sync by construction rather than by two lists someone has to
    remember to update together."""
    lower = (name or "").lower()
    return (any(kw in lower for kw in KNOWN_PRODUCT_TYPE_KEYWORDS_NO_DRESS) or is_top_word(name)
            or is_dress_word(name))


def resolve_category_and_type(name, is_set_hint):
    """Determines (description_category_id, type_id) from the M&S product name.
    Keyword-based: 'kulot'/'külot'/'tanga'/'boxer'/'trunk'/'brief'/'slip'/
    'hipster' = underwear (Ozon has no separate men's-underwear type --
    confirmed live, 2026-09-01: men's briefs use the exact same
    category/type as women's, just a different gender attribute value, see
    resolve_gender), 'atlet' = tank top, 'pijama'/'pyjama' = pajama,
    't-shirt'/'tshirt'/'tişört' = t-shirt (added 2026-09-04, business
    instruction to give category discovery more supported categories --
    confirmed live: same required-attribute set and RU size dictionary as
    tank top/pajama, no new mapping complications like bras had),
    'çorap'/'corap' = socks (added 2026-09-05, the single largest
    untranslated cluster at 94 articles -- see TYPE_ID_SOCKS and
    map_sock_size_to_ozon/map_sock_size_to_offer_id_token for the
    shoe-size-range handling this type needs that no other type does),
    'üst'/'ust' AS A STANDALONE WORD = generic top (added 2026-09-05,
    second-largest cluster at 108 articles -- checked AFTER pajama, so
    "Pijama Üstü" still correctly resolves to Pajama, not Top; see
    is_top_word() for why this can't be a plain substring check),
    'kazak' = sweater (added 2026-09-07, business instruction to continue
    adding categories -- see TYPE_ID_SWEATER),
    'elbise' EXCLUDING 'takım elbise' = dress (added 2026-09-07, business
    instruction to continue with kadin-elbiseler/women's dresses; see
    is_dress_word() for why 'takım elbise'/men's-suit must be excluded),
    'pantolon' = trousers (added 2026-09-10, checked AFTER socks -- see
    TROUSERS_KEYWORDS), 'bluz' = blouse, 'etek' = skirt, 'ceket' = jacket
    (all added 2026-09-10, business instruction to add products from
    kadin-giyim/all women's clothing).
    Returns (None, None) if the product doesn't match a known category --
    caller should skip rather than guess, since an unmapped category means
    unknown required fields."""
    lower = (name or "").lower()
    # Tights ("Külotlu Çorap") are neither panties nor socks -- skipped (added 2026-11-26).
    # 2026-12-15: they have their own Ozon type (Pantyhose) through the product list's rules.
    if "külotlu" in lower or "kulotlu" in lower:
        return _rule_type(name)
    # Pajama pieces ("Pijama Üstü", "Pijama Altı") are pajamas whatever word follows.
    if any(kw in lower for kw in PAJAMA_KEYWORDS):
        return CATEGORY_ID_CLOTHING, TYPE_ID_PAJAMA
    # Added 2026-11-26: Turkish puts the garment noun LAST ("Saten Slip Etek" = skirt, "Kloş
    # Etekli Midi Elbise" = dress, "Etek Ucu Balon Kesimli Ceket" = jacket), so the keyword
    # that occurs last in the name wins. The old fixed-order cascade sent those to
    # Underwear/Skirt/Skirt. Ties (same position) keep the old order below.
    # "sweatshirt" is not a t-shirt. Until 2026-12-15 this wrote "sweat-shirt_", which still holds "t-shirt",
    # so every sweatshirt was listed as a T-Shirt; now it reaches the Sweatshirt / Hoodie rule.
    lower = re.sub(r"sweatshirt", "sweat_shirt_", lower)
    lower = re.sub(r"tak[iı]m\s+elbise", "takim-suit", lower)  # men's suit is not a dress
    lower = lower.replace("bluzon", "bomber-ceket")  # "Bluzon" = bomber jacket, not a blouse
    candidates = [
        (UNDERWEAR_KEYWORDS, (CATEGORY_ID, TYPE_ID_PANTIES_SET if is_set_hint else TYPE_ID_PANTIES)),
        (TANK_TOP_KEYWORDS, (CATEGORY_ID_CLOTHING, TYPE_ID_TANK_TOP)),
        (TSHIRT_KEYWORDS, (CATEGORY_ID_CLOTHING, TYPE_ID_TSHIRT)),
        (SOCKS_KEYWORDS, (CATEGORY_ID, TYPE_ID_SOCKS)),
        (SWEATER_KEYWORDS, (CATEGORY_ID_CLOTHING, TYPE_ID_SWEATER)),
        (TROUSERS_KEYWORDS, (CATEGORY_ID_CLOTHING, TYPE_ID_TROUSERS)),
        (BLOUSE_KEYWORDS, (CATEGORY_ID_CLOTHING, TYPE_ID_BLOUSE)),
        (SKIRT_KEYWORDS, (CATEGORY_ID_CLOTHING, TYPE_ID_SKIRT)),
        (JACKET_KEYWORDS, (CATEGORY_ID_CLOTHING, TYPE_ID_JACKET)),
        (DRESS_KEYWORDS, (CATEGORY_ID_CLOTHING, TYPE_ID_DRESS)),
    ]
    best, best_pos = (None, None), -1
    for keywords, result in candidates:
        pos = max((lower.rfind(kw) for kw in keywords), default=-1)
        if pos > best_pos:
            best, best_pos = result, pos
    if not BRA_ACCESSORY_RE.search(lower):   # task #424: "T-Shirt Sütyeni" is a bra (the noun comes last)
        words = list(BRA_WORD_RE.finditer(lower))
        pos = max([lower.rfind(kw) for kw in BRA_KEYWORDS] + [words[-1].start() if words else -1])
        if pos > best_pos:
            best, best_pos = EXTRA_TYPES["Bra"], pos
    top = list(re.finditer(r"(?<![a-zçğıöşü])(üst|ust)(ü|u)?(?![a-zçğıöşü])", lower))
    if top and top[-1].start() > best_pos:
        best = (CATEGORY_ID_CLOTHING, TYPE_ID_TOP)
    if best == (None, None) and "takim-suit" not in lower:
        # 2026-12-15: a kind the cascade doesn't know (shirt, jeans, coat, bra, ...) -> the product list's rules
        return _rule_type(name)
    return best


def _rule_type(name):
    try:
        import site_categories   # lazy: site_categories -> daily_plan -> this module
        return site_categories.rule_type(name)
    except Exception:
        return None, None


def is_socks(name):
    """True if `name` matches the socks keyword group -- callers
    (upload_to_ozon.py's size resolution) need to know this specifically,
    since socks use a different size-mapping path
    (map_sock_size_to_ozon/map_sock_size_to_offer_id_token) than every
    other type here."""
    lower = (name or "").lower()
    return any(kw in lower for kw in SOCKS_KEYWORDS)


def resolve_gender(url):
    """Determines the ATTR_GENDER dictionary value id from the M&S URL's
    own erkek-/kadin- gender prefix (confirmed reliable, 2026-09-01: every
    M&S TR product URL starts with "erkek-" (men's) or "kadin-" (women's)
    directly after the domain). Defaults to GENDER_FEMALE_ID when the URL
    doesn't have a recognizable prefix or is missing -- this pipeline's
    catalog is overwhelmingly women's underwear, so that was the prior
    (undetected) default in practice; only flips to male on an explicit
    "erkek" match rather than guessing either way from ambiguous input.

    Fixes a real bug found live, 2026-09-01: attribute 9163 (gender) was
    hardcoded to GENDER_FEMALE_ID for every single product regardless of
    the source URL, meaning any men's product this pipeline uploaded
    (boxer/trunk/brief) would have been incorrectly tagged as women's."""
    if not url:
        return GENDER_FEMALE_ID
    path = url.split("marksandspencer.com.tr/", 1)[-1].lower()
    if path.startswith("erkek-") or "/erkek-" in path:
        return GENDER_MALE_ID
    return GENDER_FEMALE_ID


def log_mapping_decision(log_path, sku, field, input_value, output_value, warning):
    with open(log_path, "a", encoding="utf-8") as f:
        entry = {
            "sku": sku, "field": field, "input": input_value,
            "output": output_value, "warning": warning,
        }
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
