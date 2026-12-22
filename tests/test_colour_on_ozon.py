"""Owner 2026-12-22: "on Ozon" is decided per colour (colour_on_ozon.py), in every path and for every brand.
Offline: no site, no Ozon."""
import json
import os

import colour_on_ozon as co
import health_on_ozon_colour_check as hc
import ms_listing as ml
import product_db as pdb
import site_products as sp
import upload_to_ozon as u

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _tokens(ids, live=None, known=()):
    return ml.with_colours(ml.ozon_tokens(ids), ids, live, known)


def test_every_brand_has_a_colour_rule():
    """A new brand can't join the product database without deciding what its 'on Ozon' key is."""
    assert set(pdb.BRANDS) <= set(co.BRAND_RULES)


def test_colour_token_is_the_offer_id_token():
    assert co.colour_token("Smokey Blue") == "SMOKEYBLUE"
    assert u.build_sku("T1", "Smokey Blue", "46") == "MS-T1-SMOKEYBLUE-46"
    assert co.colour_token(None) == ""


def test_new_colour_of_a_listed_product_is_not_on_ozon():
    t = _tokens(["MS-T12345678-NAVY-44", "MS-T12345678-NAVY-46"], known=["NAVY", "SMOKEY BLUE"])
    # the listed colour stays on Ozon, the never-listed one (even of the same family) is new
    assert ml.ozon_verdict({"article": "T12345678", "sku": "1", "colour": "NAVY"}, t) == (True, co.SAME_COLOUR)
    assert ml.ozon_verdict({"article": "T12345678", "sku": "2", "colour": "SMOKEY BLUE"}, t) == (False, co.NEW_COLOUR)
    assert not ml.on_ozon({"article": "T12345678", "sku": "2", "colour": "SMOKEY BLUE"}, t)
    # a product that is not on Ozon at all is untouched
    assert ml.ozon_verdict({"article": "T99999999", "sku": "3", "colour": "NAVY"}, t) == (False, co.NOT_ON_OZON)


def test_archived_colour_counts_as_on_ozon():
    t = _tokens(["MS-T12345678-NAVY-44", "MS-T12345678-WINE-44"], live=["MS-T12345678-NAVY-44"],
                known=["NAVY", "WINE"])
    assert ml.ozon_verdict({"article": "T12345678", "sku": "9", "colour": "WINE"}, t) == (True, co.SAME_COLOUR)


def test_trailing_letters_and_sock_sizes():
    t = _tokens(["MS-T61004006B-BLACKMIX-XL", "MS-T10000311-BLUEMIX-395-42"], known=["BLACK MIX", "BLUE MIX", "WHITE"])
    assert ml.ozon_verdict({"article": "T61004006", "sku": "1", "colour": "BLACK MIX"}, t)[1] == co.SAME_COLOUR
    assert ml.ozon_verdict({"article": "T10000311", "sku": "2", "colour": "BLUE MIX"}, t)[1] == co.SAME_COLOUR
    assert ml.ozon_verdict({"article": "T10000311", "sku": "3", "colour": "WHITE"}, t) == (False, co.NEW_COLOUR)


def test_unclear_colours_stay_on_ozon():
    """The duplicate rule of 2026-09-03: a Turkish legacy token that could be this colour keeps it on Ozon."""
    t = _tokens(["MS-T12345678-MAVI-44"], known=["TEAL", "BLACK"])
    assert ml.ozon_verdict({"article": "T12345678", "sku": "1", "colour": "TEAL"}, t) == (True, co.UNCLEAR)
    # clearly another family (blue/green/purple vs black) -> a new colour
    assert ml.ozon_verdict({"article": "T12345678", "sku": "2", "colour": "BLACK"}, t) == (False, co.NEW_COLOUR)
    # an English-looking token that is not a known M&S name is not trusted
    t = _tokens(["MS-T12345678-SANDSTONE-44"], known=["BLACK"])
    assert ml.ozon_verdict({"article": "T12345678", "sku": "3", "colour": "BLACK"}, t) == (True, co.UNCLEAR)
    # no colour on the card, an offer without a colour segment, an older offer family: all stay on Ozon
    t = _tokens(["MS-T12345678-NAVY-44"], known=["NAVY"])
    assert ml.ozon_verdict({"article": "T12345678", "sku": "4"}, t) == (True, co.NO_COLOUR)
    t = _tokens(["SML-T12345678-NAVY-44"], known=["NAVY", "BLACK"])
    assert ml.ozon_verdict({"article": "T12345678", "sku": "5", "colour": "BLACK"}, t) == (True, co.OTHER_FAMILY)
    # ... but an older family that is only archived does not block (the build checks live offers)
    t = _tokens(["SML-T12345678-NAVY-44"], live=[], known=["NAVY", "BLACK"])
    assert ml.ozon_verdict({"article": "T12345678", "sku": "5", "colour": "BLACK"}, t) == (False, co.NEW_COLOUR)


