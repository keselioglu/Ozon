"""Russian sizes by the rules the owner approved on 2026-12-19: ru_size_rules.py (reading a listing's brand size, the
rule, the plan, the push order, the size charts' column, the new-listing switch, the health check), ru_size_build.py
(the builder) and the old one-off's guard. No Ozon, M&S or H&M call: the committed rules file is read, everything
else is a small made-up table."""
import json

import pytest

import ozon_mapping as om
import ru_size_build as rb
import ru_size_rules as rr
import size_guides as sg

DATE = "2026-12-19"


def row(ru, ok=None, body=(0, 1), basis="approved", **kw):
    return {"ru": ru, "ok": [ru] if ok is None else ok, "body": list(body), "basis": basis, **kw}


def chart(brand, gender, category, sizes, uncovered=()):
    return {"brand": brand, "gender": gender, "category": category, "measure": rr.measure_for(gender, category),
            "table": "t", "uncovered": list(uncovered), "sizes": sizes}


def table(*charts):
    return {"version": 1, "rules_date": DATE, "built_at": "2026-12-19T17:00:00",
            "charts": {rr.chart_key(c["brand"], c["gender"], c["category"]): c for c in charts}}


W_DRESS = chart("M&S", "women", "Dress", {
    "UK 12": row(46, body=(90, 94)), "UK 14": row(50, [48, 50], body=(94, 98)),
    "UK 16": row(52, body=(98, 104)), "UK 18": row(54, body=(104, 110))})
M_TSHIRT = chart("M&S", "men", "T-Shirt", {
    "XS": row(42, [], body=(81, 86), no_data=True), "M": row(48, body=(94, 102)), "L": row(52, body=(102, 110)),
    "XL": row(56, body=(110, 118))})
HM_TOP = chart("H&M", "women", "Top", {"M": row(46, body=(92, 100)), "L": row(50, body=(100, 107)),
                                       "EUR 38": row(44, body=(88, 92))}, uncovered=["3XS"])
HM_BLOUSE = chart("H&M", "women", "Blouse", {"M": row(46, body=(92, 100)), "3XL": row(64, body=(131, 143))})
HM_COAT = chart("H&M", "women", "Coat", {"M": row(46, body=(92, 100)), "3XL": row(64, body=(131, 143))})
TABLE = table(W_DRESS, M_TSHIRT, HM_TOP, HM_BLOUSE, HM_COAT)

LABELS = {1: "Dress", 2: "T-Shirt", 3: "Socks", 4: "Top", 5: "Skirt"}


@pytest.fixture(autouse=True)
def labels(monkeypatch):
    monkeypatch.setattr(sg, "label_for_type", lambda t: LABELS.get(t))


def rec(oid, ru, maker=None, type_id=1, gender="Женский", page=100, colour="red", **kw):
    attrs = [{"id": 9163, "values": [{"value": gender}]},
             {"id": 4295, "values": [{"dictionary_value_id": 1000 + int(ru) if str(ru).isdigit() else 7,
                                      "value": str(ru)}]},
             {"id": 10096, "values": [{"value": colour}]}]
    if maker is not None:
        attrs.append({"id": 9533, "values": [{"value": maker}]})
    return {"offer_id": oid, "id": 1, "sku": 2, "name": "n", "type_id": type_id, "description_category_id": 9,
            "attributes": attrs, "model_info": {"model_id": page} if page else {}, "images": [], **kw}


# --- reading a listing's brand size -------------------------------------------------------------------------

@pytest.mark.parametrize("brand, gender, maker, offer_id, want", [
    ("M&S", "women", "42 (UK 14)", "MS-T1-RED-42", "UK 14"),
    ("M&S", "women", "42 (UK 14REG)", "MS-T1-RED-42", "UK 14"),
    ("M&S", "women", "8-10 (UK 8-10)", "MS-T1-RED-S", "S"),               # M&S's own letter size
    ("M&S", "women", "24-26 (UK 24-26)", "MS-T1-RED-XXL", "UK 24/26"),     # no such letter size: no rule
    ("M&S", "women", "M-40EU/UK12", "MAR-T1-RED-M", "M"),                 # old format: the offer id says which
    ("M&S", "women", "M-40EU/UK12", "MAR-T1-RED-40EU", "UK 12"),
    ("M&S", "women", "S (UK S)", "MS-T1-RED-S", "S"),
    ("M&S", "women", "", "MS-T1-RED-40", "UK 12"),                        # no maker size: the offer id's EU number
    ("M&S", "women", "", "MS-T1-RED-XL", "XL"),
    ("M&S", "women", "5-6 YAŞ", "MS-T1-RED-5", None),                     # kids
    ("M&S", "men", "L (UK L)", "MS-T1-NAVY-L", "L"),
    ("M&S", "men", "XXXL", "MS-T1-NAVY-XXXL", "3XL"),
    ("M&S", "men", "", "MS-T1-NAVY-42", "L"),                             # letter -> EU number in the offer id
    ("M&S", "men", "32/30", "MS-T1-NAVY-3230", None),                     # waist inches
    ("H&M", "women", "M", "HM-0123456789-M", "M"),
    ("H&M", "women", "38", "HM-0123456789-38", "EUR 38"),
    ("H&M", "women", "", "HM-0123456789-2XL", "XXL"),
    ("H&M", "women", "36/38", "HM-0123456789-3638", "EUR 36/38"),
    ("H&M", "women", "75B", "HM-0123456789-75B", None),                   # a bra size
    ("Other", "women", "M", "ZARA-1-M", None),
])
def test_size_key(brand, gender, maker, offer_id, want):
    assert rr.size_key(brand, gender, maker, offer_id) == want


