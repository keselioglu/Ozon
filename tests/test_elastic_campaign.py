"""Elastic Boosting campaign rule in the 05:00 price job (owner 2026-12-15): deep price if > 2.3x cost, else
shallow if > limit, never above the ladder price ("use own price"), never below the limit; the price job pushes
min(ladder, campaign) and enters the product; price_verify.py checks every offer on Ozon. Offline."""
import json

import pytest

# first: it stubs set_margin_floor_prices (untracked helper on the live PC) when missing, e.g. in a worktree
from test_daily_price_update_hm import HM_IDS, MS_IDS, OTHER_IDS, _run, env  # noqa: F401, I001
import daily_price_update as dpu  # noqa: E402
import elastic_campaign as ec  # noqa: E402
import health_price_verify_check as hv  # noqa: E402
import price_verify as pv  # noqa: E402


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(ec, "PAUSE_S", 0)


# --- the rule -----------------------------------------------------------------------------------------

def test_rule_deep_shallow_none():
    # cost 10, limit 20.83
    assert ec.rule(23.01, 30, 10, 20.83) == ("deep", 23.01)          # deep > 2.3x cost
    assert ec.rule(23.0, 30, 10, 20.83) == ("shallow", 30)            # exactly 2.3x is not "more than"
    assert ec.rule(22, 20.84, 10, 20.83) == ("shallow", 20.84)
    assert ec.rule(22, 20.83, 10, 20.83) == ("none", None)            # shallow must be over the limit
    assert ec.rule(None, None, 10, 20.83) == ("none", None)


def test_final_price_kinds():
    rec = {"deep": 25.0, "shallow": 30.0}
    assert ec.final_price(40.0, rec, 10, 20.83) == ("deep", 25.0, 25.0)
    assert ec.final_price(24.0, rec, 10, 20.83) == ("own", 24.0, 24.0)             # campaign above own price
    assert ec.final_price(40.0, {"deep": 22, "shallow": 30}, 10, 20.83) == ("shallow", 30.0, 30.0)
    assert ec.final_price(40.0, {"deep": 15, "shallow": 20}, 10, 20.83) == ("none", 40.0, None)
    assert ec.final_price(40.0, None, 10, 20.83) == ("not_eligible", 40.0, None)
    # never below the limit (cannot happen with the rule, but guarded)
    assert ec.final_price(40.0, {"deep": 20.0, "shallow": 21}, 8.0, 20.83)[1] >= 20.83


def test_amount_and_pick_campaign():
    assert ec.amount({"amount": "91.81", "currency": "USD"}) == 91.81 and ec.amount(5) == 5.0
    assert ec.amount({"amount": "0"}) is None and ec.amount(None) is None
    camps = [{"id": 1, "action_type": "STOCK_DISCOUNT", "participating_products_count": 99},
             {"id": 2, "action_type": "ELASTIC_BOOSTING", "participating_products_count": 10},
             {"id": 3, "action_type": "ELASTIC_BOOSTING", "participating_products_count": 500}]
    assert ec.pick_campaign(camps)["id"] == 3 and ec.pick_campaign(camps[:1]) is None


def _v2(pid, deep, shallow, action=0, boost=20):
    m = lambda v: {"amount": str(v), "currency": "USD"}  # noqa: E731
    return {"id": pid, "price_max_elastic": m(deep), "price_min_elastic": m(shallow), "action_price": m(action),
            "current_boost": boost, "is_quarantined": False}


def _pager(lists):
    """fake call over {path: [products]} with limit / last_id paging like Ozon's v2 lists."""
    calls = []

    def call(path, body):
        calls.append((path, dict(body)))
        rows = lists[path]
        start = 0
        if body.get("last_id"):
            start = [str(p["id"]) for p in rows].index(body["last_id"]) + 1
        batch = rows[start:start + body["limit"]]
        return {"products": batch, "total": len(rows),
                "last_id": str(batch[-1]["id"]) if batch and start + body["limit"] < len(rows) else ""}
    return call, calls


def test_read_campaign_pages_through_both_lists():
    enrolled = [_v2(i, 50, 60, action=55) for i in range(1, 251)]
    cands = [_v2(i, 40, 45) for i in range(1000, 1130)]
    call, calls = _pager({"/v2/actions/products": enrolled, "/v2/actions/candidates": cands})
    out = ec.read_campaign(call, 7)
    assert len(out) == 380 and out[1]["enrolled"] and not out[1000]["enrolled"]
    assert out[1]["deep"] == 50.0 and out[1]["shallow"] == 60.0 and out[1]["action_price"] == 55.0
    assert all(b["limit"] == 100 for _, b in calls)


def test_read_campaign_incomplete_raises():
    def call(path, body):
        return {"products": [_v2(1, 5, 6)], "total": 5, "last_id": ""}   # says 5, gives 1
    with pytest.raises(RuntimeError, match="incomplete"):
        ec.read_campaign(call, 7)


