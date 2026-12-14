"""Task #397: the 02:00 H&M stock job keeps the H&M page facts for the content job's descriptions.

refresh_hm_stock.JS_PAGE now also returns, per colour article, the description, compositions,
careInstructions, name (colour) and the whitelisted productAttributes values, from the __NEXT_DATA__ it
already parses: no extra request. read_product() copies them into res["facts"]; main() saves this run's
good reads into hm_product_facts.json (content_facts.save_hm_facts) right after hm_stock_reads_today.json,
before the 20% decision. The facts never change the stock result and stay out of hm_stock_reads_today.json.

Offline: fake pages and fake Ozon calls; the page script itself runs in node with a fake fetch (skipped when
node isn't installed). Never Chrome, playwright, H&M or Ozon.
"""
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import content_facts as cf
import refresh_hm_stock as rh

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "hm_variation_1351001001.json").read_text(encoding="utf-8"))
PAD = FIXTURE["productArticleDetails"]
NOW = datetime(2026, 12, 15, 2, 30, 0)


def noop(_s):
    return None


def facts_entry(art, **over):
    """A page-script facts entry (the shape JS_PAGE returns per colour article)."""
    entry = {"description": f"Pamuklu tişört {art}.", "compositions": ["Pamuk %100"],
             "careInstructions": ["Makinede 40°C'de yıkayın"], "name": "Siyah",
             "productAttributes": {"fits": {"values": ["Regular fit"]}, "sleeveLength": "Kısa kol"},
             "productAttributeKeys": ["values"]}
    entry.update(over)
    return entry


def ok_page(art, facts=None, with_facts=True):
    pg = {"status": 200, "variations": {art: [[art + "002", "S"], [art + "003", "M"]]}, "prices": {art: 299.99}}
    if with_facts:
        pg["facts"] = {art: facts_entry(art)} if facts is None else facts
    return pg


def ok_avail(pn, _n=0):
    return {"status": 200, "body": {"availability": [pn + "001002"], "fewPieceLeft": [pn + "001003"]}}


class CountingPage:
    """Fake Playwright page: counts every evaluate() call per product (pn) and per script."""

    def __init__(self, page_fn, avail_fn=ok_avail):
        self.page_fn, self.avail_fn = page_fn, avail_fn
        self.calls = []
        self.per_product = Counter()

    def evaluate(self, js, arg):
        if js == rh.JS_PAGE:
            self.calls.append(("page", arg))
            self.per_product[arg[:7]] += 1
            return self.page_fn(arg)
        if js == rh.JS_AVAIL:
            self.calls.append(("avail", arg))
            self.per_product[arg] += 1
            return self.avail_fn(arg)
        raise AssertionError("unexpected script")


def stock_part(res):
    return {k: v for k, v in res.items() if k != "facts"}


# --- read_product: same calls, same stock result ------------------------------------------------------

@pytest.mark.parametrize("facts", [
    "missing", None, "not a dict", ["a", "list"], 42, {}, {"1000000001": "garbage"},
    {"1000000001": {"productAttributes": object()}},
])
def test_read_product_same_calls_and_stock_result_with_or_without_facts(facts):
    base = CountingPage(lambda art: ok_page(art, with_facts=False))
    expected = rh.read_product(base, "1000000", ["1000000001"], sleep=noop)
    if facts == "missing":
        page = CountingPage(lambda art: ok_page(art, with_facts=False))
    else:
        page = CountingPage(lambda art: {**ok_page(art, with_facts=False), "facts": facts})
    res = rh.read_product(page, "1000000", ["1000000001"], sleep=noop)
    assert page.calls == base.calls == [("page", "1000000001"), ("avail", "1000000")]
    assert stock_part(res) == expected
    assert expected == {"sizes": {"1000000001": {"S": "1000000001002", "M": "1000000001003"}},
                        "prices": {"1000000001": 299.99}, "avail": {"1000000001002"}, "few": {"1000000001003"}}
    if isinstance(facts, dict):
        assert res["facts"] == facts           # kept as given; content_facts normalizes it when saving
    else:
        assert "facts" not in res