def test_the_tables_copied_from_the_listing_code_are_still_equal():
    """The rules read sizes the way the listings were made: a change there must show up here."""
    assert rr.LETTER_EU == om.LETTER_TO_EU_SIZE
    assert {k: str(v) for k, v in rb.OLD_LETTER_RU.items()} == om.LETTER_TO_RU_SIZE
    for uk, ru in om.UK_TO_RU_SIZE.items():
        assert rb.old_rule(f"UK {uk}") == int(ru)
    assert rb.old_rule("EUR 38") == 44 and rb.old_rule("XL") == 50 and rb.old_rule("3XS") is None
    assert rr.brand_of("SML-HM-0123456789-M") == "H&M" and rr.brand_of("MS-T1-RED-40") == "M&S"


def test_measure_for():
    assert rr.measure_for("women", "Dress") == "bust" and rr.measure_for("women", "Skirt") == "hips"
    assert rr.measure_for("men", "Shirt") == "chest" and rr.measure_for("men", "Trousers") == "waist"
    assert rr.measure_for("women", "Socks") is None and rr.measure_for("women", "Bra") is None


# --- the rule -----------------------------------------------------------------------------------------------

def test_rule_for_takes_its_own_chart_then_what_the_other_charts_agree_on():
    assert rr.rule_for("M&S", "women", "Dress", "UK 16", TABLE)["ru"] == 52
    got = rr.rule_for("H&M", "women", "Top", "3XL", TABLE)          # the Top guide stops before 3XL
    assert got["ru"] == 64 and got["via"] == "other charts"
    assert rr.rule_for("H&M", "women", "Top", "M", TABLE)["via"] == "chart"
    assert rr.rule_for("H&M", "women", "Top", "3XS", TABLE) is None           # no chart has it
    assert rr.rule_for("M&S", "women", "Socks", "S", TABLE) is None           # no body-size rule
    assert rr.rule_for("Other", "women", "Dress", "UK 16", TABLE) is None
    split = table(HM_TOP, HM_BLOUSE, chart("H&M", "women", "Coat", {"3XL": row(66)}))
    assert rr.rule_for("H&M", "women", "Top", "3XL", split) is None           # the other charts disagree


def test_decide():
    assert rr.decide(50, row(52)) == (52, "rule")
    assert rr.decide(48, row(50, [48, 50])) == (48, "keep")             # most tables accept the size it has
    assert rr.decide(50, row(50, [])) == (50, "keep")
    assert rr.decide(44, row(42, [], no_data=True)) == (44, "no_data")  # Ozon's chart does not cover the body


def test_plan_changes_what_the_rules_change_and_says_why_the_rest_is_left():
    records = [
        rec("MS-T1-RED-40", 46, "40 (UK 12)"),                    # already right
        rec("MS-T1-RED-42", 48, "42 (UK 14)"),                    # 48 is accepted: stays, though the rule says 50
        rec("MS-T1-RED-44", 50, "44 (UK 16)"),                    # 50 -> 52
        rec("MS-T2-NAVY-XS", 42, "XS", 2, "Мужской", page=200),   # Ozon's chart does not cover it
        rec("MS-T2-NAVY-L", 48, "L", 2, "Мужской", page=200),     # 48 -> 52
        rec("MS-T3-RED-M", "универсальный", "M", 3, page=300),    # socks
        rec("MS-T4-RED-5", 40, "5-6 YAŞ", page=301),              # kids
        rec("MS-T5-RED-50", 56, "50 (UK 22)"),                    # a size without a rule
        rec("ZARA-1-M", 46, "M", page=302),                       # another brand
        rec("MS-T6-RED-40", 46, "40 (UK 12)", type_id=99, page=303),   # unknown category
    ]
    rows, skipped = rr.plan(records, TABLE)
    got = {r["offer_id"]: (r["size"], r["cur"], r["new"], r["why"], r["change"]) for r in rows}
    assert got == {"MS-T1-RED-40": ("UK 12", 46, 46, "keep", False),
                   "MS-T1-RED-42": ("UK 14", 48, 48, "keep", False),
                   "MS-T1-RED-44": ("UK 16", 50, 52, "rule", True),
                   "MS-T2-NAVY-XS": ("XS", 42, 42, "no_data", False),
                   "MS-T2-NAVY-L": ("L", 48, 52, "rule", True)}
    assert sum(skipped.values()) == 4 and skipped["no gender or category"] == 1
    s = rr.summary(rows, skipped)
    assert (s["changes"], s["up"], s["down"], s["pages"], s["no_data"], s["held"]) == (2, 2, 0, 2, 1, 0)
    assert s["by_brand"] == {"M&S women": {"listings": 3, "changes": 1}, "M&S men": {"listings": 2, "changes": 1}}


def test_a_page_where_two_brand_sizes_would_share_a_russian_size_keeps_all_its_sizes():
    """UK 14 keeps 50 (accepted); UK 12 would move 48 -> ... no: here UK 16's 50 -> 52 is fine, but a second
    listing that stays on 52 under another brand size makes the page ambiguous."""
    records = [rec("MS-T1-RED-44", 50, "44 (UK 16)"), rec("MS-T1-RED-99", 52, "99 (UK 30)"),
               rec("MS-T1-BLUE-44", 50, "44 (UK 16)", colour="blue")]
    rows, _ = rr.plan(records, TABLE)
    by = {r["offer_id"]: r for r in rows}
    assert by["MS-T1-RED-44"]["new"] == 50 and by["MS-T1-RED-44"]["held"] == rr.HELD_CLASH
    assert by["MS-T1-BLUE-44"]["new"] == 52 and not by["MS-T1-BLUE-44"]["held"]      # another colour: fine
    assert not by["MS-T1-RED-44"]["change"]


