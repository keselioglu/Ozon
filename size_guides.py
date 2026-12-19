"""
Size chart images in Russian for every live category, M&S and H&M separately (owner 2026-12-18: "i want this
size chart as jpeg for every category for ms and hm seperately. after we will add these to live ozon products
as product photo. so make it russian. first put them in UI w translations next to photo and i will give go to
add to products").

This step only BUILDS the charts: nothing is sent to Ozon. Adding them to the products waits for the owner's go.

  1. Live categories: every live offer's brand (offer_id prefix), gender (attribute 9163) and Ozon type
     (daily_plan.CATEGORY_LABELS) from Ozon's /v4/product/info/attributes (read-only) -> one chart per
     brand x gender x category with live offers (clothing only; home / shoes / unknown types are left out).
  2. M&S: the tables of https://www.marksandspencer.com.tr/size-chart (one page; MS_SPECS says which table
     each category uses).
  3. H&M: H&M's own size guide service, the one the product page's "Beden kılavuzu" opens:
     /pxa/v1/tr_tr/hm/sizeguide/<article> (headline, how-to-measure steps, the Normal / Long tables, the
     measurement drawing), read in the H&M Chrome (hm_site.HMBrowser, hidden) for 1-3 live articles of each
     category; the guide most of them share is used. Cached in size_guides/hm_guides.json for HM_CACHE_DAYS.
  4. Every Turkish text -> Russian through size_guide_ru.TRANSLATIONS (written and checked by hand, no machine
     translation); a text without a translation is listed and its chart is not drawn. Every size table gets a
     "Российский размер" column (owner 2026-12-18 "add russian sizes for all size charts"): the Russian size of
     the size rules the owner approved on 2026-12-19 (ru_size_rules.json, apply_ru_rules: the size each brand size
     gets on Ozon, by the body measurement on Ozon's own size chart), so the chart shows the Russian size the
     buyer picks on Ozon; socks the Russian shoe size (ru_size_value). M&S charts get H&M's body drawings (owner:
     "for m&s we can use same icons body shapes as HM"), each M&S step numbered like the drawing's marker
     (MS_DRAWINGS).
  5. size_guide_image.render() -> size_guides/<key>.jpg (1200 x 1600, 3:4 like Ozon's clothing photos), with the
     brand's logo on top (size_guide_assets/) and "Таблица размеров коллекции <brand>" under it. A product photo
     has no small text (owner 2026-12-18): photo_chart keeps only the step titles and no notes, tables of the same
     sizes are merged (merge_blocks / merge_rows), and the smallest text is held to MIN_TEXT_PX.
  6. size_guides/size_guides.json: one entry per chart (brand, gender, category, titles, the source, the
     Turkish -> Russian pairs shown in the app, live offers, status "awaiting_go"). An owner decision kept in the
     old file (status / approved_at) is carried over on a rebuild.

Run: python size_guides.py [--brand M&S|H&M] [--no-hm-read] [--force-hm]. H&M is not read during the 00:05-05:00
new-products window (its slow H&M read) unless --force-hm.
"""
import argparse
import html as htmlmod
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "size_guides"
MANIFEST = OUT_DIR / "size_guides.json"
HM_CACHE = OUT_DIR / "hm_guides.json"
HM_IMG_DIR = OUT_DIR / "hm_drawings"
MS_URL = "https://www.marksandspencer.com.tr/size-chart"
HM_GUIDE_PATH = "/pxa/v1/tr_tr/hm/sizeguide/{article}"
HM_CACHE_DAYS = 30
HM_SAMPLES = 2               # live articles read per H&M category (MIXED_LABELS: 3)
HM_MIXED_LABELS = {"Underwear Set", "Underwear", "Swimwear", "Swim Shorts", "Pajama", "Clothing Set", "Bodysuit"}
HM_GAP_S = 2.5               # between two H&M size guide reads
HM_PER_BROWSER = 20          # reads per H&M session, then a new one (H&M allows ~43 product pages a session)
HM_QUIET = ("00:05", "05:00")   # the new products job's slow H&M read

GENDERS = {"Женский": "women", "Мужской": "men"}
GENDER_RU = {"women": "женская", "men": "мужская"}
GENDER_TR = {"women": "Kadın", "men": "Erkek"}
OTHER_TYPE_LABELS = {970948371: "Shapewear"}
# categories that get no chart: home, shoes and accessories (no clothing size guide)
NOT_CLOTHING = {"Bathrobe"}

STATUS_AWAITING = "awaiting_go"


def log(msg=""):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# --- 1. live categories ----------------------------------------------------------------------------

def label_for_type(type_id):
    import daily_plan
    return daily_plan.CATEGORY_LABELS.get(type_id) or OTHER_TYPE_LABELS.get(type_id)


def gender_of(record):
    for a in record.get("attributes") or []:
        if a.get("id") == 9163:
            vals = [v.get("value") for v in a.get("values") or []]
            return GENDERS.get(vals[0]) if len(vals) == 1 else None
    return None


HM_ARTICLE_RE = re.compile(r"HM-(\d{10})")


def group_live(records):
    """/v4/product/info/attributes records -> {(brand, gender, label): {"offers": n, "articles": Counter}}.
    Pure. Offers of another brand, without one gender, or of a type without a clothing label are left out."""
    import daily_plan
    out = defaultdict(lambda: {"offers": 0, "articles": Counter()})
    for r in records:
        oid = r.get("offer_id") or ""
        brand = daily_plan.brand_for_offer_id(oid)
        if brand not in ("M&S", "H&M"):
            continue
        gender = gender_of(r)
        label = label_for_type(r.get("type_id"))
        if not gender or not label or label in NOT_CLOTHING:
            continue
        g = out[(brand, gender, label)]
        g["offers"] += 1
        m = HM_ARTICLE_RE.search(oid)
        if m:
            g["articles"][m.group(1)] += 1
    return dict(out)


def read_live_records(call):
    """Every live (not archived) offer's attributes (read-only): product ids from /v3/product/list, then
    /v4/product/info/attributes 1000 at a time."""
    pids, last_id = [], ""
    while True:
        r = call("/v3/product/list", {"filter": {"visibility": "ALL"}, "limit": 1000, "last_id": last_id})
        items = (r.get("result") or {}).get("items") or []
        pids.extend(i["product_id"] for i in items)
        last_id = (r.get("result") or {}).get("last_id") or ""
        if not items or not last_id:
            break
    out = []
    for i in range(0, len(pids), 1000):
        r = call("/v4/product/info/attributes",
                 {"filter": {"product_id": pids[i:i + 1000], "visibility": "ALL"}, "limit": 1000})
        out.extend(r.get("result") or [])
    return out


# --- 2. M&S: the size chart page ---------------------------------------------------------------------

TAG_RE = re.compile(r"<[^>]+>")


def clean(fragment):
    s = re.sub(r"<br\s*/?>", " ", fragment, flags=re.I)
    s = TAG_RE.sub("", s)
    return re.sub(r"\s+", " ", htmlmod.unescape(s)).strip()


