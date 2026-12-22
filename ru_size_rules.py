"""
Russian sizes (Ozon attribute 4295) by the rules the owner approved on 2026-12-19.

Owner 2026-12-19, after the review page and list (size_guides/ru_size_proposal.html / .xlsx): "we will do all these
changes but we will edit other things with the product same day to stay under edit limit. Record your suggestions
and update size charts locally and be ready and inform all files to make changes live in Ozon".

Before: one table for everything (letters XS 42, S 44, M 46, L 48 ...; M&S UK + 34; H&M EUR + 6), which lists the
big sizes too small (H&M XL = bust 107-119 cm was 50; Ozon's own chart says 56). Now each brand size gets the
Russian size its body measurement has on Ozon's own size chart, cross-checked with four more Russian tables.

Files
  ru_size_approved.json   the decision record: the approved rows (brand, gender, measure, brand size, body range ->
                          Russian size), the five reference tables per gender, the method, the 2026-12-18 counts.
  ru_size_rules.json      the rules this module reads: per size chart (brand x gender x category) each brand size's
                          Russian size `ru` and the sizes the tables accept `ok`. Built by ru_size_build.py from the
                          decision record and the size charts' own tables; in git.
  ru_size_plan.json/.csv  (gitignored) what `python ru_size_rules.py` found on the live listings.

The rule for a live listing: its size stays when it is one of `ok` (most of the tables accept it); otherwise it
becomes `ru`. A size chart row and a NEW listing always get `ru`. Rows Ozon's chart does not cover (men's XS) and
sizes without a rule stay as they are. Two sizes of one Ozon page and colour never share a Russian size: a page
where that would happen keeps all its sizes (held, reported).

NOTHING here changes Ozon. The change goes out with the size chart photo, in the same product edit:
`python size_chart_push.py` (plan only without --apply). New listings follow the rules once NEW_PRODUCTS_LIVE is
True (run_new_products.py calls apply_to_new_items; a no-op until then).

  python ru_size_rules.py                  plan: reads the live listings (read-only), prints what would change,
                                           writes ru_size_plan.json / ru_size_plan.csv
  python ru_size_rules.py --records FILE   the same from a saved /v4/product/info/attributes list (no Ozon call)
  python ru_size_rules.py --check          health check ru-size-rules (read-only, no Ozon call)
"""
import argparse
import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
TABLE_FILE = HERE / "ru_size_rules.json"
APPROVED_FILE = HERE / "ru_size_approved.json"
PLAN_FILE = HERE / "ru_size_plan.json"
PLAN_CSV = HERE / "ru_size_plan.csv"
PUSH_LOG = HERE / "size_chart_push_log.jsonl"     # size_chart_push.py: the edits that carried a size change

# The owner's go: the ONE switch for the Russian size change. False: the 00:10 new products job sets sizes as
# before (the old table) and size_chart_push.py refuses every --apply (the one-page test too), so nothing on Ozon
# changes. True: every new M&S / H&M listing gets its size from ru_size_rules.json and the size edit may run.
# Set it to True the day the live listings start to change (see CLAUDE.md "Russian sizes"), never before: a new
# listing must not say another size than the live ones of its kind.
# Owner's go 2026-12-22 ("Turn the switch on now"), with the first page (M&S T50008453T bright green skirt).
NEW_PRODUCTS_LIVE = True

RULES_DATE = "2026-12-19"
ATTR_RU_SIZE, ATTR_MAKER_SIZE = 4295, 9533
ATTR_COLOUR, ATTR_COLOUR_NAME, ATTR_PAGE, ATTR_GENDER = 10096, 10097, 8292, 9163
RU_MIN, RU_MAX = 38, 80          # the numeric sizes every Ozon clothing type lists (read 2026-12-19)

# The body measure a category is sized by. Categories in neither set (socks, bras, tights ...) have no rule.
UPPER = frozenset({"Blouse", "Shirt", "Top", "T-Shirt", "Sweater", "Sweatshirt", "Hoodie", "Cardigan", "Tank Top",
                   "Waistcoat", "Polo", "Jacket", "Coat", "Down Jacket", "Parka", "Blazer", "Windbreaker", "Dress",
                   "Jumpsuit", "Dungarees", "Pajama", "Nightgown", "Swimwear", "Bodysuit", "Clothing Set", "Poncho"})
LOWER = frozenset({"Trousers", "Jeans", "Leggings", "Shorts", "Skirt", "Underwear", "Underwear Set", "Shapewear",
                   "Underskirt", "Swim Shorts"})
MEASURE_TEXT = {"bust": "bust", "chest": "chest", "hips": "hips", "waist": "waist"}


def measure_for(gender, label):
    """'bust' / 'hips' (women), 'chest' / 'waist' (men), or None for a category without a body-size rule. Pure."""
    if label in UPPER:
        return "bust" if gender == "women" else "chest"
    if label in LOWER:
        return "hips" if gender == "women" else "waist"
    return None


# --- reading a listing's brand size ------------------------------------------------------------------