def test_two_listings_of_the_same_brand_size_may_share_their_size():
    """Two source articles on one page: both L 48 -> 52 is no clash."""
    records = [rec("MS-T2-NAVY-L", 48, "L", 2, "Мужской"), rec("MS-T9-NAVY-L", 48, "L", 2, "Мужской")]
    rows, _ = rr.plan(records, TABLE)
    assert [r["new"] for r in rows] == [52, 52] and not any(r["held"] for r in rows)


# --- the push order ---------------------------------------------------------------------------------------

def _ch(oid, size, cur, new):
    return {"offer_id": oid, "size": size, "cur": cur, "new": new}


def test_push_order_moves_the_biggest_first_when_sizes_go_up():
    rows = [_ch("a", "M", 46, 48), _ch("b", "L", 48, 52), _ch("c", "XL", 50, 56)]
    order, stuck = rr.push_order(rows)
    assert [r["offer_id"] for r in order] == ["c", "b", "a"] and stuck == []
    showing = {r["offer_id"]: (r["cur"], r["size"]) for r in rows}
    for r in order:                                   # no step makes two different sizes share a Russian size
        showing[r["offer_id"]] = (r["new"], r["size"])
        seen = {}
        for ru, size in showing.values():
            assert seen.setdefault(ru, size) == size
    assert rr.push_order([_ch("a", "M", 46, 46)]) == ([], [])


def test_push_order_goes_smallest_first_when_sizes_go_down_and_waits_for_a_blocked_size():
    rows = [_ch("a", "S", 44, 42), _ch("b", "XS", 42, 40)]
    assert [r["offer_id"] for r in rr.push_order(rows)[0]] == ["b", "a"]
    # a listing that keeps 52 under another brand size blocks the move to 52 for good
    order, stuck = rr.push_order([_ch("b", "L", 48, 52)], others=[(52, "XL"), ("универсальный", "x")])
    assert order == [] and [r["offer_id"] for r in stuck] == ["b"]
    # the same brand size on 52 (a second article of the page) does not
    assert rr.push_order([_ch("b", "L", 48, 52)], others=[(52, "L")])[1] == []


def test_page_groups_and_value_ids():
    records = [rec("MS-T2-NAVY-M", 46, "M", 2, "Мужской"), rec("MS-T2-NAVY-L", 48, "L", 2, "Мужской"),
               rec("MS-T2-NAVY-XS", 42, "XS", 2, "Мужской"), rec("ZARA-1-L", 50, "L"),
               rec("MS-T2-GREY-L", 48, "L", 2, "Мужской", colour="grey"),
               rec("MS-T7-NAVY-L", 48, "L", 2, "Мужской", page=None)]
    rows, _ = rr.plan(records, TABLE)
    groups = rr.page_groups(records, rows)
    assert set(groups) == {(100, "red"), (100, "grey"), ("", "MS-T7-NAVY-L")}
    red = groups[100, "red"]
    assert sorted(r["offer_id"] for r in red["changes"]) == ["MS-T2-NAVY-L", "MS-T2-NAVY-M"]
    assert sorted(red["others"], key=str) == [("50", "L"), (42, "XS")]       # its own size text when no rule read it
    assert rr.value_ids(records) == {"46": 1046, "48": 1048, "42": 1042, "50": 1050}
    assert rr.value_id_for("48", 1, {"48": 1048}) == 1048


# --- the size charts' column ----------------------------------------------------------------------------------

def test_chart_column_by_letter_by_eu_number_and_for_a_double_size():
    rows = [["Beden", "EUR"], ["M", "40–42"], ["L", "44–46"], ["3XS", "30"], ["9XL", "70"]]
    got = rr.chart_ru_column("H&M", "women", "Top", ("letter", 0), rows, TABLE)
    assert got["values"] == ["46", "50", None, None]
    assert got["pairs"] == [["M", "46"], ["L", "50"]] and got["missing"] == ["9XL"]     # 3XS is a known gap
    ms = [["BEDEN", "UK", "EU"], ["M", "12", "40"], ["M", "14", "42"], ["L", "16–18", "44–46"], ["?", "x", "S"]]
    got = rr.chart_ru_column("M&S", "women", "Dress", ("eu", 2), ms, TABLE)             # EU - 28 = UK
    assert got["values"] == ["46", "50", "52–54", None] and got["missing"] == []
    assert rr.chart_ru_column("M&S", "women", "Socks", ("shoe", 0), ms, TABLE) is None  # no body-size rule
    assert rr.chart_ru_column("M&S", "women", "Dress", None, ms, TABLE) is None


