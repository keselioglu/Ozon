"""SEO dry-run pipeline (seo_pipeline/, owner 2026-12-19): synthetic tests, no kit data, no network, no Ozon.

The rulebook, query rows, schema and offers here are small hand-made stand-ins (no real query data). The tests on
the real kit files are in test_seo_pipeline_kit.py (skipped when seo_kit/ is absent).
"""
import copy
import json

import pytest

from seo_pipeline import (copygen, costs, decide, facts as F, fields as FL, pipeline as P, retrieval as R, shade,
                          state as S, validate, ru_text)
from seo_pipeline.data import QueryCatalog, Rules, SchemaSnapshot

RULES_DOC = {
    "version": "2.0",
    "fields": {k: {"label": v} for k, v in [("4180", "Название"), ("4191", "Аннотация"), ("4496", "Материал"),
                                            ("4309", "Материал подкладки"), ("4596", "Тип рукава"),
                                            ("10097", "Название цвета"), ("23171", "#Хештеги")]},
    "types": {"T050": {"type_ru": "Трусы", "preferred_noun_ru": "трусы", "options": []},
              "T055": {"type_ru": "Носки", "preferred_noun_ru": "носки", "options": []},
              "T071": {"type_ru": "Блузка", "preferred_noun_ru": "блузка", "options": []},
              "T097": {"type_ru": "Комплект", "preferred_noun_ru": "комплект", "options": []}},
    "translations": [{"field_id": "10097", "english": "navy", "preferred_ru": "тёмно-синий", "restriction": ""}],
    "retrieval": {}, "house_validation": {}, "change_control": {}, "query_catalog": [],
}
QUERIES = [("блузка женская", 50000, 3.1), ("блузка белая женская", 9000, 2.0), ("блузка мужская", 800, 1.0),
           ("блузка хлопковая женская", 700, 2.2), ("блузка для беременных", 600, 4.0),
           ("носки женские короткие", 5208, 10.25), ("носки женские 10 пар", 4000, 9.0),
           ("носки мужские", 30000, 8.0), ("костюм для беременных", 3000, 5.0),
           ("блузка женская с длинным рукавом", 1200, 2.5)]


def _active(*ids, dictionary=(), multi=()):
    return {i: {"name": i, "dictionary": i in dictionary, "multi": i in multi, "max_values": 3 if i in multi else 0}
            for i in ids}


SCHEMA_DOC = {
    "200000933:91000": {"type_id": 91000, "description_category_id": 200000933,
                        "active_fields": _active("4180", "4191", "4496", "4596", "4309", "10097",
                                                 dictionary=("4496", "4596", "4309"), multi=("4496", "4309")),
                        "dictionary_values": {"4496": [{"id": 61, "value": "Полиэстер"}, {"id": 62, "value": "Хлопок"}],
                                              "4596": [{"id": 71, "value": "Длинный"}, {"id": 72, "value": "Короткий"}]}},
    # same type without the colour-name field (draft path) and with the lining dictionary present
    "200000933:91001": {"type_id": 91001, "description_category_id": 200000933,
                        "active_fields": _active("4180", "4191", "4496", "4596", dictionary=("4496", "4596"),
                                                 multi=("4496",)),
                        "dictionary_values": {"4496": [{"id": 61, "value": "Полиэстер"}],
                                              "4596": [{"id": 71, "value": "Длинный"}]}},
}

GOOD_BASE = ("Женская блузка из струящейся тканой материи. Модель с длинными рукавами и аккуратными манжетами. "
             "Блузку удобно заправлять или носить навыпуск, она сохраняет опрятный вид в течение всего дня. "
             "Материал: полиэстер. Ткань приятна к телу и легко стирается. Простой лаконичный силуэт выглядит "
             "спокойно и сдержанно, его легко дополнить любимыми украшениями.")


@pytest.fixture
def rules():
    return Rules(copy.deepcopy(RULES_DOC), "synthetic-rules")


