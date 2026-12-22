"""
Oysho Turkey -> Ozon mapping (owner 2026-12-22: "we continue with Oysho ... Panties, pajamas, slippers are urgent
categories others are medium bras are never"). Pure apart from the Ozon dictionaries ozon_mapping already loads.

Same "skip rather than guess" rules as H&M (hm_catalog), with Oysho's own data (oysho_site.colour_records):
  - one Ozon product page per Oysho colour (10-digit article = display reference + colour id), offer_id
    OYSH-<article>-<size token>, 8292 = OYSH-<display reference digits> (the colours of one style on one page);
  - category / type: the shop's family first (FAMILY_RULES: Külot Paketi = panties, Parmak Arası Terlik =
    flip-flops, a "terlik" in Ayakkabı = house slippers, Sutyen = bra, bikini parts = swimwear, bags / hair /
    hats / shoes / sport gear = not added), else hm_catalog.classify on the Turkish name (the M&S / H&M cascade);
  - Russian size: letters XXS..3XL by the H&M table, trouser numbers EU + 6, socks universal; shoes: the EU number is
    the Russian size (4298, as the old hand-added Oysho slippers did), a pair size "36/37" gives two offers (36, 37);
  - colour: Oysho's Turkish colour name (upper case, Turkish letters) -> an Ozon colour value through OYSHO_COLORS,
    then hm_catalog's table, then the base colour word; nothing found -> skipped;
  - price: Oysho's lowest in-stock price in TRY x upload_to_ozon.TRY_TO_USD_RATE (every brand's upload rule);
  - stock: 2 for a size Oysho shows (visibilityValue SHOW), sizes not shown are not created.
"""
import re

BRAND_ID = 970951605            # Ozon brand dictionary "Oysho" (31)
BRAND_NAME = "Oysho"
PREFIX = "OYSH"
STOCK_IN = 2

# Ozon shoes (read 2026-12-22): "Повседневная обувь" 15621048; 8229 type value = the type id
CATEGORY_ID_SHOES = 15621048
TYPE_ID_SLIPPERS = 96766        # Тапочки
TYPE_ID_FLIPFLOPS = 91277       # Шлепанцы
ATTR_SHOE_SIZE = 4298           # Российский размер (dictionary 361)
SHOE_SIZE_IDS = {34: 23529, 35: 23533, 36: 23539, 37: 23545, 38: 23550, 39: 23554, 40: 23558, 41: 23566,
                 42: 23570, 43: 23575}
SHOE_DIMS = {"weight": 400, "depth": 30, "width": 20, "height": 10}
# attributes the shoe types take (read from Ozon 2026-12-22); clothing-only ones (care 4655, composition 4604,
# planting 4619, clothing material 4496) are left out
SHOE_ATTR_IDS = {4191, 4503, 10400, 23171, 8292, 10097, 9533, 4298, 9163, 10096, 8229, 31}

# label used for priorities ("Oysho/<label>") of the shoe types; clothing labels come from daily_plan
SHOE_LABELS = {TYPE_ID_SLIPPERS: "Slippers", TYPE_ID_FLIPFLOPS: "Flip-flops"}

# Owner 2026-12-22. Pajamas: Oysho Turkey sells none today (the rule stays for when it does).
DEFAULT_PRIORITIES = {
    "Oysho/Underwear": "urgent", "Oysho/Underwear Set": "urgent", "Oysho/Pajama": "urgent",
    "Oysho/Slippers": "urgent", "Oysho/Flip-flops": "urgent", "Oysho/Bra": "never",
}
DEFAULT_LEVEL = "medium"

# Families never added (not clothing the job builds, or a kind Ozon needs other attributes for)
SKIP_FAMILIES = {"çanta": "bag", "saç aksesuari": "hair accessory", "kap": "hat", "aksesuar": "accessory",
                 "spor": "sport shoes", "atki": "scarf", "bot": "boots", "eldiven": "gloves",
                 "güneş gözlüğü": "glasses", "tamamlayici": "accessory", "havlu": "towel", "parfüm": "perfume",
                 "kozmetikler": "cosmetics", "şemsiye": "umbrella", "": "no family (scarves, bandanas)"}


def tr_lower(text):
    return str(text or "").replace("I", "ı").replace("İ", "i").lower().replace("i̇", "i").replace("â", "a").strip()


