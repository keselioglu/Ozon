"""Health check new-products-all-products (2026-12-14): the 03:00 job read the M&S and H&M all-products pages."""
import json
from datetime import datetime

import health_all_products_check as h

NOW = datetime(2026, 12, 15, 11, 0)


def entry(**kw):
    e = {"read_at": "2026-12-15T03:12:00", "complete": True, "products_read": 9438, "pages_read": 236,
         "total_pages": 236, "candidates": [{"key": "a"}] * 3}
    e.update(kw)
    return e


def write(tmp_path, listing=None, status=None):
    if listing is not None:
        (tmp_path / h.LISTING_FILE).write_text(json.dumps(listing), encoding="utf-8")
    if status is not None:
        (tmp_path / h.STATUS_FILE).write_text(json.dumps(status), encoding="utf-8")


def test_both_read_today_is_ok(tmp_path):
    write(tmp_path, {"M&S": entry(), "H&M": entry(products_read=9970, pages_read=277, total_pages=277)})
    rc, lines = h.check(str(tmp_path), NOW)
    assert rc == 0
    assert lines == ["OK: M&S all-products page read 2026-12-15 03:12: 9,438 products on 236/236 pages, 3 not on Ozon yet",
                     "OK: H&M all-products page read 2026-12-15 03:12: 9,970 products on 277/277 pages, 3 not on Ozon yet"]


def test_problems(tmp_path):
    write(tmp_path, {"M&S": entry(read_at="2026-12-13T03:12:00"),
                     "H&M": entry(complete=False, pages_read=40, total_pages=277, stopped="blocked")})
    rc, lines = h.check(str(tmp_path), NOW)
    assert rc == 1
    assert lines[0].startswith("PROBLEM: M&S all-products page read 2026-12-13 03:12, 56 h ago (limit 30 h)")
    assert lines[1] == ("PROBLEM: H&M all-products page read 2026-12-15 03:12 only partly (40/277 pages, 9,438 "
                        "products; stopped: blocked)")
    write(tmp_path, {"M&S": entry(products_read=12)})
    rc, lines = h.check(str(tmp_path), NOW)
    assert rc == 1 and "only 12 products" in lines[0] and "layout may have changed" in lines[0]
    assert lines[1] == "PROBLEM: H&M all-products page never read (no entry in new_products_listing.json)"


def test_no_file_and_nothing_planned(tmp_path):
    rc, lines = h.check(str(tmp_path), NOW)
    assert rc == 1 and all("never read" in line for line in lines)
    write(tmp_path, status={"date": "2026-12-15", "state": "nothing_planned"})
    rc, lines = h.check(str(tmp_path), NOW)
    assert rc == 0 and "nothing to do" in lines[0]


def test_main_prints_and_returns(tmp_path, capsys):
    write(tmp_path, {"M&S": entry(), "H&M": entry()})
    assert h.main(["--dir", str(tmp_path), "--now", "2026-12-15T11:00:00"]) == 0
    assert capsys.readouterr().out.count("OK:") == 2
