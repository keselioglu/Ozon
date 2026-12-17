"""auto_translate (task #398): new products' descriptions are 300-480 characters, written only from the source
page's facts in specs_json, and pass content_text.validate with those specs as the source. Every other field of
the entry, and append_translation_to_file's output, stay as they were. A fake Anthropic client answers; no
network."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import auto_translate as at
import content_facts as cf
import content_text as ct
import crawler

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NAME = "Lastik Örgülü Elbise"          # a dress: clothing, not underwear

SPECS = json.dumps({
    "Renk": "Siyah", "Materyal": "Cotton", "Cinsiyet": "kadin",
    cf.MS_DESC_KEY: "Bu elbise yumuşak, fitilli pamuklu jarseden yapılmıştır. Vücuda oturan kesim, midi boy.",
    cf.MS_DETAILS_KEY: ["Dar kesim", "Bisiklet yaka", "Uzun kollu", "Midi boy"],
    cf.MS_COMPOSITION_KEY: "%95 pamuk, %5 elastan",
    cf.MS_CARE_KEY: ["30°C'de yıkayınız", "Düşük sıcaklıkta ütüleyiniz"],
}, ensure_ascii=False)

SHORT = ("Женское платье из мягкого трикотажа в рубчик. Облегающий силуэт и эластичная ткань дарят "
         "комфорт весь день, на работе, в поездке, дома и в гостях.")
# M&S: no colour named (one M&S description serves every colour of the article; review of task #398)
GOOD = ("Женское платье из мягкого трикотажа в рубчик. Состав: хлопок 95%, эластан 5%. "
        "Облегающий крой, длина миди, длинные рукава и круглый вырез подчёркивают силуэт. Эластичная ткань "
        "приятна к телу и сохраняет форму, платье легко сочетать с кедами или ботинками на каждый день. "
        "Машинная стирка при 30 градусах, гладить при низкой температуре.")
LONG = GOOD + (" Платье подойдёт для офиса, прогулок и встреч с друзьями, а мягкий трикотаж почти не мнётся в течение "
               "всего дня. Носите его с тонким поясом или без него.")
BAD_PCT = GOOD.replace("хлопок 95%, эластан 5%", "хлопок 92%, эластан 8%")


def _entry(description, **kw):
    e = {"name": "Платье из трикотажа в рубчик", "description": description, "material_id": 62174,
         "material_text": "Хлопок", "material_composition": "Состав: хлопок, эластан", "planting_type_id": None,
         "care_text": "Машинная стирка при 30°C. Не отбеливать. Сушить при низкой температуре.",
         "hashtags": "#платье #женскоеплатье #трикотаж #платьемиди #хлопок"}
    e.update(kw)
    return e


class FakeClient:
    """messages.create() answers from a list (a dict is sent as its JSON); records every call."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        answer = self.answers.pop(0)
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)])


def _expected(entry):
    """What generate_translation returns for a non-underwear product: the model's entry, planting_type_id
    dropped (as before task #398)."""
    return {k: v for k, v in entry.items() if k != "planting_type_id"}


def test_sample_texts_are_what_the_tests_say():
    assert 140 <= len(SHORT) <= 160 and SHORT.count(". ") == 1 and SHORT.endswith(".")
    assert 300 <= len(GOOD) <= 480 and len(LONG) > 480 and 300 <= len(BAD_PCT) <= 480
    assert ct.validate(GOOD, source_text=SPECS) == GOOD


# --- the rule: 300-480 characters, from the specs -------------------------------------------------------------

def test_short_two_sentence_description_rejected_then_the_retry_passes():
    client = FakeClient([_entry(SHORT), _entry(GOOD)])
    entry, err = at.generate_translation("T12345678", NAME, SPECS, client=client)
    assert err is None
    assert entry["description"] == GOOD
    assert len(client.calls) == 2
    retry = client.calls[1]["messages"]
    assert retry[1] == {"role": "assistant", "content": json.dumps(_entry(SHORT), ensure_ascii=False)}
    feedback = retry[2]["content"]
    assert f"length {len(SHORT)} characters, must be 300-480" in feedback
    assert "lengthen it by at least" in feedback and "facts from the specs only" in feedback


def test_short_description_twice_is_skipped_never_guessed():
    client = FakeClient([_entry(SHORT), _entry(SHORT)])
    entry, err = at.generate_translation("T12345678", NAME, SPECS, client=client)
    assert entry is None
    assert err.startswith("Generated translation failed policy validation: description length")


def test_percentage_not_in_the_specs_is_rejected():
    with pytest.raises(ValueError, match=r"percentage\(s\) 8, 92%"):
        at._validate_translation(_entry(BAD_PCT), False, source_text=SPECS)
    at._validate_translation(_entry(GOOD), False, source_text=SPECS)           # the specs' own 95% / 5%
    client = FakeClient([_entry(BAD_PCT), _entry(BAD_PCT)])
    entry, err = at.generate_translation("T12345678", NAME, SPECS, client=client)
    assert entry is None and "percentage(s) 8, 92% not in the material" in err
    # the model fixes it when told why
    client = FakeClient([_entry(BAD_PCT), _entry(GOOD)])
    entry, err = at.generate_translation("T12345678", NAME, SPECS, client=client)
    assert err is None and entry["description"] == GOOD
    assert "percentage" in client.calls[1]["messages"][2]["content"]