# Oysho colour names (tr_lower) -> Ozon colour value (ozon_mapping._load_color_dict keys)
OYSHO_COLORS = {
    "kırmızı": "red", "canlı kırmızı": "red", "soluk kırmızı": "red", "sardunya kırmızısı": "red",
    "denizci mavisi": "dark blue", "gece mavisi": "dark blue", "koyu okyanus mavisi": "dark blue",
    "yaban mersini mavisi": "dark blue", "antrasit mavi": "dark blue",
    "açık ekru": "ivory", "soluk ekru": "ivory",
    "çikolata kahverengi": "chocolate", "çikolata": "chocolate", "koyu çikolata rengi": "chocolate",
    "kiremit": "Terracotta", "koyu kiremit": "Terracotta", "yanık turuncu": "Terracotta",
    "kızıl kahverengi": "reddish-brown", "maun": "reddish-brown",
    "çelik grisi": "grey", "çelik": "grey", "beton": "grey", "açık asfalt": "grey", "soluk antrasit": "grey",
    "kırçıllı gri": "Grey Melange", "kırçıllı orta gri": "Grey Melange", "melanj gri": "Grey Melange",
    "kırçıllı açık gri": "Light grey mélange", "açık kırçıllı gri": "Light grey mélange",
    "kırçıllı koyu gri": "Dark grey mélange", "melanj koyu gri": "Dark grey mélange",
    "koyu vizon": "taupe", "açık vizon": "taupe", "yumuşak vizon": "taupe", "kırçıllı vizon": "taupe",
    "orta vizon": "taupe", "taupe": "taupe",
    "hâki": "khaki", "haki": "khaki", "koyu haki": "khaki", "orta haki": "khaki", "kahverengi haki": "khaki",
    "soluk haki": "khaki", "kırçıllı haki": "khaki", "açık haki": "Light Khaki", "gri haki": "grey-green",
    "kakao": "cocoa", "orta mavi gri": "Grey-blue", "mavimsi gri": "Grey-blue", "gri mavi": "Grey-blue",
    "mavi gri": "Grey-blue", "çelik mavisi": "Grey-blue", "açık gri mavi": "Grey-blue",
    "orta mavimsi gri": "Grey-blue",
    "kum": "sandy", "kumlu": "sandy", "kırçıllı kum": "beige melange", "kırçıllı açık bej": "beige melange",
    "kömür grisi": "dark grey", "asfalt grisi": "dark grey", "asfalt": "dark grey", "fırtına": "dark grey",
    "açık lavanta mavi": "Lavender", "lavanta mavisi": "Lavender", "canlı lavanta": "Lavender",
    "şişe": "dark green", "kavrulmuş sarı": "mustard", "hardal": "mustard", "koyu sarı": "mustard",
    "çilek": "raspberry red", "frambuaz": "raspberry red", "erik": "plum", "koyu erik": "plum",
    "soluk erik": "plum", "açık sarı": "light yellow", "tereyağı": "light yellow", "yumuşak sarı": "light yellow",
    "soluk sarı": "light yellow", "bulut pembesi": "pale pink", "uçuk pembe": "pale pink",
    "soluk pembe": "pale pink", "koyu şarap kırmızısı": "wine", "gök mavisi": "light blue",
    "açık gri": "light grey", "ay grisi": "light grey", "boya mavisi": "blue", "mavimsi": "blue",
    "açık taş": "light beige", "taş": "grey beige", "boz": "grey beige", "boz gri": "grey beige",
    "açık boz": "grey beige", "soluk turuncu": "peach", "şeftali": "peach", "orta gri": "Medium Grey",
    "kavrulmuş": "light brown", "açık kavrulmuş": "light brown", "kırçıllı kavrulmuş": "light brown",
    "soluk kahverengi": "light brown", "kil kahvesi": "light brown", "nugat": "light brown",
    "sarı": "yellow", "orta sarı": "yellow", "yumurta sarısı": "yellow", "vanilya": "vanilla beige",
    "koyu devetüyü": "dark beige", "yulaf": "beige", "badem": "beige", "mor kahverengi": "brown",
    "kırçıllı kahverengi": "brown", "kestane": "brown", "toprak": "brown", "tütün kahvesi": "brown",
    "karamela": "Caramel", "karamel": "Caramel", "devetüyü": "Caramel", "kamel": "Caramel",
    "orta devetüyü": "Caramel", "açık deve tüyü": "Caramel", "altın kahverengi": "ginger", "konyak": "ginger",
    "konyak kahve": "ginger", "indigo": "indigo", "koyu indigo": "indigo", "okyanus": "Blue-sea",
    "su yeşili": "mint turquoise", "antrasit gri": "Anthracite", "koyu antrasit": "Anthracite",
    "sarımsı yeşil": "pistachio", "pembe bej": "nude", "pembe vizon": "nude", "kirli pembe": "Dusty Rose",
    "vintage pembe": "Dusty Rose", "koyu gül kurusu": "Dusty Rose", "cordovan kırmızı": "burgundy",
    "soluk bordo": "burgundy", "vizon gri": "brown-grey", "toz leylak": "lilac", "eflatun": "lilac",
    "toz eflatun": "lilac", "moka": "mocha", "mokka": "mocha", "zümrüt rengi": "emerald",
    "koyu zümrüt": "emerald", "açık zümrüt": "emerald green", "zümrüt yeşili": "emerald green",
    "elma yeşili": "light green", "misket limonu yeşili": "light green", "patlıcan": "aubergine",
    "koyu nugat": "dark brown", "soluk yeşil": "pale green", "canlı koyu mavi": "Cobalt Blue",
    "kobalt": "Cobalt Blue", "mavi yeşil": "turquoise green", "kiraz": "cherry red", "pralin": "coffee",
    "kahve": "coffee", "koyu mor": "Dark Purple", "bakır": "copper", "kırçıllı mavi": "Blue Melange",
    "kraliyet mavisi": "bright blue", "ultramarin": "bright blue", "sis mavisi": "pale blue",
    "soluk orta mavi": "pale blue", "toz mavi": "pale blue", "şampanya": "Champagne", "gümüş": "silver",
    "leopar": "Leopard", "bronz": "bronze", "pudra pembesi": "Pink Powder", "pastel pembe": "Pastel Pink",
    "gül pembesi": "pink", "yumuşak pembe": "Soft Pink", "grafit": "graphite", "koyu denim": "navy blue denim",
    "orta denim": "Jeans", "açık denim": "Jeans", "mürekkep mavisi": "ink", "buz": "Blue Ice",
    "sütlaç": "cream", "parlak mavi": "bright blue", "lacıvert": "dark blue",
}
# endings of a "<thing> <colour>sı" phrase -> the base colour word hm_catalog knows
BASE_WORDS = {"mavisi": "mavi", "mavi": "mavi", "grisi": "gri", "gri": "gri", "yeşili": "yeşil", "yeşil": "yeşil",
              "pembesi": "pembe", "pembe": "pembe", "kırmızısı": "kırmızı", "kırmızı": "kırmızı",
              "kahvesi": "kahverengi", "kahverengi": "kahverengi", "sarısı": "sarı", "sarı": "sarı",
              "moru": "mor", "mor": "mor", "beyaz": "beyaz", "siyah": "siyah", "bej": "bej", "lacivert": "lacivert"}
