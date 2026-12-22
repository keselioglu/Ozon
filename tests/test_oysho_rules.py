"""oysho_rules.py (task #459): the Oysho rules file the app edits, the New Product Adding rows and the plan.
Offline: a synthetic oysho_catalog.json, the RU size dictionary stubbed."""
import json

import pytest

import hm_catalog as hc
import oysho_catalog as oc
import oysho_daily as od
import oysho_rules as orr


@pytest.fixture(autouse=True)
def size_dict(monkeypatch):
    sizes = {str(n): 1000 + n for n in range(32, 66, 2)}
    sizes["universal"] = 35646
    monkeypatch.setattr(hc, "_load_size_dict", lambda: sizes)


def entry(pid, ref, family, name, colours, price=49900):
    """A productsArray entry as oysho_site reads it. colours = [(colour id, colour name, [(size, in stock)])]."""
    return {"id": pid, "name": name, "familyName": family, "productUrl": f"p{pid}.html",
            "detail": {"displayReference": ref, "familyInfo": {"familyName": family},
                       "colors": [{"id": cid, "name": cname,
                                   "sizes": [{"name": z, "visibilityValue": "SHOW" if ok else "HIDE",
                                              "price": str(price), "sku": 1} for z, ok in sizes]}
                                  for cid, cname, sizes in colours],
                       "xmedia": [{"colorCode": cid, "xmediaItems": [{"medias": [
                           {"url": f"https://static.oysho.net/{pid}-{cid}.jpg"}]}]} for cid, _n, _s in colours]}}


S3 = [("XS", True), ("S", True), ("M", False)]


def catalogue():
    prods = [
        entry(1, "1000/001", "Külot Paketİ", "2'li külot", [("800", "SİYAH", S3), ("250", "BEYAZ", [("S", True)])]),
        entry(2, "1000/002", "Külot Paketİ", "3'lü külot", [("800", "SİYAH", [("M", True)])]),
        entry(3, "1000/003", "İçeri", "Dikişsiz külot", [("800", "SİYAH", [("L", True), ("XL", True)])]),
        entry(4, "1000/004", "Tayt", "Dikişsiz tayt", [("800", "SİYAH", S3), ("401", "KIRMIZI", S3)]),
        entry(5, "1000/005", "Sutyen", "Spor sütyen", [("800", "SİYAH", [("S", True)])]),
        entry(6, "1000/006", "Çanta", "Anne çantası", [("800", "SİYAH", [("ONE", True)])]),
        entry(7, "1000/007", "Parmak Arasi Terlİk", "Plaj sandalet", [("800", "SİYAH", [("36/37", True)])]),
    ]
    return {"read_at": "2026-12-22T00:40:00", "complete": True, "products": {str(p["id"]): p for p in prods}}


NO_PRICE_LIMIT = {"min_sale_usd": 0, "max_sale_usd": 0}


def test_load_save_round_trip_keeps_doc_and_unknown_keys(tmp_path):
    p = tmp_path / "oysho_rules.json"
    p.write_text(json.dumps({"_doc": "keep me", "note": "unknown key", "daily_offers": 500,
                             "priorities": {"Oysho/Bra": "never", "Oysho/Extra": "urgent"}}), encoding="utf-8")
    rules = orr.load(p)
    assert rules["daily_offers"] == 500 and rules["priorities"]["Oysho/Extra"] == "urgent"
    assert rules["priorities"]["Oysho/Underwear"] == "urgent"          # default kept
    rules["priorities"]["Oysho/Leggings"] = "medium"
    rules["daily_offers"] = 300
    saved, errs = orr.save(rules, p)
    assert errs == []
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["_doc"] == "keep me" and data["note"] == "unknown key" and list(data)[0] == "_doc"
    assert data["daily_offers"] == 300 and data["priorities"]["Oysho/Leggings"] == "medium"
    assert data["priorities"]["Oysho/Extra"] == "urgent"
    assert orr.load(p) == od.load_rules(p) == {"daily_offers": 300, "priorities": data["priorities"]}
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("bad, err", [({"daily_offers": 2001, "priorities": {}}, "0 to 2,000"),
                                      ({"daily_offers": -1, "priorities": {}}, "0 to 2,000"),
                                      ({"daily_offers": "5", "priorities": {}}, "whole number"),
                                      ({"daily_offers": True, "priorities": {}}, "whole number"),
                                      ({"daily_offers": 5, "priorities": {"Oysho/Bra": "low"}}, "unknown priority"),
                                      ({"daily_offers": 5, "priorities": {"M&S/Bra": "never"}}, "not an Oysho key")])
def test_save_validates(tmp_path, bad, err):
    p = tmp_path / "oysho_rules.json"
    saved, errs = orr.save(bad, p)
    assert saved is None and any(err in e for e in errs) and not p.exists()


def test_load_of_missing_or_broken_file_gives_the_defaults(tmp_path):
    want = {"daily_offers": 500, "priorities": dict(oc.DEFAULT_PRIORITIES)}
    assert orr.load(tmp_path / "missing.json") == want
    (tmp_path / "bad.json").write_text("{nope", encoding="utf-8")
    assert orr.load(tmp_path / "bad.json") == want
    assert orr.level_of("Leggings", want) == "medium" and orr.level_of("Bra", want) == "never"


