"""Typed product facts from a supplier snapshot (M&S or H&M), each with a status and evidence.

status: "confirmed" (stated by the supplier, no conflict), "unknown" (not stated), "disputed" (sources disagree).
Evidence is (json path, source fragment). Nothing is inferred from live Ozon text, case numbers or past answers.
Shell, lining, gusset and pack items stay separate; negations ("aksesuarlar hariç", "astarsız", "gerçek kürk
içermez") are kept as facts.
"""
import re
from dataclasses import dataclass, field

from . import lexicon

CONFIRMED, UNKNOWN, DISPUTED = "confirmed", "unknown", "disputed"

_FOLD = str.maketrans({"ç": "c", "ğ": "g", "ı": "i", "ö": "o", "ş": "s", "ü": "u", "â": "a", "î": "i", "û": "u",
                       "’": "'", "‘": "'", "`": "'"})


def fold(text):
    """Turkish-aware lower case folded to ASCII ("Üst Kısım" -> "ust kisim")."""
    s = str(text or "").replace("İ", "i").replace("I", "ı").lower().translate(_FOLD)
    return re.sub(r"\s+", " ", s).strip()


def sentences(text):
    return [p.strip() for p in re.split(r"(?<=[.!?])\s+", str(text or "")) if p.strip()]


@dataclass
class Fact:
    name: str
    value: object = None
    status: str = UNKNOWN
    evidence: list = field(default_factory=list)   # [(path, fragment)]
    note: str = ""

    def as_dict(self):
        return {"value": self.value, "status": self.status,
                "evidence": [{"path": p, "text": t} for p, t in self.evidence], "note": self.note}


class Facts:
    """name -> Fact. Multi-valued facts hold a sorted list."""

    MULTI = {"length", "shape", "neckline", "closure", "decoration", "pattern", "motif", "fabric", "feature",
             "occasion", "season", "components", "negation", "sub_brand"}

    def __init__(self):
        self.items = {}
        self.issues = []          # [(severity hold|review|note, field or "*", text)]
        self.composition = {}     # component -> [(fibre, pct)]
        self.composition_status = UNKNOWN
        self.composition_evidence = []
        self.care = []
        self.sizes = []

    # -- recording --
    def add(self, name, value, path, fragment):
        f = self.items.setdefault(name, Fact(name))
        ev = (path, str(fragment)[:300])
        if name in self.MULTI:
            vals = set(f.value or [])
            vals.add(value)
            f.value = sorted(vals)
            f.status = CONFIRMED
            if ev not in f.evidence:
                f.evidence.append(ev)
            return
        if f.status == UNKNOWN:
            f.value, f.status = value, CONFIRMED
            f.evidence.append(ev)
        elif f.value != value:
            f.status = DISPUTED
            f.note = f"conflicting values {f.value!r} and {value!r}"
            f.evidence.append(ev)
        elif ev not in f.evidence:
            f.evidence.append(ev)

    def set(self, name, value, status, evidence=(), note=""):
        self.items[name] = Fact(name, value, status, list(evidence), note)

    def issue(self, severity, fieldname, text):
        self.issues.append((severity, fieldname, text))

    # -- reading --
    def fact(self, name):
        return self.items.get(name) or Fact(name)

    def get(self, name, default=None):
        f = self.items.get(name)
        return f.value if f and f.status == CONFIRMED else default

    def values(self, name):
        f = self.items.get(name)
        return set(f.value or []) if f and f.status == CONFIRMED and isinstance(f.value, list) else set()

    def has(self, name, value):
        return value in self.values(name) or self.get(name) == value

    def shell_fibres(self):
        return list(self.composition.get("shell") or [])

    def main_fibres(self):
        """Fibres that dominate the shell: the largest share, or 50% and above."""
        shell = self.shell_fibres()
        if not shell or self.composition_status != CONFIRMED:
            return set()
        top = max(p for _, p in shell)
        return {f for f, p in shell if p == top or p >= 50}

    def as_dict(self):
        return {"facts": {k: v.as_dict() for k, v in sorted(self.items.items())},
                "composition": {k: [{"fibre": f, "pct": p} for f, p in v] for k, v in self.composition.items()},
                "composition_status": self.composition_status,
                "composition_evidence": [{"path": p, "text": t} for p, t in self.composition_evidence],
                "care": self.care, "sizes": self.sizes,
                "issues": [{"severity": s, "field": f, "text": t} for s, f, t in self.issues]}