LETTERS = ["XXS", "XS", "S", "M", "L", "XL", "XXL", "3XL", "4XL", "5XL"]
ALIAS = {"XXXL": "3XL", "XXXXL": "4XL", "XXXXXL": "5XL", "2XL": "XXL"}
# letter -> the EU number in an M&S offer id (ozon_mapping.LETTER_TO_EU_SIZE; a test keeps them equal)
LETTER_EU = {"XXS": "34", "XS": "36", "S": "38", "M": "40", "L": "42", "XL": "44", "XXL": "46", "3XL": "48",
             "4XL": "50", "5XL": "52"}
EU_TO_LETTER = {v: k for k, v in LETTER_EU.items()}
_LET = r"(XXS|XS|S|M|L|XL|XXL|XXXXXL|XXXXL|XXXL|2XL|3XL|4XL|5XL)"
LET_RE = re.compile(rf"^{_LET}\b")
OLD_FORMAT_RE = re.compile(rf"^{_LET}-\d{{2}}EU")
KIDS_RE = re.compile(r"YAŞ|\bAY\b|\bY\)")
DOUBLE_UK = {(8, 10): "S", (12, 14): "M", (16, 18): "L", (20, 22): "XL"}   # M&S's own letter sizes
HM_ARTICLE_RE = re.compile(r"(^|-)HM-\d{10}")


def brand_of(offer_id):
    """'M&S' / 'H&M' / another brand name / None. An H&M article under an old M&S-style id ("SML-HM-<10 digits>-")
    is H&M."""
    import daily_plan
    oid = offer_id or ""
    return "H&M" if HM_ARTICLE_RE.search(oid) else daily_plan.brand_for_offer_id(oid)


def size_key(brand, gender, maker, offer_id):
    """The brand size a listing is: a letter ('M', '3XL'), 'UK 12' (M&S women) or 'EUR 38' (H&M), from its maker
    size text (attribute 9533), else its offer id's size token. None: not readable (kids, socks, waist inches).

    M&S women: "42 (UK 14)" -> 'UK 14'; a double size "8-10 (UK 8-10)" is M&S's letter size ('S'); an old
    listing's "M-40EU/UK12" is one generic conversion of a letter and a number, so the offer id's own token says
    which M&S sells: a letter there = M&S's letter size (M = UK 12-14). M&S men: the letter. Pure."""
    mk = (maker or "").strip().upper()
    tail = (offer_id or "").rsplit("-", 1)[-1].upper()
    if brand == "M&S":
        if KIDS_RE.search(mk):
            return None
        # task #439: a fit size (petite, short / long leg ...) is its regular size: "36 (UK 8SHT)" -> 'UK 8',
        # " (UK MLNG)" -> 'M'; without a maker size the offer id's token says it ("36SHT", "MLNG")
        base = fit_base(mk, tail)
        if base:
            if base.isdigit():
                return f"UK {int(base)}" if gender == "women" else None
            return ALIAS.get(base, base)
        if gender == "women":
            m = re.search(r"(\d{1,2})\s*-\s*(\d{1,2})\s*\(UK", mk)
            if m:
                a, b = int(m.group(1)), int(m.group(2))
                return DOUBLE_UK.get((a, b)) or f"UK {a}/{b}"
            if OLD_FORMAT_RE.match(mk) and (tail in LETTERS or tail in ALIAS):
                return ALIAS.get(tail, tail)
            m = re.search(r"UK\s*K?(\d{1,2})", mk)
            if m:
                return f"UK {int(m.group(1))}"
            m = LET_RE.match(mk) or (LET_RE.match(tail) if not mk else None)
            if m:
                return ALIAS.get(m.group(1), m.group(1))
            if not mk and tail.isdigit() and 34 <= int(tail) <= 56:
                return f"UK {int(tail) - 28}"
            return None
        m = LET_RE.match(mk) or (LET_RE.match(tail) if not mk else None)
        if m:
            return ALIAS.get(m.group(1), m.group(1))
        if not mk and tail in EU_TO_LETTER:
            return EU_TO_LETTER[tail]
        return None
    if brand != "H&M":
        return None
    src = mk or tail
    m = LET_RE.match(src)
    if m:
        return ALIAS.get(m.group(1), m.group(1))
    if re.fullmatch(r"\d{2}", src):
        return f"EUR {int(src)}"
    m = re.fullmatch(r"(\d{2})/(\d{2})", src)
    if m:
        return f"EUR {m.group(1)}/{m.group(2)}"
    return None


FIT_TAIL_RE = re.compile(r"^(\d{2}|XXS|XS|S|M|L|XL|XXL|3XL|4XL|5XL)(PET|SHT|XSH|MID|LNG|TAL|XL)$")


