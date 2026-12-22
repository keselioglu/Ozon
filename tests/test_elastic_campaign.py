"""Elastic Boosting campaign rule in the 05:00 price job (owner 2026-12-17, replacing the 2026-12-15 deep /
shallow rule): 2.4x / 2.3x / 2.2x cost by ladder step, capped by Ozon's 55% (deep) price, never under 2.2x,
never above the ladder price, never below the limit; entered when the price is at or under Ozon's shallow price;
price_verify.py checks every offer on Ozon. Offline."""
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

def test_rule_steps_deep_and_floor():
    """Owner 2026-12-17, cost 10: A deep above the step -> the step; B deep between 2.2x and the step -> deep;
    C deep under 2.2x -> 2.2x."""
    assert ec.rule(30.0, 10, 0) == ("step", 24.0)                      # A: 2.4x at step 0
    assert ec.rule(24.01, 10, 0) == ("step", 24.0)
    assert ec.rule(24.0, 10, 0) == ("deep", 24.0)                      # exactly 2.4x: deep (the same price)
    assert ec.rule(23.0, 10, 0) == ("deep", 23.0)                      # B
    assert ec.rule(22.0, 10, 0) == ("deep", 22.0)                      # exactly 2.2x: deep
    assert ec.rule(21.99, 10, 0) == ("floor", 22.0)                    # C: never under 2.2x
    assert ec.rule(30.0, 10, 1) == ("step", 23.0)                      # 7 unsold days: 2.3x
    assert ec.rule(23.5, 10, 1) == ("step", 23.0)
    assert ec.rule(22.5, 10, 1) == ("deep", 22.5)
    for stage in (2, 3):                                               # 14 unsold days: 2.2x, stays
        assert ec.rule(30.0, 10, stage) == ("step", 22.0)
        assert ec.rule(21.0, 10, stage) == ("floor", 22.0)
    assert ec.rule(None, 10, 0) == ("none", None) and ec.rule(30.0, None, 0) == ("none", None)
    assert [ec.step_multiple(s) for s in (0, 1, 2, 3, 9, -1, "x")] == [2.4, 2.3, 2.2, 2.2, 2.2, 2.4, 2.4]


def test_final_price_kinds():
    """cost 10, limit 20.84, ladder 40 (4x)."""
    rec = {"deep": 30.0, "shallow": 35.0}
    assert ec.final_price(40.0, rec, 10, 20.84) == ("step", 24.0, 24.0)
    assert ec.final_price(40.0, rec, 10, 20.84, 1) == ("step", 23.0, 23.0)
    assert ec.final_price(40.0, rec, 10, 20.84, 3) == ("step", 22.0, 22.0)
    assert ec.final_price(40.0, {"deep": 23.0, "shallow": 30.0}, 10, 20.84) == ("deep", 23.0, 23.0)
    # C: 2.2x above deep, still in Ozon's range (<= shallow) -> entered; above shallow -> priced, not entered
    assert ec.final_price(40.0, {"deep": 18.0, "shallow": 25.0}, 10, 20.84) == ("floor", 22.0, 22.0)
    assert ec.final_price(40.0, {"deep": 18.0, "shallow": 21.0}, 10, 20.84) == ("floor", 22.0, None)
    # the Elastic price is never above the ladder price (cost rose since the first price was set)
    assert ec.final_price(23.5, rec, 10, 20.84) == ("own", 23.5, 23.5)
    assert ec.final_price(23.5, {"deep": 30.0, "shallow": 23.0}, 10, 20.84) == ("own", 23.5, None)
    assert ec.final_price(40.0, None, 10, 20.84) == ("not_eligible", 40.0, None)
    assert ec.final_price(40.0, {"deep": None, "shallow": 30.0}, 10, 20.84) == ("not_eligible", 40.0, None)
    assert ec.final_price(40.0, {"deep": 30.0}, 10, 20.84) == ("step", 24.0, 24.0)    # no shallow: deep is the top
    # never below the limit (cannot happen with 2.2x > cost / 0.48, but guarded)
    assert ec.final_price(40.0, {"deep": 20.0, "shallow": 30}, 8.0, 20.84)[1] == 20.84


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
    assert res["no_change_ids"] == [0, 100]                     # task #447: which products answered no changes


# --- the price job end to end -------------------------------------------------------------------------

PIDS = {"MS-A-1": 11, "MS-B-1": 12, "HM-1-S": 21, "HM1-2-M": 22, "1-HM-3-L": 23, "XX-9": 99}


def _with_campaign(monkeypatch, state, records, rejected=None, after=None, refuse_again=None):
    """after: the campaign as re-read after the push (task #414's follow-up); default = the records with every
    product the fake campaign update made active enrolled. refuse_again: offer_id -> Ozon's message for a
    SECOND price push of that offer (the follow-up's). state gets "sleeps" and "rereads"."""
    for item in state["live"]:
        item["product_id"] = PIDS[item["offer_id"]]
    monkeypatch.setattr(dpu, "read_elastic_campaign",
                        lambda: ({"id": 1977747, "title": "Elastic"}, records))
    sent, camp, active, pushed = [], [], set(), []
    state["sleeps"], state["rereads"] = [], []

    def fake_call(endpoint, payload=None):
        if endpoint == "/v1/product/import/prices":
            sent.extend(payload["prices"])
            res = []
            for u in payload["prices"]:
                again = u["offer_id"] in pushed
                pushed.append(u["offer_id"])
                if again and u["offer_id"] in (refuse_again or {}):
                    res.append({"offer_id": u["offer_id"], "updated": False,
                                "errors": [{"message": refuse_again[u["offer_id"]]}]})
                else:
                    res.append({"offer_id": u["offer_id"], "updated": True, "errors": []})
            return {"result": res}
        assert endpoint == "/v1/actions/products/update", endpoint
        camp.extend(payload["products"])
        rej = [{"product_id": p["product_id"], "reason": rejected[p["product_id"]]}
               for p in payload["products"] if p["product_id"] in (rejected or {})]
        ok = [p["product_id"] for p in payload["products"] if p["product_id"] not in (rejected or {})]
        active.update(ok)
        return {"active_product_ids": ok, "deactivated_product_ids": [], "rejected": rej, "warnings": []}

    def reread(campaign_id):
        state["rereads"].append(campaign_id)
        if after is not None:
            return after
        return {pid: {**r, "enrolled": bool(r.get("enrolled")) or pid in active} for pid, r in records.items()}
    monkeypatch.setattr(dpu, "call", fake_call)
    monkeypatch.setattr(dpu, "read_campaign_after_push", reread)
    monkeypatch.setattr(dpu, "_sleep", state["sleeps"].append)
    return sent, camp


