"""Task #407: daily lookalike colour merge (photo-checked). No Ozon or Claude call: both are faked."""
import json
import re
from types import SimpleNamespace

import pytest

import lookalike_merge as lm

FIX = json.loads((lm.HERE / "lookalike_fixtures.json").read_text(encoding="utf-8"))["pairs"]
CAT, TYPE = 200000933, 93244


def offer_id(code, colour, size):
    return f"HM-{code}{colour:03d}-{size}" if code.isdigit() else f"MS-{code}-C{colour}-{size}"


def page(code, pid0, colour, name, sizes=("S", "M"), created="2026-10-01", errors=()):
    key = (f"HM-{code}" if code.isdigit() else f"mands-{code}")
    recs, infos = {}, {}
    for i, size in enumerate(sizes):
        pid = pid0 + i
        oid = offer_id(code, colour % 1000, size)
        recs[pid] = {"id": pid, "offer_id": oid, "name": name, "description_category_id": CAT, "type_id": TYPE,
                     "primary_image": f"https://img/{code}/1.jpg", "images": [f"https://img/{code}/2.jpg"],
                     "attributes": [{"id": 8292, "values": [{"value": key}]},
                                    {"id": 10096, "values": [{"dictionary_value_id": colour, "value": f"c{colour}"}]},
                                    {"id": 4295, "values": [{"dictionary_value_id": 100 + i, "value": size}]},
                                    {"id": 31, "values": [{"value": "brand"}]}]}
        infos[pid] = {"id": pid, "offer_id": oid, "sku": pid * 10, "created_at": created,
                      "statuses": {"status_name": "Продаётся"}, "model_info": {"model_id": pid0, "count": len(sizes)},
                      "errors": [{"level": "ERROR_LEVEL_ERROR", "code": c} for c in errors]}
    return recs, infos


def fixture_catalog(pairs=FIX):
    """The 8 hand-checked name-alike pairs of 2026-12-15 as Ozon pages (a: 3 sizes, b: 2 sizes)."""
    recs, infos, n = {}, {}, 1000
    for k, p in enumerate(pairs):
        for j, (code, sizes) in enumerate(((p["a"], ("S", "M", "L")), (p["b"], ("S", "M")))):
            r, i = page(code, n, 61570 + 2 * k + j, f"Изделие {chr(1072 + k) * 3} женское", sizes)
            recs.update(r)
            infos.update(i)
            n += 100
    return recs, infos


def truth_judge(calls):
    """Stands in for Claude: the hand-checked answer for each fixture pair."""
    def j(ia, ib):
        calls.append((ia, ib))
        a, b = ia[0].split("/")[3], ib[0].split("/")[3]
        exp = next(p["expected"] for p in FIX if {p["a"], p["b"]} == {a, b})
        return {"verdict": exp, "same_design": exp == "yes", "confidence": "high", "reason": "test", "model": "m"}
    return j


class FakeOzon:
    def __init__(self, remaining=1000):
        self.calls, self.remaining = [], remaining

    def __call__(self, path, payload=None):
        self.calls.append((path, payload))
        if path == "/v1/description-category/attribute":
            return {"result": [{"id": 10096, "is_aspect": True}, {"id": 4295, "is_aspect": True}]}
        if path == "/v4/product/info/limit":
            return {"daily_update": {"limit": self.remaining, "usage": 0}}
        if path == "/v5/product/info/prices":
            return {"items": [{"offer_id": o, "price": {"price": "50", "old_price": "80", "currency_code": "USD",
                                                       "vat": "0"}} for o in payload["filter"]["offer_id"]]}
        if path == "/v3/product/import":
            return {"result": {"task_id": 77}}
        raise AssertionError(path)


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
    for n in ("LOG", "VERDICTS", "HISTORY"):
        monkeypatch.setattr(lm, n, tmp_path / getattr(lm, n).name)
    import fix_variant_conflicts as fvc
    monkeypatch.setattr(fvc.time, "sleep", lambda s: None)
    return tmp_path


def test_fixture_pairs_2_yes_6_no_and_dry_run_sends_nothing():
    oz, calls, out = FakeOzon(), [], []
    assert lm.run([], call=oz, judge_fn=truth_judge(calls), catalog=fixture_catalog(), today="2026-12-15",
                  out=out.append) == 0
    assert len(calls) == 8
    v = json.loads(lm.VERDICTS.read_text(encoding="utf-8"))
    assert sorted(x["verdict"] for x in v.values()) == ["no"] * 6 + ["yes"] * 2
    assert not any(p == "/v3/product/import" for p, _ in oz.calls)
    assert out[-1].startswith("Done (dry run). Lookalike merge 2026-12-15: candidates 8 pair(s), judged 8 (yes 2, no 6)")
    assert "would merge 2 page(s) (4 offer(s))" in out[-1]
    assert sum("https://www.ozon.ru/product/" in line for line in out) == 2


