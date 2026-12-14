"""Offline tests for product_register.py (task #400): the products list behind the app's Products tab, and
refresh_live_stock.py's additive ms_stock_last_run.json + products-list refresh. No Ozon, M&S or H&M call;
every file lives in tmp_path."""
import ast
import json
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import product_register as pr
import refresh_live_stock as rls

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 14, 9, 0, 0)

URL_A = "https://www.marksandspencer.com.tr/kadin-bordo-saten-pijama-takimi-10000001111111/"
URL_B = "https://www.marksandspencer.com.tr/kadin-yesil-saf-keten-bluz-10000002222222/"
URL_C = "https://www.marksandspencer.com.tr/erkek-beyaz-klasik-atlet-10000003333333/"
URL_OLD = "https://www.marksandspencer.com.tr/old-dead-page-10000009999999/"
A = ["MS-T07000105-BURGUNDY-L", "MS-T07000105-BURGUNDY-M", "MS-T07000105-BURGUNDY-S"]
B = ["MS-T52009734-KINGFISHER-36", "MS-T52009734-KINGFISHER-38"]
C = ["MARK-10000003333333-L"]
NO_URL = ["MS-T99999999-RED-40", "MS-T99999999-RED-42"]
H1 = ["HM-1234567001-M", "HM-1234567001-S"]
H2 = ["HM-1234567002-S"]
H3 = ["1-HM-7654321001-L"]
H4 = ["HM-7654321005"]
LIVE = A + B + C + NO_URL + H1 + H2 + H3 + H4 + ["OTHER-1"]


REAL_CATEGORY_FOR_NAME = pr.category_for_name


def _category(name):
    low = (name or "").lower()
    return "Pajama" if "pijama" in low else ("Blouse" if "bluz" in low else None)


@pytest.fixture(autouse=True)
def _stub_category(monkeypatch):
    """daily_plan.category_label_for_name loads the upload's cascade (pandas); a stub keeps these tests small."""
    monkeypatch.setattr(pr, "category_for_name", _category)


def _jsonl(path, rows):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def make_repo(tmp, live=LIVE, built="2026-12-14T03:10:00"):
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / pr.LIVE_IDS_FILE).write_text(json.dumps({"built": built, "count": len(live), "offer_ids": live}),
                                        encoding="utf-8")
    (tmp / "legacy_product_urls.csv").write_text(
        "﻿ID,Size,URL\n" + "".join(f"{o},x,{URL_A if o != A[0] else URL_OLD}\n" for o in A), encoding="utf-8")
    (tmp / "found_product_urls.csv").write_text(f"ID,URL\n{A[0]},{URL_A}\n", encoding="utf-8")
    (tmp / "products.csv").write_text(
        "﻿url,parent_sku,ms_article_code,gtin,name,description\n"
        f"{URL_A},10000001111111,T07000105,1,Saten Pijama Takımı,\"two\nlines, comma\"\n"
        f"{URL_A},10000001111111,T07000105,2,Saten Pijama Takımı,x\n"
        f"{URL_B},10000002222222,T52009734,3,Saf Keten Bluz,x\n"
        f"{URL_C},10000003333333,,4,Klasik Atlet,x\n", encoding="utf-8")
    _jsonl(tmp / pr.MS_COST_FILE, [
        {"date": "2026-12-12", "offer_id": A[2], "url": URL_A, "price": "999.90", "currency": "TRY"},
        {"date": "2026-12-14", "offer_id": A[1], "url": URL_A, "price": "1299.95", "currency": "TRY"},
        {"date": "2026-12-13", "offer_id": A[2], "url": URL_A, "price": "1099.95", "currency": "TRY"},
        {"date": "2026-12-14", "offer_id": B[0], "url": URL_B, "price": "bad", "currency": "TRY"}])
    _jsonl(tmp / pr.HM_COST_FILE, [
        {"date": "2026-12-14", "offer_id": H1[1], "url": "x", "price": 549.99, "currency": "TRY"}])
    (tmp / pr.HM_INVENTORY_FILE).write_text(json.dumps({"candidates": [
        {"article": "1234567001", "title": "Saten Pijama", "label": "Pajama"},
        {"article": "7654321001", "title": "Pamuklu Tişört", "label": "T-Shirt"}]}), encoding="utf-8")
    return tmp


def hm_run(tmp, decisions, failed=(), pushed=True, date="2026-12-14T05:11:19", reads=None):
    (tmp / pr.HM_LAST_RUN_FILE).write_text(json.dumps(
        {"date": date, "decisions": decisions, "read_failed_products": list(failed), "apply": True,
         "pushed": pushed}), encoding="utf-8")
    if reads is not None:
        (tmp / pr.HM_READS_FILE).write_text(json.dumps(
            {"version": 1, "date": date[:10], "updated_at": date, "products": {
                pn: {"arts": arts, "read_at": at, "res": {}} for pn, (arts, at) in reads.items()}}),
            encoding="utf-8")


HM_DECISIONS = {H1[0]: {"stock": 0, "why": "sold_out"}, H1[1]: {"stock": 2, "why": "in_stock"},
                H2[0]: {"stock": 1, "why": "few_left"}, H3[0]: {"stock": 0, "why": "colour_gone"}}
HM_READS = {"1234567": (["1234567001", "1234567002"], "2026-12-14T03:42:33"),
            "7654321": (["7654321001", "7654321005"], "2026-12-14T03:50:00")}


def ms_run(tmp, pages, stock, pushed=True, finished="2026-12-14T02:36:00", started=None, **lists):
    payload = rls.ms_last_run_payload(pages, stock, pushed=pushed, started_at=started or f"{finished[:10]}T01:00:30",
                                      now=datetime.fromisoformat(finished), **lists)
    (tmp / pr.MS_LAST_RUN_FILE).write_text(json.dumps(payload), encoding="utf-8")
    return payload


