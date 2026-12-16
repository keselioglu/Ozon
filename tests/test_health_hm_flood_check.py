"""Offline tests for health_hm_flood_check.py (task #367, health check `new-products-hm-flood`). No network,
no writes outside tmp_path. Sample lines are real lines of the 2026-12-08 / 12-09 / 12-10 new-products logs.
The last tests run hm_candidates over a real hm_site.HMBrowser (fake page answering 403) and count its
log output, so a change to the log wording can't quietly make the check always pass. Since task #372 a
product page answering 403 gets one new H&M session and one retry, and 3 such products in a row stop the
H&M part (3 lines); listing pages answering 403 still stop after 20 (task #367)."""
import json
import sys
import types
from pathlib import Path

import pytest

import health_hm_flood_check as fc
import hm_catalog
import hm_site
import run_new_products as rnp
from ozon_mapping import TYPE_ID_PANTIES

ROOT = Path(__file__).resolve().parent.parent

LISTING_403 = ("[04:05:11]   ! H&M ev-kiyafetleri.html page 1 unreadable, skipping the rest of this section: "
               "/tr_tr/kadin/urune-gore-satin-al/ev-kiyafetleri.html: {'status': 403}")
PRODUCT_403 = ("[15:00:18]   ! H&M product 1364348001 unreadable: /tr_tr/productpage.1364348001.html: "
               "{'status': 403}")
PRODUCT_429 = ("[15:00:36]   ! H&M product 1364348002 unreadable: /tr_tr/productpage.1364348002.html: "
               "{'status': 429}")
PRODUCT_ABORT = ("[17:28:26]   ! H&M product 1303420001 unreadable: /tr_tr/productpage.1303420001.html: "
                 "{'status': 0, 'error': 'Error: Page.evaluate: AbortError: signal is aborted without ")
OTHER = [
    "[04:07:06] H&M: categories ['Pajama', 'T-Shirt', 'Underwear']",
    "[04:07:35]   H&M ev-kiyafetleri.html: read up to page 6/6",
    "[04:03:12]   ! could not re-read https://www.marksandspencer.com.tr/x-p-1403: HTTP 500",
    "[04:08:01]   ! H&M product 1403000001 unreadable: product 1403000001: unexpected page data",
    "Done. 10 updated, 0 failed.",
    "[08/12/2026  4:15:59,89] Finished with exit code 0 ",
]


def write_log(tmp_path, day, lines):
    p = tmp_path / fc.LOG_NAME.format(date=day)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


# --- counting -------------------------------------------------------------------------------------------

def test_counts_listing_and_product_403_and_429():
    assert fc.count_blocked([LISTING_403, PRODUCT_403, PRODUCT_429]) == 3


def test_ignores_other_lines_and_other_errors():
    assert fc.count_blocked(OTHER + [PRODUCT_ABORT]) == 0


def test_old_and_new_formats():
    # the bat's start line, Python's [HH:MM:SS] lines, and a line without a timestamp (stdout of a manual run)
    no_stamp = PRODUCT_403.split("] ", 1)[1]
    assert fc.count_blocked([no_stamp, "  ! H&M product 1 unreadable: /p.html: {'status': 403}"]) == 2
    # 403 inside a longer number (an article code) is not a status
    assert fc.count_blocked(["  ! H&M product 1314031001 unreadable: /tr_tr/productpage.1314031001.html: "
                             "{'status': 0}"]) == 0


def test_limit():
    assert fc.MAX_BLOCKED_READS == 40


@pytest.mark.parametrize("n,rc", [(0, 0), (12, 0), (39, 0), (40, 0), (41, 1), (1817, 1)])
def test_under_at_over_the_limit(tmp_path, n, rc):
    write_log(tmp_path, "2026-12-09", OTHER[:2] + [PRODUCT_403] * n + [PRODUCT_ABORT] + OTHER[2:])
    got, line = fc.check("2026-12-09", str(tmp_path))
    assert got == rc
    if rc:
        assert line == (f"PROBLEM: the new-products run sent {n} H&M read(s) that H&M answered 403 on 2026-12-09 "
                        f"(limit 40): the H&M block stop didn't work, and a flood like this got the 02:00 H&M "
                        f"stock job blocked (2026-12-10)")
    else:
        assert line == f"OK: {n} H&M read(s) answered 403 in the new-products log of 2026-12-09 (limit 40)"


def test_missing_log_is_ok(tmp_path):
    rc, line = fc.check("2026-11-01", str(tmp_path))
    assert rc == 0
    assert line == "OK: no new-products log for 2026-11-01 (log-new-products reports a missing run)"


def test_unreadable_log_is_a_problem(tmp_path):
    (tmp_path / fc.LOG_NAME.format(date="2026-12-09")).mkdir()     # a folder where the log should be
    rc, line = fc.check("2026-12-09", str(tmp_path))
    assert rc == 1 and line.startswith("PROBLEM: could not read new_products_daily_2026-12-09.log")


def test_bad_bytes_do_not_crash(tmp_path):
    p = tmp_path / fc.LOG_NAME.format(date="2026-12-09")
    p.write_bytes(b"\xff\xfe garbage \x81\n" + (PRODUCT_403 + "\n").encode("utf-8") * 41)
    assert fc.check("2026-12-09", str(tmp_path))[0] == 1


# --- main / CLI -----------------------------------------------------------------------------------------