def fit_base(maker, tail=""):
    """Task #439: the regular size of an M&S fit size -> a UK number ('8') or a letter ('M'), else None (not a
    fit size). From the maker size ("36 (UK 8SHT)", ozon_mapping.split_fit), else, when there is none, from the
    offer id's token ("36SHT" -> UK 8, "MLNG" -> 'M'). Pure, never raises."""
    try:
        import ozon_mapping as om
        if maker:
            return om.split_fit(maker)[0]
        m = FIT_TAIL_RE.match(tail or "")
        if not m or (m.group(2) == "XL" and not m.group(1).isdigit()):
            return None
        if m.group(1).isdigit():
            return {eu: uk for uk, eu in om.UK_TO_EU_SIZE.items()}.get(m.group(1))
        return m.group(1)
    except Exception:
        return None


def fit_of(maker, offer_id=""):
    """The fit code of an M&S listing ('SHT', 'PET', ...) or '' for a regular size. Pure, never raises."""
    try:
        import ozon_mapping as om
        if maker:
            return om.split_fit(maker)[1] or ""
        m = FIT_TAIL_RE.match((offer_id or "").rsplit("-", 1)[-1].upper())
        return m.group(2) if m and fit_base("", m.group(0)) else ""
    except Exception:
        return ""


def family(size):
    """'letter', 'UK' or 'EUR': sizes of one family are one ladder. Pure."""
    return "letter" if size in LETTERS else str(size).split(" ")[0]


def size_order(size):
    if size in LETTERS:
        return (0, LETTERS.index(size))
    n = re.findall(r"\d+", str(size))
    return (1, int(n[0]) if n else 0)


# --- the rules ---------------------------------------------------------------------------------------

_table_cache = {}


def load_table(path=None):
    """ru_size_rules.json as a dict (cached until the file changes). Raises when it is missing or not a rules
    file: a caller that must not fail catches it."""
    path = Path(path or TABLE_FILE)
    stamp = path.stat().st_mtime_ns
    hit = _table_cache.get(str(path))
    if hit and hit[0] == stamp:
        return hit[1]
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("charts"), dict) or not data["charts"]:
        raise ValueError(f"{path.name} is not a Russian size rules file")
    _table_cache[str(path)] = (stamp, data)
    return data


def chart_key(brand, gender, label):
    """The size chart a listing belongs to: size_guides.chart_key ('ms_women_blouse', 'hm_men_t_shirt'). Pure."""
    b = {"M&S": "ms", "H&M": "hm"}[brand]
    return f"{b}_{gender}_{re.sub(r'[^a-z0-9]+', '_', label.lower()).strip('_')}"


def _same(a, b):
    return a["ru"] == b["ru"] and sorted(a.get("ok") or []) == sorted(b.get("ok") or []) and \
        bool(a.get("no_data")) == bool(b.get("no_data"))


def rule_for(brand, gender, label, size, table=None):
    """The rule of one brand size in one category -> {ru, ok, body, basis, chart, via} or None.

    Its own size chart's row first. A size its chart does not list (H&M 3XL in a category whose guide stops at
    XXL), or a category without a chart yet, takes the row the brand's other charts of the same gender and
    measure give that size, when they all give the same one ("via": "other charts"); otherwise no rule."""
    if brand not in ("M&S", "H&M") or not size:
        return None
    measure = measure_for(gender, label)
    if not measure:
        return None
    table = table or load_table()
    charts = table["charts"]
    key = chart_key(brand, gender, label)
    own = charts.get(key)
    if own and own.get("measure") == measure and size in own["sizes"]:
        return {**own["sizes"][size], "chart": key, "via": "chart"}
    found = [(k, c["sizes"][size]) for k, c in sorted(charts.items())
             if c.get("brand") == brand and c.get("gender") == gender and c.get("measure") == measure
             and size in c["sizes"]]
    if found and all(_same(found[0][1], r) for _, r in found[1:]):
        return {**found[0][1], "chart": found[0][0], "via": "other charts"}
    return None


def decide(cur, rule):
    """A live listing's Russian size by its rule -> (new, why). cur: the size it shows now (int).
    why: 'keep' (most tables accept it), 'no_data' (Ozon's chart does not cover this body: left alone),
    'rule' (changed to the rule's size). Pure."""
    if rule.get("no_data"):
        return cur, "no_data"
    if cur in (rule.get("ok") or []) or cur == rule["ru"]:
        return cur, "keep"
    return rule["ru"], "rule"


def _attrs(record):
    return {a.get("id"): [v.get("value") for v in a.get("values") or []] for a in record.get("attributes") or []}


def page_of(record, attrs=None):
    """(Ozon page, colour) of a live record: model_id (else the 8292 key), colour name (else colour)."""
    at = _attrs(record) if attrs is None else attrs
    colour = (at.get(ATTR_COLOUR_NAME) or at.get(ATTR_COLOUR) or [""])[0]
    page = (record.get("model_info") or {}).get("model_id") or (at.get(ATTR_PAGE) or [""])[0]
    return page, colour


HELD_CLASH = "two sizes of one Ozon page would get the same Russian size"


