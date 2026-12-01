"""Offline tests for fix_variant_conflicts.py (task #224): pure planner, sources, item build, quota."""
import re
from pathlib import Path

import fix_variant_conflicts as fv

DRESS, SOCKS, CAT = 93244, 93157, 200000933
ASPECTS = {DRESS: [10096, 4295, 10097, 9533], SOCKS: [10096, 4295, 10097, 9533]}
RED, BLACK, UNIVERSAL, L, XL = 972075613, 61574, 35646, 101, 102


def rec(oid, merge, colour, size, type_id=DRESS, colour_name=None, maker_size=None, pid=None):
    attrs = [{"id": 8292, "complex_id": 0, "values": [{"dictionary_value_id": 0, "value": merge}]},
             {"id": 10096, "complex_id": 0, "values": [{"dictionary_value_id": colour, "value": f"c{colour}"}]},
             {"id": 4295, "complex_id": 0, "values": [{"dictionary_value_id": size, "value": f"s{size}"}]},
             {"id": 4191, "complex_id": 0, "values": [{"value": "Описание"}]}]
    if colour_name:
        attrs.append({"id": 10097, "complex_id": 0, "values": [{"value": colour_name}]})
    if maker_size:
        attrs.append({"id": 9533, "complex_id": 0, "values": [{"value": maker_size}]})
    return {"id": pid or abs(hash(oid)) % 10 ** 8, "offer_id": oid, "name": "Платье", "type_id": type_id,
            "description_category_id": CAT, "attributes": attrs, "images": ["https://x/1.jpg"],
            "primary_image": "https://x/0.jpg", "weight": 400, "weight_unit": "g", "depth": 350, "width": 250,
            "height": 50, "dimension_unit": "mm"}


def hm_group():
    """HM-1346497: 006 dark red, 012 dark red/dotted (same Ozon colour), 012-L split by Ozon."""
    return [rec("HM-1346497006-L", "HM-1346497", RED, L), rec("HM-1346497006-XL", "HM-1346497", RED, XL),
            rec("HM-1346497008-L", "HM-1346497", BLACK, L),
            rec("HM-1346497012-L", "HM-1346497_HM-1346497012-L", RED, L),
            rec("HM-1346497012-XL", "HM-1346497", RED, XL)]


INVENTORY = {"candidates": [
    {"article": "1346497006", "color_name": "Koyu kırmızı", "sizes": [{"name": "L"}, {"name": "XL"}]},
    {"article": "1346497008", "color_name": "Siyah", "sizes": [{"name": "L"}]},
    {"article": "1346497012", "color_name": "Koyu kırmızı/Puantiyeli", "sizes": [{"name": "L"}, {"name": "XL"}]},
    {"article": "1234567001", "color_name": "Beyaz", "sizes": [{"name": "36/38"}, {"name": "39/41"}]},
]}


def plan_for(records, inventory=INVENTORY, sources=None):
    if sources is None:
        sources = fv.hm_sources(inventory, [r["offer_id"] for r in records])
    return fv.plan_fixes(records, ASPECTS, sources)


def test_hm_colour_clash_fills_all_offers_and_restores_split():
    plan = plan_for(hm_group())
    offers = plan["offers"]
    assert set(offers) == {r["offer_id"] for r in hm_group()}
    assert offers["HM-1346497006-L"]["set"] == {"10097": "Koyu kırmızı"}
    assert offers["HM-1346497008-L"]["set"] == {"10097": "Siyah"}
    assert offers["HM-1346497012-L"]["set"] == {"10097": "Koyu kırmızı/Puantiyeli", "8292": "HM-1346497"}
    assert offers["HM-1346497012-L"]["before"]["8292"] == "HM-1346497_HM-1346497012-L"
    assert "8292" not in offers["HM-1346497012-XL"]["set"]
    assert plan["needs_owner"] == []


def test_identical_colour_text_is_needs_owner_without_restore():
    inv = {"candidates": [{"article": "1346497006", "color_name": "Koyu kırmızı", "sizes": [{"name": "L"}]},
                          {"article": "1346497012", "color_name": "Koyu kırmızı", "sizes": [{"name": "L"}]}]}
    recs = [rec("HM-1346497006-L", "HM-1346497", RED, L),
            rec("HM-1346497012-L", "HM-1346497_HM-1346497012-L", RED, L)]
    plan = plan_for(recs, inv)
    assert plan["offers"] == {}
    assert {n["offer_id"] for n in plan["needs_owner"]} == {"HM-1346497006-L", "HM-1346497012-L"}


def test_socks_size_clash_gets_maker_size_from_inventory():
    recs = [rec("HM-1234567001-3638", "HM-1234567", RED, UNIVERSAL, type_id=SOCKS),
            rec("HM-1234567001-3941", "HM-1234567_HM-1234567001-3941", RED, UNIVERSAL, type_id=SOCKS)]
    plan = plan_for(recs)
    assert plan["offers"]["HM-1234567001-3638"]["set"] == {"9533": "36/38"}
    assert plan["offers"]["HM-1234567001-3941"]["set"] == {"9533": "39/41", "8292": "HM-1234567"}


