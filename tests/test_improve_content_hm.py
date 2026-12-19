"""Offline tests for improve_content_hm.py planning (no Ozon, no H&M site)."""
import content_media as cm
import improve_content_hm as hm

PHOTO_RATING = {"groups": [{"key": "media", "unmet_conditions": [
    {"key": "media_images_8+", "description": "Добавлено от 8 изображений"}]}]}


def test_hm_offer_ids_in_scope():
    assert cm.is_hm_offer_id("HM-0970819007-XS")
    assert not cm.is_hm_offer_id("HM1-0970819007-XS") and not cm.is_hm_offer_id("1-HM-0970819007")
    assert cm.require_content_offer_id("HM-1375249001-M") == "HM-1375249001-M"
    assert cm.require_content_offer_id("MS-T1-BLACK-40") == "MS-T1-BLACK-40"


def test_groups_by_article_with_min_rating():
    snap = {"HM-0970819007-XS": {"rating": 30}, "HM-0970819007-M": {"rating": 26},
            "HM-1375249001-S": {"rating": 70}, "HM1-1111111111-S": {"rating": 1}}
    groups = {g["article"]: g for g in hm.build_groups(snap)}
    assert set(groups) == {"0970819007", "1375249001"}
    assert groups["0970819007"]["min_rating"] == 26 and len(groups["0970819007"]["offer_ids"]) == 2
    ranked = hm.rank(list(groups.values()), {"HM-1375249001-S": 3}, set())
    assert ranked[0]["article"] == "1375249001"  # in stock first


def test_photos_are_real_hm_photos_only_when_hm_has_more():
    record = {"images": ["a", "b", "c"], "attributes": []}
    acts = hm.plan_offer(PHOTO_RATING, record, ["h1", "h2", "h3", "h4", "h5", "h6"], media_ok=False)
    assert acts["photos"] == 6 and "video" not in acts and "size_table" not in acts
    assert "photos" not in hm.plan_offer(PHOTO_RATING, record, ["h1", "h2"], media_ok=False)


def test_translation_from_live_record_when_none_on_file():
    record = {"name": "H&M Платье", "attributes": [
        {"id": 4191, "values": [{"value": "Описание"}]}, {"id": 4604, "values": [{"value": "Хлопок"}]}]}
    tr = hm.translation_for("0000000000", record)
    assert tr["name"] == "Платье" and tr["description"] == "Описание" and tr["material_composition"] == "Хлопок"
    assert hm.translation_for("0000000000", {"name": "H&M X", "attributes": []}) is None


# --- task #397: descriptions from hm_product_facts.json (the scheduled --only annotation mode) ---------------

import json  # noqa: E402
import sys  # noqa: E402
from datetime import date, datetime, timedelta  # noqa: E402

import pytest  # noqa: E402

import content_facts as cf  # noqa: E402
import content_text as ct  # noqa: E402
import improve_content as ic  # noqa: E402

TODAY = date(2026, 12, 15)
SHORT = "Футболка из хлопка. " * 9 + "Удобная."            # 188 characters: under 300
LONG_OK = "Я" * 464                                          # 300-500: never picked by the new rule
NEW_TEXT = ("Футболка из мягкого хлопкового трикотажа прямого кроя, обычной длины, с коротким рукавом и круглым "
            "вырезом. Состав: хлопок 100%. Плотная ткань средней толщины приятна к телу и хорошо держит форму. "
            "Черный цвет легко сочетается с джинсами, юбкой или жакетом. Стирка при 40 градусах, гладить с "
            "изнанки, допускается сухая чистка.")
NEW_COMP = "Состав: хлопок 100%"
NEW_CARE = "Стирка при 40°C. Гладить с изнаночной стороны. Допускается сухая чистка."