def test_read_product_with_facts_keeps_the_404_colour_fallback_and_counts():
    def page_fn(art):
        return {"status": 404} if art == "1000000001" else ok_page(art)
    page = CountingPage(page_fn)
    res = rh.read_product(page, "1000000", ["1000000001", "1000000002"], sleep=noop)
    assert page.calls == [("page", "1000000001"), ("page", "1000000002"), ("avail", "1000000")]
    assert page.per_product == Counter({"1000000": 3})
    assert set(res["sizes"]) == {"1000000002"} and set(res["facts"]) == {"1000000002"}


def test_failed_reads_carry_no_facts():
    page = CountingPage(lambda art: ok_page(art), avail_fn=lambda pn: {"status": 500, "body": None})
    assert rh.read_product(page, "1000000", ["1000000001"], sleep=noop) == {"error": "availability 500"}
    page = CountingPage(lambda art: {"status": 403, "facts": {"1000000001": facts_entry("1000000001")}})
    assert rh.read_product(page, "1000000", ["1000000001"], sleep=noop) == {"error": "page 403"}
    page = CountingPage(lambda art: {"status": 404}, avail_fn=lambda pn: {"status": 404, "body": None})
    res = rh.read_product(page, "1000000", ["1000000001"], sleep=noop)
    assert res.get("gone") is True and "facts" not in res


def test_facts_stay_out_of_hm_stock_reads_today(tmp_path):
    page = CountingPage(lambda art: ok_page(art))
    res = rh.read_product(page, "1000000", ["1000000001"], sleep=noop)
    assert "facts" in res
    assert "facts" not in rh._res_to_json(res)
    path = tmp_path / "hm_stock_reads_today.json"
    rh.save_today_reads({"1000000": res}, {"1000000": ["1000000001"]}, {}, "2026-12-15", path=str(path), now=NOW)
    text = path.read_text(encoding="utf-8")
    assert '"facts"' not in text and "Pamuklu" not in text and "productAttributes" not in text
    data = json.loads(text)
    assert set(data["products"]["1000000"]["res"]) == {"sizes", "prices", "avail", "few"}
    # and it still loads back to the stock result
    assert rh.load_today_reads(str(path), "2026-12-15")["1000000"]["res"] == stock_part(res)


# --- the page script itself (node, fake fetch) -----------------------------------------------------

NODE = shutil.which("node")
RUNNER = r"""
const fs = require('fs');
const realStringify = JSON.stringify;
const [src, html, article, mode, outPath] = [fs.readFileSync(process.argv[2], 'utf8'),
  fs.readFileSync(process.argv[3], 'utf8'), process.argv[4], process.argv[5], process.argv[6]];
let fetches = 0;
globalThis.fetch = async (url, opts) => {
  fetches += 1;
  return {status: 200, redirected: false, url: 'https://www2.hm.com' + url, text: async () => html};
};
const f = eval(src);
if (mode === 'broken-stringify') { JSON.stringify = () => { throw new Error('boom'); }; }
const done = (obj) => { JSON.stringify = realStringify; fs.writeFileSync(outPath, realStringify(obj)); process.exit(0); };
f(article).then(r => done({r, fetches}), e => done({thrown: String(e), fetches}));
"""


def next_data_html(pad):
    nd = {"props": {"pageProps": {"productPageProps": {"aemData": {"productArticleDetails": pad}}}}}
    return ('<html><head><title>Pamuklu tişört</title></head><body><script id="__NEXT_DATA__" '
            'type="application/json">' + json.dumps(nd, ensure_ascii=False) + "</script></body></html>")