def test_campaign_price_just_under_the_first_price_has_no_crossed_out_price(env, monkeypatch):
    """2026-12-16: Ozon refused 148 updates whose campaign price was under 5% below the crossed-out price.
    M&S cost $10 now. MS-A-1's first price was set when its cost was lower (24.50): Elastic 2.4x = 24.00 is 2%
    under it -> old_price 24.00, counted; MS-B-1 (first price 40.00) keeps 40.00."""
    tmp_path, state, _ = env
    today = dpu.date.today().isoformat()
    (tmp_path / dpu.LADDER_FILE).write_text(json.dumps({"MS-A-1": {
        "first_price": 24.5, "first_date": today, "stage": 0, "stage_since": today, "in_stock_days": 0,
        "counted_on": today, "brand": "M&S"}}), encoding="utf-8")
    records = {11: {"enrolled": True, "deep": 30.0, "shallow": 45.0},
               12: {"enrolled": True, "deep": 30.0, "shallow": 45.0}}
    sent, camp = _with_campaign(monkeypatch, state, records)
    assert _run(monkeypatch, "--apply") == 0
    price = {u["offer_id"]: u for u in sent}
    assert (price["MS-A-1"]["price"], price["MS-A-1"]["old_price"]) == ("24.00", "24.00")
    assert (price["MS-B-1"]["price"], price["MS-B-1"]["old_price"]) == ("24.00", "40.00")
    plan = json.loads((tmp_path / dpu.PLAN_FILE).read_text(encoding="utf-8"))
    assert plan["offers"]["MS-A-1"]["old_price"] == 24.0
    hist = [json.loads(x) for x in (tmp_path / dpu.HISTORY_FILE).read_text(encoding="utf-8").splitlines()]
    assert hist[-1]["by_brand"]["M&S"]["no_crossed_out"] == 1


def test_price_job_pushes_the_elastic_price(env, monkeypatch):
    """Owner 2026-12-17. M&S cost $10 (ladder 40.00, limit 20.84, 2.2x = 22.00, 2.4x = 24.00), H&M cost $20
    (ladder 80.00, limit 41.67, 2.2x = 44.00, 2.4x = 48.00)."""
    tmp_path, state, _ = env
    records = {11: {"enrolled": True, "deep": 30.0, "shallow": 35.0},      # A: deep 3x -> 2.4x = 24
               12: {"enrolled": False, "deep": 23.0, "shallow": 30.0},     # B: deep 2.3x -> 23
               21: {"enrolled": True, "deep": 40.0, "shallow": 50.0},      # C: deep 2x -> 2.2x = 44, in range
               22: {"enrolled": False, "deep": 40.0, "shallow": 43.0}}     # C: 44 above shallow 43 -> not entered
    sent, camp = _with_campaign(monkeypatch, state, records)
    assert _run(monkeypatch, "--apply") == 0
    price = {u["offer_id"]: u for u in sent}
    assert price["MS-A-1"]["price"] == "24.00" and price["MS-A-1"]["old_price"] == "40.00"
    assert price["MS-B-1"]["price"] == "23.00"
    assert price["HM-1-S"]["price"] == "44.00" and price["HM-1-S"]["min_price"] == "41.67"
    assert price["HM1-2-M"]["price"] == "44.00"
    assert price["1-HM-3-L"]["price"] == "80.00"                   # not in the campaign: ladder price
    assert {p["product_id"]: p["action_price"]["amount"] for p in camp} == {11: "24.00", 12: "23.00", 21: "44.00"}
    # the first price stays 4x, step 0
    lad = json.loads((tmp_path / dpu.LADDER_FILE).read_text(encoding="utf-8"))
    assert lad["MS-A-1"]["first_price"] == 40.0 and lad["MS-A-1"]["stage"] == 0
    plan = json.loads((tmp_path / dpu.PLAN_FILE).read_text(encoding="utf-8"))
    assert plan["campaign"]["id"] == 1977747
    assert plan["offers"]["MS-A-1"] == {"price": 24.0, "old_price": 40.0, "min_price": 20.84, "kind": "step",
                                        "product_id": 11, "stage": 0, "campaign": True}
    assert (plan["offers"]["HM1-2-M"]["kind"], plan["offers"]["HM1-2-M"]["campaign"]) == ("floor", None)
    assert plan["offers"]["1-HM-3-L"]["kind"] == "not_eligible" and plan["offers"]["1-HM-3-L"]["campaign"] is None
    assert plan["not_priced"] == {"XX-9": "not an M&S, H&M or Oysho offer"}
    rec = json.loads((tmp_path / dpu.HISTORY_FILE).read_text(encoding="utf-8").splitlines()[-1])
    assert rec["elastic_campaign"] == 1977747
    ms, hm = rec["by_brand"]["M&S"]["elastic"], rec["by_brand"]["H&M"]["elastic"]
    assert (ms["step"], ms["deep"], hm["floor"], hm["not_eligible"]) == (1, 1, 2, 1)
    assert ms["shallow"] == 0 and ms["none"] == 0                  # the old rule's keys stay, at 0
    assert hm["sent"] == 1 and ms["lowered"] == 2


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
    assert "Elastic Boosting campaign" in out and "step price 2.4x / 2.3x / 2.2x (55% boost)  1" in out
    assert "MS-A-1 [step]: cost $10.0 · step 0 · Ozon 55% price 25.00 · ladder 40.0 -> 24.0 · limit 20.84" in out


# --- task #414: the campaign follow-up after the push -----------------------------------------------------
# 2026-12-16: 59 planned products were not in the campaign at the price check: Ozon worked the range of
# products created that night out again from the price we pushed (deep 0.70x, shallow 0.88x our price).
# M&S cost $10: ladder 40.00, limit 20.84, Elastic 2.4x = 24.00, floor 2.2x = 22.00. H&M cost $20: ladder 80.00,
# limit 41.67, 2.4x = 48.00. IN_AT_25: Ozon's 55% price 25.00 -> the job prices MS-A-1 at 24.00.

IN_AT_25 = {11: {"enrolled": True, "deep": 25.0, "shallow": 30.0}}


def _plan_file(tmp_path):
    return json.loads((tmp_path / dpu.PLAN_FILE).read_text(encoding="utf-8"))


def _last_hist(tmp_path):
    return json.loads((tmp_path / dpu.HISTORY_FILE).read_text(encoding="utf-8").splitlines()[-1])


def test_followup_nothing_missing_changes_nothing(env, monkeypatch, capsys):
    tmp_path, state, _ = env
    sent, camp = _with_campaign(monkeypatch, state, IN_AT_25)
    assert _run(monkeypatch, "--apply") == 0
    assert state["sleeps"] == [dpu.CAMPAIGN_RECHECK_WAIT_S] and state["rereads"] == [1977747]
    assert len(camp) == 1 and len(sent) == 5                     # no second entry, no second price
    assert "campaign_followup" not in _plan_file(tmp_path)["offers"]["MS-A-1"]
    assert ("Campaign follow-up (campaign re-read after the push): all 1 planned product(s) are in the campaign."
            in capsys.readouterr().out)
    fu = _last_hist(tmp_path)["by_brand"]["M&S"]["elastic"]["followup"]
    assert fu == {"checked": 1, "not_in": 0, "re_entered": 0, "repriced": 0, "no_campaign_price": 0,
                  "not_offered": 0, "refused": 0, "not_taken": 0, "skipped_reason": None}