def page(offers, warning=None, failed=False):
    return {"offers": sorted(offers), "warning": warning, "read_failed": failed}


def refresh(tmp, now=NOW, **kw):
    res = pr.refresh_from_local(now=now, repo=str(tmp), **kw)
    assert res["ok"], res["error"]
    return res


# --- rows -----------------------------------------------------------------------------------------------

def test_ms_rows_grouped_by_url_and_hm_rows_by_article(tmp_path):
    repo = make_repo(tmp_path / "repo")
    res = refresh(repo)
    reg = json.loads((repo / pr.REGISTER_FILE).read_text(encoding="utf-8"))
    assert reg == res["register"]
    assert reg["version"] == 1 and reg["built_at"] == "2026-12-14T09:00:00"
    assert set(reg["products"]) == {f"M&S:{URL_A}", f"M&S:{URL_B}", f"M&S:{URL_C}", "M&S:offer:MS-T99999999-RED",
                                    "H&M:1234567001", "H&M:1234567002", "H&M:7654321001", "H&M:7654321005"}
    a = reg["products"][f"M&S:{URL_A}"]
    assert a["offers"] == sorted(A)          # legacy map + found_product_urls on top (A[0] moved to URL_A)
    assert (a["brand"], a["code"], a["group"], a["url"]) == ("M&S", "T07000105", "T07000105", URL_A)
    assert (a["name"], a["category"], a["first_seen"]) == ("Saten Pijama Takımı", "Pajama", "2026-12-14T09:00:00")
    assert a["cost"] == {"try": 1299.95, "date": "2026-12-14"}      # newest row among its offers
    assert a["checks"] == {}
    b = reg["products"][f"M&S:{URL_B}"]                              # products.csv by T-code
    assert b["offers"] == B and b["name"] == "Saf Keten Bluz" and b["category"] == "Blouse" and b["cost"] is None
    c = reg["products"][f"M&S:{URL_C}"]                              # legacy numeric SKU -> parent_sku
    assert c["offers"] == C and c["code"] == "MARK-10000003333333" and c["category"] is None
    n = reg["products"]["M&S:offer:MS-T99999999-RED"]                # no known URL
    assert n["offers"] == NO_URL and n["url"] is None and n["code"] == "T99999999"
    h = reg["products"]["H&M:1234567001"]
    assert (h["brand"], h["code"], h["group"], h["offers"]) == ("H&M", "1234567001", "1234567", H1)
    assert h["url"] == "https://www2.hm.com/tr_tr/productpage.1234567001.html"
    assert (h["name"], h["category"]) == ("Saten Pijama", "Pajama")
    assert h["cost"] == {"try": 549.99, "date": "2026-12-14"}
    assert reg["products"]["H&M:7654321001"]["offers"] == H3            # the 1-HM- prefix
    assert reg["live_sources"] == {b: {"source": pr.LIVE_IDS_FILE, "built": "2026-12-14T03:10:00"}
                                   for b in ("M&S", "H&M")}
    ms, hm = res["brands"]["M&S"], res["brands"]["H&M"]
    assert (ms["products"], ms["offers"], ms["joined"], ms["left"]) == (4, 8, 4, 0)
    assert (hm["products"], hm["groups"], hm["offers"], hm["joined"]) == (4, 2, 5, 4)
    assert pr.result_line(res) == ("Products list: M&S 4 products (+4, -0), H&M 4 products (+4, -0); "
                                   "saved product_register.json")
    assert not (repo / (pr.REGISTER_FILE + ".tmp")).exists() and not (repo / pr.LOCK_FILE).exists()


def test_new_offers_join_and_archived_ones_leave(tmp_path):
    repo = make_repo(tmp_path / "repo")
    refresh(repo)
    later = NOW + timedelta(hours=5)
    live = [o for o in LIVE if o not in B and o not in H2] + ["HM-1234567003-S", "MS-T52009734-KINGFISHER-40"]
    (repo / pr.LIVE_IDS_FILE).write_text(json.dumps({"built": "2026-12-14T13:00:00", "offer_ids": live}),
                                         encoding="utf-8")
    res = refresh(repo, now=later)
    reg = res["register"]["products"]
    assert "H&M:1234567002" not in reg                                   # archived on Ozon -> left
    assert reg["H&M:1234567003"]["first_seen"] == later.isoformat()      # new -> joined
    assert reg[f"M&S:{URL_B}"]["offers"] == ["MS-T52009734-KINGFISHER-40"]   # same page, other offers
    assert reg[f"M&S:{URL_A}"]["first_seen"] == NOW.isoformat()          # kept
    assert (res["brands"]["H&M"]["joined"], res["brands"]["H&M"]["left"]) == (1, 1)
    assert (res["brands"]["M&S"]["joined"], res["brands"]["M&S"]["left"]) == (0, 0)


def test_an_older_live_list_never_wins_and_no_list_keeps_the_rows(tmp_path):
    repo = make_repo(tmp_path / "repo")
    refresh(repo)
    # the M&S 01:00 job's own list (ms_stock_last_run.json pages) is fresher than the catalog file: it wins
    ms_run(repo, {URL_A: page(A)}, {o: 2 for o in A}, finished="2026-12-14T08:00:00", started="2026-12-14T07:00:00")
    res = refresh(repo)
    assert res["register"]["live_sources"]["M&S"] == {"source": pr.MS_LAST_RUN_FILE, "built": "2026-12-14T07:00:00"}
    ms_keys = [k for k, r in res["register"]["products"].items() if r["brand"] == "M&S"]
    assert ms_keys == [f"M&S:{URL_A}"] and res["brands"]["M&S"]["left"] == 3
    # no live list at all: the rows stay as they were
    (repo / pr.LIVE_IDS_FILE).unlink()
    (repo / pr.MS_LAST_RUN_FILE).unlink()
    res = refresh(repo)
    assert res["brands"]["H&M"]["products"] == 4 and res["brands"]["M&S"]["products"] == 1
    assert any("no live list" in n for n in res["notes"])


