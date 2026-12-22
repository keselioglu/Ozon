"""Task #462: the 05:00 price job prices live Oysho offers (OYSH- / OYS-) exactly like H&M (ladder, Elastic
Boosting rule, campaign entry and follow-up), with the M&S freshness rule (a cost row dated today, >= 80%) and a
fresh clock for every new Oysho ladder entry; --exclude-oysho is the off switch. Also the Oysho cost loaders,
price_management's Oysho column, the app's helpers and the two health checks. Offline: every Ozon call and loader
is faked (the H&M tests' env)."""
import json
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

# first: it stubs set_margin_floor_prices (untracked helper on the live PC) when missing, e.g. in a worktree
from test_daily_price_update_hm import HM_IDS, MS_IDS, _live, _read_jsonl, _run, env  # noqa: F401, I001
import daily_price_update as dpu  # noqa: E402
import elastic_campaign as ec  # noqa: E402
import health_price_management_check as hpm  # noqa: E402
import health_price_verify_check as hv  # noqa: E402
import margin_pricing  # noqa: E402
import price_management as pm  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OY_COST_TRY = 1200.0     # $30 at 40 TRY -> first 120.00, limit 62.50, 2.2x 66.00, 2.3x 69.00, 2.4x 72.00
OY_IDS = ["OYSH-0123456789-S", "OYSH-0123456790-M"]
OY_OLD = ["OYSH-2013-XL", "OYS-598-M"]    # old hand-added offers: no cost row
PIDS = {"MS-A-1": 11, "MS-B-1": 12, "HM-1-S": 21, "HM1-2-M": 22, "1-HM-3-L": 23, "XX-9": 99,
        "OYSH-0123456789-S": 31, "OYSH-0123456790-M": 32, "OYSH-2013-XL": 33, "OYS-598-M": 34}


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(ec, "PAUSE_S", 0)


@pytest.fixture
def oenv(env, monkeypatch):
    tmp_path, state, sent = env
    state["oy_costs"] = {oid: (OY_COST_TRY, None) for oid in OY_IDS}
    state["oy_fresh"] = set(OY_IDS)
    state["live"] = state["live"] + _live(OY_IDS + OY_OLD)
    monkeypatch.setattr(margin_pricing, "load_oysho_costs", lambda: state["oy_costs"])
    monkeypatch.setattr(margin_pricing, "todays_oysho_cost_offer_ids", lambda: state["oy_fresh"])
    return tmp_path, state, sent


def _plan(tmp_path):
    return json.loads((tmp_path / dpu.PLAN_FILE).read_text(encoding="utf-8"))


def _ladder(tmp_path):
    return json.loads((tmp_path / dpu.LADDER_FILE).read_text(encoding="utf-8"))


def _with_campaign(monkeypatch, state, records, after=None):
    """Fake Elastic Boosting campaign: price pushes all accepted, every entry made active; after = the campaign
    as re-read after the push (default: the records with the entered products enrolled)."""
    for item in state["live"]:
        item["product_id"] = PIDS[item["offer_id"]]
    monkeypatch.setattr(dpu, "read_elastic_campaign", lambda: ({"id": 1977747, "title": "Elastic"}, records))
    sent, camp, active = [], [], set()

    def fake_call(endpoint, payload=None):
        if endpoint == "/v1/product/import/prices":
            sent.extend(payload["prices"])
            return {"result": [{"offer_id": u["offer_id"], "updated": True, "errors": []}
                               for u in payload["prices"]]}
        assert endpoint == "/v1/actions/products/update", endpoint
        camp.extend(payload["products"])
        ok = [p["product_id"] for p in payload["products"]]
        active.update(ok)
        return {"active_product_ids": ok, "deactivated_product_ids": [], "rejected": [], "warnings": []}

    def reread(campaign_id):
        if after is not None:
            return after
        return {pid: {**r, "enrolled": bool(r.get("enrolled")) or pid in active} for pid, r in records.items()}

    monkeypatch.setattr(dpu, "call", fake_call)
    monkeypatch.setattr(dpu, "read_campaign_after_push", reread)
    monkeypatch.setattr(dpu, "_sleep", lambda s: None)
    return sent, camp


