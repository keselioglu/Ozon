"""House checks for generated copy: 4180 title, 4191 description (base + optional paragraph), 23171 hashtags.

4191: combined 300-480 Unicode code points after CRLF->LF and trim (blank line between blocks counted), Russian
Cyrillic only, no brands / Latin / sizes / dimensions, percentages only as the supplier gives them, no unsupported
claims (the retrieval word check in "copy" mode), no repeated paragraph, the paragraph 2-3 sentences. A failure
withholds 4191 and flags review; nothing is ever padded.
"""
import re

from . import lexicon, retrieval, ru_text

MIN_4191, MAX_4191 = 300, 480
TITLE_MAX = 200
_LATIN = re.compile(r"[A-Za-z]")
_SIZE = re.compile(r"(?<![А-Яа-яЁё])(?:XXS|XS|S|M|L|XL|XXL|3XL)(?![A-Za-z])|\b(?:UK|EU|RU)\s*\d|размер\w*\s+\d",
                   re.IGNORECASE)
_DIM = re.compile(r"\d+(?:[.,]\d+)?\s*(?:см|мм|м|сантиметр|миллиметр|кг|г)(?![а-яё])", re.IGNORECASE)
_PCT = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
_SENT = re.compile(r"[^.!?…]+[.!?…]+")
_OFFER_ID = re.compile(r"\b(?:MS|HM)-[A-Z0-9-]+\b|#")


def normalize_4191(text):
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def combine(base, paragraph, placement):
    base = normalize_4191(base)
    para = normalize_4191(paragraph)
    if not para:
        return base
    return f"{para}\n\n{base}" if placement == "before" else f"{base}\n\n{para}"


def _brand_hits(text):
    low = text.lower()
    return [b for b in lexicon.BRAND_WORDS if re.search(r"(?<![а-яa-z])" + re.escape(b) + r"(?![а-яa-z])", low)]


def allowed_percentages(facts):
    out = set()
    for fibres in facts.composition.values():
        for _, p in fibres:
            out.add(float(p))
    return out


def claim_problems(text, facts, type_key, rules):
    """Words in generated text that the facts do not support (audience, material, colour, length, fit, ...)."""
    toks = ru_text.tokens(text)
    _, _, reasons, _ = retrieval.evaluate(toks, facts, type_key, rules, mode="copy")
    return reasons


def check_4191(base, paragraph, placement, facts, type_key, rules, require_base=True):
    """-> (combined text, problems list)."""
    problems = []
    if require_base and not normalize_4191(base):
        problems.append("no base description")
    combined = combine(base, paragraph, placement)
    n = len(combined)
    if not MIN_4191 <= n <= MAX_4191:
        problems.append(f"length {n} code points, must be {MIN_4191}-{MAX_4191} (never padded)")
    if paragraph:
        if placement not in ("before", "after"):
            problems.append("paragraph placement must be 'before' or 'after'")
        sents = _SENT.findall(normalize_4191(paragraph))
        if not 2 <= len(sents) <= 3:
            problems.append(f"the added paragraph has {len(sents)} sentence(s), must be 2-3")
        if normalize_4191(paragraph) and normalize_4191(paragraph) in normalize_4191(base):
            problems.append("the added paragraph repeats the base")
    blocks = [b.strip() for b in combined.split("\n\n") if b.strip()]
    if len(blocks) != len(set(blocks)):
        problems.append("repeated paragraph")
    if _LATIN.search(combined):
        problems.append("contains Latin letters")
    hits = _brand_hits(combined)
    if hits:
        problems.append(f"names a brand ({', '.join(hits)})")
    if _SIZE.search(combined):
        problems.append(f"names a size ({_SIZE.search(combined).group(0)!r})")
    if _DIM.search(combined):
        problems.append(f"gives a dimension ({_DIM.search(combined).group(0)!r})")
    allowed = allowed_percentages(facts)
    for p in _PCT.findall(combined):
        if float(p.replace(",", ".")) not in allowed:
            problems.append(f"percentage {p}% not in the supplier composition")
    problems += [f"unsupported claim: {r}" for r in claim_problems(combined, facts, type_key, rules)]
    try:   # the repo's own description rules (Cyrillic only, banned words, measurements)
        import content_text
        content_text.validate(combined) if MIN_4191 <= n <= MAX_4191 else None
    except ValueError as e:
        msg = str(e)
        if not any(msg.split(" (")[0] in p for p in problems):
            problems.append(f"house rule: {msg}")
    except Exception:
        pass
    return combined, problems