def test_locked_or_missing_products_csv_keeps_the_old_names(tmp_path):
    repo = make_repo(tmp_path / "repo")
    refresh(repo)
    (repo / "products.csv").unlink()
    res = refresh(repo)
    assert res["register"]["products"][f"M&S:{URL_B}"]["name"] == "Saf Keten Bluz"   # URL kept from the old row
    assert any("products.csv not readable" in n for n in res["notes"])


# --- results ----------------------------------------------------------------------------------------------

def test_ms_results_mapping(tmp_path):
    repo = make_repo(tmp_path / "repo")
    ms_run(repo, {URL_A: page(A), URL_B: page(B, "1 offer_id(s) had no matching size"),
                  URL_C: page(C, "fetch error: timeout", failed=True)},
           {A[0]: 1, A[1]: 2, A[2]: 0, B[0]: 1, B[1]: 0, C[0]: 0}, unmatched=[B[1]], wrong_url=[])
    reg = refresh(repo)["register"]["products"]
    a, b, c = (reg[f"M&S:{u}"]["checks"]["stock"] for u in (URL_A, URL_B, URL_C))
    assert a == {"last_at": "2026-12-14T02:36:00", "result": "in_stock", "via": "product_page", "job": "ms_nightly",
                 "last_good_at": "2026-12-14T02:36:00", "pushed": True,
                 "ozon_stock": {A[0]: 1, A[1]: 2, A[2]: 0}, "next_due": "2026-12-15T01:00:00", "detail": None}
    assert b["result"] == "few_left" and "1 size(s) not on the page" in b["detail"]
    assert c["result"] == "not_readable" and c["last_good_at"] is None and c["detail"].startswith("fetch error")
    assert c["ozon_stock"] == {C[0]: 0} and c["pushed"] is True        # a failed page is zeroed and pushed
    assert reg["M&S:offer:MS-T99999999-RED"]["checks"] == {}           # not read by the job: no check


def test_ms_sold_out_unverifiable_and_failed_push(tmp_path):
    repo = make_repo(tmp_path / "repo")
    ms_run(repo, {URL_A: page(A), URL_B: page(B)}, {A[0]: 2, A[1]: 2, A[2]: 2, B[0]: 1, B[1]: 1})
    refresh(repo)
    ms_run(repo, {URL_A: page(A), URL_B: page(B, "2 offer_id(s) left unchanged: no article code on the page")},
           {A[0]: 0, A[1]: 0, A[2]: 0}, finished="2026-12-15T02:30:00", failed_push=[A[2]], unverifiable=B)
    reg = refresh(repo, now=datetime(2026, 12, 15, 9, 0))["register"]["products"]
    a = reg[f"M&S:{URL_A}"]["checks"]["stock"]
    assert a["result"] == "sold_out" and a["pushed"] is False
    assert a["ozon_stock"] == {A[0]: 0, A[1]: 0, A[2]: 2}            # the failed offer keeps the last pushed value
    assert "push failed" in a["detail"]
    b = reg[f"M&S:{URL_B}"]["checks"]["stock"]
    assert b["result"] == "not_readable" and b["pushed"] is False
    assert b["ozon_stock"] == {B[0]: 1, B[1]: 1}                     # unchanged
    assert b["last_at"] == "2026-12-15T02:30:00" and b["last_good_at"] == "2026-12-14T02:36:00"


def test_hm_results_mapping(tmp_path):
    repo = make_repo(tmp_path / "repo")
    hm_run(repo, HM_DECISIONS, reads=HM_READS)
    reg = refresh(repo)["register"]["products"]
    h1 = reg["H&M:1234567001"]["checks"]["stock"]
    # task #401: H&M is checked around the clock now (rolling, every product within 72 h): next_due = last_at + 72 h
    assert h1 == {"last_at": "2026-12-14T03:42:33", "result": "in_stock", "via": "product_page", "job": "hm_nightly",
                  "last_good_at": "2026-12-14T03:42:33", "pushed": True, "ozon_stock": {H1[0]: 0, H1[1]: 2},
                  "next_due": "2026-12-17T03:42:33", "detail": "in_stock 1, sold_out 1"}
    assert reg["H&M:1234567002"]["checks"]["stock"]["result"] == "few_left"
    assert reg["H&M:7654321001"]["checks"]["stock"]["result"] == "gone"
    h4 = reg["H&M:7654321005"]["checks"]["stock"]
    assert h4["result"] == "size_not_matched" and h4["pushed"] is False and h4["ozon_stock"] == {}
    assert h4["last_at"] == "2026-12-14T03:50:00"


def test_hm_not_readable_and_not_read(tmp_path):
    repo = make_repo(tmp_path / "repo")
    reads = {"1234567": HM_READS["1234567"]}                           # 7654321 failed: not in today's reads
    hm_run(repo, {k: v for k, v in HM_DECISIONS.items() if k not in H3}, failed=["7654321"], reads=reads)
    reg = refresh(repo)["register"]["products"]
    assert reg["H&M:7654321001"]["checks"]["stock"]["result"] == "not_readable"
    assert reg["H&M:7654321001"]["checks"]["stock"]["last_at"] == "2026-12-14T05:11:19"   # the file's date
    hm_run(repo, {H1[1]: {"stock": 2, "why": "in_stock"}}, reads=reads, date="2026-12-15T05:00:00")
    (repo / pr.HM_READS_FILE).write_text(json.dumps({"version": 1, "date": "2026-12-15", "products": {
        "1234567": {"arts": ["1234567001"], "read_at": "2026-12-15T02:10:00", "res": {}}}}), encoding="utf-8")
    reg = refresh(repo, now=datetime(2026, 12, 15, 9))["register"]["products"]
    assert reg["H&M:1234567002"]["checks"]["stock"]["last_at"] == "2026-12-14T03:42:33"   # not read: unchanged


