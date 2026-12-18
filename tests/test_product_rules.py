"""product_rules: owner's new-product rules (daily number, price limits, priorities) -> plan."""
import json

import product_rules as pr


def cand(brand, label, n, cost, key=None):
    return {"brand": brand, "label": label, "offers": n, "cost_try": cost, "key": key or f"{brand}{label}{n}{cost}",
            "name": "x", "url": "u"}


def rules(**kw):
    r = dict(pr.default_rules(), daily_offers=0, min_sale_usd=0, max_sale_usd=0)
    r.update(kw)
    return r


def test_owner_defaults_when_nothing_saved(tmp_path):
    r = pr.load_rules(str(tmp_path / "missing.json"))
    assert (r["daily_offers"], r["min_sale_usd"], r["max_sale_usd"]) == (500, 15, 664.0)   # 8000 TL x 0.083


def test_only_three_levels():
    # owner 2026-12-14: "in the category priority list only urgent, medium and never"
    assert pr.LEVELS == ("urgent", "medium", "never") and pr.DEFAULT_LEVEL == "medium"
    assert pr.WEIGHTS["urgent"] > pr.WEIGHTS["medium"] > pr.WEIGHTS["never"] == 0


def test_allocate_medium_shares_equally_never_gets_nothing():
    a = pr.allocate(30, {"A": 100, "B": 100, "C": 100}, {"A": "medium", "B": "medium", "C": "never"})
    assert a == {"A": 15, "B": 15, "C": 0}
    a = pr.allocate(30, {"A": 5, "B": 100}, {"A": "urgent", "B": "medium"})
    assert a == {"A": 5, "B": 25}                                 # urgent: all of A first, rest to B
    a = pr.allocate(30, {"A": 4, "B": 100, "C": 100}, {})          # all medium: A capped, its leftover shared
    assert a == {"A": 4, "B": 13, "C": 13}
    assert pr.allocate(10, {"A": 3}, {})["A"] == 3                # default medium, capped
    assert sum(pr.allocate(0, {"A": 9}, {}).values()) == 0
    assert pr.allocate(10, {"A": 9}, {"A": "never"}) == {"A": 0}


def test_old_levels_read_as_medium(tmp_path):
    path = tmp_path / "r.json"
    path.write_text(json.dumps({"version": 1, "daily_offers": 10, "min_sale_usd": 0, "max_cost_try": 0,
                                "priorities": {"M&S/Top": "top", "M&S/Dress": "low", "M&S/Socks": "high",
                                               "M&S/Skirt": "never", "M&S/Pajama": "urgent", "M&S/Bra": "x"}}),
                    encoding="utf-8")
    r = pr.load_rules(str(path))
    assert r["priorities"] == {"M&S/Top": "medium", "M&S/Dress": "medium", "M&S/Socks": "medium",
                               "M&S/Skirt": "never", "M&S/Pajama": "urgent"}
    assert pr.priority_of(r, "M&S", "Top") == "medium" and pr.priority_of(r, "M&S", "Pajama") == "urgent"
    assert pr.priority_of({"priorities": {"M&S/Top": "top"}}, "M&S", "Top") == "medium"
    assert pr.allocate(10, {"A": 50, "B": 50}, {"A": "top", "B": "low"}) == {"A": 5, "B": 5}
    assert pr.save_rules(dict(r, priorities={"M&S/Top": "top"}), str(path))[1]   # can't be saved any more


def test_price_block():
    r = rules(min_sale_usd=40, max_sale_usd=124.5)   # task #429: max is a sale price in USD
    assert pr.price_block(1000, r) is None            # $83
    assert pr.price_block(1500, r) is None            # $124.50 = the max, still in
    assert pr.price_block(2000, r) == "sale price above max"   # $166
    assert pr.price_block(400, r) == "sale price below min"   # $33.2
    assert pr.price_block(None, r) == "no price"
    assert pr.price_block(99999, rules()) is None     # 0 = no limits


def test_build_plan_whole_products_priorities_and_gap_fill():
    cands = [cand("M&S", "Underwear", 4, 1000, "u1"), cand("M&S", "Underwear", 4, 1000, "u2"),
             cand("M&S", "Underwear", 4, 1000, "u3"),
             cand("H&M", "Dress", 3, 500, "d1"), cand("H&M", "Dress", 3, 500, "d2"),
             cand("H&M", "Socks", 2, 100, "s1")]
    r = rules(daily_offers=10, priorities={"M&S/Underwear": "urgent", "H&M/Socks": "never"})
    p = pr.build_plan(r, cands)
    keys = [x["key"] for x in p["products"]]
    assert "s1" not in keys                             # never
    assert p["total"] <= 10
    assert keys[0] == "u1"                              # urgent first
    assert p["categories"][0]["label"] == "Underwear"   # ordered by priority
    assert p["categories"][-1]["label"] == "Socks"      # never last, still listed (the owner can raise it)
    # urgent underwear wants all 12 > 10: share 10 -> two whole 4-size products; dress gets 0, then the gap
    # of 2 is filled by no whole product (dress has 3 sizes); never over
    assert p["total"] == 8


def test_gap_from_whole_products_is_filled_by_other_categories():
    cands = [cand("M&S", "Underwear", 3, 1000, "u1"), cand("M&S", "Underwear", 3, 1000, "u2"),
             cand("H&M", "Dress", 2, 500, "d1"), cand("H&M", "Dress", 2, 500, "d2"), cand("H&M", "Dress", 2, 500, "d3")]
    p = pr.build_plan(rules(daily_offers=9, priorities={}), cands)
    # all medium: 9 -> dress 5 (two 2-size products = 4), underwear 4 (one 3-size product); gap 2 filled by d3
    assert p["total"] == 9 and [x["key"] for x in p["products"]] == ["d1", "d2", "d3", "u1"]


