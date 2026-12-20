"""Query retrieval in code: a cached index over every catalogue row, candidate checks against the facts, ranking.

A candidate must contain a noun of the product's type. Every other word must be a modifier the facts support;
an audience, brand, material, pack, colour, fit, rise, size, length, season, decoration, component or unknown word
that is not supported rejects the whole query (secondary words included), with the reason recorded.
Ranking: intent (exact type noun, audience stated) -> specific coverage (capped) -> popularity -> conversion ->
CSV row. Code picks 1 primary and up to 5 distinct supporting concepts and owns every metric.
"""
import re
from dataclasses import dataclass, field

from . import lexicon, ru_text

MAX_CANDIDATES = 10
MAX_SUPPORTING = 5
# Specificity (verified concepts besides the noun) ranks before popularity, as the rulebook orders it, but counts
# at most 2: with 3+ the primary drifts to long, rare queries (1,415 searches instead of 13,571 in the kit test).
COVERAGE_CAP = 2


class QueryIndex:
    """Inverted index stem -> row numbers over all rows (null type_hint included)."""

    def __init__(self, catalog):
        self.catalog = catalog
        self.rows = catalog.rows
        self.status = catalog.status
        self.complete = catalog.complete
        self.tokens = {}
        self.stems = {}
        self.by_stem = {}
        for r in self.rows:
            toks = ru_text.tokens(r["query"])
            sts = [ru_text.stem(t) for t in toks]
            self.tokens[r["csv_row"]] = toks
            self.stems[r["csv_row"]] = sts
            for s in set(sts):
                self.by_stem.setdefault(s, set()).add(r["csv_row"])

    def rows_with_any(self, stems):
        out = set()
        for s in stems:
            out |= self.by_stem.get(s, set())
        return out


@dataclass
class Evaluation:
    csv_row: int
    query: str
    popularity: int
    order_conversion_pct: float
    ok: bool = True
    reasons: list = field(default_factory=list)
    concepts: dict = field(default_factory=dict)     # category -> sorted values
    core: str = ""
    exact_noun: bool = True

    @property
    def coverage(self):
        return len(self.concepts)

    def as_dict(self):
        return {"csv_row": self.csv_row, "query": self.query, "popularity": self.popularity,
                "order_conversion_pct": self.order_conversion_pct, "concepts": self.concepts,
                "reasons": self.reasons}


# ---- support checks -------------------------------------------------------------------------------------------------
FIT_SUPPORT = {
    "bodycon": {"fitted", "slim"}, "fitted": {"fitted", "slim"}, "loose": {"loose", "relaxed", "oversized"},
    "oversized": {"oversized"}, "straight": set(), "wide": set(), "flare": set(), "palazzo": set(),
    "baggy": set(), "pencil": set(), "sheath": set(), "a_line": set(), "tapered": set(), "full": set(),
    "peplum": set(), "jogger": set(), "banana": set(), "skinny": set(), "corset": set(),
}
SHAPE_SUPPORT = {"straight": {"straight"}, "wide": {"wide_leg"}, "a_line": {"a_line"}, "peplum": {"peplum"},
                 "jogger": {"jogger"}, "palazzo": {"palazzo"}, "flare": {"flare"}}
LENGTH_SUPPORT = {
    "mini": {"mini"}, "midi": {"midi", "below_knee"}, "maxi": {"maxi"}, "short": {"short", "mini", "cropped", "ankle"},
    "long": {"long", "maxi"}, "elongated": {"elongated"}, "cropped": {"cropped"}, "knee": {"knee"},
    "over_knee": {"over_knee"}, "below_knee": {"below_knee"},
}
DECOR_SUPPORT = {   # query value -> fact values (decoration / closure / feature / fabric) that support it
    # satin supports "блестящий": satin has a sheen
    "sequins": {"sequins"}, "glitter": {"sequins"}, "sparkle": {"sparkle", "sequins", "satin"}, "rhinestones": set(),
    "embroidery": {"embroidery"}, "beads": {"beads"}, "fringe": set(), "ruffles": {"ruffles"},
    "flounce": {"ruffles"}, "hood": set(), "zip": {"zip"}, "buttons": {"buttons"}, "pockets": {"pockets"},
    "slit": {"slit"}, "straps": set(), "ties": {"ties", "drawstring"}, "belt": {"belt"}, "drape": {"drape"},
    "pleats": {"pleats"}, "open": set(), "sheer": set(), "push_up": set(), "cups": set(), "compression": set(),
    "heated": set(), "strapless": set(),
}
FEATURE_SUPPORT = {"seamless": {"seamless"}, "breathable": {"breathable"}, "stretch": {"stretch"},
                   "soft": {"soft"}, "elastic": {"elastic"}}
