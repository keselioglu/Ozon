"""
Product descriptions (Ozon annotation, attribute 4191) and the label texts Состав (4604) / Уход (4655)
for the content job.

How Ozon scores the text part of the content rating (measured 2026-12-02 on 12,376 rated M&S offers;
the text group is capped at 100):
  "Аннотация более 100 знаков и до 500"  (text_annotation_100_chars)  100 points  <- the one that matters
  "Аннотация более 500 знаков"          (text_annotation_500_chars)   50 points
  "Заполнен Rich-контент"               (text_rich)                   50 points
So a description of 100-500 characters alone gives the full 100, and a LONGER one scores LESS (50).
(2026-12-01/02 the job wrote 600-1500 characters and cut 139 offers' text score from 100 to 50; repaired.)

build_annotation() writes a 300-480 character description (safely inside 100-500), same house rules as
auto_translate.py: Cyrillic only, no brand names, no links / calls to action / other marketplaces, and NO
invented facts. Since task #396 it is given the full source facts (content_facts: the M&S page's
description paragraph, detail lines, composition and care lines, colour, other properties; since task #397
also the H&M page's description, composition / care lines, colour and product attributes such as fit,
length, sleeve and neckline) and states them: exact fabric mix, fit, length, sleeve, neckline, details,
care, the colour in Russian.
validate(text, source_text) then rejects any percentage the material didn't give, and always rejects
measurements, sizes and the model's height. One retry with the validation error fed back (a too-long text
gets told how many characters to cut); if both tries are only too long, the text is cut back to its whole
leading sentences when that is 300-480 characters and passes every check (trim_to_sentences: nothing is
added). Otherwise None.

build_label() writes Состав / Уход from the source label (one model call, JSON, one retry), checked in code:
composition only with the source's exact percentages, care only with numbers from the source care lines.
A part that fails both tries is None (the live value is kept). composition_differs() / care_differs() tell
whether the live value needs the new one.
"""
import json
import re

from auto_translate import EFFORT, MODEL  # same model and effort as the listing translations
import ai_usage
from content_facts import has_source_facts, percentages

MIN_CHARS, MAX_CHARS = 300, 480  # Ozon scores 100-500 characters highest (see above)

SYSTEM = """You write the Russian product description (annotation) for an Ozon clothing listing.
Rules -- a listing that breaks them is rejected:
- Russian, Cyrillic letters only: no Latin letters at all (write "клиновидный вырез", not "V-образный").
  Write temperatures in words ("стирка при 40 градусах"), never "°C": the C is a Latin letter.
- Between 300 and 480 characters (never more than 480): aim for about 400 characters.
- Describe only this product and state its real facts from the material you are given: the exact
  fabric mix, fit, length, sleeve, neckline, details and care. Name the item's colour in Russian.
- Use ONLY facts from the material you are given. Fibre percentages: only those given, exactly as
  given (never rounded, never added). Never invent certifications, country of origin or warranty. If a
  fact isn't given, don't state it; describe style and use instead.
- Never give measurements (centimetres, millimetres), sizes or the model's height.
- Do not name construction details that are not in the material: neckline shape, collar, cuffs,
  ribbing, hems, pockets, buttons, zips, lining, waistband, straps. If the material doesn't
  mention one, leave it out.
- The source texts are often Turkish: translate their facts into natural Russian, never copy them.
- No brand names, no links, no contact details, no calls to action, no other marketplaces, no
  comparisons with other brands.
Respond with only the description text."""

LABEL_SYSTEM = """You translate a clothing label into the Russian values of two Ozon attributes.
- "composition" (Состав): starts with "Состав:", then every fibre in Russian with its percentage,
  exactly the percentages of the source label (same numbers, same count, none added, none dropped,
  none rounded). Parts such as the lining keep their own percentages after a semicolon. House style:
  "Состав: полиэстер 64%, вискоза 30%, эластан 6%; подкладка: полиэстер 100%".
  null when no composition is given.
- "care" (Уход): the care lines in Russian, one short sentence per source line, in the same order,
  e.g. "Стирка при 40°C. Сушить в машине при средней температуре. Гладить при низкой температуре.".
  Use only numbers that are in the source care lines; temperatures as "40°C". null when no care is given.
- Cyrillic letters, digits and punctuation only (the "°C" of a temperature is the one exception).
  No brand names, no Turkish or English words, no facts that are not on the label.
Respond with only the JSON object."""

LABEL_SCHEMA = {
    "type": "object",
    "properties": {
        "composition": {"type": ["string", "null"]},
        "care": {"type": ["string", "null"]},
    },
    "required": ["composition", "care"],
    "additionalProperties": False,
}

COMPOSITION_MAX_CHARS = 300
CARE_MIN_CHARS, CARE_MAX_CHARS = 10, 400

