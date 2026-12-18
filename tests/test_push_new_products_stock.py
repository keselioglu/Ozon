"""push_new_products_stock.py (owner 2026-12-18): the 08:30 follow-up stock push for the day's new M&S offers."""
import json
import os
import re

import pytest

import install_new_products_stock_task as inst
import push_new_products_stock as pns

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_todays_new_ms_offer_ids_keeps_todays_ms_only():
    items = {"date": "2026-12-18", "new_offer_ids": ["MS-T1-BLACK-38", "HM-0821677001-S", "MARK-1-40", 5]}
    ids, reason = pns.todays_new_ms_offer_ids(items, "2026-12-18")
    assert reason is None and ids == ["MARK-1-40", "MS-T1-BLACK-38"]


@pytest.mark.parametrize("items", [None, [], {"date": "2026-12-17", "new_offer_ids": ["MS-T1-BLACK-38"]}])
def test_todays_new_ms_offer_ids_refuses_old_or_broken_files(items):
    ids, reason = pns.todays_new_ms_offer_ids(items, "2026-12-18")
    assert ids == [] and reason


def test_zero_stock_offer_ids_needs_a_sku_and_no_stock_anywhere():
    items = [
        {"offer_id": "A", "sku": 1, "stocks": {"stocks": [{"present": 0, "source": "fbs"}]}},
        {"offer_id": "B", "sku": 2, "stocks": {"stocks": [{"present": 2, "source": "fbs"}]}},
        {"offer_id": "C", "sku": 0, "stocks": {"stocks": []}},          # not created: Ozon refuses a push
        {"offer_id": "D", "sku": 4, "stocks": {}},
        {"offer_id": "E", "sku": 5, "stocks": {"stocks": [{"present": 0}, {"present": 1}]}},
    ]
    assert pns.zero_stock_offer_ids(items) == ["A", "D"]


def _run_main(tmp_path, monkeypatch, *, new_items, ozon_items, pages, argv=()):
    monkeypatch.chdir(tmp_path)
    (tmp_path / pns.NEW_ITEMS_LOG).write_text(json.dumps(new_items), encoding="utf-8")
    monkeypatch.setattr(pns, "read_ozon_items", lambda ids: [i for i in ozon_items if i["offer_id"] in ids])
    monkeypatch.setattr(pns, "url_map_for", lambda ids: {o: pages[o] for o in ids if o in pages})
    monkeypatch.setattr(pns.time, "sleep", lambda s: None)
    import refresh_live_stock as rls
    import warehouse_routing
    pushed = []
    monkeypatch.setattr(rls, "build_stock_updates_for_url",
                        lambda url, oids: ([{"offer_id": o, "stock": 5} for o in oids], [], [], None))
    monkeypatch.setattr(rls, "unverifiable_offer_ids", lambda pages=None: [])
    monkeypatch.setattr(warehouse_routing, "build_routed_stock_updates",
                        lambda stock: ([{"offer_id": o, "stock": s, "warehouse_id": 1} for o, s in stock.items()], []))
    monkeypatch.setattr(rls, "push_stock_updates", lambda rows: (pushed.extend(rows), (len(rows), 0))[1])
    rc = pns.main(list(argv))
    lines = (tmp_path / pns.HISTORY_FILE).read_text(encoding="utf-8").splitlines()
    return rc, pushed, json.loads(lines[-1])


def _today_utc():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _ozon(oid, present):
    return {"offer_id": oid, "sku": 9, "stocks": {"stocks": [{"present": present}]}}


def test_main_pushes_capped_stock_only_for_new_ms_offers_at_zero(tmp_path, monkeypatch, capsys):
    new = {"date": _today_utc(), "new_offer_ids": ["MS-T1-BLACK-38", "MS-T1-BLACK-40", "MS-T2-RED-S", "HM-1-S"]}
    ozon = [_ozon("MS-T1-BLACK-38", 0), _ozon("MS-T1-BLACK-40", 2), _ozon("MS-T2-RED-S", 0)]
    pages = {"MS-T1-BLACK-38": "u1", "MS-T1-BLACK-40": "u1"}             # MS-T2-RED-S has no URL
    rc, pushed, line = _run_main(tmp_path, monkeypatch, new_items=new, ozon_items=ozon, pages=pages)
    assert rc == 0
    assert [(r["offer_id"], r["stock"]) for r in pushed] == [("MS-T1-BLACK-38", 2)]   # capped 5 -> 2
    assert line["new_ms"] == 3 and line["zero_on_ozon"] == 2 and line["with_url"] == 1
    assert line["offers_pushed_ok"] == 1 and line["dry_run"] is False
    out = capsys.readouterr().out.strip().splitlines()
    assert re.match(r"^Done\. New products stock \d{4}-\d{2}-\d{2}:", out[-1])


def test_main_dry_run_pushes_nothing(tmp_path, monkeypatch, capsys):
    new = {"date": _today_utc(), "new_offer_ids": ["MS-T1-BLACK-38"]}
    rc, pushed, line = _run_main(tmp_path, monkeypatch, new_items=new, ozon_items=[_ozon("MS-T1-BLACK-38", 0)],
                                 pages={"MS-T1-BLACK-38": "u1"}, argv=["--dry-run"])
    assert rc == 0 and pushed == [] and line["dry_run"] is True
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith("Done (dry run). New products stock")


def test_main_old_file_ends_with_done_line(tmp_path, monkeypatch, capsys):
    rc, pushed, line = _run_main(tmp_path, monkeypatch, new_items={"date": "2000-01-01", "new_offer_ids": []},
                                 ozon_items=[], pages={})
    assert rc == 0 and pushed == [] and "not today" in line["note"]
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith("Done. New products stock")


def test_installer_xml_runs_the_bat_hidden_at_0830():
    xml = inst.build_task_xml(r"C:\Git\mands-product-crawl", "PC\\me", "apply", r"C:\Py\pythonw.exe")
    assert "<StartBoundary>2026-12-19T08:30:00</StartBoundary>" in xml
    assert "run_new_products_stock.bat&quot; apply" in xml or 'run_new_products_stock.bat" apply' in xml
    assert inst.TASK_NAME == "OzonSales_NewProductsStock"
    with pytest.raises(ValueError):
        inst.build_task_xml("C:\\r", "u", "push")


def test_health_checks_cover_the_task():
    with open(os.path.join(ROOT, "health_checks.json"), encoding="utf-8") as f:
        checks = {c["id"]: c for c in json.load(f)["checks"]}
    assert checks["job-new-products-stock"]["task"] == "OzonSales_NewProductsStock"
    log = checks["log-new-products-stock"]
    assert log["glob"] == "new_products_stock_{date}.log"
    assert any(re.search(p, "Done. New products stock 2026-12-18: 958 new", re.M) for p in log["must_match"])
    bat = open(os.path.join(ROOT, "run_new_products_stock.bat"), encoding="utf-8").read()
    assert "new_products_stock_%D%.log" in bat and "push_new_products_stock.py" in bat
