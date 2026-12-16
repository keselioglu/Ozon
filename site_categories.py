"""
Department / category / Ozon category of every product on the M&S and H&M pages the product list reads
(site_products.py). Owner 2026-12-15: "map everything in the urls", one row per department x category x
brand in the app's New Product Adding table, each with an urgent / medium / never priority.

Two kinds of category:
  * supported -- a Women product whose category the 03:00 job can already build (daily_plan.CATEGORY_LABELS,
    via the same ozon_mapping.resolve_category_and_type() cascade the upload uses). Its priority key stays
    "<brand>/<label>" (product_rules.cat_key), so the saved priorities keep working.
  * everything else -- a Men / Kids product, or a kind the job can't build yet (Bra, Jeans, Shoes, ...). Its
    category comes from RULES below (first match on the lower-case Turkish / English name wins). The job never
    adds these; the priority is saved (key "<department>/<brand>/<category>", default never) so the owner
    can say which ones to build next.
Kids (KIDS_RE on the name) is checked first: an M&S "Çocuk T-shirt" used to count as a women's T-Shirt.

"Skip rather than guess" still holds for the upload: only `supported` products become candidates, and those
use the upload's own cascade. RULES only label the table.
"""
import re

import daily_plan
import ozon_mapping

WOMEN, MEN, KIDS = "Women", "Men", "Kids"
MEN_PREFIX = "Men "   # an H&M men's product of a job category: label "Men T-Shirt" (= run_new_products.MEN_PREFIX)
DEPARTMENTS = (WOMEN, MEN, KIDS, "Shoes", "Accessories", "Beauty", "Home", "Pets")
OTHER = "Other (to confirm)"
KIDS_RE = re.compile(r"çocuk|bebek|\byaş\b|\(\d[^)]*\bay\)|\bay\)|\bkız\b|erkek çocuk|ilk sütyenim|yenidoğan")