def _hm_record(oid, annotation=SHORT, comp=None, care=None, colour=None):
    attrs = [{"id": 9163, "values": [{"dictionary_value_id": 1, "value": "Женский"}]}]
    if annotation is not None:
        attrs.append({"id": ic.ATTR_ANNOTATION, "values": [{"value": annotation}]})
    for attr_id, value in ((ic.ATTR_COMPOSITION, comp), (ic.ATTR_CARE, care), (ic.ATTR_COLOUR, colour)):
        if value:
            attrs.append({"id": attr_id, "values": [{"value": value}]})
    return {"offer_id": oid, "name": "H&M Футболка", "description_category_id": 200000933, "type_id": 1,
            "attributes": attrs, "images": [f"https://image.hm.com/{oid}/{i}.jpg" for i in range(3)],
            "primary_image": None, "weight": 1, "weight_unit": "g", "depth": 1, "width": 1, "height": 1,
            "dimension_unit": "mm"}


class HMOzon:
    """Fake Ozon for the H&M job: limit, status list, attributes, prices. Records every path."""

    def __init__(self, records, usage=0):
        self.records, self.usage, self.calls = records, usage, []

    def __call__(self, path, payload=None):
        self.calls.append(path)
        if path == "/v4/product/info/limit":
            return {"daily_update": {"limit": 1000, "usage": self.usage}}
        if path == "/v3/product/info/list":
            return {"items": [{"offer_id": o, "statuses": {"status_description": "Продается"}}
                              for o in payload["offer_id"]]}
        if path == "/v4/product/info/attributes":
            return {"result": [self.records[o] for o in payload["filter"]["offer_id"] if o in self.records]}
        if path == "/v5/product/info/prices":
            return {"items": [{"offer_id": o, "price": {"price": "20", "currency_code": "USD", "vat": "0"}}
                              for o in payload["filter"]["offer_id"]]}
        raise AssertionError(f"unexpected Ozon call {path}")


def _facts_entry(description="Yumuşak pamuklu jarseden kısa kollu tişört.", attrs=True):
    return {"description": description, "compositions": ["Pamuk %100"],
            "careInstructions": ["Makinede 40°C'de yıkayın", "Ters çevirerek ütüleyin", "Kuru temizleme yapılabilir"],
            "name": "Siyah",
            "productAttributes": {"values": {"fits": {"values": ["Regular fit"]}, "sleeveLength": "Kısa kol",
                                             "measurement": "Uzunluk 62 cm"}} if attrs else {}}