# --- brand and loaders ----------------------------------------------------------------------------------

def test_brand_of_oysho_after_ms_and_hm():
    for oid in OY_IDS + OY_OLD + ["OYS-1", "OYSH-1"]:
        assert dpu.brand_of(oid) == "Oysho" and pm.brand_of(oid) == "Oysho"
    assert dpu.brand_of("OYSHO-1") is None and dpu.brand_of("OY-1") is None
    assert pm.brand_of("OYSHO-1") == "Other"
    assert dpu.brand_of("MS-A-1") == "M&S" and dpu.brand_of("HM-1-S") == "H&M"
    assert dpu.BRANDS == ("M&S", "H&M", "Oysho") and dpu.COST_LABEL["Oysho"] == "Oysho cost"
    assert pm.BRANDS == ("M&S", "H&M", "Oysho", "Other") and pm.LADDER_BRANDS == ("M&S", "H&M", "Oysho")


def test_load_oysho_costs_reads_cost_try_latest_wins(tmp_path):
    today = date.today().isoformat()
    path = tmp_path / "oysho_price_history.jsonl"
    path.write_text("\n".join([
        json.dumps({"date": "2026-12-20", "at": "2026-12-20T00:31:00", "offer_id": "OYSH-1-S", "cost_try": 999.0,
                    "brand": "Oysho"}),
        "not json",
        json.dumps({"date": today, "at": today + "T00:31:00", "offer_id": "OYSH-1-S", "cost_try": 1299.95,
                    "brand": "Oysho"}),
        json.dumps({"date": "2026-12-20", "offer_id": "OYSH-2-M", "price": 500}),     # no cost_try: price
        json.dumps({"date": today, "offer_id": "OYSH-3-L", "cost_try": "bad"}),
        json.dumps({"date": today, "cost_try": 5}),                                   # no offer_id
        "",
    ]) + "\n", encoding="utf-8")
    costs = margin_pricing._real_load_oysho_costs(str(path))
    assert costs == {"OYSH-1-S": (1299.95, None), "OYSH-2-M": (500.0, None)}
    assert margin_pricing._real_todays_oysho_cost_offer_ids(str(path), today) == {"OYSH-1-S", "OYSH-3-L"}
    assert margin_pricing._real_load_oysho_costs(str(tmp_path / "missing.jsonl")) == {}
    assert margin_pricing._real_todays_oysho_cost_offer_ids(str(tmp_path / "missing.jsonl")) == set()
    assert margin_pricing.OYSHO_PRICE_HISTORY_FILE == "oysho_price_history.jsonl"


def test_conftest_stubs_the_oysho_loaders():
    assert margin_pricing.load_oysho_costs() == {} and margin_pricing.todays_oysho_cost_offer_ids() == set()


# --- the price job --------------------------------------------------------------------------------------

def test_dry_run_lists_an_oysho_plan_at_4x(oenv, monkeypatch, capsys):
    tmp_path, state, sent = oenv
    assert _run(monkeypatch) == 0
    assert sent == []
    out = capsys.readouterr().out
    assert "2 offer_id(s) with a known Oysho cost; 2 captured today." in out
    assert "4 live Oysho product(s)." in out
    assert "Products with today's Oysho cost: 100% (need >= 80%)" in out
    assert "== Oysho ==" in out
    assert ("OYSH-0123456789-S [new]: Oysho cost 1200.00 TRY = $30.0 · price 10.0 -> 120.0 · min_price 62.50"
            in out)
    assert "skipped: 2 no Oysho cost, 0 non-USD" in out
    assert not (tmp_path / dpu.HISTORY_FILE).exists() and not (tmp_path / dpu.LADDER_FILE).exists()


