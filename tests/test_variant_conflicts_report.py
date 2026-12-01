"""Offline tests for variant_conflicts_report.py (task #197): pure helpers only, no Ozon."""
import re
from pathlib import Path

import variant_conflicts_report as vc

PAJAMA, DRESS, CAT = 93176, 93244, 200000933
ASPECTS = {PAJAMA: [10096, 4295, 10097, 9533], DRESS: [10096, 4295, 10097, 9533]}


def rec(oid, merge, colour, size, type_id=PAJAMA, colour_name=None):
    attrs = []
    if merge:
        attrs.append({"id": 8292, "values": [{"dictionary_value_id": 0, "value": merge}]})
    if colour:
        attrs.append({"id": 10096, "values": [{"dictionary_value_id": colour, "value": f"c{colour}"}]})
    if size:
        attrs.append({"id": 4295, "values": [{"dictionary_value_id": size, "value": f"s{size}"}]})
    if colour_name:
        attrs.append({"id": 10097, "values": [{"dictionary_value_id": 0, "value": colour_name}]})
    return {"offer_id": oid, "type_id": type_id, "description_category_id": CAT, "attributes": attrs,
            "model_info": {"model_id": 1, "count": 2}}


def info(oid, created, errors=(), status="Продаётся"):
    return {"offer_id": oid, "created_at": created, "statuses": {"status_name": status}, "errors": list(errors)}


def conflict_error(partner):
    return {"code": "double_without_merger_offer", "level": "ERROR_LEVEL_WARNING",
            "texts": {"description": "Не удалось объединить ... вариативные характеристики заполнены также: " + partner,
                      "params": [{"name": "Articles", "value": partner}]}}


def test_collision_two_articles_same_colour_same_size():
    recs = [rec("HM-1346497006-L", "HM-1346497", 5, 48), rec("HM-1346497012-L", "HM-1346497", 5, 48),
            rec("HM-1346497006-M", "HM-1346497", 5, 46)]
    coll, skipped = vc.find_collisions(recs, ASPECTS)
    assert skipped == []
    assert len(coll) == 1
    assert coll[0]["offer_ids"] == ["HM-1346497006-L", "HM-1346497012-L"]
    assert vc.classify_cause(coll[0]["offer_ids"]) == vc.CAUSE_HM_ARTICLES


def test_no_collision_for_different_colours_or_colour_names():
    recs = [rec("HM-1346497006-L", "HM-1346497", 5, 48), rec("HM-1346497008-L", "HM-1346497", 6, 48)]
    assert vc.find_collisions(recs, ASPECTS)[0] == []
    # same Ozon colour, but a different 10097 colour name (an aspect) -> no clash
    recs = [rec("HM-1346497006-L", "HM-1346497", 5, 48, colour_name="Тёмно-красный"),
            rec("HM-1346497012-L", "HM-1346497", 5, 48, colour_name="Красный в узор")]
    assert vc.find_collisions(recs, ASPECTS)[0] == []


def test_different_merge_value_or_type_never_clashes():
    recs = [rec("HM-1346497006-L", "HM-1346497", 5, 48), rec("HM-1346498006-L", "HM-1346498", 5, 48),
            rec("HM-1346497012-L", "HM-1346497", 5, 48, type_id=DRESS)]
    assert vc.find_collisions(recs, ASPECTS)[0] == []


def test_missing_attributes_are_skipped_not_guessed():
    recs = [rec("HM-1000000001-L", None, 5, 48), rec("HM-1000000002-L", "HM-1000000", None, 48),
            rec("HM-1000000003-L", "HM-1000000", 5, None), rec("HM-1000000004-L", "HM-1000000", 5, 48)]
    coll, skipped = vc.find_collisions(recs, ASPECTS)
    assert coll == []
    assert sorted(skipped) == ["HM-1000000001-L", "HM-1000000002-L", "HM-1000000003-L"]
    # unknown type (aspects not read) -> skipped too
    coll, skipped = vc.find_collisions([rec("HM-1000000004-L", "HM-1000000", 5, 48, type_id=1)], ASPECTS)
    assert skipped == ["HM-1000000004-L"]