def test_size_guides_shows_the_rules_sizes_and_keeps_the_old_table_where_there_is_no_rule():
    chart_ = {"blocks": [{"title": None, "rows": [["Beden", "EUR"], ["M", "40–42"], ["L", "44–46"], ["3XS", "30"]],
                          "ru": ("letter", 0)}]}
    pairs, problems = sg.apply_ru_rules("H&M", "women", "Top", chart_, TABLE)
    assert pairs == [["M", "46"], ["L", "50"]] and problems == []
    assert sg.ru_sizes(chart_["blocks"][0]) == [("M", "46"), ("L", "50"), ("3XS", None)]   # not the old 46 / 48
    rows, col = sg.with_ru_column(chart_["blocks"][0], chart_["blocks"][0]["rows"])
    assert col == 1 and [r[1] for r in rows] == ["Российский размер", "46", "50", "—"]
    socks = {"blocks": [{"title": None, "rows": [["EU"], ["39.5"]], "ru": ("shoe", 0)}]}
    assert sg.apply_ru_rules("H&M", "women", "Socks", socks, TABLE) == ([], [])
    assert sg.ru_sizes(socks["blocks"][0]) == [("39.5", "38.5")]                           # the old shoe rule
    gap = {"blocks": [{"title": None, "rows": [["Beden"], ["9XL"]], "ru": ("letter", 0)}]}
    assert "no Russian size rule for 9XL" in sg.apply_ru_rules("H&M", "women", "Top", gap, TABLE)[1][0]


# --- new listings (the switch) ------------------------------------------------------------------------------

IDS = {str(n): 1000 + n for n in range(38, 82, 2)}


def item(oid, ru, maker, gender=om.GENDER_FEMALE_ID, type_id=1, colour="RED"):
    return {"offer_id": oid, "type_id": type_id, "attributes": [
        {"id": 4295, "values": [{"dictionary_value_id": IDS[str(ru)]}]},
        {"id": 9163, "values": [{"dictionary_value_id": gender}]},
        {"id": 10097, "values": [{"value": colour}]},
        {"id": 9533, "values": [{"value": maker}]}]}


def ru_of(it):
    return next(a["values"][0]["dictionary_value_id"] - 1000 for a in it["attributes"] if a["id"] == 4295)


@pytest.fixture
def fresh_stats(monkeypatch):
    monkeypatch.setattr(rr, "NEW_ITEM_STATS", type(rr.NEW_ITEM_STATS)())


def test_the_switch_is_on_since_the_owners_go():
    """Owner 2026-12-22: "Turn the switch on now". Read from the source: tests/conftest.py turns it off for tests."""
    src = (rr.HERE / "ru_size_rules.py").read_text(encoding="utf-8")
    assert "\nNEW_PRODUCTS_LIVE = True\n" in src, "going back is the owner's decision: flip it in its own commit"


def test_new_listings_keep_the_old_sizes_until_the_owners_go(fresh_stats, monkeypatch):
    assert rr.NEW_PRODUCTS_LIVE is False       # tests/conftest.py
    monkeypatch.setattr(rr, "load_table", lambda *a, **k: pytest.fail("the rules must not even be read"))
    items = [item("MS-T1-RED-44", 50, "44 (UK 16)")]
    before = json.dumps(items)
    assert rr.apply_to_new_items(items) is items and json.dumps(items) == before
    assert rr.new_items_line() == ""


def test_new_listings_follow_the_rules_once_live(fresh_stats):
    items = [item("MS-T1-RED-40", 46, "40 (UK 12)"), item("MS-T1-RED-44", 50, "44 (UK 16)"),
             item("MS-T1-RED-46", 52, "46 (UK 18)"), item("MS-T1-RED-50", 56, "50 (UK 22)")]
    rr.apply_to_new_items(items, live=True, table=TABLE, size_ids=IDS)
    assert [ru_of(i) for i in items] == [46, 52, 54, 56]             # UK 22 has no rule: it keeps its size
    assert rr.new_items_line() == ("Russian sizes by the rules of 2026-12-19: 4 new offer(s), 2 with another size "
                                   "than the old table, 0 product(s) kept on the old sizes")
    men = [item("MS-T2-NAVY-L", 48, "L (UK L)", om.GENDER_MALE_ID, 2)]
    rr.apply_to_new_items(men, live=True, table=TABLE, size_ids=IDS)
    assert ru_of(men[0]) == 52


def test_a_new_product_whose_sizes_would_collide_keeps_the_old_sizes(fresh_stats):
    """UK 16 -> 52 while a size without a rule already says 52: the whole product stays as built."""
    logs = []
    items = [item("MS-T1-RED-44", 50, "44 (UK 16)"), item("MS-T1-RED-99", 52, "99 (UK 30)"),
             item("MS-T1-BLUE-44", 50, "44 (UK 16)", colour="BLUE")]
    rr.apply_to_new_items(items, live=True, table=TABLE, size_ids=IDS, log=logs.append)
    assert [ru_of(i) for i in items] == [50, 52, 50] and "old sizes kept" in logs[0]
    assert rr.NEW_ITEM_STATS["products_held"] == 1 and rr.NEW_ITEM_STATS["changed"] == 0


def test_a_rules_problem_never_costs_a_new_offer(fresh_stats, tmp_path):
    logs = []
    items = [item("MS-T1-RED-44", 50, "44 (UK 16)")]

    def broken(*a, **k):
        raise ValueError("no rules file")
    import ru_size_rules
    real = ru_size_rules.new_item_sizes
    ru_size_rules.new_item_sizes = broken
    try:
        assert rr.apply_to_new_items(items, live=True, log=logs.append) is items
    finally:
        ru_size_rules.new_item_sizes = real
    assert ru_of(items[0]) == 50 and "not applied" in logs[0] and rr.NEW_ITEM_STATS["errors"] == 1
    # a size Ozon's list does not have: the product keeps what it was built with
    assert rr.new_item_sizes(items, TABLE, {"50": 1050})[1].startswith("Russian size 52 is not in Ozon's list")