# (regex on the lower-case name, category, Ozon category, Ozon type_id or None = to confirm, department or
# None = the product's own Women / Men / Kids). Order matters: home and beauty first (their names hold
# clothing words: "Yastık Kılıfı", "Body Losyonu"), "çanta süsü" before the Christmas "süsü", sunglasses
# ("Çerçeveli ... Gözlüğü") before photo frames.
_R = [
    (r"eau de|parf[uü]m|\bedt\b|\bedp\b|vücut spreyi", "Perfume", "Eau de Toilette", 93405, "Beauty"),
    (r"krem|losyon|el yıkama|bakım seti|duş jeli|sabun|pudra|balm|vücut yağı", "Body care",
     "Skin Care Balm, Lotion, Milk", 93873, "Beauty"),
    (r"yılbaşı ağacı(?! süs)|yapay yılbaşı", "Christmas tree", "Artificial Christmas tree", 92805, "Home"),
    (r"çanta süsü", "Bag charm", "Keychain", 87458885, "Accessories"),
    (r"süsü|\bsüs\b|yılbaşı|noel|led ışık|dekorasyon|çelengi|küresi|takvimi|biblo", "Christmas & decor",
     "Christmas Tree Decoration", 95421, "Home"),
    (r"mumluk", "Candle holder", "Candlestick", 95737, "Home"),
    (r"\bmum\b|mum seti|candle", "Candle", "Candle", 95741, "Home"),
    (r"oda spreyi|oda kokusu|kumaş spreyi|diffuser|difüzör|aroma yağ|ortam kokusu|koku yağı|apothecary yağı",
     "Home fragrance", "Aroma Diffuser", 92718, "Home"),
    (r"vazo|saksı|sürahi|demlik|fincan|bardak|süzgeç|kavanoz|kesme tahtası|spatula|şişesi|altlığı|sepet|"
     r"yapay çiçek|hava bitkisi|sukulent|fırçalığı|servis seti|yemek takımı|çatal|kaşık", "Other home",
     "(to confirm)", None, "Home"),
    (r"nevresim", "Bedding set", "Bedding Set", 92603, "Home"),
    (r"çarşaf", "Bed sheet", "Bedsheet", 92612, "Home"),
    (r"yastık kılıfı", "Pillowcase", "Pillowcase", 92606, "Home"),
    (r"kırlent", "Cushion", "Decorative Pillow", 92620, "Home"),
    (r"yorgan", "Duvet", "Blanket", 92616, "Home"),
    (r"yastık|yatak koruyucu", "Pillow", "Pillow", 92619, "Home"),
    (r"havlu(?! kumaş)|havlusu", "Towel", "Towel for Bath", 970865037, "Home"),
    (r"paspas", "Bath mat", "(to confirm)", None, "Home"),
    (r"kupa\b", "Mug", "Mug", 92499, "Home"),
    (r"tabağı|\btabak\b", "Plate", "Plate", 92528, "Home"),
    (r"kase", "Bowl", "Bowl", 92506, "Home"),
    (r"tava|tencere|tepsi", "Cookware", "Frying Pan", 92462, "Home"),
    (r"saklama kabı", "Food container", "Food Container", 93712, "Home"),
    (r"fotoğraf çerçeve", "Photo frame", "Photo Frame", 115946973, "Home"),
    (r"valiz", "Suitcase", "Suitcase", 115945552, "Accessories"),
    (r"köpek|evcil|kedi", "Pet clothing", "(to confirm)", None, "Pets"),
    # shoes
    (r"sandalet|espadril", "Sandals", "Sandals", 91264, "Shoes"),
    (r"çizme", "Boots", "Boots", 91239, "Shoes"),
    (r"\bbot\b", "Ankle boots", "Ankle Boots", 91238, "Shoes"),
    (r"babet|balerin", "Ballet flats", "Ballet Flats", 91235, "Shoes"),
    (r"makosen|loafer", "Loafers", "Loafers", 91249, "Shoes"),
    (r"terli[kğ]|panduf", "Slippers", "Slippers", 96766, "Shoes"),
    (r"spor ayakkabı", "Sneakers", "Sneakers", 91247, "Shoes"),
    (r"ayakkabı|patiği", "Shoes", "Shoes", 91273, "Shoes"),
    # accessories
    (r"gözlüğü|gözlük", "Sunglasses", "Sunglasses", 93866, "Accessories"),
    (r"çanta", "Bag", "Bag", 970575517, "Accessories"),
    (r"küpe", "Earrings", "Earrings", 87593412, "Accessories"),
    (r"kolye", "Necklace", "Pendant", 87458901, "Accessories"),
    (r"bilezik|bileklik", "Bracelet", "Bracelet", 87458883, "Accessories"),
    (r"yüzük", "Ring", "Ring", 87458895, "Accessories"),
    (r"anahtarlık", "Keychain", "Keychain", 87458885, "Accessories"),
    (r"kravat|papyon", "Tie", "Tie", 93073, "Accessories"),
    (r"jartiyer|kemer", "Belt", "Belt", 93208, "Accessories"),
    (r"eldiven", "Gloves", "Gloves", 93171, "Accessories"),
    (r"balaklava", "Balaclava", "Balaclava", 97199, "Accessories"),
    (r"bere\b", "Beanie", "Beret", 93045, "Accessories"),
    (r"beyzbol|şapka|kasket|kar maskesi|kapüşon\b", "Hat", "Hat", 93270, "Accessories"),
    (r"atkı|şal\b|şalı|fular|eşarp", "Scarf", "Scarf", 93263, "Accessories"),
    (r"saç bandı|\btaç\b", "Headband", "Headband", 93188, "Accessories"),
    (r"toka|lastiği", "Hair clip / tie", "Hair Clip", 97576, "Accessories"),
    (r"kartlık|cüzdan", "Wallet / card holder", "(to confirm)", None, "Accessories"),
    (r"yama\b|aksesuarı", "Other accessory", "(to confirm)", None, "Accessories"),
    # underwear, nightwear, swim
    (r"külotlu çorab?|denye|\bden\b", "Tights", "Pantyhose", 93100, None),
    (r"meme protezi|sütyen desteği|göğüs|bel bandı|vücut bandı|bukle", "Lingerie accessory", "Bra Accessory",
     970669865, None),
    (r"sütyen|bralet|büstiyer|\bbra\b", "Bra", "Bra", 93065, None),
    (r"korse|toparlayıcı|shape\b", "Shapewear", "Corset", 970948371, None),
    (r"içlik|termal", "Thermal underwear", "Thermal Long Sleeve", 970675143, None),
    (r"jüpon|kombinezon", "Underskirt", "Underskirt", 971107305, None),
    (r"geceli[kğ]", "Nightgown", "Nightgown", 970960142, None),
    (r"bornoz|sabahlı[kğ]", "Bathrobe", "Dressing Gown", 93251, None),
    (r"uyku tulumu", "Baby sleeping bag", "Sleeping Bag", 93529, KIDS),
    (r"önlü[kğ]|zıbın|yenidoğan|bebek seti|müslin", "Baby clothing & sets", "Clothing Set", 93112, KIDS),
    (r"regl külod|külod", "Underwear", "Underwear", None, None),
    (r"ev giyim altı", "Pajama", "Pajama", None, None),
    (r"deniz şortu|swim shorts|mayo şort|şort mayo", "Swim Shorts", "Swimming Trunks", 93179, None),
    (r"mayo|bikini|swimsuit|bottoms|plaj", "Swimwear", "Swimwear", 93134, None),
    (r"sarong|pareo", "Pareo", "Pareo", 93168, None),
    # "Body Invisibles Şort", "Body Soft ..." are M&S line names, not bodysuits
    (r"\bbody\b(?! (invisibles?|soft|sculpt|lace|define|sensor|butter)\b)|bodysuit", "Bodysuit", "Bodysuit",
     93049, None),
    # clothing
    # "Takım Yeleği" / "Takım Pantolonu" is one piece of a suit, not a set
    (r"eşofman takımı|jarse set|parçalı set|ev giyim seti|\bset\b|takım\b(?! (yeleği|pantolonu|ceketi))|takımı",
     "Clothing Set",
     "Clothing Set", 93112, None),
    (r"eşofman altı|jogger|sweatpants", "Sweatpants", "Trousers", 93055, None),
    (r"tayt|legging", "Leggings", "Leggings", 93144, None),
    # these name real Ozon listings since 2026-12-15 (rule_type), so a garment word later in the name wins:
    # "Jean Şort" = shorts, "Jean Gömlek" = shirt, "Şişme Yelek" = waistcoat, "Polo Yaka Triko" = sweater
    (r"şort|bermuda|shorts", "Shorts", "Shorts", 93272, None),
    (r"jean(?!.*(gömle|elbise|ete[kğ]|ceket|yele[kğ]|tulum|salopet))|kot pantolon", "Jeans", "Jeans", 93080, None),
    (r"(?<!swea)t[\-‑]?shirt|tişört", "T-Shirt", "T-Shirt", None, None),
    (r"\bpolo\b(?! yaka)", "Polo", "Polo", 93194, None),
    (r"gömle[kğ](?! yaka)|\bshirt\b", "Shirt", "Shirt", 93209, None),
    (r"blazer", "Blazer", "Suit Jacket", 93175, None),
    (r"hırka|cardigan", "Cardigan", "Cardigan", 93092, None),
    (r"pelerin|panço|poncho", "Poncho", "Poncho", 97151, None),
    (r"yele[kğ]|vest", "Waistcoat", "Waistcoat", 93086, None),
    (r"trençkot|kaban|coat", "Coat", "Coat", 93186, None),
    (r"parka", "Parka", "Parka Coat", 97010, None),
    (r"anorak|windbreaker|rüzgarlı[kğ]|yağmurlu[kğ]", "Windbreaker", "Windbreaker", 93067, None),
    (r"mont|şişme|kapitone|puffer", "Down Jacket", "Down Jacket", 93205, None),
    (r"salopet", "Dungarees", "Bib & Brace Overall", 970590515, None),
    (r"tulum|jumpsuit", "Jumpsuit", "Jumpsuit", 93103, None),
    (r"hoodie|kapüşonlu sweatshirt", "Hoodie", "Hoodie", 93253, None),
    (r"sweatshirt|polar\b|fleece", "Sweatshirt", "Sweatshirt", 93216, None),
    (r"süveter|kaza[kğ]|triko|sweater|jumper", "Sweater", "Sweater", None, None),
    (r"dress|elbise", "Dress", "Dress", None, None),
    (r"skirt|ete[kğ]", "Skirt", "Skirt", None, None),
    (r"trousers|pantolon|chino", "Trousers", "Trousers", None, None),
    (r"jacket|ceket", "Jacket", "Jacket", None, None),
    (r"\btop\b|crop", "Top", "Top", None, None),
    (r"çorap", "Socks", "Socks", None, None),
]
RULES = [(re.compile(rx), cat, oz, tid, dep) for rx, cat, oz, tid, dep in _R]

