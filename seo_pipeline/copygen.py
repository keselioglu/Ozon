"""Language generation (4180 title, 4191 base preview / paragraph): one short request per eligible, changed offer.

The model gets only verified facts (with ids), the code-selected search terms, the type noun and audience form,
the brand spelling and the supplier description to translate. It returns title / base_ru / paragraph / placement /
option_id / evidence. It cannot set a status, choose dictionary IDs, give metrics or build change requests: the
schema has no such fields and code validates everything it returns. At most one targeted repair retry.

Clients: FakeCopyClient (offline, deterministic templates, marked simulated, never a network call) and
AnthropicCopyClient (paid; only built by the CLI's --paid path, every call checked against the spend cap first).
"""
import json
import re

from . import PROMPT_VERSION, costs, lexicon, retrieval, ru_text, validate

MAX_TOKENS = 1200

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "base_ru": {"type": "string"},
        "paragraph": {"type": "string"},
        "placement": {"type": "string", "enum": ["before", "after", "none"]},
        "option_id": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "base_ru", "paragraph", "placement", "option_id", "evidence"],
    "additionalProperties": False,
}

SYSTEM = (
    "You write Russian copy for one clothing offer on the Ozon marketplace. Use only the facts given; each has an "
    "id. Never add a material, percentage, colour, size, length, fit, season, use, decoration or brand that is not "
    "in the facts. Return JSON only.\n"
    "title: word order is fixed: the given type noun first, then the given audience word, then the brand exactly as "
    "given (never left out when given, never first; skip only if none is given), then one to three distinctive "
    "verified details; use the words of the primary search phrase naturally; for a pack give the count as given; "
    "Russian words only (no Latin letters except the brand, no Turkish or transliterated words); no hashtags, offer "
    "IDs or other brands; at most 120 characters.\n"
    "base_ru: if an approved base is given, return it unchanged; otherwise translate the supplier description into "
    "natural Russian, leaving out brand and collection names, sizes and measurements.\n"
    "paragraph: optional, two or three sentences adding verified facts that base_ru lacks (you may adapt one of the "
    "offered options); empty when nothing useful is left. placement: before or after for a paragraph, none without "
    "one. option_id: the option you adapted, else empty.\n"
    "base_ru plus paragraph, joined by a blank line, must be 300 to 480 characters (aim for 340-450; count them: "
    "if short, add another verified fact; if long, drop a sentence): Cyrillic only, no Latin letters, no brand or "
    "collection names, no sizes or measurements, percentages exactly as in the facts, the composition named once.\n"
    "Never write about occasions, everyday or office wear, seasons, weather, softness, comfort promises, or what is "
    "or is not included, unless a fact says so. If the fit fact is regular, never call the item loose. A wool, silk "
    "or cashmere share under half is named only in the composition, never as 'wool fabric'.\n"
    "evidence: the fact ids you used."
)

_FEM = ("а", "я")
_NEUT = ("е", "о")
_PL = ("ы", "и")
AUDIENCE_FORMS = {"women": {"m": "женский", "f": "женская", "n": "женское", "p": "женские"},
                  "men": {"m": "мужской", "f": "мужская", "n": "мужское", "p": "мужские"}}
TITLE_NOUNS = {"T050": "Трусы", "T097": "Комплект"}
INDECLINABLE_NEUTER = {"боди"}


def gender(noun):
    n = noun.lower().split()[0]
    if n in INDECLINABLE_NEUTER:
        return "n"
    if n.endswith(_PL):
        return "p"
    if n.endswith(_FEM):
        return "f"
    if n.endswith(_NEUT):
        return "n"
    return "m"


def title_noun(type_key, rules, facts):
    if type_key == "T097" and (facts.get("set_pieces") or 0) >= 2:
        return "Костюм"
    return TITLE_NOUNS.get(type_key) or (rules.types.get(type_key, {}).get("type_ru") or "").split()[0]


def audience_word(noun, facts):
    forms = AUDIENCE_FORMS.get(facts.get("audience"))
    return forms[gender(noun)] if forms else None