SOFT_WORDS = {"soluk", "orta", "yumuşak", "canlı", "kırçıllı", "melanj", "toz", "uçuk"}


def oysho_color(name):
    """-> Ozon colour value or None (never guessed beyond the base colour word)."""
    import hm_catalog as hc
    t = re.sub(r"\s+", " ", tr_lower(name))
    if not t or not re.search(r"[a-zçğıöşü]", t):
        return None
    if t in OYSHO_COLORS:
        return OYSHO_COLORS[t]
    hit = hc.hm_color(t)
    if hit:
        return hit
    words = [w for w in t.split("/")[0].split() if w not in SOFT_WORDS]
    if words:
        rest = " ".join(words)
        if rest in OYSHO_COLORS:
            return OYSHO_COLORS[rest]
        hit = hc.hm_color(rest)
        if hit:
            return hit
        base = BASE_WORDS.get(words[-1])
        if base:
            return hc.hm_color(base)
    return None


def family_key(rec):
    return tr_lower(rec.get("family"))


def classify(rec):
    """-> (description_category_id, type_id, label, reason). reason set = not added."""
    import hm_catalog as hc
    import daily_plan
    from ozon_mapping import EXTRA_TYPES, TYPE_ID_BRA, TYPE_ID_PANTIES, TYPE_ID_PANTIES_SET
    fam, name = family_key(rec), tr_lower(rec.get("name"))
    if fam in SKIP_FAMILIES:
        return None, None, None, f"not added: {SKIP_FAMILIES[fam]}"
    if fam == "parmak arasi terlik":
        return CATEGORY_ID_SHOES, TYPE_ID_FLIPFLOPS, SHOE_LABELS[TYPE_ID_FLIPFLOPS], None
    if fam == "ayakkabı":
        if "terlik" in name:
            return CATEGORY_ID_SHOES, TYPE_ID_SLIPPERS, SHOE_LABELS[TYPE_ID_SLIPPERS], None
        return None, None, None, "not added: shoes (only slippers so far)"
    if fam == "sutyen":
        cat, tid = hc.classify("sütyen")
        return cat, tid, "Bra", None
    if fam in ("bikini pantolon", "bikini sütyeni", "mayo"):
        cat, tid = EXTRA_TYPES["Swimwear"]
        return cat, tid, "Swimwear", None
    cat, tid = hc.classify(rec.get("name"))
    if fam == "külot paketi":          # every item of the family is a multipack (2'li / 3'lü / 5'li)
        cat, tid = hc.classify("2'li külot")
    elif fam == "içeri" and tid != TYPE_ID_PANTIES:
        cat, tid = hc.classify("külot")
    if fam == "tayt" and not tid:
        cat, tid = EXTRA_TYPES["Leggings"]
    if not tid:
        return None, None, None, "category not mapped"
    label = daily_plan.category_label_for_type(tid)
    if not label:
        return None, None, None, "category not mapped"
    if tid == TYPE_ID_BRA:
        label = "Bra"
    return cat, tid, label, None


