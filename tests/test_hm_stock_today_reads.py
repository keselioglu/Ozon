"""Task #375: a second same-day refresh_hm_stock run reads only what is still missing.

2026-12-10/11: H&M blocked the 02:00 H&M stock run after 300-400 of ~980 products -> ABORT (exit 2),
nothing pushed, H&M cost for 39-46% -> the price job skipped H&M -> Overview H&M stock and price 0.
Today's good reads are now kept in hm_stock_reads_today.json; a later run the same day (the resume
helper starts a blocked run again) reads only the products that failed or weren't read, and makes its
decisions, the 20% abort and the push over the merged results.

Offline: a scripted fake page and fake Ozon calls; never Chrome, playwright, Ozon or a real sleep.
"""
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import refresh_hm_stock as rh

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = {"status": 403}


def ok_page(art):
    """A product page whose only colour is `art`, size S (code art + "002"), 499.99 TL."""
    return {"status": 200, "variations": {art: [[art + "002", "S"]]}, "prices": {art: 499.99}}


def ok_avail(pn, _n=0):
    return {"status": 200, "body": {"availability": [pn + "001002", pn + "002002"], "fewPieceLeft": []}}


class FakePage:
    """Stand-in for the Playwright page. page_fn(article, n) / avail_fn(pn, n), n = earlier reads of
    that article / pn. goto / wait_for_timeout are recorded."""

    def __init__(self, page_fn, avail_fn=ok_avail):
        self.page_fn, self.avail_fn = page_fn, avail_fn
        self.page_reads, self.avail_reads = Counter(), Counter()
        self.gotos, self.waits = [], []

    def evaluate(self, js, arg):
        if js == rh.JS_PAGE:
            n = self.page_reads[arg]
            self.page_reads[arg] += 1
            return self.page_fn(arg, n)
        if js == rh.JS_AVAIL:
            n = self.avail_reads[arg]
            self.avail_reads[arg] += 1
            return self.avail_fn(arg, n)
        raise AssertionError("unexpected script")

    def goto(self, url, wait_until=None, timeout=None):
        self.gotos.append(url)

    def wait_for_timeout(self, ms):
        self.waits.append(ms)


def products_of(n, start=1000000):
    return {f"{start + i:07d}": [f"{start + i:07d}001"] for i in range(n)}


def blocked_from(idx_from):
    """Products with index >= idx_from answer 403 on every read."""
    def page_fn(art, _n):
        return FORBIDDEN if int(art[:7]) - 1000000 >= idx_from else ok_page(art)
    return page_fn


def _boom(*_a, **_k):
    raise AssertionError("must not touch Ozon")


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    import archive_helpers
    import ozon_client
    import refresh_live_stock
    import warehouse_routing
    for mod in (ozon_client, rh, refresh_live_stock, warehouse_routing, archive_helpers):
        monkeypatch.setattr(mod, "call", _boom)
    rh.READ_STATS.clear()


class Job:
    """main() offline in tmp_path: the live offers, read_hm() and the Ozon push are fakes."""

    def __init__(self, monkeypatch, tmp_path, products):
        self.mp, self.tmp = monkeypatch, tmp_path
        self.products = products
        self.read_calls = []      # the products each read_hm() call got
        self.pushed = []
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(rh, "NOT_CREATED_SKIPPED", set())
        monkeypatch.setattr(rh, "FAILED_OFFER_IDS", set())
        monkeypatch.setattr(rh, "live_hm_offer_ids", lambda: list(self.offers()))
        monkeypatch.setattr(rh, "build_routed_stock_updates", lambda stock_map: (dict(stock_map), []))
        monkeypatch.setattr(rh, "snapshot_ozon_stock", lambda ids: {o: 0 for o in ids})
        monkeypatch.setattr(rh, "push_stock_updates",
                            lambda routed: (self.pushed.append(dict(routed)), (len(routed), 0))[1])
        monkeypatch.setattr(rh, "archive_offer_ids", _boom)
        monkeypatch.setattr(rh, "archive_offer_ids_individually", _boom)

    def offers(self):
        return [f"HM-{a}-S" for arts in self.products.values() for a in arts]

    def run(self, page, argv=("--apply",)):
        def fake_read_hm(prods):              # read_hm() without Chrome: same READ_STATS handling
            self.read_calls.append(dict(prods))
            rh.READ_STATS.clear()
            out, stats = rh.read_products(page, prods, sleep=lambda s: None, log=lambda m: None)
            rh.READ_STATS.update(stats)
            return out
        self.mp.setattr(rh, "read_hm", fake_read_hm)
        self.mp.setattr(sys, "argv", ["refresh_hm_stock.py"] + list(argv))
        return rh.main()

    def reads_file(self):
        return json.loads(Path(rh.TODAY_READS_FILE).read_text(encoding="utf-8"))

    def cost_rows(self):
        path = self.tmp / "hm_price_history.jsonl"
        if not path.exists():
            return []
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]

    def history(self):
        path = self.tmp / rh.HISTORY_FILE
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def detail(self):
        return json.loads((self.tmp / rh.DETAIL_FILE).read_text(encoding="utf-8"))