# label -> Ozon type_id of the categories the job builds (CATEGORY_LABELS, inverted)
LABEL_TYPE = {lbl: tid for tid, lbl in daily_plan.CATEGORY_LABELS.items()}
# type_id -> Ozon category name, for the table's "on Ozon only" rows (older uploads of other types)
LABEL_TYPE_NAMES = {tid: oz for _rx, _c, oz, tid, _d in RULES if tid is not None}
LABEL_TYPE_NAMES.update(daily_plan.CATEGORY_LABELS)
LABEL_TYPE_NAMES.update({92610: "Duvet Cover", 92638: "Bedspread", 93216: "Sweatshirt", 93659: "Ozon type 93659"})


def label_for(brand, name, type_id=None):
    """The job's category label (daily_plan.CATEGORY_LABELS) or None. M&S: the upload's name cascade;
    H&M: the type_id hm_catalog.classify() found. Never raises."""
    try:
        if brand == "H&M":
            return daily_plan.category_label_for_type(type_id) if type_id is not None else None
        return daily_plan.category_label_for_name(name) if name else None
    except Exception:
        return None


def rule_type(name):
    """(description_category_id, type_id) for a name the upload's keyword cascade doesn't know, from the first
    RULES match -- only when that is an adult clothing kind the job builds (ozon_mapping.TYPE_CATEGORY: the 13
    cascade types + EXTRA_TYPES); a home / beauty / shoe / accessory match or no match -> (None, None).
    Called by ozon_mapping.resolve_category_and_type() as its last step (2026-12-15). Never raises."""
    t = (name or "").lower()
    for rx, cat, _oz, tid, dep in RULES:
        if rx.search(t):
            if dep is not None:
                return None, None
            tid = tid if tid is not None else LABEL_TYPE.get(cat)
            cat_id = ozon_mapping.TYPE_CATEGORY.get(tid)
            return (cat_id, tid) if cat_id else (None, None)
    return None, None


