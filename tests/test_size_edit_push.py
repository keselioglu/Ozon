"""size_chart_push.py, the size edit (owner 2026-12-19): the chart photo and the Russian size (4295) by the approved
rules go out in ONE product edit, whole Ozon pages in a safe order; an older chart is replaced, not doubled.
Ozon, the bucket and the rules file are faked: nothing reaches the network. (The chart-only basics are in
tests/test_media_storage.py.)"""
import json

import pytest
from PIL import Image

import content_media as cm
import ru_size_rules as rr
import size_chart_push as scp
import size_guides as sg

BASE = "https://storage.yandexcloud.net/test-bucket"
PREFIX = f"{BASE}/shared/size-charts/"
DATE = "2026-12-19"
LABELS = {1: "Dress", 2: "T-Shirt", 3: "Socks", 4: "Top"}


def row(ru, ok=None, **kw):
    return {"ru": ru, "ok": [ru] if ok is None else ok, "body": [0, 1], "basis": "approved", **kw}


def chart(brand, gender, category, sizes):
    return {"brand": brand, "gender": gender, "category": category, "measure": rr.measure_for(gender, category),
            "table": "t", "uncovered": [], "sizes": sizes}


TABLE = {"version": 1, "rules_date": DATE, "built_at": "x", "charts": {
    "ms_men_t_shirt": chart("M&S", "men", "T-Shirt", {"XS": row(42, [], no_data=True), "M": row(48), "L": row(52),
                                                      "XL": row(56)}),
    "ms_women_dress": chart("M&S", "women", "Dress", {"UK 12": row(46), "UK 16": row(52)}),
    "hm_women_top": chart("H&M", "women", "Top", {"L": row(50)})}}


def lookup(size, type_id):
    return None if size == "56" else 1000 + int(size)


def rec(oid, ru, maker, type_id=2, gender="Мужской", page=100, colour="navy", images=("https://ir.ozone.ru/a.jpg",)):
    return {"offer_id": oid, "id": 1, "sku": 2, "name": "n", "type_id": type_id, "description_category_id": 9,
            "images": list(images), "primary_image": None, "model_info": {"model_id": page} if page else {},
            "attributes": [{"id": 9163, "values": [{"value": gender}]},
                           {"id": 4295, "values": [{"dictionary_value_id": 1000 + int(ru), "value": str(ru)}]},
                           {"id": 10096, "values": [{"value": colour}]},
                           {"id": 9533, "values": [{"value": maker}]}]}


RECORDS = [
    rec("MS-T2-NAVY-XS", 42, "XS"),                                             # Ozon's chart does not cover it
    rec("MS-T2-NAVY-M", 46, "M"),                                               # 46 -> 48
    rec("MS-T2-NAVY-L", 48, "L"),                                               # 48 -> 52
    rec("MS-T2-GREY-L", 48, "L", colour="grey"),                                # its colour has an old-style id
    rec("MARKS-T2-GREY-M", 46, "M", colour="grey"),
    rec("MS-T1-RED-44", 50, "44 (UK 16)", 1, "Женский", 200, "red"),            # would share 52 with UK 30
    rec("MS-T1-RED-99", 52, "99 (UK 30)", 1, "Женский", 200, "red"),
    rec("MS-T8-NAVY-XL", 50, "XL", page=300),                                   # Ozon has no 56 (here)
    rec("MS-T9-RED-40", 46, "40 (UK 12)", 1, "Женский", 400, "red"),            # size right: chart only
    rec("HM-0123456789-L", 48, "L", 4, "Женский", 500, "red"),                  # no chart for tops: size only
]


@pytest.fixture
def charts(tmp_path, monkeypatch):
    monkeypatch.setattr(sg, "label_for_type", lambda t: LABELS.get(t))
    out = {}
    for key, gender, category in (("ms_men_t_shirt", "men", "T-Shirt"), ("ms_women_dress", "women", "Dress")):
        Image.new("RGB", (1200, 1600), "white" if gender == "men" else "grey").save(tmp_path / f"{key}.jpg", "JPEG")
        out[key] = {"file": f"{key}.jpg", "brand": "M&S", "gender": gender, "category": category, "ru_rules": DATE}
    return out


@pytest.fixture
def units(tmp_path, charts):
    rows, skips = scp.plan(RECORDS, charts, tmp_path, BASE, rules_date=DATE)
    got, report = scp.combined_plan(RECORDS, rows, TABLE, lookup=lookup)
    return got, report, skips


def ids(unit):
    return [r["offer_id"] for r in unit]


