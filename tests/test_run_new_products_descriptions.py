"""run_new_products (task #398): new products' descriptions come from the full source page facts.
- M&S: rows[0]["specs_json"] from crawler.extract_product (with the page texts, task #396) reaches
  auto_translate.generate_translation unchanged; H&M: hm_catalog.specs_for_translation with the attributes.
- report / history key new_descriptions = {generated, min_chars, max_chars}, only when a translation was
  generated in the run; the Done line and the Telegram text are unchanged.
- PRELOAD includes content_text and content_facts (one code version per run).
No network: the Anthropic client, Ozon reads and the item builders are stubbed."""
import importlib
import json
import sys
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

import anthropic
import auto_translate
import content_facts as cf
import crawler
import health_content_check as hcc
import hm_catalog
import hm_chrome_lock
import ozon_translations
import run_new_products as rnp
import upload_to_ozon

FIXTURES = Path(__file__).resolve().parent / "fixtures"
MS_URL = "https://www.marksandspencer.com.tr/x-10000001435196/"


def _entry(n, name="Джемпер"):
    return {"name": name, "description": "Я" * n, "material_id": None, "material_text": "Шерсть",
            "material_composition": "Состав: шерсть", "care_text": "Уход", "hashtags": "#a #b #c #d #e"}


@pytest.fixture
def gen(monkeypatch):
    """A fake generate_translation that records its arguments and answers from box["answers"]."""
    box = {"calls": [], "answers": [], "appended": []}

    def fake_generate(article, name, specs_json, client=None, brand="M&S"):
        box["calls"].append({"article": article, "name": name, "specs_json": specs_json, "brand": brand})
        return box["answers"].pop(0) if box["answers"] else (_entry(400), None)

    monkeypatch.setattr(auto_translate, "generate_translation", fake_generate)
    monkeypatch.setattr(auto_translate, "append_translation_to_file",
                        lambda article, entry, path="ozon_translations.py": box["appended"].append(article))
    monkeypatch.setattr(ozon_translations, "PRODUCT_TRANSLATIONS", {})
    monkeypatch.setattr(anthropic, "Anthropic", lambda *a, **k: SimpleNamespace(fake=True))
    return box


# --- PRELOAD ---------------------------------------------------------------------------------------------------

def test_preload_has_content_text_and_content_facts():
    assert "content_text" in rnp.PRELOAD and "content_facts" in rnp.PRELOAD
    assert rnp.PRELOAD.index("auto_translate") < rnp.PRELOAD.index("content_text")
    for name in rnp.PRELOAD:
        assert importlib.util.find_spec(name) is not None, name
    rnp.preload_modules(("content_text", "content_facts"))
    assert "content_text" in sys.modules and "content_facts" in sys.modules


# --- new_descriptions --------------------------------------------------------------------------------------------

def test_new_descriptions_counts_the_generated_translations(gen):
    gen["answers"] = [(_entry(320), None), (_entry(470), None), (None, "failed policy validation"), (_entry(405), None)]
    report = {}
    for art in ("T1", "T2", "T3", "T4"):
        rnp.translate("M&S", art, "Kazak", "{}", False, {}, report=report)
    assert report["new_descriptions"] == {"generated": 3, "min_chars": 320, "max_chars": 470}
    assert gen["appended"] == ["T1", "T2", "T4"]
    # a translation already on file is not counted again
    rnp.translate("M&S", "T1", "Kazak", "{}", False, {}, report=report)
    assert report["new_descriptions"]["generated"] == 3 and len(gen["calls"]) == 4


def test_no_new_descriptions_key_when_nothing_was_generated(gen, monkeypatch):
    report = {}
    rnp.translate("M&S", "T9", "Kazak", "{}", True, {}, report=report)                # dry run: placeholder
    monkeypatch.setattr(ozon_translations, "PRODUCT_TRANSLATIONS", {"T8": _entry(200)})
    rnp.translate("M&S", "T8", "Kazak", "{}", False, {}, report=report)               # on file
    gen["answers"] = [(None, "Model refused")]
    rnp.translate("M&S", "T7", "Kazak", "{}", False, {}, report=report)               # failed
    assert "new_descriptions" not in report and gen["calls"][0]["article"] == "T7"
    # translate() without a report still works (older callers)
    assert rnp.translate("M&S", "T6", "Kazak", "{}", False, {})[1] is None


@pytest.mark.parametrize("report, entry", [
    (None, _entry(400)), ({}, None), ({}, {"description": None}), ({}, "text"),
    ({"new_descriptions": "corrupt"}, _entry(400)), ({"new_descriptions": {"generated": 1}}, _entry(400)),
])
def test_note_new_description_never_raises(report, entry):
    rnp.note_new_description(report, entry)
    if isinstance(report, dict) and isinstance(entry, dict) and isinstance(entry.get("description"), str):
        nd = report["new_descriptions"]
        assert nd["max_chars"] == 400 and nd["min_chars"] == 400 and nd["generated"] in (1, 2)


# --- M&S / H&M: the full page facts reach generate_translation unchanged ----------------------------------------

class _Resp:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


@pytest.fixture
def builds(monkeypatch):
    monkeypatch.setattr(upload_to_ozon, "fetch_live_article_codes_by_prefix", lambda: {})
    monkeypatch.setattr(upload_to_ozon, "fetch_live_offer_ids_by_article", lambda: {})
    monkeypatch.setattr(upload_to_ozon, "find_existing_offer_ids", lambda ids: set())
    monkeypatch.setattr(upload_to_ozon, "package_dimensions", lambda title: {})
    monkeypatch.setattr(rnp, "ms_items_for", lambda p, translations, dry_run, dup: (
        [{"offer_id": f"MS-{art}-{i}", "price": "1", "name": "x", "_stock": 1}
         for art in translations for i in range(2)], None))
    monkeypatch.setattr(hm_catalog, "build_items", lambda rec, det, tr, rate, dims: [
        {"offer_id": f"HM-{rec['article']}-XS", "price": "1", "name": "x", "_stock": 2}])


