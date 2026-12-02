"""daily_price_update.py with H&M offers: per-brand freshness, HM prefix handling,
the H&M cost source, a fresh (never backdated) H&M clock, the H&M push on plain
--apply (owner approval 2026-12-02, task #234), the --exclude-hm off switch and
the still-accepted --include-hm. Offline: every Ozon call and loader is faked
(same style as dpu_env in test_price_metrics.py)."""
import json
import sys
import types

import pytest

try:
    import set_margin_floor_prices  # noqa: F401  (untracked helper on the live PC)
except ImportError:
    stub = types.ModuleType("set_margin_floor_prices")
    stub.fetch_all_prices = lambda: []
    sys.modules["set_margin_floor_prices"] = stub

import daily_price_update as dpu
import margin_pricing

RATE = 40.0
MS_COST_TRY = 400.0     # $10 -> first 40.00, limit 20.84
HM_COST_TRY = 800.0     # $20 -> first 80.00, limit 41.67

MS_IDS = ["MS-A-1", "MS-B-1"]
HM_IDS = ["HM-1-S", "HM1-2-M", "1-HM-3-L"]
OTHER_IDS = ["XX-9"]


def _live(ids, price="10", min_price="5"):
    return [{"offer_id": oid, "price": {"currency_code": "USD", "price": price, "old_price": price,
                                         "min_price": min_price}} for oid in ids]


def _read_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = {"ms_fresh": set(MS_IDS), "hm_fresh": set(HM_IDS),
             "ms_costs": {oid: (MS_COST_TRY, "u") for oid in MS_IDS},
             "hm_costs": {oid: (HM_COST_TRY, "u") for oid in HM_IDS},
             "live": _live(MS_IDS + HM_IDS + OTHER_IDS), "stock_ids": []}
    monkeypatch.setattr(dpu, "fetch_usd_try_rate", lambda: RATE)
    monkeypatch.setattr(dpu, "load_ms_prices", lambda: state["ms_costs"])
    monkeypatch.setattr(dpu, "todays_price_offer_ids", lambda: state["ms_fresh"])
    monkeypatch.setattr(margin_pricing, "load_hm_costs", lambda: state["hm_costs"])
    monkeypatch.setattr(margin_pricing, "todays_hm_cost_offer_ids", lambda: state["hm_fresh"])
    monkeypatch.setattr(dpu, "fetch_all_prices", lambda: state["live"])

    def fake_stock(ids):
        state["stock_ids"].append(list(ids))
        return {oid: 1 for oid in ids}

    monkeypatch.setattr(dpu, "get_real_stock", fake_stock)
    monkeypatch.setattr(dpu, "last_sale_dates", lambda: {})
    sent = []

    def fake_call(endpoint, payload=None):
        assert endpoint == "/v1/product/import/prices", endpoint
        sent.extend(payload["prices"])
        return {"result": [{"offer_id": u["offer_id"], "updated": True, "errors": []}
                           for u in payload["prices"]]}

    monkeypatch.setattr(dpu, "call", fake_call)
    return tmp_path, state, sent


def _run(monkeypatch, *flags):
    monkeypatch.setattr(sys, "argv", ["daily_price_update.py", *flags])
    return dpu.main()


def _ladder(tmp_path):
    return json.loads((tmp_path / dpu.LADDER_FILE).read_text(encoding="utf-8"))


def test_brand_of_prefixes():
    assert dpu.brand_of("MS-1") == "M&S" and dpu.brand_of("SMLMS-1") == "M&S"
    for oid in HM_IDS:
        assert dpu.brand_of(oid) == "H&M"
    assert dpu.brand_of("XX-9") is None and dpu.brand_of("HMX-1") is None


def test_seeding_run_ms_backdated_hm_fresh_and_cost_converted(env, monkeypatch):
    tmp_path, state, sent = env
    assert _run(monkeypatch, "--apply") == 0
    by_oid = {u["offer_id"]: u for u in sent}
    assert set(by_oid) == set(MS_IDS + HM_IDS)   # XX-9 is neither brand
    for oid in HM_IDS:
        assert by_oid[oid] == {"offer_id": oid, "price": "80.00", "old_price": "80.00",
                               "min_price": "41.67", "currency_code": "USD"}
    for oid in MS_IDS:
        assert by_oid[oid]["price"] == "40.00" and by_oid[oid]["min_price"] == "20.84"
    lad = _ladder(tmp_path)
    today = dpu.date.today().isoformat()
    for oid in MS_IDS:
        assert lad[oid]["backdated"] is True and lad[oid]["in_stock_days"] == dpu.STEP_DAYS - 1
        assert lad[oid]["brand"] == "M&S"
    for oid in HM_IDS:
        e = lad[oid]
        assert "backdated" not in e
        assert (e["stage"], e["stage_since"], e["in_stock_days"], e["brand"]) == (0, today, 0, "H&M")


