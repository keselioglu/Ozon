"""
Generates a Russian translation entry for a newly-crawled, untranslated product by
calling the Anthropic API directly, and appends it to PRODUCT_TRANSLATIONS in
ozon_translations.py.

This exists for unattended (Task Scheduler) runs where no one is available to write
the translation by hand, as was done for the first 24 products. It targets the exact
same style, structure, and Ozon content-policy constraints as those hand-written
entries — see ozon_translations.py's module docstring and existing entries, which are
fed to the model as few-shot examples below.

Task #398 (owner 2026-12-14): the description is 300-480 characters, written only from the source page's
facts in specs_json (M&S: the description paragraph, detail bullets, composition and care lines that
crawler.extract_product stores; H&M: hm_catalog.specs_for_translation's description, composition, care,
colour and product attributes), and must pass content_text.validate with those specs as the source (no
percentage the specs don't give, no measurements / sizes / model height, Cyrillic only). The few-shot
examples' descriptions are shorter than that; the prompt says so. Every other field keeps its rules.
Colour: an M&S translation is stored per article code and reused for every colour page of that article, so the
M&S description never names the colour; an H&M 10-digit article is one colour, so its description names it
(system_prompt_for).
"""
import json
import re
import sys

import jiter_fallback  # noqa: F401  (Windows Smart App Control may block the jiter DLL, task #470)
import anthropic
from dotenv import load_dotenv

load_dotenv()

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import ai_usage
from ozon_mapping import resolve_category_and_type

# Owner 2026-12-16: Claude Haiku 5.5 at effort low (30-product test: every description valid, $0.0015 a product
# vs $0.047 on claude-opus-5). Also used by content_text.py / content_attributes.py (the 07:30 content job).
MODEL = "claude-haiku-5-5"
EFFORT = "low"   # less thinking: thinking counts against max_tokens and cut answers off at medium/high
RETRY_MAX_TOKENS = 3000   # an answer cut off or empty is asked for once more with this room (2026-12-16)

# Material dictionary IDs verified against Ozon's live attribute dictionary (attribute
# 4496 "Material", CATEGORY_ID_CLOTHING/TYPE_ID_SWEATER — confirmed live, 2026-09-07:
# queried /v1/description-category/attribute/values directly rather than trusting the
# model to know real dictionary ids). If the source material text doesn't clearly
# match one of these, material_id is left null rather than guessed, same as the
# "Synthetic" case in the T81006849L entry.
#
# The wool/acrylic/cashmere/mohair/knitwear entries were added after Kazak (sweater)
# support surfaced a real bug: the model was inventing plausible-looking numeric ids
# for materials with no whitelist entry (wool-family fabrics) instead of returning
# null as instructed -- 20 products failed validation in the first Kazak translate
# run, several with ids that don't exist in Ozon's dictionary at all (confirmed via
# the same live query). The fix is a real dictionary lookup, not a wider net for the
# model to guess into -- see SYSTEM_PROMPT's material_id rule, which lists these by
# name so the model matches against real options instead of inventing one.
KNOWN_MATERIAL_IDS = {
    "модал": 61952,
    "хлопок": 62174,
    "вискоза": 61786,
    "шерсть": 62196,          # Wool
    "акрил": 61748,           # Acrylic
    "кашемир": 61869,         # Cashmere
    "мохер": 61954,           # Mohair
    "мериносовая шерсть": 61935,  # Merino wool
    "трикотаж": 62135,        # Knitwear
    "полиамид": 62024,        # Polyamide
    "полиэстер": 62044,       # Polyester
}

# planting_type_id values already verified against Ozon's live dictionary, reused from
# the existing underwear entries. Only relevant for underwear (CATEGORY_ID); never set
# for tank tops or other categories.
PLANTING_TYPE_HIGH = 45007   # "High" — high-leg / high-waist cuts
PLANTING_TYPE_MEDIUM = 45009  # "Medium" — shorts / Brazilian cuts
PLANTING_TYPE_LOW = 45008     # "Low" — thong cuts