def parse_tables(page):
    """-> [rows] for every <table> of the page, rowspan / colspan filled in (M&S writes the letter size once
    for two UK sizes: "S" over 8 and 10). Pure."""
    tables = []
    for tb in re.findall(r"<table.*?</table>", page, re.S | re.I):
        grid, carry = [], {}          # carry: column -> (text, rows left)
        for tr in re.findall(r"<tr.*?</tr>", tb, re.S | re.I):
            row, col = [], 0
            cells = re.findall(r"<t([hd])([^>]*)>(.*?)</t[hd]>", tr, re.S | re.I)
            ci = 0
            while ci < len(cells) or col in carry:
                if col in carry:
                    text, left = carry[col]
                    row.append(text)
                    if left <= 1:
                        del carry[col]
                    else:
                        carry[col] = (text, left - 1)
                    col += 1
                    continue
                _, attrs, inner = cells[ci]
                ci += 1
                text = clean(inner)
                rs = re.search(r'rowspan\s*=\s*["\']?(\d+)', attrs, re.I)
                cs = re.search(r'colspan\s*=\s*["\']?(\d+)', attrs, re.I)
                for _ in range(int(cs.group(1)) if cs else 1):
                    if rs and int(rs.group(1)) > 1:
                        carry[col] = (text, int(rs.group(1)) - 1)
                    row.append(text)
                    col += 1
            if any(row):
                grid.append(row)
        if grid:
            tables.append(grid)
    return tables


def find_table(tables, header, nth=0, first_cell=None, exact=False):
    """The nth table whose first row starts with `header` (exact: is `header`), case and spaces ignored. With
    first_cell, only tables whose first row is that one caption cell, matched on the row after it. Pure."""
    norm = lambda xs: [re.sub(r"\s+", " ", x).strip().lower() for x in xs]  # noqa: E731
    want = norm(header)
    hits = []
    for t in tables:
        if first_cell:   # a caption row (one cell, or one cell spread over the columns)
            if not (t and set(c for c in norm(t[0]) if c) == set(norm([first_cell]))):
                continue
            rows = t[1:]
        else:
            rows = t
        if not rows:
            continue
        head = norm([c for c in rows[0] if c != ""] if exact else rows[0])
        if (head == want) if exact else (head[:len(want)] == want):
            hits.append(rows)
    return hits[nth] if len(hits) > nth else None


def transpose(rows):
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    return [list(c) for c in zip(*rows)]


CM_RE = re.compile(r"(?<=\d)\s*cm\b", re.I)


def tidy_value(v):
    """'78 cm' -> '78', '81 cm - 86 cm' / '8 - 10' -> '81–86' / '8–10', '14 inç' -> '14″', 'XL (X Beden)' -> 'XL';
    headings keep their '(cm)'. Pure."""
    v = CM_RE.sub("", v or "").strip()
    v = re.sub(r"(?<=\d)\s*inç\b", "″", v, flags=re.I)
    v = re.sub(r"(\d)\s*-\s*(\d)", r"\1–\2", v)
    v = re.sub(r"\s*\((X[- ]?Beden)\)", "", v)
    return v.strip()


# Each M&S chart: tables (header to find, optional nth / first_cell / transpose / columns kept), the
# measuring steps and notes (Turkish, as on the page). Category -> chart in MS_CHART_FOR.
MS_TEXT = {
    "chest_w": "Kol altlarından göğsünüzün en geniş yerine yatay bir çizgi oluşturacak şekilde ölçünüz.",
    "waist_w": "Bel kıvrımlarınızın etrafını ölçünüz.",
    "hip_w": "Ayaklarınız bitişik pozisyondayken kalçanızın en geniş yerini ölçünüz.",
    "leg_w": "Çıplak ayakla bacağınız üst iç kısmından topuğunuzun içine kadar ölçünüz.",
    "neck_m": "Yakanın oturduğu boyun çevrenizi ölçün.",
    "chest_m": "Mezurayı koltuk altlarınıza denk gelicek şekilde göğsünüzün en geniş bölgesinden ölçün.",
    "waist_m": "Doğal bel genişliğinizi ölçün.",
    "leg_m": "Pantolon ağından, paçanızın ayakkabınızda denk gelmesini istediğiniz yere kadar ölçün.",
    "body": ("Kıyafetleriniz yerine, vücudunuzun ölçüsünü almak size daha doğru sonuçlar verecektir. Beden "
             "kılavuzunda belirtilen ölçüler vücut ölçüleri olup, giysi ölçüleri değildir."),
    "fit_w": ("Kadın giyim bedenlerimiz yukarıdaki vücut ölçülerine uyacak şekilde tasarlanmıştır. Giysilerin "
              "kalıbı, kesim, model ve kumaşa göre değişkenlik gösterebilir."),
    "leg_note": "*Pantolon iç bacak uzunlukları modele göre değişkenlik gösterebilir.",
    "leg_note_m": "*Pantolon paça boyları modele göre değişkenlik gösterebilir.",
    "shirt_m": "Bedenler boyun ölçümüne göre belirlenir, standart S, M, L boyutlamamıza göre değil.",
}
MS_STEP_TITLES = {"chest_w": "Göğüs", "waist_w": "Bel", "hip_w": "Basen", "leg_w": "İç bacak uzunluğu",
                  "neck_m": "Boyun çevresi", "chest_m": "Göğüs", "waist_m": "Bel", "leg_m": "İç bacak uzunluğu"}

# H&M's measurement drawings on the M&S charts (owner 2026-12-18: "for m&s we can use same icons body shapes as
# HM for relevant categories"): drawing -> (H&M's image, the drawing's marker number for each M&S step). A step
# the drawing has no marker for (a man's neck) is listed with a dot. Socks get none (M&S gives no foot length).
HM_DRAWING_BASE = "https://image.hm.com/content/dam/Customer-Service/Sizeguide/sizeguide-2021/"
MS_DRAWINGS = {
    "women_upper": (HM_DRAWING_BASE + "Size guide _ Women _ Upper body_Meternity Upper body_1.png",
                    {"chest_w": 1, "waist_w": 2, "hip_w": 4}),
    "women_full": (HM_DRAWING_BASE + "Size guide _ Women _ Full body_Full Maternity body_1.png",
                   {"chest_w": 1, "waist_w": 2, "hip_w": 4, "leg_w": 5}),
    "women_lower": (HM_DRAWING_BASE + "Size guide _ Women _ Lower body_Meternity lower body_1.png",
                    {"waist_w": 1, "hip_w": 2, "leg_w": 3}),
    "men_upper": (HM_DRAWING_BASE + "Size guide _ Man _ Upper body_1.png", {"chest_m": 1, "waist_m": 2}),
    "men_lower": (HM_DRAWING_BASE + "Size guide _ Men _ Lower body_1.png", {"waist_m": 1, "leg_m": 3}),
}

# Table options: header (the first row starts with it; exact: is it), nth (the nth such table on the page),
# first_cell (the table's caption row), skip_rows (rows dropped before transpose), transpose (sizes are columns
# on the page), eu_from_uk (adds the EU size, UK + 28 as the page's own conversion table), header_row (the
# first row after all that, when the page's own is a caption or misleading), title (a line above the table).
W_TOP = ["BEDEN", "BEDEN (İNGİLTERE)", "AVRUPA BEDENİ", "GÖĞÜS (cm)", "BEL (cm)"]
W_BOTTOM = ["BEDEN", "BEDEN (İNGİLTERE)", "AVRUPA BEDENİ", "BEL (cm)", "BASEN (cm)"]
W_DRESS = ["BEDEN", "AVRUPA BEDENİ", "GÖĞÜS (CM)", "BEL (CM)", "BASEN (CM)"]
M_WAIST = ["BEDEN", "BEDEN (İNGİLTERE - inç)", "AVRUPA BEDENİ", "BEL ÖLÇÜSÜ (cm)"]
M_UNDERWEAR = {"header": ["İç Giyim", "Beden"], "skip_rows": 1, "transpose": True,
               "header_row": ["Beden", "Bel (cm)"], "ru": ("letter", 0)}