def test_apply_pushes_oysho_plan_and_history(oenv, monkeypatch):
    tmp_path, state, sent = oenv
    assert _run(monkeypatch, "--apply") == 0
    by_oid = {u["offer_id"]: u for u in sent}
    for oid in OY_IDS:
        assert by_oid[oid] == {"offer_id": oid, "price": "120.00", "old_price": "120.00", "min_price": "62.50",
                               "currency_code": "USD"}
    for oid in OY_OLD:
        assert oid not in by_oid                              # never pushed before, still not
    lad = _ladder(tmp_path)
    today = dpu.date.today().isoformat()
    for oid in OY_IDS:   # the very first run (seeding) backdates M&S only: Oysho starts a fresh clock
        assert lad[oid] == {"first_price": 120.0, "first_date": today, "stage": 0, "stage_since": today,
                            "in_stock_days": 0, "counted_on": today, "brand": "Oysho"}
    assert lad["MS-A-1"]["backdated"] is True
    assert not any(o.startswith("OYS") for r in state["created_reads"] for o in r)   # no created_at read
    plan = _plan(tmp_path)
    for oid in OY_IDS:
        assert plan["offers"][oid]["price"] == 120.0 and plan["offers"][oid]["min_price"] == 62.5
    for oid in OY_OLD:
        assert plan["not_priced"][oid] == "no Oysho cost"
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert rec["oysho_pushed"] is True and rec["hm_pushed"] is True
    oy = rec["by_brand"]["Oysho"]
    assert set(oy) == set(rec["by_brand"]["H&M"]) - {"cost_max_age_hours", "ladder_start"}   # no H&M start
    assert (oy["pushed_ok"], oy["new_at_4x"], oy["skipped_no_cost"]) == (2, 2, 2)
    assert rec["pushed_ok"] == len(MS_IDS) + len(HM_IDS) + 2
    assert rec["skipped_not_created"] == {"M&S": 0, "H&M": 0, "Oysho": 0}
    assert rec["fresh_share"] == 1.0 and "Oysho" not in rec["skipped_brands"]


def _entry(first, stage, days, today):
    yesterday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
    return {"first_price": first, "first_date": "2026-12-01", "stage": stage, "stage_since": "2026-12-01",
            "in_stock_days": days, "counted_on": yesterday, "checked_on": yesterday, "was_in_stock": True,
            "brand": "Oysho"}


def test_oysho_ladder_steps_7_5_5(oenv, monkeypatch):
    """In stock, no order: 6 days at 4x + today -> 3x; 4 days at 3x + today -> 2.7x; 4 at 2.7x + today -> 2.5x."""
    tmp_path, state, sent = oenv
    today = dpu.date.today().isoformat()
    a, b = OY_IDS
    state["oy_costs"]["OYSH-2013-XL"] = (OY_COST_TRY, None)
    state["oy_fresh"].add("OYSH-2013-XL")
    (tmp_path / dpu.LADDER_FILE).write_text(json.dumps({
        a: _entry(120.0, 0, 6, today), b: _entry(120.0, 1, 4, today), "OYSH-2013-XL": _entry(120.0, 2, 4, today)}),
        encoding="utf-8")
    assert _run(monkeypatch, "--apply") == 0
    price = {u["offer_id"]: u["price"] for u in sent}
    assert (price[a], price[b], price["OYSH-2013-XL"]) == ("90.00", "81.00", "75.00")
    lad = _ladder(tmp_path)
    assert [lad[o]["stage"] for o in (a, b, "OYSH-2013-XL")] == [1, 2, 3]
    oy = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]["by_brand"]["Oysho"]
    assert (oy["drop_to_3x"], oy["drop_to_2_7x"], oy["drop_to_2_5x"]) == (1, 1, 1)