SYSTEM_PROMPT = """You are writing Russian-language Ozon marketplace listing content for Marks & Spencer \
women's underwear and loungewear products sold via a Turkish M&S storefront, for a Russian seller account.

You will be given the product's Turkish source name and any specs scraped from the source page. Write a \
Russian translation entry as JSON matching the exact schema and style shown in the examples.

Hard rules (Ozon rejects listings that violate these):
- "name" and "description" must be entirely in Cyrillic — zero Latin characters, including no English \
product-line names left untranslated. Transliterate brand/line names into Cyrillic (e.g. "Rosalie" -> "Розали"). \
Shape letters are Latin too: write a V-neck as "клиновидный вырез" (never "V-образный"), a U-neck as \
"глубокий округлый вырез", an A-line as "трапециевидный силуэт", a T-shirt as "футболка".
- "description" must be purely descriptive of the product itself. No external links, no seller contact info, \
no calls to action ("посетите наш сайт", "смотрите наш ассортимент"), no comparisons to other brands or \
marketplaces, no mentions of other marketplaces.
- Do not fabricate specific facts you don't have: no invented fiber percentages, no invented certifications, \
no invented warranty terms. If you don't know the exact composition, state only the material name(s) you can \
infer from the source text (e.g. "Состав: хлопок, эластан") without percentages — elastane/spandex trim is a \
safe inference for stretch underwear/loungewear if the source implies stretch, but do not invent it if nothing \
suggests it.
- "material_id" must be null unless the material clearly matches ONE of these known dictionary entries by name — \
модал (Modal), хлопок (Cotton), вискоза (Viscose), шерсть (Wool), акрил (Acrylic), кашемир (Cashmere), \
мохер (Mohair), мериносовая шерсть (Merino wool), трикотаж (Knitwear/generic knit), полиамид (Polyamide), \
полиэстер (Polyester) — do NOT invent a numeric id for any other material, even one that sounds plausible: only \
use an id from this exact list, by matching the material NAME, never guess or recall an id from memory. If the \
source material is something else entirely, or a blend with no single clean match, set material_id to null and \
still describe it honestly in material_text/material_composition.
- "planting_type_id" must be null for anything that is not underwear (tank tops, tops, etc. never get this \
field). For underwear, use 45007 (high leg/waist), 45009 (medium/shorts/Brazilian), or 45008 (low/thong) based \
on the cut described in the source name, or null if the cut isn't specified.
- "care_text" should be the same standard care instructions used across the existing catalog unless the source \
clearly implies different care (e.g. hand-wash-only for lace), matching this house style: \
"Машинная стирка при 30°C. Не отбеливать. Сушить при низкой температуре." (or the hand-wash variant for delicate \
lace pieces, matching the T81006849L example).
- "hashtags" must be EXACTLY 5 lowercase Russian hashtags, space-separated, each starting with #, no spaces \
within a tag. Do NOT include the brand name in any tag (no "MarksSpencer", no "marks", no "spencer" in any form). \
Each tag should be a term a real buyer would plausibly search for: garment type, material, fit/cut, style \
features, or a broader category term (e.g. женское белье) — based only on facts already in the name/specs given, \
never invented.
- "description" must NOT contain the hashtags or any other keyword list — Ozon's own PDP validation rejects a \
description containing a "long list" of search keywords (confirmed live, 2026-08-27), since hashtags belong only \
in the dedicated "hashtags" field. Keep "description" as pure descriptive prose only.
- "description" is 300-480 characters (never more than 480; aim for about 400), Russian prose written ONLY from \
the facts given in the name and the scraped specs: the description paragraph ("Ürün Açıklaması" / "Açıklama"), \
the detail bullets ("Ürün Detayı"), the fabric composition ("Kumaş İçeriği" / "Materyal"), the care lines \
("Bakım Talimatları" / "Bakım") and the H&M product attributes ("Özellikler": fit, length, sleeve, neckline, \
weight, ...). State the real facts given: fabric mix, fit, length, sleeve, neckline, details, care. \
Do not name the colour: one M&S description is used for every colour of the article. \
Fibre percentages only exactly as given in the specs (never rounded, never \
added; none when the specs give none). Write temperatures in words ("стирка при 40 градусах"), never "°C" (the C \
is a Latin letter); no ™ or ® signs. Never give measurements (centimetres, millimetres), sizes or the model's \
height. Do not name construction details the specs don't mention; if a fact isn't given, don't state it — \
describe style and use instead.
- Match the tone and sentence structure of the examples. The examples' descriptions are shorter than required: \
yours must be 300-480 characters.

Respond with ONLY the JSON object, no other text."""