def test_followup_in_range_is_entered_again(env, monkeypatch, capsys):
    tmp_path, state, _ = env
    sent, camp = _with_campaign(monkeypatch, state, IN_AT_25,
                                after={11: {"enrolled": False, "deep": 25.0, "shallow": 30.0}})
    assert _run(monkeypatch, "--apply") == 0
    assert [(p["product_id"], p["action_price"]["amount"]) for p in camp] == [(11, "24.00"), (11, "24.00")]
    assert [u["offer_id"] for u in sent].count("MS-A-1") == 1      # price unchanged: not pushed again
    row = _plan_file(tmp_path)["offers"]["MS-A-1"]
    assert (row["price"], row["kind"], row["campaign"]) == (24.0, "step", True)
    assert row["campaign_followup"] == {"result": "re_entered", "price_before": 24.0, "deep": 25.0,
                                        "shallow": 30.0, "created_at": None}     # task #418: not in Ozon's answer
    out = capsys.readouterr().out
    assert ("Campaign follow-up (campaign re-read after the push): 1 planned product(s) not in the campaign - "
            "re-entered 1, repriced to Ozon's new range 0, price above Ozon's range now (not entered) 0, no longer "
            "offered 0, refused 0.") in out
    assert "  MS-A-1: 24.00 -> 24.00 [step] (Ozon range after the push: deep 25.00, shallow 30.00)" in out


def test_followup_range_moved_pushes_the_new_price_and_enters_it(env, monkeypatch):
    tmp_path, state, _ = env
    sent, camp = _with_campaign(monkeypatch, state, IN_AT_25,
                                after={11: {"enrolled": False, "deep": 18.0, "shallow": 22.0}})
    assert _run(monkeypatch, "--apply") == 0
    pushes = [u for u in sent if u["offer_id"] == "MS-A-1"]
    assert [u["price"] for u in pushes] == ["24.00", "22.00"]      # deep 18 < 2.2x cost -> 2.2x = 22 (= shallow)
    assert pushes[1] == {"offer_id": "MS-A-1", "price": "22.00", "old_price": "40.00", "min_price": "20.84",
                         "currency_code": "USD"}
    assert float(pushes[1]["price"]) >= float(pushes[1]["min_price"])
    assert camp[-1] == {"product_id": 11, "action_price": {"amount": "22.00", "currency": "USD"}}
    row = _plan_file(tmp_path)["offers"]["MS-A-1"]
    assert (row["price"], row["old_price"], row["min_price"], row["kind"], row["campaign"]) == (
        22.0, 40.0, 20.84, "floor", True)
    assert row["campaign_followup"]["result"] == "repriced" and row["campaign_followup"]["price_before"] == 24.0
    lad = json.loads((tmp_path / dpu.LADDER_FILE).read_text(encoding="utf-8"))
    assert lad["MS-A-1"]["first_price"] == 40.0 and lad["MS-A-1"]["stage"] == 0   # the ladder is untouched


def test_followup_range_moved_crossed_out_rule_applies(env, monkeypatch):
    """The follow-up price follows crossed_out(): first price 23.80 (set at a lower cost), first push 22.00
    (deep 18 -> 2.2x), after the push deep 22.90 -> 22.90, under 5% below 23.80 -> no crossed-out price."""
    tmp_path, state, _ = env
    today = dpu.date.today().isoformat()
    (tmp_path / dpu.LADDER_FILE).write_text(json.dumps({"MS-A-1": {
        "first_price": 23.8, "first_date": today, "stage": 0, "stage_since": today, "in_stock_days": 0,
        "counted_on": today, "brand": "M&S"}}), encoding="utf-8")
    sent, _ = _with_campaign(monkeypatch, state, {11: {"enrolled": True, "deep": 18.0, "shallow": 30.0}},
                             after={11: {"enrolled": False, "deep": 22.9, "shallow": 30.0}})
    assert _run(monkeypatch, "--apply") == 0
    pushes = [u for u in sent if u["offer_id"] == "MS-A-1"]
    assert [(u["price"], u["old_price"]) for u in pushes] == [("22.00", "23.80"), ("22.90", "22.90")]
    assert _plan_file(tmp_path)["offers"]["MS-A-1"]["old_price"] == 22.9


def test_followup_price_above_the_range_pushes_2_2x_not_entered(env, monkeypatch):
    """Ozon's range fell under 2.2x cost after the push (deep 15, shallow 20): the price goes to 2.2x = 22.00,
    above shallow, so it is not entered (owner's C: never under 2.2x)."""
    tmp_path, state, _ = env
    sent, camp = _with_campaign(monkeypatch, state, IN_AT_25,
                                after={11: {"enrolled": False, "deep": 15.0, "shallow": 20.0}})
    assert _run(monkeypatch, "--apply") == 0
    assert [u for u in sent if u["offer_id"] == "MS-A-1"][-1]["price"] == "22.00"
    assert len(camp) == 1                                          # not entered again
    row = _plan_file(tmp_path)["offers"]["MS-A-1"]
    assert (row["price"], row["old_price"], row["kind"], row["campaign"]) == (22.0, 40.0, "floor", None)
    assert row["campaign_followup"] == {"result": "no_campaign_price", "price_before": 24.0, "deep": 15.0,
                                        "shallow": 20.0, "created_at": None}


def test_followup_not_offered_any_more_pushes_the_ladder_price(env, monkeypatch):
    tmp_path, state, _ = env
    sent, camp = _with_campaign(monkeypatch, state, IN_AT_25, after={})
    assert _run(monkeypatch, "--apply") == 0
    assert [u for u in sent if u["offer_id"] == "MS-A-1"][-1]["price"] == "40.00"
    row = _plan_file(tmp_path)["offers"]["MS-A-1"]
    assert (row["price"], row["kind"], row["campaign"]) == (40.0, "not_eligible", None)
    assert row["campaign_followup"] == {"result": "not_offered", "price_before": 24.0, "deep": None,
                                        "shallow": None, "created_at": None}


def test_followup_refused_price_keeps_the_first_price(env, monkeypatch, capsys):
    tmp_path, state, _ = env
    sent, camp = _with_campaign(monkeypatch, state, IN_AT_25,
                                after={11: {"enrolled": False, "deep": 18.0, "shallow": 22.0}},
                                refuse_again={"MS-A-1": "price is locked"})
    assert _run(monkeypatch, "--apply") == 0
    assert [u["price"] for u in sent if u["offer_id"] == "MS-A-1"] == ["24.00", "22.00"]
    assert len(camp) == 1                                          # no campaign entry at the refused price
    row = _plan_file(tmp_path)["offers"]["MS-A-1"]
    assert (row["price"], row["kind"], row["campaign"]) == (24.0, "step", True)
    assert row["campaign_followup"]["result"] == "refused"
    assert row["campaign_followup"]["error"] == "price is locked"
    assert "MS-A-1" not in _plan_file(tmp_path)["not_priced"]    # the first push was accepted
    out = capsys.readouterr().out
    assert "refused 1." in out and "price push refused: price is locked" in out