@pytest.fixture
def hm_env(tmp_path, monkeypatch):
    """The H&M job offline: snapshot, stock, Ozon, the facts file, the model and the push are fakes; hm_site
    can't be imported at all (sys.modules None), so an H&M read would fail the test."""
    monkeypatch.setitem(sys.modules, "hm_site", None)
    records = {
        "HM-1000000001-S": _hm_record("HM-1000000001-S", comp="Состав: хлопок", care="Стирка при 30°C.",
                                      colour="черный"),
        "HM-1000000001-M": _hm_record("HM-1000000001-M", comp=NEW_COMP + ".", care="стирка при 40°с. гладить с "
                                      "изнаночной стороны. допускается сухая чистка"),
        "HM-2000000001-S": _hm_record("HM-2000000001-S", annotation=LONG_OK),       # 464: not picked
        "HM-3000000001-S": _hm_record("HM-3000000001-S"),                           # short, not read yet
        "HM-4000000001-S": _hm_record("HM-4000000001-S"),                           # short, no usable facts
        "HM-1351001001-XS": _hm_record("HM-1351001001-XS"),                         # the owner's test pushes
        "HM-1350704002-S": _hm_record("HM-1350704002-S"),
    }
    ratings = {"HM-1000000001-S": 40, "HM-1000000001-M": 41, "HM-2000000001-S": 42, "HM-3000000001-S": 43,
               "HM-4000000001-S": 44, "HM-1351001001-XS": 10, "HM-1350704002-S": 11}
    snapshot = {o: {"rating": r, "groups": []} for o, r in ratings.items()}
    facts_path = tmp_path / "hm_product_facts.json"
    cf.save_hm_facts({"1000000001": _facts_entry(), "2000000001": _facts_entry(),
                      "4000000001": _facts_entry(description="", attrs=False),
                      "1351001001": _facts_entry(), "1350704002": _facts_entry()},
                     str(facts_path), datetime(2026, 12, 15, 2, 30))
    tlog = tmp_path / "description_test_push_log.jsonl"
    tlog.write_text("\n".join(json.dumps({"offer_id": o, "verified": True})
                              for o in ("HM-1351001001-XS", "HM-1350704002-S", "MS-T38007089-DARKAUBERGINE-XS")),
                    encoding="utf-8")
    log_path = tmp_path / "content_improvement_log.jsonl"
    calls = {"texts": [], "labels": [], "push": [], "checks_ok": []}

    def build_annotation(name, tr, facts, client=None, colour=None):
        calls["texts"].append({"name": name, "tr": tr, "facts": facts, "colour": colour})
        return calls.get("text", NEW_TEXT), None

    def build_label(source_composition, source_care, client=None):
        calls["labels"].append((source_composition, source_care))
        return {"composition": NEW_COMP, "care": NEW_CARE}, []

    def push(item, checks, api_call=None):
        calls["push"].append(item)
        rec = {"attributes": item["attributes"], "images": item["images"]}
        calls["checks_ok"].append(all(c(rec) for c in checks))
        return {"verified": True, "status": "imported", "errors": []}

    import content_media as cm_mod
    import margin_pricing
    monkeypatch.setattr(hm, "hm_snapshot", lambda path, today: snapshot)
    monkeypatch.setattr(margin_pricing, "get_real_stock", lambda oids: {o: 2 for o in oids})
    monkeypatch.setattr(ic, "media_host_usable", lambda: False)
    monkeypatch.setattr(hm, "translation_for", lambda article, record: None)
    monkeypatch.setattr(ct, "build_annotation", build_annotation)
    monkeypatch.setattr(ct, "build_label", build_label)
    monkeypatch.setattr(cm_mod, "push_one_and_verify", push)

    def args(*extra):
        return hm.parse_args(["--only", "annotation", "--snapshot", str(tmp_path / "snap.json"), "--log", str(log_path),
                              "--facts", str(facts_path), "--test-push-log", str(tlog), *extra])

    def log():
        return [json.loads(x) for x in log_path.read_text(encoding="utf-8").splitlines()] if log_path.exists() else []

    return {"args": args, "api": HMOzon(records), "calls": calls, "log": log, "snapshot": snapshot,
            "log_path": log_path, "records": records}


def _pushed(calls):
    return {p["offer_id"]: {a["id"]: a["values"] for a in p["attributes"]} for p in calls["push"]}