FEW_SHOT_EXAMPLES = """Example 1 (underwear, high-leg cut, lace, synthetic — no material_id match):
{
  "name": "Розали трусы с высоким вырезом на ноге",
  "description": "Женские трусы с высоким вырезом на ноге и кружевной отделкой. Синтетический материал, элегантный крой, мягкая посадка по фигуре.",
  "material_id": null,
  "material_text": "Синтетика",
  "material_composition": "Состав: синтетика, кружевная отделка",
  "planting_type_id": 45007,
  "care_text": "Ручная стирка при низкой температуре. Не отбеливать. Не сушить в стиральной машине.",
  "hashtags": "#трусы #женскоебелье #кружевныетрусы #высокаяпосадка #трусыскружевом"
}

Example 2 (underwear set, medium cut, cotton):
{
  "name": "Комплект из 5 трусов Бразилиана с кружевной отделкой",
  "description": "Комплект из 5 пар женских трусов бразилиана из хлопкового трикотажа с кружевным принтом. Дышащий материал, средняя посадка, мягкая эластичная резинка.",
  "material_id": 62174,
  "material_text": "Хлопок",
  "material_composition": "Состав: хлопок, эластан",
  "planting_type_id": 45009,
  "care_text": "Машинная стирка при 30°C. Не отбеливать. Сушить при низкой температуре.",
  "hashtags": "#трусы #женскоебелье #бразилиана #хлопковоебелье #трусыхлопок"
}

Example 3 (tank top, modal — no planting_type_id, not underwear):
{
  "name": "Комплект из 2 маек Flexifit™ без рукавов",
  "description": "Комплект из 2 женских маек без рукавов из мягкого модалового трикотажа. Однотонная расцветка, эластичная посадка без сдавливания.",
  "material_id": 61952,
  "material_text": "Модал",
  "material_composition": "Состав: модал, эластан",
  "care_text": "Машинная стирка при 30°C. Не отбеливать. Сушить при низкой температуре.",
  "hashtags": "#майка #женскоебелье #модал #безрукавов #домашняяодежда"
}

Example 4 (sweater, wool blend — no planting_type_id, not underwear):
{
  "name": "Пуловер с круглым вырезом из шерсти",
  "description": "Женский пуловер с круглым вырезом из мягкой шерстяной пряжи. Классический крой, эластичная резинка на манжетах и подоле.",
  "material_id": 62196,
  "material_text": "Шерсть",
  "material_composition": "Состав: шерсть, полиамид",
  "care_text": "Ручная стирка при низкой температуре. Не отбеливать. Сушить в разложенном виде.",
  "hashtags": "#пуловер #женскийсвитер #шерсть #круглыйвырез #трикотаж"
}"""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "description": {"type": "string"},
        "material_id": {"type": ["integer", "null"]},
        "material_text": {"type": "string"},
        "material_composition": {"type": "string"},
        "planting_type_id": {"type": ["integer", "null"]},
        "care_text": {"type": "string"},
        "hashtags": {"type": "string"},
    },
    "required": [
        "name", "description", "material_id", "material_text",
        "material_composition", "care_text", "hashtags",
    ],
    "additionalProperties": False,
}