# "трикотаж" (jersey) covers any knitted fabric
FABRIC_SUPPORT = {"jersey": {"jersey", "rib", "knit", "fine_knit"}, "knit": {"knit"}, "satin": {"satin"}, "plush": {"plush"},
                  "lace": {"lace"}, "mesh": {"mesh"}, "rib": {"rib"}, "fur": set(), "faux_fur": {"faux_fur"}, "jacquard": {"jacquard"},
                  "velvet": set(), "velour": set(), "fleece": set(), "terry": set(), "leather": set(),
                  "corduroy": set(), "denim": set(), "flannel": set(), "tweed": set(), "chiffon": set(),
                  "tulle": set(), "muslin": set(), "suede": set(), "waffle": set(), "lurex": set(),
                  "nylon": set(), "fine_knit": set(), "brushed": set(), "thermal": set(), "bolognese": set(),
                  "unbrushed": set()}
OCCASION_SUPPORT = {
    "evening": {"party"}, "festive": {"party", "new_year"}, "dressy": {"party", "formal"},
    "new_year": {"new_year"}, "home": {"home", "sleep"}, "sport": {"sport"}, "classic": {"classic"},
    "office": {"office"}, "casual": {"casual"}, "beach": {"beach"}, "night": {"sleep"},
}
PATTERN_SUPPORT = {"print": {"print"}, "stripes": {"stripes"}, "check": {"check"}, "polka": {"polka"},
                   "lettering": set(), "leopard": set(), "funny": set()}
COMPONENT_SUPPORT = {"shorts": {"shorts"}, "trousers": {"trousers"}, "skirt": {"skirt"}, "top": {"top"},
                     "shirt_top": {"shirt_top"}, "long_top": {"long_top"}, "scarf": {"scarf"}}
HOSIERY = {"T055", "T044", "T043", "T046", "T068", "T059"}


