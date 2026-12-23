"""Task #466: the 05:00 price refresh (refresh_prices.py) reuses the pages the 01:00 M&S stock job
(refresh_live_stock.py) read today, saved in ms_page_prices_today.json, and only fetches the rest.

Offline: Ozon and M&S are faked; every file goes to tmp_path (conftest points PAGE_PRICES_FILE there)."""
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import refresh_live_stock as rls
import refresh_prices


def _read_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


# ------------------------------------------------------------------ price refresh side

URLS = {f"https://ms/p{n}": [f"MS-T1000000{n}-BLACK-36", f"MS-T1000000{n}-BLACK-38"] for n in range(1, 5)}
URL_FOR = {oid: url for url, oids in URLS.items() for oid in oids}


def _rows(url, price=100.0):
    n = url[-1]
    return [{"ms_article_code": f"T1000000{n}", "parent_sku": f"P{n}", "price": price, "currency": "TRY"}]


def _entry(url, read_at=None, price=100.0, code=None, sku=None):
    n = url[-1]
    return {"read_at": (read_at or datetime.now()).isoformat(timespec="seconds"),
            "article_code": code if code is not None else f"T1000000{n}",
            "parent_sku": sku if sku is not None else f"P{n}", "code_source": "unique_product_id",
            "price": price, "currency": "TRY"}


def _write_store(pages, date=None):
    doc = {"version": 1, "date": date or datetime.now().strftime("%Y-%m-%d"),
           "started_at": None, "updated_at": None, "pages": pages}
    Path(refresh_prices.PAGE_PRICES_FILE).write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(refresh_prices, "fetch_live_ms_identifiers", lambda: set(URL_FOR))
    monkeypatch.setattr(refresh_prices, "load_legacy_url_map", lambda: {})
    monkeypatch.setattr(refresh_prices, "load_pipeline_url_map", lambda live: dict(URL_FOR))
    monkeypatch.setattr(refresh_prices, "fetch_live_offer_ids_matching", lambda ids: (sorted(ids), 10))
    sleeps = []
    monkeypatch.setattr(refresh_prices.time, "sleep", lambda s: sleeps.append(s))
    fetched = []

    def fake_extract(url):
        fetched.append(url)
        return _rows(url, price=200.0)
    monkeypatch.setattr(refresh_prices, "extract_product", fake_extract)
    return {"tmp": tmp_path, "fetched": fetched, "sleeps": sleeps}


def _history(env):
    return {r["offer_id"]: r["price"] for r in _read_jsonl(env["tmp"] / refresh_prices.PRICE_HISTORY_FILE)}


def test_reused_pages_are_not_fetched_only_the_missing_one_is(env, capsys):
    urls = list(URLS)
    _write_store({u: _entry(u) for u in urls[:-1]})
    refresh_prices.main()
    assert env["fetched"] == [urls[-1]]          # one extract_product call
    hist = _history(env)
    assert len(hist) == 8
    assert all(hist[o] == 100.0 for u in urls[:-1] for o in URLS[u])
    assert all(hist[o] == 200.0 for o in URLS[urls[-1]])
    assert env["sleeps"] == [1.2]                # pacing only between real fetches
    out = capsys.readouterr().out
    assert "3 page(s) already read today by the M&S stock job" in out
    assert "fetching the other 1" in out
    assert "(stock job read " in out
    rec = _read_jsonl(env["tmp"] / refresh_prices.PRICE_REFRESH_HISTORY_FILE)[-1]
    assert rec["urls_reused"] == 3 and rec["urls_fetched"] == 1
    assert rec["urls_reused"] + rec["urls_fetched"] == rec["urls_checked"] == 4
    for key in ("date", "finished_at", "urls_checked", "urls_failed", "urls_unverifiable",
                "prices_checked", "prices_changed"):
        assert key in rec
    assert rec["urls_failed"] == 0 and rec["prices_checked"] == 8


def test_same_offers_priced_as_a_live_read(env, tmp_path):
    """Reused and live reads of the same rows give the same priced offers (wrong URL gets none)."""
    url = list(URLS)[0]
    offers = URLS[url] + ["MS-T99999999-BLACK-36"]      # one offer of another article: wrong URL
    live, unv = refresh_prices.fetch_prices_for_url.__wrapped__(url, offers) \
        if hasattr(refresh_prices.fetch_prices_for_url, "__wrapped__") else (None, None)
    live, unv = refresh_prices.fetch_prices_for_url(url, offers)
    reused, unv2 = refresh_prices.prices_from_reused_page(_entry(url, price=200.0), offers)
    assert reused == live and unv == unv2 == []
    assert "MS-T99999999-BLACK-36" not in reused