def test_annotation_mode_rewrites_short_descriptions_from_the_facts_file(hm_env, capsys):
    stats = hm.run(hm_env["args"](), api_call=hm_env["api"], today=TODAY)
    calls = hm_env["calls"]
    pushed = _pushed(calls)
    assert set(pushed) == {"HM-1000000001-S", "HM-1000000001-M"}            # <300 with facts only, never 464
    for attrs in pushed.values():
        assert attrs[ic.ATTR_ANNOTATION] == [{"value": NEW_TEXT}] and len(NEW_TEXT) <= 480
    assert ct.validate(NEW_TEXT)
    # Состав / Уход only where they differ from the H&M label, and only to its values
    assert pushed["HM-1000000001-S"][ic.ATTR_COMPOSITION] == [{"value": NEW_COMP}]
    assert pushed["HM-1000000001-S"][ic.ATTR_CARE] == [{"value": NEW_CARE}]
    assert pushed["HM-1000000001-M"][ic.ATTR_COMPOSITION] == [{"value": NEW_COMP + "."}]     # live value kept
    assert pushed["HM-1000000001-M"][ic.ATTR_CARE][0]["value"].startswith("стирка при 40°с")  # same text: kept
    assert calls["checks_ok"] == [True, True]
    # one text and one label per 10-digit article, from the file's facts, with the colour
    assert len(calls["texts"]) == 1 and len(calls["labels"]) == 1
    text_call = calls["texts"][0]
    assert text_call["name"] == "Футболка" and text_call["colour"] == "Siyah / черный"
    assert text_call["facts"]["attributes"] == {"fits": "Regular fit", "sleeveLength": "Kısa kol"}
    assert "62 cm" not in json.dumps(text_call["facts"], ensure_ascii=False)
    assert calls["labels"][0] == (["Pamuk %100"], ["Makinede 40°C'de yıkayın", "Ters çevirerek ütüleyin",
                                                   "Kuru temizleme yapılabilir"])
    # log: offer entries like M&S; groups tagged rule 2 + source_facts; not_read_yet writes nothing
    offers = {e["offer_id"]: e for e in hm_env["log"]() if e["type"] == "offer"}
    assert offers["HM-1000000001-S"]["annotation_chars"] == len(NEW_TEXT)
    assert offers["HM-1000000001-S"]["composition_changed"] is True and offers["HM-1000000001-S"]["care_changed"] is True
    assert offers["HM-1000000001-S"]["before"] == {"4191": SHORT, "4604": "Состав: хлопок", "4655": "Стирка при 30°C."}
    assert offers["HM-1000000001-M"]["after"] == {"4191": NEW_TEXT}
    groups = {e["group"]: e for e in hm_env["log"]() if e["type"] == "group"}
    assert set(groups) == {"HM_1000000001", "HM_2000000001", "HM_4000000001"}
    assert (groups["HM_1000000001"]["status"], groups["HM_1000000001"]["source_facts"]) == ("verified", "ok")
    assert (groups["HM_4000000001"]["status"], groups["HM_4000000001"]["source_facts"]) == ("nothing_to_do", "missing")
    assert groups["HM_2000000001"]["status"] == "nothing_to_do"
    assert all(g["rule"] == ic.CONTENT_RULE and g["brand"] == "H&M" for g in groups.values())
    assert stats["annotation"] == 2 and stats["composition"] == 1 and stats["care"] == 1
    out = capsys.readouterr().out.splitlines()
    assert "2 H&M article(s) with offers from description_test_push_log.jsonl (the owner's test pushes) -- skipped" in out
    assert "  source facts: description, composition, 3 care line(s), 2 attribute(s) (H&M facts ok, " \
           "hm_product_facts.json)" in out
    assert out[-2] == ("Descriptions (H&M): candidates 2 offer(s), rewritten 2 offer(s), composition corrected 1, "
                       "care corrected 1, articles without H&M facts 2.")
    assert out[-1].startswith("Done. 1 groups / 2 offers improved") and "descriptions 2" in out[-1]
    import health_content_check as hc      # the content-descriptions check reads exactly this line
    assert hc.descriptions_lines(out)[0] == {"H&M": (2, 2)}
    # the next run: everything but the not-read-yet article is in cooldown
    skip = ic.cooldown_groups(hm_env["log"](), TODAY, 7, min_rule=ic.CONTENT_RULE)
    assert skip == {"HM_1000000001", "HM_2000000001", "HM_4000000001"}


def test_annotation_mode_never_opens_hm(hm_env, monkeypatch):
    class Boom:
        def __init__(self, *a, **k):
            raise AssertionError("HMBrowser must not be opened in --only annotation")
    fake_site = type(sys)("hm_site")
    fake_site.HMBrowser = Boom
    monkeypatch.setitem(sys.modules, "hm_site", fake_site)
    hm.run(hm_env["args"](), api_call=hm_env["api"], today=TODAY)
    assert len(hm_env["calls"]["push"]) == 2
    src = open(hm.__file__, encoding="utf-8").read()
    assert "\nfrom hm_site" not in src and "\nimport hm_site" not in src       # only the lazy, non-annotation import