# ---- cue tables (folded text) ---------------------------------------------------------------------------------------
# (fact, value, regex). Applied to name, description sentences and detail bullets.
CUES = [
    ("length", "mini", r"\bmini\b"),
    ("length", "midi", r"\bmidi\b"),
    ("length", "maxi", r"\bmaxi\b|\bmaksi\b"),
    ("length", "over_knee", r"diz ustu"),
    ("length", "below_knee", r"diz alti"),
    ("length", "knee", r"diz boyu|knee ?high|kneehigh"),
    ("length", "short", r"kisa bilek|kisa corap|kisa sneaker|bilekte biten|bileginde biten"),
    ("length", "ankle", r"kisa bilek|bilekte biten|bileginde biten|dusuk bilek"),
    ("length", "long", r"uzun pacal"),
    ("length", "ankle_length", r"bilek hizasinda"),
    ("length", "cropped", r"crop top|\bcrop\b|kisa ust\b"),
    ("sleeve", "long", r"uzun kollu"),
    ("sleeve", "sleeveless", r"\bkolsuz"),
    ("sleeve", "short", r"kisa (?:kabarik )?kollu|kep kollu"),
    ("shape", "raglan", r"reglan"),
    ("shape", "puff_sleeve", r"kabarik kollu"),
    ("shape", "cap_sleeve", r"kep kollu"),
    ("fit", "slim", r"dar kesim"),
    ("fit", "fitted", r"vucuda oturan|bedene oturan"),
    ("fit", "regular", r"standart kesim|standart fit|regular fit|normal kalip|normal fit|duzenli bir kesim"),
    ("fit", "loose", r"bol kesim|\bloose\b"),
    ("fit", "relaxed", r"\brelaxed\b|rahat bir oturus"),
    ("fit", "oversized", r"oversize"),
    ("shape", "straight", r"straight leg|duz paca"),
    ("shape", "wide_leg", r"bol pacal"),
    ("shape", "a_line", r"\ba kesim|a-line|\ba line\b"),
    ("shape", "peplum", r"peplum"),
    ("shape", "jogger", r"jogger"),
    ("rise", "high", r"yuksek bel"),
    ("rise", "low", r"dusuk bel"),
    ("rise", "mid", r"normal bel\b|orta bel\b|mid rise"),
    ("neckline", "round", r"bisiklet yaka|yuvarlak yaka|\bscoop\b"),
    ("neckline", "v", r"\bv yaka|v seklinde yaka"),
    ("neckline", "halter", r"halter"),
    ("neckline", "shirt_collar", r"gomlek yaka|klasik yaka"),
    ("neckline", "lapel", r"rever yaka"),
    ("neckline", "cowl", r"degaje"),
    ("neckline", "baseball_collar", r"kolej tarzi yaka"),
    ("closure", "buttons", r"onden dugme|dugme kapama|dugmeli kapama|\bonu (?:\w+ )*?dugmeli|tek sira dugme|"
                           r"bir adet dugmeli|dugmeli ust|omzu (?:\w+ )?dugmeli"),
    ("closure", "zip", r"fermuarli (?:kapanis|kapama|on)|yan fermuar|fermuar kapama"),
    ("closure", "snaps", r"citcit"),
    ("closure", "elastic", r"lastikli bel|esnek bel|beli lastikli"),
    ("closure", "drawstring", r"buzgu bag|bagcikli bel"),
    ("decoration", "beads", r"boncuk"),
    ("decoration", "embroidery", r"isleme"),
    ("decoration", "sparkle", r"isiltili|parilti"),
    ("decoration", "sequins", r"payet|\bpul\b|pullu"),
    ("decoration", "lace", r"dantel"),
    ("decoration", "ruffles", r"volan|firfir"),
    ("decoration", "pleats", r"pileli|\bpile\b"),
    ("decoration", "slit", r"yirtmac"),
    ("decoration", "pockets", r"\bcep|cepli|cebi"),
    ("decoration", "belt", r"kusak|kemer"),
    ("decoration", "cutout", r"oyuk"),
    ("decoration", "drape", r"drape"),
    ("decoration", "rib_trim", r"ribana detay|lastik orgulu genis"),
    ("decoration", "ties", r"ince bagcik|bagcikli"),
    ("pattern", "print", r"baski"),
    ("pattern", "stripes", r"cizgili"),
    ("pattern", "check", r"kareli|ekose|kare desen"),
    ("pattern", "polka", r"puantiye"),
    ("pattern", "graphic", r"grafik"),
    ("motif", "bear", r"\bbear\b|ayicik"),
    ("fabric", "jersey", r"jarse|jersey|ponte di roma"),
    ("fabric", "satin", r"saten"),
    ("fabric", "plush", r"pelus"),
    ("fabric", "lace", r"dantel"),
    ("fabric", "mesh", r"\bfile\b|fileden"),
    ("fabric", "gabardine", r"gabardin"),
    ("fabric", "rib", r"ribanali|lastik orgulu|fitilli"),
    ("fabric", "microfibre", r"microskin|mikrofiber"),
    ("fabric", "knit", r"\btriko|orgu"),
    ("fabric", "jacquard", r"jacquard|jakar"),
    ("fabric", "faux_fur", r"suni kurk|yapay kurk"),
    ("fabric", "woven", r"dokuma"),
    ("occasion", "sport", r"egzersiz|antrenman|\bspor\b|spor ayakkabi|aktif|esofman|goodmove|sneaker"),
    ("occasion", "home", r"ev giyim|evdeki|ev icin"),
    ("occasion", "sleep", r"\buyku|pijama"),
    ("occasion", "formal", r"\bresmi"),
    ("occasion", "office", r"\bis(?:te)? |\bofis"),
    ("occasion", "casual", r"\bgunluk"),
    ("occasion", "new_year", r"yilbasi"),
    ("occasion", "party", r"parti|partywear|occasion"),
    ("occasion", "classic", r"klasik (?:bir )?(?:gorunum|tarz|stil|kesim)"),
    ("occasion", "beach", r"\bplaj"),
    ("season", "winter", r"\bkis\b|kislik"),
    ("season", "summer", r"\byaz\b|yazlik"),
    ("maternity", True, r"gebelik|hamile|maternity"),
    ("feature", "postpartum", r"gebelikte hem de sonrasinda|dogum sonrasi"),
    ("feature", "nursing", r"emzir"),
    ("feature", "family_look", r"aile uyeleri"),
    ("feature", "seamless", r"dikissiz"),
    ("feature", "training", r"egzersiz|antrenman"),
    ("feature", "hidden_pocket", r"gizli (?:yan )?cep"),
    ("feature", "breathable", r"nefes alabil"),
    ("feature", "moisture_wicking", r"nemi emen"),
    ("feature", "stretch", r"esnek|stretch|strec|\belastik"),
    ("feature", "soft", r"yumusak"),
    ("feature", "lined", r"\bastarli|astarlidir|kismen astarli|ic astar"),
    ("feature", "partly_lined", r"kismen astarli"),
    ("feature", "removable_lining", r"cikarilabilir askili ic astar"),
    ("feature", "removable_scarf", r"cikarilabilir (?:suni kurk |pelus )?atki"),
    ("feature", "removable_belt", r"cikarilabilir kusak"),
    ("feature", "keyhole", r"anahtar deligi"),
    ("feature", "anti_pilling", r"staynew|solmayi onlemek"),
    ("feature", "cooling", r"cool comfort"),
    ("feature", "reinforced", r"guclendirilmis"),
    ("negation", "unlined", r"astarsiz"),
    ("negation", "no_real_fur", r"gercek kurk icermez"),
    ("cut", "boxer", r"\bboxer"),
    ("cut", "brief", r"\bslip\b|\bbrief"),
    ("cut", "brazilian", r"brazilian"),
    ("cut", "thong", r"\bthong|\bstring\b"),
    ("cut", "bomber", r"\bbomber"),
    ("components", "top", r"\bust ve pantolon|\bust tasarimi|uzun kollu ust\b"),
    ("components", "trousers", r"ust ve pantolon|pijama altiyla|pantolon iceren|uzun pacali pijama alti"),
    ("components", "shirt_top", r"klasik yakali, uzun kollu ve onden dugmeli ust"),
    ("components", "long_top", r"uzun kollu ust|uzun kollu ve onden dugmeli ust"),
]
_CUES = [(f, v, re.compile(rx)) for f, v, rx in CUES]