def test_wrong_url_offer_on_a_reused_page_gets_no_price(env, monkeypatch):
    url = list(URLS)[0]
    monkeypatch.setattr(refresh_prices, "load_pipeline_url_map",
                        lambda live: {**URL_FOR, "MS-T77777777-RED-40": url})
    monkeypatch.setattr(refresh_prices, "fetch_live_ms_identifiers", lambda: set(URL_FOR) | {"MS-T77777777-RED-40"})
    _write_store({u: _entry(u) for u in URLS})
    refresh_prices.main()
    assert env["fetched"] == []
    assert "MS-T77777777-RED-40" not in _history(env)


def test_unverifiable_reuse_falls_back_to_a_live_fetch(env):
    urls = list(URLS)
    pages = {u: _entry(u) for u in urls}
    pages[urls[0]] = _entry(urls[0], code="")       # the stock job's read had no article code
    _write_store(pages)
    refresh_prices.main()
    assert env["fetched"] == [urls[0]]
    assert all(_history(env)[o] == 200.0 for o in URLS[urls[0]])
    rec = _read_jsonl(env["tmp"] / refresh_prices.PRICE_REFRESH_HISTORY_FILE)[-1]
    assert rec["urls_reused"] == 3 and rec["urls_fetched"] == 1


def test_entry_without_price_is_fetched_live(env):
    urls = list(URLS)
    pages = {u: _entry(u) for u in urls}
    pages[urls[1]]["price"] = None
    _write_store(pages)
    refresh_prices.main()
    assert env["fetched"] == [urls[1]]


