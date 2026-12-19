"""daily_price_update.py with H&M offers: per-brand freshness, HM prefix handling,
the H&M cost source, the H&M push on plain --apply (owner approval 2026-12-02,
task #234), the --exclude-hm off switch, the still-accepted --include-hm, and the
H&M ladder start (owner 2026-12-02: the start M&S got, by how long the offer has
been on Ozon; unknown creation date -> fresh clock; later new H&M offers fresh).
Offline: every Ozon call and loader is faked (same style as dpu_env in
test_price_metrics.py)."""
import datetime as _dt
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

REAL_FETCH_CREATED = dpu.fetch_created_dates   # conftest stubs it per test; captured at import
REAL_DATE = _dt.date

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
             "live": _live(MS_IDS + HM_IDS + OTHER_IDS), "stock_ids": [],
             "created": {}, "created_reads": [], "sales": {}}
    monkeypatch.setattr(dpu, "fetch_usd_try_rate", lambda: RATE)

    def fake_created(offer_ids):
        state["created_reads"].append(list(offer_ids))
        return {oid: state["created"][oid] for oid in offer_ids if oid in state["created"]}

    monkeypatch.setattr(dpu, "fetch_created_dates", fake_created)
    monkeypatch.setattr(dpu, "load_ms_prices", lambda: state["ms_costs"])
    monkeypatch.setattr(dpu, "todays_price_offer_ids", lambda: state["ms_fresh"])
    monkeypatch.setattr(margin_pricing, "load_hm_costs", lambda: state["hm_costs"])
    monkeypatch.setattr(margin_pricing, "todays_hm_cost_offer_ids", lambda: state["hm_fresh"])
    monkeypatch.setattr(dpu, "fetch_all_prices", lambda: state["live"])

    def fake_stock(ids):
        state["stock_ids"].append(list(ids))
        return {oid: 1 for oid in ids}

    monkeypatch.setattr(dpu, "get_real_stock", fake_stock)
    monkeypatch.setattr(dpu, "last_sale_dates", lambda: state["sales"])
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
    """No H&M creation date known (state["created"] empty) -> the H&M start gives a fresh clock."""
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
    # task #401: H&M costs count when no older than the H&M stock cycle + 12 h (84 h), per offer
    assert "SKIP H&M: only 33% of H&M costs no older than 84 h (need >= 80%) — H&M prices not changed" in out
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
    assert "Products with today's M&S price: 100%" in out
    assert "Products with an H&M cost no older than 84 h: 100% (need >= 80%)" in out   # task #401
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


# --- H&M ladder start (owner 2026-12-02: the start M&S got, by how long the offer is on Ozon) ---

def _ago(d0, days):
    return (d0 - _dt.timedelta(days=days)).isoformat()


def _on_day(monkeypatch, offset):
    """Run as if today were the real today + offset days (dpu.date.today())."""
    class _Day(REAL_DATE):
        @classmethod
        def today(cls):
            return REAL_DATE.today() + _dt.timedelta(days=offset)

    monkeypatch.setattr(dpu, "date", _Day)


def _fresh_hm(first, today):
    return {"first_price": first, "first_date": today, "stage": 0, "stage_since": today,
            "in_stock_days": 0, "counted_on": today, "brand": "H&M"}


def test_created_day_parses_ozon_stamps():
    assert dpu.created_day("2023-10-16") == REAL_DATE(2023, 10, 16)
    stamp = "2023-10-16T12:00:00.123456Z"
    assert dpu.created_day(stamp) == _dt.datetime.fromisoformat(
        "2023-10-16T12:00:00.123456+00:00").astimezone().date()
    for bad in (None, "", "   ", "not a date", 12):
        assert dpu.created_day(bad) is None