SUB_BRANDS = [("per una", "Per Una"), ("autograph", "Autograph"), ("goodmove", "Goodmove"),
              ("m&s collection", "M&S Collection"), ("m&s koleksiyon", "M&S Collection"), ("jaeger", "Jaeger")]
# Labels on a garment that are a different brand from the Ozon brand (title brand needs a decision).
AMBIGUOUS_SUB_BRANDS = {"Jaeger"}

# Type cues on the product name / H&M category (folded). Ordered: first match wins.
TYPE_CUES = [
    (r"diz ustu corap|knee ?high|kneehigh|diz alti corap", "T044"),
    (r"kulotlu corap|\btights\b", "T046"),
    (r"corap|\bsock", "T055"),
    (r"\bbomber", "T073"),
    (r"blazer", "T116"),
    (r"esofman takimi", "T101"),
    (r"pijama|pyjama|pajama", "T117"),
    (r"\bbody\b|_bodys\b|bodysuit", "T041"),
    (r"elbise|\bdress\b|_dresses\b", "T118"),
    (r"\betek\b|\bskirt", "T147"),
    (r"\bbluz|blouse", "T071"),
    (r"gomlek|\bshirt\b", "T128"),
    (r"kazak|sweater|jumper", "T130"),
    (r"\bboxer|kulot|\bbrief|\bslip\b|brazilian|\bthong|briefsknickers", "UNDERWEAR"),
    (r"\bset\b|takim", "T097"),
    (r"crop top|\btop\b|oyuklu ust|\bust$|_tops_", "T133"),
    (r"\bsort\b|shorts", "T144"),
    (r"esofman alti|pantolon|jogger|trousers", "T075"),
    (r"\bmont\b|jacketscoats_jackets", "T102"),
]
_TYPE_CUES = [(re.compile(rx), k) for rx, k in TYPE_CUES]
# Intended type key -> broader live type key it may sit in (a note, not a hold).
SUBTYPES = {"T073": "T102", "T044": "T055"}
PAIRED_TYPES = {"T044", "T055", "T043", "T046", "T068", "T059"}   # counted in pairs