def test_followup_skipped_when_too_many_are_out(env, monkeypatch, capsys):
    """More than max(FOLLOWUP_MIN, 5%) out -> a bad read or a slow Ozon: nothing re-pushed."""
    tmp_path, state, _ = env
    monkeypatch.setattr(dpu, "FOLLOWUP_MIN", 1)
    records = {11: {"enrolled": True, "deep": 25.0, "shallow": 30.0},
               12: {"enrolled": True, "deep": 22.0, "shallow": 30.0},
               21: {"enrolled": True, "deep": 50.0, "shallow": 70.0}}
    sent, camp = _with_campaign(monkeypatch, state, records,
                                after={pid: {**r, "enrolled": False} for pid, r in records.items()})
    assert _run(monkeypatch, "--apply") == 0
    assert len(sent) == 5 and len(camp) == 3                       # only the first push and entries
    out = capsys.readouterr().out
    assert ("Campaign follow-up skipped: 3 of 3 planned product(s) not in the campaign - more than 5%, Ozon may "
            "still be applying; price_verify.py reports them") in out
    plan = _plan_file(tmp_path)
    assert not any("campaign_followup" in r for r in plan["offers"].values())
    assert plan["offers"]["MS-A-1"]["price"] == 24.0
    rec = _last_hist(tmp_path)
    assert rec["elastic_followup"]["not_in"] == 3 and rec["elastic_followup"]["re_entered"] == 0
    assert rec["elastic_followup"]["skipped_reason"].startswith("3 of 3 planned product(s)")
    assert rec["by_brand"]["H&M"]["elastic"]["followup"]["not_in"] == 1


def test_followup_guard_boundary_with_the_real_limits(monkeypatch):
    """1,000 planned in: 50 out -> handled (max(50, 5% = 50)); 51 out -> skipped. Direct call, Ozon faked."""
    calls = []
    monkeypatch.setattr(dpu, "call", lambda ep, body=None: calls.append(ep) or {
        "active_product_ids": [], "deactivated_product_ids": [], "rejected": [], "warnings": []})
    for n_out, handled in ((50, True), (51, False)):
        calls.clear()
        offers = {f"MS-{i}-1": {"price": 24.0, "old_price": 40.0, "min_price": 20.84, "kind": "step",
                                "product_id": i, "campaign": True} for i in range(1, 1001)}
        plan = {"M&S": {"cres": {"sent": 1000}, "camp_inputs": {
            o: {"ladder": 40.0, "cost_usd": 10.0, "limit": 20.84, "first_price": 40.0} for o in offers}}}
        recs = {i: {"enrolled": i > n_out, "deep": 25.0, "shallow": 30.0} for i in range(1, 1001)}
        lines = []
        fu = dpu.campaign_followup({"id": 7}, plan, ["M&S"], offers, reader=lambda cid: recs,
                                   sleep=lambda s: None, log=lines.append)
        assert fu["M&S"]["not_in"] == n_out
        assert fu["M&S"]["re_entered"] == (n_out if handled else 0)
        assert (fu["M&S"]["skipped_reason"] is None) == handled
        assert bool(calls) == handled                              # the campaign entry only when handled


def test_followup_reread_error_is_one_line(env, monkeypatch, capsys):
    tmp_path, state, _ = env
    _with_campaign(monkeypatch, state, IN_AT_25)

    def boom(campaign_id):
        raise RuntimeError("Elastic Boosting campaign 1977747: incomplete list\n(read 1 of 5)")
    monkeypatch.setattr(dpu, "read_campaign_after_push", boom)
    assert _run(monkeypatch, "--apply") == 0
    out = capsys.readouterr().out
    assert "Traceback" not in out
    line = [ln for ln in out.splitlines() if ln.startswith("Campaign follow-up: could not re-read")]
    assert line == ["Campaign follow-up: could not re-read the campaign (RuntimeError: Elastic Boosting campaign "
                    "1977747: incomplete list (read 1 of 5)) - price_verify.py will report what is missing"]
    plan = _plan_file(tmp_path)
    assert plan["offers"]["MS-A-1"]["price"] == 24.0 and "campaign_followup" not in plan["offers"]["MS-A-1"]
    assert _last_hist(tmp_path)["elastic_followup"]["skipped_reason"].startswith("could not re-read")


def test_followup_history_keys_and_older_keys_kept(env, monkeypatch):
    tmp_path, state, _ = env
    records = {11: {"enrolled": True, "deep": 25.0, "shallow": 30.0},      # step 24, re-entered
               12: {"enrolled": True, "deep": 23.0, "shallow": 30.0},      # deep 23, repriced 23 -> 22.50
               21: {"enrolled": True, "deep": 50.0, "shallow": 70.0},      # step 48, not offered any more
               22: {"enrolled": True, "deep": 100.0, "shallow": 120.0}}    # step 48, still in
    after = {11: {"enrolled": False, "deep": 25.0, "shallow": 30.0},
             12: {"enrolled": False, "deep": 22.5, "shallow": 28.0},
             22: {"enrolled": True, "deep": 100.0, "shallow": 120.0}}
    _with_campaign(monkeypatch, state, records, after=after)
    assert _run(monkeypatch, "--apply") == 0
    rec = _last_hist(tmp_path)
    ms, hm = rec["by_brand"]["M&S"]["elastic"], rec["by_brand"]["H&M"]["elastic"]
    assert ms["followup"] == {"checked": 2, "not_in": 2, "re_entered": 1, "repriced": 1, "no_campaign_price": 0,
                              "not_offered": 0, "refused": 0, "not_taken": 0, "skipped_reason": None}
    assert hm["followup"] == {"checked": 2, "not_in": 1, "re_entered": 0, "repriced": 0, "no_campaign_price": 0,
                              "not_offered": 1, "refused": 0, "not_taken": 0, "skipped_reason": None}
    assert rec["elastic_followup"] == {"checked": 4, "not_in": 3, "re_entered": 1, "repriced": 1,
                                       "no_campaign_price": 0, "not_offered": 1, "refused": 0,
                                       "not_taken": 0, "skipped_reason": None}
    # every older key is still there, the first push's counts unchanged
    for k in ("date", "finished_at", "usd_try", "fresh_share", "on_ladder", "needed_update", "pushed_ok",
              "push_failed", "price_changed_ok", "limit_changed_ok", "by_brand", "skipped_brands", "hm_pushed",
              "skipped_not_created", "elastic_campaign", "no_crossed_out"):
        assert k in rec, k
    assert rec["pushed_ok"] == 5 and ms["sent"] == 2 and hm["sent"] == 2 and ms["deep"] == 1 and ms["step"] == 1
    plan = _plan_file(tmp_path)
    assert plan["offers"]["MS-B-1"]["price"] == 22.5 and plan["offers"]["MS-B-1"]["kind"] == "deep"
    assert plan["offers"]["HM-1-S"]["campaign"] is None and plan["offers"]["HM-1-S"]["price"] == 80.0
    assert "campaign_followup" not in plan["offers"]["HM1-2-M"]