_LATIN = re.compile(r"[A-Za-z]")
_OTHER = re.compile(r"[^Ѐ-ӿ0-9\s.,:;!?()\[\]«»\"'„“”‘’\-–—/%°№+*]")
_BANNED = re.compile(r"https?://|www\.|ozon|wildberries|яндекс|маркетплейс|marks|spencer|h&m", re.IGNORECASE)
# A measurement applies to one size only; the model's height / a size number is not a product fact.
_MEASUREMENT = re.compile(r"\d+(?:[.,]\d+)?\s*(?:см(?![а-яё])|мм(?![а-яё])|сантиметр|миллиметр)", re.IGNORECASE)
_HEIGHT_OR_SIZE = re.compile(r"(?<![а-яё])(?:рост|размер)[а-яё]*(?:\s+[а-яё]+)?\s+\d", re.IGNORECASE)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_SENTENCE_END = re.compile(r"[.!?]+(?:\s+|$)")
_CYRILLIC_WORD = re.compile(r"[а-яё]{4,}", re.IGNORECASE)


def _fmt_nums(nums):
    return ", ".join(f"{n:g}" for n in nums) or "none"


def validate(text, source_text=None):
    """Raises ValueError with the reason if `text` breaks a rule; returns the stripped text.
    source_text (task #396): what the model was given; every percentage in `text` must be among its own."""
    if not isinstance(text, str):
        raise ValueError("no text")
    t = text.strip()
    if not MIN_CHARS <= len(t) <= MAX_CHARS:
        raise ValueError(f"length {len(t)} characters, must be {MIN_CHARS}-{MAX_CHARS}")
    m = _LATIN.search(t)
    if m:
        raise ValueError(f"contains a Latin letter ({t[max(0, m.start() - 15):m.end() + 15]!r})")
    m = _OTHER.search(t)  # e.g. a stray Korean "드" seen in a 2026-11-25 test output
    if m:
        raise ValueError(f"contains a character that is not Cyrillic/digits/punctuation "
                         f"({t[max(0, m.start() - 15):m.end() + 15]!r})")
    m = _BANNED.search(t)
    if m:
        raise ValueError(f"contains a forbidden word ({m.group(0)!r})")
    m = _MEASUREMENT.search(t)
    if m:
        raise ValueError(f"contains a measurement ({m.group(0)!r}): never give centimetres or millimetres")
    m = _HEIGHT_OR_SIZE.search(t)
    if m:
        raise ValueError(f"names a height or size ({m.group(0)!r}): never give the model's height or sizes")
    if source_text is not None:
        allowed = set(percentages(source_text if isinstance(source_text, str) else json.dumps(
            source_text, ensure_ascii=False)))
        extra = [p for p in percentages(t) if p not in allowed]
        if extra:
            raise ValueError(f"percentage(s) {_fmt_nums(extra)}% not in the material "
                             f"(given: {_fmt_nums(sorted(allowed))}): use only the given percentages")
    return t


def _clean_list(value):
    if isinstance(value, str):
        value = [value]
    return [str(x).strip() for x in (value or []) if isinstance(x, (str, int, float)) and str(x).strip()]


def _is_structured(source_facts):
    return isinstance(source_facts, dict) and any(
        k in source_facts for k in ("details", "composition", "care", "other"))


def annotation_material(name, translation, source_facts, colour=None):
    """The dict the model is given (what validate() checks percentages against). Empty values left out.
    With structured source facts (content_facts.ms_facts_from_specs) the translation's material / care
    are left out when the source gives its own composition / care (ours are often a house default)."""
    tr = translation or {}
    if _is_structured(source_facts):
        sf = source_facts
        facts = {
            "name (Russian)": name,
            "colour": colour or sf.get("colour"),
            "source description": sf.get("description"),
            "source details": _clean_list(sf.get("details")),
            "source composition": sf.get("composition"),
            "source care": _clean_list(sf.get("care")),
            "other source properties": sf.get("other") or None,
            "source attributes": sf.get("attributes") or None,      # H&M product attributes (task #397)
            "current description": tr.get("description"),
        }
        if not sf.get("composition"):
            facts["material"] = tr.get("material_composition") or tr.get("material_text")
        if not sf.get("care"):
            facts["care"] = tr.get("care_text")
    else:
        facts = {
            "name (Russian)": name,
            "colour": colour,
            "current description": tr.get("description"),
            "material": tr.get("material_composition") or tr.get("material_text"),
            "care": tr.get("care_text"),
            "source page specs": source_facts,
        }
    return {k: v for k, v in facts.items() if v not in (None, "", [], {})}


