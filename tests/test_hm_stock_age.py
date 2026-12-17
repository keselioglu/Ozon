"""H&M stock age on the 'H&M stock (every 30 min)' card, in offers on sale or ready to sell, and the retired
02:00 card hidden while disabled (owner 2026-12-16). Offline: no Tk, no schtasks, no Ozon."""
import importlib.machinery
import importlib.util
import json
import os
from datetime import datetime

import hm_sale_status
import task_status

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOW = datetime(2026, 12, 16, 12, 0, 0)


def _load_app():
    loader = importlib.machinery.SourceFileLoader("planner_ui", os.path.join(ROOT, "planner_ui.pyw"))
    spec = importlib.util.spec_from_loader("planner_ui", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


app = _load_app()


def _row(art, last_good_at, sizes=("S", "M"), brand="H&M"):
    stock = {"last_good_at": last_good_at} if last_good_at else {"last_attempt": {"result": "not_readable"}}
    return {"brand": brand, "group": art[:7], "offers": [f"HM-{art}-{s}" for s in sizes],
            "checks": {"stock": stock}}


def _register():
    return {"products": {
        "H&M:a": _row("1111111001", "2026-12-16T09:00:00"),           # 3 h -> up to date (2 offers)
        "H&M:b": _row("2222222001", "2026-12-15T06:00:00"),           # 30 h -> 24-48 (2)
        "H&M:c": _row("3333333001", "2026-12-14T00:00:00"),           # 60 h -> 48-72 (2)
        "H&M:d": _row("4444444001", "2026-12-13T06:00:00"),           # 78 h -> 72-96 (2)
        "H&M:e": _row("5555555001", "2026-12-12T00:00:00", ("L",)),   # 108 h -> older than 96 (1)
        "H&M:f": _row("6666666001", None, ("XS",)),                   # never read (1)
        "M&S:x": {"brand": "M&S", "offers": ["MS-T1-10"],
                  "checks": {"stock": {"last_good_at": "2026-12-01T00:00:00"}}},   # not H&M: ignored
    }}


def test_age_buckets_per_offer_without_sale_status():
    age = task_status.hm_stock_age(_register(), NOW)
    assert age == {"offers": 10, "for_sale_known": False, "up_to_date": 2, "hours_24_48": 2,
                   "hours_48_72": 2, "hours_72_96": 2, "older_96": 2, "never": 1}


def test_only_offers_on_sale_or_ready_count_and_unknown_ones_are_never_read():
    for_sale = {"HM-1111111001-S", "HM-3333333001-M", "HM-9999999001-S"}   # the last has no register row
    age = task_status.hm_stock_age(_register(), NOW, for_sale=for_sale)
    assert age == {"offers": 3, "for_sale_known": True, "up_to_date": 1, "hours_24_48": 0,
                   "hours_48_72": 1, "hours_72_96": 0, "older_96": 1, "never": 1}


def test_age_none_without_hm_and_never_raises():
    assert task_status.hm_stock_age({"products": {}}, NOW) is None
    assert task_status.hm_stock_age(None, NOW) is None
    assert task_status.hm_stock_age({"products": {"x": "junk"}}, NOW) is None


def test_load_task_metrics_reads_register_and_sale_status(tmp_path):
    (tmp_path / "product_register.json").write_text(json.dumps(_register()), encoding="utf-8")
    metrics, errors = task_status.load_task_metrics(tmp_path, today="2026-12-16")
    assert errors == [] and metrics["hm_stock_age"]["offers"] == 10
    assert metrics["hm_stock_age"]["for_sale_known"] is False
    (tmp_path / "hm_sale_status.json").write_text(json.dumps({"version": 1, "built_at": "2026-12-16T11:40:00",
        "offers": {"HM-1111111001-S": "Продаётся", "HM-1111111001-M": "Готов к продаже",
                   "HM-2222222001-S": "Не продаётся"}}), encoding="utf-8")
    metrics, errors = task_status.load_task_metrics(tmp_path, today="2026-12-16")
    age = metrics["hm_stock_age"]
    assert errors == [] and age["offers"] == 2 and age["for_sale_known"] is True
    assert age["sale_status_built"] == "2026-12-16T11:40:00"


def test_card_metrics_text_and_levels():
    rows = app.hm_stock_age_metrics(task_status.hm_stock_age(_register(), NOW))
    assert rows == [("Up to date (last 24 h)", "2 offers", "good"),
                    ("Updated in 24-48 hours", "2 offers", "good"),
                    ("Updated in 48-72 hours", "2 offers", "good"),
                    ("Updated in 72-96 hours", "2 offers", "warning"),
                    ("Older than 96 h or never read", "2 offers", "warning")]
    assert [lvl for _, _, lvl in app.hm_stock_age_metrics(None)] == ["muted"] * 5
    ok = {"offers": 2, "up_to_date": 1, "hours_24_48": 0, "hours_48_72": 1, "hours_72_96": 0,
          "older_96": 0, "never": 0}
    assert [lvl for _, _, lvl in app.hm_stock_age_metrics(ok)] == ["good"] * 5   # all inside the 72 h cycle


def test_age_note():
    assert app.hm_stock_age_note(None) == (None, None)
    text, level = app.hm_stock_age_note({"offers": 7777, "for_sale_known": True,
                                         "sale_status_built": "2026-12-16T10:19:36"})
    assert text == "stock age: 7,777 H&M offers on sale or ready to sell (Ozon status 10:19)" and level == "muted"
    assert app.hm_stock_age_note({"offers": 5, "for_sale_known": False})[1] == "warning"


def _task(name, state="Ready"):
    return {"name": "\\" + name, "status": state, "state": state, "last_run": "12/16/2026 10:00:00 AM",
            "next_run": "12/16/2026 10:30:00 PM", "last_result_code": 0, "last_result_text": "Success",
            "ok": True}


def _status(hm_state):
    return {"today": "2026-12-16", "tasks": [_task("OzonSales_HMRollingStock"),
                                             _task("OzonSales_DailyHMStockUpdate", hm_state)],
            "task_metrics": {"hm_stock_age": {"offers": 1, "for_sale_known": True, "up_to_date": 1,
                                              "hours_24_48": 0, "hours_48_72": 0, "hours_72_96": 0,
                                              "older_96": 0, "never": 0,
                                              "sale_status_built": "2026-12-16T11:00:00"}}}


def test_retired_card_hidden_only_while_disabled():
    titles = [s["title"] for s in app.build_task_sections(_status("Disabled"), NOW)]
    assert titles == ["H&M stock (every 30 min)"]
    titles = [s["title"] for s in app.build_task_sections(_status("Ready"), NOW)]
    assert "H&M stock update" in titles


def test_rolling_card_has_eight_metrics_and_the_age_note():
    sec = app.build_task_sections(_status("Disabled"), NOW)[0]
    labels = [lbl for lbl, _, _ in sec["metrics"]]
    assert labels == ["URLs checked", "SKU stock checked", "SKU stock updated",
                      "Up to date (last 24 h)", "Updated in 24-48 hours", "Updated in 48-72 hours",
                      "Updated in 72-96 hours", "Older than 96 h or never read"]
    assert sec["metrics"][3][1] == "1 offers"
    assert sec["note"] == "stock age: 1 H&M offers on sale or ready to sell (Ozon status 11:00)"


# --- hm_sale_status.py (Ozon faked) ---------------------------------------------------------------------

def _fake_call(log):
    def call(path, params):
        log.append(path)
        if path == "/v3/product/list":
            return {"result": {"items": [
                {"product_id": 1, "offer_id": "HM-1111111001-S"},
                {"product_id": 2, "offer_id": "HM-1111111001-M", "archived": True},
                {"product_id": 3, "offer_id": "MS-T1-10"},
                {"product_id": 4, "offer_id": "1-HM-2222222001-L"}], "last_id": ""}}
        assert params["product_id"] == [1, 4]
        return {"items": [{"offer_id": "HM-1111111001-S", "statuses": {"status_name": "Продаётся"}},
                          {"offer_id": "1-HM-2222222001-L", "statuses": {"status_name": "Готов к продаже"}}]}
    return call


def test_read_and_refresh_once_an_hour(tmp_path):
    log = []
    doc, err = hm_sale_status._refresh_if_old(str(tmp_path), now=NOW, call=_fake_call(log))
    assert err is None and doc["offers"] == {"HM-1111111001-S": "Продаётся", "1-HM-2222222001-L": "Готов к продаже"}
    assert hm_sale_status.for_sale_ids(doc) == {"HM-1111111001-S", "1-HM-2222222001-L"}
    assert len(log) == 2
    hm_sale_status._refresh_if_old(str(tmp_path), now=datetime(2026, 12, 16, 12, 59), call=_fake_call(log))
    assert len(log) == 2                                   # 59 min old: no Ozon read
    hm_sale_status._refresh_if_old(str(tmp_path), now=datetime(2026, 12, 16, 13, 0), call=_fake_call(log))
    assert len(log) == 4                                   # 60 min: read again


def test_failed_read_keeps_the_old_file(tmp_path):
    hm_sale_status._refresh_if_old(str(tmp_path), now=NOW, call=_fake_call([]))

    def broken(path, params):
        raise RuntimeError("Ozon down")
    doc, err = hm_sale_status._refresh_if_old(str(tmp_path), now=datetime(2026, 12, 16, 14, 0), call=broken)
    assert "Ozon down" in err and doc["built_at"] == NOW.isoformat(timespec="seconds")


def test_tests_never_read_ozon_through_the_public_name():
    assert hm_sale_status.refresh_if_old() == (None, None)   # conftest stub