def test_the_new_products_build_calls_the_switch_before_its_clash_check(monkeypatch):
    """run_new_products.pick_and_build: each product's items pass through apply_to_new_items (a no-op until the
    go) before the same-run variant clash check reads their Russian sizes."""
    import anthropic
    import hm_catalog
    import ozon_translations
    import run_new_products as rnp
    import upload_to_ozon
    import variant_aspects as va
    from types import SimpleNamespace
    calls = []
    monkeypatch.setattr(ozon_translations, "PRODUCT_TRANSLATIONS", {})
    monkeypatch.setattr(hm_catalog, "specs_for_translation", lambda det: "{}")
    monkeypatch.setattr(hm_catalog, "build_items", lambda rec_, det, tr, rate, dims: [
        {"offer_id": f"HM-{rec_['article']}-M", "price": "1", "name": "n", "_stock": 2}])
    monkeypatch.setattr(upload_to_ozon, "find_existing_offer_ids", lambda ids: set())
    monkeypatch.setattr(upload_to_ozon, "package_dimensions", lambda title: {})
    monkeypatch.setattr(anthropic, "Anthropic", lambda *a, **k: SimpleNamespace(fake=True))
    monkeypatch.setattr(rnp, "log", lambda msg="": None)
    monkeypatch.setattr(rnp, "translate", lambda *a, **k: ({"name": "n"}, None))
    monkeypatch.setattr(rr, "apply_to_new_items", lambda items, **k: calls.append(("sizes", items[0]["offer_id"])))
    real_clash = va.find_clash
    monkeypatch.setattr(va, "find_clash", lambda items, built: (calls.append(("clash", items[0]["offer_id"])),
                                                                real_clash(items, built))[1])
    report = {}
    chosen, _spares = rnp.pick_and_build(
        {}, {"Dress": [{"rec": {"article": "0123456789", "title": "t"}, "detail": {}}]}, {("H&M", "Dress"): 5},
        set(), {"total": 5, "plan_total": 5, "per_category": {}, "fill_remainder": False}, False, report)
    assert len(chosen) == 1
    assert calls == [("sizes", "HM-0123456789-M"), ("clash", "HM-0123456789-M")]
    assert "ru_sizes" not in report                                   # nothing to report while the switch is off
    assert "ru_size_rules" in rnp.PRELOAD and "size_guides" in rnp.PRELOAD


# --- the committed rules and the health check --------------------------------------------------------------

def test_the_committed_rules_still_give_every_row_the_owner_approved(tmp_path):
    """ru_size_rules.json (in git) against the decision record ru_size_approved.json (in git)."""
    lines, problems = rr.check(manifest_path=tmp_path / "none.json", log_path=tmp_path / "none.jsonl", live=False)
    assert problems == []
    assert any("115 of 115 approved row(s) in the rules" in line for line in lines)
    approved = json.loads(rr.APPROVED_FILE.read_text(encoding="utf-8"))
    assert approved["decision"]["on"] == rr.RULES_DATE == rr.load_table()["rules_date"]
    assert approved["snapshot"]["changes"] == 11797 and len(approved["rows"]) == 115
    t = rr.load_table()
    assert rr.rule_for("H&M", "women", "Top", "XL", t)["ru"] == 56            # was 50 by the old table
    assert rr.rule_for("M&S", "women", "Blouse", "UK 8", t)["ru"] == 42       # the owner's call: stays
    assert rr.rule_for("M&S", "men", "T-Shirt", "XS", t)["no_data"] is True   # Ozon's chart does not cover it
    for c in t["charts"].values():
        for r in c["sizes"].values():
            assert rr.RU_MIN <= r["ru"] <= rr.RU_MAX and r["ru"] % 2 == 0


def _files(tmp_path, tab, approved_rows=(), manifest=None, log_lines=()):
    paths = {k: tmp_path / f"{k}.json" for k in ("table", "approved", "manifest")}
    paths["table"].write_text(json.dumps(tab), encoding="utf-8")
    paths["approved"].write_text(json.dumps({"decision": {"on": DATE}, "rows": list(approved_rows)}),
                                 encoding="utf-8")
    if manifest is not None:
        paths["manifest"].write_text(json.dumps({"charts": manifest}), encoding="utf-8")
    log = tmp_path / "push.jsonl"
    log.write_text("".join(json.dumps(e) + "\n" for e in log_lines), encoding="utf-8")
    return dict(table_path=paths["table"], approved_path=paths["approved"], manifest_path=paths["manifest"],
                log_path=log)


def _approved(size, ru, body):
    return {"brand": "M&S", "gender": "women", "measure": "bust", "size": size, "ru": ru, "body": list(body)}


def test_check_passes_on_a_sound_table_and_says_what_it_looked_at(tmp_path):
    entry = {"brand": "M&S", "gender": "women", "category": "Dress", "ru_rules": DATE,
             "ru_rule_sizes": [["UK 12", "46"], ["UK 16", "52"]]}
    socks = {"brand": "M&S", "gender": "women", "category": "Socks"}              # no body-size rule: not compared
    lines, problems = rr.check(live=False, **_files(
        tmp_path, table(W_DRESS), [_approved("UK 16", 52, (98.5, 104))],
        {"ms_women_dress": entry, "ms_women_socks": socks}))
    assert problems == []
    assert "1 of 1 approved row(s) in the rules" in lines[1]
    assert lines[2] == "Size chart photos: 1 of 1 built with these rules"
    assert "0 listing(s) changed so far" in lines[3] and "still get the old sizes" in lines[3]