@pytest.mark.parametrize("case", ["other_day", "corrupt", "stale", "missing"])
def test_unusable_store_is_ignored(env, case):
    urls = list(URLS)
    if case == "other_day":
        _write_store({u: _entry(u) for u in urls},
                     date=(datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d"))
    elif case == "corrupt":
        Path(refresh_prices.PAGE_PRICES_FILE).write_text("{not json", encoding="utf-8")
    elif case == "stale":
        _write_store({u: _entry(u, read_at=datetime.now() - timedelta(hours=13)) for u in urls})
    refresh_prices.main()
    assert sorted(env["fetched"]) == sorted(urls)
    rec = _read_jsonl(env["tmp"] / refresh_prices.PRICE_REFRESH_HISTORY_FILE)[-1]
    assert rec["urls_reused"] == 0 and rec["urls_fetched"] == 4


def test_load_todays_page_prices_rules(tmp_path):
    now = datetime(2026, 12, 23, 5, 0, 0)
    path = tmp_path / "s.json"
    pages = {
        "ok": {"read_at": "2026-12-23T01:10:00", "price": "199.99", "currency": "TRY", "article_code": "T1"},
        "old": {"read_at": "2026-12-22T23:30:00", "price": 1.0},          # yesterday
        "noprice": {"read_at": "2026-12-23T01:10:00", "price": None},
        "badprice": {"read_at": "2026-12-23T01:10:00", "price": "abc"},
        "badtime": {"read_at": "x", "price": 1.0},
        "future": {"read_at": "2026-12-23T07:00:00", "price": 1.0},
        "notdict": 5,
    }
    path.write_text(json.dumps({"version": 1, "date": "2026-12-23", "pages": pages}), encoding="utf-8")
    got = refresh_prices.load_todays_page_prices(str(path), now=now)
    assert list(got) == ["ok"]
    assert got["ok"]["price"] == "199.99" and got["ok"]["read_at"] == datetime(2026, 12, 23, 1, 10)
    late = datetime(2026, 12, 23, 13, 30)
    assert "ok" not in refresh_prices.load_todays_page_prices(str(path), now=late)   # over 12 h old
    assert refresh_prices.load_todays_page_prices(str(tmp_path / "none.json"), now=now) == {}


# ------------------------------------------------------------------ stock job side

MS_URL = "https://www.marksandspencer.com.tr/p/1"
MS_IDS = ["MS-T61004100-SIYAH-36", "MS-T61004100-SIYAH-38"]
MS_ROWS = [{"ms_article_code": "T61004100", "ms_article_code_source": "unique_product_id", "parent_sku": "P1",
            "size_label": f"{s} (UK {s - 28})", "stock_count": 3, "price": 899.9, "currency": "TRY"}
           for s in (36, 38)]


def _boom(*_a, **_k):
    raise AssertionError("must not touch Ozon")


def _stock_main(monkeypatch, tmp_path, compare=False):
    monkeypatch.setattr(rls, "STOCK_SUMMARY_HISTORY", str(tmp_path / "stock_update_history.jsonl"))
    for name in ("REFETCH_LOG", "WRONG_URL_LOG", "UNMATCHED_SUMMARY_FILE", "WRONG_URL_SUMMARY_FILE",
                 "COMPARE_FILE"):
        monkeypatch.setattr(rls, name, str(tmp_path / Path(getattr(rls, name)).name))
    monkeypatch.setattr(rls, "call", _boom)
    monkeypatch.setattr(rls, "fetch_live_ms_identifiers", lambda: set(MS_IDS))
    monkeypatch.setattr(rls, "load_legacy_url_map", lambda: {o: MS_URL for o in MS_IDS})
    monkeypatch.setattr(rls, "load_pipeline_url_map", lambda live: {})

    def fake_live(oids):
        rls.NOT_CREATED_SKIPPED.clear()
        return set(MS_IDS), len(MS_IDS)
    monkeypatch.setattr(rls, "fetch_live_offer_ids_matching", fake_live)
    monkeypatch.setattr(rls, "extract_product", lambda url: [dict(r) for r in MS_ROWS])
    monkeypatch.setattr(rls.time, "sleep", lambda s: None)
    monkeypatch.setattr(rls, "build_routed_stock_updates",
                        lambda m: ([{"offer_id": o, "stock": s, "warehouse_id": 1} for o, s in m.items()], []))
    monkeypatch.setattr(rls, "snapshot_ozon_stock", lambda oids: {o: 5 for o in oids})
    monkeypatch.setattr(rls, "push_stock_updates", lambda u: (rls.FAILED_OFFER_IDS.clear(), (len(u), 0))[1])
    monkeypatch.setattr(rls, "update_products_list", lambda payload: None)
    if compare:
        monkeypatch.setattr(rls, "compare_with_last_run", lambda *a, **k: {})
        monkeypatch.setattr(rls, "compare_text", lambda r: "")
    return rls.main(compare=compare)


def test_stock_job_writes_the_page_prices(monkeypatch, tmp_path):
    _stock_main(monkeypatch, tmp_path)
    doc = json.loads(Path(rls.PAGE_PRICES_FILE).read_text(encoding="utf-8"))
    assert doc["version"] == 1 and doc["date"] == datetime.now().strftime("%Y-%m-%d")
    assert list(doc["pages"]) == [MS_URL]
    e = doc["pages"][MS_URL]
    assert (e["article_code"], e["parent_sku"], e["price"], e["currency"]) == ("T61004100", "P1", 899.9, "TRY")
    assert e["read_at"]
    # ...and the price refresh can use it
    got = refresh_prices.load_todays_page_prices(rls.PAGE_PRICES_FILE)
    assert got[MS_URL]["price"] == 899.9


def test_stock_job_write_error_is_one_warning_and_changes_nothing(monkeypatch, tmp_path, capsys):
    def bad_replace(*a, **k):
        raise OSError("disk full")
    ok_hist = tmp_path / "ok"
    ok_hist.mkdir()
    base = _stock_main(monkeypatch, ok_hist)
    base_line = _read_jsonl(ok_hist / "stock_update_history.jsonl")[-1]
    capsys.readouterr()
    monkeypatch.setattr(rls.os, "replace", bad_replace)
    result = _stock_main(monkeypatch, tmp_path)
    out = capsys.readouterr().out
    assert result == base
    warnings = [l for l in out.splitlines() if l.startswith("WARNING: could not write ms_page_prices_today.json")]
    assert len(warnings) == 1
    assert "Done. 2 updated, 0 failed" in out
    line = _read_jsonl(tmp_path / "stock_update_history.jsonl")[-1]
    for key in ("pages_checked", "push_rows_ok", "products_pushed_ok", "stock_levels"):
        assert line[key] == base_line[key]


def test_compare_writes_no_page_prices(monkeypatch, tmp_path):
    _stock_main(monkeypatch, tmp_path, compare=True)
    assert not Path(rls.PAGE_PRICES_FILE).exists()


def test_save_merges_same_day_and_replaces_another_day(monkeypatch, tmp_path):
    path = str(tmp_path / "pp.json")
    Path(path).write_text(json.dumps({"version": 1, "date": "2026-12-22", "pages": {"old": {"price": 1}}}),
                          encoding="utf-8")
    monkeypatch.setattr(rls, "PAGE_PRICES", {})
    rls.remember_page_price("a", [{"price": 5.0, "ms_article_code": "T1"}], now=datetime(2026, 12, 23, 1, 0))
    assert rls.save_page_prices(path=path, now=datetime(2026, 12, 23, 1, 5))
    assert list(json.loads(Path(path).read_text(encoding="utf-8"))["pages"]) == ["a"]
    rls.PAGE_PRICES.clear()
    rls.remember_page_price("b", [{"price": float("nan")}], now=datetime(2026, 12, 23, 2, 0))
    assert rls.save_page_prices(path=path, now=datetime(2026, 12, 23, 2, 5))
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    assert sorted(doc["pages"]) == ["a", "b"] and doc["pages"]["b"]["price"] is None