@pytest.fixture
def index():
    rows = [{"csv_row": i + 2, "query": q, "popularity": p, "order_conversion_pct": c, "type_hint": None}
            for i, (q, p, c) in enumerate(QUERIES)]
    return R.QueryIndex(QueryCatalog(rows, "verified", [], "synthetic-queries"))


@pytest.fixture
def schema():
    return SchemaSnapshot(copy.deepcopy(SCHEMA_DOC))


@pytest.fixture
def state(tmp_path):
    return S.State(folder=str(tmp_path / "seo_state"))


def blouse(article="1111111001", colour="Lacivert", composition=("Polyester 100%",), type_id="91000", live=None):
    return {
        "case_id": "S1", "offer_id": f"HM-{article}-L",
        "supplier_url": f"https://www2.hm.com/tr_tr/productpage.{article}.html",
        "supplier_snapshot": {
            "listing": {"title": "Uzun Kollu Bluz", "colour": colour, "category": "ladies_shirtsblouses_blouses",
                        "sizes": ["XS", "S", "M", "L", "XL"], "swatches": [colour]},
            "facts": {"description": "Dökümlü dokuma kumaştan, uzun kollu bluz.", "composition": list(composition),
                      "care": [], "colour": colour, "attributes": {}},
            "read_at": "2026-12-16T23:00:00", "article": article},
        "ozon_type_id": type_id, "ozon_type_ru": "Блузка",
        "live_fields": live if live is not None else {"4180": "H&M Блузка", "4191": None, "4496": None,
                                                      "4596": None, "10097": colour},
    }


def socks_pack_without_unit():
    return {
        "case_id": "S2", "offer_id": "HM-3333333001-ONESIZE",
        "supplier_url": "https://www2.hm.com/tr_tr/productpage.3333333001.html",
        "supplier_snapshot": {
            "listing": {"title": "5'li Paket Çorap", "colour": "Beyaz", "category": "ladies_socks",
                        "sizes": ["ONESIZE"], "swatches": ["Beyaz"]},
            "facts": {"description": "Yumuşak örme kumaştan çoraplar.",
                      "composition": ["Pamuk 80%, Poliamid 18%, Elastan 2%"], "care": [], "colour": "Beyaz",
                      "attributes": {}},
            "article": "3333333001"},
        "ozon_type_id": "91000", "ozon_type_ru": "Носки",
        "live_fields": {"4180": "H&M Носки", "10097": "Beyaz"},
    }


def answer(title="Блузка женская H&M с длинными рукавами", base=GOOD_BASE, paragraph="", placement="none",
           option_id="", evidence=("F1",)):
    return json.dumps({"title": title, "base_ru": base, "paragraph": paragraph, "placement": placement,
                       "option_id": option_id, "evidence": list(evidence)}, ensure_ascii=False)


def ctx_for(rules, index, schema, state, client, **kw):
    return P.Context(rules, index, schema, state, client, now="2026-12-20T10:00:00", **kw)


# ---- 4191 length boundaries ----------------------------------------------------------------------------------------

def _text_of(n):
    words = ["Мягкая", "ткань", "приятна", "к", "телу", "и", "хорошо", "держит", "форму", "в", "течение", "дня"]
    out, i = "", 0
    while len(out) < n - 30:
        out += (" " if out else "") + words[i % len(words)]
        i += 1
    out += "."
    return out + " " + "Ж" * (n - len(out) - 2) + "." if n - len(out) - 2 > 0 else out


@pytest.mark.parametrize("n,ok", [(299, False), (300, True), (480, True), (481, False)])
def test_4191_length_boundaries(rules, n, ok):
    text = _text_of(n)
    assert len(validate.normalize_4191(text)) == n
    f = F.Facts()
    _, probs = validate.check_4191(text, "", None, f, "T071", rules)
    assert (not any(p.startswith("length") for p in probs)) == ok