def _fact_lines(facts):
    lines, i = [], 0

    def put(text):
        nonlocal i
        i += 1
        lines.append((f"F{i}", text))

    for name, f in sorted(facts.items.items()):
        if f.status != "confirmed" or name in ("identity", "brand_status", "pattern_tag", "live_type", "type_key",
                                               "subtype_key", "colour_modifiers", "sub_brand", "brand"):
            continue
        if f.value in (None, [], ""):
            continue
        val = ", ".join(map(str, f.value)) if isinstance(f.value, list) else str(f.value)
        src = f.evidence[0][1] if f.evidence else ""
        put(f"{name}: {val}" + (f" (source: {src[:90]})" if src else ""))
    if facts.composition_status == "confirmed":
        for comp, fibres in facts.composition.items():
            put(f"composition {comp}: " + ", ".join(f"{fb} {p:g}%" for fb, p in fibres))
    for n in sorted(facts.values("negation")):
        put(f"negation: {n}")
    return lines


def eligible_options(facts, type_key, rules):
    """Type options whose cue words are all verified for this product (code decides, not the model)."""
    out = []
    for opt in (rules.types.get(type_key, {}).get("options") or []):
        cue = opt.get("cue_only") or ""
        _, _, reasons, concepts = retrieval.evaluate(ru_text.tokens(cue), facts, type_key, rules, mode="query")
        reasons = [r for r in reasons if r != "no product type noun"]
        if not reasons and concepts:
            out.append({"id": opt["id"], "placement": opt.get("placement"), "ru": opt.get("ru")})
    return out


def source_description(offer):
    snap = offer.get("supplier_snapshot") or {}
    if (offer.get("offer_id") or "").startswith("MS-"):
        text = (snap.get("specs") or {}).get("Ürün Açıklaması") or ""
        keep = [s for s in re.split(r"(?<=[.!?])\s+", text)
                if not re.match(r"^(Per Una|Autograph|Goodmove|M&S Collection|M&S Koleksiyonu|Jaeger)\s*:", s)]
        return " ".join(keep)
    return (snap.get("facts") or {}).get("description") or ""


def build_request(offer, facts, type_key, rules, search, approved_base=None):
    noun = title_noun(type_key, rules, facts)
    aud = audience_word(noun, facts)
    primary = search.get("primary")
    payload = {
        "type_noun": noun,
        "audience_word": aud,
        "brand": facts.get("brand") if facts.get("brand_status") == "verified" else None,
        "pack": ({"count": facts.get("pack_count"), "unit": facts.get("pack_unit")}
                 if (facts.get("pack_count") or 0) >= 2 else None),
        "primary_search_phrase": primary.query if primary else None,
        "supporting_phrases": [s.query for s in search.get("supporting") or []],
        "facts": [{"id": i, "fact": t} for i, t in _fact_lines(facts)],
        "approved_base": approved_base,
        "supplier_description": None if approved_base else source_description(offer),
        "options": eligible_options(facts, type_key, rules),
    }
    user = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return {"system": SYSTEM, "user": user, "schema": OUTPUT_SCHEMA, "max_tokens": MAX_TOKENS,
            "payload": payload, "prompt_version": PROMPT_VERSION}


def parse(raw):
    """-> (dict, problem). Malformed or incomplete output is a problem, never guessed."""
    try:
        d = json.loads(raw)
    except Exception as e:
        return None, f"malformed JSON ({type(e).__name__})"
    if not isinstance(d, dict):
        return None, "output is not an object"
    missing = [k for k in OUTPUT_SCHEMA["required"] if k not in d]
    if missing:
        return None, f"missing keys {missing}"
    extra = [k for k in d if k not in OUTPUT_SCHEMA["properties"]]
    if extra:
        return None, f"unexpected keys {extra} (the model may not set status, IDs or metrics)"
    if d.get("placement") not in ("before", "after", "none"):
        return None, "bad placement"
    for k in ("title", "base_ru", "paragraph", "option_id"):
        if not isinstance(d.get(k), str):
            return None, f"{k} is not text"
    if not isinstance(d.get("evidence"), list):
        return None, "evidence is not a list"
    return d, None