def test_no_campaign_no_followup(env, monkeypatch):
    """conftest's read_elastic_campaign stub: no campaign -> no wait, no re-read, elastic_followup null."""
    tmp_path, _, _ = env
    monkeypatch.setattr(dpu, "_sleep", lambda s: pytest.fail("no wait without a campaign"))
    monkeypatch.setattr(dpu, "read_campaign_after_push", lambda cid: pytest.fail("no re-read"))
    assert _run(monkeypatch, "--apply") == 0
    assert _last_hist(tmp_path)["elastic_followup"] is None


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


def test_verify_campaign_missing_detail_carries_the_followup():
    """Task #414: a missing product the price job's follow-up handled says what it found and did."""
    plan = _plan()
    plan["offers"]["A"].update(price=22.0, kind="shallow", campaign_followup={
        "result": "repriced", "price_before": 25.0, "deep": 18.0, "shallow": 22.0})
    probs, _ = pv.compare(plan, _oz(A={"price": 22.0, "old_price": 40.0, "min_price": 20.83, "product_id": 1}), {})
    assert probs["campaign_missing"]["A"] == ("product 1 not in the campaign (price 22.00); after the push: "
                                              "repriced 25.00 -> 22.00, Ozon range deep 18.00 / shallow 22.00")
    assert set(probs) == set(pv.PROBLEMS)
    plan["offers"]["A"]["campaign_followup"] = {"result": "re_entered", "price_before": 22.0, "deep": 22.0,
                                                "shallow": 30.0}
    plan["offers"]["A"]["price"] = 22.0
    probs, _ = pv.compare(plan, _oz(A={"price": 22.0, "old_price": 40.0, "min_price": 20.83, "product_id": 1}), {})
    assert probs["campaign_missing"]["A"].endswith("after the push: entered again at 22.00, Ozon range deep 22.00 "
                                                   "/ shallow 30.00")
    # without a follow-up note: the detail is exactly as before
    probs, _ = pv.compare(_plan(), _oz(), {})
    assert probs["campaign_missing"]["A"] == "product 1 not in the campaign (price 25.00)"


def test_verify_followup_text_cases():
    assert pv.followup_text(None, 10.0) == "" and pv.followup_text("x", 10.0) == ""
    assert pv.followup_text({"result": "refused", "price_before": 25.0, "deep": 18.0, "shallow": 22.0,
                             "error": "price is locked"}, 25.0) == (
        "after the push: follow-up price refused (price is locked), kept 25.00, Ozon range deep 18.00 / "
        "shallow 22.00")
    assert pv.followup_text({"result": "not_offered", "price_before": 25.0, "deep": None, "shallow": None},
                            40.0) == ("after the push: no longer offered, ladder price 25.00 -> 40.00, "
                                      "not in the campaign's lists")


# --- task #418: products created that night, whose range Ozon moves again after the follow-up's price -----
# 2026-12-17: the follow-up repriced 196 products to Ozon's shallow price; 43 of them, created that night, were
# above Ozon's range again at the 07:43 check (Ozon worked it out again from the new price). The next run
# fixes them (12-16's 59 were all in on 12-17), so they wait for one run; missing two checks in a row = problem.

def _followup_one():
    """Inputs of a direct campaign_followup call: MS-1-1 out of the campaign, range moved (repriced 25 -> 22)."""
    offers = {"MS-1-1": {"price": 25.0, "old_price": 40.0, "min_price": 20.84, "kind": "deep",
                         "product_id": 1, "campaign": True}}
    plan = {"M&S": {"cres": {"sent": 1}, "camp_inputs": {
        "MS-1-1": {"ladder": 40.0, "cost_usd": 10.0, "limit": 20.84, "first_price": 40.0}}}}
    recs = {1: {"enrolled": False, "deep": 18.0, "shallow": 22.0}}
    return offers, [], plan, recs


def test_followup_stores_created_at_from_the_reader(monkeypatch):
    def fake_call(ep, body=None):
        if ep == "/v1/product/import/prices":
            return {"result": [{"offer_id": u["offer_id"], "updated": True, "errors": []} for u in body["prices"]]}
        return {"active_product_ids": [1], "deactivated_product_ids": [], "rejected": [], "warnings": []}
    monkeypatch.setattr(dpu, "call", fake_call)
    offers, lines, plan, recs = _followup_one()
    reads = []
    fu = dpu.campaign_followup({"id": 7}, plan, ["M&S"], offers, reader=lambda cid: recs, sleep=lambda s: None,
                               log=lines.append, created_reader=lambda ids: reads.append(list(ids)) or {
                                   "MS-1-1": "2026-12-17T01:12:00Z"})
    assert reads == [["MS-1-1"]] and fu["M&S"]["repriced"] == 1
    assert offers["MS-1-1"]["campaign_followup"] == {"result": "repriced", "price_before": 25.0, "deep": 18.0,
                                                     "shallow": 22.0, "created_at": "2026-12-17T01:12:00Z"}
    # without a reader: the note is exactly as before (no created_at key)
    offers, lines, plan, recs = _followup_one()
    dpu.campaign_followup({"id": 7}, plan, ["M&S"], offers, reader=lambda cid: recs, sleep=lambda s: None,
                          log=lines.append)
    assert "created_at" not in offers["MS-1-1"]["campaign_followup"]


def test_followup_created_reader_error_is_one_line(monkeypatch):
    monkeypatch.setattr(dpu, "call", lambda ep, body=None: (
        {"result": [{"offer_id": u["offer_id"], "updated": True, "errors": []} for u in body["prices"]]}
        if ep == "/v1/product/import/prices" else
        {"active_product_ids": [1], "deactivated_product_ids": [], "rejected": [], "warnings": []}))
    offers, lines, plan, recs = _followup_one()

    def boom(ids):
        raise RuntimeError("HTTP 500\nboom")
    fu = dpu.campaign_followup({"id": 7}, plan, ["M&S"], offers, reader=lambda cid: recs, sleep=lambda s: None,
                               log=lines.append, created_reader=boom)
    assert fu["M&S"]["repriced"] == 1 and offers["MS-1-1"]["price"] == 22.0
    assert offers["MS-1-1"]["campaign_followup"]["created_at"] is None
    bad = [ln for ln in lines if "creation dates" in ln]
    assert bad == ["Campaign follow-up: could not read creation dates (RuntimeError: HTTP 500 boom) - "
                   "price_verify.py treats these products as not new"]


def test_price_job_passes_the_created_reader(env, monkeypatch):
    """main() reads the handled offers' created_at with fetch_created_dates (the env's fake)."""
    tmp_path, state, _ = env
    state["created"]["MS-A-1"] = "2026-12-17T02:00:00Z"
    _with_campaign(monkeypatch, state, IN_AT_25, after={11: {"enrolled": False, "deep": 18.0, "shallow": 22.0}})
    assert _run(monkeypatch, "--apply") == 0
    assert ["MS-A-1"] in state["created_reads"]
    assert _plan_file(tmp_path)["offers"]["MS-A-1"]["campaign_followup"]["created_at"] == "2026-12-17T02:00:00Z"