_LATIN_RE = re.compile(r"[A-Za-z]")
_ALLOWED_LATIN_TOKENS = re.compile(r"MarksSpencer|™")
_BRAND_WORDS_RE = re.compile(r"marks|spencer|марк|спенсер", re.IGNORECASE)
from ozon_mapping import HASHTAG_RE as _HASHTAG_RE  # noqa: E402  (Ozon's allowed hashtag characters)


def _has_disallowed_latin(text):
    """True if text contains Latin letters outside the allowed brand/trademark tokens."""
    stripped = _ALLOWED_LATIN_TOKENS.sub("", text)
    return bool(_LATIN_RE.search(stripped))


def _validate_hashtags(hashtags):
    """Raises ValueError if hashtags aren't exactly 5 well-formed, brand-free,
    fully-Cyrillic tags (business instruction, 2026-08-26: hashtags exclude
    the brand name and cover 5 potential buyer searches). Confirmed on real
    output from fix_hashtags.py: the model occasionally slips a single Latin
    lookalike letter into an otherwise-Cyrillic word (e.g. "kружевом" with a
    Latin k) — a real Ozon content-policy violation a brand/count check alone
    wouldn't catch."""
    tags = hashtags.split()
    if len(tags) != 5:
        raise ValueError(f"expected exactly 5 hashtags, got {len(tags)}: {hashtags!r}")
    for tag in tags:
        if not tag.startswith("#"):
            raise ValueError(f"hashtag {tag!r} does not start with #")
        if _BRAND_WORDS_RE.search(tag):
            raise ValueError(f"hashtag {tag!r} contains a brand reference — not allowed")
        if _LATIN_RE.search(tag):
            raise ValueError(f"hashtag {tag!r} contains a Latin character — not allowed")
        if not _HASHTAG_RE.fullmatch(tag):
            raise ValueError(f"hashtag {tag!r} has characters Ozon does not allow")


def _source_text(specs_json):
    """The specs as the text the model was given (what the description's percentages are checked against):
    a str as is, None -> '', anything else (a dict, pandas NaN) as str()."""
    if specs_json is None:
        return ""
    return specs_json if isinstance(specs_json, str) else str(specs_json)


def _validate_translation(entry, is_underwear, source_text=None):
    """Raises ValueError with a clear reason if the entry violates a hard policy rule.
    Returns nothing on success — caller treats a clean return as pass.
    Task #398: the description must also pass content_text.validate (300-480 characters, Cyrillic only, no
    measurements / sizes / model height, and with source_text, the specs the model was given, only their
    percentages)."""
    if _has_disallowed_latin(entry["name"]):
        raise ValueError(f"name contains Latin characters: {entry['name']!r}")
    if _has_disallowed_latin(entry["description"]):
        raise ValueError(f"description contains Latin characters: {entry['description']!r}")

    banned_phrases = [
        "посетите", "наш сайт", "наш ассортимент", "смотрите", "www.", "http",
        "instagram", "телефон", "звоните", "контакт",
    ]
    lower_desc = entry["description"].lower()
    for phrase in banned_phrases:
        if phrase in lower_desc:
            raise ValueError(f"description appears to violate content policy (found {phrase!r}): {entry['description']!r}")

    if entry.get("material_id") is not None:
        if entry["material_id"] not in KNOWN_MATERIAL_IDS.values():
            raise ValueError(f"material_id {entry['material_id']!r} is not a known verified dictionary value")

    if not is_underwear and entry.get("planting_type_id") is not None:
        raise ValueError("planting_type_id set on a non-underwear product — must be null")

    if is_underwear and entry.get("planting_type_id") is not None:
        valid = {PLANTING_TYPE_HIGH, PLANTING_TYPE_MEDIUM, PLANTING_TYPE_LOW}
        if entry["planting_type_id"] not in valid:
            raise ValueError(f"planting_type_id {entry['planting_type_id']!r} is not a known verified value")

    _validate_hashtags(entry["hashtags"])
    # Ozon's own PDP validation rejects a description containing a keyword
    # list (confirmed live, 2026-08-27) -- the hashtags must NOT also appear
    # in the description, only in the dedicated hashtags field.
    if entry["description"].rstrip().endswith(entry["hashtags"]):
        raise ValueError(
            f"description ends with the hashtags — Ozon rejects this as a keyword list in the "
            f"description (confirmed 2026-08-27): description={entry['description']!r}"
        )
    if len(entry["description"]) > 500:
        raise ValueError(f"description is {len(entry['description'])} chars, over the 500 cap")
    # Task #398: the same description rules as the content job (content_text imports MODEL from here,
    # so it is imported lazily).
    import content_text
    try:
        content_text.validate(entry["description"], source_text=source_text)
    except ValueError as e:
        raise ValueError(f"description {e}") from None