# M&S page addresses name the department: ".../erkek-cocuk-kirmizi-...gomlek-<sku>/" is a boys' shirt whose name
# ("Pamuklu Ekose Desenli Gömlek") has no kids word (seen 2026-12-15)
MS_URL_DEPARTMENTS = (("ev-", "Home"), ("kozmetik-", "Beauty"))
KIDS_URL_RE = re.compile(r"/(?:erkek-|kiz-)?(?:cocuk|bebek)-|/kiz-cocuk-|/yenidogan-")


def is_kids(name, url=None):
    return bool(KIDS_RE.search((name or "").lower()) or (url and KIDS_URL_RE.search(str(url).lower())))


def classify(brand, name, type_id=None, men=False, url=None):
    """-> {department, category, ozon_type, ozon_type_id, label, supported}.
    label: the job's label when the upload's cascade knows the product (any department); supported: a Women
    product with a label -- the only ones the 03:00 job may add. men: an H&M product found only on the men's
    pages. Pure apart from the cascade; never raises."""
    t = (name or "").lower()
    own = KIDS if is_kids(name, url) else (MEN if men else WOMEN)
    # an M&S page address under ev- / kozmetik- is a home / beauty product whatever clothing word its name holds
    url_dep = next((d for pre, d in MS_URL_DEPARTMENTS if f".com.tr/{pre}" in str(url or "").lower()), None)
    label = None if url_dep else label_for(brand, name, type_id)
    if label:
        # H&M men's products of a job category can be added since 2026-12-15 (gender men, men's text); their
        # label is "Men <label>" so they are planned apart from the women's
        men_ok = own == MEN and brand == "H&M"
        return {"department": own, "category": label, "ozon_type": label, "ozon_type_id": LABEL_TYPE.get(label),
                "label": MEN_PREFIX + label if men_ok else label, "supported": own == WOMEN or men_ok}
    for rx, cat, oz, tid, dep in RULES:
        if rx.search(t):
            if tid is None and cat in LABEL_TYPE:
                tid = LABEL_TYPE[cat]
            return {"department": url_dep or (dep if dep and own != KIDS else own), "category": cat, "ozon_type": oz,
                    "ozon_type_id": tid, "label": None, "supported": False}
    return {"department": url_dep or own, "category": OTHER, "ozon_type": "(to confirm)", "ozon_type_id": None,
            "label": None, "supported": False}


def job_label(brand, name, type_id=None, men=False, url=None):
    """The label the 03:00 job may add the product under, or None (not Women, or a kind it can't build)."""
    c = classify(brand, name, type_id, men, url)
    return c["label"] if c["supported"] else None


def row_key(department, brand, category, supported=False, label=None):
    """Priority key in new_product_rules.json: "<brand>/<label>" for the job's own categories (unchanged;
    "H&M/Men T-Shirt" for a men's one), "<department>/<brand>/<category>" for every other row."""
    return f"{brand}/{label or category}" if supported else f"{department}/{brand}/{category}"