def today():
    return datetime.now().strftime("%Y-%m-%d")


# (1) + (2) the 2026-12-11 shape: run 1 blocked after 4 of 10, run 2 reads only the other 6 -------------

def test_the_file_is_in_the_run_folder_and_gitignored():
    assert Path(rh.TODAY_READS_FILE).name == "hm_stock_reads_today.json"
    assert rh.TODAY_READS_VERSION == 1
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "hm_stock_reads_today.json" in gi
    assert "*.tmp" in gi                  # the atomic write's hm_stock_reads_today.json.tmp


def test_run_1_aborts_and_keeps_its_4_good_reads(monkeypatch, tmp_path, capsys):
    job = Job(monkeypatch, tmp_path, products_of(10))
    monkeypatch.setattr(rh, "push_stock_updates", _boom)
    assert job.run(FakePage(blocked_from(4))) == 2
    out = capsys.readouterr().out
    assert "ABORT: 6/10 products could not be read (> 20%)" in out
    assert "already read earlier today" not in out
    data = job.reads_file()
    assert data["version"] == 1 and data["date"] == today()
    assert sorted(data["products"]) == sorted(products_of(10))[:4]       # only the good ones
    assert all("error" not in e["res"] for e in data["products"].values())
    assert len(job.cost_rows()) == 4
    assert job.history() == []                                           # aborted: no history line


def test_run_2_reads_only_the_6_missing_and_pushes_all_10(monkeypatch, tmp_path, capsys):
    products = products_of(10)
    job = Job(monkeypatch, tmp_path, products)
    monkeypatch.setattr(rh, "push_stock_updates", _boom)
    assert job.run(FakePage(blocked_from(4))) == 2
    capsys.readouterr()
    job.read_calls.clear()
    monkeypatch.setattr(rh, "push_stock_updates",
                        lambda routed: (job.pushed.append(dict(routed)), (len(routed), 0))[1])
    page = FakePage(lambda art, n: ok_page(art))
    assert job.run(page) == 0
    out = capsys.readouterr().out.splitlines()
    missing = sorted(products)[4:]
    # only the 6 products that failed were requested, each once
    assert set(page.page_reads) == {pn + "001" for pn in missing}
    assert all(v == 1 for v in page.page_reads.values())
    assert [sorted(c) for c in job.read_calls] == [missing]
    assert ("4 H&M product(s) already read earlier today (hm_stock_reads_today.json) - reading the other 6."
            in out)
    assert "Read 10 of 10 H&M product(s); 0 failed. (4 read earlier today)" in out
    assert "H&M cost captured for 10 of 10 live H&M offer(s) (100.0%) -> hm_price_history.jsonl" in out
    # decisions and the push over the merged results
    assert len(job.pushed) == 1 and job.pushed[0] == {o: rh.STOCK_IN for o in job.offers()}
    detail = job.detail()
    assert detail["pushed"] is True and detail["read_failed_products"] == []
    assert len(detail["decisions"]) == 10
    h = job.history()
    assert len(h) == 1
    h = h[0]
    assert (h["products_read"], h["products_read_failed"]) == (10, 0)
    assert (h["products_read_earlier_today"], h["products_read_this_run"]) == (4, 6)
    assert (h["hm_cost_captured"], h["hm_cost_share"]) == (10, 100.0)
    # exactly one cost row per offer_id for the day
    rows = [r for r in job.cost_rows() if r["date"] == today()]
    assert len(rows) == 10 == len({r["offer_id"] for r in rows})
    assert any(line.startswith("Done. {") for line in out)
    # the file now holds all 10, the 4 earlier ones with their first read_at
    data = job.reads_file()
    assert sorted(data["products"]) == sorted(products)