def _length_hint(entry):
    """For the retry message: how far the description is off 300-480 characters ('' when it isn't). Never
    raises."""
    try:
        n = len(entry["description"].strip())
    except Exception:
        return ""
    if n > 480:
        return (f"The description is {n} characters: shorten it by at least {n - 420} characters (aim for about "
                f"400), keep the fabric mix, fit and care. ")
    if n < 300:
        return (f"The description is {n} characters: lengthen it by at least {330 - n} characters with facts from "
                f"the specs only. ")
    return ""


def _extra_kind(type_id):
    """'other clothing (Shirt)' for a type of ozon_mapping.EXTRA_TYPES, else None. Never raises."""
    try:
        import ozon_mapping
        for label, (_cat, tid) in ozon_mapping.EXTRA_TYPES.items():
            if tid == type_id:
                return f"other clothing ({label})"
    except Exception:
        pass
    return None


def _trimmed_entry(entries, is_underwear, source_text):
    """Last resort after both tries (same as content_text.build_annotation): an answer whose description is
    only too long, with the description cut back to its whole leading sentences (300-480 characters, nothing
    added; content_text.trim_to_sentences); the whole entry must then pass _validate_translation. The latest
    answer first; None when none qualifies. Never raises."""
    try:
        import content_text
        for entry in reversed(entries):
            trimmed = content_text.trim_to_sentences(entry.get("description"), source_text=source_text)
            if not trimmed:
                continue
            candidate = dict(entry, description=trimmed)
            try:
                _validate_translation(candidate, is_underwear, source_text=source_text)
            except ValueError:
                continue
            return candidate
    except Exception:
        return None
    return None


MS_COLOUR_RULE = "Do not name the colour: one M&S description is used for every colour of the article."
HM_COLOUR_RULE = ('Name the item\'s colour ("Renk") in Russian: one H&M article (10 digits) is one colour, so its '
                  'description is used for that colour only.')


MEN_RULE = ("This is a MEN'S product (H&M men's department): call it men's in Russian (мужской / мужская / "
            "мужские), never женский / женская, and use men's hashtags (e.g. #мужскаяфутболка), never #женское...")


def system_prompt_for(brand, men=False):
    """SYSTEM_PROMPT is written for M&S; for H&M (2026-11-25) the brand/storefront words are
    swapped, every other rule stays the same.
    Colour (task #398 review): an M&S translation is stored per article code and reused for every colour page
    of that article, so the M&S prompt forbids naming the colour (MS_COLOUR_RULE); an H&M translation is
    stored per 10-digit article, which is one colour, so the H&M prompt asks for it (HM_COLOUR_RULE)."""
    if brand == "H&M":
        return (SYSTEM_PROMPT
                .replace("Marks & Spencer \\\nwomen's underwear and loungewear", "H&M women's clothing")
                .replace("Marks & Spencer women's underwear and loungewear", "H&M women's clothing")
                .replace("a Turkish M&S storefront", "the Turkish H&M storefront")
                .replace('no "MarksSpencer", no "marks", no "spencer" in any form', 'no "H&M", no "HM", no "эйчэндэм" in any form')
                .replace(MS_COLOUR_RULE, HM_COLOUR_RULE)
                .replace("H&M women's clothing", "H&M men's clothing" if men else "H&M women's clothing")
                + ("\n\n" + MEN_RULE if men else ""))
    return SYSTEM_PROMPT