def _support(cat, value, facts, type_key):
    """None when the facts support the word, else the reason it is rejected."""
    f = facts
    if cat == "audience":
        aud = f.get("audience")
        if value == "adult":
            return None if aud in ("women", "men") else "audience 'adult' not verified"
        if value == "unisex":
            return "unisex not verified"
        if aud is None:
            return f"audience '{value}' not verified"
        return None if aud == value else f"audience '{value}' conflicts with {aud}"
    if cat == "kids":
        return "children's query for an adult product"
    if cat == "maternity":
        if value in ("pregnancy", "mothers"):
            return None if f.get("maternity") else "maternity not verified"
        if value == "postpartum":
            return None if f.has("feature", "postpartum") else "postpartum use not verified"
        return None if f.has("feature", "nursing") else "nursing use not verified"
    if cat == "family":
        return None if f.has("feature", "family_look") else "family wording not verified"
    if cat == "fibre_noun":
        present = {fb for fbs in f.composition.values() for fb, _ in fbs}
        return None if value in present else f"material {value} not in the composition"
    if cat == "fibre":
        if value == "natural":
            return "'natural' material claim not verified"
        if value not in f.main_fibres():
            shell = {fb for fb, _ in f.shell_fibres()}
            if value in shell:
                return f"{value} is not the main fibre of the shell"
            other = [c for c, fbs in f.composition.items() if any(fb == value for fb, _ in fbs)]
            if other:
                return f"{value} only in {', '.join(other)}, not the shell"
            return f"material {value} conflicts with the composition" if shell else f"material {value} not verified"
        return None
    if cat == "fabric":
        ok = FABRIC_SUPPORT.get(value, set())
        return None if ok & f.values("fabric") else f"fabric '{value}' not verified"
    if cat == "colour":
        fams = set(f.get("colour_family") or [])
        if not fams:
            return f"colour '{value}' not verified (product colour unknown)"
        allowed = set().union(*(lexicon.COLOUR_SUPPORTS.get(x, {x}) for x in fams))
        return None if value in allowed else f"colour '{value}' conflicts with {'/'.join(sorted(fams))}"
    if cat == "length":
        ok = LENGTH_SUPPORT.get(value, {value})
        have = f.values("length")
        if value == "long" and f.get("sleeve") == "long" and not have:
            return "'long' without 'sleeve' is not the product length"
        return None if ok & have else (f"length '{value}' conflicts with {', '.join(sorted(have))}" if have
                                       else f"length '{value}' not verified")
    if cat == "fit":
        if value in SHAPE_SUPPORT and SHAPE_SUPPORT[value] & f.values("shape"):
            return None
        if value == "a_line" and f.has("shape", "a_line"):
            return None
        ok = FIT_SUPPORT.get(value, set())
        fit = f.get("fit")
        return None if fit in ok else f"fit '{value}' not verified" + (f" (stated: {fit})" if fit else "")
    if cat == "rise":
        r = f.get("rise")
        return None if r == value else (f"rise '{value}' conflicts with {r}" if r else f"rise '{value}' not verified")
    if cat == "sleeve":
        s = f.get("sleeve")
        if value == "puff":
            return None if f.has("shape", "puff_sleeve") else "puff sleeves not verified"
        return None if s == value else (f"sleeve '{value}' conflicts with {s}" if s else f"sleeve '{value}' not verified")
    if cat == "season":
        return None if value in f.values("season") else f"season '{value}' not stated by the supplier"
    if cat == "occasion":
        ok = OCCASION_SUPPORT.get(value, {value})
        return None if ok & f.values("occasion") else f"use '{value}' not verified"
    if cat == "decoration":
        ok = DECOR_SUPPORT.get(value, set())
        have = f.values("decoration") | f.values("closure") | f.values("feature")
        return None if ok & have else f"'{value}' not verified"
    if cat == "feature":
        ok = FEATURE_SUPPORT.get(value, set())
        have = f.values("feature") | f.values("closure")
        return None if ok & have else f"feature '{value}' not verified"
    if cat == "pattern":
        if value == "any":     # "рисунок" / "узор": any verified pattern, or embroidery ("вышитый узор")
            return None if f.values("pattern") or "embroidery" in f.values("decoration") else "pattern not verified"
        ok = PATTERN_SUPPORT.get(value, set())
        return None if ok & f.values("pattern") else f"pattern '{value}' not verified"
    if cat == "motif":
        return None if value in f.values("motif") else f"motif '{value}' not verified"
    if cat == "neckline":
        n = f.values("neckline")
        if value == "halter":
            return None if "halter" in n else "halter neck not verified"
        if value == "collar":
            return None if n & {"shirt_collar", "lapel", "baseball_collar"} else "collar not verified"
        if value == "neckline":
            return None if f.has("decoration", "cutout") or n & {"v", "cowl"} else "neckline cut-out not verified"
        if value in ("round", "v", "cowl"):
            return None if value in n else f"neckline '{value}' not verified"
        return f"neckline '{value}' not verified"
    if cat == "pack":
        n, unit = f.get("pack_count"), f.get("pack_unit")
        pieces = f.get("set_pieces")
        if value == "pack":
            if (n and n >= 2) or (pieces and pieces >= 2):
                return None
            return "set/pack not verified"
        if value == "pairs":
            return None if unit == "pairs" else "pairs not verified"
        if value == "pieces":
            return None if unit == "pieces" else "pieces not verified"
        if value == "two_piece":
            return None if pieces == 2 else "two-piece set not verified"
        return f"pack '{value}' not verified"
    if cat == "component":
        if value in COMPONENT_SUPPORT and COMPONENT_SUPPORT[value] & f.values("components"):
            return None
        return f"component '{value}' not part of the product"
    if cat == "plus_size":
        return "plus-size range not verified"
    if cat == "claim":
        return f"claim '{value}' not verifiable"
    return f"'{value}' not verified"