# --- the plan -----------------------------------------------------------------------------------------------

def test_one_edit_a_listing_whole_pages_sizes_in_a_safe_order(units):
    got, report, skips = units
    assert [ids(u) for u in got] == [["MS-T2-NAVY-L", "MS-T2-NAVY-M", "MS-T2-NAVY-XS"],   # the biggest size first
                                     ["MS-T9-RED-40"], ["HM-0123456789-L"]]
    big, mid, xs = got[0]
    assert (big["ru"]["cur"], big["ru"]["new"], big["ru"]["value_id"], big["ru"]["size"]) == (48, 52, 1052, "L")
    assert big["chart"] == mid["chart"] == xs["chart"] == "ms_men_t_shirt" and xs["ru"] is None
    size_only = got[2][0]
    assert size_only["file"] is None and size_only["chart"] is None and size_only["ru"]["new"] == 50
    assert (report["sizes"], report["sizes_with_chart"], report["sizes_only"], report["charts_only"]) == (3, 2, 1, 2)
    assert (report["pages"], report["pages_with_sizes"]) == (3, 2)
    assert skips == {"offer_id outside the content scope": 1, "no chart for its category": 1}
    assert len({r["offer_id"] for u in got for r in u}) == 5                     # never two edits for one listing


def test_a_colour_whose_sizes_must_wait_gets_no_chart_either(units):
    got, report, _skips = units
    pushed = {r["offer_id"] for u in got for r in u}
    assert not pushed & {"MS-T2-GREY-L", "MARKS-T2-GREY-M", "MS-T1-RED-44", "MS-T1-RED-99", "MS-T8-NAVY-XL"}
    assert report["waiting"] == {
        scp.WAIT_SCOPE: {"pages": 1, "listings": 2, "charts": 1},     # the grey colour: one old-style offer id
        scp.WAIT_CLASH: {"pages": 1, "listings": 1, "charts": 2},     # the rules hold the page themselves
        scp.WAIT_NO_ID: {"pages": 1, "listings": 1, "charts": 1}}
    lines = scp.plan_lines(report, {"no chart for its category": 1}, budget=2, share=0.2)
    assert lines[0] == "5 listing(s) to edit on 3 Ozon page(s), one edit each:"
    assert "Russian size changes: 3 on 2 page(s) (2 with their chart in the same edit, 1 size only)" in lines[1]
    assert sum("waiting, not touched" in line for line in lines) == 3
    assert lines[-1] == "  Ozon's daily edit limit: 2 edit(s) at 20% of what is left today -> about 3 day(s) at " \
                        "this rate"
    assert "nothing can go today" in scp.plan_lines(report, {}, budget=0)[-1]


def test_a_chart_built_before_the_size_rules_is_not_used(tmp_path, charts):
    del charts["ms_men_t_shirt"]["ru_rules"]
    charts["ms_women_socks"] = {"file": "ms_women_dress.jpg", "gender": "women", "category": "Socks"}
    records = [RECORDS[0], rec("MS-T5-RED-M", 46, "M", 3, "Женский", 600, "red")]
    rows, skips = scp.plan(records, charts, tmp_path, BASE, rules_date=DATE)
    assert [r["offer_id"] for r in rows] == ["MS-T5-RED-M"]           # socks have no body-size rule: no date needed
    assert skips == {scp.SKIP_OLD_RULES: 1}
    assert len(scp.plan(records, charts, tmp_path, BASE)[0]) == 2     # the old call (no rules date) is unchanged


# --- an older chart is replaced, not doubled ----------------------------------------------------------------

def test_the_old_charts_place_is_found_from_the_log():
    before = ["https://ir.ozone.ru/a.jpg", "https://ir.ozone.ru/b.jpg"]
    now = {"images": before + ["https://ir.ozone.ru/chart-copy.jpg"]}
    assert scp.old_chart_index(now, {"images_before": before, "url": PREFIX + "old.jpg"}, BASE) == 2
    assert scp.old_chart_index(now, {"images_sent": before + [PREFIX + "old.jpg"]}, BASE) == 2
    assert scp.old_chart_index({"images": before}, {"images_before": before}, BASE) is None        # copy gone
    assert scp.old_chart_gone({"images": before}, {"images_before": before}, BASE)
    assert scp.old_chart_gone({"images": before}, {"images_sent": before + [PREFIX + "old.jpg"]}, BASE)
    assert not scp.old_chart_gone(now, {"images_before": before}, BASE)                            # still there
    # a log line that does not say which photos the listing had: nothing is guessed (never drop a photo)
    assert scp.old_chart_index({"images": ["https://ir.ozone.ru/only.jpg"]}, {"url": PREFIX + "old.jpg"}, BASE) is None
    assert not scp.old_chart_gone({"images": []}, {"url": PREFIX + "old.jpg"}, BASE)
    moved = {"images": ["https://ir.ozone.ru/b.jpg", "https://ir.ozone.ru/a.jpg", "https://ir.ozone.ru/c.jpg"]}
    assert scp.old_chart_index(moved, {"images_before": before}, BASE) is None                    # photos changed
    # a push that itself replaced a chart of ours: that URL was not kept
    assert scp.old_chart_index(now, {"images_before": [before[0], PREFIX + "x.jpg", before[1]]}, BASE) == 2
    assert scp.new_images(now, PREFIX + "new.jpg", BASE, drop=2) == before + [PREFIX + "new.jpg"]