@pytest.mark.parametrize("sizes, text", [
    ({"UK 12": row(47)}, "is not an even number 38-80"),
    ({"UK 12": row(36)}, "is not an even number 38-80"),
    ({"UK 12": row(46, [48], basis="kept")}, "46 is not a size its tables accept [48]"),
    ({"UK 12": row(48, body=(90, 94)), "UK 14": row(48, body=(94, 98))}, "do not rise with the body"),
])
def test_check_fails_on_a_bad_row(tmp_path, sizes, text):
    _lines, problems = rr.check(live=False, **_files(tmp_path, table(chart("M&S", "women", "Dress", sizes))))
    assert len(problems) == 1 and text in problems[0]


def test_check_fails_when_an_approved_row_is_changed_or_gone(tmp_path):
    files = _files(tmp_path, table(W_DRESS), [_approved("UK 16", 54, (98, 104)), _approved("UK 20", 56, (110, 116)),
                                              _approved("UK 12", 46, (80, 84))])       # 3rd: another body
    _lines, problems = rr.check(live=False, **files)
    assert len(problems) == 1 and problems[0].startswith("3 approved row(s) changed or gone from the rules")
    assert "UK 16 -> 54 (rules: [52])" in problems[0] and "UK 20 -> 56 (no such row)" in problems[0]


def test_check_fails_on_photos_from_before_the_rules_or_showing_another_size(tmp_path):
    old = {"brand": "M&S", "gender": "women", "category": "Dress"}
    wrong = {"brand": "M&S", "gender": "women", "category": "Dress", "ru_rules": DATE,
             "ru_rule_sizes": [["UK 12", "46"], ["UK 16", "50"], ["UK 30", "70"]]}
    _l, problems = rr.check(live=False, **_files(tmp_path, table(W_DRESS), manifest={"ms_women_dress": old}))
    assert len(problems) == 1 and "1 size chart photo(s) built before the rules of 2026-12-19" in problems[0]
    _l, problems = rr.check(live=False, **_files(tmp_path, table(W_DRESS), manifest={"ms_women_dress": wrong}))
    assert len(problems) == 1 and problems[0].startswith("2 size chart row(s) show another Russian size")
    assert "UK 16: photo 50, rule 52" in problems[0]


def test_check_fails_when_live_listings_changed_but_new_ones_still_get_the_old_sizes(tmp_path):
    log = [{"offer_id": "MS-T1-RED-44", "verified": True, "ru_before": 50, "ru_after": 52},
           {"offer_id": "MS-T1-RED-46", "verified": False, "ru_before": 52, "ru_after": 54},
           {"offer_id": "MS-T1-RED-48", "verified": True, "url": "u"}]              # a chart only
    files = _files(tmp_path, table(W_DRESS), log_lines=log)
    assert rr.pushed_changes(files["log_path"]) == {"MS-T1-RED-44": 52}
    _l, problems = rr.check(live=False, **files)
    assert len(problems) == 1 and "set ru_size_rules.NEW_PRODUCTS_LIVE = True" in problems[0]
    lines, problems = rr.check(live=True, **files)
    assert problems == [] and "1 listing(s) changed so far; new listings follow the rules" in lines[-1]


def test_check_fails_without_a_rules_file(tmp_path):
    lines, problems = rr.check(table_path=tmp_path / "missing.json")
    assert lines == [] and "missing.json" in problems[0] and "ru_size_build.py" in problems[0]
    bad = tmp_path / "bad.json"
    bad.write_text('{"charts": {}}', encoding="utf-8")
    assert "is not a Russian size rules file" in rr.check(table_path=bad)[1][0]


def test_write_plan(tmp_path):
    rows, skipped = rr.plan([rec("MS-T1-RED-44", 50, "44 (UK 16)"), rec("MS-T1-RED-40", 46, "40 (UK 12)")], TABLE)
    doc = rr.write_plan(rows, skipped, "test", json_path=tmp_path / "p.json", csv_path=tmp_path / "p.csv")
    assert doc["summary"]["changes"] == 1 and doc["new_products_live"] is False
    assert [c["offer_id"] for c in doc["changes"]] == ["MS-T1-RED-44"]
    text = (tmp_path / "p.csv").read_text(encoding="utf-8-sig").splitlines()
    assert text[0].startswith("offer_id,sku,brand") and text[1].startswith("MS-T1-RED-44,2,M&S,women,Dress,UK 16")
    assert json.loads((tmp_path / "p.json").read_text(encoding="utf-8"))["rules_date"] == DATE


# --- the builder ------------------------------------------------------------------------------------------

def _src(name, first, last, lo, step=4, shift=0):
    """A reference table: Russian sizes first..last, bust / hips bands of `step` cm from `lo`."""
    rows = []
    for i, n in enumerate(range(first, last + 2, 2)):
        a = lo + shift + i * step
        rows.append([n, [a, a + step], None, [a + 6, a + 6 + step]])
    return {"id": name, "name": name, "rows": rows}


APPROVED = {"decision": {"on": DATE}, "method": {"overlap_share": 0.3334},
            "sources": {"women": [_src("ozon", 40, 60, 78), _src("b", 40, 56, 78), _src("c", 40, 56, 78)],
                        "men": [_src("ozon", 44, 60, 86)]},
            "rows": []}