M_CHEST = {"header": ["Beden", "Göğüs (cm)"], "nth": 1, "ru": ("letter", 0)}   # nth 0: a coat table, no heading
MS_CHARTS = {
    "w_tops": {"headline": "KADIN ÜSTLER (SWEATSHIRT, BLUZ, GÖMLEK VB.)", "tables": [{"header": W_TOP, "ru": ("eu", 2)}],
               "steps": ["chest_w", "waist_w"], "notes": ["body", "fit_w"], "drawing": "women_upper"},
    "w_jackets": {"headline": "KADIN CEKETLER VE MONTLAR İÇİN BEDEN TABLOLARI",
                  "tables": [{"header": ["Beden", "6", "8", "10"], "first_cell": "Ceketler & Montlar",
                              "transpose": True, "eu_from_uk": True,
                              "header_row": ["BEDEN (İNGİLTERE)", "AVRUPA BEDENİ", "GÖĞÜS (cm)", "BEL (cm)",
                                             "BASEN (cm)"], "ru": ("eu", 1)}],
                  "steps": ["chest_w", "waist_w", "hip_w"], "notes": ["body", "fit_w"], "drawing": "women_upper"},
    "w_trousers": {"headline": "KADIN PANTOLON & JEAN",
                   "tables": [{"header": W_BOTTOM, "ru": ("eu", 2)},
                              {"header": ["Paça Boyu"], "header_row": ["Paça Boyu", "İç bacak uzunluğu (cm)"]}],
                   "steps": ["waist_w", "hip_w", "leg_w"], "notes": ["body", "leg_note"], "drawing": "women_lower"},
    "w_bottoms": {"headline": "KADIN PANTOLON & JEAN", "tables": [{"header": W_BOTTOM, "ru": ("eu", 2)}],
                  "steps": ["waist_w", "hip_w"], "notes": ["body", "fit_w"], "drawing": "women_lower"},
    "w_dress": {"headline": "ELBİSE", "tables": [{"header": W_DRESS, "ru": ("eu", 1)}],
                "steps": ["chest_w", "waist_w", "hip_w"], "notes": ["body", "fit_w"], "drawing": "women_full"},
    "w_nightwear": {"headline": "PİJAMA ALTI, PİJAMA TAKIMI", "tables": [{"header": W_DRESS, "ru": ("eu", 1)}],
                    "steps": ["chest_w", "waist_w", "hip_w"], "notes": ["body", "fit_w"], "drawing": "women_full"},
    "w_knickers": {"headline": "KADIN KÜLOTLAR",
                   "tables": [{"header": ["BEDEN", "BEDEN (İNGİLTERE - inç)", "AVRUPA BEDEN", "BEL (cm)",
                                          "BASEN (cm)"],
                               "header_row": ["BEDEN", "BEDEN (İNGİLTERE)", "AVRUPA BEDENİ", "BEL (cm)",
                                              "BASEN (cm)"], "ru": ("eu", 2)}],
                   "steps": ["waist_w", "hip_w"], "notes": ["body"], "drawing": "women_lower"},
    "w_socks": {"headline": "AYAKKABI",
                "tables": [{"header": ["BEDEN", "AVRUPA BEDENİ"], "exact": True, "ru": ("shoe", 1),
                            "header_row": ["Ayakkabı bedeni (İngiltere)", "Ayakkabı bedeni (Avrupa)"]}],
                "steps": [], "notes": []},
    "m_tops": {"headline": "SWEATSHIRT, T-SHIRT, KAZAK, HIRKA", "tables": [M_CHEST],
               "steps": ["chest_m"], "notes": ["body"], "drawing": "men_upper"},
    "m_shirts": {"headline": "ERKEK GÖMLEK BEDEN ÖLÇÜM TABLOSU",
                 "tables": [{"header": ["Beden", "Boyun Çevresi (İNGİLTERE)", "Boyun Çevresi (cm)", "Göğüs (cm)",
                                        "Kol Boyu (cm)"], "ru": ("letter", 0)}],
                 "steps": ["chest_m", "neck_m"], "notes": ["shirt_m", "body"], "drawing": "men_upper"},
    "m_trousers": {"headline": "ERKEK PANTOLON",
                   "tables": [{"header": M_WAIST, "ru": ("letter", 0)},
                              {"header": ["PAÇA BOYLARI (İNGİLTERE - inç)", "PAÇA BOYLARI (cm)"],
                               "header_row": ["Paça boyu (İngiltere)", "İç bacak uzunluğu (cm)"]}],
                   "steps": ["waist_m", "leg_m"], "notes": ["body", "leg_note_m"], "drawing": "men_lower"},
    "m_bottoms": {"headline": "ERKEK PANTOLON", "tables": [{"header": M_WAIST, "ru": ("letter", 0)}],
                  "steps": ["waist_m"], "notes": ["body"], "drawing": "men_lower"},
    "m_underwear": {"headline": "ERKEK İÇ GİYİM İÇİN BEDEN TABLOLARI", "tables": [M_UNDERWEAR],
                    "steps": ["waist_m"], "notes": ["body"], "drawing": "men_lower"},
    "m_nightwear": {"headline": "ERKEK İÇ GİYİM",
                    "tables": [{**M_CHEST, "title": "Üst"}, {**M_UNDERWEAR, "title": "Alt"}],
                    "steps": ["chest_m", "waist_m"], "notes": ["body"], "drawing": "men_upper"},
    "m_socks": {"headline": "AYAKKABI",
                "tables": [{"header": ["İNGİLTERE BEDENİ", "AVRUPA BEDENİ"], "exact": True, "ru": ("shoe", 1),
                            "header_row": ["Ayakkabı bedeni (İngiltere)", "Ayakkabı bedeni (Avrupa)"]}],
                "steps": [], "notes": []},
}

MS_CHART_FOR = {
    "women": {
        **{c: "w_tops" for c in ("Blouse", "Shirt", "Top", "T-Shirt", "Sweater", "Sweatshirt", "Hoodie",
                                 "Cardigan", "Tank Top", "Waistcoat", "Polo")},
        **{c: "w_jackets" for c in ("Jacket", "Coat", "Down Jacket", "Parka", "Blazer", "Windbreaker")},
        "Trousers": "w_trousers", "Jeans": "w_trousers", "Leggings": "w_trousers",
        "Shorts": "w_bottoms", "Skirt": "w_bottoms",
        "Dress": "w_dress", "Jumpsuit": "w_dress", "Dungarees": "w_dress",
        "Pajama": "w_nightwear", "Nightgown": "w_nightwear",
        **{c: "w_knickers" for c in ("Underwear", "Underwear Set", "Shapewear", "Underskirt")},
        "Socks": "w_socks",
    },
    "men": {
        **{c: "m_tops" for c in ("T-Shirt", "Top", "Sweater", "Sweatshirt", "Hoodie", "Cardigan", "Tank Top",
                                 "Polo", "Jacket", "Coat", "Down Jacket", "Parka", "Windbreaker", "Waistcoat")},
        "Shirt": "m_shirts", "Trousers": "m_trousers", "Jeans": "m_trousers", "Shorts": "m_bottoms",
        "Underwear": "m_underwear", "Underwear Set": "m_underwear", "Pajama": "m_nightwear",
        "Socks": "m_socks",
    },
}
UK_TO_EU = {str(uk): str(uk + 28) for uk in range(4, 32, 2)}   # M&S: 6 -> 34 ... 26 -> 54 (the page's own table)