def test_run_2_still_blocked_aborts_over_the_merged_results(monkeypatch, tmp_path, capsys):
    products = products_of(10)
    job = Job(monkeypatch, tmp_path, products)
    monkeypatch.setattr(rh, "push_stock_updates", _boom)
    assert job.run(FakePage(blocked_from(2))) == 2              # 2 good, 8 failed
    # run 2: 4 more read fine, 4 still blocked -> 6 of 10 good, 4 failed = 40% -> still ABORT
    assert job.run(FakePage(blocked_from(6))) == 2
    out = capsys.readouterr().out
    assert "ABORT: 4/10 products could not be read (> 20%)" in out
    assert sorted(job.reads_file()["products"]) == sorted(products)[:6]
    assert len(job.detail()["read_failed_products"]) == 4
    # run 3: the last 4 -> 0 failed, push all 10
    monkeypatch.setattr(rh, "push_stock_updates",
                        lambda routed: (job.pushed.append(dict(routed)), (len(routed), 0))[1])
    page = FakePage(lambda art, n: ok_page(art))
    assert job.run(page) == 0
    assert set(page.page_reads) == {pn + "001" for pn in sorted(products)[6:]}
    assert len(job.pushed) == 1 and len(job.pushed[0]) == 10
    rows = job.cost_rows()
    assert len(rows) == 10 == len({r["offer_id"] for r in rows})
    h = job.history()[-1]
    assert (h["products_read_earlier_today"], h["products_read_this_run"], h["products_read"]) == (6, 4, 10)


# (3) another day's file is ignored -------------------------------------------------------------------

def test_a_file_from_yesterday_is_ignored(monkeypatch, tmp_path, capsys):
    products = products_of(5)
    job = Job(monkeypatch, tmp_path, products)
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    earlier = {pn: {"arts": arts, "read_at": "x", "res": {"sizes": {}, "prices": {}, "avail": set(),
                                                           "few": set(), "gone": True}}
               for pn, arts in products.items()}
    rh.save_today_reads({}, products, earlier, yesterday, path=rh.TODAY_READS_FILE)
    assert rh.load_today_reads(rh.TODAY_READS_FILE, yesterday)       # it is a valid file ...
    assert rh.load_today_reads(rh.TODAY_READS_FILE, today()) == {}   # ... but not today's
    page = FakePage(lambda art, n: ok_page(art))
    assert job.run(page) == 0
    assert set(page.page_reads) == {pn + "001" for pn in products}
    assert "already read earlier today" not in capsys.readouterr().out
    h = job.history()[-1]
    assert "products_read_earlier_today" not in h and h["products_read"] == 5
    assert job.reads_file()["date"] == today()                       # rewritten for today


# (4) a product with a new colour article is read again ----------------------------------------------

def test_a_product_with_a_new_colour_article_is_read_again(monkeypatch, tmp_path, capsys):
    products = products_of(3)
    job = Job(monkeypatch, tmp_path, products)
    assert job.run(FakePage(lambda art, n: ok_page(art)), argv=()) == 0       # dry run, all 3 read
    grown = "1000001"
    old = rh.load_today_reads(rh.TODAY_READS_FILE, today())[grown]
    # the earlier read has no sizes for the new colour: reused, decide() would call it colour_gone
    assert rh.decide("HM-1000001002-S", "1000001002", "S", old["res"]) == (rh.STOCK_OUT, "colour_gone")
    job.products = dict(products, **{grown: ["1000001001", "1000001002"]})   # a new colour went live

    def page_fn(art, n):
        return {"status": 200, "variations": {a: [[a + "002", "S"]] for a in ("1000001001", "1000001002")},
                "prices": {"1000001001": 499.99, "1000001002": 599.99}}
    page = FakePage(page_fn)
    assert job.run(page) == 0
    assert job.read_calls[-1] == {grown: ["1000001001", "1000001002"]}      # only the grown product
    assert sum(page.page_reads.values()) == 1
    assert job.pushed[0]["HM-1000001002-S"] == rh.STOCK_IN                   # not colour_gone
    assert job.detail()["decisions"]["HM-1000001002-S"] == {"stock": rh.STOCK_IN, "why": "in_stock"}
    assert job.reads_file()["products"][grown]["arts"] == ["1000001001", "1000001002"]
    # cost: the new offer got its row today, nobody got a second one (also not the re-read product's)
    rows = [r for r in job.cost_rows() if r["date"] == today()]
    ids = Counter(r["offer_id"] for r in rows)
    assert set(ids) == set(job.offers()) and len(job.offers()) == 4
    assert all(n == 1 for n in ids.values())
    assert next(r for r in rows if r["offer_id"] == "HM-1000001002-S")["price"] == 599.99