def _norm_colour_token(text):
    return re.sub(r"[^A-Z0-9]", "", str(text or "").upper().replace("İ", "I"))


def colour_info(name):
    """Supplier colour name -> (families set or None if unknown, patterns set, light/dark/bright modifier words)."""
    f = fold(name)
    if not f:
        return None, set(), []
    fams, pats, mods = set(), set(), []
    for part in re.split(r"[/,]", f):
        part = part.strip()
        tokens = part.split()
        for tok in tokens:
            if tok in lexicon.SUPPLIER_COLOUR_PATTERNS:
                pats.add(lexicon.SUPPLIER_COLOUR_PATTERNS[tok])
        core = " ".join(t for t in tokens if t not in lexicon.SUPPLIER_COLOUR_PATTERNS)
        if not core:
            continue
        hit = None
        for key in sorted(lexicon.SUPPLIER_COLOURS, key=len, reverse=True):
            if re.search(r"\b" + re.escape(key) + r"\b", core):
                hit = key
                break
        if hit is None or lexicon.SUPPLIER_COLOURS[hit] is None:
            return None, pats, mods
        fams.add(lexicon.SUPPLIER_COLOURS[hit])
        for m in lexicon.HOUSE_SHADE_MODIFIERS:
            if re.search(r"\b" + m + r"\b", core):
                mods.append(m)
    if "multi" in pats:
        fams.add("multi")
    return (fams or None), pats, mods


def parse_composition(text):
    """Composition text -> ({component: [(fibre, pct)]}, problems, notes).

    Handles "%44 polyester, %42 viskon ve %14 yeni yün Astarı - %55 polyester, %45 viskon" (M&S: a label at the end
    of a segment names the NEXT segment), "Ana kumaş: Polyester 100%" / "Astar: ..." / "Ağ: ..." / "Ağ astarı: ..."
    (H&M). Junk segments ("%100 gereksiz") are reported, never used."""
    labels = [("ag astari", "gusset_lining"), ("ana kumas", "shell"), ("astari", "lining"), ("astar", "lining"),
              ("ag", "gusset"), ("dolgu", "fill"), ("yapay kurk", "faux_fur"), ("suni kurk", "faux_fur"),
              ("arka kisim", "back"), ("ribana", "rib"), ("file", "mesh"), ("ic", "inner"), ("cep", "pocket")]
    comp, problems, notes = {}, [], []
    raw = re.sub(r"[®™]", "", str(text or ""))
    t = "\n".join(fold(line) for line in raw.split("\n"))
    t = re.sub(r"<[^>]+>", " ", t).replace(";;;", ", ")
    if "aksesuarlar haric" in t:
        notes.append("excludes accessories (aksesuarlar hariç)")
        t = t.replace("(aksesuarlar haric)", " ").replace("aksesuarlar haric", " ")
    current = "shell"
    segments = re.split(r"\s+-\s+|\n", t)
    for seg in segments:
        seg = seg.strip(" ,.")
        if not seg:
            continue
        # H&M style "label: fibres"
        m = re.match(r"^([a-z ]+):\s*(.*)$", seg)
        if m:
            lab = m.group(1).strip()
            comp_name = next((c for l, c in labels if lab == l), None)
            if comp_name is None:
                problems.append(f"unknown component label '{lab}'")
                continue
            current, seg = comp_name, m.group(2)
        else:
            lead = next(((l, c) for l, c in labels if seg.startswith(l + " ") or seg == l), None)
            if lead and not re.match(r"^\d|%", seg):
                current = lead[1]
                seg = seg[len(lead[0]):].strip()
        if "gereksiz" in seg or "giysi aciklamasi" in seg or "hayvansal" in seg:
            notes.append(f"ignored unclear part: '{seg[:60]}'")
            continue
        pairs = re.findall(r"%\s*(\d+(?:[.,]\d+)?)\s*([a-z ]+?)(?=,|\bve\b|%|$|\s+(?:astari|astar)\b)", seg)
        pairs += [(p, f) for f, p in re.findall(r"([a-z ]+?)\s+(\d+(?:[.,]\d+)?)\s*%", seg)]
        if not pairs and re.search(r"\d", seg):
            problems.append(f"unreadable composition part '{seg[:60]}'")
            continue
        for pct, fibre_words in pairs:
            fw = fibre_words.strip()
            fw = re.sub(r"\b(lycra|yeni)\b", lambda x: "yeni" if x.group(0) == "yeni" else "", fw).strip()
            fibre = None
            for key in sorted(lexicon.FIBRES, key=len, reverse=True):
                if re.search(r"\b" + re.escape(key) + r"\b", fw):
                    fibre = lexicon.FIBRES[key]
                    break
            if fibre is None:
                problems.append(f"unknown fibre '{fw}'")
                continue
            comp.setdefault(current, []).append((fibre, float(pct.replace(",", ".")) if "." in pct or "," in pct
                                                  else int(pct)))
        tail = next((c for l, c in labels if re.search(r"\b" + l + r"$", seg)), None)
        if tail and pairs:
            current = tail
    for c, fibres in comp.items():
        total = sum(p for _, p in fibres)
        if abs(total - 100) > 0.5:
            problems.append(f"{c} adds up to {total}%, not 100%")
    return comp, problems, notes