def test_verdicts_cached_pair_judged_once():
    calls = []
    for _ in range(2):
        lm.run([], call=FakeOzon(), judge_fn=truth_judge(calls), catalog=fixture_catalog(), today="2026-12-15",
               out=lambda s: 0)
    assert len(calls) == 8


def test_apply_changes_only_8292_and_logs_before():
    oz = FakeOzon()
    lm.run(["--apply"], call=oz, judge_fn=truth_judge([]), catalog=fixture_catalog(), today="2026-12-15",
           out=lambda s: 0)
    items = [it for path, p in oz.calls if path == "/v3/product/import" for it in p["items"]]
    assert {it["offer_id"].split("-")[1] for it in items} == {"T43004007J", "T07005250"}   # the smaller pages
    for it in items:
        key = next(a for a in it["attributes"] if a["id"] == 8292)["values"][0]["value"]
        assert key in ("mands-T41004007J", "mands-T07005251")
        assert it["old_price"] == "80"
    log = [json.loads(x) for x in lm.LOG.read_text(encoding="utf-8").splitlines()]
    merged = [e for e in log if e["action"] == "merged"]
    assert len(merged) == 4 and all(e["before"].startswith("mands-T") and e["set"] != e["before"] for e in merged)


def test_build_merge_item_asserts_only_8292(monkeypatch):
    recs, _ = page("T1000001", 1, 61570, "x")
    item = lm.build_merge_item(recs[1], {"price": "10", "currency_code": "USD", "vat": "0"}, "mands-T9")
    assert "old_price" not in item
    import fix_variant_conflicts as fvc
    monkeypatch.setattr(fvc, "make_item", lambda r, p, c, b: {**b(r, p), "name": "changed"})
    with pytest.raises(AssertionError):
        lm.build_merge_item(recs[1], {"price": "10", "currency_code": "USD", "vat": "0"}, "mands-T9")


def test_limits_pages_and_quota():
    big = [{"id": f"b{i}", "offers": [1]} for i in range(40)]
    small = [{"id": f"s{i}", "offers": [1, 2]} for i in range(40)]
    assert len(lm.choose_merges(list(zip(big, small)), 30, 1000)) == 30
    assert len(lm.choose_merges(list(zip(big, small)), 30, 7)) == 3
    assert lm.allowed_updates({"daily_update": {"limit": 1000, "usage": 500}}) == 100
    assert lm.allowed_updates({}) == 0


def test_quota_stops_merges():
    oz = FakeOzon(remaining=10)   # 20% = 2 offer updates: one 2-offer page fits
    lm.run(["--apply"], call=oz, judge_fn=truth_judge([]), catalog=fixture_catalog(), today="2026-12-15",
           out=lambda s: 0)
    items = [it for path, p in oz.calls if path == "/v3/product/import" for it in p["items"]]
    assert len(items) == 2


def test_rules_block_pairs():
    pa = next(iter(lm.build_pages(*page("T1000001", 1, 61570, "Топ")).values()))
    pb = next(iter(lm.build_pages(*page("T1000002", 100, 61571, "Топ", created="2026-05-01")).values()))
    assert "old" in lm.pair_problem(pa, pb)
    c = next(iter(lm.build_pages(*page("T1000003", 200, 61572, "Топ",
                                       errors=("SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT",))).values()))
    assert "ERROR" in lm.pair_problem(pa, c)
    d = next(iter(lm.build_pages(*page("T1000004", 300, 61570, "Топ")).values()))
    assert "same colour" in lm.pair_problem(pa, d)
    assert "families" in lm.pair_problem(pa, dict(pb, families=["SML"], old=pa["old"]))


def test_parse_verdict_needs_confident_yes():
    assert lm.parse_verdict('{"same_design": true, "confidence": "high", "reason": "r"}')["verdict"] == "yes"
    assert lm.parse_verdict('{"same_design": true, "confidence": "medium", "reason": "r"}')["verdict"] == "no"
    assert lm.parse_verdict("garbage")["verdict"] == "no"