def check_output(d, req, facts, type_key, rules, offered_option_ids, fact_ids):
    """Validate one parsed answer. -> {"title_problems", "desc_problems", "combined", "other"}"""
    other = []
    if d["option_id"] and d["option_id"] not in offered_option_ids:
        other.append(f"option {d['option_id']} was not offered")
    bad_ev = [e for e in d["evidence"] if e not in fact_ids]
    if bad_ev:
        other.append(f"evidence references unknown facts {bad_ev[:5]}")
    payload = req["payload"]
    title_problems = validate.check_title(d["title"], facts, type_key, rules, payload["primary_search_phrase"],
                                          payload["type_noun"])
    if payload["approved_base"] and validate.normalize_4191(d["base_ru"]) != validate.normalize_4191(
            payload["approved_base"]):
        other.append("the approved base was changed")
    placement = None if d["placement"] == "none" else d["placement"]
    para = d["paragraph"] if placement else ""
    if d["paragraph"] and not placement:
        other.append("paragraph given without a placement")
    combined, desc_problems = validate.check_4191(d["base_ru"], para, placement, facts, type_key, rules)
    return {"title_problems": title_problems, "desc_problems": desc_problems, "combined": combined,
            "other": other}


def repair_message(checked):
    items = (checked["title_problems"] + checked["desc_problems"] + checked["other"])[:8]
    return ("Your answer broke these rules. Fix only these and return the full JSON again:\n- " +
            "\n- ".join(items))


class FakeCopyClient:
    """Offline stand-in: builds copy from the request's facts with fixed templates. Simulated, never a network call.
    `scripted` maps offer_id -> list of raw answers to return first (tests: malformed output, retries)."""

    simulated = True
    model = "fake-copy-1"
    cache_tag = "fake-copy-1"
    last_stop = None

    def __init__(self, scripted=None):
        self.scripted = {k: list(v) for k, v in (scripted or {}).items()}
        self.calls = 0

    def complete(self, req, offer_id, repair=None):
        self.calls += 1
        if self.scripted.get(offer_id):
            raw = self.scripted[offer_id].pop(0)
        else:
            raw = json.dumps(_template_answer(req), ensure_ascii=False)
        usage = {"input_tokens": costs.estimate_tokens(req["system"] + req["user"] + "".join(repair or ())),
                 "output_tokens": costs.estimate_tokens(raw)}
        return raw, usage, self.model


class AnthropicCopyClient:
    """Paid client (Claude API). Checks the spend cap before every call and logs usage to ai_usage.jsonl."""

    simulated = False

    def __init__(self, model, budget, effort="low", thinking="disabled", client=None, job="seo_pipeline"):
        # thinking "disabled": the 2026-12-20 trial spent all 1,200 output tokens on hidden thinking (36 of 36 answers
        # cut off). Wording from verified facts needs no thinking; Haiku 5.5 accepts disabled at effort low.
        self.model = model
        self.budget = budget
        self.effort = effort
        self.thinking = thinking
        self.job = job
        self.cache_tag = f"{model}|effort={effort}|thinking={thinking}"
        self.last_stop = None
        if client is None:
            try:
                import jiter_fallback  # noqa: F401  (Windows Smart App Control may block the jiter DLL, task #470)
            except ImportError:
                pass
            import anthropic
            from dotenv import load_dotenv
            load_dotenv()
            client = anthropic.Anthropic()
        self.client = client
        self.calls = 0

    def complete(self, req, offer_id, repair=None):
        messages = [{"role": "user", "content": req["user"]}]
        if repair:
            messages += [{"role": "assistant", "content": repair[0]}, {"role": "user", "content": repair[1]}]
        prompt_text = req["system"] + "".join(m["content"] for m in messages)
        worst = self.budget.check(self.model, prompt_text, req["max_tokens"])
        kw = {"thinking": {"type": self.thinking}} if self.thinking else {}
        r = self.client.messages.create(
            model=self.model, max_tokens=req["max_tokens"], system=req["system"], messages=messages,
            output_config={"format": {"type": "json_schema", "schema": req["schema"]}, "effort": self.effort}, **kw)
        self.last_stop = getattr(r, "stop_reason", None)
        self.calls += 1
        try:
            import ai_usage
            ai_usage.record(r, self.job)
        except Exception:
            pass
        u = getattr(r, "usage", None)
        usage = {k: int(getattr(u, k, 0) or 0) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                                       "cache_creation_input_tokens")} if u else {}
        actual = costs.cost(self.model, usage.get("input_tokens", 0), usage.get("output_tokens", 0),
                            usage.get("cache_read_input_tokens", 0), usage.get("cache_creation_input_tokens", 0))
        self.budget.add(actual, worst)
        if getattr(r, "stop_reason", None) == "refusal":
            return "", usage, self.model
        text = "".join(getattr(b, "text", "") for b in r.content if getattr(b, "type", "") == "text")
        return text, usage, self.model