def _audience_from(text):
    f = fold(text)
    if re.search(r"\bkadin|\bladies|\bwomen", f):
        return "women"
    if re.search(r"\berkek|\bmen_|\bmens?\b", f):
        return "men"
    if re.search(r"\bcocuk|\bkids|\bbebek|\bbaby", f):
        return "kids"
    return None


_TAGLINE = re.compile(r"^(per una|autograph|goodmove|m&s collection|m&s koleksiyonu|jaeger)\s*:")


def _scan(facts, path, text):
    f = fold(text)
    if _TAGLINE.match(f):
        # A sub-brand's marketing tagline describes the line, not this product: only the sub-brand is kept.
        for key, label in SUB_BRANDS:
            if f.startswith(key):
                facts.add("sub_brand", label, path, text)
        return
    for name, value, rx in _CUES:
        if rx.search(f):
            facts.add(name, value, path, text)
    for key, label in SUB_BRANDS:
        if key in f:
            facts.add("sub_brand", label, path, text)


def _pack(facts, path, text):
    f = fold(text)
    m = re.search(r"(\d+)\s*'?\s*(?:li|lu)\b", f)
    if m:
        facts.add("pack_count", int(m.group(1)), path, text)
    m = re.search(r"(\d+)\s*cift\b", f)
    if m:
        facts.add("pack_count", int(m.group(1)), path, text)
        facts.add("pack_unit", "pairs", path, text)
    m = re.search(r"(\d+)\s*(?:adet|parca)\b", f)
    if m:
        facts.add("pack_count", int(m.group(1)), path, text)
        facts.add("pack_unit", "pieces", path, text)


def resolve_type(name_text, category_text=""):
    """(type key or None, matched cue) from the product name, then the H&M category."""
    for src in (fold(name_text), fold(category_text)):
        if not src:
            continue
        for rx, key in _TYPE_CUES:
            m = rx.search(src)
            if m:
                return key, m.group(0)
    return None, None