def page_listings(records):
    """{(Ozon page, colour): [(offer_id, Russian size text now, size text)]} of live records: the listings a buyer
    sees as the size tiles of one colour. size text: the maker size (else the offer id's last token), upper case.
    Pure."""
    pages = defaultdict(list)
    for r in records:
        oid = r.get("offer_id") or ""
        at = _attrs(r)
        page, colour = page_of(r, at)
        cur_text = str((at.get(ATTR_RU_SIZE) or [""])[0])
        maker = (at.get(ATTR_MAKER_SIZE) or [""])[0] or ""
        pages[page, colour].append((oid, cur_text, (maker or oid.rsplit("-", 1)[-1]).strip().upper()))
    return pages


def page_groups(records, rows):
    """What push_order needs, per Ozon page and colour that has a size change:
    {(page, colour): {"changes": [plan rows that change], "others": [(Russian size now, brand size)] of the
    listings there that keep their size}}. A listing without a page (no model id, no 8292 key) is its own group.
    Pure."""
    by_oid = {r["offer_id"]: r for r in rows}
    out = {}
    for (page, colour), lst in page_listings(records).items():
        if not page:
            for oid, _ru, _size in lst:
                o = by_oid.get(oid)
                if o and o["new"] != o["cur"]:
                    out["", oid] = {"changes": [o], "others": []}
            continue
        changes = [by_oid[oid] for oid, _ru, _size in lst if oid in by_oid and by_oid[oid]["new"] != by_oid[oid]["cur"]]
        if not changes:
            continue
        moving = {o["offer_id"] for o in changes}
        others = [(by_oid[oid]["cur"], by_oid[oid]["size"]) if oid in by_oid else (ru, size)
                  for oid, ru, size in lst if oid not in moving]
        out[page, colour] = {"changes": changes, "others": others}
    return out


def value_ids(records):
    """{Russian size text: Ozon's dictionary value id} as the live listings carry them (attribute 4295; one id
    per size for every clothing type, read 2026-12-19). Pure."""
    out = {}
    for r in records:
        for a in r.get("attributes") or []:
            if a.get("id") == ATTR_RU_SIZE:
                for v in a.get("values") or []:
                    if str(v.get("value") or "").isdigit() and v.get("dictionary_value_id"):
                        out.setdefault(str(v["value"]), v["dictionary_value_id"])
    return out


def value_id_for(size, type_id, known=None):
    """Ozon's dictionary value id of a Russian size: the one live listings carry, else Ozon's list for the type
    (a read-only call, cached per type). None when Ozon does not list the size."""
    size = str(size)
    if known and size in known:
        return known[size]
    import ozon_mapping as om
    try:
        return (om.load_size_dict_for(type_id) or om._load_size_dict()).get(size)
    except Exception:
        return None


def plan(records, table=None):
    """Live /v4/product/info/attributes records -> (rows, skipped).

    rows: one dict per M&S / H&M listing with a rule: offer_id, product_id, sku, name, brand, gender, category,
    measure, size (the brand size read), maker, cur, new, change, why, held (a reason, or ""), ru (the rule's
    size), ok, chart, via, page, colour, type_id. skipped: Counter of reasons for the listings left out.
    Changes nothing; pure apart from reading the rules file."""
    import size_guides as sg
    table = table or load_table()
    rows, skipped, by_oid = [], Counter(), {}
    pages = page_listings(records)
    for r in records:
        oid = r.get("offer_id") or ""
        at = _attrs(r)
        page, colour = page_of(r, at)
        cur_text = str((at.get(ATTR_RU_SIZE) or [""])[0])
        maker = (at.get(ATTR_MAKER_SIZE) or [""])[0] or ""
        brand = brand_of(oid)
        if brand not in ("M&S", "H&M"):
            continue
        gender, label = sg.gender_of(r), sg.label_for_type(r.get("type_id"))
        if not gender or not label:
            skipped["no gender or category"] += 1
            continue
        measure = measure_for(gender, label)
        if not measure:
            skipped[f"{label}: no body size (socks, bras, tights ...)"] += 1
            continue
        if not cur_text.isdigit():
            skipped[f"Russian size now '{cur_text}' is not a number"] += 1
            continue
        size = size_key(brand, gender, maker, oid)
        if not size:
            skipped["brand size not readable (kids' sizes, waist inches ...)"] += 1
            continue
        rule = rule_for(brand, gender, label, size, table)
        if not rule:
            skipped[f"{brand} {gender}: no rule for size {size} in this category"] += 1
            continue
        cur = int(cur_text)
        new, why = decide(cur, rule)
        row = {"offer_id": oid, "product_id": r.get("id"), "sku": r.get("sku"), "name": r.get("name"),
               "brand": brand, "gender": gender, "category": label, "measure": measure, "size": size,
               "maker": maker, "cur": cur, "new": new, "why": why, "held": "", "ru": rule["ru"],
               "ok": list(rule.get("ok") or []), "body": rule.get("body"), "chart": rule["chart"],
               "via": rule["via"], "page": page, "colour": colour, "type_id": r.get("type_id")}
        rows.append(row)
        by_oid[oid] = row
    hold_page_clashes(pages, by_oid)
    for row in rows:
        row["change"] = row["new"] != row["cur"]
    return rows, skipped