def test_hm_start_entry_by_age_matches_ms_seeding():
    d0 = REAL_DATE.today()
    today = d0.isoformat()
    # the M&S seeding entry exactly as plan_brand builds it on the very first run (same 80.00 first price)
    ms = dpu.plan_brand("M&S", _live(["MS-A-1"]), {"MS-A-1": (HM_COST_TRY, "u")}, RATE, {}, True,
                        {}, {}, today)["pending"]["MS-A-1"]
    assert ms["backdated"] is True and ms["stage_since"] == _ago(d0, 14)
    for age in (14, 15, 30, 800):
        assert dpu.hm_start_entry(80.0, today, _ago(d0, age)) == ({**ms, "brand": "H&M"}, "backdated_14")
    for age in (1, 5, 13):
        entry, kind = dpu.hm_start_entry(80.0, today, _ago(d0, age))
        assert kind == "from_upload"
        assert entry == {"first_price": 80.0, "first_date": today, "stage": 0, "stage_since": _ago(d0, age),
                         "in_stock_days": age, "counted_on": today, "backdated": True, "brand": "H&M"}
    for created in (today, _ago(d0, -2), None, "", "not a date"):   # today, future, unknown
        assert dpu.hm_start_entry(80.0, today, created) == (_fresh_hm(80.0, today), "fresh")


