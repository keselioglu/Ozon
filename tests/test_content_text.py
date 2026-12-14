"""content_text.validate -- the rules for Ozon descriptions (300-480 characters)."""
import pytest

import content_text as ct

OK = "Мягкая юбка из вискозы, длина макси. " * 10  # 370 characters


def test_valid_text_passes_and_is_trimmed():
    assert ct.validate("  " + OK + "  ") == OK.strip()


@pytest.mark.parametrize("bad, why", [
    ("Коротко.", "length"),
    (OK + " V-образный вырез", "Latin"),
    (OK + " хорошо드 струится", "not Cyrillic"),
    (OK + " смотрите на ozon", "Latin"),
    (OK + " на маркетплейсе", "forbidden"),
    ("Я" * 600, "length"),
    ("Я" * 481, "length"),
])
def test_invalid_texts_rejected(bad, why):
    with pytest.raises(ValueError, match=why):
        ct.validate(bad)


# --- task #396: percentages only as given, no measurements / heights / sizes ------------------------------

import json  # noqa: E402
from types import SimpleNamespace  # noqa: E402

JACKET_COMP = "%64 polyester, %30 viskon ve %6 elastan (aksesuarlar hariç) Astarlama - %100 polyester"
JUMPER_CARE = ["40°C'de yıkayınız", "Orta sıcaklıkta kurutma makinesinde kurutunuz",
               "Düşük sıcaklıkta ütüleyiniz", "Profesyonel kuru temizleme yapılabilir."]
PAD = " Мягкая ткань приятна к телу и подходит для офиса и прогулок." * 6


def _text(core):
    return (core + PAD)[:470]


def test_validate_without_source_keeps_working():
    assert ct.validate(_text("Жакет: полиэстер 64%, вискоза 30%.")).startswith("Жакет")


@pytest.mark.parametrize("bad", [
    "Длина изделия 65 см.", "Ширина 5мм по краю.", "Длина 70,5 сантиметров.", "Шлевки 10 миллиметров.",
    "Рост модели 176.", "Модель ростом 175.", "Размер 42 на фото.", "На модели размер 10.",
])
def test_measurements_heights_and_sizes_always_rejected(bad):
    with pytest.raises(ValueError, match="measurement|height or size"):
        ct.validate(_text(bad))


def test_words_that_only_look_like_measurements_pass():
    ct.validate(_text("Два сменных образа, 5 смелых сочетаний, простой крой."))


def test_percentages_must_be_among_the_source():
    source = json.dumps({"source composition": JACKET_COMP}, ensure_ascii=False)
    ok = _text("Жакет: полиэстер 64%, вискоза 30%, эластан 6%, подкладка 100% полиэстер.")
    assert ct.validate(ok, source_text=source)
    with pytest.raises(ValueError, match="percentage"):
        ct.validate(_text("Жакет: полиэстер 65%, вискоза 30%."), source_text=source)
    with pytest.raises(ValueError, match="percentage"):
        ct.validate(_text("Хлопок 95%."), source_text="{}")
    assert ct.validate(_text("Мягкий хлопок."), source_text="{}")      # no percentage at all: fine