def extract(offer, rules):
    """Facts for one offers.jsonl row. `rules` gives the local type keys of the live Ozon type."""
    facts = Facts()
    snap = offer.get("supplier_snapshot") or {}
    offer_id = offer.get("offer_id") or ""
    url = offer.get("supplier_url") or ""
    is_hm = offer_id.startswith("HM-") or "hm.com" in url
    is_ms = offer_id.startswith("MS-") or "marksandspencer" in url
    brand_key = "H&M" if is_hm else "M&S" if is_ms else None
    if brand_key:
        facts.set("brand", lexicon.OUR_BRANDS[brand_key], CONFIRMED, [("offer_id", offer_id), ("supplier_url", url)])
    else:
        facts.set("brand", None, UNKNOWN)
        facts.issue("hold", "*", "brand of the offer is not M&S or H&M: identity cannot be verified")

    # ---- texts with their paths
    texts = []
    if is_ms:
        specs = snap.get("specs") or {}
        name = snap.get("name") or ""
        texts.append(("supplier_snapshot.name", name))
        for s in sentences(specs.get("Ürün Açıklaması")):
            texts.append(("supplier_snapshot.specs.Ürün Açıklaması", s))
        for i, b in enumerate(specs.get("Ürün Detayı") or []):
            texts.append((f"supplier_snapshot.specs.Ürün Detayı[{i}]", str(b).replace("#", ": ")))
        if specs.get("Kol Boyu"):
            texts.append(("supplier_snapshot.specs.Kol Boyu", specs["Kol Boyu"]))
        if specs.get("Kalıp"):
            texts.append(("supplier_snapshot.specs.Kalıp", specs["Kalıp"]))
        colour = snap.get("colour") or specs.get("Renk")
        category_text = ""
        comp_text = specs.get("Kumaş İçeriği") or ""
        comp_path = "supplier_snapshot.specs.Kumaş İçeriği"
        facts.care = list(specs.get("Bakım Talimatları") or [])
        facts.sizes = list(snap.get("sizes") or [])
        aud_sources = [("supplier_snapshot.specs.Cinsiyet", specs.get("Cinsiyet")),
                       ("supplier_url", re.sub(r"^https?://[^/]+/", "", url)[:12]),
                       ("supplier_snapshot.jsonld_description",
                        (re.search(r"Tüm (\w+) ürünlerimizi", snap.get("jsonld_description") or "") or [None, None])[1])]
        tag_material, tag_pattern = specs.get("Materyal"), specs.get("Desen")
    else:
        listing = snap.get("listing") or {}
        hf = snap.get("facts") or {}
        name = listing.get("title") or ""
        if name:
            texts.append(("supplier_snapshot.listing.title", name))
        for s in sentences(hf.get("description")):
            texts.append(("supplier_snapshot.facts.description", s))
        for k, v in (hf.get("attributes") or {}).items():
            texts.append((f"supplier_snapshot.facts.attributes.{k}", v))
        colour = listing.get("colour") or hf.get("colour")
        category_text = listing.get("category") or ""
        comp_text = "\n".join(hf.get("composition") or [])
        comp_path = "supplier_snapshot.facts.composition"
        facts.care = list(hf.get("care") or [])
        facts.sizes = list(listing.get("sizes") or [])
        aud_sources = [("supplier_snapshot.listing.category", category_text or None)]
        tag_material, tag_pattern = None, None
        if listing.get("colour") and hf.get("colour") and fold(listing["colour"]) != fold(hf["colour"]):
            facts.issue("hold", "*", f"colour mismatch inside the snapshot: listing '{listing['colour']}' vs "
                                     f"facts '{hf['colour']}'")
        if not listing:
            facts.issue("review", "variant", "no H&M listing in the snapshot: title, sizes and swatches not "
                                             "confirmed")

    for path, text in texts:
        _scan(facts, path, text)
        _pack(facts, path, text)

    # ---- audience
    for path, text in aud_sources:
        a = _audience_from(text) if text else None
        if a:
            facts.add("audience", a, path, text)
    if facts.fact("audience").status == UNKNOWN and facts.get("maternity"):
        mf = facts.fact("maternity")
        facts.set("audience", "women", CONFIRMED, mf.evidence, "maternity wear (worn during pregnancy)")
    if facts.fact("audience").status == DISPUTED:
        facts.issue("hold", "*", "audience conflict: " + facts.fact("audience").note)

    # ---- fit consistency (regular vs slim vs loose groups)
    fit = facts.fact("fit")
    groups = {"regular": "regular", "slim": "close", "fitted": "close", "loose": "loose", "relaxed": "loose",
              "oversized": "oversized"}
    if fit.status == DISPUTED:
        vals = {v for v in re.findall(r"'(\w+)'", fit.note)}
        if len({groups.get(v, v) for v in vals}) == 1:
            fit.status, fit.value, fit.note = CONFIRMED, sorted(vals)[0], ""
        else:
            facts.issue("review", "23077", f"fit stated differently: {fit.note}")

    # ---- sub-brand / brand ambiguity
    for sb in facts.values("sub_brand"):
        if sb in AMBIGUOUS_SUB_BRANDS:
            facts.issue("review", "4180", f"garment label '{sb}' differs from the Ozon brand "
                                          f"{facts.get('brand')}: title brand needs a decision")
            facts.set("brand_status", "ambiguous", CONFIRMED, facts.fact("sub_brand").evidence)
    if facts.fact("brand_status").status == UNKNOWN and facts.get("brand"):
        facts.set("brand_status", "verified", CONFIRMED, facts.fact("brand").evidence)

    # ---- composition (main label first; a generic material tag never wins)
    if comp_text:
        comp, problems, notes = parse_composition(comp_text)
        facts.composition = comp
        facts.composition_evidence = [(comp_path, comp_text)]
        for n in notes:
            if n.startswith("excludes"):
                facts.add("negation", "excludes_accessories", comp_path, comp_text)
        if problems or not comp.get("shell"):
            facts.composition_status = DISPUTED
            facts.issue("review", "4496", "composition not fully readable: " +
                        "; ".join(problems or ["no main fabric stated"]) +
                        (f" ({'; '.join(notes)})" if notes else ""))
        elif any(n.startswith("ignored") for n in notes):
            facts.composition_status = DISPUTED
            facts.issue("review", "4496", "composition has unclear parts: " + "; ".join(notes))
        else:
            facts.composition_status = CONFIRMED
    if tag_material and facts.composition_status == CONFIRMED:
        tm = lexicon.FIBRES.get(fold(tag_material))
        if tm and tm not in {f for f, _ in facts.shell_fibres()}:
            facts.issue("note", "4496", f"generic material tag '{tag_material}' contradicts the labelled "
                                        f"composition; the composition is used")
    if tag_pattern:
        facts.set("pattern_tag", tag_pattern, CONFIRMED, [("supplier_snapshot.specs.Desen", tag_pattern)],
                  "generic tag, not used on its own")

    # ---- colour
    if colour:
        fams, pats, mods = colour_info(colour)
        facts.set("colour_name", colour, CONFIRMED, [("supplier_snapshot.colour", colour)])
        if fams:
            facts.set("colour_family", sorted(fams), CONFIRMED, [("supplier_snapshot.colour", colour)])
        else:
            facts.set("colour_family", None, UNKNOWN, [("supplier_snapshot.colour", colour)],
                      f"'{colour}' is not a known colour name")
            facts.issue("review", "10097", f"supplier colour '{colour}' has no controlled translation; shade not "
                                           f"verified")
        for p in pats:
            if p != "multi":
                facts.add("pattern", p, "supplier_snapshot.colour", colour)
        if mods:
            facts.set("colour_modifiers", mods, CONFIRMED, [("supplier_snapshot.colour", colour)])
    else:
        facts.set("colour_family", None, UNKNOWN)

    # ---- identity: offer id vs article, colour, size, URL
    _identity(facts, offer, snap, is_hm, is_ms, colour, url)

    # ---- type
    live_keys = rules.keys_for_type_ru(offer.get("ozon_type_ru")) if rules else []
    live_key = live_keys[0] if live_keys else None
    cue_key, cue = resolve_type(name, category_text)
    pack_n = facts.get("pack_count")
    if cue_key == "UNDERWEAR":
        cue_key = "T050" if pack_n and pack_n >= 2 else "T067"
    facts.set("live_type", live_key, CONFIRMED if live_key else UNKNOWN,
              [("ozon_type_ru", offer.get("ozon_type_ru"))])
    if cue_key is None:
        facts.set("type_key", live_key, CONFIRMED if live_key else UNKNOWN, [("ozon_type_ru", offer.get("ozon_type_ru"))],
                  "no type cue in the supplier name; live type kept")
    elif live_key is None or cue_key == live_key:
        facts.set("type_key", cue_key, CONFIRMED, [("supplier name", f"{name} (cue '{cue}')")])
    elif SUBTYPES.get(cue_key) == live_key:
        facts.set("type_key", live_key, CONFIRMED, [("ozon_type_ru", offer.get("ozon_type_ru"))],
                  f"supplier names a {rules.types[cue_key]['type_ru']} (cue '{cue}')")
        facts.set("subtype_key", cue_key, CONFIRMED, [("supplier name", f"{name} (cue '{cue}')")])
        facts.issue("review", "4180", f"type: the product is a {rules.types[cue_key]['type_ru']} listed under "
                                      f"{offer.get('ozon_type_ru')}; the title noun waits for that decision")
    elif cue_key == "T050" and live_key == "T067":
        facts.set("type_key", cue_key, DISPUTED, [("supplier name", name)])
        facts.issue("hold", "*", f"pack of {pack_n} listed in the single-item type {offer.get('ozon_type_ru')} "
                                 f"(supplier: '{name}')")
    else:
        facts.set("type_key", cue_key, DISPUTED, [("supplier name", f"{name} (cue '{cue}')")])
        facts.issue("hold", "*", f"live category {offer.get('ozon_type_ru')} differs from the supplier's type "
                                 f"{rules.types.get(cue_key, {}).get('type_ru', cue_key)} (cue '{cue}')")

    # ---- pack unit
    tk = facts.get("type_key") or live_key
    if pack_n and pack_n >= 2:
        unit = facts.get("pack_unit")
        if unit is None:
            if tk in PAIRED_TYPES or facts.get("subtype_key") in PAIRED_TYPES:
                facts.set("pack_unit", None, UNKNOWN, facts.fact("pack_count").evidence,
                          f"'{pack_n}' without a unit: pairs or single socks not stated")
                facts.issue("hold", "*", f"pack count {pack_n} has no unit (pairs not stated by the supplier)")
            else:
                facts.set("pack_unit", "pieces", CONFIRMED, facts.fact("pack_count").evidence,
                          "garments are counted in pieces")
    if facts.fact("pack_count").status == DISPUTED:
        facts.issue("hold", "*", "pack count conflict: " + facts.fact("pack_count").note)

    if "removable_scarf" in facts.values("feature"):
        facts.add("components", "scarf", *facts.fact("feature").evidence[0])
    # ---- sets: number of pieces
    comps = facts.values("components") - {"shirt_top", "long_top", "scarf"}
    if len(comps) >= 2:
        facts.set("set_pieces", len(comps), CONFIRMED, facts.fact("components").evidence)
    if facts.get("type_key") == "T097" and len(comps) < 2:
        facts.issue("review", "4180", "clothing set: the pieces are not stated")
    return facts