_NOT_HEAD = {ru_text.stem(w) for w in ("для", "под", "с", "со", "на")}
_PRODUCT_LIKE = None


def _product_like():
    global _PRODUCT_LIKE
    if _PRODUCT_LIKE is None:
        comp = {s for s, cvs in lexicon.MODIFIER_STEMS.items() if any(c == "component" for c, _ in cvs)}
        extra = {ru_text.stem(w) for w in ("пояс", "ремень", "шарф", "сумка", "чехол")}
        _PRODUCT_LIKE = lexicon.OTHER_PRODUCT_STEMS | comp | extra
    return _PRODUCT_LIKE


def evaluate(query_tokens, facts, type_key, rules=None, mode="query"):
    """Check one tokenised phrase against the facts.

    mode "query": a catalogue query; needs a type noun and rejects any unknown word.
    mode "copy": generated text; checks only words that make a claim (unknown words pass, other garment nouns are
    checked as components)."""
    plain, cond = lexicon.type_nouns(type_key, rules)
    sub = facts.get("subtype_key")
    if sub:
        sp, sc = lexicon.type_nouns(sub, rules)
        plain = plain | sp
    allowed_core = set(plain)
    for condition, stems in cond.items():
        cat, val = condition.split(":")
        if cat == "set" and (facts.get("set_pieces") or 0) >= 2:
            allowed_core |= stems
        elif cat in ("cut", "fit", "length") and (facts.get(cat) == val or val in facts.values(cat)
                                                  or val in facts.values("shape")):
            allowed_core |= stems
    toks = list(query_tokens)
    stems = [ru_text.stem(t) for t in toks]
    reasons, concepts = [], {}
    core_found, exact = None, False
    used = [False] * len(toks)

    def add(cat, val):
        concepts.setdefault(cat, set()).add(val)

    # type noun first (only the first occurrence counts as the product)
    for i, s in enumerate(stems):
        if s in allowed_core and core_found is None:
            core_found, used[i] = toks[i], True
            exact = s in plain
            if mode == "query" and i > 0 and stems[i - 1] in _NOT_HEAD:
                reasons.append(f"'{toks[i - 1]} {toks[i]}': the type noun is not the product here")
            elif mode == "query" and any(st in _product_like() and st not in allowed_core for st in stems[:i]):
                reasons.append("the query names another product first")
    # words that only look like modifiers
    for i, t in enumerate(toks):
        if t in lexicon.SURFACE_FUNCTION:
            used[i] = True
        if i + 1 < len(toks) and (t, toks[i + 1]) in lexicon.NEUTRAL_PAIR_NORMS:
            used[i] = used[i + 1] = True
        # copy: "пояс" of a garment with a verified elastic / drawstring waist is the waistband, not a belt
        if mode == "copy" and ru_text.stem(t) == "пояс" and (
                {"elastic", "drawstring"} & facts.values("closure")
                or {"trousers", "shorts", "skirt"} & facts.values("components")
                or ((rules.types.get(type_key, {}).get("type_ru") or "").lower() if rules else "")
                in lexicon.WAISTBAND_TYPES_RU):
            used[i] = True
        if mode == "copy" and type_key in HOSIERY and ru_text.stem(t) == "резинк":
            used[i] = True
        if mode == "copy" and t in lexicon.NECKLINE_SINGULAR and \
                not any(ru_text.stem(x).startswith("спин") for x in toks[i + 1:i + 4]):
            used[i] = True
        if mode == "copy" and t in ("комплекте",) and i > 0 and toks[i - 1] == "в":
            used[i] = True
    # numbers: pack count / sizes / years (in copy, percentages and sizes are checked by validate.py)
    for i, t in enumerate(toks):
        if used[i] or not re.match(r"^\d", t):
            continue
        used[i] = True
        if mode == "copy":
            continue
        if not re.match(r"^\d+(?:[.,]\d+)?$", t):
            reasons.append(f"size or code '{t}' not verified")
            continue
        nxt = stems[i + 1] if i + 1 < len(stems) else ""
        prev = stems[i - 1] if i > 0 else ""
        n = float(t.replace(",", "."))
        if nxt in (ru_text.stem("пар"), ru_text.stem("пары")) or nxt in (ru_text.stem("шт"),):
            if facts.get("pack_count") != n:
                reasons.append(f"pack count {t} not verified")
            continue
        if 1 <= n <= 12 and float(n).is_integer() and not prev:
            if facts.get("pack_count") != n:
                reasons.append(f"number {t} not verified")
            continue
        reasons.append(f"size or number '{t}' not verified")
    # bigrams
    for i in range(len(stems) - 1):
        if used[i] or used[i + 1]:
            continue
        cv = lexicon.BIGRAM_STEMS.get((stems[i], stems[i + 1]))
        if cv:
            used[i] = used[i + 1] = True
            cat, val = cv
            why = _support(cat, val, facts, type_key)
            if why:
                reasons.append(why)
            else:
                add(cat, val)
    # pairs with one function word between them
    content = [i for i in range(len(stems)) if not used[i] and stems[i] not in lexicon.FUNCTION_STEMS]
    for a, b in zip(content, content[1:]):
        if b - a > 2 or used[a] or used[b]:
            continue
        cv = lexicon.GAP_BIGRAM_STEMS.get((stems[a], stems[b]))
        if cv:
            used[a] = used[b] = True
            why = _support(cv[0], cv[1], facts, type_key)
            if why:
                reasons.append(why)
            else:
                add(*cv)
    # single words
    for i, (t, s) in enumerate(zip(toks, stems)):
        if used[i]:
            continue
        used[i] = True
        if s in lexicon.FUNCTION_STEMS:
            continue
        if re.search(r"[a-z]", t):
            if mode == "query":
                reasons.append(f"brand or foreign word '{t}'")
            continue
        if s in lexicon.AMBIGUOUS_STEMS:
            kind = lexicon.AMBIGUOUS_STEMS[s]
            if kind == "high":
                if type_key in HOSIERY or sub in HOSIERY:
                    why = None if facts.values("length") & {"knee", "over_knee"} else "height 'high' not verified"
                else:
                    why = None if facts.get("rise") == "high" else "'high' (rise or length) not verified"
            elif kind == "low":
                if type_key in HOSIERY:
                    why = None if facts.values("length") & {"ankle", "short"} else "'low' not verified"
                else:
                    why = None if facts.get("rise") == "low" else "'low' (rise) not verified"
            else:
                why = f"'{t}' needs its pair word" if mode == "query" else None
            if why:
                reasons.append(why)
            else:
                add("length" if kind in ("high", "low") and type_key in HOSIERY else "rise", kind)
            continue
        if s in allowed_core:
            continue              # the product's own noun (repeated or a synonym)
        if s in lexicon.MODIFIER_STEMS:
            cvs = sorted(lexicon.MODIFIER_STEMS[s])
            cat, val = cvs[0]
            if mode == "copy" and cat == "fibre" and s not in lexicon.FIBRE_ADJECTIVE_STEMS:
                cat = "fibre_noun"
            if cat == "component" and core_found is None and mode == "copy":
                continue
            why = _support(cat, val, facts, type_key)
            if why:
                reasons.append(why)
            else:
                add(cat, val)
            continue
        if s in lexicon.OTHER_PRODUCT_STEMS or s in allowed_core:
            if s in allowed_core:
                continue          # a repeated type noun
            reasons.append(f"other product '{t}'")
            continue
        if mode == "query":
            reasons.append(f"unverified word '{t}'")
    if mode == "query" and core_found is None:
        reasons.insert(0, "no product type noun")
    if mode == "query" and stems and stems[-1] in lexicon.FUNCTION_STEMS:
        reasons.append("incomplete query (ends with a preposition)")
    return core_found, exact, reasons, {k: sorted(v) for k, v in concepts.items()}


