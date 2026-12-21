"""Offline tests for hm_rolling_stock.py (task #401): one run of the every-30-min H&M stock check. A fake
H&M browser (category pages + product pages) and a fake Ozon (push, routing, archive) stand in: no Chrome,
no H&M, no Ozon. Every file lives in tmp_path (the products list, the cursor, the histories)."""
import json
import os
from datetime import datetime, timedelta

import hm_chrome_lock
import hm_rolling_schedule as sched
import hm_rolling_stock as hrs
import product_register as pr
from hm_site import HMBlocked

NOW = datetime(2026, 12, 15, 10, 5, 12)
PAST = "2026-12-14T09:00:00"            # a rolling next_due that has come
FUTURE = "2026-12-17T09:00:00"
LAST_GOOD = "2026-12-13T02:40:00"
VIEW_ALL = hrs.HM_STOCK_LISTING_PATHS[0]

# live offers: group 1111111 (2 colours), 2222222, 3333333 (gone on H&M), 4444444 (one size), 5555555
OFFERS = ["HM-1111111001-S", "HM-1111111001-M", "HM-1111111002-S", "HM-2222222001-36", "HM-2222222001-38",
          "HM-3333333001-L", "HM-4444444001", "HM-5555555001-XS"]
DUE = {"1111111001": PAST, "1111111002": PAST, "2222222001": PAST, "3333333001": PAST,
       "4444444001": FUTURE, "5555555001": FUTURE}


def size(name, code, stock):
    return {"name": name, "sizeCode": code, "stock": stock}


def hit(art, sizes, price=499.99):
    return {"articleCode": art, "title": "x", "sizes": sizes, "prices": [{"price": price}, {"price": 0}]}


PAGE1 = [hit("1111111001", [size("S", "1111111001001", 2), size("M", "1111111001002", 1)]),
         hit("2222222001", [size("36", "2222222001001", 0), size("38", "2222222001002", 2)], price=899.0),
         hit("9999999001", [size("S", "9999999001001", 2)])]                          # not ours
PAGE2 = [hit("4444444001", [size("ONESIZE", "4444444001001", 2)], price=199.0),
         hit("5555555001", [])]                                                        # no sizes: not usable
PRODUCTS = {
    "1111111": {"sizes": {"1111111001": {"S": "1111111001001", "M": "1111111001002"},
                          "1111111002": {"S": "1111111002001"}},
                "prices": {"1111111001": 449.99, "1111111002": 549.0},
                "avail": {"1111111001001", "1111111002001"}, "few": set()},
    "3333333": {"gone": True, "sizes": {}, "prices": {}, "avail": set(), "few": set()},
}


class FakeHM:
    """H&M stand-in: listing pages from a dict ({(path, page): (hits, total)} or an exception), product
    pages from a dict ({pn: result}); `block_products` = product pages answer 403 and set
    product_pages_blocked after that many reads."""

    def __init__(self, pages=None, products=None, block_products=None, listing_errors=None):
        self.pages = pages if pages is not None else {(VIEW_ALL, 1): (PAGE1, 2), (VIEW_ALL, 2): (PAGE2, 2)}
        self.products = products if products is not None else PRODUCTS
        self.block_products = block_products
        self.listing_errors = list(listing_errors or ())
        self.product_pages_blocked = False
        self.renewals = 0
        self.calls = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False

    def listing(self, path, page=1):
        self.calls.append(("listing", path, page))
        if self.listing_errors:
            raise self.listing_errors.pop(0)
        got = self.pages.get((path, page))
        if isinstance(got, Exception):
            raise got
        return got if got is not None else ([], 0)

    def fresh_session(self, log=print):
        self.calls.append(("fresh",))
        return {"status": 200, "title": "", "blocked": False}

    def read_stock(self, pn, arts):
        self.calls.append(("product", pn, tuple(arts)))
        if self.product_pages_blocked:
            return {"error": "not read: H&M product pages blocked (403)"}
        if self.block_products is not None:
            self.block_products -= 1
            if self.block_products < 0:
                self.product_pages_blocked = True
                return {"error": "page 403"}
        res = self.products.get(pn)
        return dict(res) if res is not None else {"error": "page 200 no __NEXT_DATA__"}


class FakeEnv(hrs.Env):
    def __init__(self, repo, hm=None, offers=OFFERS, before=None, busy=False, clock_step=0.0, facts=None):
        self.lines = []
        super().__init__(repo=str(repo), log=self.lines.append)
        self.hm = hm or FakeHM()
        self.offers = offers
        self.before = before if before is not None else {}
        self.busy = busy
        self._clock = 0.0
        self.clock_step = clock_step
        self.facts = facts
        self.pushed, self.routed_maps, self.archived, self.saved_facts = [], [], [], []

    def now(self):
        return NOW

    def clock(self):
        self._clock += self.clock_step
        return self._clock

    def live_offers(self):
        return list(self.offers)

    def browser(self, settings):
        if self.busy:
            raise hm_chrome_lock.ChromeBusy("H&M Chrome still in use by hm_site.HMBrowser (pid 1)")
        self.browser_settings = settings
        return self.hm

    def route(self, stock_map):
        self.routed_maps.append(dict(stock_map))
        rows = []
        for o, s in stock_map.items():
            rows += [{"offer_id": o, "stock": s, "warehouse_id": 1}, {"offer_id": o, "stock": 0, "warehouse_id": 2}]
        return rows, []

    def snapshot(self, offer_ids):
        return {o: self.before.get(o, 5) for o in offer_ids}

    def push(self, routed):
        self.pushed.extend(routed)
        return len(routed), 0, set()

    def archive(self, offer_ids):
        self.archived.extend(offer_ids)
        return len(offer_ids), []

    def examples(self, before, stock_map, parsed, exclude):
        return [{"offer_id": o, "stock_before": before.get(o), "stock_after": v} for o, v in
                sorted(stock_map.items())[:3]]

    def facts_articles(self):
        return self.facts

    def save_facts(self, fresh, products):
        self.saved_facts.append((sorted(fresh), products))