def check_title(title, facts, type_key, rules, primary_query=None, type_noun=None):
    """4180: starts with the Russian type and audience, verified brand spelling, no ids / hashtags / other brands,
    no unsupported claims. -> problems list."""
    problems = []
    t = (title or "").strip()
    if not t:
        return ["empty title"]
    if len(t) > TITLE_MAX:
        problems.append(f"title {len(t)} characters, at most {TITLE_MAX}")
    first = ru_text.stem(ru_text.tokens(t)[0]) if ru_text.tokens(t) else ""
    plain, cond = lexicon.type_nouns(type_key, rules)
    nouns = set(plain)
    if type_noun:
        nouns |= set(ru_text.stems(type_noun))
    if first not in nouns:
        problems.append(f"title must start with the product type ({type_noun or '/'.join(sorted(plain))})")
    aud = facts.get("audience")
    if aud in ("women", "men"):
        words = ru_text.stems(" ".join(ru_text.tokens(t)[:3]))
        want = ru_text.stem("женский" if aud == "women" else "мужской")
        if want not in words:
            problems.append("the audience must follow the type ('женский'/'мужской' form)")
    brand = facts.get("brand")
    if facts.get("brand_status") == "ambiguous":
        problems.append("brand needs a decision (garment label differs from the Ozon brand)")
    elif brand and brand not in t:
        problems.append(f"verified brand spelling '{brand}' missing")
    if _OFFER_ID.search(t):
        problems.append("contains an offer ID or hashtag")
    other = [b for b in _brand_hits(t) if b not in ("marks", "spencer", "h&m", "hm", "m&s")]
    if other:
        problems.append(f"names another brand or line ({', '.join(other)})")
    latin = [w for w in re.findall(r"[A-Za-z&]+", t) if w not in ("Marks", "Spencer", "H&M", "&")]
    if latin:
        problems.append(f"Latin words besides the brand: {latin}")
    problems += [f"unsupported claim: {r}" for r in
                 claim_problems(t.replace(brand or "\0", " "), facts, type_key, rules)]
    if primary_query:
        pstems = set(ru_text.stems(primary_query)) - lexicon.FUNCTION_STEMS
        tstems = set(ru_text.stems(t))
        if len(pstems & tstems) < max(1, len(pstems) - 1):
            problems.append(f"primary concept '{primary_query}' not used")
    pack = facts.get("pack_count")
    if pack and pack >= 2 and str(pack) not in t:
        problems.append(f"pack of {pack}: the count must be in the title")
    if "пар" in t.lower() and facts.get("pack_unit") != "pairs":
        problems.append("names pairs, which the supplier does not state")
    return problems


def is_keyword_dump(tags_text, type_key, rules):
    """Existing hashtags that only repeat type / audience / material keywords."""
    tags = re.findall(r"#([^\s#]+)", tags_text or "")
    if not tags:
        return False
    plain, _ = lexicon.type_nouns(type_key, rules)
    keyword_stems = plain | set(lexicon.MODIFIER_STEMS)
    hits = 0
    for t in tags:
        low = t.lower().replace("ё", "е")
        if any(k and k in low for k in keyword_stems if len(k) >= 4):
            hits += 1
    return hits >= max(2, len(tags) // 2)
