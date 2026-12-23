"""Offline tests for health_products_check.py (task #400, health check `products-list`): the products list is
fresh and complete. No network, no writes outside tmp_path."""
import json
from datetime import datetime, timedelta
from pathlib import Path

import health_products_check as hc
import product_register as pr

ROOT = Path(__file__).resolve().parent.parent


def _row(brand, code, offers, group=None):
    return {"brand": brand, "code": code, "group": group or code, "name": None, "category": None, "url": None,
            "offers": offers, "first_seen": "2026-12-14T01:00:00", "cost": None, "checks": {}}


def _files(tmp_path, ms_rows=10, hm_rows=10, built=None, live_ms=10, live_hm=10):
    built = built or (datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds")
    products = {}
    for i in range(ms_rows):
        products[f"M&S:https://ms/{i}"] = _row("M&S", f"T{10000 + i}", [f"MS-T{10000 + i}-RED-36"])
    for i in range(hm_rows):
        art = f"{1234567000 + i}"
        products[f"H&M:{art}"] = _row("H&M", art, [f"HM-{art}-S"], art[:7])
    reg = tmp_path / "product_register.json"
    reg.write_text(json.dumps({"version": 1, "built_at": built, "live_sources": {}, "products": products}),
                   encoding="utf-8")
    ids = [f"MS-T{10000 + i}-RED-{s}" for i in range(live_ms) for s in (36, 38)]
    ids += [f"HM-{1234567000 + i}-{s}" for i in range(live_hm) for s in ("S", "M")]
    live = tmp_path / "catalog_live_offer_ids.json"
    live.write_text(json.dumps({"built": "2026-12-14T10:00:00", "count": len(ids), "offer_ids": ids}),
                    encoding="utf-8")
    return [f"--register={reg}", f"--live-ids={live}"]


def _run(args, capsys):
    rc = hc.main(args)
    return rc, capsys.readouterr().out.splitlines()


def test_fresh_valid_register_passes(tmp_path, capsys):
    rc, out = _run(_files(tmp_path), capsys)
    assert rc == 0 and out[-1] == "Products list OK"
    assert out[0].startswith("M&S: 10 rows; live list 20 offers in 10 T-codes / 10 colour groups (2026-12-14T10:00:00); "
                             "M&S: 10 products")
    assert out[1].startswith("H&M: 10 rows; live list 20 offers in 10 groups")
    assert not any(x.startswith("PROBLEM") for x in out)


def test_missing_register_fails(tmp_path, capsys):
    args = _files(tmp_path)
    (tmp_path / "product_register.json").unlink()
    rc, out = _run(args, capsys)
    assert rc == 1 and out[-1] == "Products list: 1 problem(s)"
    assert out[0].startswith("PROBLEM: product_register.json missing")


def test_stale_and_corrupt_register_fail(tmp_path, capsys):
    old = (datetime.now() - timedelta(hours=27)).isoformat(timespec="seconds")
    rc, out = _run(_files(tmp_path, built=old), capsys)
    assert rc == 1 and any("27 h old" in x and x.startswith("PROBLEM") for x in out)
    rc, out = _run(_files(tmp_path, built=(datetime.now() - timedelta(hours=25)).isoformat()), capsys)
    assert rc == 0                                                       # within 26 h
    args = _files(tmp_path)
    (tmp_path / "product_register.json").write_text("{broken", encoding="utf-8")
    rc, out = _run(args, capsys)
    assert rc == 1 and any("is corrupt" in x for x in out)
    _files(tmp_path, built="garbage")
    rc, out = _run(args, capsys)
    assert rc == 1 and any("no readable built_at" in x for x in out)


def test_brand_with_live_offers_but_no_rows_fails(tmp_path, capsys):
    rc, out = _run(_files(tmp_path, hm_rows=0), capsys)
    assert rc == 1
    assert "PROBLEM: H&M: 20 live offer(s) in catalog_live_offer_ids.json but no row in product_register.json" in out


def test_row_count_outside_ten_percent_fails(tmp_path, capsys):
    assert _run(_files(tmp_path, ms_rows=11), capsys)[0] == 0           # exactly +10% passes
    assert _run(_files(tmp_path, ms_rows=9), capsys)[0] == 0            # exactly -10%
    rc, out = _run(_files(tmp_path, ms_rows=12), capsys)
    assert rc == 1 and ("PROBLEM: M&S: 12 rows outside 9-11 (10 live T-codes to 10 live colour groups in "
                        "catalog_live_offer_ids.json, +-10%)") in out
    rc, out = _run(_files(tmp_path, hm_rows=8), capsys)
    assert rc == 1 and any(x.startswith("PROBLEM: H&M: 8 rows vs 10 live groups") for x in out)


def _colour_files(tmp_path, rows, codes=2, colours_per_code=(2, 3)):
    """M&S live list: `codes` T-codes with the given colours each (2 sizes per colour), `rows` M&S rows."""
    built = (datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds")
    ids = []
    for i in range(codes):
        for c in range(colours_per_code[i % len(colours_per_code)]):
            ids += [f"MS-T{20000 + i}-COL{c}-{s}" for s in (36, 38)]
    products = {f"M&S:https://ms/{k}": _row("M&S", f"T{20000 + k % codes}", [ids[k % len(ids)]])
                for k in range(rows)}
    products["H&M:1234567000"] = _row("H&M", "1234567000", ["HM-1234567000-S"], "1234567")
    ids.append("HM-1234567000-S")
    reg = tmp_path / "product_register.json"
    reg.write_text(json.dumps({"version": 1, "built_at": built, "live_sources": {}, "products": products}),
                   encoding="utf-8")
    live = tmp_path / "catalog_live_offer_ids.json"
    live.write_text(json.dumps({"built": "2026-12-23T01:09:51", "offer_ids": ids}), encoding="utf-8")
    return [f"--register={reg}", f"--live-ids={live}"]


def test_ms_one_row_per_colour_page_passes(tmp_path, capsys):
    # task #467 (2026-12-23): M&S rows are colour pages, so more rows than T-codes is right
    rc, out = _run(_colour_files(tmp_path, rows=5), capsys)
    assert rc == 0 and out[-1] == "Products list OK", out
    assert out[0].startswith("M&S: 5 rows; live list 10 offers in 2 T-codes / 5 colour groups")
    assert _run(_colour_files(tmp_path, rows=4), capsys)[0] == 0      # some colours share a page


def test_ms_too_few_rows_below_tcodes_fails(tmp_path, capsys):
    rc, out = _run(_colour_files(tmp_path, rows=9, codes=10, colours_per_code=(2,)), capsys)
    assert rc == 0                                                     # exactly T-codes -10%
    rc, out = _run(_colour_files(tmp_path, rows=8, codes=10, colours_per_code=(2,)), capsys)
    assert rc == 1 and ("PROBLEM: M&S: 8 rows outside 9-22 (10 live T-codes to 20 live colour groups in "
                        "catalog_live_offer_ids.json, +-10%)") in out


def test_ms_too_many_rows_above_colour_groups_fails(tmp_path, capsys):
    assert _run(_colour_files(tmp_path, rows=22, codes=10, colours_per_code=(2,)), capsys)[0] == 0
    rc, out = _run(_colour_files(tmp_path, rows=40, codes=10, colours_per_code=(2,)), capsys)  # one row per offer
    assert rc == 1 and any(x.startswith("PROBLEM: M&S: 40 rows outside 9-22") for x in out)


def test_hm_still_plus_minus_ten_percent_of_articles(tmp_path, capsys):
    rc, out = _run(_files(tmp_path, hm_rows=12), capsys)
    assert rc == 1 and "PROBLEM: H&M: 12 rows vs 10 live groups in catalog_live_offer_ids.json (outside +-10%)" in out
    assert any(x.startswith("H&M: 12 rows; live list 20 offers in 10 groups (") for x in out)
    assert _run(_files(tmp_path, hm_rows=11), capsys)[0] == 0


def test_helpers_that_raise_or_return_nothing_fail(tmp_path, capsys, monkeypatch):
    args = _files(tmp_path)

    def boom(*a, **k):
        raise ValueError("bad row")
    monkeypatch.setattr(pr, "products_rows", boom)
    rc, out = _run(args, capsys)
    assert rc == 1 and "PROBLEM: M&S: products_rows raised ValueError: bad row" in out
    monkeypatch.setattr(pr, "products_rows", lambda *a, **k: [])
    monkeypatch.setattr(pr, "products_summary", lambda *a, **k: {})
    rc, out = _run(args, capsys)
    assert rc == 1
    assert "PROBLEM: H&M: products_summary returned nothing" in out and "PROBLEM: H&M: products_rows returned nothing" in out


def test_missing_live_list_is_a_note_and_empty_brand_still_fails(tmp_path, capsys):
    args = _files(tmp_path)
    (tmp_path / "catalog_live_offer_ids.json").unlink()
    rc, out = _run(args, capsys)
    assert rc == 0 and any("row counts not compared" in x for x in out)
    _files(tmp_path, ms_rows=0)
    (tmp_path / "catalog_live_offer_ids.json").unlink()
    rc, out = _run(args, capsys)
    assert rc == 1 and any(x.startswith("PROBLEM: M&S: no rows") for x in out)


def test_on_a_register_built_by_product_register(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(pr, "category_for_name", lambda name: None)
    ids = ["MS-T61004100-SIYAH-36", "MS-T61004100-SIYAH-38", "HM-1234567001-S", "HM-1234567002-S"]
    (tmp_path / pr.LIVE_IDS_FILE).write_text(json.dumps({"built": datetime.now().isoformat(timespec="seconds"),
                                                         "offer_ids": ids}), encoding="utf-8")
    assert pr.refresh_from_local(repo=str(tmp_path))["ok"]
    rc, out = _run([f"--register={tmp_path / pr.REGISTER_FILE}", f"--live-ids={tmp_path / pr.LIVE_IDS_FILE}"], capsys)
    assert rc == 0, out


def test_check_writes_nothing(tmp_path, capsys):
    args = _files(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    hc.main(args)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_default_paths_and_no_network_imports():
    assert Path(hc.REGISTER) == ROOT / "product_register.json"
    assert Path(hc.LIVE_IDS) == ROOT / "catalog_live_offer_ids.json"
    assert hc.MAX_AGE_HOURS == 26 and hc.TOLERANCE == 0.10
    src = (ROOT / "health_products_check.py").read_text(encoding="utf-8")
    for bad in ("requests", "urllib", "http.client", "ozon_client", "playwright", "subprocess", "open(args.register, \"w"):
        assert bad not in src, bad


def _checks():
    data = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))
    return data.get("checks", data) if isinstance(data, dict) else data


def test_health_check_entry():
    checks = _checks()
    ids = [c["id"] for c in checks]
    assert ids.count("products-list") == 1
    check = checks[ids.index("products-list")]
    assert check["why"].startswith("The owner's Products tab and later daily jobs work from this one list")
    assert check["run"] == "python health_products_check.py"
    assert isinstance(check.get("timeout_s"), int) and check["timeout_s"] > 0
    assert check.get("enabled", True) is not False
    assert not check.get("pre_merge")                    # it checks live data, not code
    assert check.get("kind", "command") == "command"
    assert ids[-1] == "stock-levels"                     # the stock-levels tests keep it last
    assert (ROOT / "health_products_check.py").is_file()