def is_shoe(type_id):
    return type_id in (TYPE_ID_SLIPPERS, TYPE_ID_FLIPFLOPS)


def sizes_for(rec, type_id, in_stock_only=True):
    """-> ([{label, size_id, ru, token, attr, in_stock}], unmapped labels) for the in-stock sizes (all sizes with
    in_stock_only=False: the stock job). attr = the size attribute id (4295 clothing / 4298 shoes)."""
    import hm_catalog as hc
    from ozon_mapping import ATTR_SIZE, TYPE_ID_SOCKS
    out, unmapped = [], []
    for z in rec.get("sizes") or []:
        if in_stock_only and not z.get("in_stock"):
            continue
        stock_flag = bool(z.get("in_stock"))
        label = str(z.get("label") or "").strip()
        if is_shoe(type_id):
            nums = [int(n) for n in re.findall(r"\d+", label)]
            if not nums or any(n not in SHOE_SIZE_IDS for n in nums) or len(nums) > 2 or "," in label:
                unmapped.append(label)
                continue
            for n in nums:
                out.append({"label": label, "size_id": SHOE_SIZE_IDS[n], "ru": str(n), "token": str(n),
                            "attr": ATTR_SHOE_SIZE, "in_stock": stock_flag})
            continue
        lab = "XXL" if label.upper() == "2XL" else label
        sid, ru, token = hc.ru_size(lab, is_socks=(type_id == TYPE_ID_SOCKS), type_id=type_id)
        if not sid:
            unmapped.append(label)
            continue
        out.append({"label": label, "size_id": sid, "ru": ru, "token": token, "attr": ATTR_SIZE,
                    "in_stock": stock_flag})
    by_token = {}
    for s in out:                      # one offer per offer_id token; in stock when any of its labels is
        if s["token"] in by_token:
            by_token[s["token"]]["in_stock"] = by_token[s["token"]]["in_stock"] or s["in_stock"]
        else:
            by_token[s["token"]] = s
    return list(by_token.values()), unmapped


def group_of(rec):
    return f"{PREFIX}-{re.sub(r'[^0-9]', '', str(rec.get('display_reference') or ''))}"


def offer_id(rec, token):
    return f"{PREFIX}-{rec['article']}-{token}"


def article_of_offer(oid):
    """OYSH-7593896800-XS -> '7593896800'; None for any other offer id."""
    m = re.match(r"^OYSH-(\d{10})-", str(oid or ""))
    return m.group(1) if m else None


def on_ozon_index(offer_ids):
    """Every Oysho-looking offer id on Ozon (live + archived) -> (articles, digit strings). The new offers carry the
    10-digit article; the old hand-added ones (OYSH-2013/598/990-XL, OYS-1048/180-VIZON-V3, SML-OYS-...) carry the
    display reference with slashes, sometimes the colour id."""
    arts, digits = set(), set()
    for oid in offer_ids:
        if "OYS" not in str(oid).upper():
            continue
        a = article_of_offer(oid)
        if a:
            arts.add(a)
            continue
        for grp in re.findall(r"\d+(?:/\d+)+", str(oid)):
            d = grp.replace("/", "")
            (arts if len(d) == 10 else digits).add(d)
    return arts, digits


def is_on_ozon(rec, index):
    """True when this colour is on Ozon: its article in a new offer, or (old offers) the article digits, or the
    style's display reference digits in an old offer without a colour (colour can't be told apart: on Ozon)."""
    arts, digits = index
    art = rec.get("article") or ""
    if art in arts:
        return True
    ref = re.sub(r"\D", "", str(rec.get("display_reference") or ""))
    return bool(ref) and ref in digits