class _FakeClient:
    """messages.create() answers from a list; records every call."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        text = self.answers.pop(0)
        if not isinstance(text, str):
            text = json.dumps(text, ensure_ascii=False)
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)])


GOOD_COMP = "Состав: полиэстер 64%, вискоза 30%, эластан 6%; подкладка: полиэстер 100%"
GOOD_CARE = ("Стирка при 40°C. Сушить в машине при средней температуре. Гладить при низкой температуре. "
             "Допускается профессиональная сухая чистка.")


def test_build_label_good_answer_one_call():
    client = _FakeClient([{"composition": GOOD_COMP, "care": GOOD_CARE}])
    label, notes = ct.build_label(JACKET_COMP, JUMPER_CARE, client=client)
    assert label == {"composition": GOOD_COMP, "care": GOOD_CARE} and notes == []
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["model"] == ct.MODEL
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert JACKET_COMP in call["messages"][0]["content"]


def test_build_label_wrong_percentages_retried_then_none():
    bad = {"composition": "Состав: полиэстер 60%, вискоза 30%, эластан 10%", "care": GOOD_CARE}
    client = _FakeClient([bad, bad])
    label, notes = ct.build_label(JACKET_COMP, JUMPER_CARE, client=client)
    assert label == {"composition": None, "care": GOOD_CARE}      # the valid part is kept
    assert len(client.calls) == 2 and "percentages" in client.calls[1]["messages"][-1]["content"]
    assert notes and "failed validation" in notes[0]
    # the retry fixes it
    client = _FakeClient([bad, {"composition": GOOD_COMP, "care": None}])
    label, _ = ct.build_label(JACKET_COMP, JUMPER_CARE, client=client)
    assert label == {"composition": GOOD_COMP, "care": GOOD_CARE}


@pytest.mark.parametrize("care, why", [
    ("Стирка при 30°C. Гладить при низкой температуре.", "number"),                # 30 is not on the label
    ("Стирка при 40°C. Сушить. Гладить. Не отбеливать. Не замачивать. Без отжима.", "sentences"),  # 6 > 4 + 1
    ("Wash at 40°C.", "Latin"),
    ("Коротко.", "characters"),
])
def test_build_label_care_rules(care, why):
    client = _FakeClient([{"composition": None, "care": care}, {"composition": None, "care": care}])
    label, notes = ct.build_label(None, JUMPER_CARE, client=client)
    assert label == {"composition": None, "care": None}
    assert why in " ".join(notes)


def test_build_label_composition_rules():
    for comp, why in (("полиэстер 64%, вискоза 30%, эластан 6%, полиэстер 100%", "Состав"),
                      ("Состав: polyester 64%, вискоза 30%, эластан 6%; подкладка 100%", "Latin"),
                      ("Состав: " + "полиэстер 64%, вискоза 30%, эластан 6%, подкладка 100% " * 6, "characters")):
        client = _FakeClient([{"composition": comp, "care": None}] * 2)
        label, notes = ct.build_label(JACKET_COMP, None, client=client)
        assert label["composition"] is None and why in " ".join(notes), comp


def test_build_label_asks_nothing_without_a_label():
    client = _FakeClient([])
    assert ct.build_label(None, None, client=client) == ({"composition": None, "care": None}, [])
    # a composition without any percentage is not a label to translate
    assert ct.build_label("pamuklu kumaş", [], client=client) == ({"composition": None, "care": None}, [])
    assert client.calls == []


def test_build_label_unparseable_answer():
    client = _FakeClient(["not json", "still not json"])
    label, notes = ct.build_label(JACKET_COMP, JUMPER_CARE, client=client)
    assert label == {"composition": None, "care": None} and "JSON" in notes[0]


def test_composition_differs():
    assert ct.composition_differs("", GOOD_COMP) and ct.composition_differs(None, GOOD_COMP)
    assert ct.composition_differs("Состав: синтетика", GOOD_COMP)
    assert ct.composition_differs("Состав: мериносовая шерсть", "Состав: мериносовая шерсть 100%")
    assert ct.composition_differs("Состав: хлопок 100%", "Состав: шерсть 100%")      # other fibre
    assert not ct.composition_differs(GOOD_COMP, GOOD_COMP)
    assert not ct.composition_differs("состав: Полиэстер 64 %, вискоза 30%, эластан 6%; подкладка: полиэстер 100%.",
                                      GOOD_COMP)
    assert not ct.composition_differs("Состав: шёлк 100%", "Состав: шелк 100%")
    assert not ct.composition_differs("Состав: хлопок 100%", None)


def test_care_differs():
    assert ct.care_differs("", GOOD_CARE) and ct.care_differs(None, GOOD_CARE)
    assert ct.care_differs("Машинная стирка при 30°C. Не отбеливать.", GOOD_CARE)
    assert not ct.care_differs(GOOD_CARE, GOOD_CARE)
    assert not ct.care_differs("стирка  при 40°с. сушить в машине при средней температуре. гладить при низкой "
                               "температуре. допускается профессиональная сухая чистка", GOOD_CARE)
    assert not ct.care_differs("Стирка при 40°C", None)


def test_build_annotation_structured_facts(monkeypatch):
    facts = {"colour": "DARK AUBERGINE", "description": "Bu kazak tamamen merinos yününden yapılmıştır.",
             "details": ["Normal kesim", "Bisiklet yaka"], "composition": "%100 merino kuzu yünü",
             "care": JUMPER_CARE, "other": {"Kol Boyu": "Uzun Kollu"}}
    translation = {"description": "Женский джемпер.", "material_composition": "Состав: шерсть 70%",
                   "care_text": "Машинная стирка при 30°C."}
    good = _text("Джемпер баклажанового цвета из мериносовой шерсти 100%, стирка при 40 градусах.")
    client = _FakeClient([good])
    text, err = ct.build_annotation("Джемпер", translation, facts, client=client, colour="DARK AUBERGINE / фиолетовый")
    assert err is None and text == good.strip()
    sent = client.calls[0]["messages"][0]["content"]
    assert "%100 merino kuzu yünü" in sent and "Normal kesim" in sent and "фиолетовый" in sent
    # the source gives composition and care: our house default (70%, 30°C) is not sent
    assert "70%" not in sent and "30°C" not in sent
    # a percentage the model invents is rejected (twice -> None)
    client = _FakeClient([_text("Шерсть 70%."), _text("Шерсть 80%.")])
    text, err = ct.build_annotation("Джемпер", translation, facts, client=client)
    assert text is None and "percentage" in err
    # no translation is fine when the page has facts
    client = _FakeClient([good])
    assert ct.build_annotation("Джемпер", None, facts, client=client)[0] == good.strip()
    # neither: no model call
    client = _FakeClient([])
    assert ct.build_annotation("Джемпер", None, {"details": [], "composition": "", "care": [], "other": {}},
                               client=client) == (None, "no translation and no source facts")


def test_system_prompt_rules():
    assert "only those given" in ct.SYSTEM and "Never invent fibre percentages" not in ct.SYSTEM
    assert "градусах" in ct.SYSTEM and "colour in Russian" in ct.SYSTEM and "height" in ct.SYSTEM
    assert "Cyrillic letters only" in ct.SYSTEM and "No brand names" in ct.SYSTEM
    assert "Состав: полиэстер 64%, вискоза 30%, эластан 6%; подкладка: полиэстер 100%" in ct.LABEL_SYSTEM


def _sentences(n, words="Мягкая ткань приятна к телу и хорошо держит форму в течение всего дня"):
    return " ".join(f"{words} номер {chr(0x430 + i)}." for i in range(n))


def test_trim_to_sentences_only_cuts_whole_trailing_sentences():
    long_text = _sentences(9)                       # ~650 characters
    assert len(long_text) > ct.MAX_CHARS
    trimmed = ct.trim_to_sentences(long_text)
    assert ct.MIN_CHARS <= len(trimmed) <= ct.MAX_CHARS
    assert long_text.startswith(trimmed) and trimmed.endswith(".")
    assert ct.trim_to_sentences(_sentences(5)) is None                 # not too long: nothing to do
    assert ct.trim_to_sentences("Я" * 600) is None                     # one sentence: can't cut
    assert ct.trim_to_sentences(None) is None
    # the cut text must still pass every check (a percentage the source doesn't give stays rejected)
    bad = "Хлопок 95%. " + _sentences(9)
    assert ct.trim_to_sentences(bad, source_text="{}") is None
    assert ct.trim_to_sentences(bad, source_text="%95 pamuk").startswith("Хлопок 95%.")


def test_build_annotation_length_retry_hint_and_trim_fallback():
    facts = {"description": "Bir elbise.", "details": ["Normal kesim"], "composition": "", "care": [], "other": {}}
    too_long = _sentences(9)
    client = _FakeClient([too_long, too_long])
    text, err = ct.build_annotation("Платье", None, facts, client=client)
    assert err is None and too_long.startswith(text) and len(text) <= ct.MAX_CHARS
    hint = client.calls[1]["messages"][-1]["content"]
    assert hint.startswith("Rejected: length") and f"by at least {len(too_long) - 420} characters" in hint
    # a text that is only too short is not "fixed" by the fallback
    client = _FakeClient(["Коротко.", "Тоже коротко."])
    text, err = ct.build_annotation("Платье", None, facts, client=client)
    assert text is None and "length" in err and "Lengthen it" in client.calls[1]["messages"][-1]["content"]