def test_oysho_ladder_steps_7_7_5_on_elastic(oenv, monkeypatch):
    """On Elastic Boosting the step at 2.3x lasts 7 days: 5 days there is not enough (the price stays 2.3x)."""
    tmp_path, state, sent = oenv
    today = dpu.date.today().isoformat()
    a, b = OY_IDS
    (tmp_path / dpu.LADDER_FILE).write_text(json.dumps({
        a: _entry(120.0, 0, 6, today), b: _entry(120.0, 1, 4, today)}), encoding="utf-8")
    records = {31: {"enrolled": True, "deep": 100.0, "shallow": 110.0},
               32: {"enrolled": True, "deep": 100.0, "shallow": 110.0}}
    sent, camp = _with_campaign(monkeypatch, state, records)
    assert _run(monkeypatch, "--apply") == 0
    price = {u["offer_id"]: u["price"] for u in sent}
    assert price[a] == "69.00"            # 7 days at step 0 -> step 1: 2.3x
    assert price[b] == "69.00"            # 5 of 7 days at step 1: stays 2.3x
    lad = _ladder(tmp_path)
    assert (lad[a]["stage"], lad[b]["stage"]) == (1, 1)
    assert lad[a]["on_elastic"] is True and lad[b]["in_stock_days"] == 5


def test_oysho_elastic_kinds_step_deep_floor_and_campaign_entry(oenv, monkeypatch):
    tmp_path, state, _ = oenv
    state["oy_costs"]["OYSH-2013-XL"] = (OY_COST_TRY, None)
    state["oy_fresh"].add("OYSH-2013-XL")
    records = {31: {"enrolled": True, "deep": 100.0, "shallow": 110.0},     # step: 2.4x = 72
               32: {"enrolled": False, "deep": 70.0, "shallow": 80.0},     # deep between 66 and 72 -> 70
               33: {"enrolled": False, "deep": 60.0, "shallow": 68.0}}     # floor 66, in range -> entered
    sent, camp = _with_campaign(monkeypatch, state, records)
    assert _run(monkeypatch, "--apply") == 0
    price = {u["offer_id"]: u for u in sent}
    assert (price["OYSH-0123456789-S"]["price"], price["OYSH-0123456789-S"]["old_price"]) == ("72.00", "120.00")
    assert price["OYSH-0123456790-M"]["price"] == "70.00" and price["OYSH-2013-XL"]["price"] == "66.00"
    assert price["OYSH-2013-XL"]["min_price"] == "62.50"
    assert {p["product_id"]: p["action_price"]["amount"] for p in camp} == {31: "72.00", 32: "70.00", 33: "66.00"}
    plan = _plan(tmp_path)
    assert [plan["offers"][o]["kind"] for o in ("OYSH-0123456789-S", "OYSH-0123456790-M", "OYSH-2013-XL")] \
        == ["step", "deep", "floor"]
    assert all(plan["offers"][o]["campaign"] for o in ("OYSH-0123456789-S", "OYSH-0123456790-M", "OYSH-2013-XL"))
    el = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]["by_brand"]["Oysho"]["elastic"]
    assert (el["step"], el["deep"], el["floor"], el["sent"]) == (1, 1, 1, 3)
    assert el["followup"]["checked"] == 3 and el["followup"]["not_in"] == 0


def test_oysho_campaign_followup_reprices(oenv, monkeypatch):
    tmp_path, state, _ = oenv
    records = {31: {"enrolled": True, "deep": 100.0, "shallow": 110.0}}
    after = {31: {"enrolled": False, "deep": 60.0, "shallow": 68.0}}      # Ozon moved the range: floor 66
    sent, camp = _with_campaign(monkeypatch, state, records, after=after)
    assert _run(monkeypatch, "--apply") == 0
    assert [u["price"] for u in sent if u["offer_id"] == "OYSH-0123456789-S"] == ["72.00", "66.00"]
    assert [(p["product_id"], p["action_price"]["amount"]) for p in camp] == [(31, "72.00"), (31, "66.00")]
    row = _plan(tmp_path)["offers"]["OYSH-0123456789-S"]
    assert (row["price"], row["kind"], row["campaign"]) == (66.0, "floor", True)
    assert row["campaign_followup"]["result"] == "repriced"
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert rec["by_brand"]["Oysho"]["elastic"]["followup"]["repriced"] == 1
    assert rec["elastic_followup"]["repriced"] == 1