MS_CHART = {"blocks": [{"rows": [
    ["BEDEN", "BEDEN (İNGİLTERE)", "AVRUPA BEDENİ", "GÖĞÜS (cm)", "BEL (cm)"],
    ["XS", "6", "34", "80", "62"], ["S", "8", "36", "84", "66"], ["S", "10", "38", "88", "70"],
    ["M", "12", "40", "92", "74"]]}]}
HM_CHART = {"blocks": [{"rows": [["Beden", "EUR", "Göğüs cm"], ["3XS", "30", "82–86"], ["S", "36–38", "86–94"],
                                 ["M", "40–42", "94–102"]]}]}


def test_reference_tables_accept_a_size_by_a_third_of_the_narrower_range():
    bs = rb.bands(APPROVED["sources"]["women"][0], "bust")
    assert bs[0] == (40, 78, 82) and rb.parts(bs)[1] == (42, 82, 86)
    assert rb.accept(bs, (86, 90), 0.3334) == {44}
    assert rb.accept(bs, (88, 92), 0.3334) == {44, 46}          # half of each
    assert rb.accept(bs, (85, 89), 0.3334) == {44}              # a quarter of 42 is not enough
    assert rb.accept(bs, (60, 64), 0.3334) is None              # its middle is off the table: no vote
    assert rb.accept([], (60, 64), 0.3334) is None
    whole_cm = [(44, 88, 91), (46, 92, 95), (48, 96, 99)]       # printed in whole cm: 91.5 is the border
    assert rb.parts(whole_cm) == [(44, 87.5, 91.5), (46, 91.5, 95.5), (48, 95.5, 99.5)]
    assert rb.accepted_by_most([{44}, {44, 46}, None]) == [44]
    assert rb.accepted_by_most([{44}, {46}]) == [] and rb.sets_text([None, set(), {46, 44}]) == ["—", "none", "44/46"]


def test_body_ranges_of_ms_and_hm_sizes():
    tab = rb.ms_sizes(MS_CHART, "women", "bust")
    assert tab["UK 8"] == ("points", (84.0,)) and tab["S"] == ("points", (84.0, 88.0)) and "L" not in tab
    iv = rb.intervals(tab)
    assert iv["UK 6"] == (78, 82) and iv["UK 12"] == (90, 94)          # halfway to the neighbours
    assert iv["XS"] == (78, 82) and iv["S"] == (82, 90) and iv["M"] == (90, 94)
    hm = rb.hm_sizes(HM_CHART, "bust")
    assert hm["S"] == (86, 94) and hm["EUR 36"] == (86, 90) and hm["EUR 38"] == (90, 94) and hm["3XS"] == (82, 86)
    by_number = {"blocks": [{"rows": [["EUR", "Göğüs cm"], ["36", "84–88"], ["38", "88–92"], ["40", "92–96"]]}]}
    assert rb.hm_sizes(by_number, "bust")["S"] == (84, 92)             # the letter = its numbers
    assert rb.hm_sizes(HM_CHART, "hips") == {} and rb.ms_sizes(MS_CHART, "women", "hips") == {}


def test_build_chart_keeps_approved_rows_and_works_out_the_rest_the_same_way():
    approved = {**APPROVED, "rows": [
        {"brand": "M&S", "gender": "women", "measure": "bust", "size": "S", "body": [82, 90], "ru": 42, "ozon": 42,
         "no_data": False, "tables_accept": ["42/44", "42/44", "42/44"]}]}
    c = rb.build_chart("M&S", "women", "Dress", MS_CHART, approved)
    got = {s: (e["ru"], e["basis"]) for s, e in c["sizes"].items()}
    assert got == {"XS": (40, "ozon"),            # the old table said 42; Ozon's chart says 40
                   "S": (42, "approved"),         # the owner's row wins over the old table's 44
                   "M": (46, "kept"),             # the old size is one the tables accept
                   "UK 6": (40, "kept"), "UK 8": (42, "kept"), "UK 10": (44, "kept"), "UK 12": (46, "kept")}
    assert c["sizes"]["S"]["ok"] == [42, 44] and c["measure"] == "bust" and c["uncovered"] == []
    assert c["sizes"]["S"]["_sets"] == ["42/44", "42/44", "42/44"]
    assert rb.build_chart("M&S", "women", "Socks", MS_CHART, approved) is None      # no body-size rule


def test_build_chart_gives_no_rule_to_sizes_ozon_cannot_place():
    """3XS: a size we never list (the old table has none). EUR 30: the old table's 36 is under the smallest size
    every Ozon type lists. EUR 42: its body (98-102) is past the end of Ozon's chart here (78-98)."""
    short = {**APPROVED, "sources": {**APPROVED["sources"], "women": [
        _src("ozon", 40, 48, 78), _src("b", 40, 56, 78), _src("c", 40, 56, 78)]}}
    c = rb.build_chart("H&M", "women", "Top", HM_CHART, short)
    assert c["uncovered"] == ["3XS", "EUR 30", "EUR 42"]
    assert {s: (e["ru"], e["basis"]) for s, e in c["sizes"].items()} == {
        "S": (44, "kept"),                       # 86-94 cm: 44 and 46 both fit, the old 44 stays
        "M": (48, "ozon"),                       # 94-102 cm: the old table said 46
        "EUR 36": (44, "ozon"), "EUR 38": (46, "ozon"), "EUR 40": (48, "ozon")}      # EUR + 6 was a size too small
    assert c["sizes"]["M"]["ok"] == [48, 50] and c["sizes"]["S"]["ok"] == [44, 46]
    wide = rb.build_chart("H&M", "women", "Top", HM_CHART, APPROVED)
    assert wide["uncovered"] == ["3XS", "EUR 30"] and wide["sizes"]["EUR 42"]["ru"] == 50