def test_plan_replaces_the_chart_of_an_earlier_push_or_skips_when_it_cannot_tell(tmp_path, charts):
    before = ["https://ir.ozone.ru/a.jpg"]
    log = tmp_path / "log.jsonl"
    old_url = PREFIX + "0000000000000000.jpg"
    log.write_text("".join(json.dumps({"offer_id": o, "url": old_url, "verified": True, "images_before": before})
                           + "\n" for o in ("MS-T2-NAVY-M", "MS-T2-NAVY-L")), encoding="utf-8")
    records = [rec("MS-T2-NAVY-M", 46, "M", images=before + ["https://ir.ozone.ru/copy.jpg"]),
               rec("MS-T2-NAVY-L", 48, "L", images=before + ["https://ir.ozone.ru/copy.jpg", "https://x/new.jpg"])]
    rows, skips = scp.plan(records, charts, tmp_path, BASE, done=scp.pushed_before(log),
                           last=scp.last_chart_pushes(log), rules_date=DATE)
    assert [(r["offer_id"], r["drop_image"]) for r in rows] == [("MS-T2-NAVY-M", 1)]
    assert skips == {scp.SKIP_OLD_CHART: 1}
    assert scp.last_chart_pushes(tmp_path / "none.jsonl") == {}
    # a listing with 14 own photos + the old chart still has room for the new one
    full = before * 0 + [f"https://ir.ozone.ru/{i}.jpg" for i in range(14)]
    log.write_text(json.dumps({"offer_id": "MS-T2-NAVY-M", "url": old_url, "verified": True,
                               "images_before": full}) + "\n", encoding="utf-8")
    one = [rec("MS-T2-NAVY-M", 46, "M", images=full + ["https://ir.ozone.ru/copy.jpg"])]
    assert scp.plan(one, charts, tmp_path, BASE, last=scp.last_chart_pushes(log))[0][0]["drop_image"] == 14


def test_a_chart_taken_off_again_is_simply_added_anew(tmp_path, charts):
    """2026-12-19 17:22: the old-design chart was taken off the test listing; the log got a removal line."""
    before = ["https://ir.ozone.ru/a.jpg", "https://ir.ozone.ru/b.jpg"]
    old_url = PREFIX + "0000000000000000.jpg"
    log = tmp_path / "log.jsonl"
    pushed = {"offer_id": "MS-T2-NAVY-M", "url": old_url, "verified": True, "images_before": before}
    removal = {"offer_id": "MS-T2-NAVY-M", "action": "removed_old_design_chart", "removal_verified": True,
               "removed": "https://ir.ozone.ru/copy.jpg", "images_after": before, "status": "imported"}
    other = {"offer_id": "MS-T2-NAVY-L", "url": old_url, "verified": True, "images_before": before}
    log.write_text("".join(json.dumps(e) + "\n" for e in (pushed, other, removal)), encoding="utf-8")
    assert scp.pushed_before(log) == {("MS-T2-NAVY-L", old_url)}          # the removed one counts as never pushed
    assert set(scp.last_chart_pushes(log)) == {"MS-T2-NAVY-L"}
    # pushed again after the removal: it counts again
    log.write_text("".join(json.dumps(e) + "\n" for e in (pushed, removal, pushed)), encoding="utf-8")
    assert scp.pushed_before(log) == {("MS-T2-NAVY-M", old_url)} and set(scp.last_chart_pushes(log)) == {"MS-T2-NAVY-M"}
    # no removal line, but the listing has exactly its photos from before the push again: planned, nothing dropped
    log.write_text(json.dumps(pushed) + "\n", encoding="utf-8")
    rows, skips = scp.plan([rec("MS-T2-NAVY-M", 46, "M", images=before)], charts, tmp_path, BASE,
                           done=frozenset(), last=scp.last_chart_pushes(log), rules_date=DATE)
    assert [(r["offer_id"], r["drop_image"]) for r in rows] == [("MS-T2-NAVY-M", None)] and not skips
    assert scp.new_images(rows[0]["record"], PREFIX + "new.jpg", BASE, rows[0]["drop_image"]) == before + [PREFIX + "new.jpg"]