def test_4191_counts_after_crlf_and_trim(rules):
    text = _text_of(300)
    padded = "  " + text.replace(". ", ".\r\n", 1) + "  \r\n"
    assert validate.normalize_4191(padded).count("\r") == 0
    assert len(validate.normalize_4191(padded)) == 300


# ---- status precedence and the export guard ------------------------------------------------------------------------

def test_status_transitions():
    ch = [{"field_id": "4496", "value": [61]}]
    assert decide.status_for(["identity"], ["x"], ch) == "hold"
    assert decide.status_for([], ["4191: preview"], ch) == "review"
    assert decide.status_for([], [], ch) == "draft"
    assert decide.status_for([], [], []) == "no_change"
    r = decide.enforce({"status": "draft", "offer_id": "X", "changes": [{"field_id": "4180", "value": "a"}],
                        "withheld_fields": ["4180"]})
    assert r["status"] == "no_change" and r["changes"] == []


def test_injected_change_on_held_offer_never_exported(rules, index, schema, state):
    client = copygen.FakeCopyClient()
    res = P.run_offer(socks_pack_without_unit(), ctx_for(rules, index, schema, state, client))
    assert res["status"] == "hold" and res["changes"] == []
    assert client.calls == 0                                   # no model call for a held offer
    res["changes"].append({"field_id": "4180", "value": "Носки женские 5 пар", "before": None})
    res["changes"].append({"field_id": "4496", "value": [62], "before": None})
    assert decide.enforce(res)["changes"] == []
    assert decide.export_changes([res]) == []


def test_pack_count_without_unit_is_hold(rules):
    f = F.extract(socks_pack_without_unit(), rules)
    holds = [t for s, _, t in f.issues if s == "hold"]
    assert any("pack count 5 has no unit" in h for h in holds)
    assert "pairs" not in {k for k in f.items if f.get(k) == "pairs"}


# ---- retrieval -----------------------------------------------------------------------------------------------------

def test_unsupported_modifiers_rejected_with_reason(rules, index):
    f = F.extract(blouse(), rules)
    res = R.search(index, f, "T071", rules)
    rejected = {e.query: e.reasons for e in res["rejected"]}
    # specificity before popularity: the verified long-sleeve query beats the broader, more popular one
    assert res["primary"].query == "блузка женская с длинным рукавом" and res["primary"].csv_row == 11
    assert "блузка женская" in [e.query for e in res["candidates"]]   # adds nothing beyond type + audience
    assert any("white" in r for r in rejected["блузка белая женская"])
    assert any("men" in r for r in rejected["блузка мужская"])
    assert any("cotton" in r for r in rejected["блузка хлопковая женская"])
    assert any("maternity" in r for r in rejected["блузка для беременных"])
    assert len(res["supporting"]) <= 5 and len(res["candidates"]) <= 10


def test_normalisation_case_yo_hyphen_word_order():
    a = ru_text.stem_key("Блузка ЖЕНСКАЯ")
    assert a == ru_text.stem_key("женская блузка") == ru_text.stem_key("блузки женские")
    assert ru_text.normalize("тёмно-синий") == ru_text.normalize("темно синий")


def test_lookup_incomplete_without_catalogue(rules, schema, state):
    empty = R.QueryIndex(QueryCatalog([], "missing", ["no query catalogue available"], None))
    res = P.run_offer(blouse(), ctx_for(rules, empty, schema, state, copygen.FakeCopyClient()))
    assert res["search_status"] == "lookup_incomplete"
    assert res["primary_query"] is None and "4180" in res["withheld_fields"]
    assert all(c["field_id"] != "4180" for c in res["changes"])


# ---- fields: dictionaries and IDs ----------------------------------------------------------------------------------