def test_category_rows_one_row_per_label_with_counts():
    rules = orr.load("missing.json")
    rows = orr.category_rows(catalogue(), rules, on_ozon_ids=["OYSH-1000002800-M"], price_rules=NO_PRICE_LIMIT)
    by = {r["key"]: r for r in rows}
    assert len(by) == len(rows)
    us = by["Oysho/Underwear Set"]
    assert (us["products"], us["offers"], us["offers_in_stock"], us["on_ozon"]) == (3, 5, 4, 1)
    assert us["candidate_offers"] == [2, 1] and us["level"] == "urgent" and us["department"] == "Women"
    leg = by["Oysho/Leggings"]
    assert (leg["products"], leg["offers_in_stock"], leg["level"], leg["candidate_offers"]) == (2, 4, "medium", [2, 2])
    assert by["Oysho/Bra"]["level"] == "never" and by["Oysho/Bra"]["products"] == 1
    assert by["Oysho/Flip-flops"]["department"] == "Shoes" and by["Oysho/Flip-flops"]["offers_in_stock"] == 2
    assert by["Oysho/Pajama"]["products"] == 0                       # a set priority always has its row
    bag = by["Oysho/not added: bag"]
    assert bag["locked"] and not bag["supported"] and bag["products"] == 1 and bag["department"] == "Accessories"
    assert rows[-1]["locked"] and all(not r["locked"] for r in rows[:-1])       # grey rows last


def _run_order(rules, cap):
    """What oysho_daily does: candidates' order, then build_new's cap (one offer per in-stock size)."""
    recs = od.colour_records(catalogue())
    ordered, _skips, _a = od.candidates(recs, oc.on_ozon_index(["OYSH-1000002800-M"]), rules, NO_PRICE_LIMIT)
    return orr.cap_order([(f"Oysho/{e[1]}", len(e[5])) for e in ordered], cap)


@pytest.mark.parametrize("cap", [0, 1, 2, 3, 4, 5, 6, 7, 500])
@pytest.mark.parametrize("prios", [{}, {"Oysho/Leggings": "urgent"}, {"Oysho/Underwear Set": "never"},
                                   {"Oysho/Flip-flops": "medium", "Oysho/Bra": "medium"}])
def test_plan_matches_the_runs_order_and_cap(cap, prios):
    rules = orr.load("missing.json")
    rules["priorities"].update(prios)
    rules["daily_offers"] = cap
    rows = orr.category_rows(catalogue(), orr.load("missing.json"), ["OYSH-1000002800-M"], NO_PRICE_LIMIT)
    p = orr.plan(rows, rules)
    want = {}
    for key, n in _run_order(rules, cap):
        want.setdefault(key, [0, 0])
        want[key][0] += n
        want[key][1] += 1
    got = {k: [v["offers"], v["products"]] for k, v in p["by_key"].items() if v["products"]}
    assert got == want
    assert p["total"] == sum(v[0] for v in want.values()) and p["daily_offers"] == cap
    assert orr.summary_text(p) == f"Oysho: planned {p['total']:,} offers for the 00:30 run (max {cap:,})"


def test_never_gets_nothing_and_cap_counts_offers():
    rules = {"daily_offers": 3, "priorities": dict(oc.DEFAULT_PRIORITIES)}
    rows = orr.category_rows(catalogue(), rules, [], NO_PRICE_LIMIT)
    p = orr.plan(rows, rules)
    assert p["by_key"]["Oysho/Bra"]["offers"] == 0
    assert p["total"] <= 3 and p["by_key"]["Oysho/Flip-flops"]["offers"] == 2   # urgent first


def test_helpers_never_raise():
    assert orr.category_rows(None, None) and orr.plan(None, None)["total"] == 0
    assert orr.plan([{"key": "Oysho/X", "label": "X", "supported": True, "candidate_offers": ["bad"]}],
                    {"daily_offers": 5})["total"] == 0


def test_check(tmp_path, capsys):
    (tmp_path / "oysho_rules.json").write_text(json.dumps({"daily_offers": 500, "priorities": {}}), encoding="utf-8")
    assert orr.main(["--check", "--repo", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "oysho_catalog.json missing" in out and out.strip().endswith("Oysho rules OK")
    (tmp_path / "oysho_catalog.json").write_text(json.dumps(catalogue()), encoding="utf-8")
    assert orr.main(["--check", "--repo", str(tmp_path)]) == 0
    assert "7" in capsys.readouterr().out
    (tmp_path / "oysho_rules.json").write_text(json.dumps({"daily_offers": 5000, "priorities": {"Oysho/Bra": "x"}}),
                                               encoding="utf-8")
    assert orr.main(["--check", "--repo", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "PROBLEM" in out and "unknown priority" in out and "0 to 2,000" in out
    (tmp_path / "oysho_rules.json").write_text("{broken", encoding="utf-8")
    assert orr.main(["--check", "--repo", str(tmp_path)]) == 1
    (tmp_path / "oysho_rules.json").write_text("{}", encoding="utf-8")
    (tmp_path / "oysho_catalog.json").write_text(json.dumps({"products": {}}), encoding="utf-8")
    assert orr.main(["--check", "--repo", str(tmp_path)]) == 1
    assert "no Oysho product" in capsys.readouterr().out


def test_oysho_daily_uses_oysho_rules():
    import inspect
    for fn in (od.load_rules, od.level_of, od.colour_records, od.candidates):
        assert "oysho_rules." in inspect.getsource(fn)


def test_health_check_entry():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    checks = {c["id"]: c for c in json.loads((root / "health_checks.json").read_text(encoding="utf-8"))["checks"]}
    c = checks["oysho-rules"]
    assert c["run"] == "python oysho_rules.py --check" and c["why"] and not c.get("pre_merge")