def test_ms_specs_json_from_the_crawler_reaches_generate_translation_unchanged(gen, builds, monkeypatch):
    html = (FIXTURES / "ms_page_T38007089.html").read_text(encoding="utf-8")
    monkeypatch.setattr(crawler, "scraper", SimpleNamespace(get=lambda url, timeout=20: _Resp(html)))
    rows = crawler.extract_product(MS_URL)
    specs = json.loads(rows[0]["specs_json"])
    assert {cf.MS_DESC_KEY, cf.MS_DETAILS_KEY, cf.MS_COMPOSITION_KEY, cf.MS_CARE_KEY} <= set(specs)
    product = {"url": MS_URL, "name": rows[0]["name"], "rows": rows}
    gen["answers"] = [(_entry(452), None)]
    report = {}
    chosen, spares = rnp.pick_and_build({"Sweater": [product]}, {}, {("M&S", "Sweater"): 10}, set(),
                                        {"total": 10, "plan_total": 10}, False, report)
    assert gen["calls"] == [{"article": "T38007089", "name": rows[0]["name"], "specs_json": rows[0]["specs_json"],
                             "brand": "M&S"}]
    assert gen["calls"][0]["specs_json"] is rows[0]["specs_json"]          # the very same text, unchanged
    assert [e[0] for e in chosen] == ["M&S"]
    assert report["new_descriptions"] == {"generated": 1, "min_chars": 452, "max_chars": 452}


def test_hm_specs_carry_the_page_attributes(gen, builds):
    path = FIXTURES / "hm_variation_1351001001.json"
    d = json.loads(path.read_text(encoding="utf-8"))["productArticleDetails"]
    detail = {"details": d, "variation": d["variations"]["1351001001"]}
    rec = {"article": "1351001001", "title": "Pamuklu Tişört"}
    gen["answers"] = [(_entry(333), None)]
    report = {}
    rnp.pick_and_build({}, {"T-Shirt": [{"rec": rec, "detail": detail}]}, {("H&M", "T-Shirt"): 10}, set(),
                       {"total": 10, "plan_total": 10}, False, report)
    call = gen["calls"][0]
    assert call["brand"] == "H&M" and call["specs_json"] == hm_catalog.specs_for_translation(detail)
    attrs = json.loads(call["specs_json"])["Özellikler"]
    assert {"fits", "garmentLength", "sleeveLength", "neckLineStyle", "weight"} <= set(attrs)
    assert "measurement" not in attrs and "modelHeightGarmentSize" not in attrs
    assert report["new_descriptions"] == {"generated": 1, "min_chars": 333, "max_chars": 333}


def test_dry_run_records_no_new_descriptions(gen, builds):
    path = FIXTURES / "hm_variation_1351001001.json"
    d = json.loads(path.read_text(encoding="utf-8"))["productArticleDetails"]
    report = {}
    rnp.pick_and_build({}, {"T-Shirt": [{"rec": {"article": "1351001001", "title": "t"},
                                         "detail": {"details": d, "variation": d["variations"]["1351001001"]}}]},
                       {("H&M", "T-Shirt"): 10}, set(), {"total": 10, "plan_total": 10}, True, report)
    assert gen["calls"] == [] and "new_descriptions" not in report


# --- main(): the history line carries it; Done line and Telegram text unchanged --------------------------------

@pytest.fixture
def job(monkeypatch):
    box = {"report": {"date": "2026-12-15", "dry_run": False, "state": "completed",
                      "started_at": "2026-12-15T03:00:00", "created": {"M&S/Sweater": 4}, "failed": {}},
           "texts": []}
    monkeypatch.setattr(rnp, "preload_modules", lambda names=rnp.PRELOAD: None)
    monkeypatch.setattr(rnp, "run", lambda dry_run=False, today=None, test_products=None, test_offers=None:
                        dict(box["report"], dry_run=dry_run))
    monkeypatch.setattr(rnp, "telegram", lambda text: box["texts"].append(text))
    monkeypatch.setattr(hm_chrome_lock, "last_boot_ts", lambda: time.time() - 3600)
    monkeypatch.setattr(hm_chrome_lock, "pid_alive", lambda pid: True)
    return box


def _history():
    with open(rnp.HISTORY_FILE, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def test_main_writes_new_descriptions_and_keeps_the_done_line(job, capsys):
    assert rnp.main([]) == 0
    plain_out = capsys.readouterr().out.strip().splitlines()[-1]
    plain_text = job["texts"][-1]
    assert "new_descriptions" not in _history()[-1]
    job["report"] = dict(job["report"], new_descriptions={"generated": 2, "min_chars": 318, "max_chars": 471})
    assert rnp.main([]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == plain_out == (
        "Done. New products 2026-12-15: completed, created 4 offer(s), not imported 0.")
    assert job["texts"][-1] == plain_text
    line = _history()[-1]
    assert line["new_descriptions"] == {"generated": 2, "min_chars": 318, "max_chars": 471}
    # the content-descriptions health check reads this very line
    summary, problems, notes = hcc.check_new_products(_history(), date(2026, 12, 15))
    assert problems == [] and "generated 2 description(s), 318-471 characters" in summary
    job["report"] = dict(job["report"], new_descriptions={"generated": 1, "min_chars": 150, "max_chars": 150})
    assert rnp.main([]) == 0
    assert hcc.check_new_products(_history(), date(2026, 12, 15))[1]