def ms_chart(spec_key, tables):
    """One M&S chart from the page's tables -> {headline, blocks [{title, rows}], steps [(title, text)], notes}
    or raises LookupError naming the table not found. Pure."""
    spec = MS_CHARTS[spec_key]
    blocks = []
    for t in spec["tables"]:
        rows = find_table(tables, t["header"], t.get("nth", 0), t.get("first_cell"), t.get("exact", False))
        if rows is None:
            raise LookupError(f"M&S size chart page: no table starting {t['header']} (chart {spec_key})")
        rows = [list(r) for r in rows][t.get("skip_rows", 0):]
        if t.get("transpose"):
            rows = transpose(rows)
        if t.get("eu_from_uk") and rows:
            rows = [[rows[0][0], "AVRUPA BEDENİ", *rows[0][1:]]] + \
                   [[r[0], UK_TO_EU.get(r[0], ""), *r[1:]] for r in rows[1:]]
        if t.get("header_row"):
            rows[0] = list(t["header_row"])
        width = len(rows[0])
        rows = [[tidy_value(c) for c in (r + [""] * (width - len(r)))[:width]] for r in rows]
        rows = [r for r in rows[:1] + [r for r in rows[1:] if any(r)]]
        blocks.append({"title": t.get("title"), "rows": rows, "ru": t.get("ru")})
    steps = [(MS_STEP_TITLES[s], MS_TEXT[s]) for s in spec["steps"]]
    drawing, markers = MS_DRAWINGS.get(spec.get("drawing"), (None, {}))
    return {"headline": spec["headline"], "blocks": blocks, "steps": steps,
            "notes": [MS_TEXT[n] for n in spec["notes"]], "drawing": drawing,
            "step_numbers": [markers.get(s) for s in spec["steps"]] if drawing else None, "source": MS_URL}


# --- Russian sizes (owner 2026-12-18: "add russian sizes for all size charts") --------------------------------
# A chart's Russian size is the one the buyer picks on Ozon (attribute 4295).
# Owner 2026-12-19 ("we will do all these changes ... update size charts locally"): for every category sized by a
# body measure (tops, dresses, bottoms, underwear ...) that is the size of the approved size rules,
# ru_size_rules.json: apply_ru_rules() puts it on the block as "ru_values", one per row, and ru_sizes() shows it.
# The live listings get the same sizes in the product edit that adds the chart (size_chart_push.py).
# The old table below (ru_size_value) is what the listings carried before, and stays for what has no body-size
# rule:
#   letter: ozon_mapping.LETTER_TO_RU_SIZE (XXS 40, XS 42, S 44, M 46, L 48, XL 50, XXL 52, 3XL 54 ...), men too
#           (upload_to_ozon / hm_catalog.ru_size); M&S's XXXL / XXXXL are 3XL / 4XL;
#   eu:     EU + 6 (M&S "36 (UK 8)" = UK + 34 = 42, hm_catalog's numeric rule: H&M "38" = 44);
#   shoe:   socks are "universal" on Ozon, so a socks chart shows the Russian SHOE size, EU - 1 (EU 39 = 38).
# A block's "ru" = (rule, column of the source size); the column goes in right after the table's first column.
RU_HEAD = {"letter": "Российский размер", "eu": "Российский размер", "shoe": "Российский размер обуви"}
LETTER_ALIASES = {"XXXL": "3XL", "XXXXL": "4XL", "XXXXXL": "5XL", "2XL": "XXL"}
NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")


def _ru_num(x, rule):
    if rule == "eu":
        return str(int(x) + 6) if x == int(x) and 30 <= x <= 70 and int(x) % 2 == 0 else None
    if rule == "shoe" and 15 <= x <= 52:
        return f"{x - 1:g}"
    return None


def ru_size_value(value, rule):
    """The Russian size for one source size cell, or None. 'S' -> '44', 'XXXL' -> '54' (letter); '36' -> '42',
    '36–38' -> '42–44' (eu); '39.5' -> '38.5' (shoe). Pure."""
    v = re.sub(r"\s+", "", str(value or "")).upper()
    if not v:
        return None
    if rule == "letter":
        import ozon_mapping
        return ozon_mapping.LETTER_TO_RU_SIZE.get(LETTER_ALIASES.get(v, v))
    nums = NUM_RE.findall(v)
    if rule not in ("eu", "shoe") or not nums or len(nums) > 2 or re.search(r"[A-Z]", v):
        return None
    out = [_ru_num(float(n.replace(",", ".")), rule) for n in nums]
    return "–".join(dict.fromkeys(out)) if all(out) else None


def ru_sizes(block):
    """[(source size, Russian size)] for a block's rows (header left out), or [] when it has no "ru" rule. The
    Russian size is the block's "ru_values" (the approved size rules, apply_ru_rules) when it has them, else the
    old table's (ru_size_value). Pure."""
    spec = block.get("ru")
    if not spec:
        return []
    rule, col = spec
    given = block.get("ru_values")
    out = []
    for i, r in enumerate(block["rows"][1:]):
        src = r[col] if col < len(r) else ""
        out.append((r[0], (given[i] if i < len(given) else None) if given is not None
                    else ru_size_value(src, rule)))
    return out


def apply_ru_rules(brand, gender, label, chart, rules=None):
    """Owner 2026-12-19: the chart's Russian sizes are the approved size rules' (ru_size_rules.json), not the old
    table's. Sets "ru_values" on every size table of the chart (in place) and returns (pairs, problems): pairs =
    [[brand size, Russian size]] the photo shows (kept in the manifest as ru_rule_sizes, compared with the rules by
    the ru-size-rules check), problems = texts for the build. A category without a body-size rule (socks) is left
    as it is: ([], []). `rules`: the rules table (default: the file)."""
    import ru_size_rules as rr
    pairs, problems = [], []
    for b in chart["blocks"]:
        col = rr.chart_ru_column(brand, gender, label, b.get("ru"), b["rows"], rules)
        if col is None:
            continue
        b["ru_values"] = col["values"]
        pairs += [p for p in col["pairs"] if p not in pairs]
        if col["missing"]:
            problems.append(f"{brand} {gender} {label}: no Russian size rule for {', '.join(col['missing'][:6])} "
                            "(run python ru_size_build.py)")
    return pairs, problems


def with_ru_column(block, rows):
    """`rows` (the block's rows, maybe already in Russian) with the "Российский размер" column after the first
    column; a row without one shows "—". Unchanged when the block has no rule or no row gets a Russian size.
    -> (rows, index of the new column or None). Pure."""
    pairs = ru_sizes(block)
    if not pairs or not any(ru for _, ru in pairs):
        return rows, None
    head = RU_HEAD[block["ru"][0]]
    out = [[rows[0][0], head, *rows[0][1:]]]
    for r, (_, ru) in zip(rows[1:], pairs):
        out.append([r[0], ru or "—", *r[1:]])
    return out, 1


def read_ms_page(fetch=None):
    if fetch is None:
        import cloudscraper
        s = cloudscraper.create_scraper()
        fetch = lambda url: s.get(url, timeout=60)   # noqa: E731
    r = fetch(MS_URL)
    r.raise_for_status()
    return r.text