def test_hm_start_backdates_by_age_and_14_plus_drops_to_3x_next_run(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    d0 = REAL_DATE.today()
    today = d0.isoformat()
    # HM-1-S live 30 days, HM1-2-M live 5 days, 1-HM-3-L creation date unknown
    state["created"] = {"HM-1-S": f"{_ago(d0, 30)}T12:00:00.000000Z", "HM1-2-M": _ago(d0, 5)}
    assert _run(monkeypatch, "--apply") == 0
    assert [sorted(r) for r in state["created_reads"]] == [sorted(HM_IDS)]   # once, entering H&M only
    out = capsys.readouterr().out
    assert "H&M start: 1 backdated 14 days (live 14+ days), 1 counted from their upload day, 1 fresh" in out
    assert "M&S start" not in out
    assert {u["offer_id"]: u["price"] for u in sent if u["offer_id"] in HM_IDS} == {o: "80.00" for o in HM_IDS}
    lad = _ladder(tmp_path)
    assert lad["HM-1-S"] == {"first_price": 80.0, "first_date": today, "stage": 0, "stage_since": _ago(d0, 14),
                             "in_stock_days": 13, "counted_on": today, "backdated": True, "brand": "H&M"}
    assert lad["HM-1-S"] == {**lad["MS-A-1"], "first_price": 80.0, "brand": "H&M"}   # = the M&S seeding entry
    assert lad["HM1-2-M"] == {"first_price": 80.0, "first_date": today, "stage": 0, "stage_since": _ago(d0, 5),
                              "in_stock_days": 5, "counted_on": today, "backdated": True, "brand": "H&M"}
    assert lad["1-HM-3-L"] == _fresh_hm(80.0, today)
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert rec["by_brand"]["H&M"]["ladder_start"] == {"backdated_14": 1, "from_upload": 1, "fresh": 1}
    assert "ladder_start" not in rec["by_brand"]["M&S"]

    # next run (tomorrow): everything in stock, no order -> the 14+-day offer drops to 3x
    sent.clear()
    state["created_reads"].clear()
    _on_day(monkeypatch, 1)
    assert _run(monkeypatch, "--apply") == 0
    assert state["created_reads"] == []          # H&M entries exist now: no start any more
    assert "H&M start" not in capsys.readouterr().out
    by_oid = {u["offer_id"]: u for u in sent}
    assert (by_oid["HM-1-S"]["price"], by_oid["HM-1-S"]["old_price"]) == ("60.00", "80.00")
    assert by_oid["HM1-2-M"]["price"] == "80.00" and by_oid["1-HM-3-L"]["price"] == "80.00"
    assert by_oid["MS-A-1"]["price"] == "30.00"   # M&S seeding unchanged
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[-1]
    assert rec["by_brand"]["H&M"]["drop_to_3x"] == 1 and "ladder_start" not in rec["by_brand"]["H&M"]
    assert _ladder(tmp_path)["HM-1-S"]["stage"] == 1


def test_hm_start_order_in_last_14_days_restarts_clock(env, monkeypatch):
    tmp_path, state, sent = env
    d0 = REAL_DATE.today()
    state["created"] = {"HM-1-S": _ago(d0, 30)}
    assert _run(monkeypatch, "--apply") == 0
    assert _ladder(tmp_path)["HM-1-S"]["backdated"] is True
    sent.clear()
    _on_day(monkeypatch, 1)
    state["sales"] = {"HM-1-S": _ago(d0, 3)}     # ordered 3 days ago
    assert _run(monkeypatch, "--apply") == 0
    assert {u["offer_id"]: u for u in sent}["HM-1-S"]["price"] == "80.00"
    e = _ladder(tmp_path)["HM-1-S"]
    tomorrow = (d0 + _dt.timedelta(days=1)).isoformat()
    assert (e["stage"], e["stage_since"], e["in_stock_days"], e["last_sale_seen"]) == (0, tomorrow, 0, _ago(d0, 3))
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[-1]
    assert rec["by_brand"]["H&M"]["sold_clock_reset"] == 1 and rec["by_brand"]["H&M"]["drop_to_3x"] == 0


def test_hm_start_5_day_old_offer_drops_after_2_more_in_stock_days(env, monkeypatch):
    """Counted from its upload 5 days ago; step 1 lasts 7 days (owner 2026-12-17) -> 3x after 2 more days."""
    tmp_path, state, sent = env
    d0 = REAL_DATE.today()
    state["created"] = {"HM1-2-M": _ago(d0, 5)}
    assert _run(monkeypatch, "--apply") == 0
    e = _ladder(tmp_path)["HM1-2-M"]
    assert (e["stage_since"], e["in_stock_days"], e["backdated"]) == (_ago(d0, 5), 5, True)
    for day in range(1, 3):
        sent.clear()
        _on_day(monkeypatch, day)
        assert _run(monkeypatch, "--apply") == 0
        price = {u["offer_id"]: u for u in sent}["HM1-2-M"]["price"]
        assert price == ("60.00" if day == 2 else "80.00"), day
    assert _ladder(tmp_path)["HM1-2-M"]["stage"] == 1


def test_later_day_new_hm_offer_starts_fresh(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    d0 = REAL_DATE.today()
    today = d0.isoformat()
    lad = {"HM-1-S": {"first_price": 80.0, "first_date": _ago(d0, 3), "stage": 0, "stage_since": _ago(d0, 3),
                      "in_stock_days": 2, "counted_on": _ago(d0, 1), "brand": "H&M"}}
    (tmp_path / dpu.LADDER_FILE).write_text(json.dumps(lad), encoding="utf-8")
    state["created"] = {oid: _ago(d0, 30) for oid in HM_IDS}
    assert _run(monkeypatch, "--apply") == 0
    assert state["created_reads"] == []          # not H&M's start: no creation-date read
    assert "H&M start" not in capsys.readouterr().out
    lad = _ladder(tmp_path)
    for oid in ("HM1-2-M", "1-HM-3-L"):
        assert lad[oid] == _fresh_hm(80.0, today)
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert "ladder_start" not in rec["by_brand"]["H&M"]


def test_ms_only_inputs_give_the_same_payloads_and_ladder(env, monkeypatch, tmp_path_factory, capsys):
    tmp_path, state, sent = env
    d0 = REAL_DATE.today()
    today = d0.isoformat()
    state["live"] = _live(MS_IDS)
    state["created"] = {oid: _ago(d0, 30) for oid in MS_IDS + HM_IDS}
    assert _run(monkeypatch, "--apply") == 0
    assert state["created_reads"] == []
    assert "start:" not in capsys.readouterr().out
    assert sorted(sent, key=lambda u: u["offer_id"]) == [
        {"offer_id": oid, "price": "40.00", "old_price": "40.00", "min_price": "20.84", "currency_code": "USD"}
        for oid in sorted(MS_IDS)]
    ms_ladder = {oid: {"first_price": 40.0, "first_date": today, "stage": 0, "stage_since": _ago(d0, 14),
                       "in_stock_days": 13, "counted_on": today, "backdated": True, "brand": "M&S"}
                 for oid in MS_IDS}
    assert _ladder(tmp_path) == ms_ladder
    ms_sent = list(sent)
    ms_rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]

    # the same M&S inputs next to an H&M start: M&S payloads, ladder and counters unchanged
    other = tmp_path_factory.mktemp("with_hm_start")
    monkeypatch.chdir(other)
    sent.clear()
    state["live"] = _live(MS_IDS + HM_IDS)
    assert _run(monkeypatch, "--apply") == 0
    assert [u for u in sent if u["offer_id"] in MS_IDS] == ms_sent
    assert {o: e for o, e in _ladder(other).items() if o in MS_IDS} == ms_ladder
    assert _read_jsonl(other / dpu.HISTORY_FILE)[0]["by_brand"]["M&S"] == ms_rec["by_brand"]["M&S"]

    # and the M&S next day is the same drop as before: 3x for the in-stock, unsold seeded offers
    monkeypatch.chdir(tmp_path)
    sent.clear()
    state["live"] = _live(MS_IDS)
    _on_day(monkeypatch, 1)
    assert _run(monkeypatch, "--apply") == 0
    assert {u["offer_id"]: (u["price"], u["old_price"]) for u in sent} == {o: ("30.00", "40.00") for o in MS_IDS}


def test_hm_start_read_failure_skips_hm_and_retries_next_day(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    d0 = REAL_DATE.today()

    def boom(offer_ids):
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr(dpu, "fetch_created_dates", boom)
    assert _run(monkeypatch, "--apply") == 0            # an H&M-only skip keeps exit 0
    assert {u["offer_id"] for u in sent} == set(MS_IDS)
    out = capsys.readouterr().out
    assert ("SKIP H&M: could not read the H&M creation dates for the H&M ladder start (HTTP 500)"
            " — H&M prices not changed") in out
    assert not any(oid in _ladder(tmp_path) for oid in HM_IDS)
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert rec["hm_pushed"] is False and "creation dates" in rec["skipped_brands"]["H&M"]

    # next day the H&M start is tried again (M&S entries exist, no H&M entry yet)
    monkeypatch.setattr(dpu, "fetch_created_dates", lambda offer_ids: {"HM-1-S": _ago(d0, 30)})
    _on_day(monkeypatch, 1)
    assert _run(monkeypatch, "--apply") == 0
    e = _ladder(tmp_path)["HM-1-S"]
    d1 = d0 + _dt.timedelta(days=1)
    assert e["backdated"] is True and e["stage_since"] == _ago(d1, 14) and e["in_stock_days"] == 13


def test_hm_start_dry_run_prints_counts_and_writes_nothing(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    d0 = REAL_DATE.today()
    state["created"] = {oid: _ago(d0, 20) for oid in HM_IDS}
    assert _run(monkeypatch) == 0
    assert sent == []
    assert ("H&M start: 3 backdated 14 days (live 14+ days), 0 counted from their upload day, 0 fresh"
            in capsys.readouterr().out)
    assert not (tmp_path / dpu.LADDER_FILE).exists()


def test_fetch_created_dates_reads_flat_items_in_batches_of_100(monkeypatch):
    calls = []

    def fake_call(endpoint, payload=None):
        calls.append((endpoint, list(payload["offer_id"])))
        items = [{"offer_id": oid, "created_at": "2024-01-02T03:04:05Z"} for oid in payload["offer_id"]
                 if oid not in ("HM-5-M", "HM-7-M")]
        items += [{"offer_id": "HM-7-M", "created_at": ""},                       # no stamp -> unknown
                  {"offer_id": "HM-NOT-ASKED", "created_at": "2024-01-01T00:00:00Z"}]
        return {"items": items}                                                  # flat, no "result"

    monkeypatch.setattr(dpu, "call", fake_call)
    ids = [f"HM-{n}-M" for n in range(250)]
    out = REAL_FETCH_CREATED(ids + ids[:3])      # duplicates are read once
    assert [e for e, _ in calls] == ["/v3/product/info/list"] * 3
    assert [len(b) for _, b in calls] == [100, 100, 50]
    assert sorted(o for _, b in calls for o in b) == sorted(ids)
    assert set(out) == set(ids) - {"HM-5-M", "HM-7-M"}
    assert out["HM-0-M"] == "2024-01-02T03:04:05Z"


# --- task #401: H&M cost no older than the H&M stock cycle + 12 h (84 h), per offer ------------------------

HM5 = ["HM-1000001001-S", "HM-1000002001-S", "HM-1000003001-S", "HM-1000004001-S", "HM-1000005001-S"]


def _hm5(env, ages_h):
    """Five live H&M offers with a cost each; their newest cost row is ages_h[i] hours old."""
    tmp_path, state, sent = env
    state["live"] = _live(MS_IDS + HM5)
    state["hm_costs"] = {oid: (HM_COST_TRY, "u") for oid in HM5}
    state["hm_fresh"] = set()                                # no row dated today: only the times count
    now = _dt.datetime.now()
    return {oid: now - _dt.timedelta(hours=h) for oid, h in zip(HM5, ages_h)}


def test_hm_max_age_is_the_stock_cycle_plus_12_hours():
    import product_register
    assert dpu.hm_cost_max_age_hours() == product_register.cycle_hours("H&M") + 12 == 84
    assert dpu.hm_cost_max_age_hours({"H&M": {"stock": {"cycle_hours": 24}}}) == 36
    assert "skipped_old_cost" in dpu.LADDER_COUNTERS


def test_hm_cost_up_to_84_h_is_used_older_ones_skipped_and_counted(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    times = _hm5(env, [1, 30, 70, 83.9, 85])                  # 4 of 5 no older than 84 h: 80%
    monkeypatch.setattr(margin_pricing, "hm_cost_times", lambda: times)
    assert _run(monkeypatch, "--apply") == 0
    pushed = {u["offer_id"] for u in sent}
    assert set(HM5[:4]) <= pushed and HM5[4] not in pushed     # the 85 h old cost is left out
    assert HM5[4] not in _ladder(tmp_path)
    out = capsys.readouterr().out
    assert "5 offer_id(s) with a known H&M cost; 4 no older than 84 h." in out
    assert "Products with an H&M cost no older than 84 h: 80% (need >= 80%)" in out
    assert "  skipped: 0 no H&M cost, 1 H&M cost older than 84 h, 0 non-USD" in out
    assert "SKIP H&M" not in out
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    hm = rec["by_brand"]["H&M"]
    assert hm["skipped_old_cost"] == 1 and hm["pushed_ok"] == 4 and hm["fresh_share"] == 0.8
    assert hm["cost_max_age_hours"] == 84
    assert rec["skipped_old_cost"] == 1 and rec["by_brand"]["M&S"]["skipped_old_cost"] == 0
    assert "cost_max_age_hours" not in rec["by_brand"]["M&S"]


def test_hm_brand_skipped_only_below_80_percent(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    times = _hm5(env, [1, 2, 3, 90, 100])                     # 3 of 5: 60%
    monkeypatch.setattr(margin_pricing, "hm_cost_times", lambda: times)
    assert _run(monkeypatch, "--apply") == 0                  # H&M alone skipped: exit 0
    assert {u["offer_id"] for u in sent} == set(MS_IDS)
    out = capsys.readouterr().out
    assert "SKIP H&M: only 60% of H&M costs no older than 84 h (need >= 80%) — H&M prices not changed" in out
    rec = _read_jsonl(tmp_path / dpu.HISTORY_FILE)[0]
    assert "84 h" in rec["skipped_brands"]["H&M"] and rec["hm_pushed"] is False


def test_rows_dated_today_count_as_fresh_and_m_and_s_is_unchanged(env, monkeypatch, capsys):
    tmp_path, state, sent = env
    times = _hm5(env, [200, 200, 200, 200, 200])              # every newest row is old ...
    state["hm_fresh"] = set(HM5)                              # ... but todays_hm_cost_offer_ids() lists them
    monkeypatch.setattr(margin_pricing, "hm_cost_times", lambda: times)
    assert _run(monkeypatch, "--apply") == 0
    assert set(HM5) <= {u["offer_id"] for u in sent}
    out = capsys.readouterr().out
    assert "Products with today's M&S price: 100% (need >= 80%)" in out
    assert "2 offer_id(s) with a known M&S price; 2 captured today." in out


def test_fresh_hm_costs_is_pure():
    now = _dt.datetime(2026, 12, 15, 5, 0)
    costs = {"a": 1, "b": 1, "c": 1}
    times = {"a": now - _dt.timedelta(hours=84), "b": now - _dt.timedelta(hours=84, seconds=1),
             "c": now - _dt.timedelta(hours=1), "z": now}       # z has no cost: not counted
    assert dpu.fresh_hm_costs(costs, {"b"}, times, now, 84) == {"a", "b", "c"}
    assert dpu.fresh_hm_costs(costs, set(), times, now, 84) == {"a", "c"}


def test_hm_cost_times_date_only_rows_count_from_midnight(tmp_path):
    p = tmp_path / "hm_price_history.jsonl"
    rows = [{"date": "2026-12-12", "offer_id": "HM-A-S", "price": 1, "currency": "TRY"},
            {"date": "2026-12-14", "offer_id": "HM-A-S", "price": 1, "currency": "TRY", "at": "2026-12-14T23:35:10",
             "via": "category_page"},
            {"date": "2026-12-13", "offer_id": "HM-A-S", "price": 1, "currency": "TRY"},   # older, later in the file
            {"date": "2026-12-14", "offer_id": "HM-B-S", "price": 1, "currency": "TRY"},
            {"date": "garbage", "offer_id": "HM-C-S", "price": 1},
            {"offer_id": "HM-D-S", "price": 1}]
    p.write_text("".join(json.dumps(r) + "\n" for r in rows) + "{broken\n[1]\n", encoding="utf-8")
    times = margin_pricing._real_hm_cost_times(str(p))
    assert times == {"HM-A-S": _dt.datetime(2026, 12, 14, 23, 35, 10), "HM-B-S": _dt.datetime(2026, 12, 14, 0, 0)}
    assert margin_pricing._real_hm_cost_times(str(tmp_path / "missing.jsonl")) == {}
    assert margin_pricing.hm_cost_time({"date": "2026-12-14", "at": "bad"}) == _dt.datetime(2026, 12, 14)
    # a date-only row from 3.5 days ago counts from its 00:00: older than 84 h
    now = _dt.datetime(2026, 12, 17, 12, 1)
    assert dpu.fresh_hm_costs({"HM-B-S": 1}, set(), {"HM-B-S": times["HM-B-S"]}, now, 84) == set()
    assert dpu.fresh_hm_costs({"HM-B-S": 1}, set(), {"HM-B-S": times["HM-B-S"]}, now - _dt.timedelta(minutes=2),
                              84) == {"HM-B-S"}


def test_conftest_keeps_tests_off_the_live_cost_file():
    assert margin_pricing.hm_cost_times() == {}


# --- task #432: price_push.lock around the push -----------------------------------------------------------

def test_apply_holds_the_price_push_lock_during_the_push_and_releases_it(env, monkeypatch):
    import os
    import price_push_lock as ppl
    tmp_path, state, sent = env
    seen = []
    real = dpu.call

    def call(endpoint, payload=None):
        info = ppl.__dict__["_hcl"].read_lock(ppl.LOCK_FILE)
        seen.append((info or {}).get("pid"))
        return real(endpoint, payload)
    monkeypatch.setattr(dpu, "call", call)
    assert _run(monkeypatch, "--apply") == 0
    assert seen and set(seen) == {os.getpid()}
    assert not os.path.exists(ppl.LOCK_FILE)


def test_price_push_lock_released_when_the_push_raises(env, monkeypatch):
    import os
    import price_push_lock as ppl

    def boom(endpoint, payload=None):
        assert os.path.exists(ppl.LOCK_FILE)
        raise RuntimeError("Ozon down")
    monkeypatch.setattr(dpu, "call", boom)
    with pytest.raises(RuntimeError):
        _run(monkeypatch, "--apply")
    assert not os.path.exists(ppl.LOCK_FILE)


def test_dry_run_never_takes_the_price_push_lock(env, monkeypatch):
    import os
    import price_push_lock as ppl
    monkeypatch.setattr(ppl, "hold_for_prices", lambda *a, **k: pytest.fail("lock taken in a dry run"))
    _run(monkeypatch)
    assert not os.path.exists(ppl.LOCK_FILE)


def test_price_job_pushes_anyway_after_waiting_10_min(env, monkeypatch, capsys):
    import price_push_lock as ppl
    tmp_path, state, sent = env
    monkeypatch.setattr(ppl, "hold_for_prices",
                        lambda name, wait_s, **k: (False, {"name": "improve_content", "pid": 4242,
                                                           "started": "2026-12-19T07:31:05"}))
    assert _run(monkeypatch, "--apply") == 0
    out = capsys.readouterr().out
    assert "Price push lock held by improve_content (pid 4242, since 07:31) for 10 min - pushing anyway" in out
    assert sorted(u["offer_id"] for u in sent) == sorted(MS_IDS + HM_IDS)