def _identity(facts, offer, snap, is_hm, is_ms, colour, url):
    offer_id = offer.get("offer_id") or ""
    parts = offer_id.split("-")
    article = str(snap.get("article") or "")
    ok = []
    if is_ms and len(parts) >= 4:
        o_art, o_col, o_size = parts[1], parts[2], "-".join(parts[3:])
        if article and o_art != article:
            facts.issue("hold", "*", f"article mismatch: offer {o_art} vs supplier {article}")
        elif article:
            ok.append(("offer_id/article", f"{o_art} = {article}"))
        if colour and o_col != _norm_colour_token(colour):
            facts.issue("hold", "*", f"colour mismatch: offer {o_col} vs supplier '{colour}'")
        size_tokens = {re.sub(r"[^0-9A-Z-]", "", s.split("(")[0].upper().replace(".", "")).strip("-")
                       for s in facts.sizes}
        if facts.sizes and o_size not in size_tokens:
            facts.issue("hold", "*", f"variant size {o_size} not among the supplier sizes")
        # URL colour word (weak evidence: only a clear conflict counts)
        slug = fold(re.sub(r"^https?://[^/]+/", "", url)).replace("-", " ")
        url_fam = None
        for key in sorted(lexicon.SUPPLIER_COLOURS, key=len, reverse=True):
            if re.search(r"\b" + re.escape(key) + r"\b", " ".join(slug.split()[:3])):
                url_fam = lexicon.SUPPLIER_COLOURS[key]
                break
        fams = set(facts.get("colour_family") or [])
        if url_fam and fams and url_fam not in fams and not ({url_fam, *fams} <= {"cream", "white"}):
            facts.issue("hold", "*", f"colour mismatch: supplier '{colour}' vs URL colour word ({url_fam})")
        elif url_fam and not fams:
            facts.issue("review", "10097", f"URL says {url_fam} but the supplier colour '{colour}' cannot be "
                                           f"verified; a URL alone does not establish a shade")
    elif is_hm and len(parts) >= 3:
        o_art, o_size = parts[1], "-".join(parts[2:])
        if article and o_art != article:
            facts.issue("hold", "*", f"article mismatch: offer {o_art} vs supplier {article}")
        m = re.search(r"productpage\.(\d+)\.html", url)
        if m and m.group(1) != o_art:
            facts.issue("hold", "*", f"URL article {m.group(1)} differs from offer {o_art}")
        if article and o_art == article:
            ok.append(("offer_id/article", f"{o_art} = {article}"))
        if facts.sizes and o_size not in {s.upper() for s in facts.sizes}:
            facts.issue("hold", "*", f"variant size {o_size} not among the supplier sizes")
    else:
        facts.issue("hold", "*", f"offer id '{offer_id}' cannot be read")
    # live colour name vs supplier colour
    live_col = (offer.get("live_fields") or {}).get("10097")
    if live_col and colour:
        lf, _, _ = colour_info(live_col)
        sf = set(facts.get("colour_family") or [])
        if lf and sf and not (lf & sf):
            facts.issue("hold", "*", f"live colour name '{live_col}' conflicts with the supplier colour '{colour}'")
    live_base = (offer.get("live_fields") or {}).get("10096")
    if live_base:
        sf = set(facts.get("colour_family") or [])
        base_word = fold(live_base)
        ru_map = {"черн": "black", "бел": "white", "зелен": "green", "син": "navy", "красн": "red", "сер": "grey",
                  "бордов": "burgundy", "бежев": "beige", "коричнев": "brown", "розов": "pink", "голуб": "lightblue",
                  "желт": "yellow", "золот": "gold", "фиолет": "purple", "оранж": "orange", "хаки": "khaki",
                  "кремов": "cream", "молочн": "cream"}
        fam = next((v for k, v in ru_map.items() if k in base_word.replace("ё", "е")), None)
        if fam and sf and fam not in sf and not (fam == "navy" and "blue" in sf):
            facts.issue("review", "10096", f"base colour '{live_base}' does not match the supplier colour "
                                           f"'{colour}' (review only, never written)")
    facts.set("identity", "verified" if ok else "unverified", CONFIRMED if ok else UNKNOWN, ok)