def test_ozon_split_marker_maps_back_to_group():
    split = rec("HM-1346497012-L", "HM-1346497_HM-1346497012-L", 5, 48)
    assert vc.merge_group(split) == ("HM-1346497", True)
    assert vc.merge_group(rec("HM-1346497006-L", "HM-1346497", 5, 48)) == ("HM-1346497", False)
    assert vc.merge_group(rec("X-1-L", "_X-1-L", 5, 48)) == ("_X-1-L", False)   # nothing before the marker
    coll, _ = vc.find_collisions([rec("HM-1346497006-L", "HM-1346497", 5, 48), split], ASPECTS)
    assert coll[0]["merge"] == "HM-1346497" and len(coll[0]["offer_ids"]) == 2


def test_generic_merge_value_is_its_own_cause():
    assert vc.classify_cause(["HM-1245786023-L", "MARK-10000000400200-L"], "SET1") == vc.CAUSE_GENERIC
    assert vc.classify_cause(["HM-1255901001-L", "HM-1305075001-L"], "SET1") == vc.CAUSE_GENERIC
    assert vc.classify_cause(["HM-1346497006-L", "HM-1346497012-L"], "HM-1346497") == vc.CAUSE_HM_ARTICLES
    ms = ["MS-T60002028-BLACK-M", "MS-T60002028-NEARLYBLACK-M"]
    assert vc.classify_cause(ms, "mands-T60002028") == vc.CAUSE_MS_COLOURS


def test_brand_split_and_causes():
    # socks: two shoe-size ranges of one colour -> RU "universal" on both
    assert vc.classify_cause(["HM-0631536115-3638", "HM-0631536115-3941"], "HM-0631536") == vc.CAUSE_SIZES
    socks = ["MS-T10000001-BLACK-395-425", "MS-T10000001-BLACK-43-47"]
    assert vc.classify_cause(socks, "mands-T10000001") == vc.CAUSE_SIZES
    assert vc.classify_cause(["MS-T61004054B-BLACK-56", "MS-T61004054B-NAVY-56"]) == vc.CAUSE_MS_COLOURS
    assert vc.classify_cause(["SML-MS-T61004054B-BLACK-56", "MS-T61004054B-NAVY-56"]) == vc.CAUSE_MS_COLOURS
    assert vc.classify_cause(["XYZ-1", "HM-1346497006-L"]) == vc.CAUSE_OTHER
    assert vc.colour_key("HM1-1129809016-L") == "1129809016"
    assert vc.colour_key("MS-T10000001-NAVY-43-47") == "T10000001-NAVY"
    assert vc.colour_key("XYZ-1") is None


def test_conflict_errors_parse_partners():
    errs = vc.conflict_errors({"errors": [conflict_error("HM-1346497006-L"), {"code": "OTHER", "texts": {}}]})
    assert errs == [("ERROR_LEVEL_WARNING", ["HM-1346497006-L"], errs[0][2], "double_without_merger_offer")]
    # the partner-less code is matched too
    other = {"code": "double_without_merger", "level": "ERROR_LEVEL_WARNING", "texts": {"description": "x"}}
    assert vc.conflict_errors({"errors": [other]})[0][1] == []
    assert vc.conflict_errors({"errors": []}) == []