def test_reusable_reads_subset_rule():
    res = {"sizes": {}, "prices": {}, "avail": set(), "few": set()}
    saved = {"1": {"arts": ["1001", "1002"], "read_at": None, "res": res},
             "2": {"arts": ["2001"], "read_at": None, "res": res}}
    got = rh.reusable_reads(saved, {"1": ["1001"], "2": ["2001", "2002"], "3": ["3001"]})
    assert got == {"1": res}                     # 1: subset (an offer left); 2: grew; 3: never read
    assert rh.reusable_reads(saved, {"1": ["1001", "1002"]}) == {"1": res}
    assert rh.reusable_reads(None, {"1": ["1001"]}) == {}
    assert rh.reusable_reads({"1": "junk"}, {"1": ["1001"]}) == {}
    assert rh.reusable_reads(saved, {"1": []}) == {}


# (5) a corrupt file is ignored and the run goes on ---------------------------------------------------

@pytest.mark.parametrize("content", ["{not json", "[]", '{"version": 1, "date": "%s", "products": []}',
                                     '{"version": 2, "date": "%s", "products": {}}', ""])
def test_a_corrupt_file_is_ignored(monkeypatch, tmp_path, capsys, content):
    products = products_of(4)
    job = Job(monkeypatch, tmp_path, products)
    Path(rh.TODAY_READS_FILE).write_text(content.replace("%s", today()), encoding="utf-8")
    page = FakePage(lambda art, n: ok_page(art))
    assert job.run(page) == 0
    assert set(page.page_reads) == {pn + "001" for pn in products}
    assert "already read earlier today" not in capsys.readouterr().out
    assert sorted(job.reads_file()["products"]) == sorted(products)    # a valid file again


def test_malformed_entries_are_dropped_one_by_one(tmp_path):
    path = tmp_path / "reads.json"
    good = {"arts": ["1000000001"], "read_at": "2026-12-11T02:01:00",
            "res": {"sizes": {"1000000001": {"S": "1000000001002"}}, "prices": {"1000000001": 499.99},
                    "avail": ["1000000001002"], "few": []}}
    bad = {
        "a": "junk",
        "b": {"arts": [], "res": good["res"]},
        "c": {"arts": ["x"], "res": {"error": "page 403"}},
        "d": {"arts": ["x"], "res": dict(good["res"], avail="1000000001002")},
        "e": {"arts": ["x"], "res": dict(good["res"], sizes={"x": {"S": ["list"]}})},
        "f": {"arts": ["x"], "res": dict(good["res"], prices={"x": -5})},
        "g": {"arts": [1], "res": good["res"]},
        "h": {"arts": ["x"]},
    }
    path.write_text(json.dumps({"version": 1, "date": "2026-12-11",
                                "products": dict(bad, ok=good)}), encoding="utf-8")
    got = rh.load_today_reads(str(path), "2026-12-11")
    assert list(got) == ["ok"]
    assert got["ok"]["res"]["avail"] == {"1000000001002"} and got["ok"]["read_at"] == "2026-12-11T02:01:00"
    assert rh.load_today_reads(str(tmp_path / "missing.json"), "2026-12-11") == {}


def test_a_file_that_cannot_be_written_is_a_warning(monkeypatch, tmp_path, capsys):
    products = products_of(3)
    job = Job(monkeypatch, tmp_path, products)

    def no_write(*_a, **_k):
        raise PermissionError("locked")
    monkeypatch.setattr(rh, "save_today_reads", no_write)
    assert job.run(FakePage(lambda art, n: ok_page(art))) == 0
    out = capsys.readouterr().out
    assert "WARNING: could not write hm_stock_reads_today.json: locked" in out
    assert len(job.pushed) == 1 and len(job.pushed[0]) == 3


# (6) --reread reads everything ---------------------------------------------------------------------