def test_other_modes_still_use_the_hm_browser(hm_env, monkeypatch):
    opened = []

    class FakeBrowser:
        def __init__(self, **kw):
            assert kw.get("hidden") is True       # task #422: hidden like every H&M Chrome

        def __enter__(self):
            opened.append(True)
            return self

        def __exit__(self, *a):
            return False

        def product(self, article):
            return None                       # gone: nothing to do
    fake_site = type(sys)("hm_site")
    fake_site.HMBrowser = FakeBrowser
    monkeypatch.setitem(sys.modules, "hm_site", fake_site)
    hm.run(hm_env["args"]("--only", "annotation,rich"), api_call=hm_env["api"], today=TODAY)
    assert opened == [True] and hm_env["calls"]["push"] == []


def test_not_read_yet_and_missing_facts(hm_env, tmp_path):
    hm.run(hm_env["args"](), api_call=hm_env["api"], today=TODAY)
    assert not any(e.get("group") == "HM_3000000001" for e in hm_env["log"]())    # no log line, no cooldown
    facts = cf.load_hm_facts(hm_env["args"]().facts)
    assert "3000000001" not in facts and not cf.has_source_facts(facts["4000000001"])


def test_plan_offer_picks_under_300_with_facts_only():
    rating = {"rating": 50, "groups": []}
    assert hm.plan_offer(rating, _hm_record("HM-1-S"), [], False, facts_ok=True).get("annotation") is True
    assert "annotation" not in hm.plan_offer(rating, _hm_record("HM-1-S"), [], False, facts_ok=False)
    for n in (300, 464, 500):
        assert "annotation" not in hm.plan_offer(rating, _hm_record("HM-1-S", annotation="Я" * n), [], False,
                                                 facts_ok=True), n


def test_offer_cap(hm_env, capsys):
    hm_env["records"]["HM-5000000001-S"] = _hm_record("HM-5000000001-S")
    hm_env["snapshot"]["HM-5000000001-S"] = {"rating": 45, "groups": []}
    cf.save_hm_facts({"5000000001": _facts_entry()}, hm_env["args"]().facts, datetime(2026, 12, 15, 2, 31))
    stats = hm.run(hm_env["args"]("--limit-offers", "1"), api_call=hm_env["api"], today=TODAY)
    assert list(_pushed(hm_env["calls"])) == ["HM-5000000001-S"]        # the 2-offer article would pass the cap
    assert stats["offers"] == 1
    out = capsys.readouterr().out
    assert "HM_1000000001: 2 offer(s) would pass the --limit-offers 1 cap -- skipped" in out
    # once the cap is reached no further article is looked at
    hm_env["calls"]["push"].clear()
    stats = hm.run(hm_env["args"]("--limit-offers", "2"), api_call=hm_env["api"], today=TODAY + timedelta(days=8))
    assert stats["offers"] == 2 and len(hm_env["calls"]["push"]) == 2
    assert "Offer limit (2) reached -- stopping." in capsys.readouterr().out


def test_nothing_over_480_or_invalid_is_sent(hm_env, capsys):
    hm_env["calls"]["text"] = "Я" * 501
    hm.run(hm_env["args"](), api_call=hm_env["api"], today=TODAY)
    assert hm_env["calls"]["push"] == []
    groups = {e["group"]: e for e in hm_env["log"]() if e["type"] == "group"}
    assert groups["HM_1000000001"]["status"] == "text_failed"
    skip = ic.cooldown_groups(hm_env["log"](), TODAY, 7, min_rule=ic.CONTENT_RULE)
    assert "HM_1000000001" not in skip                                   # tried again on the next run
    assert "Descriptions (H&M): candidates 2 offer(s), rewritten 0 offer(s)" in capsys.readouterr().out


def test_dry_run_no_model_calls_no_writes(hm_env, capsys):
    hm.run(hm_env["args"]("--dry-run"), api_call=hm_env["api"], today=TODAY)
    calls = hm_env["calls"]
    assert calls["push"] == [] and calls["texts"] == [] and calls["labels"] == []
    assert not hm_env["log_path"].exists()
    out = capsys.readouterr().out.splitlines()
    assert any("HM-1000000001-S: description 188->300-480 chars" in ln for ln in out)
    assert out[-2].startswith("Descriptions (H&M, dry run): candidates 2 offer(s), rewritten 2 offer(s)")
    placeholder = "Проверка " * 40
    assert ic.checked_annotation(placeholder) == placeholder.strip() and len(placeholder.strip()) <= 480