def build_annotation(name, translation, source_facts, client=None, colour=None):
    """-> (text, None) or (None, reason).
    translation: the on-file auto_translate entry (may be None when source facts exist);
    source_facts: content_facts.ms_facts_from_specs() output (task #396) or hm_facts_from_variation() output
    (H&M, task #397: description, composition / care lists, attributes), or an older dict/str of the source
    page's specs; colour: the item's colour as we know it (source / Ozon values)."""
    if not translation and not (_is_structured(source_facts) and has_source_facts(source_facts)):
        return None, "no translation and no source facts"
    import jiter_fallback  # noqa: F401  (Windows Smart App Control may block the jiter DLL, task #470)
    import anthropic
    client = client or anthropic.Anthropic()
    facts = annotation_material(name, translation, source_facts, colour)
    material = json.dumps(facts, ensure_ascii=False, indent=1)
    messages = [{"role": "user", "content": "Material:\n" + material}]
    answers = []
    for attempt in range(2):
        try:
            r = client.messages.create(model=MODEL, max_tokens=1200, system=SYSTEM, messages=messages,
                                       output_config={"effort": EFFORT})
            ai_usage.record(r, "content")
        except anthropic.APIError as e:
            return None, f"API error: {e}"
        if r.stop_reason == "refusal":
            return None, "refused"
        text = "".join(b.text for b in r.content if b.type == "text").strip()
        answers.append(text)
        try:
            return validate(text, source_text=material), None
        except ValueError as e:
            if attempt == 1:
                # last resort for a text that is only too long: drop whole trailing sentences (never adds
                # anything); the shortened text must pass every check (2026-12-14 preview: 494 characters twice)
                for answer in reversed(answers):
                    trimmed = trim_to_sentences(answer, source_text=material)
                    if trimmed:
                        return trimmed, None
                return None, f"failed validation: {e}"
            messages = messages + [{"role": "assistant", "content": text},
                                   {"role": "user", "content": f"Rejected: {e}. {_fix_hint(text)}"}]
    return None, "unreachable"


def _fix_hint(text):
    n = len(text.strip())
    if n > MAX_CHARS:
        return (f"Shorten it by at least {n - 420} characters (aim for about 400 characters), keep the fabric mix, "
                f"fit and care, and reply with the corrected text.")
    if n < MIN_CHARS:
        return (f"Lengthen it by at least {MIN_CHARS + 30 - n} characters with facts from the material only, and "
                f"reply with the corrected text.")
    return "Fix only that and reply with the corrected text."


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?…])\s+")


def trim_to_sentences(text, source_text=None):
    """A text over MAX_CHARS cut back to its longest run of whole leading sentences that is MIN_CHARS-MAX_CHARS
    long and passes validate(); None when there is none (or the text isn't too long). Never raises."""
    try:
        t = (text or "").strip()
        if len(t) <= MAX_CHARS:
            return None
        out = ""
        for sentence in _SENTENCE_SPLIT.split(t):
            candidate = f"{out} {sentence}".strip()
            if len(candidate) > MAX_CHARS:
                break
            out = candidate
        if not MIN_CHARS <= len(out) <= MAX_CHARS:
            return None
        return validate(out, source_text=source_text)
    except Exception:
        return None


build_long_annotation = build_annotation  # old name


# ---------------------------------------------------------------------------
# Состав (4604) / Уход (4655) from the source label (task #396)
# ---------------------------------------------------------------------------

def _care_text(source_care):
    return " ".join(_clean_list(source_care))


def _check_chars(t, label):
    m = _LATIN.search(t)
    if m:
        raise ValueError(f"{label} contains a Latin letter ({t[max(0, m.start() - 15):m.end() + 15]!r})")
    m = _OTHER.search(t)
    if m:
        raise ValueError(f"{label} contains a character that is not Cyrillic/digits/punctuation "
                         f"({t[max(0, m.start() - 15):m.end() + 15]!r})")
    m = _BANNED.search(t)
    if m:
        raise ValueError(f"{label} contains a forbidden word ({m.group(0)!r})")


def validate_composition(text, source_composition):
    """Raises ValueError unless `text` is a Состав value with exactly the source's percentages."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("composition missing")
    t = re.sub(r"\s+", " ", text).strip()
    if not t.startswith("Состав:"):
        raise ValueError("composition must start with 'Состав:'")
    if len(t) > COMPOSITION_MAX_CHARS:
        raise ValueError(f"composition is {len(t)} characters, at most {COMPOSITION_MAX_CHARS}")
    _check_chars(t, "composition")
    want, got = percentages(source_composition or ""), percentages(t)
    if got != want:
        raise ValueError(f"composition percentages {_fmt_nums(got)} must be exactly the label's {_fmt_nums(want)}")
    return t


def validate_care(text, source_care):
    """Raises ValueError unless `text` is an Уход value built from the source care lines only."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("care missing")
    t = re.sub(r"\s+", " ", text).strip()
    if not CARE_MIN_CHARS <= len(t) <= CARE_MAX_CHARS:
        raise ValueError(f"care is {len(t)} characters, must be {CARE_MIN_CHARS}-{CARE_MAX_CHARS}")
    _check_chars(t.replace("°C", "°"), "care")
    lines = _clean_list(source_care)
    allowed = {n.replace(",", ".") for n in _NUMBER.findall(_care_text(lines))}
    extra = [n for n in _NUMBER.findall(t) if n.replace(",", ".") not in allowed]
    if extra:
        raise ValueError(f"care has number(s) {', '.join(extra)} that the label's care lines don't have")
    sentences = [s for s in _SENTENCE_END.split(t) if s.strip()]
    if len(sentences) > len(lines) + 1:
        raise ValueError(f"care has {len(sentences)} sentences, the label has {len(lines)} care line(s)")
    return t