def test_hm_run_not_pushed_is_not_imported(tmp_path):
    repo = make_repo(tmp_path / "repo")
    hm_run(repo, HM_DECISIONS, pushed=False, reads=HM_READS)
    res = refresh(repo)
    assert all(not r["checks"] for r in res["register"]["products"].values())
    assert any("not pushed" in n for n in res["notes"])


def test_an_older_02_00_import_never_overwrites_a_newer_check(tmp_path):
    repo = make_repo(tmp_path / "repo")
    refresh(repo)
    reg = pr.load(str(repo))
    newer = {"last_at": "2026-12-14T08:30:00", "result": "sold_out", "via": "category_page", "job": "hm_rolling",
             "last_good_at": "2026-12-14T08:30:00", "pushed": True, "ozon_stock": {H1[0]: 0, H1[1]: 0},
             "next_due": "2026-12-17T08:30:00", "detail": None}
    assert pr.record_check(reg, "H&M:1234567001", "stock", **newer)
    assert pr.save(reg, str(repo)) is None
    hm_run(repo, HM_DECISIONS, reads=HM_READS)                          # read 03:42, decided 05:11
    reg = refresh(repo)["register"]["products"]
    assert reg["H&M:1234567001"]["checks"]["stock"] == newer            # untouched
    assert reg["H&M:1234567002"]["checks"]["stock"]["result"] == "few_left"   # the others are imported
    assert refresh(repo)["register"]["products"]["H&M:1234567002"]["checks"]["stock"]["last_at"] == \
        "2026-12-14T03:42:33"                                           # re-importing the same run is a no-op


# --- rebuild when a job file is newer than the list (review of attempt 1) ---------------------------------

def _set_mtime(repo, when, names=None):
    ts = when.timestamp()
    for name in names if names is not None else os.listdir(repo):
        if (repo / name).exists():
            os.utime(repo / name, (ts, ts))


def test_needs_rebuild_basics(tmp_path):
    for name in (pr.HM_LAST_RUN_FILE, pr.HM_READS_FILE, pr.MS_LAST_RUN_FILE, pr.LIVE_IDS_FILE):
        assert name in pr.REBUILD_INPUT_FILES
    assert pr.REGISTER_FILE not in pr.REBUILD_INPUT_FILES and pr.LOCK_FILE not in pr.REBUILD_INPUT_FILES
    repo = tmp_path / "repo"
    repo.mkdir()
    for bad in (None, {}, "x", {"version": 1, "products": {}}, {"version": 1, "products": {}, "built_at": "?"},
                {"version": 2, "products": {}, "built_at": "2026-12-14T09:00:00"}):
        assert pr.needs_rebuild(bad, str(repo)) is True                   # missing / corrupt / no built_at
    reg = pr.empty_register(NOW)
    assert pr.needs_rebuild(reg, str(repo)) is False                      # no inputs at all: nothing newer
    for name in pr.REBUILD_INPUT_FILES:                                   # each input counts on its own
        (repo / name).write_text("x", encoding="utf-8")
        _set_mtime(repo, NOW - timedelta(minutes=1), [name])
        assert pr.needs_rebuild(reg, str(repo)) is False, name
        _set_mtime(repo, NOW + timedelta(seconds=1), [name])
        assert pr.needs_rebuild(reg, str(repo)) is True, name
        _set_mtime(repo, NOW - timedelta(minutes=1), [name])
    (repo / "unrelated.json").write_text("x", encoding="utf-8")
    _set_mtime(repo, NOW + timedelta(hours=1), ["unrelated.json", pr.REGISTER_FILE])
    assert pr.needs_rebuild(reg, str(repo)) is False                      # only the job files count
    assert pr.needs_rebuild(reg, str(repo), inputs=["unrelated.json"]) is True
    assert pr.needs_rebuild(reg, str(tmp_path / "no such folder")) is False


def test_the_02_00_checks_reach_the_list_through_needs_rebuild(tmp_path):
    """Review of attempt 1: the 01:00 job rebuilds the list before the 02:00 H&M job writes its files, so
    without a later rebuild the H&M rows kept the day before's checks and were all overdue from 08:00.
    (H&M is rolling since task #401; this keeps the nightly 02:00 setting to test the rebuild itself.)"""
    repo = make_repo(tmp_path / "repo")
    (repo / pr.SETTINGS_FILE).write_text(json.dumps({"H&M": {"stock": {"mode": "nightly", "cycle_hours": 24,
                                                                      "overdue_grace_hours": 6}}}), encoding="utf-8")
    hm_run(repo, HM_DECISIONS, reads=HM_READS)                            # day 1: read 03:42 / 03:50
    _set_mtime(repo, datetime(2026, 12, 14, 5, 12))
    refresh(repo, now=datetime(2026, 12, 14, 9))
    reg = refresh(repo, now=datetime(2026, 12, 15, 1, 40))["register"]   # day 2: the 01:00 M&S job's rebuild
    assert not pr.needs_rebuild(reg, str(repo))
    view = datetime(2026, 12, 15, 10)
    assert pr.products_summary(reg, "H&M", view)["overdue"] == 4          # day 1 checks: due 02:00 + 6 h grace
    reads = {"1234567": (["1234567001", "1234567002"], "2026-12-15T02:10:00"),
             "7654321": (["7654321001", "7654321005"], "2026-12-15T02:20:00")}
    hm_run(repo, HM_DECISIONS, reads=reads, date="2026-12-15T03:42:00")   # day 2: the 02:00 H&M job
    _set_mtime(repo, datetime(2026, 12, 15, 3, 42), [pr.HM_LAST_RUN_FILE, pr.HM_READS_FILE])
    assert pr.needs_rebuild(reg, str(repo)) is True
    reg = refresh(repo, now=datetime(2026, 12, 15, 9, 55))["register"]
    s = pr.products_summary(reg, "H&M", view)
    assert (s["overdue"], s["checked_24h"], s["products"]) == (0, 4, 4)
    assert reg["products"]["H&M:1234567001"]["checks"]["stock"]["next_due"] == "2026-12-16T02:00:00"
    assert not pr.needs_rebuild(reg, str(repo))