def run_page_script(tmp_path, html, article="1351001001", mode="normal"):
    files = {"run.js": RUNNER, "page.js": rh.JS_PAGE, "page.html": html}
    for name, content in files.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    out = tmp_path / "out.json"
    proc = subprocess.run([NODE, str(tmp_path / "run.js"), str(tmp_path / "page.js"), str(tmp_path / "page.html"),
                           article, mode, str(out)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(out.read_text(encoding="utf-8"))


needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")
EXPECTED_STOCK = {
    "status": 200,
    "variations": {"1351001001": [["1351001001002", "XS"], ["1351001001003", "S"], ["1351001001004", "M"]],
                   "1351001002": [["1351001002002", "XS"]]},
    "prices": {"1351001001": 299.99, "1351001002": 199.99},
}


@needs_node
def test_page_script_returns_the_facts_with_one_fetch_and_the_same_stock_part(tmp_path):
    out = run_page_script(tmp_path, next_data_html(PAD))
    assert out["fetches"] == 1                                  # no extra request
    r = out["r"]
    assert {k: r[k] for k in ("status", "variations", "prices")} == EXPECTED_STOCK
    assert set(r) == {"status", "variations", "prices", "facts"}
    assert set(r["facts"]) == {"1351001001", "1351001002"}
    raw = r["facts"]["1351001001"]
    assert set(raw["productAttributes"]) == {"fits", "garmentLength", "sleeveLength", "neckLineStyle", "weight",
                                             "clothingStyle"}
    text = json.dumps(r["facts"], ensure_ascii=False)
    for left_out in ("Göğüs", "175 cm", "Oversize", "62 cm", "64 cm"):
        assert left_out not in text, left_out
    # the JS whitelist and the Python parser agree on both shapes of the fixture
    for art in ("1351001001", "1351001002"):
        assert cf.hm_facts_from_variation(r["facts"][art]) == cf.hm_facts_from_variation(PAD["variations"][art], PAD)
    assert r["facts"]["1351001002"]["productAttributeKeys"] == ["fits", "measurement", "sleeveLength",
                                                                "neckLineStyle", "weight"]


@needs_node
def test_page_script_facts_problem_never_changes_the_stock_part(tmp_path):
    out = run_page_script(tmp_path, next_data_html(PAD), mode="broken-stringify")
    assert out["fetches"] == 1
    assert {k: out["r"][k] for k in ("status", "variations", "prices")} == EXPECTED_STOCK
    assert out["r"]["facts"] == {}
    # odd attribute shapes: still the same stock part
    odd = json.loads(json.dumps(PAD))
    odd["productAttributes"] = "text"
    odd["variations"]["1351001001"]["productAttributes"] = [None, 5, "x", {"key": None}]
    odd["variations"]["1351001001"]["compositions"] = {"weird": True}
    out = run_page_script(tmp_path, next_data_html(odd))
    assert {k: out["r"][k] for k in ("status", "variations", "prices")} == EXPECTED_STOCK
    assert out["r"]["facts"]["1351001001"]["productAttributes"] == {}


@needs_node
def test_page_script_error_results_unchanged(tmp_path):
    out = run_page_script(tmp_path, "<html><head><title>Access Denied</title></head><body>x</body></html>")
    assert out["r"] == {"status": 200, "error": "no __NEXT_DATA__", "title": "Access Denied",
                        "size": len("<html><head><title>Access Denied</title></head><body>x</body></html>")}
    out = run_page_script(tmp_path, '<script id="__NEXT_DATA__">{not json</script>')
    assert out["r"]["status"] == 200 and out["r"]["error"].startswith("parse: SyntaxError")
    out = run_page_script(tmp_path, '<script id="__NEXT_DATA__">{"props": {}}</script>')
    assert out["r"]["error"].startswith("parse: TypeError") and "facts" not in out["r"]


# --- hm_product_facts.json: save / merge / prune / atomic ----------------------------------------------

def test_save_hm_facts_writes_merges_and_prunes(tmp_path, monkeypatch):
    path = tmp_path / "hm_product_facts.json"
    old = {"version": 1, "updated_at": "x", "articles": {
        "1111111001": {"read_at": (NOW - timedelta(days=29)).isoformat(), "facts": {"description": "kept"},
                       "attributes_raw": {}},
        "1111111002": {"read_at": (NOW - timedelta(days=31)).isoformat(), "facts": {}, "attributes_raw": {}},
        "1111111003": {"read_at": "not a date", "facts": {}, "attributes_raw": {}},
        "bad": {"read_at": NOW.isoformat(), "facts": {}, "attributes_raw": {}},
        "1351001001": {"read_at": (NOW - timedelta(days=1)).isoformat(), "facts": {"description": "older"},
                       "attributes_raw": {}}}}
    path.write_text(json.dumps(old), encoding="utf-8")
    replaced = []
    real_replace = os.replace
    monkeypatch.setattr(cf.os, "replace", lambda a, b: (replaced.append((str(a), str(b))), real_replace(a, b)))
    entries = {"1351001001": PAD["variations"]["1351001001"], "1351001002": facts_entry("1351001002", productAttributes={}),
               "12345": facts_entry("12345"), "1351001003": "not a dict"}
    assert cf.save_hm_facts(entries, str(path), NOW) == (2, 1)
    assert replaced == [(str(path) + ".tmp", str(path))] and not Path(str(path) + ".tmp").exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == 1 and data["updated_at"] == NOW.isoformat(timespec="seconds")
    assert list(data["articles"]) == ["1111111001", "1351001001", "1351001002"]      # sorted, pruned, merged
    new = data["articles"]["1351001001"]
    assert new["read_at"] == "2026-12-15T02:30:00" and new["facts"]["colour"] == "Siyah"
    assert set(new["attributes_raw"]) == {"fits", "garmentLength", "sleeveLength", "neckLineStyle", "weight",
                                          "clothingStyle"}
    assert new["attributes_raw"]["fits"] == {"title": "Kalıp", "values": ["Regular fit"]}
    assert "measurement" not in json.dumps(new, ensure_ascii=False)
    assert data["articles"]["1351001002"]["attribute_keys"] == ["values"]
    loaded = cf.load_hm_facts(str(path))
    assert set(loaded) == {"1111111001", "1351001001", "1351001002"}
    assert loaded["1351001001"]["attributes"]["neckLineStyle"] == "Bisiklet yaka"


def test_load_hm_facts_parses_attributes_raw_again_and_never_raises(tmp_path):
    path = tmp_path / "hm_product_facts.json"
    path.write_text(json.dumps({"version": 1, "articles": {
        "1351001001": {"read_at": NOW.isoformat(), "facts": {"description": "Bir tişört.", "attributes": {}},
                       "attributes_raw": {"fits": [{"value": "Oversize"}]}},
        "1351001002": {"read_at": NOW.isoformat(), "facts": {"description": 5, "composition": "Pamuk %100",
                                                             "attributes": {"fits": "Slim", "junk": "x"}}},
        "1351001003": "broken"}}), encoding="utf-8")
    loaded = cf.load_hm_facts(str(path))
    assert loaded["1351001001"]["attributes"] == {"fits": "Oversize"}       # a parser fix needs no H&M read
    assert loaded["1351001002"] == {"description": "5", "composition": ["Pamuk %100"], "care": [], "colour": "",
                                    "attributes": {"fits": "Slim"}}
    assert "1351001003" not in loaded
    for content in ("", "not json", "[]", json.dumps({"version": 2, "articles": {}}), json.dumps({"version": 1})):
        path.write_text(content, encoding="utf-8")
        assert cf.load_hm_facts(str(path)) == {}
    assert cf.load_hm_facts(str(tmp_path / "missing.json")) == {}


def test_facts_to_save_only_good_reads_and_our_articles():
    fresh = {"1000000": {"sizes": {}, "prices": {}, "avail": set(), "few": set(),
                         "facts": {"1000000001": facts_entry("1000000001"), "1000000009": facts_entry("1000000009")}},
             "2000000": {"error": "page 403"},
             "3000000": {"sizes": {}, "prices": {}, "avail": set(), "few": set(), "facts": "junk"},
             "4000000": {"sizes": {}, "prices": {}, "avail": set(), "few": set(), "gone": True}}
    products = {"1000000": ["1000000001", "1000000002"], "2000000": ["2000000001"], "3000000": ["3000000001"],
                "4000000": ["4000000001"]}
    assert set(rh.facts_to_save(fresh, products)) == {"1000000001"}          # not the other colour 009
    assert rh.facts_to_save(None, None) == {} and rh.facts_to_save({"x": 5}, {"x": ["1"]}) == {}


# --- main(): the file is written right after the reads, also on an ABORT ------------------------------------

def _boom(*_a, **_k):
    raise AssertionError("must not touch Ozon")


@pytest.fixture
def job(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    import archive_helpers
    import ozon_client
    import refresh_live_stock
    import warehouse_routing
    for mod in (ozon_client, rh, refresh_live_stock, warehouse_routing, archive_helpers):
        monkeypatch.setattr(mod, "call", _boom)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(rh, "TODAY_READS_FILE", str(tmp_path / "hm_stock_reads_today.json"))
    monkeypatch.setattr(rh, "HM_FACTS_FILE", str(tmp_path / "hm_product_facts.json"))
    monkeypatch.setattr(rh, "NOT_CREATED_SKIPPED", set())
    monkeypatch.setattr(rh, "FAILED_OFFER_IDS", set())
    products = {f"{1000000 + i}": [f"{1000000 + i}001"] for i in range(10)}
    monkeypatch.setattr(rh, "live_hm_offer_ids", lambda: [f"HM-{a}-S" for arts in products.values() for a in arts])
    monkeypatch.setattr(rh, "build_routed_stock_updates", lambda stock_map: (dict(stock_map), []))
    monkeypatch.setattr(rh, "snapshot_ozon_stock", lambda ids: {o: 0 for o in ids})
    monkeypatch.setattr(rh, "push_stock_updates", lambda routed: (len(routed), 0))
    monkeypatch.setattr(rh, "archive_offer_ids", _boom)

    def run(page_fn, argv=("--apply",)):
        def fake_read_hm(prods):
            rh.READ_STATS.clear()
            out, stats = rh.read_products(CountingPage(page_fn), prods, sleep=noop, log=lambda m: None)
            rh.READ_STATS.update(stats)
            return out
        monkeypatch.setattr(rh, "read_hm", fake_read_hm)
        monkeypatch.setattr(sys, "argv", ["refresh_hm_stock.py"] + list(argv))
        return rh.main()

    def history():
        p = tmp_path / rh.HISTORY_FILE
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    return {"run": run, "facts": tmp_path / "hm_product_facts.json", "history": history, "products": products}


def ok_page_s(art):
    return {"status": 200, "variations": {art: [[art + "002", "S"]]}, "prices": {art: 299.99},
            "facts": {art: facts_entry(art), art[:7] + "009": facts_entry(art[:7] + "009")}}


def test_main_writes_the_facts_file_and_keeps_everything_else(job, capsys):
    assert job["run"](ok_page_s) == 0
    out = capsys.readouterr().out
    assert "H&M product facts saved for 10 article(s) (10 with attributes) -> hm_product_facts.json" in out
    data = json.loads(job["facts"].read_text(encoding="utf-8"))
    assert sorted(data["articles"]) == sorted(a for arts in job["products"].values() for a in arts)
    assert data["articles"]["1000000001"]["facts"]["attributes"] == {"fits": "Regular fit", "sleeveLength": "Kısa kol"}
    # the stock run is unchanged: same Done line, same history keys as a run whose page gave no facts
    line = job["history"]()[-1]
    assert "facts" not in json.dumps(line) and line["products_read"] == 10
    assert out.splitlines()[-1].startswith("Done. {")


def test_main_without_facts_has_the_same_history_keys(job, capsys):
    assert job["run"](lambda art: {k: v for k, v in ok_page_s(art).items() if k != "facts"}) == 0
    keys_without = set(job["history"]()[-1])
    assert "H&M product facts saved for 0 article(s) (0 with attributes)" in capsys.readouterr().out
    assert job["run"](ok_page_s, argv=("--apply", "--reread")) == 0
    assert set(job["history"]()[-1]) == keys_without


def test_main_saves_the_facts_of_good_reads_before_an_abort(job, capsys):
    def page_fn(art):
        return ok_page_s(art) if int(art[:7]) - 1000000 < 4 else {"status": 403}
    assert job["run"](page_fn) == 2                                   # 6/10 failed -> ABORT, nothing pushed
    out = capsys.readouterr().out
    assert "ABORT:" in out
    assert out.index("H&M product facts saved for 4 article(s)") < out.index("ABORT:")
    assert len(json.loads(job["facts"].read_text(encoding="utf-8"))["articles"]) == 4


def test_main_facts_write_failure_is_a_warning_only(job, monkeypatch, capsys):
    def fail(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(cf, "save_hm_facts", fail)
    assert job["run"](ok_page_s) == 0
    out = capsys.readouterr().out
    assert "WARNING: could not write hm_product_facts.json: OSError: disk full" in out
    assert out.splitlines()[-1].startswith("Done. {")


def test_the_facts_file_is_gitignored_and_named_in_the_docs():
    assert "hm_product_facts.json" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert rh.HM_FACTS_FILE.endswith("hm_product_facts.json")
    assert "Task #397" in rh.__doc__ and "hm_product_facts.json" in rh.__doc__