def test_ms_row_matched_via_build_sku():
    rows = [{"ms_article_code": "T60001234", "name": "Pamuklu Elbise", "color": "DARK GREEN MIX",
             "size_label": "42 (UK 14REG)"},
            {"ms_article_code": "T60001234", "name": "Pamuklu Elbise", "color": "DARK GREEN",
             "size_label": "42 (UK 14REG)"},
            {"ms_article_code": "T99999999", "name": "Elbise", "color": "RED", "size_label": "42"}]
    import upload_to_ozon
    token = fv.ms_eu_token("Pamuklu Elbise", "42 (UK 14REG)")
    oid_mix = upload_to_ozon.build_sku("T60001234", "DARK GREEN MIX", token)
    oid_plain = upload_to_ozon.build_sku("T60001234", "DARK GREEN", token)
    src = fv.ms_sources(rows, [oid_mix, oid_plain, "MS-T60001234-BLUE-42"])
    assert src[oid_mix] == {"colour": "DARK GREEN MIX", "size": "42 (UK 14REG)", "why": None}
    assert src[oid_plain]["colour"] == "DARK GREEN"
    assert src["MS-T60001234-BLUE-42"]["colour"] is None
    recs = [rec(oid_mix, "mands-T60001234", RED, L), rec(oid_plain, "mands-T60001234", RED, L)]
    plan = fv.plan_fixes(recs, ASPECTS, src)
    assert plan["offers"][oid_mix]["set"] == {"10097": "DARK GREEN MIX"}
    assert plan["offers"][oid_plain]["set"] == {"10097": "DARK GREEN"}


def test_missing_source_is_reported_not_filled():
    inv = {"candidates": [c for c in INVENTORY["candidates"] if c["article"] != "1346497012"]}
    plan = plan_for(hm_group(), inv)
    missing = {m["offer_id"] for m in plan["missing_source"]}
    assert missing == {"HM-1346497012-L", "HM-1346497012-XL"}
    assert "10097" not in plan["offers"].get("HM-1346497012-L", {}).get("set", {})
    assert "HM-1346497012-XL" not in plan["offers"]
    # 006 gets its colour name, which already tells it apart from 012 -> 012-L's tuple is unique,
    # so only its 8292 comes back
    assert plan["offers"]["HM-1346497006-L"]["set"] == {"10097": "Koyu kırmızı"}
    assert plan["offers"]["HM-1346497012-L"]["set"] == {"8292": "HM-1346497"}


def test_existing_colour_name_never_overwritten():
    recs = hm_group()
    recs[0] = rec("HM-1346497006-L", "HM-1346497", RED, L, colour_name="Bordo")
    plan = plan_for(recs)
    assert "HM-1346497006-L" not in plan["offers"]
    assert plan["existing_differs"] == [{"offer_id": "HM-1346497006-L", "attr": 10097, "live": "Bordo",
                                         "source": "Koyu kırmızı"}]


def test_generic_set_group_skipped():
    recs = [rec("HM-1111111001-L", "SET1", RED, L), rec("HM-2222222001-L", "SET1", RED, L)]
    plan = plan_for(recs, {"candidates": [{"article": "1111111001", "color_name": "A", "sizes": []},
                                          {"article": "2222222001", "color_name": "B", "sizes": []}]})
    assert plan["offers"] == {}
    assert plan["generic"][0]["group"] == "SET1"


def test_not_fillable_when_dictionary_attribute():
    recs = hm_group()
    sources = fv.hm_sources(INVENTORY, [r["offer_id"] for r in recs])
    plan = fv.plan_fixes(recs, ASPECTS, sources, free_text_by_type={DRESS: {9533}})
    assert plan["offers"] == {}
    assert plan["not_fillable"] and all(d["attr"] == 10097 for d in plan["not_fillable"])


def fake_build_item(record, price):
    """Stand-in for fix_product_errors.build_item (rebuilds the item from the live record)."""
    return {"offer_id": record["offer_id"], "name": record["name"],
            "description_category_id": record["description_category_id"], "type_id": record["type_id"],
            "attributes": list(record["attributes"]), "price": price["price"],
            "currency_code": price["currency_code"], "vat": price["vat"], "images": record["images"],
            "primary_image": record["primary_image"], "weight": record["weight"]}


def _changed_ids(before, after):
    b = {a["id"]: a for a in before}
    a2 = {a["id"]: a for a in after}
    return {i for i in set(b) | set(a2) if b.get(i) != a2.get(i)}