# --- 3. H&M: the size guide service ------------------------------------------------------------------

JS_FETCH_TEXT = """async (url) => {
  try { const r = await fetch(url, {credentials: 'include'});
        return {status: r.status, text: r.status === 200 ? await r.text() : ''}; }
  catch (e) { return {status: 0, text: String(e)}; }
}"""

GUIDE_PARTS = ("One", "Two", "Three", "Four")
HM_KEEP_BLOCK = "normal"   # the regular sizes we sell; H&M's maternity (Hamile), petite (Minyon), long (Uzun) left out
MATERNITY_DRAWING = re.compile(r"m[ae]ternity", re.I)   # H&M's drawing then has a maternity figure on the right


def hm_text(s):
    """H&M's text tidied: the stray combining dot of 'Hami̇le' / 'bedeni̇' removed, the maternity remark
    '(HAMİLELİK: ...)' dropped (no maternity table is shown), spaces and line breaks collapsed. Pure."""
    s = str(s or "").replace("̇", "")
    s = re.sub(r"\(\s*HAMİLELİK[^)]*\)", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip()


def hm_step_text(desc):
    """'Bel: Belini en dar kısmından ölç.' -> 'Belini en dar kısmından ölç.' (the step's title already says it). Pure."""
    return re.sub(r"^[^\s:]+(?:\s+[^\s:]+){0,2}:\s+", "", hm_text(desc))


def hm_rows(rows):
    """H&M puts the sizes across (a column per size); the photo is portrait, so sizes go down: one row per size,
    the corner cell 'Beden'. Pure."""
    rows = transpose(rows)
    if rows and rows[0] and not rows[0][0]:
        rows[0][0] = "Beden"
    return rows


def hm_ru_rule(rows, kind):
    """The Russian size rule of an H&M table (sizes down the rows): letters in the 'Beden' column, else EUR
    numbers (+6), the footwear guide's EUR shoe sizes (-1). Pure."""
    first = (rows[0][0] if rows and rows[0] else "").strip().casefold()
    if first == "beden":
        return ("letter", 0)
    if first == "eur":
        return ("shoe" if "footwear" in str(kind or "").casefold() else "eu", 0)
    return None


def hm_chart(guide):
    """One H&M size guide (the service's first item) -> chart dict, or None when it has no table. Only the
    regular-size table (HM_KEEP_BLOCK; else the first), sizes down the rows; steps without a title are notes.
    Pure."""
    if isinstance(guide, list):
        guide = guide[0] if guide else None
    if not isinstance(guide, dict):
        return None
    blocks = []
    for part in GUIDE_PARTS:
        data = guide.get(f"sizeGuide{part}")
        if not data:
            continue
        for d in data:
            rows = [[tidy_value(hm_text(c)) for c in (r.get("row") or [])] for r in d.get("sizeTableData") or []]
            rows = [r for r in rows if any(r)]
            if rows:
                blocks.append({"title": hm_text(guide.get(f"sizeGuide{part}Label")) or None, "rows": rows})
    if not blocks:
        return None
    kept = [b for b in blocks if (b["title"] or "").casefold() == HM_KEEP_BLOCK] or blocks[:1]
    blocks = [{"title": None, "rows": hm_rows(b["rows"])} for b in kept[:1]]
    for b in blocks:
        b["ru"] = hm_ru_rule(b["rows"], guide.get("sizeGuideType"))
    steps, notes = [], []
    for i in guide.get("introComponentItems") or []:
        title, desc = hm_text(i.get("title")), hm_step_text(i.get("description"))
        if title:
            steps.append((title, desc))
        elif desc:
            notes.append(re.sub(r"^[-–•]\s*", "", desc))
    notes += [hm_text(t) for t in (guide.get("introInformationText"), guide.get("bannerText")) if hm_text(t)]
    return {"headline": hm_text(guide.get("headline")), "blocks": blocks, "steps": steps, "notes": notes,
            "drawing": guide.get("imgSrc") or None, "type": guide.get("sizeGuideType"), "source": None}


def guide_signature(chart):
    return json.dumps([chart["headline"], [b["rows"] for b in chart["blocks"]]], ensure_ascii=False)


def load_hm_cache(now=None):
    now = now or datetime.now()
    try:
        data = json.loads(HM_CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    keep = {}
    for art, e in (data.get("articles") or {}).items():
        try:
            if now - datetime.fromisoformat(e["read_at"]) <= timedelta(days=HM_CACHE_DAYS):
                keep[art] = e
        except (KeyError, TypeError, ValueError):
            continue
    return keep


def save_hm_cache(entries):
    OUT_DIR.mkdir(exist_ok=True)
    tmp = HM_CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "articles": entries}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, HM_CACHE)


def in_hm_quiet(now=None):
    now = now or datetime.now()
    m = now.hour * 60 + now.minute
    a, b = [int(x[:2]) * 60 + int(x[3:]) for x in HM_QUIET]
    return a <= m < b


def hm_samples(groups):
    """{(gender, label): [article, ...]} to read: the articles with most live offers. Pure."""
    out = {}
    for (brand, gender, label), g in groups.items():
        if brand != "H&M":
            continue
        n = 3 if label in HM_MIXED_LABELS else HM_SAMPLES
        seen, arts = set(), []
        for art, _ in g["articles"].most_common():
            if art[:7] not in seen:
                seen.add(art[:7])
                arts.append(art)
            if len(arts) >= n:
                break
        out[(gender, label)] = arts
    return out


def read_hm_guides(articles, cache, browser_factory=None, sleep=time.sleep, save=None):
    """Read the size guide of every article not in `cache` (in place: cache[article] = {read_at, guide,
    status}) in ONE H&M Chrome, a new H&M session (cookies cleared, renew_session) every HM_PER_BROWSER reads:
    2026-12-18 a 4th Chrome started a minute after the 3rd never opened its port and the run hung. save(cache)
    after every read. Stops at the first 403 / 429. Then the drawings. -> reads done."""
    todo = [a for a in articles if a not in cache]
    missing_drawings = {src for src in wanted_drawings(cache) if not drawing_path(src).exists()}
    if not todo and not missing_drawings:
        return 0
    if browser_factory is None:
        import hm_site
        browser_factory = lambda: hm_site.HMBrowser(hidden=True, fresh_start=True, renew=False,   # noqa: E731
                                                    lock_wait_s=600)
    done = 0
    with browser_factory() as b:
        for art in todo:
            if done and done % HM_PER_BROWSER == 0:
                b.renew_session(log=log)
            r = b.page.evaluate(JS_FETCH_TEXT, "https://www2.hm.com" + HM_GUIDE_PATH.format(article=art))
            done += 1
            status = r.get("status")
            if status in (403, 429):
                log(f"  ! H&M answered {status} for the size guide of {art} - stopping the H&M reads")
                break
            guide = None
            if status == 200:
                try:
                    guide = json.loads(r.get("text") or "null")
                except ValueError:
                    guide = None
            cache[art] = {"read_at": datetime.now().isoformat(timespec="seconds"), "status": status,
                          "guide": guide}
            if save:
                save(cache)
            log(f"  H&M size guide {art}: HTTP {status}"
                + (f", {(hm_chart(guide) or {}).get('headline') or 'no table'}" if status == 200 else ""))
            sleep(HM_GAP_S)
        for src in sorted(s for s in wanted_drawings(cache) if not drawing_path(s).exists()):
            fetch_drawing(b.page, src)
    return done