def _rank_key(ev, audience, intent=()):
    has_aud = "audience" in ev.concepts
    return (0 if all(c in ev.concepts for c in intent) else 1, 0 if ev.exact_noun else 1, 0 if (has_aud or not audience) else 1, -min(ev.coverage, COVERAGE_CAP),
            -ev.popularity, -ev.order_conversion_pct, ev.csv_row)


def _signature(ev):
    """Concept identity: word order and inflection already merged; audience and the type noun don't add a concept."""
    return tuple(sorted((k, tuple(v)) for k, v in ev.concepts.items() if k != "audience"))


def search(index, facts, type_key, rules=None, keep_rejected=40):
    """-> dict: search_status, primary, supporting, candidates (top 10), rejected (sample with reasons)."""
    if index is None or not index.complete:
        return {"search_status": "lookup_incomplete", "primary": None, "supporting": [], "candidates": [],
                "rejected": [], "rejected_count": 0,
                "note": "query catalogue missing or not verified: "
                        + ("; ".join(index.catalog.problems) if index else "no index")}
    plain, cond = lexicon.type_nouns(type_key, rules)
    nouns = set(plain)
    for v in cond.values():
        nouns |= v
    if facts.get("subtype_key"):
        sp, _ = lexicon.type_nouns(facts.get("subtype_key"), rules)
        nouns |= sp
    rows = sorted(index.rows_with_any(nouns))
    accepted, rejected = [], []
    for rn in rows:
        r = index.catalog.by_row[rn]
        core, exact, reasons, concepts = evaluate(index.tokens[rn], facts, type_key, rules)
        ev = Evaluation(rn, r["query"], r["popularity"], r["order_conversion_pct"], not reasons, reasons, concepts,
                        core or "", exact)
        (accepted if ev.ok else rejected).append(ev)
    audience = facts.get("audience")
    intent = ("maternity",) if facts.get("maternity") else ()
    accepted.sort(key=lambda e: _rank_key(e, audience, intent))
    # merge equivalent phrasings (same stems in another order): keep the stronger row, never sum metrics
    seen_keys, merged = set(), []
    for ev in accepted:
        k = ru_text.stem_key(ev.query)
        if k in seen_keys:
            continue
        seen_keys.add(k)
        merged.append(ev)
    candidates = merged[:MAX_CANDIDATES]
    primary = candidates[0] if candidates else None
    # the bare "type + audience" concept is already carried by the primary
    supporting, sigs = [], ({_signature(primary), ()} if primary else set())
    for ev in candidates[1:]:
        sig = _signature(ev)
        if sig in sigs:
            continue
        sigs.add(sig)
        supporting.append(ev)
        if len(supporting) >= MAX_SUPPORTING:
            break
    rejected.sort(key=lambda e: (-e.popularity, e.csv_row))
    return {"search_status": "measured" if primary else "suggested",
            "primary": primary, "supporting": supporting, "candidates": candidates,
            "rejected": rejected[:keep_rejected], "rejected_count": len(rejected),
            "searched_rows": len(index.rows), "type_rows": len(rows)}


def suggestion(facts, type_key, rules):
    """Natural supported phrase when a complete search found no measured fit (metrics stay null)."""
    t = rules.types.get(type_key, {}) if rules else {}
    noun = t.get("preferred_noun_ru") or t.get("type_ru") or ""
    aud = {"women": "женские", "men": "мужские"}.get(facts.get("audience"))
    if not noun:
        return None
    if aud and noun.endswith(("а", "я")):
        aud = aud[:-2] + "ая"
    elif aud and noun.endswith(("е", "о")) and noun not in ("боди",):
        aud = aud[:-2] + "ое"
    elif aud and not noun.endswith(("ы", "и")) and noun not in ("боди",):
        aud = aud[:-2] + "ий"
    return " ".join(x for x in (noun, aud) if x)