def test_main_date_flag(tmp_path, capsys):
    write_log(tmp_path, "2026-12-08", [LISTING_403] * 12)
    write_log(tmp_path, "2026-12-09", [PRODUCT_403] * 1817)
    assert fc.main(["--date", "2026-12-08", "--log-dir", str(tmp_path)]) == 0
    assert fc.main(["--date", "2026-12-09", "--log-dir", str(tmp_path)]) == 1
    assert fc.main(["--date", "2026-12-07", "--log-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "OK: 12 H&M read(s) answered 403 in the new-products log of 2026-12-08 (limit 40)"
    assert out[1].startswith("PROBLEM: the new-products run sent 1817 H&M read(s)")
    assert out[2].startswith("OK: no new-products log for 2026-12-07")


def test_main_default_is_todays_local_date(tmp_path, monkeypatch, capsys):
    class FixedNow:
        @staticmethod
        def now():
            from datetime import datetime
            return datetime(2026, 12, 11, 11, 0)

        strptime = staticmethod(__import__("datetime").datetime.strptime)
    monkeypatch.setattr(fc, "datetime", FixedNow)
    write_log(tmp_path, "2026-12-11", [PRODUCT_403] * 41)
    assert fc.main(["--log-dir", str(tmp_path)]) == 1
    assert "on 2026-12-11" in capsys.readouterr().out


def test_bad_date_is_an_argparse_error():
    with pytest.raises(SystemExit) as ei:
        fc.main(["--date", "12/09/2026"])
    assert ei.value.code == 2


def test_default_log_dir_is_next_to_the_script():
    assert Path(fc.HERE) == ROOT
    assert Path(fc.log_path("2026-12-09")) == ROOT / "new_products_daily_2026-12-09.log"


def test_log_name_matches_the_bat_and_the_log_check():
    bat = (ROOT / "run_new_products.bat").read_text(encoding="utf-8", errors="replace")
    assert "set LOG=new_products_daily_%D%.log" in bat
    checks = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))["checks"]
    by_id = {c["id"]: c for c in checks}
    assert by_id["log-new-products"]["glob"] == fc.LOG_NAME
    flood = by_id["new-products-hm-flood"]
    assert flood["run"] == "python health_hm_flood_check.py"
    assert flood["why"] and not flood.get("pre_merge")
    assert flood.get("enabled", True) is not False


# --- the real log wording (hm_site message + run_new_products line) is what the check counts --------------

@pytest.mark.parametrize("blocked_kind,lines", [("productpage", 3), ("urune-gore", 20)])
def test_real_blocked_reads_log_lines_are_counted(tmp_path, monkeypatch, capsys, blocked_kind, lines):
    monkeypatch.setitem(sys.modules, "hm_inventory", types.SimpleNamespace(live_hm_articles=lambda: set()))
    monkeypatch.setattr(hm_catalog, "summarize_hit", lambda h: {"article": h["article"],
                                                                 "type_id": TYPE_ID_PANTIES, "price_try": 100})
    monkeypatch.setattr(hm_catalog, "skip_reason", lambda rec, live: None)
    monkeypatch.setattr(hm_catalog, "sellable_sizes", lambda rec: [1])
    monkeypatch.setattr(rnp, "hm_goal", lambda *a: 1000 * 1.5)
    monkeypatch.setattr(rnp, "price_ok", lambda *a: True)
    monkeypatch.setattr(hm_site.time, "sleep", lambda s: None)
    if blocked_kind == "urune-gore":         # 30 sections, each page 1 answering 403
        monkeypatch.setitem(rnp.HM_SECTIONS_FOR, "Underwear", [f"sec{i:02d}" for i in range(30)])
    listing = {"props": {"pageProps": {"plpProps": {"productListingSectionProps": {"productListingData": {
        "hits": [{"article": f"13{i:08d}"} for i in range(36)], "pagination": {"totalPages": 3}}}}}}}

    class Page:
        product_requests = 0

        def evaluate(self, _js, url):
            if "productpage" in url:
                Page.product_requests += 1
            if blocked_kind in url:
                return {"status": 403}
            return {"status": 200, "next": json.dumps(listing)}

        def goto(self, *_a, **_k):       # renew_session's home page (no response object: unknown, not blocked)
            return None

        def wait_for_timeout(self, _ms):
            pass

    hm = hm_site.HMBrowser()
    hm.page = Page()
    hm.home_state = {"status": 200, "title": "H&M", "blocked": False}
    monkeypatch.setattr(hm_site, "fresh_session", lambda page, log=print: {"status": 200, "title": "H&M",
                                                                            "blocked": False})
    report = {"hm_found": {}}
    rnp.hm_candidates(["Underwear"], {}, {}, report, hm)
    out = capsys.readouterr().out
    assert report["hm_blocked_reads"] == lines
    if blocked_kind == "productpage":       # task #372: 3 products, each tried after a new session
        assert report["hm_blocked"] and "hm_stopped" not in report
        assert Page.product_requests == 6
    else:                                   # task #367: listing 403s, 10 + fresh session + 10
        assert report["hm_stopped"]["reason"] == "blocked"
    write_log(tmp_path, "2026-12-11", out.splitlines())
    assert fc.count_blocked(out.splitlines()) == lines
    assert fc.check("2026-12-11", str(tmp_path), limit=lines - 1)[0] == 1
    assert fc.check("2026-12-11", str(tmp_path))[0] == 0