# ---- offline templates (FakeCopyClient) -----------------------------------------------------------------------------
_FIBRE_RU = {"cotton": "хлопок", "polyester": "полиэстер", "viscose": "вискоза", "polyamide": "полиамид",
             "elastane": "эластан", "wool": "шерсть", "modal": "модал", "acrylic": "акрил", "linen": "лён",
             "silk": "шёлк", "nylon": "нейлон", "cashmere": "кашемир"}
_COMP_RU = {"shell": "Основная ткань", "lining": "Подкладка", "gusset": "Ластовица", "gusset_lining": "Подкладка "
            "ластовицы", "fill": "Наполнитель", "faux_fur": "Искусственный мех", "back": "Спинка", "rib": "Рибана"}
_PHRASES = {
    "sleeve": {"long": "с длинными рукавами", "short": "с короткими рукавами", "sleeveless": "без рукавов"},
    "fit": {"regular": "стандартного кроя", "slim": "облегающего кроя", "fitted": "облегающего силуэта",
            "loose": "свободного кроя", "relaxed": "свободной посадки"},
    "neckline": {"round": "с круглым вырезом", "v": "с клиновидным вырезом", "halter": "с воротником халтер",
                 "shirt_collar": "с рубашечным воротником", "lapel": "с лацканами", "cowl": "с драпированным вырезом",
                 "baseball_collar": "с воротником в стиле колледж"},
    "closure": {"buttons": "застёжка на пуговицы", "zip": "застёжка на молнию", "snaps": "застёжка на кнопки",
                "elastic": "пояс на резинке", "drawstring": "кулиска с завязкой"},
    "decoration": {"embroidery": "вышивка", "beads": "бисер", "ruffles": "воланы", "pleats": "складки",
                   "pockets": "карманы", "slit": "разрез", "lace": "кружево", "belt": "пояс", "cutout": "вырез",
                   "drape": "драпировка", "sparkle": "блестящая отделка", "ties": "завязки"},
    "length": {"mini": "длины мини", "midi": "длины миди", "below_knee": "длиной ниже колена",
               "over_knee": "выше колена", "short": "короткие", "long": "длинные", "cropped": "укороченного кроя",
               "ankle_length": "длиной до щиколотки", "ankle": "до щиколотки"},
    "feature": {"seamless": "Бесшовная модель.", "breathable": "Материал пропускает воздух.",
                "moisture_wicking": "Ткань отводит влагу.", "stretch": "Ткань хорошо тянется.",
                "soft": "Мягкая на ощупь ткань.", "lined": "Есть подкладка.",
                "removable_scarf": "В комплекте съёмный шарф.", "removable_belt": "Пояс снимается.",
                "anti_pilling": "Ткань устойчива к образованию катышков."},
}


_USES = {"home": "для дома", "sleep": "для сна", "sport": "для тренировок", "casual": "для повседневной носки",
         "office": "для офиса", "formal": "для торжественных случаев", "party": "для вечеринок",
         "new_year": "для новогодних праздников"}
_COLOURS = {"black": "чёрный", "white": "белый", "navy": "тёмно-синий", "blue": "синий", "green": "зелёный",
            "red": "красный", "grey": "серый", "beige": "бежевый", "brown": "коричневый", "pink": "розовый",
            "cream": "кремовый", "burgundy": "бордовый", "yellow": "жёлтый", "purple": "фиолетовый"}
_PATTERNS = {"stripes": "полоска", "check": "клетка", "print": "принт", "polka": "горошек"}
_FABRICS = {"jersey": "трикотаж джерси", "satin": "атлас", "plush": "плюш", "lace": "кружево", "mesh": "сетка",
            "gabardine": "габардин", "rib": "трикотаж в рубчик", "knit": "вязаное полотно"}


def _lower_first(s):
    return s[:1].lower() + s[1:] if s else s