def test_missing_dictionary_goes_to_review(rules, index, schema, state):
    o = blouse(article="2222222001", composition=("Ana kumaş: Polyester 100%", "Astar: Polyester 100%"))
    res = P.run_offer(o, ctx_for(rules, index, schema, state, copygen.FakeCopyClient()))
    assert any(r.startswith("4309: dictionary for 4309 not available") for r in res["review"])
    assert "4309" in res["withheld_fields"]


def test_wrong_ids_are_refused_and_never_invented(schema):
    entry = schema.for_type("91000")
    assert FL.validate_ids(entry, "4496", [999]) == ["ID 999 is not in the 4496 dictionary"]
    assert FL.validate_ids(entry, "4596", [71, 72]) == ["4596 takes one value, got 2"]
    ids, missing, prob = FL.lookup_ids(entry, "4496", ["Полиэстер", "Ангора"])
    assert ids == [61] and missing == ["Ангора"] and prob is None
    assert FL.lookup_ids(entry, "4309", ["Полиэстер"])[2] == "dictionary for 4309 not available"


# ---- colour (10097) ------------------------------------------------------------------------------------------------

def test_colour_groups_conflict_incomplete_complete():
    g = [{"offer_id": "A-S", "size": "S", "live_10097": "тёмно-синий", "colour_name": "Lacivert",
          "supplier_sizes": ["S", "M"]},
         {"offer_id": "A-M", "size": "M", "live_10097": "синий", "colour_name": "Lacivert"}]
    assert shade.group_check(g)[0] == "conflict"
    g[1]["live_10097"] = "тёмно-синий"
    assert shade.group_check(g)[0] == "complete"
    assert shade.group_check(g[:1])[0] == "incomplete"
    g[1]["colour_name"] = "Siyah"
    assert shade.group_check(g)[0] == "conflict"


def test_shade_preview_never_written_without_group_and_approval(rules, index, schema, state):
    res = P.run_offer(blouse(), ctx_for(rules, index, schema, state, copygen.FakeCopyClient()))
    assert res["preview"]["shade_10097"] == "тёмно-синий"
    assert "10097" in res["withheld_fields"]
    assert all(c["field_id"] != "10097" for c in res["changes"])


def test_conflicting_live_colour_is_hold(rules):
    o = socks_pack_without_unit()
    o["live_fields"]["10097"] = "Lacivert"
    f = F.extract(o, rules)
    assert any("conflicts with the supplier colour" in t for s, _, t in f.issues if s == "hold")


# ---- brand ---------------------------------------------------------------------------------------------------------

def test_ambiguous_brand_withholds_title(rules):
    ms = {"case_id": "S4", "offer_id": "MS-T12345678-IVORY-36",
          "supplier_url": "https://www.marksandspencer.com.tr/kadin-bluz-10000001/",
          "supplier_snapshot": {"name": "Saten Bluz", "colour": "IVORY", "jsonld_description": "",
                                "specs": {"Renk": "IVORY", "Cinsiyet": "kadin",
                                          "Ürün Açıklaması": "Jaeger koleksiyonundan saten bluz. Uzun kollu.",
                                          "Kumaş İçeriği": "%100 polyester"},
                                "sizes": ["34 (UK 6)", "36 (UK 8)"], "article": "T12345678"},
          "ozon_type_id": "91000", "ozon_type_ru": "Блузка", "live_fields": {"4180": "Marks&Spencer Блузка"}}
    f = F.extract(ms, rules)
    assert f.get("brand_status") == "ambiguous"
    assert ("review", "4180") in {(s, fid) for s, fid, _ in f.issues}
    probs = validate.check_title("Блузка женская Marks & Spencer", f, "T071", rules)
    assert any("brand needs a decision" in p for p in probs)


# ---- copy: approved base, malformed output, retries, cache, budget -------------------------------------------------