# --- the push -----------------------------------------------------------------------------------------------

def test_has_ru_size():
    check = scp.has_ru_size(52, 1052)
    assert check({"attributes": [{"id": 4295, "values": [{"dictionary_value_id": 1052, "value": "52"}]}]})
    assert check({"attributes": [{"id": 4295, "values": [{"dictionary_value_id": 1052, "value": ""}]}]})
    assert not check({"attributes": [{"id": 4295, "values": [{"dictionary_value_id": 1048, "value": "48"}]}]})
    assert not check({"attributes": []}) and not check({})


def test_take_units_never_splits_a_page():
    u = [[1, 2, 3], [4], [5, 6], [7]]
    assert scp.take_units(u, 10) == u and scp.take_units(u, 0) == []
    assert scp.take_units(u, 2) == [[4], [7]]           # the first page waits for a day with room
    assert scp.take_units(u, 4) == [[1, 2, 3], [4]]
    assert scp.flat(u[:2]) == [1, 2, 3, 4]


@pytest.fixture
def pushing(monkeypatch, tmp_path):
    monkeypatch.setattr(cm, "fetch_prices", lambda ids_, api_call=None: {
        o: {"price": "10", "currency_code": "USD", "vat": "0", "old_price": "15"} for o in ids_})
    box = {"sent": [], "fail": set(), "log": tmp_path / "push.jsonl"}

    def push_fn(item, checks, api_call=None):
        box["sent"].append(item)
        checks = [checks] if callable(checks) else checks
        back = {"images": item["images"], "attributes": item["attributes"]}
        ok = item["offer_id"] not in box["fail"] and all(c(back) for c in checks)
        return {"verified": ok, "status": "imported" if ok else "failed", "errors": []}
    box["push_fn"] = push_fn
    return box


def no_api(*a, **k):
    raise AssertionError("no Ozon call in tests")


def test_push_sends_the_chart_and_the_size_in_one_edit(units, pushing):
    got, _report, _skips = units
    urls = {r["file"]: PREFIX + "abc.jpg" for u in got for r in u if r["file"]}
    ok, failed, waited = scp.push_units(got, urls, BASE, no_api, budget=10, log_path=pushing["log"],
                                        push_fn=pushing["push_fn"])
    assert (ok, failed, waited) == (5, 0, 0)
    sent = {i["offer_id"]: i for i in pushing["sent"]}
    assert list(sent) == ["MS-T2-NAVY-L", "MS-T2-NAVY-M", "MS-T2-NAVY-XS", "MS-T9-RED-40", "HM-0123456789-L"]
    big = sent["MS-T2-NAVY-L"]
    assert big["images"] == ["https://ir.ozone.ru/a.jpg", PREFIX + "abc.jpg"]                # the chart last
    assert [a for a in big["attributes"] if a["id"] == 4295] == [
        {"id": 4295, "values": [{"dictionary_value_id": 1052, "value": "52"}]}]
    assert [a["id"] for a in big["attributes"]] == [9163, 4295, 10096, 9533]                 # nothing else touched
    assert big["price"] == "10" and big["old_price"] == "15" and big["name"] == "n"
    xs = sent["MS-T2-NAVY-XS"]                                                               # chart only
    assert xs["images"][-1] == PREFIX + "abc.jpg" and xs["attributes"] == RECORDS[0]["attributes"]
    only = sent["HM-0123456789-L"]                                                           # size only
    assert only["images"] == ["https://ir.ozone.ru/a.jpg"]
    assert [a["values"][0]["value"] for a in only["attributes"] if a["id"] == 4295] == ["50"]
    log = [json.loads(line) for line in pushing["log"].read_text(encoding="utf-8").splitlines()]
    assert [(e["offer_id"], e.get("ru_before"), e.get("ru_after"), e["verified"]) for e in log][:2] == [
        ("MS-T2-NAVY-L", 48, 52, True), ("MS-T2-NAVY-M", 46, 48, True)]
    assert log[0]["images_sent"] == big["images"] and log[0]["ru_size"] == "L" and log[0]["page"] == 100
    assert log[4]["url"] is None and "ru_after" not in log[2]
    assert rr.pushed_changes(pushing["log"]) == {"MS-T2-NAVY-L": 52, "MS-T2-NAVY-M": 48, "HM-0123456789-L": 50}
    assert scp.pushed_before(pushing["log"]) >= {("MS-T2-NAVY-XS", PREFIX + "abc.jpg")}
    assert set(scp.last_chart_pushes(pushing["log"])) == {"MS-T2-NAVY-L", "MS-T2-NAVY-M", "MS-T2-NAVY-XS",
                                                          "MS-T9-RED-40"}