def make_repo(tmp_path, due=DUE, settings=None, key="stock", ozon=None, dry=False):
    """A products list with every live H&M article checked by an earlier rolling run (last_good 12-13);
    dry: the same check under stock_dry_run too (an earlier dry run's schedule)."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    reg = pr.empty_register(datetime(2026, 12, 14, 1, 40))
    pr.sync_hm_offers(reg, OFFERS, datetime(2026, 12, 1, 9, 0), repo=str(repo))
    for k, row in reg["products"].items():
        art = row["code"]
        if art in due:
            row["checks"][key] = {"last_at": LAST_GOOD, "result": "in_stock", "via": "product_page",
                                  "job": "hm_rolling", "last_good_at": LAST_GOOD, "pushed": True,
                                  "ozon_stock": dict((ozon or {}).get(art, {o: 2 for o in row["offers"]})),
                                  "next_due": due[art], "detail": None, "scheduled_by": "hm_rolling"}
            if dry:
                row["checks"]["stock_dry_run"] = dict(row["checks"][key], pushed=False)
    (repo / pr.REGISTER_FILE).write_text(json.dumps(reg), encoding="utf-8")
    # one page per run would be the real share (277 / 48); this pass has 2 pages, read in one run
    cfg = {"H&M": {"stock": {"listing_pass_hours": 0.5}}}
    cfg["H&M"]["stock"].update(settings or {})
    (repo / pr.SETTINGS_FILE).write_text(json.dumps(cfg), encoding="utf-8")
    return repo


def run(repo, env, *argv):
    return hrs.main(list(argv) + ["--repo", str(repo)], env=env)


def checks(repo, key="stock"):
    reg = pr.load(str(repo))
    return {row["code"]: row["checks"].get(key) for row in reg["products"].values()}


def history(repo):
    return [json.loads(x) for x in (repo / hrs.HISTORY_FILE).read_text(encoding="utf-8").splitlines() if x.strip()]


def jsonl(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


# --- the hit -> result rule -----------------------------------------------------------------------------

def test_hit_result_is_read_product_shaped_and_skips_unusable_hits():
    res = hrs.hit_result(PAGE1[0], "1111111001")
    assert res == {"sizes": {"1111111001": {"S": "1111111001001", "M": "1111111001002"}},
                   "avail": {"1111111001001", "1111111001002"}, "few": {"1111111001002"},
                   "prices": {"1111111001": 499.99}}
    # decide() on it: never gone / colour_gone; size names normalized like the product page
    assert hrs.decide("HM-1111111001-S", "1111111001", "S", res) == (2, "in_stock")
    assert hrs.decide("HM-1111111001-M", "1111111001", "M", res) == (1, "few_left")
    assert hrs.decide("HM-1111111001-XL", "1111111001", "XL", res) == (None, "size_not_matched")
    for bad in ([], [{"name": "S", "sizeCode": "1", "stock": 3}], [{"name": "", "sizeCode": "1", "stock": 2}],
                [{"name": "S", "stock": 2}], ["x"], [{"name": "S", "sizeCode": "1", "stock": True}]):
        assert hrs.hit_result(hit("1", bad), "1") is None, bad
    assert hrs.hit_result({"sizes": [size("S", "c", 0)], "prices": "x"}, "a")["prices"] == {"a": None}


# --- one run ----------------------------------------------------------------------------------------------

def test_category_pages_update_every_live_article_seen_and_leave_unseen_ones_due(tmp_path):
    repo = make_repo(tmp_path)
    env = FakeEnv(repo)
    assert run(repo, env, "--apply") == 0
    c = checks(repo)
    t = NOW.isoformat(timespec="seconds")
    nd = sched.next_due_after_check(NOW, 72, 30).isoformat(timespec="seconds")
    # seen on the category pages: checked via category page (due or not), next_due = t + 72 h (its window)
    for art in ("2222222001", "4444444001"):
        assert c[art]["via"] == "category_page" and c[art]["last_at"] == t and c[art]["last_good_at"] == t
        assert c[art]["next_due"] == nd == "2026-12-18T10:00:00" and c[art]["scheduled_by"] == "hm_rolling"
        assert c[art]["job"] == "hm_rolling" and c[art]["pushed"] is True
    assert c["2222222001"]["result"] == "in_stock"
    assert c["2222222001"]["ozon_stock"] == {"HM-2222222001-36": 0, "HM-2222222001-38": 2}
    # a due group with an unseen colour (1111111002) and a due group not on the pages (3333333): product page
    assert ("product", "1111111", ("1111111001", "1111111002")) in env.hm.calls
    assert ("product", "3333333", ("3333333001",)) in env.hm.calls
    assert c["1111111001"]["via"] == c["1111111002"]["via"] == "product_page"   # the product page wins
    assert c["1111111001"]["decided"] == {"HM-1111111001-M": 0, "HM-1111111001-S": 2}
    assert c["3333333001"]["result"] == "gone"
    # 5555555001: its hit had no sizes and it isn't due: untouched
    assert c["5555555001"]["last_at"] == LAST_GOOD and c["5555555001"]["next_due"] == FUTURE
    h = history(repo)[-1]
    assert set(hrs.HISTORY_KEYS) <= set(h)
    assert (h["due_groups"], h["due_articles"]) == (3, 4)
    assert (h["listing_pages_read"], h["listing_pages_planned"], h["listing_hits"]) == (2, 2, 5)
    assert (h["articles_via_category_page"], h["due_covered_by_category_page"]) == (2, 1)
    assert (h["product_pages_read"], h["product_pages_failed"], h["groups_not_read"]) == (2, 0, 0)
    assert h["decisions"] == {"in_stock": 4, "sold_out": 2, "product_gone": 1, "few_left": 0} or \
        h["decisions"] == {"in_stock": 4, "sold_out": 2, "product_gone": 1}
    assert h["skipped"] is None and h["apply"] is True and h["blocked"] is None
    assert h["live_offers"] == 8 and h["live_articles"] == 6 and h["live_groups"] == 5
    assert h["today"] == {"products_checked": 4, "live_products": 5, "via_category_page": 2,
                          "via_product_page": 2, "share_category": 50.0}
    assert env.lines[-1] == ("Done. H&M rolling stock check 2026-12-15 10:05: due 3, via category page 2, via "
                             "product page 2, not read 0; pushed 7 offer(s).")
    # 3 of ours on the category pages; 1111111001's product page was read too, so 2 stay "via category page"
    assert ("Due: 3 product(s) (4 colour article(s)); category pages: 2 of 2 read (5 hits, 3 ours) -> 2 checked "
            "via category page (1 of the due); product pages: 2 read, 0 failed; not read: 0") in env.lines
    assert "Today so far: 4 of 5 live H&M products checked - via category page 2 (50%), via product page 2" in env.lines


def test_push_archive_costs_and_the_detail_file(tmp_path):
    repo = make_repo(tmp_path)
    old = {"date": "2026-12-12T02:50:00", "apply": True, "pushed": True, "read_failed_products": [],
           "decisions": {"HM-5555555001-XS": {"stock": 1, "why": "few_left"},       # live: kept, at = old date
                         "HM-8888888001-S": {"stock": 2, "why": "in_stock"}}}       # not live any more: dropped
    (repo / hrs.DETAIL_FILE).write_text(json.dumps(old), encoding="utf-8")
    env = FakeEnv(repo, before={"HM-2222222001-38": 2})
    assert run(repo, env, "--apply") == 0
    pushed = {u["offer_id"] for u in env.pushed}
    # only the offers of the products checked this run; never 5555555001 (not read) or a not-live offer
    assert pushed == {"HM-1111111001-S", "HM-1111111001-M", "HM-1111111002-S", "HM-2222222001-36",
                      "HM-2222222001-38", "HM-3333333001-L", "HM-4444444001"}
    assert max(u["stock"] for u in env.pushed) <= 2
    assert env.archived == ["HM-3333333001-L"]                    # gone on its product page: archived
    h = history(repo)[-1]
    assert h["archived_gone"] == 1 and h["push_rows_ok"] == 14 and h["stock_changed"] == 6
    assert h["stock_levels"] == {"0": 3, "1": 0, "2": 4} and h["max_stock_pushed"] == 2 and h["stock_cap"] == 2
    detail = json.loads((repo / hrs.DETAIL_FILE).read_text(encoding="utf-8"))
    assert detail["job"] == "hm_rolling" and detail["apply"] is True and detail["pushed"] is True
    assert detail["date"] == NOW.isoformat(timespec="seconds") and detail["read_failed_products"] == []
    assert detail["decisions"]["HM-5555555001-XS"] == {"stock": 1, "why": "few_left", "at": "2026-12-12T02:50:00"}
    assert "HM-8888888001-S" not in detail["decisions"]
    assert detail["decisions"]["HM-2222222001-38"] == {"stock": 2, "why": "in_stock",
                                                       "at": NOW.isoformat(timespec="seconds"),
                                                       "via": "category_page"}
    assert detail["decisions"]["HM-3333333001-L"]["why"] == "product_gone"
    # cost rows: every offer of every checked article with a price, plus "at" and "via"
    rows = jsonl(repo / hrs.COST_FILE)
    by = {r["offer_id"]: r for r in rows}
    assert set(by) == {"HM-1111111001-S", "HM-1111111001-M", "HM-1111111002-S", "HM-2222222001-36",
                       "HM-2222222001-38", "HM-4444444001"}                         # gone: no cost
    assert by["HM-2222222001-36"] == {"date": "2026-12-15", "offer_id": "HM-2222222001-36",
                                      "url": "https://www2.hm.com/tr_tr/productpage.2222222001.html",
                                      "price": 899.0, "currency": "TRY", "at": "2026-12-15T10:05:12",
                                      "via": "category_page"}
    assert by["HM-1111111002-S"]["price"] == 549.0 and by["HM-1111111002-S"]["via"] == "product_page"
    assert h["cost_rows"] == 6
    # the products list's cost follows
    reg = pr.load(str(repo))
    assert reg["products"]["H&M:4444444001"]["cost"] == {"try": 199.0, "date": "2026-12-15"}
    # the products list re-imports this file as a no-op (same "at"): the rolling checks stay
    before = checks(repo)
    pr.refresh_from_local(now=NOW + timedelta(minutes=5), repo=str(repo))
    assert checks(repo) == before


def test_a_blocked_run_pushes_only_what_it_read_and_leaves_the_rest_due(tmp_path):
    repo = make_repo(tmp_path, ozon={"3333333001": {"HM-3333333001-L": 2}})
    env = FakeEnv(repo, hm=FakeHM(block_products=0))           # every product page answers 403
    assert run(repo, env, "--apply") == 0                       # no 20% abort: exit 0
    c = checks(repo)
    # read via the category pages: checked and pushed
    assert c["2222222001"]["via"] == "category_page" and c["2222222001"]["last_at"] == "2026-12-15T10:05:12"
    assert {u["offer_id"] for u in env.pushed} == {"HM-1111111001-S", "HM-1111111001-M", "HM-2222222001-36",
                                                   "HM-2222222001-38", "HM-4444444001"}
    # not read: still due (next_due unchanged), last_attempt recorded, Ozon stock untouched
    for art in ("1111111002", "3333333001"):
        assert c[art]["next_due"] == PAST and c[art]["last_good_at"] == LAST_GOOD
        assert c[art]["last_attempt"]["result"] == "not_readable"
        assert c[art]["last_attempt"]["at"] == "2026-12-15T10:05:12"
    assert c["3333333001"]["ozon_stock"] == {"HM-3333333001-L": 2}
    assert "page 403" in c["3333333001"]["last_attempt"]["detail"] or \
        "blocked" in c["3333333001"]["last_attempt"]["detail"]
    assert env.archived == []
    # 1111111001 was seen on a category page: checked there even though its group's product page failed
    assert c["1111111001"]["via"] == "category_page"
    h = history(repo)[-1]
    assert h["groups_not_read"] == 2 and h["blocked"] == "product pages blocked (403)"
    assert h["product_pages_failed"] == 1 and h["product_pages_read"] == 0
    assert sorted(json.loads((repo / hrs.DETAIL_FILE).read_text(encoding="utf-8"))["read_failed_products"]) == \
        ["1111111", "3333333"]
    assert env.lines[-1].endswith("not read 2; pushed 5 offer(s).")
    assert any("not read: 2 (" in x and "product pages blocked (403)" in x for x in env.lines)
    # the next run tries them first again (still due)
    groups = sched.group_view(pr.load(str(repo)), "stock")
    assert sched.due_groups(groups, NOW + timedelta(minutes=30))[:2] == ["1111111", "3333333"]


def test_category_page_blocked_one_fresh_session_then_stop(tmp_path):
    repo = make_repo(tmp_path)
    hm = FakeHM(listing_errors=[HMBlocked("x", 403), HMBlocked("x", 403)])
    env = FakeEnv(repo, hm=hm)
    assert run(repo, env, "--apply") == 0
    assert [c for c in hm.calls if c[0] in ("listing", "fresh")] == [("listing", VIEW_ALL, 1), ("fresh",),
                                                                     ("listing", VIEW_ALL, 1)]
    state = json.loads((repo / hrs.STATE_FILE).read_text(encoding="utf-8"))
    assert state["page"] == 1 and state["source"] == "view-all"          # the cursor stays on that page
    h = history(repo)[-1]
    assert h["blocked"] == "category pages answered 403" and h["listing_pages_read"] == 0
    # the due products still get their product pages (2222222 now too: not seen)
    assert ("product", "2222222", ("2222222001",)) in hm.calls
    # one retry that works: the run reads on
    hm2 = FakeHM(listing_errors=[HMBlocked("x", 429)])
    env2 = FakeEnv(repo, hm=hm2)
    assert run(repo, env2, "--apply") == 0
    assert history(repo)[-1]["listing_pages_read"] == 2 and history(repo)[-1]["blocked"] is None


def test_chrome_busy_skips_the_run(tmp_path):
    repo = make_repo(tmp_path)
    env = FakeEnv(repo, busy=True)
    assert run(repo, env, "--apply") == 0
    assert env.lines[-1] == ("Done. H&M rolling stock check 2026-12-15 10:05 skipped (the H&M Chrome is in use by "
                             "another job).")
    h = history(repo)[-1]
    assert h["skipped"] == "the H&M Chrome is in use by another job" and env.pushed == []
    assert checks(repo)["2222222001"]["last_at"] == LAST_GOOD
    assert not (repo / hrs.LOCK_FILE).exists()                  # the run lock is released


def test_a_run_still_going_skips_the_next(tmp_path):
    repo = make_repo(tmp_path)
    (repo / hrs.LOCK_FILE).write_text(json.dumps({"pid": os.getpid(), "name": "hm_rolling_stock",
                                                  "started": "x", "started_ts": __import__("time").time()}),
                                      encoding="utf-8")
    env = FakeEnv(repo)
    assert run(repo, env, "--apply") == 0
    assert env.lines[-1].endswith("skipped (another H&M rolling run is still going).")
    assert env.hm.calls == [] and history(repo)[-1]["skipped"] == "another H&M rolling run is still going"


def test_dry_run_pushes_nothing_and_records_stock_dry_run(tmp_path):
    repo = make_repo(tmp_path, dry=True)
    before = checks(repo)
    env = FakeEnv(repo)
    assert run(repo, env, "--cross-check", "0") == 0
    assert env.pushed == [] and env.routed_maps == [] and env.archived == []
    assert not (repo / hrs.DETAIL_FILE).exists()
    assert checks(repo) == before                                  # the real stock check is untouched
    dry = checks(repo, "stock_dry_run")
    assert dry["2222222001"]["via"] == "category_page" and dry["2222222001"]["pushed"] is False
    assert dry["2222222001"]["ozon_stock"] == {"HM-2222222001-36": 2, "HM-2222222001-38": 2}   # the pushed ones
    assert dry["2222222001"]["decided"] == {"HM-2222222001-36": 0, "HM-2222222001-38": 2}
    assert dry["1111111002"]["via"] == "product_page"
    # cost rows are written in a dry run too (read-only toward Ozon), with "at"
    rows = jsonl(repo / hrs.COST_FILE)
    assert rows and all(r["at"] == "2026-12-15T10:05:12" and r["via"] in pr.VIA for r in rows)
    h = history(repo)[-1]
    assert h["apply"] is False and h["push_rows_ok"] == 0 and h["max_stock_pushed"] == 0
    assert env.lines[-1].startswith("Done (dry run). H&M rolling stock check 2026-12-15 10:05: due ")
    assert env.lines[-1].endswith("; nothing pushed (dry run: 7 decided).")


def test_dry_run_schedules_from_its_own_check(tmp_path):
    # no stock_dry_run yet: the dry run slots every product from checks["stock"]'s last good check
    repo = make_repo(tmp_path, due={k: FUTURE for k in DUE})
    hm = FakeHM(pages={(VIEW_ALL, 1): ([], 0)} | {(p, 1): ([], 0) for p in __import__("hm_catalog").HM_SECTIONS})
    env = FakeEnv(repo, hm=hm)
    assert run(repo, env) == 0
    dry = checks(repo, "stock_dry_run")
    deadline = pr.parse_time(LAST_GOOD) + timedelta(hours=72)
    for art, chk in dry.items():
        nd = pr.parse_time(chk["next_due"])
        assert chk["scheduled_by"] == "hm_rolling" and NOW < nd <= deadline, art
    assert checks(repo)["2222222001"]["next_due"] == FUTURE        # the real check keeps its own
    assert history(repo)[-1]["due_groups"] == 0


def test_never_checked_products_first_and_the_cap(tmp_path):
    repo = make_repo(tmp_path, due={}, settings={"max_product_pages_per_run": 1})
    hm = FakeHM(pages={(VIEW_ALL, 1): (PAGE1[:1], 1)})
    env = FakeEnv(repo, hm=hm)
    assert run(repo, env, "--apply") == 0
    products = [c[1] for c in hm.calls if c[0] == "product"]
    assert products == ["1111111"]                                  # cap 1: the first never-checked one
    h = history(repo)[-1]
    assert h["due_groups"] == 5 and h["groups_not_read"] == 4
    c = checks(repo)
    assert c["2222222001"]["last_attempt"]["detail"] == "product page cap (1) reached"
    # a first check gets the least-loaded window in (t, t + 72 h]
    nd = pr.parse_time(c["1111111001"]["next_due"])
    assert NOW < nd <= NOW + timedelta(hours=72) and nd == sched.window_start(nd, 30)


def test_run_time_limit_stops_product_pages(tmp_path):
    repo = make_repo(tmp_path, settings={"run_max_minutes": 1})
    env = FakeEnv(repo, clock_step=20.0)                           # each clock read: 20 s later
    assert run(repo, env, "--apply") == 0
    h = history(repo)[-1]
    assert h["groups_not_read"] >= 1
    assert any("run time limit (1 min) reached" in (c or {}).get("last_attempt", {}).get("detail", "")
               for c in checks(repo).values())


def test_view_all_without_a_listing_falls_back_to_the_sections(tmp_path):
    import hm_catalog
    repo = make_repo(tmp_path)
    first = hm_catalog.HM_SECTIONS[0]
    hm = FakeHM(pages={(VIEW_ALL, 1): ([], 0), (first, 1): (PAGE1, 1), (hm_catalog.HM_SECTIONS[1], 1): (PAGE2, 1)})
    env = FakeEnv(repo, hm=hm)
    assert run(repo, env, "--apply") == 0
    listings = [c[1:] for c in hm.calls if c[0] == "listing"]
    assert listings[:3] == [(VIEW_ALL, 1), (first, 1), (hm_catalog.HM_SECTIONS[1], 1)]
    assert checks(repo)["2222222001"]["via"] == "category_page"
    state = json.loads((repo / hrs.STATE_FILE).read_text(encoding="utf-8"))
    # this pass (13 sections, 1 page each here) finished in the run; the next pass tries view-all again
    assert state["last_pass"]["source"] == "sections" and state["last_pass"]["pages"] == len(hm_catalog.HM_SECTIONS)
    assert state["source"] == "view-all" and state["page"] == 1
    assert history(repo)[-1]["listing_pages_read"] == len(hm_catalog.HM_SECTIONS)   # the 404 isn't a planned page
    assert any("reading the category sections" in x for x in env.lines)
    # mid-pass, a later run keeps reading the sections
    st = hrs.new_state(NOW)
    st.update(source="sections", path_index=2, page=1)
    assert hrs.listing_paths(st) == list(hm_catalog.HM_SECTIONS)


def test_the_cursor_moves_on_and_a_finished_pass_is_recorded(tmp_path):
    repo = make_repo(tmp_path, settings={"listing_pass_hours": 1})   # 2 runs a pass: 1 page a run
    state = hrs.new_state(NOW - timedelta(hours=1))
    state["total_pages"] = 2
    (repo / hrs.STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
    env = FakeEnv(repo)
    assert run(repo, env, "--apply") == 0
    st = json.loads((repo / hrs.STATE_FILE).read_text(encoding="utf-8"))
    assert (st["page"], st["pass_pages_read"]) == (2, 1)
    assert run(repo, FakeEnv(repo), "--apply") == 0
    st = json.loads((repo / hrs.STATE_FILE).read_text(encoding="utf-8"))
    assert (st["page"], st["pass_pages_read"], st["pass_seen"]) == (1, 0, [])
    assert st["last_pass"]["pages"] == 2 and st["last_pass"]["our_articles_seen"] == 3
    assert st["last_pass"]["live_articles"] == 6 and st["last_pass"]["source"] == "view-all"


def test_pages_per_run():
    st = hrs.new_state(NOW)
    assert hrs.pages_per_run(st, 30, 24) == 1                       # unknown total
    st["total_pages"] = 277
    assert hrs.pages_per_run(st, 30, 24) == 6                       # ceil(277 / 48)
    st["total_pages"] = 5000
    assert hrs.pages_per_run(st, 30, 24) == 20                      # clamped
    st["total_pages"] = 3
    assert hrs.pages_per_run(st, 30, 24) == 1


def test_missing_facts_send_a_due_product_to_its_product_page(tmp_path):
    repo = make_repo(tmp_path)
    facts = {"1111111001", "1111111002", "4444444001", "5555555001", "3333333001"}   # 2222222001 has none
    products = dict(PRODUCTS, **{"2222222": {"sizes": {"2222222001": {"36": "a", "38": "b"}},
                                             "prices": {"2222222001": 899.0}, "avail": {"b"}, "few": set(),
                                             "facts": {"2222222001": {"description": "x"}}}})
    env = FakeEnv(repo, facts=facts, hm=FakeHM(products=products))
    assert run(repo, env, "--apply") == 0
    assert ("product", "2222222", ("2222222001",)) in env.hm.calls     # seen on a category page, but no facts
    assert history(repo)[-1]["facts_missing_product_pages"] == 1
    assert env.saved_facts and "2222222" in env.saved_facts[0][0]
    # the facts store can't be read (facts_articles() None): a category sighting is enough
    repo2 = make_repo(tmp_path / "b")
    env2 = FakeEnv(repo2, facts=None)
    assert run(repo2, env2, "--apply") == 0
    assert not any(c[:2] == ("product", "2222222") for c in env2.hm.calls)
    assert history(repo2)[-1]["facts_missing_product_pages"] is None


def test_new_and_archived_offers_sync_the_products_list(tmp_path):
    repo = make_repo(tmp_path)
    offers = [o for o in OFFERS if not o.startswith("HM-5555555")] + ["HM-6666666001-M"]
    hm = FakeHM(products=dict(PRODUCTS, **{"6666666": {"sizes": {"6666666001": {"M": "c6"}},
                                                       "prices": {"6666666001": 99.0}, "avail": {"c6"},
                                                       "few": {"c6"}}}))
    env = FakeEnv(repo, hm=hm, offers=offers)
    assert run(repo, env, "--apply") == 0
    reg = pr.load(str(repo))
    assert "H&M:5555555001" not in reg["products"]
    assert reg["products"]["H&M:6666666001"]["first_seen"] == "2026-12-15T10:05:12"
    assert reg["live_sources"]["H&M"] == {"source": pr.ROLLING_LIVE_SOURCE, "built": "2026-12-15T10:05:12"}
    h = history(repo)[-1]
    assert (h["joined"], h["left"]) == (1, 1)
    hm_calls = [c[1] for c in hm.calls if c[0] == "product"]
    assert hm_calls[0] == "6666666"                                 # never checked: first
    assert checks(repo)["6666666001"]["result"] == "few_left"
    # a later rebuild from an older catalog file keeps the rolling job's newer live list
    (repo / pr.LIVE_IDS_FILE).write_text(json.dumps({"built": "2026-12-15T03:10:00", "offer_ids": OFFERS}),
                                         encoding="utf-8")
    res = pr.refresh_from_local(now=NOW + timedelta(minutes=10), repo=str(repo))
    assert "H&M:5555555001" not in res["register"]["products"] and "H&M:6666666001" in res["register"]["products"]
    assert res["brands"]["H&M"]["live_source"] == pr.ROLLING_LIVE_SOURCE


def test_cross_check_compares_category_and_product_page(tmp_path):
    repo = make_repo(tmp_path, due={k: FUTURE for k in DUE})
    products = dict(PRODUCTS)
    products["2222222"] = {"sizes": {"2222222001": {"36": "2222222001001", "38": "2222222001002"}},
                           "prices": {"2222222001": 899.0}, "avail": {"2222222001001"}, "few": set()}
    products["4444444"] = {"sizes": {"4444444001": {"ONESIZE": "4444444001001"}}, "prices": {"4444444001": 199.0},
                           "avail": {"4444444001001"}, "few": set()}
    products["1111111"] = dict(PRODUCTS["1111111"], prices={"1111111001": 499.99, "1111111002": 549.0},
                               avail={"1111111001001", "1111111001002"}, few={"1111111001002"})
    env = FakeEnv(repo, hm=FakeHM(products=products))
    assert run(repo, env, "--cross-check", "3") == 0
    cc = history(repo)[-1]["cross_check"]
    assert cc["products"] == 3 and cc["offers"] == 5 and cc["same"] == 3 and cc["differ"] == 2
    assert cc["cost_same"] == 3 and cc["failed"] == 0
    line = next(x for x in env.lines if x.startswith("cross-check:"))
    assert line.startswith("cross-check: 3 product(s), 5 offer(s): same stock 3, differ 2; cost same 3/3")
    # the category decisions stay (a measure only)
    assert checks(repo, "stock_dry_run")["2222222001"]["decided"] == {"HM-2222222001-36": 0, "HM-2222222001-38": 2}


def test_an_error_exits_1_with_a_history_line(tmp_path):
    repo = make_repo(tmp_path)

    class Broken(FakeEnv):
        def live_offers(self):
            raise RuntimeError("Failed after 7 attempts calling /v3/product/list: boom")
    env = Broken(repo)
    assert run(repo, env, "--apply") == 1
    assert env.lines[-1] == "ERROR: RuntimeError: Failed after 7 attempts calling /v3/product/list: boom"
    assert history(repo)[-1]["error"].startswith("RuntimeError") and not (repo / hrs.LOCK_FILE).exists()


# --- the day summary --------------------------------------------------------------------------------------

def test_day_summary_from_the_history_only(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    assert run(repo, FakeEnv(repo), "--apply") == 0
    assert run(repo, FakeEnv(repo, busy=True), "--apply") == 0
    env = FakeEnv(repo)

    def no_call(*a, **k):
        raise AssertionError("--day-summary must not call H&M or Ozon")
    for name in ("live_offers", "browser", "push", "route", "snapshot", "archive"):
        monkeypatch.setattr(env, name, no_call)
    assert run(repo, env, "--day-summary", "--date", "2026-12-15") == 0
    out = env.lines
    assert out[0] == "H&M rolling stock 2026-12-15: 2 run(s): 1 done (apply), 1 skipped, 0 failed, 0 blocked"
    assert "  category pages read 2 of 2 planned (5 hits) -> 2 colour article check(s) via category page" in out
    assert any(x.startswith("  Today so far: 4 of 5 live H&M products checked") for x in out)
    env2 = FakeEnv(repo)
    assert run(repo, env2, "--day-summary", "--date", "2026-12-01") == 0
    assert env2.lines == ["H&M rolling stock 2026-12-01: no run recorded."]


# --- the files and the module ------------------------------------------------------------------------------

def test_history_keys_and_files():
    assert hrs.HISTORY_FILE == "hm_rolling_stock_history.jsonl" and hrs.STATE_FILE == "hm_rolling_state.json"
    assert hrs.LOCK_FILE == "hm_rolling.lock"
    assert hrs.HM_STOCK_LISTING_PATHS == ["/tr_tr/kadin/urune-gore-satin-al/view-all.html"]
    import refresh_hm_stock
    import margin_pricing
    assert hrs.DETAIL_FILE == refresh_hm_stock.DETAIL_FILE and hrs.ARCHIVE_LOG == refresh_hm_stock.ARCHIVE_LOG
    assert hrs.COST_FILE == margin_pricing.HM_PRICE_HISTORY_FILE
    gi = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".gitignore"),
              encoding="utf-8").read().splitlines()
    for name in ("hm_rolling_state.json", "hm_rolling_state.json.tmp", "hm_rolling.lock", "hm_rolling_stock_*.log"):
        assert name in gi, name
    src = open(hrs.__file__, encoding="utf-8").read()
    assert "import run_new_products" not in src and "from run_new_products" not in src
    assert ".bring_to_front(" not in src and "BlockGuard(" not in src and "wait_for_timeout(" not in src


def test_the_real_env_opens_a_hidden_browser_with_a_new_session():
    env = hrs.Env(repo="x")
    s = hrs.rolling_settings(pr.DEFAULT_SETTINGS)
    b = env.browser(s)
    assert b.hidden is True and b.window == "hidden" and b.fresh_start is True      # task #422
    assert b.lock_wait_s == hrs.BROWSER_LOCK_WAIT_S == 60
    assert s == {"cycle_hours": 72.0, "grace_hours": 2.0, "interval": 30.0, "pass_hours": 24.0, "max_pages": 20,
                 "run_max_minutes": 20.0, "window": "hidden", "quiet": (5, 300)}


def test_the_real_env_uses_the_task_397_facts_store(tmp_path):
    """The product pages' facts go to hm_product_facts.json (refresh_hm_stock.save_page_facts) and the articles
    with facts come back from content_facts.load_hm_facts; conftest points the file at tmp_path."""
    import refresh_hm_stock as rh
    assert os.path.dirname(rh.HM_FACTS_FILE) == str(tmp_path)
    lines = []
    env = hrs.Env(repo=str(tmp_path / "repo"), log=lines.append)
    assert env.facts_articles() == set()                              # no file yet
    fresh = {"1234567": {"sizes": {"1234567001": {"S": "c"}}, "prices": {}, "avail": set(), "few": set(),
                         "facts": {"1234567001": {"description": "Pamuklu tişört.", "compositions": [],
                                                  "careInstructions": [], "name": "Siyah",
                                                  "productAttributes": {}, "productAttributeKeys": []},
                                   "1234567009": {"description": "another colour, not requested"}}}}
    env.save_facts(fresh, {"1234567": ["1234567001"]})
    assert env.facts_articles() == {"1234567001"}
    assert any(x.startswith("H&M product facts saved for 1 article(s)") for x in lines)


# --- task #422: the hidden H&M Chrome's window stats in the history -----------------------------------------

def test_history_carries_the_chrome_window_stats(tmp_path):
    repo = make_repo(tmp_path)
    hm = FakeHM()
    stats = {"mode": "hidden", "watched": True, "scans": 40, "windows_hidden": 1, "visible_seen": 1,
             "visible_at_close": 0, "foreground_taken": False}
    real_exit = hm.__exit__

    def exit_with_stats(*exc):
        hm.window_stats = dict(stats, junk=object())      # anything not JSON-safe is dropped
        return real_exit(*exc)
    hm.__exit__ = exit_with_stats
    env = FakeEnv(repo, hm=hm)
    assert run(repo, env, "--apply") == 0
    assert history(repo)[-1]["chrome_window"] == stats
    # a browser without stats (an older mode) -> null; a run that opened no browser -> null
    repo2 = make_repo(tmp_path / "b")
    assert run(repo2, FakeEnv(repo2), "--apply") == 0
    assert history(repo2)[-1]["chrome_window"] is None
    repo3 = make_repo(tmp_path / "c")
    assert run(repo3, FakeEnv(repo3, busy=True), "--apply") == 0
    assert history(repo3)[-1]["chrome_window"] is None
    assert "chrome_window" in hrs.HISTORY_KEYS


def test_window_stats_never_raises():
    class Odd:
        @property
        def window_stats(self):
            raise RuntimeError("x")
    assert hrs.window_stats(Odd()) is None and hrs.window_stats(object()) is None


def test_a_kept_offer_is_not_archived_as_gone(tmp_path):
    """Owner 2026-12-17: an offer on keep_zero_stock.json (5-star review page) is never archived, even when its
    H&M product page is gone."""
    import keep_zero_stock
    keep_zero_stock.add({"HM-3333333001-L": {"reason": "test"}})
    repo = make_repo(tmp_path)
    env = FakeEnv(repo, before={"HM-2222222001-38": 2})
    assert run(repo, env, "--apply") == 0
    assert env.archived == []
    assert history(repo)[-1]["archived_gone"] == 0


# --- task #448: product page 404 while H&M's stock feed lists sizes ----------------------------------------

def _feed_products(extra=None):
    products = dict(PRODUCTS)
    products["3333333"] = {"error": hrs.PAGE_GONE_FEED_ERROR}
    products.update(extra or {})
    return products


def test_page_gone_but_feed_lists_sizes_gives_stock_0_a_good_check_and_no_archive(tmp_path):
    repo = make_repo(tmp_path)
    env = FakeEnv(repo, hm=FakeHM(products=_feed_products()))
    assert run(repo, env, "--apply") == 0
    pushed = {u["offer_id"]: u["stock"] for u in env.pushed if u["warehouse_id"] == 1}
    assert pushed["HM-3333333001-L"] == 0
    assert env.archived == []                                       # never archived
    c = checks(repo)["3333333001"]
    assert c["last_good_at"] == "2026-12-15T10:05:12" and c["result"] == "sold_out"
    assert c["via"] == "product_page" and "page_unavailable 1" in c["detail"]
    assert c["decided"] == {"HM-3333333001-L": 0} and c["pushed"] is True
    nd = datetime.fromisoformat(c["next_due"])
    assert NOW + timedelta(hours=70) <= nd <= NOW + timedelta(hours=73)
    assert "last_attempt" not in c
    h = history(repo)[-1]
    assert h["page_unavailable"] == 1 and h["groups_not_read"] == 0 and h["product_pages_failed"] == 0
    assert h["decisions"]["page_unavailable"] == 1
    detail = json.loads((repo / hrs.DETAIL_FILE).read_text(encoding="utf-8"))
    assert detail["decisions"]["HM-3333333001-L"]["why"] == "page_unavailable"
    assert "3333333" not in detail["read_failed_products"]
    assert not any(r["offer_id"] == "HM-3333333001-L" for r in jsonl(repo / hrs.COST_FILE))   # no cost
    assert any("product 3333333: H&M product page gone (404) while H&M's stock feed still lists sizes" in x
               for x in env.lines)
    # not due again on the next run
    groups = sched.group_view(pr.load(str(repo)), "stock")
    assert "3333333" not in sched.due_groups(groups, NOW + timedelta(minutes=30))
    # the register's own import of the detail file accepts it (a no-op: same "at")
    before = checks(repo)
    pr.refresh_from_local(now=NOW + timedelta(minutes=5), repo=str(repo))
    assert checks(repo) == before


def test_page_gone_feed_case_in_a_dry_run_records_stock_dry_run(tmp_path):
    repo = make_repo(tmp_path, dry=True)
    env = FakeEnv(repo, hm=FakeHM(products=_feed_products()))
    assert run(repo, env, "--cross-check", "0") == 0
    assert env.pushed == [] and env.archived == []
    dry = checks(repo, "stock_dry_run")["3333333001"]
    assert dry["last_good_at"] == "2026-12-15T10:05:12" and dry["decided"] == {"HM-3333333001-L": 0}
    assert dry["pushed"] is False and dry["result"] == "sold_out"
    assert history(repo)[-1]["page_unavailable"] == 1


def test_other_read_errors_stay_not_readable(tmp_path):
    for err in ("page 403", "availability 500"):
        sub = tmp_path / err.replace(" ", "_")
        repo = make_repo(sub)
        env = FakeEnv(repo, hm=FakeHM(products=_feed_products({"3333333": {"error": err}})))
        assert run(repo, env, "--apply") == 0
        c = checks(repo)["3333333001"]
        assert c["next_due"] == PAST and c["last_good_at"] == LAST_GOOD
        assert c["last_attempt"]["result"] == "not_readable" and err in c["last_attempt"]["detail"]
        assert "HM-3333333001-L" not in {u["offer_id"] for u in env.pushed}
        h = history(repo)[-1]
        assert h["page_unavailable"] == 0 and h["product_pages_failed"] == 1


def test_decide_page_unavailable_is_stock_0_and_not_a_gone_why():
    import refresh_hm_stock as rhs
    assert rhs.decide("HM-3333333001-L", "3333333001", "L", hrs.page_unavailable_result()) == \
        (0, "page_unavailable")
    assert "page_unavailable" not in hrs.GONE_WHYS and "page_unavailable" not in pr.HM_GONE_WHYS
    assert rhs.PAGE_GONE_FEED_ERROR == "page gone but stock feed lists sizes"