def test_push_batches_and_results():
    sent = []

    def call(path, body):
        assert path == "/v1/actions/products/update"
        sent.append(body)
        ids = [p["product_id"] for p in body["products"]]
        return {"active_product_ids": [str(i) for i in ids[1:-1]], "deactivated_product_ids": [str(ids[-1])],
                "rejected": [{"product_id": str(ids[0]), "reason": "Product update has no changes"}],
                "warnings": []}
    res = ec.push(call, 9, [(i, 10.5) for i in range(150)])
    assert len(sent) == 2 and len(sent[0]["products"]) == 100
    assert sent[0]["products"][0] == {"product_id": 0, "action_price": {"amount": "10.50", "currency": "USD"}}
    assert "stock" not in sent[0]["products"][0]
    assert res["sent"] == 150 and res["no_change"] == 2 and res["deactivated"] == 2 and res["rejected"] == {}
    assert res["deactivated_ids"] == [99, 149] and res["active"] == 146


# --- the price job end to end -------------------------------------------------------------------------

PIDS = {"MS-A-1": 11, "MS-B-1": 12, "HM-1-S": 21, "HM1-2-M": 22, "1-HM-3-L": 23, "XX-9": 99}


def _with_campaign(monkeypatch, state, records, rejected=None):
    for item in state["live"]:
        item["product_id"] = PIDS[item["offer_id"]]
    monkeypatch.setattr(dpu, "read_elastic_campaign",
                        lambda: ({"id": 1977747, "title": "Elastic"}, records))
    sent, camp = [], []

    def fake_call(endpoint, payload=None):
        if endpoint == "/v1/product/import/prices":
            sent.extend(payload["prices"])
            return {"result": [{"offer_id": u["offer_id"], "updated": True, "errors": []} for u in payload["prices"]]}
        assert endpoint == "/v1/actions/products/update", endpoint
        camp.extend(payload["products"])
        rej = [{"product_id": p["product_id"], "reason": rejected[p["product_id"]]}
               for p in payload["products"] if p["product_id"] in (rejected or {})]
        return {"active_product_ids": [p["product_id"] for p in payload["products"]
                                       if p["product_id"] not in (rejected or {})],
                "deactivated_product_ids": [], "rejected": rej, "warnings": []}
    monkeypatch.setattr(dpu, "call", fake_call)
    return sent, camp


def test_campaign_price_just_under_the_first_price_has_no_crossed_out_price(env, monkeypatch):
    """2026-12-16: Ozon refused 148 updates whose campaign price was under 5% below the crossed-out price.
    M&S cost $10: ladder 40.00; deep 39.00 (2.5% off) -> old_price 39.00, counted; deep 30.00 keeps 40.00."""
    tmp_path, state, _ = env
    records = {11: {"enrolled": True, "deep": 39.0, "shallow": 45.0},
               12: {"enrolled": True, "deep": 30.0, "shallow": 45.0}}
    sent, camp = _with_campaign(monkeypatch, state, records)
    assert _run(monkeypatch, "--apply") == 0
    price = {u["offer_id"]: u for u in sent}
    assert (price["MS-A-1"]["price"], price["MS-A-1"]["old_price"]) == ("39.00", "39.00")
    assert (price["MS-B-1"]["price"], price["MS-B-1"]["old_price"]) == ("30.00", "40.00")
    plan = json.loads((tmp_path / dpu.PLAN_FILE).read_text(encoding="utf-8"))
    assert plan["offers"]["MS-A-1"]["old_price"] == 39.0
    hist = [json.loads(x) for x in (tmp_path / dpu.HISTORY_FILE).read_text(encoding="utf-8").splitlines()]
    assert hist[-1]["by_brand"]["M&S"]["no_crossed_out"] == 1