def test_build_report_case_counts_and_options():
    recs = [rec("HM-1346497006-L", "HM-1346497", 5, 48), rec("HM-1346497012-L", "HM-1346497_HM-1346497012-L", 5, 48),
            rec("HM-1346497008-L", "HM-1346497", 6, 48),
            rec("MS-T10000001-BLACK-56", "mands-T10000001", 1, 56), rec("MS-T10000001-ONYX-56", "mands-T10000001", 1, 56)]
    infos = {"HM-1346497006-L": info("HM-1346497006-L", "2026-11-28"),
             "HM-1346497012-L": info("HM-1346497012-L", "2026-11-30", [conflict_error("HM-1346497006-L")]),
             "HM-1346497008-L": info("HM-1346497008-L", "2026-11-29"),
             "MS-T10000001-BLACK-56": info("MS-T10000001-BLACK-56", "2026-10-01"),
             "MS-T10000001-ONYX-56": info("MS-T10000001-ONYX-56", "2026-10-02", status="Не продаётся")}
    cands = [{"article": "2000000001", "ozon_color": "black", "color_name": "Siyah"},
             {"article": "2000000002", "ozon_color": "black", "color_name": "Siyah/Desenli"},
             {"article": "2000000003", "ozon_color": "red", "color_name": "Kırmızı",
              "sizes": [{"name": "36-38", "ru": "universal"}, {"name": "39-41", "ru": "universal"}]}]
    rep = vc.build_report(records=recs, infos=infos, aspects_by_type=ASPECTS,
                          aspect_names={10096: "Цвет товара", 4295: "Российский размер"},
                          case_offer="HM-1346497006-L", hm_colours={"1346497006": "Koyu kırmızı"},
                          fix_state={"HM-1346497012-L": {"nudged_at": "x"}}, hm_candidates=cands,
                          built_at="2026-12-01T00:00:00+00:00")
    case = {r["offer_id"]: r for r in rep["case"]["rows"]}
    assert rep["case"]["merge"] == "HM-1346497" and len(case) == 3
    assert case["HM-1346497012-L"]["not_merged"] and case["HM-1346497012-L"]["collides_with"] == ["HM-1346497006-L"]
    assert not case["HM-1346497006-L"]["not_merged"]
    assert case["HM-1346497012-L"]["split_by_ozon"] and not case["HM-1346497006-L"]["split_by_ozon"]
    assert rep["split_by_ozon"]["offer_ids"] == ["HM-1346497012-L"]
    assert rep["flagged"]["offers"]["HM-1346497012-L"]["split_by_ozon"] is True
    assert case["HM-1346497008-L"]["collides_with"] == []
    assert case["HM-1346497006-L"]["hm_colour_name"] == "Koyu kırmızı"
    assert case["HM-1346497012-L"]["fix_state"] == {"nudged_at": "x"}
    assert rep["flagged"]["count"] == 1 and rep["flagged"]["for_sale"] == 1
    assert rep["flagged"]["by_brand_cause"] == {"H&M": {vc.CAUSE_HM_ARTICLES: 1}}
    assert rep["latent"]["offer_ids"] == ["MS-T10000001-ONYX-56"]
    assert rep["latent"]["by_brand_cause"] == {"M&S": {vc.CAUSE_MS_COLOURS: 1}}
    o = rep["options"]
    assert o["A"]["merge_groups_with_several_colours"] == {"H&M": 1, "M&S": 1}
    assert o["A"]["offers_whose_page_would_split"] == {"H&M": 3, "M&S": 2}
    assert o["A"]["colour_clash_offers_fixed"] == {"H&M": 2, "M&S": 2}
    assert o["B"]["color_name_is_aspect"] is True and o["B"]["maker_size_is_aspect"] is True
    assert o["B"]["offers_to_update_colour_name"] == {"H&M": 2, "M&S": 2}
    assert o["B"]["offers_to_update_maker_size"] == {}
    assert o["C"]["offers_removed"] == {"H&M": 1, "M&S": 1} and o["C"]["of_which_for_sale_now"] == 1
    assert o["D"]["hm_candidate_colour_groups_that_would_clash"] == 1
    assert o["D"]["hm_candidate_articles_in_colour_clashes"] == 2
    assert o["D"]["hm_candidate_articles_with_size_clashes"] == 1
    text = vc.render_text(rep)
    for needle in ("10096", "4295", "HM-1346497012-L", "NOT MERGED", "split by Ozon", "A)", "B)", "C)", "D)"):
        assert needle in text


def test_no_write_endpoints_in_source():
    src = Path(vc.__file__).read_text(encoding="utf-8")
    for bad in ("/v3/product/import", "archive", "unarchive", "/v1/product/update", "stocks", "import/prices"):
        assert bad not in src, bad
    assert not re.search(r"requests\.|urllib|http\.client", src)