def test_reread_reads_everything_and_rewrites_the_file(monkeypatch, tmp_path, capsys):
    products = products_of(5)
    job = Job(monkeypatch, tmp_path, products)
    assert job.run(FakePage(lambda art, n: ok_page(art)), argv=()) == 0
    first = job.reads_file()
    page = FakePage(lambda art, n: FORBIDDEN if art.startswith("1000004") else ok_page(art))
    assert job.run(page, argv=("--reread",)) == 0                   # 1 of 5 failed: 20%, no abort
    assert set(page.page_reads) == {pn + "001" for pn in products}
    assert "already read earlier today" not in capsys.readouterr().out
    data = job.reads_file()
    # rewritten from this run only: the product that failed now isn't kept from the earlier read
    assert sorted(data["products"]) == sorted(products)[:4]
    assert data["updated_at"] >= first["updated_at"]


# (7) everything already read: no read_hm (no Chrome, no H&M lock) -----------------------------------

def test_everything_already_read_does_not_open_h_and_m(monkeypatch, tmp_path, capsys):
    products = products_of(6)
    job = Job(monkeypatch, tmp_path, products)
    assert job.run(FakePage(lambda art, n: ok_page(art)), argv=()) == 0
    capsys.readouterr()
    monkeypatch.setattr(rh, "read_hm", lambda prods: pytest.fail("read_hm called with nothing to read"))
    monkeypatch.setattr(sys, "argv", ["refresh_hm_stock.py", "--apply"])
    assert rh.main() == 0
    out = capsys.readouterr().out.splitlines()
    assert ("6 H&M product(s) already read earlier today (hm_stock_reads_today.json) - reading the other 0."
            in out)
    assert "Nothing left to read: all 6 H&M product(s) were read earlier today." in out
    assert "Read 6 of 6 H&M product(s); 0 failed. (6 read earlier today)" in out
    assert len(job.pushed) == 1 and len(job.pushed[0]) == 6
    h = job.history()[-1]
    assert (h["products_read_earlier_today"], h["products_read_this_run"]) == (6, 0)
    assert (h["read_rewarms"], h["read_retried"], h["read_recovered"]) == (0, 0, 0)
    rows = job.cost_rows()
    assert len(rows) == 6 == len({r["offer_id"] for r in rows})      # the dry run's rows, no second one


# (8) errors are never saved; gone is saved and reused ------------------------------------------------

def test_errors_are_never_saved_and_gone_is_reused(monkeypatch, tmp_path, capsys):
    products = products_of(10)
    gone_pn = "1000003"
    job = Job(monkeypatch, tmp_path, products)

    def page_fn(art, n):
        if art.startswith(gone_pn):
            return {"status": 404}
        return FORBIDDEN if art.startswith("1000009") else ok_page(art)

    def avail_fn(pn, n):
        return {"status": 404, "body": None} if pn == gone_pn else ok_avail(pn)
    assert job.run(FakePage(page_fn, avail_fn), argv=()) == 0          # dry run, 1 of 10 failed
    saved = job.reads_file()["products"]
    assert "1000009" not in saved                                     # the error isn't saved
    assert saved[gone_pn]["res"]["gone"] is True                       # gone is
    loaded = rh.load_today_reads(rh.TODAY_READS_FILE, today())
    assert loaded[gone_pn]["res"] == {"sizes": {}, "prices": {}, "avail": set(), "few": set(), "gone": True}
    capsys.readouterr()

    page = FakePage(lambda art, n: ok_page(art))
    assert job.run(page, argv=()) == 0
    assert set(page.page_reads) == {"1000009001"}                     # gone is not requested again
    assert page.avail_reads == Counter({"1000009": 1})
    assert job.detail()["decisions"][f"HM-{gone_pn}001-S"] == {"stock": rh.STOCK_OUT, "why": "product_gone"}


def test_save_skips_errors_and_keeps_earlier_entries(tmp_path):
    path = str(tmp_path / "r.json")
    res_ok = {"sizes": {"1001": {"S": "1001002"}}, "prices": {"1001": 10.0}, "avail": {"1001002"}, "few": set()}
    earlier = {"9": {"arts": ["9001"], "read_at": "2026-12-11T02:00:00",
                     "res": {"sizes": {}, "prices": {}, "avail": set(), "few": set()}}}
    n = rh.save_today_reads({"1": res_ok, "2": {"error": "page 403"}, "3": res_ok},
                            {"1": ["1001"], "2": ["2001"]}, earlier, "2026-12-11", path=path,
                            now=datetime(2026, 12, 11, 3, 45, 0))
    assert n == 2                                    # 1 (fresh), 9 (kept); 2 failed; 3 not a product
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    assert sorted(data["products"]) == ["1", "9"]
    assert data["products"]["9"]["read_at"] == "2026-12-11T02:00:00"
    assert data["products"]["1"]["read_at"] == data["updated_at"] == "2026-12-11T03:45:00"
    assert not Path(path + ".tmp").exists()          # written through a .tmp file, then replaced