def test_when_a_size_edit_fails_the_rest_of_that_colours_sizes_wait(units, pushing, capsys):
    """L 48 -> 52 failed: M 46 -> 48 would now sit next to an L that still says 48."""
    got, _report, _skips = units
    pushing["fail"] = {"MS-T2-NAVY-L"}
    urls = {r["file"]: PREFIX + "abc.jpg" for u in got for r in u if r["file"]}
    ok, failed, waited = scp.push_units(got, urls, BASE, no_api, budget=10, log_path=pushing["log"],
                                        push_fn=pushing["push_fn"])
    assert (ok, failed, waited) == (3, 1, 1)
    assert [i["offer_id"] for i in pushing["sent"]] == ["MS-T2-NAVY-L", "MS-T2-NAVY-XS", "MS-T9-RED-40",
                                                        "HM-0123456789-L"]
    assert "WAIT MS-T2-NAVY-M" in capsys.readouterr().out
    assert rr.pushed_changes(pushing["log"]) == {"HM-0123456789-L": 50}


def test_push_takes_whole_pages_inside_the_budget_and_reports_a_missing_price(units, pushing, monkeypatch):
    got, _report, _skips = units
    urls = {r["file"]: PREFIX + "abc.jpg" for u in got for r in u if r["file"]}
    assert scp.push_units(got, urls, BASE, no_api, budget=2, log_path=pushing["log"],
                          push_fn=pushing["push_fn"]) == (2, 0, 0)
    assert [i["offer_id"] for i in pushing["sent"]] == ["MS-T9-RED-40", "HM-0123456789-L"]   # the 3-listing page waits
    monkeypatch.setattr(cm, "fetch_prices", lambda ids_, api_call=None: {})
    assert scp.push_units(got[2:], urls, BASE, no_api, budget=5, log_path=pushing["log"],
                          push_fn=pushing["push_fn"]) == (0, 1, 0)
    last = json.loads(pushing["log"].read_text(encoding="utf-8").splitlines()[-1])
    assert last["errors"] == ["no live price"] and last["verified"] is False


def test_the_edit_plan_file_lists_every_edit_in_push_order(units, tmp_path):
    got, _report, _skips = units
    scp.write_edit_plan(got, tmp_path / "plan.csv")
    lines = (tmp_path / "plan.csv").read_text(encoding="utf-8-sig").splitlines()
    assert lines[0] == "page_no,ozon_page,offer_id,chart,replaces_old_chart,brand_size,ru_size_now,ru_size_new"
    assert lines[1] == "1,100,MS-T2-NAVY-L,ms_men_t_shirt,,L,48,52"
    assert lines[3] == "1,100,MS-T2-NAVY-XS,ms_men_t_shirt,,,," and lines[5] == "3,500,HM-0123456789-L,,,L,48,50"
    scp.write_offers_csv(scp.flat(got), tmp_path / "offers.csv")
    assert len((tmp_path / "offers.csv").read_text(encoding="utf-8").splitlines()) == 1 + 4   # rows with a chart


# --- the go-live guard --------------------------------------------------------------------------------------

def test_a_rollout_is_refused_until_new_listings_follow_the_rules(monkeypatch, capsys):
    import media_storage
    assert rr.NEW_PRODUCTS_LIVE is False
    monkeypatch.setattr(media_storage, "require_yandex", lambda: pytest.fail("nothing may be read or sent"))
    assert scp.main(["--apply", "--limit", "50"]) == 2
    assert "NEW_PRODUCTS_LIVE is False" in capsys.readouterr().out
    # the one-page test too: it changes live Russian sizes, so it waits for the same switch
    assert scp.main(["--apply", "--offer-id", "MS-T2-NAVY-M"]) == 2
    assert "nothing sent to Ozon" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        scp.main(["--apply", "--limit", "5", "--share", "95"])
    with pytest.raises(SystemExit):
        scp.main(["--share", "0"])