def test_price_limits_filter_plan_and_report_blocked():
    cands = [cand("M&S", "Dress", 2, 3000, "exp"), cand("M&S", "Dress", 2, 1000, "ok")]
    p = pr.build_plan(rules(daily_offers=10, max_sale_usd=166), cands)
    assert [x["key"] for x in p["products"]] == ["ok"] and p["blocked"] == {"sale price above max": 1}


def test_save_load_roundtrip_and_validation(tmp_path):
    path = str(tmp_path / "r.json")
    assert pr.load_rules(path) == pr.default_rules() and not pr.rules_exist(path)
    saved, errs = pr.save_rules(rules(daily_offers=50, min_sale_usd=30, max_sale_usd=207.5,
                                      priorities={"M&S/Underwear": "urgent", "H&M/Dress": "medium"}), path)
    assert errs == [] and saved["priorities"] == {"M&S/Underwear": "urgent"}   # medium = default, not stored
    r = pr.load_rules(path)
    assert r["daily_offers"] == 50 and pr.priority_of(r, "H&M", "Dress") == "medium"
    assert pr.save_rules(rules(daily_offers=-1), path)[1]
    assert pr.save_rules(rules(priorities={"x/y": "super"}), path)[1]
    assert pr.save_rules(rules(min_sale_usd=100, max_sale_usd=83), path)[1]   # max below min
    assert pr.save_rules(rules(max_sale_usd=-1), path)[1]


def test_old_max_cost_file_is_migrated_to_usd(tmp_path):
    # task #429: a file saved before the USD max (only max_cost_try 8000 TL) -> max_sale_usd 664.0
    path = tmp_path / "old.json"
    path.write_text(json.dumps({"version": 1, "daily_offers": 100, "min_sale_usd": 15, "max_cost_try": 8000,
                                "priorities": {}}), encoding="utf-8")
    r = pr.load_rules(str(path))
    assert r["max_sale_usd"] == 664.0 and pr.DEFAULT_MAX_SALE_USD == 664.0
    assert pr.price_block(8000, r) is None and pr.price_block(8100, r) == "sale price above max"
    # max_sale_usd wins when both are saved
    path.write_text(json.dumps({"daily_offers": 100, "min_sale_usd": 15, "max_cost_try": 8000,
                                "max_sale_usd": 300}), encoding="utf-8")
    assert pr.load_rules(str(path))["max_sale_usd"] == 300
    # an old max_cost_try 0 (no limit) stays no limit
    path.write_text(json.dumps({"daily_offers": 100, "min_sale_usd": 0, "max_cost_try": 0}), encoding="utf-8")
    assert pr.load_rules(str(path))["max_sale_usd"] == 0


def test_save_writes_usd_max_and_the_old_cost_key(tmp_path):
    path = str(tmp_path / "r.json")
    saved, errs = pr.save_rules(rules(min_sale_usd=15, max_sale_usd=664.0), path)
    assert errs == [] and saved["max_sale_usd"] == 664.0 and saved["max_cost_try"] == 8000
    data = json.loads(open(path, encoding="utf-8").read())
    assert data["max_sale_usd"] == 664.0 and data["max_cost_try"] == 8000
    assert pr.load_rules(path)["max_sale_usd"] == 664.0


def test_validate_usd_max():
    assert pr.validate(rules(max_sale_usd=-0.01))
    assert pr.validate(rules(max_sale_usd="x"))
    assert pr.validate(rules(min_sale_usd=50, max_sale_usd=40))
    assert not pr.validate(rules(min_sale_usd=50, max_sale_usd=50))
    assert not pr.validate(rules(min_sale_usd=50, max_sale_usd=0))      # 0 = no max


def test_plan_day_from_rules_shape():
    day, plan = pr.plan_day_from_rules(rules(daily_offers=4), [cand("H&M", "Dress", 2, 500, "a"),
                                                              cand("H&M", "Dress", 2, 500, "b")])
    assert day == {"total": 4, "allocations": {"H&M": {"Dress": 4}}, "fill_remainder": False}


def test_live_ms_tokens_and_csv_candidates(tmp_path):
    p = tmp_path / "products.csv"
    p.write_text("url,parent_sku,ms_article_code,name,price,stock_count\n"
                 "a,111,T1,Külot,500,2\na,111,T1,Külot,500,0\na,111,T1,Külot,500,3\n"
                 "b,222,T2,Külot,500,1\nc,333,T3,Külot,500,0\n", encoding="utf-8-sig")
    tokens = pr.live_ms_tokens(["MS-T2-RED-S", "MS-999-34", "HM-1"])
    assert tokens == {"T2", "999"}
    out = pr.ms_candidates_from_csv(str(p), tokens, lambda n: "Underwear")
    assert [(c["key"], c["offers"]) for c in out] == [("a", 2)]   # b live, c sold out


def test_urgent_takes_every_product_of_its_category_first():
    a = pr.allocate(100, {"U": 40, "T": 500, "M": 500}, {"U": "urgent"})
    assert a["U"] == 40 and a["T"] == a["M"] == 30                    # rest shared by the medium ones
    a = pr.allocate(30, {"U": 40, "V": 20, "M": 500}, {"U": "urgent", "V": "urgent"})
    assert a == {"U": 20, "V": 10, "M": 0}                            # urgents share the day by size
    cands = [cand("M&S", "Underwear", 2, 500, f"u{i}") for i in range(5)] + [cand("H&M", "Dress", 2, 500, "d")]
    p = pr.build_plan(rules(daily_offers=100, priorities={"M&S/Underwear": "urgent"}), cands)
    assert sum(1 for x in p["products"] if x["label"] == "Underwear") == 5