# (9) sets survive a save / load round trip -----------------------------------------------------------

def test_sets_survive_a_round_trip(tmp_path):
    path = str(tmp_path / "r.json")
    res = {"sizes": {"1234567001": {"S": "1234567001002", "M": "1234567001003"},
                     "1234567002": {"XS/S": "1234567002001"}},
           "prices": {"1234567001": 499.99, "1234567002": None},
           "avail": {"1234567001003", "1234567001002"}, "few": {"1234567001002"}}
    rh.save_today_reads({"1234567": res}, {"1234567": ["1234567002", "1234567001"]}, {}, "2026-12-11",
                        path=path)
    raw = json.loads(Path(path).read_text(encoding="utf-8"))["products"]["1234567"]
    assert raw["arts"] == ["1234567001", "1234567002"]
    assert raw["res"]["avail"] == ["1234567001002", "1234567001003"] and "gone" not in raw["res"]
    back = rh.load_today_reads(path, "2026-12-11")["1234567"]["res"]
    assert back == res and isinstance(back["avail"], set) and isinstance(back["few"], set)
    for oid, art, size in (("HM-1234567001-S", "1234567001", "S"), ("HM-1234567001-M", "1234567001", "M"),
                           ("HM-1234567002-XS/S", "1234567002", "XS/S")):
        assert rh.decide(oid, art, size, back) == rh.decide(oid, art, size, res)


# cost rows: the earlier run's rows aren't written twice ----------------------------------------------

def test_cost_rows_to_write(tmp_path):
    path = tmp_path / "hm.jsonl"
    path.write_text(json.dumps({"date": "2026-12-11", "offer_id": "A", "price": 1.0}) + "\n"
                    + json.dumps({"date": "2026-12-10", "offer_id": "B", "price": 1.0}) + "\n",
                    encoding="utf-8")
    fresh = [{"offer_id": "F"}, {"offer_id": "A"}]
    earlier = [{"offer_id": "A"}, {"offer_id": "B"}, {"offer_id": "F"}]
    got = rh.cost_rows_to_write(fresh, earlier, "2026-12-11", path=str(path))
    assert [r["offer_id"] for r in got] == ["F", "B"]     # A has today's row; B only yesterday's
    assert [r["offer_id"] for r in rh.cost_rows_to_write(fresh, [], "2026-12-11", path=str(path))] == ["F"]
    # a run that reused nothing appends its rows as before (no history read)
    assert rh.cost_rows_to_write(fresh, None, "2026-12-11", path=str(path)) == fresh
    # no history file yet: every row once
    got = rh.cost_rows_to_write([], earlier, "2026-12-11", path=str(tmp_path / "none.jsonl"))
    assert [r["offer_id"] for r in got] == ["A", "B", "F"]
    # an unreadable history file: only this run's own rows
    assert rh.cost_rows_to_write(fresh, earlier, "2026-12-11", path=str(tmp_path)) == fresh


def test_limit_keeps_the_other_earlier_reads(monkeypatch, tmp_path, capsys):
    products = products_of(6)
    job = Job(monkeypatch, tmp_path, products)
    assert job.run(FakePage(lambda art, n: ok_page(art)), argv=()) == 0
    page = FakePage(lambda art, n: ok_page(art))
    assert job.run(page, argv=("--limit", "2", "--reread")) == 0
    assert set(page.page_reads) == {pn + "001" for pn in sorted(products)[:2]}
    # --reread drops the rest of today's reads only when asked; a plain --limit run keeps them
    assert sorted(job.reads_file()["products"]) == sorted(products)[:2]
    assert job.run(FakePage(lambda art, n: ok_page(art)), argv=()) == 0
    assert job.run(FakePage(lambda art, n: pytest.fail("read again")), argv=("--limit", "2")) == 0
    assert sorted(job.reads_file()["products"]) == sorted(products)


# the safety rules stay ---------------------------------------------------------------------------------

def test_abort_rule_and_price_freshness_unchanged():
    assert rh.MAX_READ_FAIL_SHARE == 0.20
    # read from the source: daily_price_update imports a module that only the live folder has
    src = (ROOT / "daily_price_update.py").read_text(encoding="utf-8")
    assert re.search(r"^MIN_FRESH_SHARE = 0\.80\s*$", src, re.M)