def build_label(source_composition, source_care, client=None):
    """({"composition": str|None, "care": str|None}, notes) for the Ozon Состав / Уход attributes from the
    source label (composition: a text, or H&M's list of composition lines, joined with '; '). composition
    only when the source composition has a percentage; care only when source care lines exist. One model call (JSON schema), one retry with the errors fed back; a part that fails
    both tries is None (the caller keeps the live value)."""
    result = {"composition": None, "care": None}
    notes = []
    if isinstance(source_composition, (list, tuple)):     # H&M: one line per part (task #397)
        source_composition = "; ".join(_clean_list(source_composition))
    comp_src = source_composition.strip() if isinstance(source_composition, str) else ""
    want_comp = bool(percentages(comp_src))
    care_lines = _clean_list(source_care)
    want_care = bool(care_lines)
    if not want_comp and not want_care:
        return result, notes
    import jiter_fallback  # noqa: F401  (Windows Smart App Control may block the jiter DLL, task #470)
    import anthropic
    client = client or anthropic.Anthropic()
    label = {"composition": comp_src if want_comp else None, "care lines": care_lines if want_care else None}
    messages = [{"role": "user", "content": "Source label (Turkish):\n" + json.dumps(label, ensure_ascii=False, indent=1)
                 + "\n\nWrite " + " and ".join(k for k, w in (("composition", want_comp), ("care", want_care)) if w)
                 + "; the other key is null."}]
    checks = {"composition": (want_comp, lambda t: validate_composition(t, comp_src)),
              "care": (want_care, lambda t: validate_care(t, care_lines))}
    for attempt in range(2):
        try:
            r = client.messages.create(model=MODEL, max_tokens=800, system=LABEL_SYSTEM,
                                       output_config={"format": {"type": "json_schema", "schema": LABEL_SCHEMA},
                                                      "effort": EFFORT},
                                       messages=messages)
            ai_usage.record(r, "content")
        except anthropic.APIError as e:
            notes.append(f"label: API error: {e}")
            return result, notes
        if getattr(r, "stop_reason", None) == "refusal":
            notes.append("label: refused")
            return result, notes
        raw = "".join(b.text for b in r.content if getattr(b, "type", None) == "text").strip()
        try:
            answer = json.loads(raw)
        except ValueError:
            answer = None
        errors = []
        if not isinstance(answer, dict):
            errors.append("the answer was not a JSON object")
            answer = {}
        for key, (wanted, check) in checks.items():
            if not wanted or result[key] is not None:
                continue
            try:
                result[key] = check(answer.get(key))
            except ValueError as e:
                errors.append(str(e))
        if not errors:
            break
        if attempt == 1:
            notes.append("label: failed validation: " + "; ".join(errors))
            break
        messages = messages + [{"role": "assistant", "content": raw or "{}"},
                               {"role": "user", "content": "Rejected: " + "; ".join(errors)
                                + ". Fix only that and reply with the corrected JSON object."}]
    return result, notes


def _stems(text):
    return {w.lower().replace("ё", "е")[:5] for w in _CYRILLIC_WORD.findall(text or "")}


def composition_differs(live, new):
    """True when the live Состав needs the new one: live empty, a different percentage multiset, or a
    different set of fibre-word stems (Cyrillic words of 4+ letters, first 5 letters, ё = е)."""
    if not isinstance(live, str) or not live.strip():
        return True
    if not isinstance(new, str) or not new.strip():
        return False
    return percentages(live) != percentages(new) or _stems(live) != _stems(new)


def _norm_care(text):
    t = (text or "").casefold().replace("ё", "е").replace("°c", "°").replace("°с", "°")
    t = re.sub(r"\s+", " ", t).strip()
    return t.rstrip(" .!?;,").strip()


def care_differs(live, new):
    """True when the live Уход differs from the new one (casefold, ё = е, '°C' = '°', spaces collapsed,
    end punctuation stripped)."""
    if not isinstance(new, str) or not new.strip():
        return False
    return _norm_care(live if isinstance(live, str) else "") != _norm_care(new)