def test_oysho_under_80_percent_fresh_is_skipped_exit_0(oenv, monkeypatch, capsys):
    tmp_path, state, sent = oenv
    state["oy_fresh"] = {OY_IDS[0]}                                       # 1 of 2 = 50%
    assert _run(monkeypatch, "--apply") == 0
    assert {u["offer_id"] for u in sent} == set(MS_IDS + HM_IDS)
    out = capsys.readouterr().out
    assert "SKIP Oysho: only 50% of Oysho costs captured today (need >= 80%) — Oysho prices not changed" in out
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert rec["skipped_brands"] == {"Oysho": "only 50% of Oysho costs captured today (need >= 80%)"}
    assert rec["oysho_pushed"] is False and set(rec["by_brand"]) == {"M&S", "H&M"}
    assert not any(o.startswith("OYS") for o in _ladder(tmp_path))
    plan = _plan(tmp_path)
    assert plan["not_priced"][OY_IDS[1]].startswith("Oysho skipped today: only 50%")


def test_oysho_without_cost_file_is_skipped_with_the_reason(oenv, monkeypatch, capsys):
    tmp_path, state, sent = oenv
    state["oy_costs"], state["oy_fresh"] = {}, set()
    assert _run(monkeypatch, "--apply") == 0
    assert {u["offer_id"] for u in sent} == set(MS_IDS + HM_IDS)
    reason = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]["skipped_brands"]["Oysho"]
    assert reason.startswith("no Oysho costs known for any of the 4 live Oysho offer(s)")
    assert "oysho_daily.py (00:30) has not captured Oysho costs yet" in reason


def test_ms_skipped_still_exit_3_with_oysho(oenv, monkeypatch):
    tmp_path, state, sent = oenv
    state["ms_fresh"] = set()
    assert _run(monkeypatch, "--apply") == 3
    assert {u["offer_id"] for u in sent} == set(HM_IDS + OY_IDS)


def test_exclude_oysho_plans_but_does_not_push(oenv, monkeypatch, capsys):
    tmp_path, state, sent = oenv
    assert _run(monkeypatch, "--apply", "--exclude-oysho") == 0
    assert {u["offer_id"] for u in sent} == set(MS_IDS + HM_IDS)
    out = capsys.readouterr().out
    assert "== Oysho ==" in out and "Oysho planned but not pushed (--exclude-oysho)" in out
    assert not any(o.startswith("OYS") for o in _ladder(tmp_path))
    plan = _plan(tmp_path)
    for oid in OY_IDS + OY_OLD:
        assert plan["not_priced"][oid] == "Oysho not pushed (--exclude-oysho)"
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert rec["oysho_pushed"] is False and rec["hm_pushed"] is True and "Oysho" not in rec["by_brand"]


def test_ms_and_hm_identical_with_and_without_oysho(env, monkeypatch, tmp_path_factory):
    tmp_path, state, sent = env
    assert _run(monkeypatch, "--apply") == 0
    sent_a = list(sent)
    rec_a = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    plan_a, lad_a = _plan(tmp_path), _ladder(tmp_path)

    other = tmp_path_factory.mktemp("with_oysho")
    monkeypatch.chdir(other)
    sent.clear()
    state["live"] = state["live"] + _live(OY_IDS + OY_OLD)
    monkeypatch.setattr(margin_pricing, "load_oysho_costs", lambda: {o: (OY_COST_TRY, None) for o in OY_IDS})
    monkeypatch.setattr(margin_pricing, "todays_oysho_cost_offer_ids", lambda: set(OY_IDS))
    assert _run(monkeypatch, "--apply") == 0
    rec_b = _read_jsonl(other / dpu.HISTORY_FILE)[0]
    plan_b, lad_b = _plan(other), _ladder(other)

    def msh(xs):
        return [x for x in xs if dpu.brand_of(x["offer_id"]) in ("M&S", "H&M")]

    assert json.dumps(msh(sent)) == json.dumps(sent_a)
    assert {o: r for o, r in plan_b["offers"].items() if dpu.brand_of(o) != "Oysho"} == plan_a["offers"]
    assert {o: e for o, e in lad_b.items() if dpu.brand_of(o) != "Oysho"} == lad_a
    for b in ("M&S", "H&M"):
        assert rec_b["by_brand"][b] == rec_a["by_brand"][b]
    assert set(rec_b) == set(rec_a)                                       # same keys, no key renamed or removed
    assert rec_a["oysho_pushed"] is False and rec_b["oysho_pushed"] is True
    assert rec_a["skipped_not_created"] == {"M&S": 0, "H&M": 0}           # as before without Oysho
    assert rec_a["skipped_brands"] == rec_b["skipped_brands"] == {}