def test_hm_stale_ms_still_pushed_exit_0(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    state["hm_fresh"] = {"HM-1-S"}          # 1/3 = 33%
    assert _run(monkeypatch, "--apply") == 0
    assert {u["offer_id"] for u in sent} == set(MS_IDS)
    out = capsys.readouterr().out
    assert "SKIP H&M: only 33% of H&M costs captured today (need >= 80%) — H&M prices not changed" in out
    assert not any(oid in _ladder(tmp_path) for oid in HM_IDS)
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert "H&M" in rec["skipped_brands"] and rec["hm_pushed"] is False
    assert set(rec["by_brand"]) == {"M&S"}


def test_ms_stale_hm_pushed_exit_3(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    state["ms_fresh"] = set()
    assert _run(monkeypatch, "--apply") == 3
    assert {u["offer_id"] for u in sent} == set(HM_IDS)
    assert "SKIP M&S: only 0% of M&S costs captured today" in capsys.readouterr().out
    lad = _ladder(tmp_path)
    assert set(lad) == set(HM_IDS)
    # stock is read for non-skipped brands only (ladder was empty -> nothing to read)
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert rec["hm_pushed"] is True and "M&S" in rec["skipped_brands"]
    assert rec["pushed_ok"] == 3 and rec["skipped_no_ms_price"] == 0


def test_brand_with_no_costs_is_skipped(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    state["hm_costs"] = {}
    assert _run(monkeypatch, "--apply") == 0
    assert {u["offer_id"] for u in sent} == set(MS_IDS)
    out = capsys.readouterr().out
    assert "SKIP H&M: no H&M costs known" in out
    assert "refresh_hm_stock.py run has not captured H&M costs yet" in out


def test_brand_with_no_live_offers_neither_checked_nor_skipped(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    state["live"] = _live(MS_IDS)
    state["hm_fresh"] = set()
    assert _run(monkeypatch, "--apply") == 0
    out = capsys.readouterr().out
    assert "SKIP H&M" not in out and "today's H&M cost" not in out
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert rec["skipped_brands"] == {}


def test_apply_pushes_hm_by_default(env, monkeypatch, capsys):
    """Owner approval 2026-12-02 (task #234): plain --apply (run_price_update.bat) pushes H&M."""
    tmp_path, state, sent = env
    assert _run(monkeypatch, "--apply") == 0
    assert sorted(u["offer_id"] for u in sent) == sorted(MS_IDS + HM_IDS)
    assert "H&M planned but not pushed" not in capsys.readouterr().out
    lad = _ladder(tmp_path)
    today = dpu.date.today().isoformat()
    for oid in HM_IDS:
        e = lad[oid]
        assert "backdated" not in e
        assert (e["stage"], e["stage_since"], e["in_stock_days"], e["brand"]) == (0, today, 0, "H&M")
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert rec["hm_pushed"] is True and set(rec["by_brand"]) == {"M&S", "H&M"}
    assert rec["by_brand"]["H&M"]["pushed_ok"] == len(HM_IDS)
    assert rec["pushed_ok"] == len(MS_IDS) + len(HM_IDS)


def test_exclude_hm_plans_but_sends_no_hm(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    assert _run(monkeypatch, "--apply", "--exclude-hm") == 0
    assert {u["offer_id"] for u in sent} == set(MS_IDS)
    out = capsys.readouterr().out
    assert "== H&M ==" in out   # still planned and printed
    assert "H&M planned but not pushed (--exclude-hm)" in out
    lad = _ladder(tmp_path)
    assert not any(oid in lad for oid in HM_IDS)
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert rec["hm_pushed"] is False and set(rec["by_brand"]) == {"M&S"}


def test_include_hm_still_accepted_same_as_apply(env, monkeypatch, tmp_path_factory):
    tmp_path, state, sent = env
    assert _run(monkeypatch, "--apply") == 0
    plain_sent, plain_rec = list(sent), _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    plain_ladder = _ladder(tmp_path)
    other = tmp_path_factory.mktemp("include_hm")
    monkeypatch.chdir(other)
    sent.clear()
    assert _run(monkeypatch, "--apply", "--include-hm") == 0
    assert sent == plain_sent
    assert _ladder(other) == plain_ladder
    rec = _read_jsonl(other / dpu.HISTORY_FILE)[0]
    for k in ("date", "finished_at"):
        rec.pop(k), plain_rec.pop(k)
    assert rec == plain_rec and rec["hm_pushed"] is True


def test_exclude_and_include_hm_together_is_an_error(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, "--apply", "--exclude-hm", "--include-hm")
    assert exc.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err
    assert sent == []
    assert not (tmp_path / dpu.HISTORY_FILE).exists()


def test_dry_run_lists_hm_rows_and_sends_nothing(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    assert _run(monkeypatch) == 0
    assert sent == []
    out = capsys.readouterr().out
    assert "== M&S ==" in out and "== H&M ==" in out
    assert "Products with today's M&S price: 100%" in out and "Products with today's H&M cost: 100%" in out
    assert "HM1-2-M [new]: H&M cost 800.00 TRY = $20.0 · price 10.0 -> 80.0 · min_price 41.67" in out
    assert not (tmp_path / dpu.HISTORY_FILE).exists()
    assert not (tmp_path / dpu.LADDER_FILE).exists()


def test_hm_floor_held_at_limit_and_old_price(env, monkeypatch):
    tmp_path, state, sent = env
    today = dpu.date.today().isoformat()
    # H&M already on the ladder at 80 (stage 3 -> 48.60); cost rose to $25 -> limit 52.09 > 48.60
    lad = {"HM-1-S": {"first_price": 80.0, "first_date": today, "stage": 3, "stage_since": today,
                      "in_stock_days": 0, "counted_on": today, "brand": "H&M"},
           "MS-A-1": {"first_price": 40.0, "first_date": today, "stage": 0, "stage_since": today,
                      "in_stock_days": 0, "counted_on": today}}
    (tmp_path / dpu.LADDER_FILE).write_text(json.dumps(lad), encoding="utf-8")
    state["hm_costs"]["HM-1-S"] = (1000.0, "u")
    # 1-HM-3-L first price below its limit? no: first = 4x cost always > cost/0.48
    assert _run(monkeypatch, "--apply") == 0
    u = {x["offer_id"]: x for x in sent}["HM-1-S"]
    assert u["price"] == "52.09" and u["min_price"] == "52.09"
    assert float(u["old_price"]) >= float(u["price"])
    assert u["old_price"] == "80.00"
    for x in sent:
        assert float(x["old_price"]) >= float(x["price"])
    # stock was read for ladder offers of both active brands
    assert sorted(state["stock_ids"][0]) == ["HM-1-S", "MS-A-1"]
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert rec["by_brand"]["H&M"]["held_at_campaign_limit"] == 1


def test_history_keeps_old_keys_and_adds_by_brand(env, monkeypatch):
    tmp_path, state, sent = env
    state["hm_costs"].pop("HM-1-S")         # one live H&M without a cost
    state["hm_fresh"] = {"HM1-2-M", "1-HM-3-L"}
    assert _run(monkeypatch, "--apply") == 0
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    old = {"date", "finished_at", "usd_try", "fresh_share", "on_ladder", "needed_update",
           "pushed_ok", "push_failed", "new_at_4x", "drop_to_3x", "drop_to_2_7x", "drop_to_2_43x",
           "sold_clock_reset", "waiting", "held_at_campaign_limit", "skipped_no_ms_price",
           "skipped_non_usd", "price_changed_ok", "limit_changed_ok"}
    assert old <= set(rec)
    assert {"by_brand", "skipped_brands", "hm_pushed"} <= set(rec)
    assert rec["needed_update"] == 4 and rec["pushed_ok"] == 4 and rec["new_at_4x"] == 4
    assert rec["fresh_share"] == 1.0 and rec["skipped_no_ms_price"] == 0
    hm = rec["by_brand"]["H&M"]
    for k in ("fresh_share", "needed_update", "pushed_ok", "push_failed", "price_changed_ok",
              "limit_changed_ok", "skipped_no_cost", "new_at_4x", "waiting"):
        assert k in hm
    assert hm["skipped_no_cost"] == 1 and hm["pushed_ok"] == 2 and hm["new_at_4x"] == 2
    assert rec["by_brand"]["M&S"]["pushed_ok"] == 2


def test_not_created_offers_are_not_priced(env, monkeypatch, capsys):
    """Owner rule 2026-11-30: only live AND created (sku != 0) offers are priced."""
    tmp_path, state, sent = env
    monkeypatch.setattr(dpu, "fetch_not_created_offer_ids", lambda: {"MS-B-1", "HM-1-S"})
    assert _run(monkeypatch, "--apply") == 0
    pushed = {u["offer_id"] for u in sent}
    assert "MS-B-1" not in pushed and "HM-1-S" not in pushed
    assert {"MS-A-1", "HM1-2-M", "1-HM-3-L"} <= pushed
    assert "MS-B-1" not in _ladder(tmp_path)
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert rec["skipped_not_created"] == {"M&S": 1, "H&M": 1}
    assert "never created on Ozon" in capsys.readouterr().out