def test_item_has_only_intended_attribute_changes():
    r = hm_group()[3]
    price = {"price": "12.5", "currency_code": "USD", "vat": "0"}
    changes = {"10097": "Koyu kırmızı/Puantiyeli", "8292": "HM-1346497"}
    item = fv.make_item(r, price, changes, fake_build_item)
    assert _changed_ids(r["attributes"], item["attributes"]) == {10097, 8292}
    assert [a["id"] for a in item["attributes"]][:4] == [8292, 10096, 4295, 4191]
    assert fv.vc.attr_text(item["attributes"], 8292) == "HM-1346497"
    assert fv.vc.attr_text(item["attributes"], 10097) == "Koyu kırmızı/Puantiyeli"
    assert item["price"] == "12.5" and item["images"] == r["images"]


def test_item_with_real_build_item_if_available():
    import pytest
    fpe = pytest.importorskip("fix_product_errors")
    r = hm_group()[3]
    item = fv.make_item(r, {"price": "12.5", "currency_code": "USD", "vat": "0"}, {"9533": "L"}, fpe.build_item)
    assert _changed_ids(r["attributes"], item["attributes"]) == {9533}


def test_item_problem_needs_price():
    assert fv.item_problem(hm_group()[0], None) == "live price missing"
    assert fv.item_problem(hm_group()[0], {"price": "1", "currency_code": "USD"}) is None


class FakeCall:
    def __init__(self, remaining, fail_batches=()):
        self.remaining, self.fail_batches, self.imports = remaining, set(fail_batches), []

    def __call__(self, path, payload=None):
        if path == "/v4/product/info/limit":
            return {"daily_update": {"limit": 1000, "usage": 1000 - self.remaining}}
        assert path == "/v3/product/import"
        n = len(self.imports)
        self.imports.append(len(payload["items"]))
        if n in self.fail_batches:
            raise RuntimeError("400")
        self.remaining -= len(payload["items"])
        return {"result": {"task_id": 100 + n}}


def _items(n):
    return [({"offer_id": f"O{i}", "before": {}, "set": {"10097": "x"}}, {"offer_id": f"O{i}"}) for i in range(n)]


def test_quota_cap_half_of_remaining_rechecked_per_batch():
    call = FakeCall(remaining=300)
    res = fv.submit(call, _items(250), batch=100, pause=0)
    # start budget 150: first batch 100, then live re-check: 200 left -> 100, but start budget left 50
    assert call.imports == [100, 50]
    assert len(res["submitted"]) == 150 and len(res["waiting"]) == 100


def test_failed_batch_does_not_stop_the_rest():
    call = FakeCall(remaining=10000, fail_batches={0})
    logged = []
    res = fv.submit(call, _items(250), batch=100, pause=0, log=logged.append)
    assert call.imports == [100, 100, 50]
    assert len(res["failed"]) == 100 and len(res["submitted"]) == 150
    assert logged[0]["action"] == "import_failed"
    ok = [e for e in logged if e["action"] == "import_submitted"]
    assert ok[0]["task"] == "#224" and ok[0]["task_id"] == 101 and "before" in ok[0]


def test_no_quota_nothing_submitted():
    call = FakeCall(remaining=0)
    res = fv.submit(call, _items(3), pause=0)
    assert call.imports == [] and len(res["waiting"]) == 3


def test_only_expands_to_merge_group_and_limit_groups():
    recs = hm_group() + [rec("HM-9999999001-L", "HM-9999999", RED, L)]
    picked = fv.expand_only(recs, ["HM-1346497012-L"])
    assert {r["offer_id"] for r in picked} == {r["offer_id"] for r in hm_group()}
    plan = fv.limit_groups(plan_for(hm_group()), 1)
    assert plan["limited_to_groups"] == ["HM-1346497"]


def test_report_text_shows_case_before_after():
    recs = hm_group()
    plan = plan_for(recs)
    group, rows = fv.case_rows(plan, recs, "HM-1346497006-L")
    rep = {"built_at": "t", "mode": "dry run", "offers_read": 5, "only": [], "counts": fv.summarise(plan, recs),
           "case": {"offer_id": "HM-1346497006-L", "group": group, "rows": rows}}
    text = fv.render_text(rep)
    assert "Group HM-1346497 (5 offers)" in text
    assert "HM-1346497_HM-1346497012-L -> HM-1346497" in text
    assert rep["counts"]["H&M"]["colour_name_fills"] == 5 and rep["counts"]["H&M"]["merge_restores"] == 1


def test_script_uses_no_forbidden_endpoints():
    src = Path(fv.__file__).read_text(encoding="utf-8").lower()
    for word in ("archive", "unarchive", "stocks", "import/prices"):
        assert word not in src, word
    calls = re.findall(r'call\("(/v\d/[a-z/_-]+)"', src)
    assert calls.count("/v3/product/import") == 1
    assert set(calls) <= {"/v3/product/import", "/v4/product/info/limit"}
    assert "if args.apply and items" in src