def test_preview_texts_needs_dry_run(hm_env, capsys):
    with pytest.raises(SystemExit):
        hm.parse_args(["--preview-texts", "1"])
    hm.run(hm_env["args"]("--dry-run", "--preview-texts", "1"), api_call=hm_env["api"], today=TODAY)
    out = capsys.readouterr().out
    assert f"preview description ({len(NEW_TEXT)} chars, valid)" in out
    assert f"preview composition (4604): {NEW_COMP}" in out and hm_env["calls"]["push"] == []


def test_brake_stops_the_h_and_m_run_with_exit_code_2(hm_env, capsys):
    yday = (TODAY - timedelta(days=1)).isoformat()
    hm_env["log_path"].write_text(json.dumps({"type": "offer", "date": yday, "offer_id": "HM-1000000001-S",
                                              "verified": True, "before_rating": 52.0}) + "\n", encoding="utf-8")
    stats = hm.run(hm_env["args"](), api_call=hm_env["api"], today=TODAY)      # snapshot says 40 now
    assert stats["stopped"] is True and hm_env["calls"]["push"] == [] and hm_env["api"].calls == []
    out = capsys.readouterr().out.splitlines()
    assert out[-3].startswith("STOP: yesterday's H&M batch got WORSE (52.0 -> 40.0 avg over 1 offer(s))")
    assert out[-2].startswith("Descriptions (H&M): candidates 0") and out[-1].startswith("Done. 0 groups")
    # a dry run is never stopped
    assert not hm.run(hm_env["args"]("--dry-run"), api_call=hm_env["api"], today=TODAY).get("stopped")


def test_main_returns_the_exit_code(monkeypatch):
    monkeypatch.setattr(hm, "run", lambda args: {"stopped": True})
    assert hm.main(["--only", "annotation"]) == 2
    monkeypatch.setattr(hm, "run", lambda args: {"stopped": False})
    assert hm.main(["--only", "annotation", "--limit-offers", "50", "--max-minutes", "50"]) == 0
    with pytest.raises(SystemExit):
        hm.main(["--only", "photos,nonsense"])
    assert hm.parse_args([]).facts == cf.HM_FACTS_FILE == "hm_product_facts.json"


def test_docstring_no_longer_says_600_to_1500():
    assert "600-1500" not in hm.__doc__ and "300-480" in hm.__doc__ and "hm_product_facts.json" in hm.__doc__


def test_hm_content_push_sends_the_live_old_price(hm_env):
    """Task #432: the import item re-sends Ozon's crossed-out price (Ozon sets it to 0 when it is left out)."""
    api = hm_env["api"]
    real = api.__call__

    class WithOld(HMOzon):
        def __call__(self, path, payload=None):
            if path == "/v5/product/info/prices":
                self.calls.append(path)
                return {"items": [{"offer_id": o, "price": {"price": "150.5", "old_price": "418.81",
                                                             "currency_code": "USD", "vat": "0"}}
                                  for o in payload["filter"]["offer_id"]]}
            return real(path, payload)
    hm.run(hm_env["args"](), api_call=WithOld(hm_env["records"]), today=TODAY)
    pushed = hm_env["calls"]["push"]
    assert pushed and all(p["old_price"] == "418.81" and p["price"] == "150.5" for p in pushed)


def test_hm_content_stops_when_the_price_job_keeps_the_lock(hm_env, monkeypatch, capsys):
    import price_push_lock as ppl
    monkeypatch.setattr(ppl, "hold_for_prices", lambda name, wait_s, **k: (False, {"name": "daily_price_update"}))
    stats = hm.run(hm_env["args"](), api_call=hm_env["api"], today=TODAY)
    out = capsys.readouterr().out
    assert hm_env["calls"]["push"] == [] and stats["annotation"] == 0
    assert out.count("Price job still pushing after 45 min - no more content pushes this run") == 1
    assert out.rstrip().splitlines()[-1].startswith("Done.")