def test_the_hm_bat_rebuilds_the_list_and_keeps_the_jobs_exit_code():
    lines = [ln.strip() for ln in (ROOT / "run_hm_stock_update.bat").read_text(encoding="utf-8").splitlines()]
    cmds = [ln for ln in lines if ln and not ln.upper().startswith("REM")]
    i = cmds.index("%PY% -u refresh_hm_stock.py --apply >> %LOG% 2>&1")
    assert cmds[i + 1:] == ["set RC=%errorlevel%", "%PY% -u product_register.py >> %LOG% 2>&1",
                            "echo [%date% %time%] Finished with exit code %RC% >> %LOG%"]


def test_resume_helper_still_sees_a_blocked_hm_run_with_the_products_list_line(monkeypatch):
    import resume_cut_off_jobs as rc
    # task #401: the 02:00 job left the resume helper (RETRY_WHEN_BLOCKED is empty); the logic is kept
    monkeypatch.setattr(rc, "RETRY_WHEN_BLOCKED", frozenset({"OzonSales_DailyHMStockUpdate"}))
    log = ("[14/12/2026  2:00:01,96] Starting H&M stock refresh \n"
           "Read 300 of 980 H&M product(s); 680 failed.\n"
           "ABORT: 69% of H&M products could not be read - nothing pushed\n"
           "M&S: 2,419 products (2,299 groups, 12,958 offers); live list x (y); stock checks imported 0\n"
           "Products list: M&S 2,419 products (+0, -0), H&M 1,792 products (+0, -0); saved product_register.json\n"
           "[14/12/2026  3:28:11,40] Finished with exit code 2 \n")
    state = rc.job_log_state("OzonSales_DailyHMStockUpdate", log)
    assert state["state"] == "blocked" and state["ended_at"] == "03:28:11"
    ok = log.replace("ABORT: 69% of H&M products could not be read - nothing pushed\n", "Done. 900 offers\n") \
            .replace("exit code 2", "exit code 0")
    assert rc.job_log_state("OzonSales_DailyHMStockUpdate", ok)["state"] == "finished"
    assert re.search(r"Finished with exit code 0\s*$", ok.strip().splitlines()[-1])


# --- next due / overdue / settings ----------------------------------------------------------------------

def test_nightly_next_due_and_is_overdue():
    ms = pr.DEFAULT_SETTINGS["M&S"]
    assert pr.next_due_after("2026-12-14T02:36:00", ms) == datetime(2026, 12, 15, 1, 0)
    assert pr.next_due_after("2026-12-14T00:30:00", ms) == datetime(2026, 12, 14, 1, 0)
    assert pr.next_due_after("2026-12-14T01:00:00", ms) == datetime(2026, 12, 15, 1, 0)
    assert pr.next_due_after(None, ms) is None
    rolling = {"stock": {"mode": "rolling", "cycle_hours": 72, "overdue_grace_hours": 2, "nightly_at": "02:00"}}
    assert pr.next_due_after("2026-12-14T02:36:00", rolling) == datetime(2026, 12, 17, 2, 36)
    row = {"first_seen": "2026-12-13T09:00:00",
           "checks": {"stock": {"last_at": "2026-12-14T02:36:00", "next_due": "2026-12-15T01:00:00"}}}
    assert not pr.is_overdue(row, ms, datetime(2026, 12, 15, 7, 0, 0))      # due + 6 h grace: not yet
    assert pr.is_overdue(row, ms, datetime(2026, 12, 15, 7, 0, 1))
    never = {"first_seen": "2026-12-14T09:00:00", "checks": {}}             # never checked: due one cycle in
    assert not pr.is_overdue(never, ms, datetime(2026, 12, 15, 15, 0))
    assert pr.is_overdue(never, ms, datetime(2026, 12, 15, 15, 0, 1))
    assert not pr.is_overdue({}, ms, NOW) and not pr.is_overdue(None, None, None)


def test_settings_defaults_override_and_invalid_file(tmp_path):
    assert pr.settings(str(tmp_path)) == pr.DEFAULT_SETTINGS
    assert pr.DEFAULT_SETTINGS["M&S"]["stock"] == {"mode": "nightly", "cycle_hours": 24, "overdue_grace_hours": 6,
                                                   "nightly_at": "01:00"}
    assert pr.DEFAULT_SETTINGS["H&M"]["stock"]["nightly_at"] == "02:00"
    f = tmp_path / pr.SETTINGS_FILE
    f.write_text(json.dumps({"H&M": {"stock": {"mode": "rolling", "cycle_hours": 72}}}), encoding="utf-8")
    cfg = pr.settings(str(tmp_path))
    assert cfg["H&M"]["stock"] == dict(pr.DEFAULT_SETTINGS["H&M"]["stock"], mode="rolling", cycle_hours=72)
    assert cfg["M&S"] == pr.DEFAULT_SETTINGS["M&S"]
    assert pr.cycle_hours("H&M", cfg) == 72 and pr.cycle_hours("M&S", cfg) == 24
    for bad in ("{not json", "[1, 2]", json.dumps({"M&S": {"stock": {"cycle_hours": -1}}}),
                json.dumps({"H&M": {"stock": {"nightly_at": "25:00"}}}), json.dumps({"M&S": {"stock": "x"}})):
        f.write_text(bad, encoding="utf-8")
        assert pr.settings(str(tmp_path)) == pr.DEFAULT_SETTINGS, bad
    assert pr.DEFAULT_SETTINGS["M&S"]["stock"]["cycle_hours"] == 24       # never mutated by a merge