def hold_page_clashes(pages, by_oid):
    """On an Ozon page + colour where two brand sizes would show the same Russian size, every change is taken back
    (in place: new = cur, held = HELD_CLASH), again until no changed page clashes. -> pages held."""
    held = 0
    for _ in range(6):
        found = []
        for (page, colour), lst in pages.items():
            if not page:
                continue
            seen, changed = defaultdict(set), False
            for oid, ru, size in lst:
                o = by_oid.get(oid)
                seen[str(o["new"]) if o else ru].add(o["size"] if o else size)
                changed = changed or bool(o and o["new"] != o["cur"])
            if changed and any(ru.isdigit() and len(s) > 1 for ru, s in seen.items()):
                found.append((page, colour))
        if not found:
            break
        held += len(found)
        for key in found:
            for oid, _ru, _size in pages[key]:
                o = by_oid.get(oid)
                if o and o["new"] != o["cur"]:
                    o["new"], o["held"] = o["cur"], HELD_CLASH
    return held


def summary(rows, skipped=None):
    """Counts of a plan, for the printout and ru_size_plan.json. Pure."""
    ch = [r for r in rows if r["change"]]
    by = {}
    for r in rows:
        b = by.setdefault(f"{r['brand']} {r['gender']}", {"listings": 0, "changes": 0})
        b["listings"] += 1
        b["changes"] += r["change"]
    return {"listings_with_a_rule": len(rows), "changes": len(ch),
            "up": sum(r["new"] > r["cur"] for r in ch), "down": sum(r["new"] < r["cur"] for r in ch),
            "pages": len({r["page"] for r in ch}), "held": sum(1 for r in rows if r["held"]),
            "no_data": sum(1 for r in rows if r["why"] == "no_data"),
            "via_other_charts": sum(1 for r in ch if r["via"] != "chart"),
            "by_brand": by, "skipped": dict((skipped or Counter()).most_common()),
            "steps": dict(sorted(Counter(f"{r['cur']} -> {r['new']}" for r in ch).items(),
                                 key=lambda x: -x[1])[:40])}


# --- the push order inside a page ----------------------------------------------------------------------

def push_order(rows, others=None):
    """Changed rows of ONE page + colour in an order in which no step makes two DIFFERENT brand sizes share a
    Russian size: a listing moves only once no listing of another size shows its new size (the biggest first when
    sizes go up, the smallest first when they go down). Two listings of the same brand size (two source articles
    on one page) may share theirs, as they do today.
    others: [(Russian size now, brand size)] of the page's listings that do not change.
    -> (ordered rows, rows that can never move without a clash). Pure."""
    todo = [r for r in rows if r["new"] != r["cur"]]
    now = {r["offer_id"]: (r["cur"], r["size"]) for r in todo}
    fixed = [(int(ru), size) for ru, size in (others or []) if str(ru).isdigit()]
    out = []
    while todo:
        def blocked(r):
            return any(ru == r["new"] and size != r["size"]
                       for ru, size in fixed + [v for k, v in now.items() if k != r["offer_id"]])
        free = [r for r in todo if not blocked(r)]
        if not free:
            return out, todo
        up = [r for r in free if r["new"] > r["cur"]]
        r = max(up, key=lambda x: (x["new"], x["offer_id"])) if up else \
            min(free, key=lambda x: (x["new"], x["offer_id"]))
        out.append(r)
        now[r["offer_id"]] = (r["new"], r["size"])
        todo.remove(r)
    return out, []


# --- size charts: the "Российский размер" column -------------------------------------------------------

def chart_ru_column(brand, gender, label, spec, rows, table=None):
    """The "Российский размер" column of one size chart table by the rules, or None when the category has no
    body-size rule (socks: the chart keeps its shoe sizes).
    -> {"values": [text or None per data row], "pairs": [[brand size, Russian size], ...] (what the photo shows,
    for the check), "missing": [brand sizes without a rule the rules file does not explain]}.

    spec = the table's (rule, column) as size_guides gives it: 'letter' = the letter in that column; 'eu' = the EU
    number there (M&S: UK = EU - 28; H&M: the EUR size). A cell with two numbers ("36–38") gives "42–44". A row
    without a rule gives None (the photo shows a dash): expected for a size beyond Ozon's chart (the chart's
    "uncovered" list in the rules file), a build problem otherwise."""
    if not measure_for(gender, label) or not spec or spec[0] not in ("letter", "eu"):
        return None
    rule, col = spec
    table = table or load_table()
    uncovered = set((table["charts"].get(chart_key(brand, gender, label)) or {}).get("uncovered") or [])
    values, pairs, missing = [], [], []
    for r in rows[1:]:
        cell = re.sub(r"\s+", "", str(r[col] if col < len(r) else "")).upper()
        if rule == "letter":
            keys = [ALIAS.get(cell, cell)] if cell else []
        else:
            nums = re.findall(r"\d+", cell) if not re.search(r"[A-Z]", cell) else []
            keys = [f"UK {int(n) - 28}" if brand == "M&S" else f"EUR {int(n)}" for n in nums[:2]]
        vals = []
        for k in keys:
            got = rule_for(brand, gender, label, k, table)
            vals.append(str(got["ru"]) if got else None)
            if got:
                pairs.append([k, str(got["ru"])])
            elif k not in uncovered:
                missing.append(k)
        values.append("–".join(dict.fromkeys(vals)) if vals and all(vals) else None)
    return {"values": values, "pairs": pairs, "missing": missing}


