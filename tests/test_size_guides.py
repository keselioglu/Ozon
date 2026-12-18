"""Offline tests for the size charts (owner 2026-12-18): size_guides.py (M&S page tables, H&M's size guide service,
live categories, the H&M read loop, the manifest, the health check), size_guide_ru.py (the hand-written Russian)
and size_guide_image.py (the JPEG), plus the app's Size Charts tab helpers. No network, no Ozon, no H&M."""
import importlib.machinery
import importlib.util
import json
import os
from collections import Counter

import pytest

import daily_plan
import size_guide_image as sgi
import size_guide_ru as ru
import size_guides as sg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_app():
    loader = importlib.machinery.SourceFileLoader("planner_ui", os.path.join(ROOT, "planner_ui.pyw"))
    spec = importlib.util.spec_from_loader("planner_ui", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ui = _load_app()
TYPE_OF = {v: k for k, v in daily_plan.CATEGORY_LABELS.items()}


# --- M&S page ------------------------------------------------------------------------------------------------

def test_parse_tables_fills_rowspan_and_colspan():
    page = ('<table><tr><th>BEDEN</th><th>BEDEN (İNGİLTERE)</th></tr>'
            '<tr><td rowspan="2">S</td><td>8</td></tr><tr><td>10</td></tr>'
            '<tr><td colspan=2>Not&nbsp;<b>x</b></td></tr></table><p>no table</p>')
    assert sg.parse_tables(page) == [[["BEDEN", "BEDEN (İNGİLTERE)"], ["S", "8"], ["S", "10"],
                                      ["Not x", "Not x"]]]


def test_find_table_by_header_prefix_exact_and_caption():
    jeans = [["BEDEN", "AVRUPA BEDENİ", "BEL (cm)"], ["8", "36", "66"]]
    shoes = [["BEDEN", "AVRUPA BEDENİ"], ["4", "37"]]
    jackets = [["Ceketler & Montlar", "Ceketler & Montlar"], ["Beden", "6", "8", "10"], ["Göğüs (cm)", "81", "86", "91"]]
    tables = [jeans, shoes, jackets]
    assert sg.find_table(tables, ["beden", "avrupa   bedenİ"]) == jeans                 # case and spaces ignored
    assert sg.find_table(tables, ["BEDEN", "AVRUPA BEDENİ"]) == jeans            # prefix: the first one
    assert sg.find_table(tables, ["BEDEN", "AVRUPA BEDENİ"], exact=True) == shoes
    assert sg.find_table(tables, ["BEDEN", "AVRUPA BEDENİ"], nth=1) == shoes
    assert sg.find_table(tables, ["Beden", "6", "8", "10"], first_cell="Ceketler & Montlar") == jackets[1:]
    assert sg.find_table(tables, ["Beden", "6"], first_cell="Etekler") is None


@pytest.mark.parametrize("raw, want", [
    ("78 cm", "78"), ("81 cm - 86 cm", "81–86"), ("8 - 10", "8–10"), ("14 inç", "14″"),
    ("XL (X Beden)", "XL"), ("GÖĞÜS (cm)", "GÖĞÜS (cm)"), ("Bel cm", "Bel cm"), ("", ""),
])
def test_tidy_value(raw, want):
    assert sg.tidy_value(raw) == want


def _ms_tables():
    return [
        [["BEDEN", "BEDEN (İNGİLTERE)", "AVRUPA BEDENİ", "BEL (cm)", "BASEN (cm)"],
         ["XS", "6", "34", "61 cm", "86 cm"], ["S", "8", "36", "65 cm", "90 cm"], ["", "", "", "", ""]],
        [["Paça Boyu", "İç bacak"], ["Kısa", "74"], ["Normal", "79"]],
    ]


def test_ms_chart_women_trousers():
    c = sg.ms_chart("w_trousers", _ms_tables())
    assert c["headline"] == "KADIN PANTOLON & JEAN"
    assert c["blocks"][0]["rows"] == [["BEDEN", "BEDEN (İNGİLTERE)", "AVRUPA BEDENİ", "BEL (cm)", "BASEN (cm)"],
                                      ["XS", "6", "34", "61", "86"], ["S", "8", "36", "65", "90"]]
    assert c["blocks"][1]["rows"][0] == ["Paça Boyu", "İç bacak uzunluğu (cm)"]      # header_row
    assert [t for t, _ in c["steps"]] == ["Bel", "Basen", "İç bacak uzunluğu"]
    assert c["source"] == sg.MS_URL and c["drawing"] is None


def test_ms_chart_names_the_missing_table():
    with pytest.raises(LookupError, match="w_dress"):
        sg.ms_chart("w_dress", _ms_tables())


def test_every_ms_chart_text_has_russian():
    texts = []
    for spec in sg.MS_CHARTS.values():
        for t in spec["tables"]:
            texts += t.get("header_row") or t["header"]
            texts.append(t.get("title"))
    texts += list(sg.MS_STEP_TITLES.values()) + list(sg.MS_TEXT.values())
    assert ru.missing([t for t in texts if t]) == []
    for gender, cats in sg.MS_CHART_FOR.items():
        assert gender in ("women", "men")
        assert set(cats.values()) <= set(sg.MS_CHARTS)


# --- H&M size guide service ----------------------------------------------------------------------------------

def hm_guide(kind="upperbody", headline="Üstler, bluzlar vb.", img="https://image.hm.com/x/Size guide _ Women _ "
             "Upper body_Meternity Upper body_1.png"):
    def table(sizes, rows):
        return [{"sizeTableData": [{"row": [""] + sizes}] + [{"row": r} for r in rows]}]
    return [{
        "headline": headline, "imgSrc": img, "sizeGuideType": kind,
        "introComponentItems": [
            {"title": "Göğüs", "description": "Göğsünü en geniş kısımdan ölç."},
            {"title": "Bel", "description": "Bel: Belini en dar kısmından ölç.\r\n(HAMİLELİK: Bel ölçümü yapma)"},
            {"title": "", "description": "- Lütfen çiplak ayakla ölç."},
        ],
        "sizeGuideOne": table(["XS", "S"], [["EUR", "32", "34–36"], ["Göğüs cm", "78 cm", "82.5 cm"]]),
        "sizeGuideOneLabel": "Normal",
        "sizeGuideTwo": table(["XS", "S"], [["EUR", "32", "34"], ["Göğüs cm", "80", "84"]]),
        "sizeGuideTwoLabel": "Hami̇le",
    }]


def test_hm_chart_keeps_the_regular_table_with_sizes_down_the_rows():
    c = sg.hm_chart(hm_guide())
    assert c["headline"] == "Üstler, bluzlar vb." and c["type"] == "upperbody"
    assert c["blocks"] == [{"title": None, "rows": [["Beden", "EUR", "Göğüs cm"], ["XS", "32", "78"],
                                                    ["S", "34–36", "82.5"]]}]
    assert c["steps"] == [("Göğüs", "Göğsünü en geniş kısımdan ölç."), ("Bel", "Belini en dar kısmından ölç.")]
    assert c["notes"] == ["Lütfen çiplak ayakla ölç."]
    assert c["drawing"].endswith("_1.png")


def test_hm_chart_without_a_table_is_none():
    assert sg.hm_chart(None) is None
    assert sg.hm_chart([]) is None
    assert sg.hm_chart([{"headline": "x", "sizeGuideOne": [{"sizeTableData": []}]}]) is None


def test_hm_text_drops_the_stray_dot_and_the_maternity_remark():
    assert sg.hm_text("Hami̇le") == "Hamile"
    assert sg.hm_text("Bel ölç.\r\n(HAMİLELİK: Bel ölçümü yapma)") == "Bel ölç."
    assert sg.hm_step_text("İç bacak: İç bacak uzunluğu ölçülür.") == "İç bacak uzunluğu ölçülür."
    assert sg.hm_step_text("Bir kâğıt parçasını (örneğin bir duvar) yerleştir.") == \
        "Bir kâğıt parçasını (örneğin bir duvar) yerleştir."


def test_pick_guide_prefers_letter_sizes_then_regular_line_then_most_shared():
    letter = {"status": 200, "guide": hm_guide()}
    numeric = {"status": 200, "guide": hm_guide(kind="upperbodyNumeric", headline="Numeric")}
    divided = {"status": 200, "guide": hm_guide(kind="slenderlowerbody", headline="DIVIDED")}
    cache = {"1": numeric, "2": numeric, "3": letter, "4": divided, "5": {"status": 403, "guide": None}}
    c, sig = sg.pick_guide(["1", "2", "3", "5"], cache)
    assert c["headline"] == "Üstler, bluzlar vb." and len(set(sig.values())) == 2 and "5" not in sig
    c, _ = sg.pick_guide(["4", "3"], cache)
    assert c["headline"] == "Üstler, bluzlar vb."
    assert sg.pick_guide(["5"], cache)[0] is None


def _record(oid, type_id, gender="Женский"):
    return {"offer_id": oid, "type_id": type_id,
            "attributes": [{"id": 9163, "values": [{"value": gender}]}] if gender else []}


def test_group_live_by_brand_gender_category():
    recs = [_record("HM-1234567001-M", TYPE_OF["Trousers"]), _record("HM-1234567001-S", TYPE_OF["Trousers"]),
            _record("HM-7654321002-L", TYPE_OF["Trousers"]), _record("MS-T07000105-RED-40", TYPE_OF["T-Shirt"],
                                                                      "Мужской"),
            _record("HM-1111111001-M", TYPE_OF["Bathrobe"]),          # not clothing
            _record("HM-2222222001-M", TYPE_OF["Trousers"], None),    # no gender
            _record("XYZ-1", TYPE_OF["Trousers"])]                    # another brand
    g = sg.group_live(recs)
    assert set(g) == {("H&M", "women", "Trousers"), ("M&S", "men", "T-Shirt")}
    assert g[("H&M", "women", "Trousers")]["offers"] == 3
    assert g[("H&M", "women", "Trousers")]["articles"] == Counter({"1234567001": 2, "7654321002": 1})
    samples = sg.hm_samples(g)
    assert samples == {("women", "Trousers"): ["1234567001", "7654321002"]}


class FakePage:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.urls = []

    def evaluate(self, js, url):
        self.urls.append(url)
        status = self.statuses.pop(0)
        return {"status": status, "text": json.dumps(hm_guide(img=None)) if status == 200 else ""}


class FakeBrowser:
    def __init__(self, statuses):
        self.page = FakePage(statuses)
        self.renewals = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def renew_session(self, log=None):
        self.renewals += 1


def test_read_hm_guides_one_browser_renews_saves_each_read_and_stops_on_403():
    arts = [f"{i:010d}" for i in range(45)]
    browser = FakeBrowser([200] * 42 + [403] + [200] * 2)
    cache = {arts[0]: {"read_at": "2026-12-18T10:00:00", "status": 200, "guide": hm_guide(img=None)}}
    saves = []
    done = sg.read_hm_guides(arts, cache, browser_factory=lambda: browser, sleep=lambda s: None,
                             save=lambda c: saves.append(len(c)))
    assert done == 43                                   # 44 to read, the 43rd answered 403
    assert browser.renewals == 2                        # after 20 and 40 reads
    assert len(saves) == 42 and saves[-1] == 43         # saved after every good read
    assert arts[43] not in cache and arts[44] not in cache
    assert all(u.endswith(a) for u, a in zip(browser.page.urls, arts[1:]))


def test_read_hm_guides_nothing_to_do_opens_no_browser():
    cache = {"1": {"status": 200, "guide": hm_guide(img=None)}}
    assert sg.read_hm_guides(["1"], cache, browser_factory=lambda: pytest.fail("browser opened")) == 0


def test_in_hm_quiet():
    from datetime import datetime
    assert sg.in_hm_quiet(datetime(2026, 12, 18, 3, 0))
    assert not sg.in_hm_quiet(datetime(2026, 12, 18, 5, 0))
    assert not sg.in_hm_quiet(datetime(2026, 12, 18, 0, 4))


# --- Russian -------------------------------------------------------------------------------------------------

def test_needs_translation_leaves_sizes_and_numbers():
    for s in ("XS", "3XL", "40–42", "XS/L", "29″", "EUR", "82.5", "75B", "M/P"):
        assert not ru.needs_translation(s), s
    for s in ("Bel", "Göğüs cm", "Normal"):
        assert ru.needs_translation(s), s


def test_translate_ignores_case_and_spaces_and_reports_gaps():
    assert ru.translate("göğüs  cm") == "Обхват груди, см"
    assert ru.missing(["Bel cm", "XS", "Bilinmeyen metin"]) == ["Bilinmeyen metin"]
    with pytest.raises(ru.Untranslated):
        ru.translate("Bilinmeyen metin")
    assert ru.chart_title("H&M", "women", "Trousers") == "Женщины · Брюки"


def test_translations_are_russian():
    for tr, text in ru.TRANSLATIONS.items():
        assert text and not sg.TURKISH_ONLY.search(text), tr
        assert sg.CYRILLIC.search(text), tr


# --- manifest, image, check ----------------------------------------------------------------------------------

def test_build_entry_needs_every_text_and_keeps_the_owner_decision():
    chart = sg.hm_chart(hm_guide())
    with pytest.raises(ru.Untranslated):
        sg.build_entry("H&M", "women", "Top", {**chart, "notes": ["Bilinmeyen metin"]}, 5)
    e = sg.build_entry("H&M", "women", "Top", chart, 12)
    assert e["key"] == "hm_women_top" and e["file"] == "hm_women_top.jpg" and e["status"] == sg.STATUS_AWAITING
    assert ["Göğüs cm", "Обхват груди, см"] in e["translations"] and e["live_offers"] == 12
    kept = sg.build_entry("H&M", "women", "Top", chart, 12, prior={"status": "approved", "approved_at": "x"})
    assert kept["status"] == "approved" and kept["approved_at"] == "x"


def test_ru_chart_and_render(tmp_path, monkeypatch):
    monkeypatch.setattr(sg, "HM_IMG_DIR", tmp_path / "drawings")
    from PIL import Image
    src = "https://image.hm.com/x/Size guide _ Women _ Upper body_Meternity Upper body_1.png"
    (tmp_path / "drawings").mkdir()
    Image.new("RGB", (400, 200), (200, 0, 0)).save(sg.drawing_path(src))
    chart = sg.ru_chart("H&M", "women", "Top", sg.hm_chart(hm_guide(img=src)))
    assert chart["title"] == "Женщины · Топы"
    assert chart["steps"][0] == ("Обхват груди", "Измерьте обхват груди в самом широком месте.")
    assert chart["blocks"][0]["rows"][0] == ["Размер", "EUR", "Обхват груди, см"]
    assert chart["blocks"][0]["rows"][2] == ["S", "34–36", "82,5"]      # Russian decimal comma
    assert chart["drawing_crop"] == 0.5 and chart["drawing"]
    path = tmp_path / "out" / "hm_women_top.jpg"
    scale = sgi.render(chart, path)
    assert 0.5 <= scale <= 1.0
    with Image.open(path) as im:
        assert im.format == "JPEG" and im.size == (1200, 1600)


def _write_build(tmp_path, entry_over=None, manifest_over=None):
    from PIL import Image
    entry = {"key": "ms_women_top", "brand": "M&S", "gender": "women", "category": "Top",
             "title_ru": "Женщины · Топы", "headline_tr": "KADIN ÜSTLER", "live_offers": 687,
             "translations": [["Bel", "Обхват талии, см"], ["XS", "XS"]], "status": "awaiting_go",
             "file": "ms_women_top.jpg", **(entry_over or {})}
    Image.new("RGB", (1200, 1600), "white").save(tmp_path / "ms_women_top.jpg", "JPEG")
    data = {"version": 1, "built_at": "2026-12-18T12:40:00", "charts": {"ms_women_top": entry}, "problems": [],
            "notes": [], "untranslated": [], **(manifest_over or {})}
    (tmp_path / "size_guides.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return tmp_path / "size_guides.json"


def test_check_passes_on_a_good_build(tmp_path):
    lines, problems = sg.check(_write_build(tmp_path), app_helpers={
        n: getattr(ui, n) for n in ("size_chart_rows", "size_chart_summary", "size_chart_pairs")})
    assert problems == []
    assert lines[0].startswith("Size charts: 1 (M&S 1, H&M 0)")
    assert lines[-1].startswith("App: 1 charts (M&S 1, H&M 0) for 687 live offers")


def test_check_names_what_is_wrong(tmp_path):
    assert sg.check(tmp_path / "size_guides.json")[1] == ["no size_guides.json: run python size_guides.py"]
    path = _write_build(tmp_path, {"translations": [["Bel", "Bel"], ["Göğüs", "Göğüs"], ["Basen", ""], ["XS", "XS"]],
                                   "status": "done?"},
                        {"untranslated": ["Yeni metin"], "problems": ["M&S women Kimono: no M&S size chart"]})
    problems = sg.check(path)[1]
    assert any("3 text(s) without proper Russian" in p for p in problems)
    assert any("unknown status 'done?'" in p for p in problems)
    assert any("could not translate" in p for p in problems)
    assert any(p.startswith("build: M&S women Kimono") for p in problems)
    (tmp_path / "ms_women_top.jpg").unlink()
    from PIL import Image
    Image.new("RGB", (100, 100)).save(tmp_path / "ms_women_top.jpg", "PNG")
    assert any("not JPEG 1200x1600" in p for p in sg.check(path)[1])
    broken = {"size_chart_rows": lambda d: 1 / 0, "size_chart_summary": None, "size_chart_pairs": None}
    assert any("helpers failed" in p for p in sg.check(path, app_helpers=broken)[1])


def test_check_loads_the_app_helpers():
    helpers = sg.app_helpers()
    assert set(helpers) == {"size_chart_rows", "size_chart_summary", "size_chart_pairs"}


def test_size_charts_check_is_listed():
    checks = json.load(open(os.path.join(ROOT, "health_checks.json"), encoding="utf-8"))["checks"]
    ids = [c["id"] for c in checks]
    c = checks[ids.index("size-charts")]
    assert c["run"] == "python size_guides.py --check" and c["why"]
    assert ids[-1] == "stock-levels" and ids.index("size-charts") < ids.index("products-list")


# --- the app's Size Charts tab -------------------------------------------------------------------------------

MANIFEST = {"built_at": "2026-12-18T12:40:18", "problems": [], "untranslated": [], "charts": {
    "hm_men_t_shirt": {"brand": "H&M", "gender": "men", "category": "T-Shirt", "live_offers": 27,
                       "status": "awaiting_go", "file": "hm_men_t_shirt.jpg", "headline_tr": "Üstler",
                       "title_ru": "Мужчины · Футболки", "translations": [["Bel cm", "Обхват талии, см"]]},
    "ms_women_top": {"brand": "M&S", "gender": "women", "category": "Top", "live_offers": 1687,
                     "status": "awaiting_go", "file": "ms_women_top.jpg"},
    "ms_men_top": {"brand": "M&S", "gender": "men", "category": "Top", "live_offers": 155, "status": "pushed"},
    "broken": "not a dict",
}}


def test_tab_is_registered_last():
    assert ui.TAB_SIZE_CHARTS == "Size Charts"
    assert ui.TAB_NAMES[-1] == "Size Charts"
    assert ui.TAB_BUILDERS["Size Charts"] is ui.SizeChartsTab


def test_size_chart_rows_order_and_text():
    rows = ui.size_chart_rows(MANIFEST)
    assert [r["key"] for r in rows] == ["ms_women_top", "ms_men_top", "hm_men_t_shirt"]
    assert rows[0]["offers"] == "1,687" and rows[0]["status"] == "waiting" and rows[0]["gender"] == "Women"
    assert rows[1]["status"] == "on Ozon"
    assert ui.size_chart_rows(None) == [] and ui.size_chart_rows({"charts": "x"}) == []


def test_size_chart_summary_and_pairs():
    line, extra = ui.size_chart_summary(MANIFEST)
    assert line == ("3 charts (M&S 2, H&M 1) for 1,869 live offers · 2 awaiting your go · built 2026-12-18 12:40")
    assert extra == ""
    _l, extra = ui.size_chart_summary({**MANIFEST, "problems": ["a", "b"], "untranslated": ["x"]})
    assert extra.startswith("2 problem(s): a; b") and "1 text(s) without a Russian translation" in extra
    assert ui.size_chart_summary({})[0].startswith("No size charts yet")
    assert ui.size_chart_pairs(MANIFEST["charts"]["hm_men_t_shirt"]) == [
        ("Üstler", "Мужчины · Футболки"), ("Bel cm", "Обхват талии, см")]
    assert ui.size_chart_pairs(None) == []


def test_size_chart_fit_keeps_the_shape():
    assert ui.size_chart_fit(600, 1600) == (600, 800)
    assert ui.size_chart_fit(2000, 800) == (600, 800)
    assert ui.size_chart_fit(0, 0) == (60, 80)


def test_size_charts_tab_in_real_tk(tmp_path, monkeypatch):
    """The tab lists the charts, shows the first one's photo and its Turkish -> Russian texts."""
    tkinter = pytest.importorskip("tkinter")
    from tkinter import ttk
    from PIL import Image
    try:
        root = tkinter.Tk()
    except tkinter.TclError:
        pytest.skip("no display")
    try:
        Image.new("RGB", (1200, 1600), "white").save(tmp_path / "ms_women_top.jpg", "JPEG")
        (tmp_path / "size_guides.json").write_text(json.dumps(MANIFEST, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setattr(sg, "MANIFEST", tmp_path / "size_guides.json")
        monkeypatch.setattr(sg, "OUT_DIR", tmp_path)

        class SyncThread:
            def __init__(self, target=None, daemon=None):
                self.target = target

            def start(self):
                self.target()

        class App:
            def __init__(self):
                self.root, self.tk, self.ttk, self.dpi = root, tkinter, ttk, 1.0
                self.posted = []

            def post(self, fn, *args):
                self.posted.append((fn, args))

        monkeypatch.setattr(ui.threading, "Thread", SyncThread)
        app = App()
        root.geometry("1200x800")
        frame = tkinter.Frame(root)
        frame.pack(fill="both", expand=True)
        tab = ui.SizeChartsTab(app, frame)
        tab.reload()
        while app.posted:
            fn, args = app.posted.pop(0)
            fn(*args)
        root.update()
        assert list(tab.tree.get_children()) == ["ms_women_top", "ms_men_top", "hm_men_t_shirt"]
        assert tab.tree.selection() == ("ms_women_top",)
        tab._show_selected()
        root.update()
        tab._draw_image()
        assert tab._photo is not None
        tab.tree.selection_set("hm_men_t_shirt")
        tab._show("hm_men_t_shirt")
        text = tab.text.get("1.0", "end")
        assert "Bel cm" in text and "Обхват талии, см" in text and "27 live offers" in text
        assert "3 charts" in tab.summary.cget("text")
    finally:
        root.destroy()