def wanted_drawings(cache):
    """Every drawing a chart uses: the H&M guides' own and the ones the M&S charts borrow (MS_DRAWINGS). Pure."""
    out = {src for e in cache.values() for src in [(hm_chart(e.get("guide")) or {}).get("drawing")] if src}
    return out | {src for src, _ in MS_DRAWINGS.values()}


def drawing_path(src):
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", src.rsplit("/", 1)[-1])
    return HM_IMG_DIR / name


def fetch_drawing(page, src):
    """H&M's measurement drawing (image.hm.com) -> size_guides/hm_drawings/<name>; never raises."""
    path = drawing_path(src)
    if path.exists():
        return path
    try:
        HM_IMG_DIR.mkdir(parents=True, exist_ok=True)
        r = page.request.get(src.replace(" ", "%20"), timeout=30000)
        if r.ok:
            path.write_bytes(r.body())
            return path
        log(f"  ! drawing {src}: HTTP {r.status}")
    except Exception as e:   # the chart is drawn without it
        log(f"  ! drawing {src}: {type(e).__name__}: {str(e)[:120]}")
    return None


def pick_guide(arts, cache):
    """The chart for these articles -> (chart, {article: signature}) or (None, ...): a letter-size guide (XS, S,
    M ... with the EUR sizes in it) before a numeric one (EUR 32, 34 ... only), H&M's regular line before its
    Divided teen line ("slender..."), then the one most articles share, then the first read. Pure."""
    charts, sig_of = {}, {}
    for a in arts:
        e = cache.get(a) or {}
        c = hm_chart(e.get("guide")) if e.get("status") == 200 else None
        if c:
            s = guide_signature(c)
            charts.setdefault(s, c)
            sig_of[a] = s
    if not charts:
        return None, sig_of
    counts = Counter(sig_of.values())
    order = list(charts)
    def rank(s):   # noqa: E306
        kind = str(charts[s].get("type") or "")
        return (not kind.endswith("Numeric"), not kind.startswith("slender"), counts[s], -order.index(s))
    return charts[max(order, key=rank)], sig_of


# --- 4-6. translate, draw, manifest ------------------------------------------------------------------

def chart_key(brand, gender, label):
    b = {"M&S": "ms", "H&M": "hm"}[brand]
    return f"{b}_{gender}_{re.sub(r'[^a-z0-9]+', '_', label.lower()).strip('_')}"


def merge_blocks(blocks):
    """Tables that list the same sizes, one after the other, become one table side by side (M&S men's pyjamas:
    tops by chest, bottoms by waist -> one table with both); the second table's title goes. Pure."""
    out = []
    for b in blocks:
        prev = out[-1] if out else None
        if prev and prev["rows"] and b["rows"] and len(prev["rows"]) == len(b["rows"]) and \
                [r[0] for r in prev["rows"][1:]] == [r[0] for r in b["rows"][1:]]:
            out[-1] = {**prev, "title": None,
                       "rows": [list(r1) + list(r2[1:]) for r1, r2 in zip(prev["rows"], b["rows"])]}
        else:
            out.append(dict(b))
    return out


def photo_chart(chart):
    """What the photo shows (owner 2026-12-18: "these will be product photos no small text, either make em bigger
    or remove if not needed"): the steps' titles only (the drawing shows where to measure), no notes, tables of the
    same sizes merged (merge_blocks). Pure, idempotent."""
    given = chart.get("step_numbers")
    steps, numbers = [], []
    for i, (title, _desc) in enumerate(chart.get("steps") or []):
        if title:
            steps.append((title, ""))
            numbers.append(given[i] if given and i < len(given) else None)
    return {**chart, "steps": steps, "step_numbers": numbers if given else None, "notes": [],
            "blocks": merge_blocks(chart["blocks"])}


NUM_TEXT = re.compile(r"^[\d.,–\s″\"]+$")


def merge_values(vals):
    """One cell for rows merged into one: '14″', '14,5″' -> '14–14,5″'; '36', '39–40' -> '36–40'; the same value
    stays; other text is joined with ' / '. Pure."""
    vals = [v for v in vals if v]
    if not vals or all(v == vals[0] for v in vals):
        return vals[0] if vals else ""
    if all(NUM_TEXT.match(v) for v in vals):
        nums = [float(n.replace(",", ".")) for v in vals for n in re.findall(r"\d+(?:[.,]\d+)?", v)]
        fmt = lambda x: f"{x:g}".replace(".", ",")   # noqa: E731
        lo, hi = min(nums), max(nums)
        unit = "″" if any("″" in v or '"' in v for v in vals) else ""
        return (fmt(lo) if lo == hi else f"{fmt(lo)}–{fmt(hi)}") + unit
    return " / ".join(dict.fromkeys(vals))


def merge_rows(rows, ru_col):
    """Rows one after the other with the same size and the same Russian size become one row (M&S men's shirts list
    S, S, M, M ... by half-inch neck sizes; the products are sold as S, M, L): fewer, bigger rows. Pure."""
    if ru_col is None or len(rows) < 3:
        return rows
    out = [rows[0]]
    group = []
    for r in rows[1:] + [None]:
        if group and (r is None or (r[0], r[ru_col]) != (group[0][0], group[0][ru_col])):
            out.append([merge_values([g[c] for g in group]) for c in range(len(group[0]))])
            group = []
        if r is not None:
            group.append(r)
    return out


def texts_of(chart):
    """Every Turkish text the image shows, in order, without repeats (numbers and sizes left out). Pure."""
    import size_guide_ru as ru
    chart = photo_chart(chart)
    out = []
    def add(t):   # noqa: E306
        if t and ru.needs_translation(t) and t not in out:
            out.append(t)
    for t, d in chart["steps"]:
        add(t)
        add(d)
    for b in chart["blocks"]:
        add(b.get("title"))
        for r in b["rows"]:
            for c in r:
                add(c)
    for n in chart["notes"]:
        add(n)
    return out


def build_entry(brand, gender, label, chart, offers, prior=None, now=None):
    """Manifest entry; raises size_guide_ru.Untranslated when a text has no translation. Pure apart from the
    translation table."""
    import size_guide_ru as ru
    texts = texts_of(chart)
    gaps = ru.missing(texts)
    if gaps:
        raise ru.Untranslated(gaps)
    pairs = [[t, ru.translate(t)] for t in texts]
    entry = {
        "key": chart_key(brand, gender, label), "brand": brand, "gender": gender, "category": label,
        "title_ru": ru.chart_title(brand, gender, label),
        "headline_tr": chart["headline"], "source": chart.get("source"), "live_offers": offers,
        "translations": pairs, "status": STATUS_AWAITING, "built_at": (now or datetime.now()).isoformat(
            timespec="seconds"), "file": f"{chart_key(brand, gender, label)}.jpg",
        "articles": chart.get("articles"), "drawing": chart.get("drawing"),
        "ru_sizes": chart_ru_sizes(chart),
    }
    if chart.get("ru_rules"):     # apply_ru_rules ran: the rules' date and what the photo shows per brand size
        entry["ru_rules"] = chart["ru_rules"]
        entry["ru_rule_sizes"] = chart.get("ru_rule_sizes") or []
    if prior and prior.get("status") and prior["status"] != STATUS_AWAITING:
        entry["status"] = prior["status"]
        for k in ("approved_at", "pushed_at"):
            if k in prior:
                entry[k] = prior[k]
    return entry