def _now():
    from datetime import datetime, timezone
    return datetime(2026, 12, 17, 4, 43, tzinfo=timezone.utc)        # 07:43 Istanbul


def _pending_plan(created, result="repriced"):
    plan = _plan()
    plan["offers"]["A"].update(price=22.0, kind="shallow", campaign_followup={
        "result": result, "price_before": 25.0, "deep": 18.0, "shallow": 22.0, "created_at": created})
    return plan


A22 = {"price": 22.0, "old_price": 40.0, "min_price": 20.83, "product_id": 1}


def test_verify_new_followed_up_product_waits_for_ozon():
    probs, info = pv.compare(_pending_plan("2026-12-17T00:43:00Z"), _oz(A=A22), {}, now=_now())
    assert "A" not in probs["campaign_missing"] and set(info["pending_new"]) == {"A"}
    assert info["pending_new"]["A"].startswith("product 1 not in the campaign (price 22.00); after the push: "
                                               "repriced 25.00 -> 22.00, Ozon range deep 18.00 / shallow 22.00; "
                                               "created 2026-12-17 ")
    assert info["pending_new"]["A"].endswith(" - Ozon still works its range out from each new price; the next "
                                             "price run prices it on the settled range")
    assert set(probs) == set(pv.PROBLEMS)
    _, info = pv.compare(_pending_plan("2026-12-17T00:43:00Z", "re_entered"), _oz(A=A22), {}, now=_now())
    assert set(info["pending_new"]) == {"A"}


@pytest.mark.parametrize("created, result, earlier", [
    ("2026-12-15T12:43:00Z", "repriced", ()),            # 40 h before the check: not new
    ("2026-12-17T05:00:00Z", "repriced", ()),            # after the check (clock oddity): not new
    (None, "repriced", ()),                              # no created_at (old code, failed read)
    ("2026-12-17 03:00", "repriced", ()),                # no time zone: not trusted
    ("2026-12-17T00:43:00Z", "no_campaign_price", ()),   # the follow-up did not enter it
    ("2026-12-17T00:43:00Z", "refused", ()),
    ("2026-12-17T00:43:00Z", "repriced", ("A",)),        # missing yesterday too: a problem
])
def test_verify_other_missing_products_stay_problems(created, result, earlier):
    probs, info = pv.compare(_pending_plan(created, result), _oz(A=A22), {}, now=_now(),
                             earlier_missing=frozenset(earlier))
    assert "A" in probs["campaign_missing"] and not info["pending_new"]
    assert "created" not in probs["campaign_missing"]["A"]


def test_verify_without_followup_or_now_unchanged():
    probs, info = pv.compare(_plan(), _oz(), {}, now=_now())
    assert probs["campaign_missing"]["A"] == "product 1 not in the campaign (price 25.00)"
    probs, info = pv.compare(_pending_plan("2026-12-17T00:43:00Z"), _oz(A=A22), {})     # no now: not new
    assert "A" in probs["campaign_missing"] and info["pending_new"] == {}


def test_verify_pending_product_entered_at_a_reread_counts_in_campaign():
    reads = [(_oz(A=A22), {3: 20}), (_oz(A=A22), {1: 15, 3: 20})]
    waits = []
    plan = _pending_plan("2026-12-17T00:43:00Z")
    del plan["offers"]["C"]["campaign_rejected"]
    probs, info = pv.run(plan, lambda cid: reads.pop(0), wait_s=1, rechecks=3, sleep=waits.append,
                         log=lambda *a: None, now=_now())
    assert waits == [1] and info["pending_new"] == {} and not probs["campaign_missing"]
    assert info["in_campaign"] == 2


def test_verify_pending_product_still_out_after_rereads_stays_pending():
    plan = _pending_plan("2026-12-17T00:43:00Z")
    probs, info = pv.run(plan, lambda cid: (_oz(A=A22), {}), wait_s=1, rechecks=2, sleep=lambda s: None,
                         log=lambda *a: None, now=_now())
    assert set(info["pending_new"]) == {"A"} and not probs["campaign_missing"] and info["in_campaign"] == 0


def _today_plan(offers):
    return {"date": pv.date.today().isoformat(), "built_at": "x", "campaign": {"id": 7}, "offers": offers,
            "not_priced": {}}


def test_verify_main_reproduces_2026_12_17(tmp_path, monkeypatch, capsys):
    """43 repriced products created 03:05-06:30 local, check minutes later, none missing yesterday -> exit 0."""
    from datetime import datetime, timedelta
    monkeypatch.chdir(tmp_path)
    now = datetime.now().astimezone()
    offers, oz = {}, {}
    for i in range(43):
        created = (now - timedelta(minutes=60 + 5 * i)).isoformat()
        offers[f"MS-{i}-1"] = {"price": 22.0, "old_price": 40.0, "min_price": 20.83, "kind": "shallow",
                               "product_id": 100 + i, "campaign": True, "campaign_followup": {
                                   "result": "repriced", "price_before": 25.0, "deep": 18.0, "shallow": 22.0,
                                   "created_at": created}}
        oz[f"MS-{i}-1"] = {"price": 22.0, "old_price": 40.0, "min_price": 20.83, "product_id": 100 + i}
    offers["MS-OLD-1"] = {"price": 30.0, "old_price": 40.0, "min_price": 20.83, "kind": "shallow",
                          "product_id": 999, "campaign": True}
    oz["MS-OLD-1"] = {"price": 30.0, "old_price": 40.0, "min_price": 20.83, "product_id": 999}
    (tmp_path / "price_plan.json").write_text(json.dumps(_today_plan(offers)), encoding="utf-8")
    monkeypatch.setattr(pv, "read_ozon", lambda cid: (oz, {999: 55}))
    assert pv.main(["--no-wait"]) == 0
    out = capsys.readouterr().out
    assert ("Waiting for Ozon (not a problem today): 43 new product(s) created in the last 36 h, entered or "
            "repriced by the follow-up, whose range Ozon moved again - the next run handles them; missing again "
            "tomorrow = a problem:") in out
    assert ("Price check OK: all 44 priced offer(s) on Ozon as sent, 1 of 44 in the campaign, 43 new product(s) "
            "waiting for Ozon's range (next run), no forgotten offer") in out
    today = pv.date.today().isoformat()
    rec = json.loads((tmp_path / "price_verify_history.jsonl").read_text(encoding="utf-8"))
    assert rec["problems"] == 0 and rec["problem_campaign_missing"] == 0 and rec["campaign_pending_new"] == 43
    for k in ("date", "at", "priced", "checked", "gone", "campaign_planned", "campaign_in", "kinds", "not_priced",
              "not_priced_reasons", "problem_price", "problem_forgotten"):
        assert k in rec, k
    detail = json.loads((tmp_path / f"price_verify_{today}.json").read_text(encoding="utf-8"))
    assert len(detail["campaign_pending_new"]) == 43 and detail["problems"]["campaign_missing"] == {}
    lines, notes, problems = hv.check(hv.newest(str(tmp_path / "price_verify_history.jsonl"), today), today)
    assert not problems
    assert notes == ["43 new product(s) created in the last 36 h waiting for Ozon's campaign range (the follow-up "
                     "handled them; missing two runs in a row is a problem)"]
    assert hv.main(["--history", str(tmp_path / "price_verify_history.jsonl"), "--date", today]) == 0