def _template_answer(req):
    """Deterministic Russian copy from the verified facts in the request (offline simulation only)."""
    p = req["payload"]
    facts = {}
    for f in p["facts"]:
        name, _, val = f["fact"].partition(": ")
        val = val.split(" (source:")[0]
        facts.setdefault(name, []).append(val)

    def vals(name):
        out = []
        for v in facts.get(name, []):
            out += [x.strip() for x in v.split(",")]
        return out

    noun, aud = p["type_noun"], p["audience_word"]
    head = " ".join(x for x in (noun, aud) if x)
    extras = []
    prim = p.get("primary_search_phrase") or ""
    for w in prim.split():
        if ru_text.stem(w) not in set(ru_text.stems(head)) and ru_text.stem(w) not in lexicon.FUNCTION_STEMS \
                and ru_text.stem(w) not in lexicon.OTHER_PRODUCT_STEMS:
            if w not in extras and not any(ru_text.stem(w) == ru_text.stem(x) for x in extras):
                extras.append(w)
    pack = p.get("pack")
    title = head
    if p.get("brand"):
        title += f" {p['brand']}"
    if pack:
        title += f", {pack['count']} шт"
    deco = vals("decoration")
    if extras:
        title += " " + " ".join(extras[:2])
    elif deco and deco[0] in _PHRASES["decoration"]:
        title += f" с отделкой: {_PHRASES['decoration'][deco[0]]}"
    sentences = []
    adj = (aud or "").capitalize()
    s1 = " ".join(x for x in (adj, noun.lower() if adj else noun,
                               _PHRASES["fit"].get((vals("fit") or [""])[0], ""),
                               _PHRASES["sleeve"].get((vals("sleeve") or [""])[0], "")) if x)
    sentences.append(s1.strip() + ".")
    neck = [_PHRASES["neckline"][v] for v in vals("neckline") if v in _PHRASES["neckline"]]
    clos = [_PHRASES["closure"][v] for v in vals("closure") if v in _PHRASES["closure"]]
    if neck or clos:
        sentences.append("Модель " + ", ".join(neck + clos) + ".")
    dec = [_PHRASES["decoration"][v] for v in deco if v in _PHRASES["decoration"]]
    if dec:
        sentences.append("Детали: " + ", ".join(dec) + ".")
    lengths = [_PHRASES["length"][v] for v in vals("length") if v in _PHRASES["length"]]
    if lengths:
        sentences.append("Длина: " + lengths[0] + ".")
    for f in p["facts"]:
        if f["fact"].startswith("composition "):
            comp, _, rest = f["fact"][len("composition "):].partition(": ")
            parts = []
            for chunk in rest.split(", "):
                fb, _, pct = chunk.rpartition(" ")
                parts.append(f"{_FIBRE_RU.get(fb, fb)} {pct}")
            sentences.append(f"{_COMP_RU.get(comp, comp)}: " + ", ".join(parts) + ".")
    for v in vals("feature"):
        if v in _PHRASES["feature"]:
            sentences.append(_PHRASES["feature"][v])
    uses = [_USES[v] for v in vals("occasion") if v in _USES]
    if uses:
        sentences.append("Подходит " + " и ".join(uses[:2]) + ".")
    cols = [_COLOURS[v] for v in vals("colour_family") if v in _COLOURS]
    if len(cols) == 1:
        sentences.append(f"Цвет: {cols[0]}.")
    pats = [_PATTERNS[v] for v in vals("pattern") if v in _PATTERNS]
    if pats:
        sentences.append("Рисунок: " + ", ".join(pats) + ".")
    fabrics = [_FABRICS[v] for v in vals("fabric") if v in _FABRICS]
    if fabrics:
        sentences.append("Материал: " + ", ".join(fabrics[:2]) + ".")
    base = ""
    for s in sentences:
        cand = (base + " " + s).strip()
        if len(cand) > 400:
            break
        base = cand
    para, placement, option_id = "", "none", ""
    if len(base) < 300:
        for opt in p.get("options") or []:
            cand = validate.combine(base, opt["ru"], opt.get("placement") or "after")
            if 300 <= len(cand) <= 480:
                para, placement, option_id = opt["ru"], opt.get("placement") or "after", opt["id"]
                break
    if p.get("approved_base"):
        base = p["approved_base"]
    return {"title": title[:120], "base_ru": base, "paragraph": para, "placement": placement,
            "option_id": option_id, "evidence": [f["id"] for f in p["facts"][:6]]}