def test_price_job_pushes_min_of_ladder_and_campaign(env, monkeypatch):
    """M&S cost $10 (ladder 40.00, limit 20.83), H&M cost $20 (ladder 80.00, limit 41.67)."""
    tmp_path, state, _ = env
    records = {11: {"enrolled": True, "deep": 25.0, "shallow": 30.0},      # deep 2.5x -> 25
               12: {"enrolled": False, "deep": 22.0, "shallow": 30.0},     # deep 2.2x -> shallow 30
               21: {"enrolled": True, "deep": 50.0, "shallow": 70.0},      # deep 2.5x -> 50
               22: {"enrolled": False, "deep": 100.0, "shallow": 120.0}}   # above ladder -> own 80
    sent, camp = _with_campaign(monkeypatch, state, records)
    assert _run(monkeypatch, "--apply") == 0
    price = {u["offer_id"]: u for u in sent}
    assert price["MS-A-1"]["price"] == "25.00" and price["MS-A-1"]["old_price"] == "40.00"
    assert price["MS-B-1"]["price"] == "30.00"
    assert price["HM-1-S"]["price"] == "50.00" and price["HM-1-S"]["min_price"] == "41.67"
    assert price["HM1-2-M"]["price"] == "80.00"                    # own price
    assert price["1-HM-3-L"]["price"] == "80.00"                   # not in the campaign: ladder price
    assert {p["product_id"]: p["action_price"]["amount"] for p in camp} == {
        11: "25.00", 12: "30.00", 21: "50.00", 22: "80.00"}
    # the ladder itself is unchanged: first price stays 4x, stage 0
    lad = json.loads((tmp_path / dpu.LADDER_FILE).read_text(encoding="utf-8"))
    assert lad["MS-A-1"]["first_price"] == 40.0 and lad["MS-A-1"]["stage"] == 0
    plan = json.loads((tmp_path / dpu.PLAN_FILE).read_text(encoding="utf-8"))
    assert plan["campaign"]["id"] == 1977747
    assert plan["offers"]["MS-A-1"] == {"price": 25.0, "old_price": 40.0, "min_price": 20.84, "kind": "deep",
                                        "product_id": 11, "campaign": True}
    assert plan["offers"]["1-HM-3-L"]["kind"] == "not_eligible" and plan["offers"]["1-HM-3-L"]["campaign"] is None
    assert plan["not_priced"] == {"XX-9": "not an M&S or H&M offer"}
    rec = json.loads((tmp_path / dpu.HISTORY_FILE).read_text(encoding="utf-8").splitlines()[-1])
    assert rec["elastic_campaign"] == 1977747
    assert rec["by_brand"]["M&S"]["elastic"]["deep"] == 1 and rec["by_brand"]["M&S"]["elastic"]["shallow"] == 1
    assert rec["by_brand"]["H&M"]["elastic"]["own"] == 1 and rec["by_brand"]["H&M"]["elastic"]["not_eligible"] == 1
    assert rec["by_brand"]["H&M"]["elastic"]["sent"] == 2


def test_rejected_campaign_price_is_in_the_plan(env, monkeypatch):
    tmp_path, state, _ = env
    records = {11: {"enrolled": False, "deep": 25.0, "shallow": 30.0}}
    _with_campaign(monkeypatch, state, records, rejected={11: "price is too low"})
    assert _run(monkeypatch, "--apply") == 0
    plan = json.loads((tmp_path / dpu.PLAN_FILE).read_text(encoding="utf-8"))
    assert plan["offers"]["MS-A-1"]["campaign_rejected"] == "price is too low"


def test_not_priced_reasons_no_cost_and_skipped_brand(env, monkeypatch):
    tmp_path, state, _ = env
    state["hm_costs"] = {"HM-1-S": (800.0, "u")}
    state["hm_fresh"] = {"HM-1-S"}
    _with_campaign(monkeypatch, state, {})
    assert _run(monkeypatch, "--apply") == 0
    plan = json.loads((tmp_path / dpu.PLAN_FILE).read_text(encoding="utf-8"))
    assert plan["not_priced"]["HM1-2-M"] == "no H&M cost" and plan["not_priced"]["1-HM-3-L"] == "no H&M cost"
    state["ms_fresh"] = set()                                   # M&S stale -> skipped, exit 3
    assert _run(monkeypatch, "--apply") == 3
    plan = json.loads((tmp_path / dpu.PLAN_FILE).read_text(encoding="utf-8"))
    assert plan["not_priced"]["MS-A-1"].startswith("M&S skipped today")


def test_campaign_read_failure_pushes_nothing(env, monkeypatch):
    _, state, sent = env

    def boom():
        raise RuntimeError("Elastic Boosting campaign 1: incomplete list")
    monkeypatch.setattr(dpu, "read_elastic_campaign", boom)
    with pytest.raises(RuntimeError):
        _run(monkeypatch, "--apply")
    assert sent == []


def test_dry_run_prints_the_campaign_plan(env, monkeypatch, capsys):
    _, state, sent = env
    _with_campaign(monkeypatch, state, {11: {"enrolled": True, "deep": 25.0, "shallow": 30.0}})
    assert _run(monkeypatch) == 0
    out = capsys.readouterr().out
    assert "Elastic Boosting campaign" in out and "deep price (55% boost)        1" in out
    assert "MS-A-1 [deep]: cost $10.0 · ladder 40.0 -> campaign 25.0" in out


# --- price_verify.py ----------------------------------------------------------------------------------