def test_no_percentage_at_all_without_one_in_the_specs():
    specs = json.dumps({"Renk": "Siyah", cf.MS_DESC_KEY: "Pamuklu jarse elbise."}, ensure_ascii=False)
    with pytest.raises(ValueError, match="percentage"):
        at._validate_translation(_entry(GOOD), False, source_text=specs)
    plain = GOOD.replace("Состав: хлопок 95%, эластан 5%. ", "Мягкий хлопковый трикотаж. ")
    at._validate_translation(_entry(plain), False, source_text=specs)
    for nothing in (None, float("nan")):     # no specs (None / a pandas NaN): no percentage may be stated
        with pytest.raises(ValueError, match="percentage"):
            at._validate_translation(_entry(GOOD), False, source_text=at._source_text(nothing))


@pytest.mark.parametrize("bad, why", [
    (GOOD.replace("длина миди", "длина 95 см"), "measurement"),
    (GOOD.replace("Женское платье", "Рост модели 176, женское платье"), "height or size"),
    (GOOD.replace("при 30 градусах", "при 30°C"), "Latin"),
    ("Я" * 481, "length"),
])
def test_content_text_rules_apply_without_specs_too(bad, why):
    with pytest.raises(ValueError, match=why):
        at._validate_translation(_entry(bad), False)


def test_the_old_checks_still_apply():
    with pytest.raises(ValueError, match="exactly 5 hashtags"):
        at._validate_translation(_entry(GOOD, hashtags="#платье"), False, source_text=SPECS)
    with pytest.raises(ValueError, match="material_id"):
        at._validate_translation(_entry(GOOD, material_id=12345), False, source_text=SPECS)
    with pytest.raises(ValueError, match="planting_type_id"):
        at._validate_translation(_entry(GOOD, planting_type_id=at.PLANTING_TYPE_HIGH), False, source_text=SPECS)
    with pytest.raises(ValueError, match="content policy"):
        at._validate_translation(_entry(GOOD + " Посетите"), False, source_text=SPECS)


def test_too_long_twice_is_cut_back_to_whole_sentences():
    client = FakeClient([_entry(LONG), _entry(LONG)])
    entry, err = at.generate_translation("T12345678", NAME, SPECS, client=client)
    assert err is None
    assert LONG.startswith(entry["description"]) and entry["description"].endswith(".")
    assert 300 <= len(entry["description"]) <= 480
    assert ct.validate(entry["description"], source_text=SPECS)
    assert _expected(entry) == _expected(_entry(entry["description"]))       # nothing else touched
    assert "shorten it by at least" in client.calls[1]["messages"][2]["content"]


def test_too_long_with_another_problem_is_not_rescued():
    long_bad = LONG.replace("хлопок 95%, эластан 5%", "хлопок 92%, эластан 8%")
    client = FakeClient([_entry(long_bad), _entry(long_bad)])
    entry, err = at.generate_translation("T12345678", NAME, SPECS, client=client)
    assert entry is None and err.startswith("Generated translation failed policy validation")


# --- everything else stays as it was --------------------------------------------------------------------------

def test_other_fields_come_back_exactly_as_the_model_gave_them():
    model = _entry(GOOD, name="Платье-миди из трикотажа ™", material_id=None, material_text="Хлопок и эластан",
                   material_composition="Состав: хлопок 95%, эластан 5%",
                   care_text="Ручная стирка при низкой температуре. Не отбеливать.")
    client = FakeClient([model])
    entry, err = at.generate_translation("T12345678", NAME, SPECS, client=client)
    assert err is None
    assert entry == _expected(model)
    assert list(entry) == list(_expected(model))


def test_the_specs_reach_the_model_unchanged_and_max_tokens_is_1500():
    client = FakeClient([_entry(GOOD)])
    at.generate_translation("T12345678", NAME, SPECS, client=client, brand="H&M")
    call = client.calls[0]
    assert call["max_tokens"] == 1500
    assert f"Scraped specs (JSON, may include Turkish field names): {SPECS}\n" in call["messages"][0]["content"]
    assert call["system"] == at.system_prompt_for("H&M")
    # owner 2026-12-16: Claude Haiku 5.5 at effort low
    assert call["output_config"] == {"format": {"type": "json_schema", "schema": at.OUTPUT_SCHEMA}, "effort": "low"}