# --- new listings (run_new_products.py) ----------------------------------------------------------------

NEW_ITEM_STATS = Counter()     # offers / changed / products_held / errors of this process's new listings


def _item_attr(item, attr_id):
    for a in item.get("attributes") or []:
        if a.get("id") == attr_id:
            return a
    return None


def _gender_of_item(item):
    import ozon_mapping as om
    a = _item_attr(item, ATTR_GENDER) or {}
    ids = {v.get("dictionary_value_id") for v in a.get("values") or []}
    if ids == {om.GENDER_MALE_ID}:
        return "men"
    if ids == {om.GENDER_FEMALE_ID}:
        return "women"
    return None


def new_item_sizes(items, table=None, size_ids=None):
    """The Russian sizes the rules give the new offers of ONE product -> ([(item, dictionary value id, size)],
    held reason or ""). Only items whose size changes are listed. A product whose offers would then share a
    Russian size within a colour (one of its sizes has no rule) keeps the old sizes: ([], reason)."""
    import ozon_mapping as om
    import size_guides as sg
    table = table or load_table()
    out, final = [], defaultdict(list)
    for item in items:
        oid = item.get("offer_id") or ""
        brand = brand_of(oid)
        size_attr = _item_attr(item, ATTR_RU_SIZE) or {}
        cur_id = ((size_attr.get("values") or [{}])[0]).get("dictionary_value_id")
        ids = size_ids if size_ids is not None else (om.load_size_dict_for(item.get("type_id"))
                                                     or om._load_size_dict())
        value_of = {v: k for k, v in ids.items()}
        cur = value_of.get(cur_id)
        colour = _item_attr(item, ATTR_COLOUR_NAME) or _item_attr(item, ATTR_COLOUR) or {}
        ckey = json.dumps(colour.get("values"), sort_keys=True, ensure_ascii=False)
        gender, label = _gender_of_item(item), sg.label_for_type(item.get("type_id"))
        maker = ((_item_attr(item, ATTR_MAKER_SIZE) or {}).get("values") or [{}])[0].get("value")
        if brand == "M&S":
            # task #439: a petite / short / long size shares its regular size's Russian size on purpose (they
            # differ in the maker size 9533), so sizes are only compared within one fit
            ckey += "|" + fit_of(maker, oid)
        rule = None
        if brand in ("M&S", "H&M") and gender and label and str(cur or "").isdigit():
            size = size_key(brand, gender, maker, oid)
            rule = rule_for(brand, gender, label, size, table) if size else None
        new = str(rule["ru"]) if rule else cur
        if rule and new != cur:
            if new not in ids:
                return [], f"Russian size {new} is not in Ozon's list for type {item.get('type_id')}"
            out.append((item, ids[new], new))
        final[ckey].append(new)
    for vals in final.values():
        nums = [v for v in vals if str(v or "").isdigit()]
        if len(set(nums)) != len(nums):
            return [], "two sizes of the product would get the same Russian size (one has no rule)"
    return out, ""


def apply_to_new_items(items, live=None, table=None, size_ids=None, log=None):
    """run_new_products.py: the new offers of ONE product (one Ozon page) get their Russian size from the rules,
    in place. A no-op until NEW_PRODUCTS_LIVE (live=True forces it, for tests). Never raises and never loses an
    offer: on any problem the items keep the sizes they were built with. -> items."""
    if not (NEW_PRODUCTS_LIVE if live is None else live) or not items:
        return items
    try:
        changes, held = new_item_sizes(items, table, size_ids)
    except Exception as e:      # the night's products matter more than their size rule
        NEW_ITEM_STATS["errors"] += 1
        if log:
            log(f"  ! Russian size rules not applied ({type(e).__name__}: {str(e)[:120]}) - old sizes kept")
        return items
    NEW_ITEM_STATS["offers"] += len(items)
    if held:
        NEW_ITEM_STATS["products_held"] += 1
        if log:
            log(f"  Russian sizes: {items[0].get('offer_id')}: {held} - old sizes kept")
        return items
    for item, value_id, _new in changes:
        _item_attr(item, ATTR_RU_SIZE)["values"] = [{"dictionary_value_id": value_id}]
    NEW_ITEM_STATS["changed"] += len(changes)
    return items


def new_items_line():
    """One log line for the new products job, or "" when the rules are not live / nothing was built."""
    s = NEW_ITEM_STATS
    if not s["offers"] and not s["errors"]:
        return ""
    return (f"Russian sizes by the rules of {RULES_DATE}: {s['offers']} new offer(s), {s['changed']} with another "
            f"size than the old table, {s['products_held']} product(s) kept on the old sizes"
            + (f", {s['errors']} error(s)" if s["errors"] else ""))