def ru_chart(brand, gender, label, chart):
    """The chart with every text in Russian (for the image)."""
    import size_guide_ru as ru
    t = lambda s: ru.translate(s) if s and ru.needs_translation(s) else s   # noqa: E731
    step_title = lambda s: re.sub(r",\s*см$", "", t(s) or "")   # noqa: E731  "Обхват талии, см" -> "Обхват талии"
    cell = lambda s: re.sub(r"(?<=\d)\.(?=\d)", ",", t(s) or "")   # noqa: E731  82.5 -> 82,5 (Russian decimal comma)
    src = chart.get("drawing") or ""
    chart = photo_chart(chart)
    blocks = []
    for b in chart["blocks"]:
        rows, ru_col = with_ru_column(b, [[cell(c) for c in r] for r in b["rows"]])
        if ru_col is not None:   # "38.5" -> "38,5" in the new column too (its heading is Russian already)
            rows = rows[:1] + [r[:ru_col] + [re.sub(r"(?<=\d)\.(?=\d)", ",", r[ru_col])] + r[ru_col + 1:]
                               for r in rows[1:]]
        blocks.append({"title": t(b.get("title")), "rows": merge_rows(rows, ru_col), "ru_col": ru_col})
    return {
        "brand": brand, "title": ru.chart_title(brand, gender, label),
        "collection": ru.collection_line(brand),
        # no "Мерки тела в сантиметрах" line: every centimetre column says ", см" (owner 2026-12-18: no text the
        # photo doesn't need)
        "subtitle": None,
        "steps": [(step_title(a), "") for a, _b in chart["steps"]],
        "step_numbers": chart.get("step_numbers"),
        "blocks": blocks,
        "notes": [],
        "drawing": str(drawing_path(src)) if src and drawing_path(src).exists() else None,
        "drawing_crop": 0.5 if MATERNITY_DRAWING.search(src) else None,   # only the regular figure (left half)
    }


def chart_ru_sizes(chart):
    """Every (source size, Russian size) the chart's tables show, without repeats, in order. Pure."""
    out = []
    for b in chart["blocks"]:
        for pair in ru_sizes(b):
            if pair[1] and list(pair) not in out:
                out.append(list(pair))
    return out


def load_manifest(path=MANIFEST):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("charts"), dict) else {"charts": {}}
    except (OSError, ValueError):
        return {"charts": {}}


def save_manifest(data, path=MANIFEST):
    path = Path(path)
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


TURKISH_ONLY = re.compile(r"[ğışçöüİĞŞÇÖÜ]")
CYRILLIC = re.compile(r"[А-Яа-яЁё]")
KNOWN_STATUS = {STATUS_AWAITING, "approved", "pushed"}
IMAGE_SIZE = (1200, 1600)
# The smallest text allowed on a chart photo, in pixels (owner 2026-12-18: "no small text"); the same number as
# size_guide_image.MIN_PX (a test keeps them equal), here so the check needs no Pillow import.
MIN_TEXT_PX = 21


def check(manifest_path=MANIFEST, out_dir=None, app_helpers=None):
    """Health check size-charts: -> (lines, problems). Read-only: the manifest, the JPEGs and the app's helpers.
    A problem: no manifest / no chart; a chart's JPEG missing, not a JPEG or not 1200 x 1600; a chart without a
    Russian title or with a pair whose Russian is empty, has Turkish letters or no Cyrillic (sizes and numbers
    excepted); a chart without Russian sizes, or drawn without its measuring drawing; a chart whose smallest text
    is under MIN_TEXT_PX (or not recorded); texts the build could not translate; an unknown status; the app's
    helpers failing."""
    import size_guide_ru as ru
    out_dir = Path(out_dir) if out_dir else Path(manifest_path).parent
    lines, problems = [], []
    if not Path(manifest_path).is_file():
        return lines, [f"no {Path(manifest_path).name}: run python size_guides.py"]
    data = load_manifest(manifest_path)
    charts = data.get("charts") or {}
    if not charts:
        problems.append(f"{Path(manifest_path).name} has no chart")
    by = Counter(e.get("brand") for e in charts.values() if isinstance(e, dict))
    lines.append(f"Size charts: {len(charts)} (M&S {by.get('M&S', 0)}, H&M {by.get('H&M', 0)}), built "
                 f"{data.get('built_at') or '?'}; status " + ", ".join(
                     f"{k} {v}" for k, v in sorted(Counter(e.get("status") for e in charts.values()
                                                           if isinstance(e, dict)).items())))
    try:
        from PIL import Image
    except ImportError:
        Image = None
        lines.append("note: Pillow not installed - image sizes not checked")
    for key, e in sorted(charts.items()):
        if not isinstance(e, dict):
            problems.append(f"{key}: not a chart entry")
            continue
        path = out_dir / (e.get("file") or "")
        if not e.get("file") or not path.is_file():
            problems.append(f"{key}: image {e.get('file')} missing")
        elif Image is not None:
            try:
                with Image.open(path) as im:
                    if im.format != "JPEG" or im.size != IMAGE_SIZE:
                        problems.append(f"{key}: image is {im.format} {im.size[0]}x{im.size[1]}, not JPEG "
                                        f"{IMAGE_SIZE[0]}x{IMAGE_SIZE[1]}")
            except Exception as ex:   # a broken file
                problems.append(f"{key}: image unreadable ({type(ex).__name__})")
        if not e.get("title_ru") or not CYRILLIC.search(e.get("title_ru")):
            problems.append(f"{key}: no Russian title")
        if e.get("status") not in KNOWN_STATUS:
            problems.append(f"{key}: unknown status {e.get('status')!r}")
        bad = []
        for pair in e.get("translations") or []:
            tr, ru_text = (list(pair) + ["", ""])[:2] if isinstance(pair, (list, tuple)) else ("", "")
            ru_text = str(ru_text or "")
            if (not ru_text.strip() or TURKISH_ONLY.search(ru_text)
                    or (ru.needs_translation(ru_text) and not CYRILLIC.search(ru_text))):
                bad.append(str(tr)[:40])
        if bad:
            problems.append(f"{key}: {len(bad)} text(s) without proper Russian: {bad[:3]}")
        if not e.get("ru_sizes"):
            problems.append(f"{key}: no Russian sizes (owner 2026-12-18: every chart shows them)")
        if e.get("drawing_drawn") is False:
            problems.append(f"{key}: drawn without its measuring drawing")
        px = e.get("min_text_px")
        if not isinstance(px, int) or px < MIN_TEXT_PX:
            problems.append(f"{key}: smallest text {px if px is not None else 'not recorded'} px, under "
                            f"{MIN_TEXT_PX} px (owner 2026-12-18: no small text on the photo)")
    for p in data.get("problems") or []:
        problems.append(f"build: {p}")
    if data.get("untranslated"):
        problems.append(f"{len(data['untranslated'])} text(s) the build could not translate, their charts not "
                        f"drawn: {data['untranslated'][:3]}")
    if app_helpers is not None:
        try:
            rows = app_helpers["size_chart_rows"](data)
            summary, _extra = app_helpers["size_chart_summary"](data)
            for e in list(charts.values())[:3]:
                app_helpers["size_chart_pairs"](e)
            no_ru_line = [k for k, e in charts.items() if isinstance(e, dict) and e.get("ru_sizes")
                          and "size_chart_ru_line" in app_helpers and not app_helpers["size_chart_ru_line"](e)]
            if no_ru_line:
                problems.append(f"the app's Size Charts tab shows no Russian sizes for {no_ru_line[:3]}")
            if charts and len(rows) != len(charts):
                problems.append(f"the app's Size Charts tab lists {len(rows)} of {len(charts)} charts")
            lines.append(f"App: {summary}")
        except Exception as ex:
            problems.append(f"the app's Size Charts helpers failed: {type(ex).__name__}: {ex}")
    return lines, problems