def generate_translation(article_code, name, specs_json, client=None, brand="M&S", men=False):
    """Calls the Anthropic API to generate one translation entry for a product.
    Returns (entry_dict, None) on success, or (None, error_reason) on failure —
    caller should skip (never guess) on failure, same policy as the rest of the pipeline.
    Task #398: specs_json (the source page's facts: M&S crawler.extract_product's specs_json with the page
    texts, H&M hm_catalog.specs_for_translation) is passed through to the validation, so the description is
    300-480 characters and has only the specs' percentages (content_text.validate); one retry with the error
    (and how far the length is off) fed back, then a too-long description cut back to whole sentences."""
    client = client or anthropic.Anthropic()

    category_id, type_id = resolve_category_and_type(name, False)
    if category_id is None:
        return None, (
            f"Could not determine Ozon category from product name {name!r} "
            "(no 'kulot'/'atlet' keyword match) — cannot translate without knowing the category."
        )
    # "underwear" = the first Underwear-category types (panties, sets, socks). The types added 2026-12-15 in that
    # Ozon category (bra, swimwear, bodysuit, tights) are written as other clothing, with their kind named.
    is_underwear = category_id == 200001517 and type_id in (93238, 970617577, 93157)
    kind = _extra_kind(type_id)

    user_prompt = (
        f"{FEW_SHOT_EXAMPLES}\n\n"
        f"Now generate the entry for this product:\n"
        f"Source name (Turkish): {name}\n"
        f"Scraped specs (JSON, may include Turkish field names): {specs_json}\n"
        f"Category: {'underwear' if is_underwear else kind or 'tank top / other clothing'}\n\n"
        "Respond with only the JSON object."
    )

    # One retry with the validation error fed back (2026-11-25: "V-образный" -- a Latin V --
    # failed the Cyrillic-only check; the model fixes it when told why). Task #398: the description is
    # checked against the specs the model was given (300-480 characters, only their percentages).
    source_text = _source_text(specs_json)
    messages = [{"role": "user", "content": user_prompt}]
    entries = []
    max_tokens = 1500
    cut_off_retry_left = 1
    for attempt in range(2):
        while True:
            try:
                response = client.messages.create(
                    model=MODEL,
                    max_tokens=max_tokens,
                    system=system_prompt_for(brand, men),
                    output_config={"format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}, "effort": EFFORT},
                    messages=messages,
                )
                ai_usage.record(response, "new_products")
            except anthropic.APIError as e:
                return None, f"Anthropic API call failed: {e}"

            if response.stop_reason == "refusal":
                return None, "Model refused to generate this translation (safety classifier) — skipping, needs manual review."

            text_block = next((b for b in response.content if b.type == "text"), None)
            try:
                if text_block is None:
                    raise ValueError("No text content in model response.")
                entry = json.loads(text_block.text)
                break
            except ValueError as e:   # json.JSONDecodeError is a ValueError
                # 2026-12-16: 14 products of the 03:00 run were lost to an answer cut off mid-text
                # ("Unterminated string ...") or empty; the same request is sent once more, with room for a
                # longer answer
                if cut_off_retry_left > 0:
                    cut_off_retry_left -= 1
                    max_tokens = RETRY_MAX_TOKENS
                    continue
                if text_block is None:
                    return None, str(e)
                return None, f"Model output was not valid JSON: {e}"

        entries.append(entry)
        try:
            _validate_translation(entry, is_underwear, source_text=source_text)
            break
        except ValueError as e:
            if attempt == 1:
                trimmed = _trimmed_entry(entries, is_underwear, source_text)
                if trimmed is not None:
                    entry = trimmed
                    break
                return None, f"Generated translation failed policy validation: {e}"
            messages = messages + [
                {"role": "assistant", "content": text_block.text},
                {"role": "user", "content": f"That entry was rejected: {e}. {_length_hint(entry)}Fix only that "
                                            "problem and respond with the corrected JSON object."}]

    if not is_underwear:
        entry.pop("planting_type_id", None)

    return entry, None


def append_translation_to_file(article_code, entry, path="ozon_translations.py"):
    """Appends one new entry to the PRODUCT_TRANSLATIONS dict in ozon_translations.py,
    right before the dict's closing brace, formatted to match the existing style."""
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()

    marker = "\n}\n\nBRAND_PREFIX"
    if marker not in content:
        raise RuntimeError(
            f"Could not find the expected insertion point in {path} — "
            "file structure may have changed; refusing to guess where to insert."
        )

    lines = [f'    "{article_code}": {{']
    lines.append(f'        "name": {json.dumps(entry["name"], ensure_ascii=False)},')
    lines.append(f'        "description": {json.dumps(entry["description"], ensure_ascii=False)},')
    material_id_repr = entry["material_id"] if entry["material_id"] is not None else "None"
    lines.append(f'        "material_id": {material_id_repr},')
    lines.append(f'        "material_text": {json.dumps(entry["material_text"], ensure_ascii=False)},')
    lines.append(f'        "material_composition": {json.dumps(entry["material_composition"], ensure_ascii=False)},')
    if entry.get("planting_type_id") is not None:
        lines.append(f'        "planting_type_id": {entry["planting_type_id"]},')
    lines.append(f'        "care_text": {json.dumps(entry["care_text"], ensure_ascii=False)},')
    lines.append(f'        "hashtags": {json.dumps(entry["hashtags"], ensure_ascii=False)},')
    lines.append("    },")
    new_entry_text = "\n".join(lines) + "\n"

    updated = content.replace(marker, "\n" + new_entry_text + "}\n\nBRAND_PREFIX", 1)
    with open(path, "w", encoding="utf-8") as f:
        f.write(updated)


def main():
    """Standalone entry point: finds untranslated products via find_untranslated logic,
    generates + appends a translation for each, auto-translated ones only."""
    import pandas as pd

    from ozon_translations import PRODUCT_TRANSLATIONS

    try:
        df = pd.read_csv("products.csv", encoding="utf-8-sig")
    except FileNotFoundError:
        return print("products.csv not found. Run crawler.py first.")

    unique = df.drop_duplicates("ms_article_code")
    untranslated = unique[~unique["ms_article_code"].isin(PRODUCT_TRANSLATIONS.keys())]
    untranslated = untranslated[untranslated["ms_article_code"].notna()]

    if untranslated.empty:
        print("All crawled products already have a translation on file.")
        return

    print(f"{len(untranslated)} product(s) need translation. Calling Anthropic API...\n")

    client = anthropic.Anthropic()
    translated, skipped = [], []
    for _, row in untranslated.iterrows():
        article_code = row["ms_article_code"]
        entry, error = generate_translation(article_code, row["name"], row["specs_json"], client=client)
        if error:
            print(f"SKIP {article_code} ({row['name']}): {error}")
            skipped.append((article_code, row["name"], error))
            continue
        append_translation_to_file(article_code, entry)
        print(f"OK   {article_code}: {entry['name']}")
        translated.append(article_code)

    print(f"\n{len(translated)} translated and appended to ozon_translations.py, {len(skipped)} skipped.")
    if skipped:
        print("Skipped (need manual attention):")
        for code, name, error in skipped:
            print(f"  {code} ({name}): {error}")


if __name__ == "__main__":
    main()