def _plan():
    return {"date": "2026-12-16", "built_at": "x", "campaign": {"id": 7},
            "offers": {"A": {"price": 25.0, "old_price": 40.0, "min_price": 20.83, "kind": "deep",
                             "product_id": 1, "campaign": True},
                       "B": {"price": 40.0, "old_price": 40.0, "min_price": 20.83, "kind": "not_eligible",
                             "product_id": 2, "campaign": None},
                       "C": {"price": 30.0, "old_price": 40.0, "min_price": 20.83, "kind": "shallow",
                             "product_id": 3, "campaign": True, "campaign_rejected": "too low"}},
            "not_priced": {"N": "no H&M cost"}}


def _oz(**kw):
    base = {"A": {"price": 25.0, "old_price": 40.0, "min_price": 20.83, "product_id": 1},
            "B": {"price": 40.0, "old_price": 0, "min_price": 20.83, "product_id": 2},   # no discount: 0 accepted
            "C": {"price": 30.0, "old_price": 40.0, "min_price": 20.83, "product_id": 3},
            "N": {"price": 9.0, "old_price": 0, "min_price": 1, "product_id": 9}}
    base.update(kw)
    return base


def test_verify_all_good_and_rejected_reported():
    probs, info = pv.compare(_plan(), _oz(), {1: 55})
    assert {k: len(v) for k, v in probs.items() if v} == {"campaign_rejected": 1}
    assert info["checked"] == 3 and info["in_campaign"] == 1 and info["boost_55"] == 1


def test_verify_finds_each_problem_type():
    oz = _oz(A={"price": 26.0, "old_price": 0, "min_price": 20.0, "product_id": 1},
             Z={"price": 1, "old_price": 0, "min_price": 1, "product_id": 50})
    probs, _ = pv.compare(_plan(), oz, {})
    assert set(probs["price"]) == {"A"} and set(probs["old_price"]) == {"A"} and set(probs["min_price"]) == {"A"}
    assert set(probs["campaign_missing"]) == {"A"} and set(probs["forgotten"]) == {"Z"}


def test_verify_offer_gone_since_the_run_is_not_a_problem():
    oz = _oz()
    del oz["B"]
    probs, info = pv.compare(_plan(), oz, {1: 30})
    assert info["gone"] == ["B"] and not any(probs[k] for k in probs if k != "campaign_rejected")


def test_verify_rereads_until_ozon_applied():
    reads = [(_oz(A={"price": 31.0, "old_price": 40.0, "min_price": 20.83, "product_id": 1}), {}),
             (_oz(), {1: 40})]
    waits = []
    probs, info = pv.run(_plan(), lambda cid: reads.pop(0), wait_s=1, rechecks=3, sleep=waits.append,
                         log=lambda *a: None)
    assert waits == [1] and not probs["price"] and not probs["campaign_missing"] and info["in_campaign"] == 1


def test_verify_main_writes_history_and_detail(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    plan = _plan()
    plan["date"] = pv.date.today().isoformat()
    del plan["offers"]["C"]["campaign_rejected"]
    (tmp_path / "price_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setattr(pv, "read_ozon", lambda cid: (_oz(), {1: 55, 3: 20}))
    assert pv.main(["--no-wait"]) == 0
    out = capsys.readouterr().out
    assert "Price check OK: all 3 priced offer(s) on Ozon as sent, 2 of 2 in the campaign" in out
    rec = json.loads((tmp_path / "price_verify_history.jsonl").read_text(encoding="utf-8"))
    assert rec["problems"] == 0 and rec["not_priced_reasons"] == {"no H&M cost": 1}
    lines, notes, problems = hv.check(hv.newest(str(tmp_path / "price_verify_history.jsonl"), plan["date"]),
                                      plan["date"])
    assert not problems and "1 no H&M cost" in notes[0]


def test_verify_main_old_plan_and_read_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    plan = _plan()
    (tmp_path / "price_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    assert pv.main(["--no-wait"]) == 2                               # plan is not today's
    plan["date"] = pv.date.today().isoformat()
    (tmp_path / "price_plan.json").write_text(json.dumps(plan), encoding="utf-8")

    def boom(cid):
        raise RuntimeError("HTTP 500")
    monkeypatch.setattr(pv, "read_ozon", boom)
    assert pv.main(["--no-wait"]) == 2
    assert "Traceback" not in capsys.readouterr().out


def test_health_check_fails_without_todays_line_or_on_problems(tmp_path):
    p = tmp_path / "h.jsonl"
    assert hv.check(hv.newest(str(p), "2026-12-16"), "2026-12-16")[2]
    p.write_text(json.dumps({"date": "2026-12-16", "at": "2026-12-16T05:40:00", "problems": 3,
                             "problem_price": 2, "problem_forgotten": 1}) + "\n", encoding="utf-8")
    probs = hv.check(hv.newest(str(p), "2026-12-16"), "2026-12-16")[2]
    assert len(probs) == 2 and "2 offer(s): price" in probs[0] and "forgotten" in probs[1]
    assert hv.main(["--history", str(p), "--date", "2026-12-16"]) == 1