def test_verify_main_missing_two_days_in_a_row_is_a_problem(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timedelta
    monkeypatch.chdir(tmp_path)
    now = datetime.now().astimezone()
    note = {"result": "repriced", "price_before": 25.0, "deep": 18.0, "shallow": 22.0,
            "created_at": (now - timedelta(hours=2)).isoformat()}
    offers = {o: {"price": 22.0, "old_price": 40.0, "min_price": 20.83, "kind": "shallow", "product_id": pid,
                  "campaign": True, "campaign_followup": dict(note)} for o, pid in (("A", 1), ("B", 2), ("C", 3))}
    oz = {o: {"price": 22.0, "old_price": 40.0, "min_price": 20.83, "product_id": pid}
          for o, pid in (("A", 1), ("B", 2), ("C", 3))}
    (tmp_path / "price_plan.json").write_text(json.dumps(_today_plan(offers)), encoding="utf-8")
    yesterday = (pv.date.today() - timedelta(days=1)).isoformat()
    (tmp_path / f"price_verify_{yesterday}.json").write_text(json.dumps({
        "problems": {"campaign_missing": {"A": "x"}}, "campaign_pending_new": {"B": "y"}}), encoding="utf-8")
    monkeypatch.setattr(pv, "read_ozon", lambda cid: (oz, {}))
    assert pv.main(["--no-wait"]) == 1
    rec = json.loads((tmp_path / "price_verify_history.jsonl").read_text(encoding="utf-8"))
    assert rec["problems"] == 2 and rec["problem_campaign_missing"] == 2 and rec["campaign_pending_new"] == 1
    out = capsys.readouterr().out
    assert "PROBLEM: 2 planned in the campaign but not in it:" in out


def test_earlier_missing_ids_unreadable_file_is_empty(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert pv.earlier_missing_ids("2026-12-16") == frozenset()
    (tmp_path / "price_verify_2026-12-16.json").write_text("{not json", encoding="utf-8")
    assert pv.earlier_missing_ids("2026-12-16") == frozenset()


def test_health_check_pending_only_passes_with_a_note(tmp_path):
    p = tmp_path / "h.jsonl"
    p.write_text(json.dumps({"date": "2026-12-18", "at": "2026-12-18T07:40:00", "problems": 0,
                             "problem_campaign_missing": 0, "campaign_pending_new": 43}) + "\n", encoding="utf-8")
    lines, notes, problems = hv.check(hv.newest(str(p), "2026-12-18"), "2026-12-18")
    assert not problems and any(n.startswith("43 new product(s) created in the last 36 h") for n in notes)
    assert hv.main(["--history", str(p), "--date", "2026-12-18"]) == 0
    # problems > 0 still fails, pending or not
    p.write_text(json.dumps({"date": "2026-12-18", "at": "2026-12-18T07:40:00", "problems": 2,
                             "problem_campaign_missing": 2, "campaign_pending_new": 5}) + "\n", encoding="utf-8")
    assert hv.main(["--history", str(p), "--date", "2026-12-18"]) == 1


# --- task #447: products Ozon does not take into the campaign ------------------------------------------

def _no_change_call(calls, no_change=(), active=()):
    """Fake Ozon: the campaign update answers "no changes" for no_change, active for active; price pushes ok."""
    def call(ep, body=None):
        calls.append((ep, body))
        if ep == "/v1/product/import/prices":
            return {"result": [{"offer_id": u["offer_id"], "updated": True, "errors": []} for u in body["prices"]]}
        ids = [p["product_id"] for p in body["products"]]
        return {"active_product_ids": [i for i in ids if i in active], "deactivated_product_ids": [],
                "rejected": [{"product_id": str(i), "reason": "Product update has no changes"}
                             for i in ids if i in no_change], "warnings": []}
    return call


def _nt_plan():
    """2026-12-21's shape: floor prices just under Ozon's shallow price, product 1 out after the push."""
    offers = {"MS-T53004439U-ECRU-48": {"price": 192.64, "old_price": 350.26, "min_price": 182.43, "kind": "floor",
                                        "product_id": 7404708658, "campaign": True},
              "MS-B-1": {"price": 24.0, "old_price": 40.0, "min_price": 20.84, "kind": "step", "product_id": 2,
                         "campaign": True},
              "MS-C-1": {"price": 24.0, "old_price": 40.0, "min_price": 20.84, "kind": "step", "product_id": 3,
                         "campaign": True}}
    plan = {"M&S": {"cres": {"sent": 3}, "camp_inputs": {
        "MS-T53004439U-ECRU-48": {"ladder": 350.26, "cost_usd": 87.564, "limit": 182.43, "first_price": 350.26},
        "MS-B-1": {"ladder": 40.0, "cost_usd": 10.0, "limit": 20.84, "first_price": 40.0},
        "MS-C-1": {"ladder": 40.0, "cost_usd": 10.0, "limit": 20.84, "first_price": 40.0}}}}
    recs = {7404708658: {"enrolled": False, "deep": 151.54, "shallow": 196.47, "quarantined": False},
            2: {"enrolled": False, "deep": 22.5, "shallow": 28.0},          # range moved: repriced to 22.50
            3: {"enrolled": False, "deep": 25.0, "shallow": 30.0}}          # same price, Ozon enters it
    return plan, offers, recs


def test_followup_no_changes_while_out_is_not_taken(monkeypatch):
    calls, lines = [], []
    monkeypatch.setattr(dpu, "call", _no_change_call(calls, no_change={7404708658, 2}, active={3}))
    plan, offers, recs = _nt_plan()
    fu = dpu.campaign_followup({"id": 7}, plan, ["M&S"], offers, reader=lambda cid: recs, sleep=lambda s: None,
                               log=lines.append)
    assert fu["M&S"]["not_taken"] == 1 and fu["M&S"]["re_entered"] == 1 and fu["M&S"]["repriced"] == 1
    row = offers["MS-T53004439U-ECRU-48"]
    assert (row["price"], row["kind"], row["campaign"]) == (192.64, "floor", True)     # price kept
    assert row["campaign_followup"]["result"] == "not_taken"
    nt = row["campaign_not_taken"]
    assert nt["reason"] == dpu.NOT_TAKEN_TEXT and nt["quarantined"] is False and nt["at"]
    assert "campaign_not_taken" not in offers["MS-B-1"]          # repriced: its price push changed the price
    assert offers["MS-B-1"]["campaign_followup"]["result"] == "repriced"
    assert "campaign_not_taken" not in offers["MS-C-1"]          # Ozon entered it
    text = "\n".join(lines)
    assert "refused 0, not taken by Ozon 1." in text
    assert ("Ozon did not take 1 product(s) into the campaign (answered no changes while not in it)" in text)
    assert ("  MS-T53004439U-ECRU-48: product 7404708658 at 192.64 (Ozon range after the push: deep 151.54, "
            "shallow 196.47)") in text
    tot = dpu.followup_totals(fu)
    assert tot["not_taken"] == 1


def test_followup_not_taken_names_a_price_review(monkeypatch):
    monkeypatch.setattr(dpu, "call", _no_change_call([], no_change={7404708658, 2, 3}))
    plan, offers, recs = _nt_plan()
    recs[7404708658]["quarantined"] = True
    dpu.campaign_followup({"id": 7}, plan, ["M&S"], offers, reader=lambda cid: recs, sleep=lambda s: None,
                          log=lambda *a: None)
    nt = offers["MS-T53004439U-ECRU-48"]["campaign_not_taken"]
    assert nt["quarantined"] is True and "price review" in nt["reason"]
    assert offers["MS-C-1"]["campaign_followup"]["result"] == "not_taken"


def test_followup_entry_rejected_is_not_not_taken(monkeypatch):
    def call(ep, body=None):
        return {"active_product_ids": [], "deactivated_product_ids": [], "warnings": [],
                "rejected": [{"product_id": p["product_id"], "reason": "too low"} for p in body["products"]]}
    monkeypatch.setattr(dpu, "call", call)
    plan, offers, recs = _nt_plan()
    fu = dpu.campaign_followup({"id": 7}, plan, ["M&S"], offers, reader=lambda cid: recs, sleep=lambda s: None,
                               log=lambda *a: None)
    assert fu["M&S"]["not_taken"] == 0
    assert offers["MS-T53004439U-ECRU-48"]["campaign_rejected"] == "too low"


def _nt_verify_plan():
    plan = _plan()
    plan["offers"]["A"].update(campaign_followup={"result": "not_taken", "price_before": 25.0, "deep": 20.0,
                                                  "shallow": 25.5, "created_at": "2026-12-14T02:00:00Z"},
                               campaign_not_taken={"reason": dpu.NOT_TAKEN_TEXT, "at": "2026-12-17T07:20:00+03:00",
                                                   "quarantined": False})
    return plan


def test_verify_not_taken_is_a_note_the_first_day():
    probs, info = pv.compare(_nt_verify_plan(), _oz(), {}, now=_now())
    assert "A" not in probs["campaign_missing"] and set(info["not_taken"]) == {"A"}
    assert info["not_taken"]["A"] == ("product 1 not in the campaign (price 25.00); after the push: entered again "
                                      "at 25.00, not taken, Ozon range deep "
                                      "20.00 / shallow 25.50; " + dpu.NOT_TAKEN_TEXT)
    assert info["pending_new"] == {}


def test_verify_not_taken_out_yesterday_too_is_a_problem():
    probs, info = pv.compare(_nt_verify_plan(), _oz(), {}, now=_now(), earlier_missing=frozenset({"A"}))
    assert "A" in probs["campaign_missing"] and info["not_taken"] == {}


def test_verify_unmarked_missing_stays_a_problem_and_entered_counts_in():
    probs, info = pv.compare(_plan(), _oz(), {}, now=_now())
    assert "A" in probs["campaign_missing"] and info["not_taken"] == {}
    reads = [(_oz(), {}), (_oz(), {1: 15})]
    probs, info = pv.run(_nt_verify_plan(), lambda cid: reads.pop(0), wait_s=1, rechecks=3, sleep=lambda s: None,
                         log=lambda *a: None, now=_now())
    assert info["not_taken"] == {} and not probs["campaign_missing"] and info["in_campaign"] == 1


def _nt_main(tmp_path, monkeypatch, yesterday_detail=None):
    from datetime import timedelta
    monkeypatch.chdir(tmp_path)
    offers = {"A": {"price": 25.0, "old_price": 40.0, "min_price": 20.83, "kind": "floor", "product_id": 1,
                    "campaign": True, "campaign_followup": {"result": "not_taken", "price_before": 25.0,
                                                           "deep": 20.0, "shallow": 25.5, "created_at": None},
                    "campaign_not_taken": {"reason": dpu.NOT_TAKEN_TEXT, "at": "x", "quarantined": False}},
              "B": {"price": 30.0, "old_price": 40.0, "min_price": 20.83, "kind": "deep", "product_id": 2,
                    "campaign": True}}
    oz = {"A": {"price": 25.0, "old_price": 40.0, "min_price": 20.83, "product_id": 1},
          "B": {"price": 30.0, "old_price": 40.0, "min_price": 20.83, "product_id": 2}}
    (tmp_path / "price_plan.json").write_text(json.dumps(_today_plan(offers)), encoding="utf-8")
    if yesterday_detail is not None:
        yesterday = (pv.date.today() - timedelta(days=1)).isoformat()
        (tmp_path / f"price_verify_{yesterday}.json").write_text(json.dumps(yesterday_detail), encoding="utf-8")
    monkeypatch.setattr(pv, "read_ozon", lambda cid: (oz, {2: 55}))
    return pv.main(["--no-wait"])


def test_verify_main_not_taken_note_and_health_check_passes(tmp_path, monkeypatch, capsys):
    assert _nt_main(tmp_path, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "Ozon did not take into the campaign (not a problem today): 1 product(s)" in out
    assert "1 product(s) Ozon did not take into the campaign (note)" in out
    today = pv.date.today().isoformat()
    rec = json.loads((tmp_path / "price_verify_history.jsonl").read_text(encoding="utf-8"))
    assert rec["problems"] == 0 and rec["campaign_not_taken"] == 1 and rec["campaign_pending_new"] == 0
    detail = json.loads((tmp_path / f"price_verify_{today}.json").read_text(encoding="utf-8"))
    assert set(detail["campaign_not_taken"]) == {"A"} and detail["problems"]["campaign_missing"] == {}
    assert "campaign_pending_new" in detail
    lines, notes, problems = hv.check(hv.newest(str(tmp_path / "price_verify_history.jsonl"), today), today)
    assert not problems and any(n.startswith("1 product(s) Ozon did not take into the campaign") for n in notes)
    assert hv.main(["--history", str(tmp_path / "price_verify_history.jsonl"), "--date", today]) == 0
    # tomorrow the same offer counts as out yesterday
    assert "A" in pv.earlier_missing_ids(today)


@pytest.mark.parametrize("yesterday", [{"problems": {"campaign_missing": {"A": "x"}}},
                                       {"campaign_not_taken": {"A": "x"}},
                                       {"campaign_pending_new": {"A": "x"}}])
def test_verify_main_not_taken_two_days_is_a_problem(tmp_path, monkeypatch, capsys, yesterday):
    assert _nt_main(tmp_path, monkeypatch, yesterday) == 1
    rec = json.loads((tmp_path / "price_verify_history.jsonl").read_text(encoding="utf-8"))
    assert rec["problem_campaign_missing"] == 1 and rec["campaign_not_taken"] == 0
    assert "PROBLEM: 1 planned in the campaign but not in it:" in capsys.readouterr().out
    today = pv.date.today().isoformat()
    assert hv.main(["--history", str(tmp_path / "price_verify_history.jsonl"), "--date", today]) == 1