# --- costs ----------------------------------------------------------------------------------------------

def test_newest_cost_per_offer_from_the_file_tail(tmp_path):
    path = tmp_path / "price_history.jsonl"
    head = [{"date": "2026-12-30", "offer_id": "MS-OLD-1", "price": "1.00", "currency": "TRY"}]   # outside the tail
    body = [{"date": "2026-12-12", "offer_id": "MS-A-1", "price": "100", "currency": "TRY"},
            {"date": "2026-12-14", "offer_id": "MS-A-1", "price": "120.5", "currency": "TRY"},
            {"date": "2026-12-13", "offer_id": "MS-A-1", "price": "110", "currency": "TRY"},
            {"date": "2026-12-14", "offer_id": "MS-B-1", "price": "50", "currency": "USD"},
            {"date": "2026-12-14", "offer_id": "MS-C-1", "price": 0, "currency": "TRY"}]
    text_head = "".join(json.dumps(r) + "\n" for r in head) + "x" * 5000 + "\n"
    text_body = "".join(json.dumps(r) + "\n" for r in body) + "{broken\n"
    path.write_text(text_head + text_body, encoding="utf-8")
    costs = pr.latest_costs(str(path), tail_bytes=len(text_body) + 10)
    assert costs == {"MS-A-1": ("2026-12-14", 120.5)}
    assert pr.latest_costs(str(tmp_path / "missing.jsonl")) == {}
    assert pr.latest_costs(str(path))["MS-OLD-1"] == ("2026-12-30", 1.0)   # whole file when it is small


# --- lock, save, checks extension -------------------------------------------------------------------------