def test_sizes_always_rise_with_the_body():
    ps = rb.parts(rb.bands(APPROVED["sources"]["women"][0], "bust"))
    free = dict(fixed=None, relaxed=None, acc={}, n_on=0)
    items = [{"size": "S", "mid": 88, "s_oz": {44}, "anchor": 44, **free},
             {"size": "M", "mid": 89, "s_oz": {44}, "anchor": 46, **free},       # Ozon alone would repeat 44
             {"size": "L", "mid": 96, "fixed": 48, "relaxed": None, "s_oz": {48}, "acc": {}, "n_on": 0, "anchor": 48}]
    assert rb.solve_family(items, ps) == {"S": 44, "M": 46, "L": 48}
    stuck = [{"size": "S", "mid": 88, "s_oz": {44}, "anchor": 44, **{**free, "fixed": 50}},
             {"size": "M", "mid": 92, "s_oz": {46}, "anchor": 46, **{**free, "fixed": 50}}]
    with pytest.raises(rb.NoLadder):
        rb.solve_family(stuck, ps)


def test_build_dump_and_differences_round_trip():
    charts = [("M&S", "women", "Dress", MS_CHART, "w_dress"), ("H&M", "women", "Top", HM_CHART, "upperbody"),
              ("M&S", "women", "Socks", MS_CHART, "w_socks")]
    doc, notes, checks = rb.build(charts, APPROVED)
    assert sorted(doc["charts"]) == ["hm_women_top", "ms_women_dress"] and doc["rules_date"] == DATE
    assert notes == [] and checks == []
    assert json.loads(rb.dump(doc)) == doc and rb.dump(doc).count("\n") > 15       # one line a brand size
    assert rb.differences(doc, doc) == [] and rb.differences(None, doc)[0] == "hm_women_top: new chart (6 sizes)"
    other = json.loads(rb.dump(doc))
    other["charts"]["hm_women_top"]["sizes"]["S"]["ru"] = 46
    other["charts"]["hm_women_top"]["uncovered"] = []
    del other["charts"]["ms_women_dress"]
    assert rb.differences(other, doc) == ["hm_women_top S: 46 [44, 46] -> 44 [44, 46]",
                                          "hm_women_top: uncovered [] -> ['3XS', 'EUR 30']",
                                          "ms_women_dress: new chart (7 sizes)"]
    assert rb.differences(doc, other)[-1] == "ms_women_dress: chart gone"


def test_a_built_table_passes_the_check(tmp_path):
    doc, _notes, _checks = rb.build([("M&S", "women", "Dress", MS_CHART, "w"), ("H&M", "women", "Top", HM_CHART,
                                                                               "u")], APPROVED)
    path = tmp_path / "rules.json"
    path.write_text(rb.dump(doc), encoding="utf-8")
    approved = tmp_path / "approved.json"
    approved.write_text(json.dumps(APPROVED), encoding="utf-8")
    lines, problems = rr.check(path, approved, tmp_path / "none.json", tmp_path / "none.jsonl", live=False)
    assert problems == [] and "2 size chart(s), 13 row(s)" in lines[0]       # 7 M&S + 6 H&M rows


# --- the old one-off -------------------------------------------------------------------------------------

def _load_app(name="planner_ui_ru_sizes"):
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader(name, str(rr.HERE / "planner_ui.pyw"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


def test_the_app_and_the_job_header_show_the_rule_once_it_is_live(monkeypatch):
    """Owner 2026-12-17: a rule change shows on the Daily tasks card and everywhere. The size rule reaches new
    listings with the switch, so the New products card shows it from that moment, not before."""
    ui = _load_app()
    status = {"today": "2026-12-20", "tasks": [{"name": "\\OzonSales_DailyNewProducts",
                                                 "next_run": "21.12.2026 00:10:00"}],
              "new_products": {"next_day": "2026-12-21", "next_plan": {"total": 10}, "reserve": 10,
                               "quota": {"limit": 2000, "usage": 0}, "last": {}}}
    assert rr.NEW_PRODUCTS_LIVE is False and ui.ru_size_rule_note() == ""
    before = ui.build_task_sections(status)[0]
    assert before["title"] == "New products upload" and "Russian sizes" not in (before["note"] or "")
    monkeypatch.setattr(rr, "NEW_PRODUCTS_LIVE", True)
    note = ui.build_task_sections(status)[0]["note"]
    assert note.endswith(ui.RU_SIZE_RULE_NOTE.format(date=rr.RULES_DATE)) and rr.RULES_DATE in note
    assert "Ozon's own size chart" in note and note.count("Russian sizes") == 1
    # the Size Charts tab says what the charts show, and the job's launcher names the switch
    assert "size rules you approved" in ui.SIZE_CHART_NOTE
    bat = (rr.HERE / "run_new_products.bat").read_text(encoding="utf-8")
    assert "ru_size_rules.NEW_PRODUCTS_LIVE" in bat and "run_new_products.py --product-list" in bat


def test_the_old_size_fix_refuses_to_run(monkeypatch, capsys):
    """fix_size_attribute.py writes the old table (UK + 34) to live listings: retired by the rules."""
    import fix_size_attribute as old
    monkeypatch.setattr(old, "call", lambda *a, **k: pytest.fail("no Ozon call"))
    assert old.main([]) == 2
    assert "ru_size_rules.py" in capsys.readouterr().out