def app_helpers():
    """The Size Charts tab's pure helpers from planner_ui.pyw (no window opened)."""
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("planner_ui_check", str(HERE / "planner_ui.pyw"))
    spec = importlib.util.spec_from_loader("planner_ui_check", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return {n: getattr(mod, n) for n in ("size_chart_rows", "size_chart_summary", "size_chart_pairs",
                                         "size_chart_ru_line")}


def run_check():
    try:
        helpers = app_helpers()
    except Exception as ex:
        helpers = None
        lines, problems = check()
        problems.append(f"planner_ui.pyw could not be loaded: {type(ex).__name__}: {ex}")
    else:
        lines, problems = check(app_helpers=helpers)
    for line in lines:
        print(line)
    for p in problems:
        print(f"PROBLEM: {p}")
    print("Size charts OK" if not problems else f"Size charts: {len(problems)} problem(s)")
    return 1 if problems else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--brand", choices=["M&S", "H&M"])
    ap.add_argument("--no-hm-read", action="store_true", help="use only the cached H&M size guides")
    ap.add_argument("--force-hm", action="store_true", help="read H&M also during the 00:05-05:00 window")
    ap.add_argument("--check", action="store_true", help="health check size-charts (read-only, no Ozon / H&M call)")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):   # Cyrillic and Turkish in a Windows console
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if args.check:
        return run_check()
    import size_guide_image
    import size_guide_ru as ru
    from ozon_client import call

    log("Reading live offers' attributes from Ozon (read-only)...")
    groups = group_live(read_live_records(call))
    log(f"{sum(g['offers'] for g in groups.values()):,} live clothing offers in {len(groups)} brand x gender x "
        "category group(s)")
    old = load_manifest()
    charts, problems, notes, missing = {}, [], [], set()

    if args.brand in (None, "M&S"):
        log(f"M&S: reading {MS_URL}")
        tables = parse_tables(read_ms_page())
        log(f"M&S: {len(tables)} table(s) on the page")
        for (brand, gender, label), g in sorted(groups.items()):
            if brand != "M&S":
                continue
            spec = MS_CHART_FOR.get(gender, {}).get(label)
            if not spec:
                problems.append(f"M&S {gender} {label}: no M&S size chart for this category ({g['offers']} offers)")
                continue
            try:
                c = ms_chart(spec, tables)
            except LookupError as e:
                problems.append(str(e))
                continue
            charts[(brand, gender, label)] = (c, g["offers"])

    if args.brand in (None, "H&M"):
        cache = load_hm_cache()
        samples = hm_samples(groups)
        want = [a for arts in samples.values() for a in arts]
        if args.no_hm_read:
            log("H&M: cached size guides only (--no-hm-read)")
        elif in_hm_quiet() and not args.force_hm:
            log(f"H&M: not read {HM_QUIET[0]}-{HM_QUIET[1]} (the new products job reads H&M slowly then); "
                "cached size guides only")
        else:
            todo = [a for a in want if a not in cache]
            log(f"H&M: {len(want)} article(s) to look at, {len(todo)} not read in the last {HM_CACHE_DAYS} days")
            read_hm_guides(want, cache, save=save_hm_cache)
            save_hm_cache(cache)
        for (gender, label), arts in sorted(samples.items()):
            c, sig_of = pick_guide(arts, cache)
            offers = groups[("H&M", gender, label)]["offers"]
            if not c:
                states = {a: (cache.get(a) or {}).get("status") for a in arts}
                problems.append(f"H&M {gender} {label}: no size guide read for {states} ({offers} offers)")
                continue
            if len(set(sig_of.values())) > 1:
                notes.append(f"H&M {gender} {label}: the {len(sig_of)} articles read use {len(set(sig_of.values()))} "
                             f"different H&M size guides; {c['headline']} ({c.get('type')}) is used")
            c["articles"] = sorted(sig_of)
            c["source"] = "https://www2.hm.com" + HM_GUIDE_PATH.format(article=sorted(sig_of)[0])
            charts[("H&M", gender, label)] = (c, offers)

    out = {"version": 1, "built_at": datetime.now().isoformat(timespec="seconds"),
           "charts": {k: v for k, v in old["charts"].items()
                      if args.brand and v.get("brand") != args.brand}}
    drawn = 0
    try:      # owner 2026-12-19: the Russian sizes of the approved size rules
        import ru_size_rules
        rules = ru_size_rules.load_table()
    except Exception as e:
        rules = None
        problems.append(f"Russian size rules not readable ({type(e).__name__}: {e}): the charts show the old "
                        "table's sizes (run python ru_size_build.py)")
    for (brand, gender, label), (c, offers) in sorted(charts.items()):
        key = chart_key(brand, gender, label)
        if rules is not None:
            pairs, rule_problems = apply_ru_rules(brand, gender, label, c, rules)
            problems.extend(rule_problems)
            if pairs:
                c["ru_rules"], c["ru_rule_sizes"] = rules.get("rules_date"), pairs
        try:
            entry = build_entry(brand, gender, label, c, offers, old["charts"].get(key))
        except ru.Untranslated as e:
            missing.update(e.texts)
            problems.append(f"{brand} {gender} {label}: {len(e.texts)} text(s) without a Russian translation")
            continue
        rc = ru_chart(brand, gender, label, c)
        if c.get("drawing"):
            entry["drawing_drawn"] = bool(rc["drawing"])
            if not rc["drawing"]:
                problems.append(f"{brand} {gender} {label}: drawing {c['drawing'].rsplit('/', 1)[-1]} not downloaded "
                                "(run without --no-hm-read outside 00:05-05:00 to fetch it)")
        size_guide_image.render(rc, OUT_DIR / entry["file"])
        stats = size_guide_image.photo_stats(rc)
        entry["min_text_px"] = stats["min_text_px"]
        if not stats["fits"]:
            problems.append(f"{brand} {gender} {label}: the chart does not fit the photo at the smallest scale")
        elif (stats["min_text_px"] or 0) < MIN_TEXT_PX:
            problems.append(f"{brand} {gender} {label}: text of {stats['min_text_px']} px on the photo, under "
                            f"{MIN_TEXT_PX} px")
        out["charts"][key] = entry
        drawn += 1
    out["problems"] = problems
    out["notes"] = notes
    out["untranslated"] = sorted(missing)
    save_manifest(out)
    for n in notes:
        log(f"note: {n}")
    for p in problems:
        log(f"PROBLEM: {p}")
    for t in sorted(missing):
        log(f"  untranslated: {t}")
    by = Counter(e["brand"] for e in out["charts"].values())
    log(f"Done. Size charts: {drawn} drawn (M&S {by.get('M&S', 0)}, H&M {by.get('H&M', 0)}), "
        f"{len(problems)} problem(s), {len(notes)} note(s), {len(missing)} untranslated text(s) -> {OUT_DIR}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