# --- price_management, the app, the health checks --------------------------------------------------------

def _pm_inputs():
    live = {"MS-A-S": {"product_id": 1, "min_price": "50"}, "HM-1234567001-S": {"product_id": 11, "min_price": "40"},
            "OYSH-0123456789-S": {"product_id": 31, "min_price": "62.5"},
            "OYSH-0123456790-M": {"product_id": 32, "min_price": "62.5"},
            "OYSH-0123456791-L": {"product_id": 33, "min_price": "62.5"},
            "OYSH-2013-XL": {"product_id": 34, "min_price": None}, "OTHER-1": {"product_id": 21, "min_price": "10"}}
    plan = {"date": "2026-12-23", "offers": {
        "MS-A-S": {"kind": "step", "stage": 0}, "HM-1234567001-S": {"kind": "not_eligible", "stage": 1},
        "OYSH-0123456789-S": {"kind": "step", "stage": 0, "campaign": True},
        "OYSH-0123456790-M": {"kind": "deep", "stage": 0, "campaign": True},
        "OYSH-0123456791-L": {"kind": "not_eligible", "stage": 2}},
        "not_priced": {"OYSH-2013-XL": "no Oysho cost"}}
    return live, plan


def test_price_management_counts_oysho(tmp_path):
    live, plan = _pm_inputs()
    doc = pm.build(live, {}, {31: 62.5}, now=datetime.now(), plan=plan, elastic_enrolled={31, 32})
    rows = {r["key"]: r for r in doc["rows"]}
    assert doc["live"] == {"M&S": 1, "H&M": 1, "Oysho": 4, "Other": 1}
    oy = {k: rows[k]["Oysho"] for k in rows}
    assert (oy["el_step_24"], oy["el_deep"], oy["stage_2"], oy["not_priced"]) == (1, 1, 1, 1)
    assert oy["ladder"] + oy["elastic"] + oy["not_priced"] == doc["live"]["Oysho"]
    assert rows["campaign_at_limit"]["Oysho"] == 1
    assert rows["ladder"]["Other"] is None
    camp = {31: {"enrolled": True, "boost": 55}, 32: {"enrolled": True, "boost": 30},
            33: {"enrolled": False, "shallow": 50.0}}
    live2 = {o: {**i, "price": "60"} for o, i in live.items()}
    counts = pm.elastic_counts(live2, camp, plan, {})
    assert counts["el_in"]["Oysho"] == 2 and counts["el_out"]["Oysho"] == 2
    assert counts["el_out_not_priced"]["Oysho"] == 1 and counts["el_out_above"]["Oysho"] == 1
    others = [{"id": 7, "title": "Other campaign", "enrolled": {31}, "candidates": {32}}]
    doc["campaign_rows"] = pm.campaign_rows(counts, others, live2)
    doc["elastic"] = {"id": 1977747, "title": "Elastic", "quarantined": 0, "plan_date": plan["date"]}
    nin = {r["key"]: r for r in pm.not_in_campaign_rows(doc)}
    assert nin["el_out"]["Oysho"] == 2 and nin["c7_offered"]["Oysho"] == 1
    el = {r["key"]: r for r in pm.elastic_summary_rows(doc)}
    assert el["el_in"]["Oysho"] == 2 and el["boost"]["Oysho"] == "1 / 1 / 0"
    assert pm.other_campaign_in_rows(doc)[0]["Oysho"] == 1
    assert "Oysho" in pm.table_text(doc).splitlines()[0] and "Oysho" in pm.campaign_table_text(doc).splitlines()[0]
    assert "H&M / Oysho cost missing or old" in dict((k, lab) for k, lab, _ in pm.CAMPAIGN_ROWS)["el_out_not_priced"]

    # the health check on a fixture with Oysho
    assert hpm.check(doc) == []
    path = tmp_path / "price_management.json"
    pm.save(doc, str(path))
    r = subprocess.run([sys.executable, "health_price_management_check.py", "--file", str(path)], cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Price management OK" in r.stdout
    broken = json.loads(json.dumps(doc))
    broken["live"]["Oysho"] = 5
    assert any(p.startswith("Oysho: ladder") for p in hpm.check(broken))


def test_app_helpers_have_an_oysho_column():
    import planner_ui as ui
    assert ui.PRICE_MGMT_BRANDS == ("M&S", "H&M", "Oysho", "Other")
    live, plan = _pm_inputs()
    doc = pm.build(live, {}, {}, now=datetime.now(), plan=plan)
    for r in doc["rows"]:
        assert len(ui.price_mgmt_cells(r)) == 5
    assert ui.price_mgmt_needs_refresh(doc) is False
    old = {k: v for k, v in doc.items()}
    old["live"] = {b: n for b, n in doc["live"].items() if b != "Oysho"}     # a file from before Oysho
    assert ui.price_mgmt_needs_refresh(old) is True
    text = ui.price_mgmt_summary(doc)
    assert "Oysho 4" in text and "priced by the ladder 2 · on an Elastic Boosting price 3 · not priced 1" in text
    assert ui.price_mgmt_line(doc).startswith("Live offers: M&S 1 · H&M 1 · Oysho 4 · Other 1")
    row = {"key": "el_out", "label": "Not in", "level": 0, "M&S": 1, "H&M": 2, "Other": 3}   # no Oysho key
    assert ui.price_mgmt_campaign_cells(row) == ["Not in", "1", "2", "-", "3"]
    assert ui.not_in_campaign_rows({"campaign_rows": [{"key": "el_out", "M&S": 1}]})[0]["Oysho"] == 0
    assert "M&S, H&M and Oysho" in ui.PRICE_RULE_NOTE


def test_price_verify_health_check_oysho_skipped_is_a_problem(tmp_path, capsys):
    day = "2026-12-23"
    ok = {"date": day, "at": day + "T07:00:00", "priced": 10, "checked": 10, "problems": 0}
    lines, notes, problems = hv.check(ok, day, {"date": day, "by_brand": {"M&S": {}, "Oysho": {}},
                                                "skipped_brands": {}})
    assert problems == [] and not any("Oysho" in n for n in notes)
    _, notes, problems = hv.check(ok, day, {"date": day, "by_brand": {"M&S": {}},
                                            "skipped_brands": {"Oysho": "only 40% of Oysho costs captured today "
                                                                        "(need >= 80%)"}})
    assert problems == ["Oysho prices not pushed today: only 40% of Oysho costs captured today (need >= 80%) "
                        "(price_update_history.jsonl)"]
    _, notes, problems = hv.check(ok, day, {"date": day, "by_brand": {"M&S": {}}, "skipped_brands": {}})
    assert problems == [] and any(n.startswith("Oysho: no Oysho offer priced today") for n in notes)
    assert hv.check(ok, day) == hv.check(ok, day, None)                   # no price_update line: nothing added
    vh, ph = tmp_path / "pv.jsonl", tmp_path / "pu.jsonl"
    vh.write_text(json.dumps(ok) + "\n", encoding="utf-8")
    ph.write_text(json.dumps({"date": day, "by_brand": {}, "skipped_brands": {"Oysho": "x"}}) + "\n",
                  encoding="utf-8")
    assert hv.main(["--history", str(vh), "--price-history", str(ph), "--date", day]) == 1
    assert "PROBLEM: Oysho prices not pushed today: x" in capsys.readouterr().out