def test_system_prompt_states_the_description_rules():
    p = at.SYSTEM_PROMPT
    assert "two short sentences" not in p and "length of the examples" not in p
    assert "Match the tone and sentence structure of the examples" in p
    assert "300-480 characters" in p and "shorter than required" in p
    for fact in ("Ürün Açıklaması", "Ürün Detayı", "Kumaş İçeriği", "Bakım Talimatları", "Özellikler",
                 "colour", "Fibre percentages only exactly as given", "temperatures in words",
                 "measurements", "sizes or the model's height"):
        assert fact in p, fact
    # the H&M prompt still swaps the brand words and keeps every rule
    hm = at.system_prompt_for("H&M")
    assert "H&M women's clothing" in hm and "Marks & Spencer" not in hm and "MarksSpencer" not in hm
    assert "300-480 characters" in hm and "shorter than required" in hm


def test_only_the_hm_prompt_asks_for_the_colour():
    """An M&S translation is stored per article code and reused for every colour page of the article (two new
    colours of one T-code can be built in the same run), so the M&S prompt forbids naming the colour; an H&M
    10-digit article is one colour, so the H&M prompt asks for it."""
    ms, hm = at.system_prompt_for("M&S"), at.system_prompt_for("H&M")
    assert ms == at.SYSTEM_PROMPT
    assert "Do not name the colour: one M&S description is used for every colour of the article." in ms
    assert "Name the item's colour" not in ms and '("Renk")' not in ms
    assert 'Name the item\'s colour ("Renk") in Russian' in hm
    assert "Do not name the colour" not in hm and "one M&S description" not in hm
    # the rest of the H&M prompt is the M&S prompt with only the brand words and the colour rule swapped
    for rule in ("300-480 characters", "Fibre percentages only exactly as given", "temperatures in words",
                 "sizes or the model's height", "shorter than required"):
        assert rule in hm and rule in ms, rule
    # the colour rule is used in the H&M generation call, the M&S one in the M&S call
    for brand, want, not_want in (("H&M", at.HM_COLOUR_RULE, at.MS_COLOUR_RULE),
                                  ("M&S", at.MS_COLOUR_RULE, at.HM_COLOUR_RULE)):
        client = FakeClient([_entry(GOOD)])
        at.generate_translation("T12345678", NAME, SPECS, client=client, brand=brand)
        assert want in client.calls[0]["system"] and not_want not in client.calls[0]["system"]


def test_append_translation_to_file_output_is_unchanged(tmp_path):
    path = tmp_path / "ozon_translations.py"
    path.write_text('PRODUCT_TRANSLATIONS = {\n    "OLD": {},\n}\n\nBRAND_PREFIX = "x"\n', encoding="utf-8")
    entry = _expected(_entry(GOOD))
    at.append_translation_to_file("T12345678", entry, path=str(path))
    assert path.read_text(encoding="utf-8") == (
        'PRODUCT_TRANSLATIONS = {\n    "OLD": {},\n'
        '    "T12345678": {\n'
        '        "name": "Платье из трикотажа в рубчик",\n'
        f'        "description": {json.dumps(GOOD, ensure_ascii=False)},\n'
        '        "material_id": 62174,\n'
        '        "material_text": "Хлопок",\n'
        '        "material_composition": "Состав: хлопок, эластан",\n'
        '        "care_text": "Машинная стирка при 30°C. Не отбеливать. Сушить при низкой температуре.",\n'
        '        "hashtags": "#платье #женскоеплатье #трикотаж #платьемиди #хлопок",\n'
        '    },\n'
        '}\n\nBRAND_PREFIX = "x"\n')


# --- a real M&S page's specs_json (crawler.extract_product, task #396) ----------------------------------------

class _Resp:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


def test_real_ms_page_specs_are_the_source(monkeypatch):
    html = (FIXTURES / "ms_page_T38007089.html").read_text(encoding="utf-8")
    monkeypatch.setattr(crawler, "scraper", SimpleNamespace(get=lambda url, timeout=20: _Resp(html)))
    rows = crawler.extract_product("https://www.marksandspencer.com.tr/x-10000001435196/")
    specs = rows[0]["specs_json"]
    assert cf.percentages(specs) == [100]                       # '%100 merino kuzu yünü'
    jumper = ("Женский джемпер из мериносовой шерсти 100%, мягкий и тёплый. Классический крой, круглый вырез и "
              "длинные рукава, по краям рубчик. Тонкая шерсть приятна к телу и хорошо держит форму, джемпер легко "
              "сочетать с брюками, юбками и джинсами. Стирка при 40 градусах, сушка в машине при средней "
              "температуре, глажка при низкой температуре, возможна профессиональная чистка.")
    assert 300 <= len(jumper) <= 480
    entry = _entry(jumper, name="Джемпер из мериносовой шерсти", material_id=62196, material_text="Шерсть",
                   material_composition="Состав: мериносовая шерсть",
                   hashtags="#джемпер #женскийсвитер #шерсть #мериносоваяшерсть #трикотаж")
    client = FakeClient([entry])
    got, err = at.generate_translation("T38007089", "Saf Merino Yünü Bisiklet Yaka Kazak", specs, client=client)
    assert err is None and got["description"] == jumper
    with pytest.raises(ValueError, match="percentage"):
        at._validate_translation(_entry(jumper.replace("100%", "80%")), False, source_text=specs)