def test_atomic_save_under_the_lock(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    seen = []
    real_replace = os.replace

    def spy(src, dst):
        seen.append((os.path.basename(src), os.path.basename(dst), (repo / pr.LOCK_FILE).exists()))
        return real_replace(src, dst)
    monkeypatch.setattr(os, "replace", spy)
    refresh(repo)
    assert ("product_register.json.tmp", "product_register.json", True) in seen   # written while locked
    assert not (repo / pr.LOCK_FILE).exists() and not (repo / "product_register.json.tmp").exists()
    reg = pr.load(str(repo))
    assert pr.save(reg, str(repo)) is None and seen[-1][2] is True


def test_a_dead_lock_is_taken_over_and_a_held_lock_is_waited_for(tmp_path, capsys):
    repo = make_repo(tmp_path / "repo")
    lock = repo / pr.LOCK_FILE
    lock.write_text(json.dumps({"pid": 0, "name": "x", "started": "?", "started_ts": time.time()}), encoding="utf-8")
    refresh(repo)
    assert "Products list lock: taking over a stale lock" in capsys.readouterr().out
    assert not lock.exists()
    (repo / pr.REGISTER_FILE).unlink()
    lock.write_text(json.dumps({"pid": os.getpid(), "name": "other job", "started": "now",
                                "started_ts": time.time()}), encoding="utf-8")
    res = pr.refresh_from_local(now=NOW, repo=str(repo), wait_s=0)
    assert res["ok"] is False and "product_register.lock" in res["error"] and res["saved"] is False
    assert not (repo / pr.REGISTER_FILE).exists() and lock.exists()     # someone else's lock is left alone
    assert pr.result_line(res).startswith("Products list not updated: product_register.lock")
    assert "product_register.lock" in pr.save(pr.empty_register(NOW), str(repo), wait_s=0)


def test_record_check_adds_price_without_touching_stock_and_due_rows(tmp_path):
    repo = make_repo(tmp_path / "repo")
    hm_run(repo, HM_DECISIONS, reads=HM_READS)
    reg = refresh(repo)["register"]
    stock = json.loads(json.dumps(reg["products"]["H&M:1234567001"]["checks"]["stock"]))
    assert pr.record_check(reg, "H&M:1234567001", "price", last_at=NOW, result="pushed", next_due="2026-12-15T05:00:00")
    checks = reg["products"]["H&M:1234567001"]["checks"]
    assert checks["stock"] == stock
    assert checks["price"] == {"last_at": "2026-12-14T09:00:00", "result": "pushed", "next_due": "2026-12-15T05:00:00"}
    assert pr.record_check(reg, "H&M:1234567001", "price", result="failed")      # merges into the same check
    assert checks["price"]["result"] == "failed" and checks["price"]["last_at"] == "2026-12-14T09:00:00"
    assert not pr.record_check(reg, "H&M:nope", "price", result="x")
    assert not pr.record_check(None, "H&M:1234567001", "price")
    due = pr.due_rows(reg, "price", datetime(2026, 12, 15, 5, 0))
    assert due[-1] == "H&M:1234567001" and len(due) == len(reg["products"])  # never checked first, then due
    assert "H&M:1234567001" not in pr.due_rows(reg, "price", datetime(2026, 12, 15, 4, 59))
    stock_due = pr.due_rows(reg, "stock", datetime(2026, 12, 14, 23, 0))
    assert "H&M:1234567001" not in stock_due and f"M&S:{URL_A}" in stock_due
    assert pr.due_rows(None, "stock", NOW) == []


def test_dry_run_writes_nothing_and_the_cli(tmp_path, capsys):
    repo = make_repo(tmp_path / "repo")
    res = pr.refresh_from_local(now=NOW, repo=str(repo), dry_run=True)
    assert res["ok"] and res["dry_run"] and not res["saved"] and res["brands"]["M&S"]["products"] == 4
    assert not (repo / pr.REGISTER_FILE).exists() and not (repo / pr.LOCK_FILE).exists()
    before = sorted(p.name for p in repo.iterdir())
    assert pr.main(["--dry-run", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "Products list: M&S 4 products (+4, -0), H&M 4 products (+4, -0); dry run, nothing saved"
    assert sorted(p.name for p in repo.iterdir()) == before
    assert pr.main(["--repo", str(repo)]) == 0
    assert capsys.readouterr().out.splitlines()[-1].endswith("; saved product_register.json")
    assert (repo / pr.REGISTER_FILE).exists()


def test_load_with_status(tmp_path):
    assert pr.load_with_status(str(tmp_path)) == (None, "missing")
    (tmp_path / pr.REGISTER_FILE).write_text("{broken", encoding="utf-8")
    assert pr.load_with_status(str(tmp_path)) == (None, "corrupt")
    (tmp_path / pr.REGISTER_FILE).write_text(json.dumps({"version": 2, "products": {}}), encoding="utf-8")
    assert pr.load_with_status(str(tmp_path))[1] == "corrupt"
    (tmp_path / pr.REGISTER_FILE).write_text(json.dumps({"version": 1, "built_at": None, "products": {"x": 1}}),
                                             encoding="utf-8")
    reg, status = pr.load_with_status(str(tmp_path))
    assert status == "ok" and reg["products"] == {} and reg["live_sources"] == {}
    # a corrupt old file never stops a rebuild
    make_repo(tmp_path)
    (tmp_path / pr.REGISTER_FILE).write_text("{broken", encoding="utf-8")
    assert refresh(tmp_path)["brands"]["H&M"]["products"] == 4


# --- rules shared with other modules ----------------------------------------------------------------------

def test_offer_rules_match_the_job_modules():
    import daily_plan
    import ozon_mapping
    import warehouse_routing
    assert pr.MS_PREFIXES == warehouse_routing.MS_FAMILY_PREFIXES
    assert pr.HM_RE.pattern == daily_plan.HM_RE.pattern
    assert pr.MS_CODE_RE.pattern == ozon_mapping.ARTICLE_CODE_IN_OFFER_ID_RE.pattern
    import refresh_hm_stock
    for oid in ("HM-1234567001-S", "1-HM-7654321001-XS/S", "HM1-0160442007-3638", "HM-7654321005", "HM-12-S"):
        assert pr.hm_article(oid) == refresh_hm_stock.parse_offer(oid)[0], oid
    # (conftest points the jobs' files at tmp_path, so the names are compared)
    assert os.path.basename(refresh_hm_stock.DETAIL_FILE) == pr.HM_LAST_RUN_FILE
    assert os.path.basename(refresh_hm_stock.TODAY_READS_FILE) == pr.HM_READS_FILE
    assert os.path.basename(rls.MS_LAST_RUN_FILE) == pr.MS_LAST_RUN_FILE
    assert pr.brand_of("MS-T1") == "M&S" and pr.brand_of("HM-1") == "H&M" and pr.brand_of("X-1") is None
    assert pr.offer_stem("MS-T61004100-KAHVE-34") == "MS-T61004100-KAHVE"


def test_real_category_label_for_an_ms_name():
    # the real daily_plan cascade (the autouse stub replaces it for the other tests)
    assert REAL_CATEGORY_FOR_NAME("Kadın Yeşil Saf Keten Baskılı Rahat Bluz") == "Blouse"
    assert REAL_CATEGORY_FOR_NAME("") is None


def test_stdlib_only_and_no_network():
    src = (ROOT / "product_register.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    top = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            top.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            top.add((node.module or "").split(".")[0])
    assert top <= {"argparse", "copy", "csv", "json", "os", "re", "sys", "collections", "datetime", "hm_chrome_lock"}
    for bad in ("requests", "urllib", "http.client", "playwright", "pandas", "ozon_client", "tkinter", "subprocess"):
        assert bad not in src, bad
    for name in ("product_register.json", "product_register.lock", "product_register_settings.json",
                 "ms_stock_last_run.json"):
        assert name in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines(), name


# --- refresh_live_stock.py (01:00) --------------------------------------------------------------------------

MS_URL = "https://www.marksandspencer.com.tr/kadin-siyah-pijama-10000001234567/"
MS_IDS = {"MS-T61004100-SIYAH-36": 0, "MS-T61004100-SIYAH-38": 1, "MS-T61004100-SIYAH-40": 2,
          "MS-T61004100-SIYAH-42": 7}
MS_ROWS = [{"ms_article_code": "T61004100", "ms_article_code_source": "unique_product_id", "parent_sku": "P1",
            "size_label": f"{size} (UK {size - 28})", "stock_count": MS_IDS[f"MS-T61004100-SIYAH-{size}"]}
           for size in (36, 38, 40, 42)]


def _boom(*a, **k):
    raise AssertionError("no Ozon call in tests")


def _run_ms_job(monkeypatch, tmp_path, history, rows=MS_ROWS, failed=()):
    """refresh_live_stock.main() with fake Ozon / M&S (conftest puts ms_stock_last_run.json in tmp_path)."""
    monkeypatch.setattr(rls, "STOCK_SUMMARY_HISTORY", str(tmp_path / history))
    for name in ("REFETCH_LOG", "WRONG_URL_LOG", "UNMATCHED_SUMMARY_FILE", "WRONG_URL_SUMMARY_FILE"):
        monkeypatch.setattr(rls, name, str(tmp_path / os.path.basename(getattr(rls, name))))
    monkeypatch.setattr(rls, "call", _boom)
    monkeypatch.setattr(rls, "fetch_live_ms_identifiers", lambda: set(MS_IDS))
    monkeypatch.setattr(rls, "load_legacy_url_map", lambda: {o: MS_URL for o in MS_IDS})
    monkeypatch.setattr(rls, "load_pipeline_url_map", lambda live: {})

    def fake_live(oids):
        rls.NOT_CREATED_SKIPPED.clear()
        rls.SKU_BY_OFFER_ID.clear()
        return set(MS_IDS), len(MS_IDS)
    monkeypatch.setattr(rls, "fetch_live_offer_ids_matching", fake_live)
    monkeypatch.setattr(rls, "extract_product", lambda url: [dict(r) for r in rows])
    monkeypatch.setattr(rls.time, "sleep", lambda s: None)
    monkeypatch.setattr(rls, "build_routed_stock_updates",
                        lambda m: ([{"offer_id": o, "stock": s, "warehouse_id": 1} for o, s in m.items()], []))
    monkeypatch.setattr(rls, "snapshot_ozon_stock", lambda oids: {o: 5 for o in oids})
    monkeypatch.setattr(rls, "FAILED_OFFER_IDS", set())

    def fake_push(updates):
        rls.FAILED_OFFER_IDS.update(failed)
        return len(updates) - len(failed), len(failed)
    monkeypatch.setattr(rls, "push_stock_updates", fake_push)
    rls.main()


def test_refresh_live_stock_writes_ms_stock_last_run_and_the_products_list(tmp_path, monkeypatch, capsys):
    _run_ms_job(monkeypatch, tmp_path, "hist.jsonl", failed={"MS-T61004100-SIYAH-38"})
    assert rls.MS_LAST_RUN_FILE == str(tmp_path / "ms_stock_last_run.json")
    last = json.loads((tmp_path / "ms_stock_last_run.json").read_text(encoding="utf-8"))
    assert set(last) == {"version", "date", "started_at", "finished_at", "pushed", "pages", "stock", "failed_push",
                         "routing_skipped", "unverifiable", "wrong_url", "unmatched"}
    assert last["version"] == 1 and last["pushed"] is True
    assert last["pages"] == {MS_URL: {"offers": sorted(MS_IDS), "warning": None, "read_failed": False}}
    assert last["stock"] == {"MS-T61004100-SIYAH-36": 0, "MS-T61004100-SIYAH-38": 1, "MS-T61004100-SIYAH-40": 2,
                             "MS-T61004100-SIYAH-42": 2}          # capped, as pushed
    assert last["failed_push"] == ["MS-T61004100-SIYAH-38"] and last["unverifiable"] == []
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", last["finished_at"])
    assert not (tmp_path / "ms_stock_last_run.json.tmp").exists()
    # the products list, rebuilt in the same folder from the job's own live list
    reg = pr.load(str(tmp_path))
    row = reg["products"][f"M&S:{MS_URL}"]
    chk = row["checks"]["stock"]
    assert (chk["result"], chk["via"], chk["job"], chk["pushed"]) == ("in_stock", "product_page", "ms_nightly", False)
    assert chk["last_at"] == last["finished_at"]
    assert chk["ozon_stock"] == {"MS-T61004100-SIYAH-36": 0, "MS-T61004100-SIYAH-40": 2, "MS-T61004100-SIYAH-42": 2}
    assert chk["next_due"] == pr.iso(pr.next_nightly(datetime.fromisoformat(last["finished_at"]), "01:00"))
    out = capsys.readouterr().out.splitlines()
    assert "Products list: M&S 1 products (+1, -0), H&M 0 products (+0, -0); saved product_register.json" in out
    assert [x for x in out if x.startswith("Done.")] == ["Done. 3 updated, 1 failed, 0 skipped (no known URL)."]


def _history_line(path):
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    line = json.loads(lines[0])
    line.pop("finished_at")
    line.pop("examples")
    return line


def test_a_raising_products_list_leaves_the_done_line_and_history_unchanged(tmp_path, monkeypatch, capsys):
    _run_ms_job(monkeypatch, tmp_path, "normal.jsonl")
    normal_out = [x for x in capsys.readouterr().out.splitlines() if x.startswith("Done.")]
    normal = _history_line(tmp_path / "normal.jsonl")

    def boom(**kw):
        raise RuntimeError("register exploded")
    monkeypatch.setattr(pr, "refresh_from_local", boom)
    _run_ms_job(monkeypatch, tmp_path, "raising.jsonl")
    out = capsys.readouterr().out.splitlines()
    assert [x for x in out if x.startswith("Done.")] == normal_out == ["Done. 4 updated, 0 failed, 0 skipped (no known URL)."]
    assert _history_line(tmp_path / "raising.jsonl") == normal
    assert [x for x in out if x.startswith("WARNING")] == ["WARNING: products list not updated: RuntimeError: register exploded"]
    assert (tmp_path / "ms_stock_last_run.json").exists()          # the job's file is still written

    # a file that can't be written: one WARNING line too, nothing else changes
    monkeypatch.setattr(rls, "MS_LAST_RUN_FILE", str(tmp_path / "no-such-dir" / "ms_stock_last_run.json"))
    _run_ms_job(monkeypatch, tmp_path, "unwritable.jsonl")
    out = capsys.readouterr().out.splitlines()
    assert [x for x in out if x.startswith("Done.")] == normal_out
    assert len([x for x in out if x.startswith("WARNING: products list not updated: ")]) == 1
    assert _history_line(tmp_path / "unwritable.jsonl") == normal


def test_nothing_to_push_still_writes_the_last_run_file(tmp_path, monkeypatch, capsys):
    rows = [dict(r, ms_article_code=None, ms_article_code_source=None) for r in MS_ROWS]
    _run_ms_job(monkeypatch, tmp_path, "hist.jsonl", rows=rows)
    out = capsys.readouterr().out
    assert "Nothing to push." in out
    last = json.loads((tmp_path / "ms_stock_last_run.json").read_text(encoding="utf-8"))
    assert last["pushed"] is False and last["stock"] == {} and last["unverifiable"] == sorted(MS_IDS)
    assert list(last["pages"]) == [MS_URL]
    chk = pr.load(str(tmp_path))["products"][f"M&S:{MS_URL}"]["checks"]["stock"]
    assert chk["result"] == "not_readable" and chk["pushed"] is False and chk["ozon_stock"] == {}