# --- health check ru-size-rules ------------------------------------------------------------------------

def pushed_changes(log_path=None):
    """{offer_id: Russian size set} of the verified pushes that changed a size (size_chart_push_log.jsonl)."""
    out = {}
    try:
        with open(log_path or PUSH_LOG, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("verified") and e.get("ru_after") is not None:
                    out[e.get("offer_id")] = e.get("ru_after")
    except OSError:
        pass
    return out


def check(table_path=None, approved_path=None, manifest_path=None, log_path=None, live=None):
    """-> (lines, problems). Read-only, no Ozon call.
    A problem: the rules file missing / unreadable / empty; a row whose size is not an even number 38-80 or not
    among the sizes its tables accept (approved exceptions excepted); a chart whose sizes do not rise with the body;
    an approved row (ru_size_approved.json) the rules no longer give; a size chart photo built before the rules or
    showing another Russian size than its rule; listings changed on Ozon while new listings still get the old sizes
    (NEW_PRODUCTS_LIVE False)."""
    lines, problems = [], []
    try:
        table = load_table(table_path)
    except Exception as e:
        return lines, [f"{Path(table_path or TABLE_FILE).name}: {type(e).__name__}: {e} (run python "
                       "ru_size_build.py)"]
    charts = table["charts"]
    n_rows = sum(len(c["sizes"]) for c in charts.values())
    by_basis = Counter(r.get("basis") for c in charts.values() for r in c["sizes"].values())
    lines.append(f"Russian size rules of {table.get('rules_date') or '?'}: {len(charts)} size chart(s), {n_rows} "
                 f"row(s) (" + ", ".join(f"{k} {v}" for k, v in sorted(by_basis.items(), key=lambda x: str(x[0])))
                 + f"), built {table.get('built_at') or '?'}")
    for key, c in sorted(charts.items()):
        fams = defaultdict(list)
        for size, r in c["sizes"].items():
            ru = r.get("ru")
            if not isinstance(ru, int) or ru % 2 or not RU_MIN <= ru <= RU_MAX:
                problems.append(f"{key} {size}: Russian size {ru!r} is not an even number {RU_MIN}-{RU_MAX}")
                continue
            if not r.get("no_data") and r.get("basis") != "approved" and ru not in (r.get("ok") or []) \
                    and r.get("basis") != "ozon":
                problems.append(f"{key} {size}: {ru} is not a size its tables accept {r.get('ok')}")
            body = r.get("body") or [0, 0]
            fams[family(size)].append(((body[0] + body[1]) / 2, size_order(size), size, ru))
        for fam, lst in fams.items():
            lst.sort()
            bad = [f"{a[2]} {a[3]} / {b[2]} {b[3]}" for a, b in zip(lst, lst[1:]) if b[0] > a[0] and b[3] <= a[3]]
            if bad:
                problems.append(f"{key}: the {fam} sizes do not rise with the body: {bad[:3]}")
    # the owner's decision is still what the rules give
    try:
        approved = json.loads(Path(approved_path or APPROVED_FILE).read_text(encoding="utf-8"))
        rows = approved["rows"]
    except Exception as e:
        problems.append(f"{Path(approved_path or APPROVED_FILE).name}: {type(e).__name__}: {e}")
        rows = []
    lost = []
    for a in rows:
        hits = [r for c in charts.values() if c.get("brand") == a["brand"] and c.get("gender") == a["gender"]
                and c.get("measure") == a["measure"] for s, r in c["sizes"].items()
                if s == a["size"] and _near(r.get("body"), a["body"])]
        if not hits or any(r["ru"] != a["ru"] for r in hits):
            lost.append(f"{a['brand']} {a['gender']} {a['measure']} {a['size']} -> {a['ru']}"
                        + (f" (rules: {sorted({r['ru'] for r in hits})})" if hits else " (no such row)"))
    if rows:
        lines.append(f"Owner's decision of {((approved.get('decision') or {}).get('on')) or '?'}: "
                     f"{len(rows) - len(lost)} of {len(rows)} approved row(s) in the rules")
    if lost:
        problems.append(f"{len(lost)} approved row(s) changed or gone from the rules: {lost[:4]}")
    # the size chart photos show the rules' sizes
    try:
        import size_guides as sg
        mpath = Path(manifest_path or sg.MANIFEST)
        manifest = sg.load_manifest(mpath) if mpath.is_file() else None
    except Exception as e:
        manifest = None
        lines.append(f"note: size chart photos not compared ({type(e).__name__}: {e})")
    if manifest is None:
        lines.append("note: no size_guides/size_guides.json - size chart photos not compared")
    else:
        old, wrong, n = [], [], 0
        for key, e in sorted((manifest.get("charts") or {}).items()):
            if not isinstance(e, dict) or not measure_for(e.get("gender"), e.get("category")):
                continue
            n += 1
            if e.get("ru_rules") != table.get("rules_date"):
                old.append(key)
                continue
            for src, ru in e.get("ru_rule_sizes") or []:
                got = rule_for(e["brand"], e["gender"], e["category"], src, table)
                if not got or str(got["ru"]) != str(ru):
                    wrong.append(f"{key} {src}: photo {ru}, rule {got['ru'] if got else 'none'}")
        lines.append(f"Size chart photos: {n - len(old)} of {n} built with these rules")
        if old:
            problems.append(f"{len(old)} size chart photo(s) built before the rules of "
                            f"{table.get('rules_date')}: {old[:3]} (run python size_guides.py --no-hm-read)")
        if wrong:
            problems.append(f"{len(wrong)} size chart row(s) show another Russian size than the rule: {wrong[:3]}")
    # go-live state
    live = NEW_PRODUCTS_LIVE if live is None else live
    pushed = pushed_changes(log_path)
    lines.append(f"Live on Ozon: {len(pushed)} listing(s) changed so far; new listings "
                 + ("follow the rules (NEW_PRODUCTS_LIVE)" if live else "still get the old sizes (not live yet)"))
    if pushed and not live:
        problems.append(f"{len(pushed)} live listing(s) already carry the new sizes but new listings still get the "
                        "old ones: set ru_size_rules.NEW_PRODUCTS_LIVE = True")
    return lines, problems


def _near(body, want, tol=1.5):
    return bool(body) and abs(body[0] - want[0]) <= tol and abs(body[1] - want[1]) <= tol


def run_check():
    lines, problems = check()
    for line in lines:
        print(line)
    for p in problems:
        print(f"PROBLEM: {p}")
    print("Russian size rules OK" if not problems else f"Russian size rules: {len(problems)} problem(s)")
    return 1 if problems else 0


# --- CLI -------------------------------------------------------------------------------------------------

PLAN_COLUMNS = ("offer_id", "sku", "brand", "gender", "category", "size", "maker", "cur", "new", "held", "why",
                "via", "page", "colour", "name")


def write_plan(rows, skipped, source, now=None, json_path=None, csv_path=None):
    """ru_size_plan.json (the counts and every changed or held listing) and ru_size_plan.csv (the changes)."""
    doc = {"version": 1, "built_at": (now or datetime.now()).isoformat(timespec="seconds"), "source": source,
           "rules_date": RULES_DATE, "new_products_live": NEW_PRODUCTS_LIVE, "summary": summary(rows, skipped),
           "changes": [{k: r[k] for k in PLAN_COLUMNS} for r in rows if r["change"]],
           "held": [{k: r[k] for k in PLAN_COLUMNS} for r in rows if r["held"]]}
    json_path, csv_path = Path(json_path or PLAN_FILE), Path(csv_path or PLAN_CSV)
    tmp = json_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, json_path)
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(PLAN_COLUMNS)
        for r in doc["changes"]:
            w.writerow([r[k] for k in PLAN_COLUMNS])
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser(description="Russian sizes (Ozon attribute 4295) by the rules of 2026-12-19: "
                                             "plan only, changes nothing on Ozon.")
    ap.add_argument("--check", action="store_true", help="health check ru-size-rules (read-only, no Ozon call)")
    ap.add_argument("--records", help="a saved /v4/product/info/attributes list (JSON) instead of reading Ozon")
    ap.add_argument("--no-write", action="store_true", help="print only, no ru_size_plan.json / .csv")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if a.check:
        return run_check()
    if a.records:
        records = json.loads(Path(a.records).read_text(encoding="utf-8"))
        source = f"file {Path(a.records).name}"
    else:
        import size_guides as sg
        from ozon_client import call
        print("Reading the live listings from Ozon (read-only)...")
        records = sg.read_live_records(call)
        source = "Ozon, live"
    rows, skipped = plan(records)
    s = summary(rows, skipped)
    print(f"{len(records):,} live listing(s); {s['listings_with_a_rule']:,} M&S / H&M listing(s) with a size rule.")
    print(f"Would change: {s['changes']:,} listing(s) on {s['pages']:,} Ozon page(s) ({s['up']:,} to a bigger "
          f"Russian size, {s['down']:,} to a smaller one); {s['held']:,} held (page clash); {s['no_data']:,} left "
          "alone (Ozon's chart does not cover them).")
    for name, b in sorted(s["by_brand"].items()):
        print(f"  {name}: {b['changes']:,} of {b['listings']:,}")
    if s["via_other_charts"]:
        print(f"  {s['via_other_charts']:,} of the changes use the rule of the brand's other size charts (their own "
              "chart does not list the size)")
    for reason, n in list(s["skipped"].items())[:8]:
        print(f"  not looked at: {n:,} - {reason}")
    if not a.no_write:
        write_plan(rows, skipped, source)
        print(f"Wrote {PLAN_FILE.name} and {PLAN_CSV.name}.")
    print("Done (plan only). Nothing sent to Ozon. New listings: "
          + ("the rules are live." if NEW_PRODUCTS_LIVE else "still the old sizes (NEW_PRODUCTS_LIVE is False)."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