def test_missing_approved_base_gives_preview_and_review(rules, index, schema, state):
    o = blouse()
    client = copygen.FakeCopyClient(scripted={o["offer_id"]: [answer()]})
    res = P.run_offer(o, ctx_for(rules, index, schema, state, client))
    assert res["copy"]["description_problems"] == []
    assert any("no approved Russian base" in r for r in res["review"])
    assert "4191" in res["withheld_fields"] and res["description_state"]["base_preview_ru"] == GOOD_BASE
    assert [c["field_id"] for c in res["changes"] if c["field_id"] == "4180"] == ["4180"]


def test_draft_with_approved_base(rules, index, schema, state):
    o = blouse(type_id="91001")
    state.approve(o["offer_id"], GOOD_BASE, by="test")
    client = copygen.FakeCopyClient(scripted={o["offer_id"]: [answer()]})
    res = P.run_offer(o, ctx_for(rules, index, schema, state, client))
    assert res["status"] == "draft", res["review"]
    fields = {c["field_id"] for c in res["changes"]}
    assert {"4180", "4191", "4496", "4596"} <= fields
    assert "10097" not in fields


def test_model_changing_the_approved_base_is_rejected(rules, index, schema, state):
    o = blouse(type_id="91001")
    state.approve(o["offer_id"], GOOD_BASE, by="test")
    other = GOOD_BASE.replace("Простой лаконичный", "Строгий лаконичный")
    client = copygen.FakeCopyClient(scripted={o["offer_id"]: [answer(base=other), answer(base=other)]})
    res = P.run_offer(o, ctx_for(rules, index, schema, state, client))
    assert res["status"] == "review" and "4180" in res["withheld_fields"]


def test_malformed_output_one_repair_retry(rules, index, schema, state):
    o = blouse()
    client = copygen.FakeCopyClient(scripted={o["offer_id"]: ["not json", answer()]})
    res = P.run_offer(o, ctx_for(rules, index, schema, state, client))
    assert client.calls == 2 and res["copy"]["attempts"] == 2 and res["copy"]["answer"] is not None


def test_malformed_twice_stops_after_one_retry(rules, index, schema, state):
    o = blouse()
    client = copygen.FakeCopyClient(scripted={o["offer_id"]: ["{", '{"title": 1}', answer()]})
    res = P.run_offer(o, ctx_for(rules, index, schema, state, client))
    assert client.calls == 2                                   # at most one repair retry
    assert res["status"] == "review" and {"4180", "4191"} <= set(res["withheld_fields"])
    assert any("copy generation failed" in r for r in res["review"])


def test_model_cannot_set_status_or_ids():
    raw = json.loads(answer())
    raw["status"] = "draft"
    d, prob = copygen.parse(json.dumps(raw))
    assert d is None and "unexpected keys" in prob


def test_cache_reuse_makes_no_second_call(rules, index, schema, tmp_path):
    o = blouse()
    st1 = S.State(folder=str(tmp_path / "st"))
    c1 = copygen.FakeCopyClient()
    P.run([o], ctx_for(rules, index, schema, st1, c1))
    c2 = copygen.FakeCopyClient()
    ctx2 = ctx_for(rules, index, schema, S.State(folder=str(tmp_path / "st")), c2)
    res = P.run([o], ctx2)[0]
    assert c1.calls >= 1 and c2.calls == 0 and res["copy"]["cached"]
    assert ctx2.usage.summary()["cached_calls"] == 1 and ctx2.usage.summary()["paid_calls"] == 0


def test_cache_key_changes_with_versions():
    req = {"system": "s", "user": "u", "schema": {}, "max_tokens": 10, "prompt_version": "copy-1"}
    a = S.cache_key(req, "m", {"rules": "1", "pipeline": "seo-1.0"})
    assert a == S.cache_key(req, "m", {"pipeline": "seo-1.0", "rules": "1"})
    assert a != S.cache_key(req, "m", {"rules": "2", "pipeline": "seo-1.0"})
    assert a != S.cache_key(dict(req, prompt_version="copy-2"), "m", {"rules": "1", "pipeline": "seo-1.0"})