def test_judge_sends_two_images_each():
    seen = {}

    class Msgs:
        def create(self, **kw):
            seen.update(kw)
            return SimpleNamespace(content=[SimpleNamespace(
                text='{"same_design": true, "confidence": "high", "reason": "x"}')])
    v = lm.judge(["a1", "a2", "a3"], ["b1", "b2"], client=SimpleNamespace(messages=Msgs()))
    imgs = [c for c in seen["messages"][0]["content"] if c["type"] == "image"]
    assert len(imgs) == 4 and v["verdict"] == "yes" and seen["model"] == "claude-haiku-5-5"
    assert seen["output_config"] == {"effort": "low"}


def test_refused_merge_is_reverted_next_day():
    lm.run(["--apply"], call=FakeOzon(), judge_fn=truth_judge([]), catalog=fixture_catalog(), today="2026-12-15",
           out=lambda s: 0)
    merged = [json.loads(x) for x in lm.LOG.read_text(encoding="utf-8").splitlines()]
    for e in merged:
        e["at"] = "2026-12-15T04:00:00+00:00"
    lm.LOG.write_text("".join(json.dumps(e) + "\n" for e in merged), encoding="utf-8")
    recs, infos = fixture_catalog()
    by_rec = {r["offer_id"]: r for r in recs.values()}
    by_info = {i["offer_id"]: i for i in infos.values()}
    for e in merged:   # Ozon took the new key for every moved offer...
        by_rec[e["offer_id"]]["attributes"] = [a if a["id"] != 8292 else {"id": 8292, "values": [{"value": e["set"]}]}
                                              for a in by_rec[e["offer_id"]]["attributes"]]
        by_info[e["offer_id"]]["model_info"] = by_info[e["target_offer_id"]]["model_info"]
    bad = next(e["offer_id"] for e in merged if "T43004007J" in e["offer_id"])   # ...but refused one with SPU
    by_info[bad]["errors"] = [{"level": "ERROR_LEVEL_ERROR", "code": "SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT"}]
    oz2, out = FakeOzon(), []
    lm.run(["--apply"], call=oz2, judge_fn=truth_judge([]), catalog=({}, {}), today="2026-12-16", out=out.append,
           read=lambda oids: (by_rec, by_info))
    items = [it for p, pl in oz2.calls if p == "/v3/product/import" for it in pl["items"]]
    assert {it["offer_id"] for it in items} == {e["offer_id"] for e in merged if "T43004007J" in e["offer_id"]}
    for it in items:
        assert next(a for a in it["attributes"] if a["id"] == 8292)["values"][0]["value"] == "mands-T43004007J"
    assert out[-1].endswith("refused 1, reverted 2.")
    v = json.loads(lm.VERDICTS.read_text(encoding="utf-8"))
    assert [x["verdict"] for x in v.values()].count("rejected") == 1
    acts = [json.loads(x)["action"] for x in lm.LOG.read_text(encoding="utf-8").splitlines()]
    assert acts.count("verified") == 2 and acts.count("reverted") == 2


def test_logged_offer_ids_for_merge_colour_pages():
    lm.write_log({"action": "merged", "offer_id": "MS-T1-X-S"})
    assert lm.logged_offer_ids() == {"MS-T1-X-S"}


def test_installer_xml_hidden_daily():
    import install_lookalike_task as it
    xml = it.build_task_xml(r"C:\r", "u", "apply", r"C:\py\pythonw.exe")
    assert "OzonSales_DailyLookalikeMerge" in xml and "hidden_launch.pyw" in xml
    assert 'run_lookalike_merge.bat" apply' in xml and "T05:45:00" in xml and "InteractiveToken" in xml


def test_health_checks_json_has_lookalike_checks():
    checks = {c["id"]: c for c in json.loads((lm.HERE / "health_checks.json").read_text(encoding="utf-8"))["checks"]}
    assert checks["job-lookalike-merge"]["task"] == "OzonSales_DailyLookalikeMerge"
    log = checks["log-lookalike-merge"]
    assert log["glob"] == "lookalike_merge_{date}.log"
    line = ("Done. Lookalike merge 2026-12-15: candidates 8 pair(s), judged 8 (yes 2, no 6), merged 2 page(s) "
            "(4 offer(s)), refused 0, reverted 0.")
    assert all(re.search(p, line + "\n[x] Finished with exit code 0\n", re.M) for p in log["must_match"])


def test_image_block_sends_a_downloaded_photo_inline():
    """2026-12-15: Anthropic timed out fetching Ozon's photo URLs, so real calls download them here."""
    import base64
    import lookalike_merge as lm
    block = lm._image_block("https://cdn.example/x.jpg", lambda u: (b"\xff\xd8abc", "image/jpeg"))
    assert block["source"] == {"type": "base64", "media_type": "image/jpeg",
                               "data": base64.b64encode(b"\xff\xd8abc").decode()}