def test_page_sku_on_ozon_and_plain_token_sets():
    t = _tokens(["MS-222-34", "MS-T12345678-NAVY-44"], known=["NAVY", "BLACK"])
    assert ml.ozon_verdict({"article": "T2", "sku": "222", "colour": "BLACK"}, t) == (True, co.SAME_SKU)
    # a code that is not a T-code: its offers' colours can't be read -> stays on Ozon, with its own reason
    t = _tokens(["MS-T51R16544-BLACK-44"], known=["BLACK", "NAVY"])
    assert ml.ozon_verdict({"article": "T51R16544", "sku": "7", "colour": "NAVY"}, t) == (True, co.NO_TCODE)
    # a plain set (older callers, tests) keeps the T-code-level answer
    assert ml.on_ozon({"article": "T12345678", "sku": "1", "colour": "BLACK"}, {"T12345678"})
    assert not ml.on_ozon({"article": "T7", "sku": "1", "colour": "BLACK"}, {"T12345678"})


def test_listing_candidates_carry_the_new_colour():
    cards = [{"url": "u1", "sku": "1", "article": "T12345678", "colour": "NAVY", "name": "Külot", "price": 5, "offers": 2},
             {"url": "u2", "sku": "2", "article": "T12345678", "colour": "ROSE", "name": "Külot", "price": 5, "offers": 2},
             {"url": "u3", "sku": "3", "article": "T55555555", "colour": "ROSE", "name": "Külot", "price": 5, "offers": 1}]
    t = _tokens(["MS-T12345678-NAVY-44"])
    out, skips = ml.candidates(cards, t, lambda n: "Underwear")     # the names of the read itself are learned
    assert [c["key"] for c in out] == ["u2", "u3"] and skips == {"already on Ozon": 1}
    assert out[0]["new_colour"] is True and out[0]["colour"] == "ROSE" and "new_colour" not in out[1]
    # later re-check (product_rules.load_candidates): only its own colour / SKU puts a new colour back on Ozon
    later = ml.ozon_tokens(["MS-T12345678-NAVY-44", "MS-T12345678-MAVI-44"])
    assert not ml.on_ozon(out[0], later)
    assert ml.on_ozon(out[0], ml.ozon_tokens(["MS-T12345678-ROSE-44"]))
    assert ml.on_ozon({"article": "T55555555", "sku": "3"}, ml.ozon_tokens(["MS-T55555555-ROSE-44"]))


def test_product_list_marks_each_product_and_saves_the_names(tmp_path):
    products = [
        {"brand": "M&S", "article": "T12345678", "sku": "1", "colour": "NAVY", "url": "u1", "name": "n", "label": "Top",
         "supported": True, "department": "Women", "offers": 2, "price_try": 10},
        {"brand": "M&S", "article": "T12345678", "sku": "2", "colour": "SMOKEY BLUE", "url": "u2", "name": "n",
         "label": "Top", "supported": True, "department": "Women", "offers": 3, "price_try": 10},
        {"brand": "M&S", "article": "T12345678", "sku": "3", "colour": "WINE", "url": "u3", "name": "n", "label": "Top",
         "supported": True, "department": "Women", "offers": 0, "price_try": 10}]
    logged = []
    cands, skips = sp.ms_candidates(products, ["MS-T12345678-NAVY-44"], ["MS-T12345678-NAVY-44"], str(tmp_path),
                                    logged.append)
    assert [p["on_ozon"] for p in products] == [True, False, False]
    assert [p["ozon_colour"] for p in products] == [co.SAME_COLOUR, co.NEW_COLOUR, co.NEW_COLOUR]
    assert [c["key"] for c in cands] == ["u2"] and cands[0]["new_colour"] is True
    assert skips == {"already on Ozon": 1, "no size in stock": 1}
    assert co.load_known() >= {"NAVY", "SMOKEYBLUE", "WINE"}           # conftest points the file at tmp
    assert logged and logged[-1].startswith("M&S colours: 2 new colour(s)")
    check = sp.colour_check(products + [{"brand": "H&M", "article": "0123456789", "on_ozon": True}])
    assert check["rule"] == co.RULE_DATE and check["M&S"]["new_colour"] == 2 and check["H&M"]["not_by_article"] == 0


def test_known_names_file_only_grows(tmp_path):
    assert co.save_known(["Navy", "Smokey Blue"])[0] == 2
    assert co.save_known(["NAVY", "Wine"])[0] == 3
    assert co.save_known([])[0] == 3
    assert co.load_known() == {"NAVY", "SMOKEYBLUE", "WINE"}


def test_build_duplicate_check_follows_the_rule():
    co.save_known(["NAVY", "SMOKEY BLUE"])
    live = {"T11111111": ["MS-T11111111-NAVY-44"], "T22222222": ["MS-T22222222-MAVI-44"],
            "T33333333": ["MS-T33333333-SIYAH-44"]}
    assert u.is_color_duplicate_risk("T99999999", "NAVY", live) is False          # nothing live
    assert u.is_color_duplicate_risk("T11111111", "SMOKEY BLUE", live) is False   # another known M&S colour name
    assert u.is_color_duplicate_risk("T11111111", "NAVY", live) is True           # this colour is live
    assert u.is_color_duplicate_risk("T22222222", "TEAL", live) is True           # Turkish token, possible same family
    assert u.is_color_duplicate_risk("T33333333", "WHITE", live) is False         # white vs SIYAH: clearly different
    assert u.is_color_duplicate_risk("T33333333", "JASPER", live) is True         # can't classify -> risk