class _FakeMessages:
    def __init__(self):
        self.created = 0

    def create(self, **kw):
        self.created += 1
        raise AssertionError("no call expected")


class _FakeAnthropic:
    def __init__(self):
        self.messages = _FakeMessages()


def test_budget_checked_before_every_paid_call(rules, index, schema, state):
    fake = _FakeAnthropic()
    client = copygen.AnthropicCopyClient("claude-haiku-5-5", costs.Budget(0.00001), client=fake)
    res = P.run_offer(blouse(), ctx_for(rules, index, schema, state, client))
    assert fake.messages.created == 0
    assert any("spend cap reached" in r for r in res["review"])
    with pytest.raises(ValueError):
        costs.Budget(0)


def test_unpriced_model_cannot_run_capped():
    b = costs.Budget(1.0)
    with pytest.raises(costs.BudgetExceeded):
        b.check("some-unpriced-model", "prompt", 100)


def test_unknown_cost_stays_unknown():
    log = costs.UsageLog()
    log.add("X", "copy", "some-unpriced-model", {"input_tokens": 10, "output_tokens": 5}, 0.1)
    s = log.summary()
    assert s["cost_usd"] is None and s["unknown_cost_calls"] == 1
    b = costs.Budget(1.0)
    b.add(None, 0.002)
    assert b.spent == 0.002 and b.unknown_calls == 1


def test_haiku_cost_from_tokens():
    # $0.10 / $0.50 per MTok under 100K prompt tokens (ai_usage charges the long-prompt rate above that)
    assert costs.cost("claude-haiku-5-5", 50_000, 0) == pytest.approx(0.005)
    assert costs.cost("claude-haiku-5-5", 2_000, 1_000) == pytest.approx(0.0007)


# ---- human edits and the baseline ----------------------------------------------------------------------------------

def test_manual_edit_locks_the_field(rules, index, schema, state):
    o = blouse()
    assert state.observe(o["offer_id"], o["live_fields"]) is True
    assert state.observe(o["offer_id"], {"4180": "changed"}) is False          # baseline never advanced
    edited = copy.deepcopy(o)
    edited["live_fields"]["4180"] = "Блузка из шифона (поправил менеджер)"
    res = P.run_offer(edited, ctx_for(rules, index, schema, state, copygen.FakeCopyClient()))
    assert "4180" in res["withheld_fields"]
    assert any("human edit" in r for r in res["review"])
    assert all(c["field_id"] != "4180" for c in res["changes"])


def test_dry_run_never_writes_a_baseline(rules, index, schema, state, tmp_path):
    P.run([blouse()], ctx_for(rules, index, schema, state, copygen.FakeCopyClient()))
    assert not (tmp_path / "seo_state" / "baseline_observed.json").exists()


def test_state_folder_is_git_ignored(state, tmp_path):
    state.approve("X", GOOD_BASE, by="test")
    assert (tmp_path / "seo_state" / ".gitignore").read_text(encoding="utf-8").strip() == "*"


# ---- escalation is advice only -------------------------------------------------------------------------------------

def test_escalation_cannot_lift_a_hold(rules, index, schema, state):
    class Esc:
        asked = 0

        def advise(self, offer, facts, reviews):
            Esc.asked += 1
            return {"model": "stronger", "text": "looks fine, publish"}

    res = P.run_offer(socks_pack_without_unit(),
                      ctx_for(rules, index, schema, state, copygen.FakeCopyClient(), escalator=Esc()))
    assert res["status"] == "hold" and res["changes"] == [] and Esc.asked == 0


def test_cli_trial_refuses_without_paid_flag_and_cap(capsys):
    from seo_pipeline import cli
    assert cli.main(["trial", "--cap", "1"]) == 2
    assert cli.main(["trial", "--paid"]) == 2
    assert "Nothing was called" in capsys.readouterr().out