def test_h_and_m_key_is_the_colour_article():
    import product_rules as pr
    assert pr.live_hm_tokens(["HM-1234567001-S", "HM-1234567002-M"]) == {"1234567001", "1234567002"}
    assert pdb.product_key({"brand": "H&M", "article": "1234567001"}) == "1234567001"


def _write_list(tmp_path, products, rule=co.RULE_DATE):
    doc = {"built_at": "2026-12-22T00:10:00", "products": products,
           "ozon": {"colour_check": dict(sp.colour_check(products), rule=rule)}}
    (tmp_path / hc.LIST_FILE).write_text(json.dumps(doc), encoding="utf-8")


def test_health_check(tmp_path):
    ms = [{"brand": "M&S", "article": "T1", "sku": "1", "colour": "NAVY", "on_ozon": True, "ozon_colour": co.SAME_COLOUR},
          {"brand": "M&S", "article": "T1", "sku": "2", "colour": "WINE", "on_ozon": False, "ozon_colour": co.NEW_COLOUR},
          {"brand": "M&S", "article": "T2", "sku": "3", "colour": "TEAL", "on_ozon": True, "ozon_colour": co.UNCLEAR}]
    hm = [{"brand": "H&M", "article": "1234567001", "key": "1234567001", "on_ozon": True}]
    _write_list(tmp_path, ms + hm)
    lines, problems, notes = hc.check(str(tmp_path), str(tmp_path / "none.sqlite"))
    assert problems == [] and "1 new colour(s)" in lines[0] and notes and "1 M&S page(s) stay on Ozon" in notes[0]
    assert hc.main(["--repo", str(tmp_path), "--db", str(tmp_path / "none.sqlite")]) == 0

    # the list built without the rule, T-code-only answers, no colours, an H&M product not keyed by its article
    bad = [dict(ms[0], ozon_colour=None, colour=""), dict(ms[1], colour=""), dict(ms[2], colour="")]
    _write_list(tmp_path, bad + [dict(hm[0], article="1234567")], rule=None)
    _lines, problems, _notes = hc.check(str(tmp_path), str(tmp_path / "none.sqlite"))
    text = " | ".join(problems)
    assert "without the per-colour rule" in text and "have no colour" in text
    assert "T-code alone" in text and "not a 10-digit article" in text
    assert hc.main(["--repo", str(tmp_path / "missing")]) == 1


def test_health_check_database_follows_the_list(tmp_path):
    products = [{"brand": "M&S", "key": "u1", "article": "T12345678", "sku": "1", "url": "u1", "colour": "WINE",
                 "name": "n", "supported": True, "on_ozon": True, "ozon_colour": co.SAME_COLOUR}]
    doc = {"built_at": "2026-12-22T00:10:00", "products": products,
           "sources": {sp.MS_SOURCE: {"brand": "M&S", "complete": True}}}
    db = str(tmp_path / "p.sqlite")
    assert pdb.sync_from_site_products(doc, "2026-12-22T00:40:00", path=db)[1] is None
    # the list now says "new colour", the database still has it on Ozon after a sync of that list -> problem
    products[0].update(on_ozon=False, ozon_colour=co.NEW_COLOUR)
    stale = dict(doc, products=[dict(products[0], on_ozon=None)])       # a sync that does not carry the flag
    assert pdb.sync_from_site_products(stale, "2026-12-22T00:41:00", path=db)[1] is None
    assert "still 'on Ozon'" in " ".join(hc.db_problems(products, doc, db))
    assert pdb.sync_from_site_products(doc, "2026-12-22T00:42:00", path=db)[1] is None
    assert hc.db_problems(products, doc, db) == []
    assert pdb.rows(brand="M&S", path=db)[0]["status"] == "needs_details"   # the reader will read it


def test_the_rule_is_shown_where_the_owner_reads_it():
    """Rule change = show it everywhere (owner 2026-12-17): the app, the job's .bat header, the checks, the docs."""
    def read(name):
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            return f.read()
    assert "colour_on_ozon.RULE_TEXT" in read("planner_ui.pyw")
    assert pdb.ON_OZON_NOTE in pdb.PROGRESS_NOTE and "per colour" in pdb.ON_OZON_NOTE
    assert "per colour" in read("run_new_products.bat") and co.RULE_DATE in read("run_new_products.bat")
    checks = json.loads(read("health_checks.json"))["checks"]
    mine = [c for c in checks if c["id"] == "on-ozon-colour"]
    assert mine and mine[0]["run"] == "python health_on_ozon_colour_check.py" and co.RULE_DATE in mine[0]["why"]
    assert "## On Ozon per colour" in read("CLAUDE.md") and co.RULE_DATE in read("CLAUDE.md")
