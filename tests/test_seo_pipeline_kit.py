"""SEO dry-run pipeline on the real kit files (seo_kit/: rulebook v2.0, query CSV, 20 offers, schema snapshot).

seo_kit/ is git-ignored (owner's data from Downloads), so these tests skip where it is absent (e.g. a Dev Manager
worktree). Offline only: the fake copy client, no network, no Ozon.
"""
import copy
import glob
import os
import re

import pytest

from seo_pipeline import benchmark, copygen, decide, facts as F, fields as FL, pipeline as P, retrieval as R
from seo_pipeline import ru_text, state as S
from seo_pipeline.data import QueryCatalog, Rules, SchemaSnapshot, kit_dir, load_offers

pytestmark = pytest.mark.skipif(not os.path.exists(os.path.join(kit_dir(), "Ozon_SEO_Rules.json")),
                                reason="seo_kit/ not present (owner data, git-ignored)")
PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "seo_pipeline")


@pytest.fixture(scope="module")
def kit():
    rules = Rules.load()
    catalog = QueryCatalog.load(rules)
    index = R.QueryIndex(catalog)
    schema = SchemaSnapshot.load()
    offers = {o["case_id"]: o for o in load_offers()}
    return rules, catalog, index, schema, offers


@pytest.fixture(scope="module")
def replay(kit, tmp_path_factory):
    rules, catalog, index, schema, offers = kit
    client = copygen.FakeCopyClient()
    st = S.State(folder=str(tmp_path_factory.mktemp("seo_state")), use_cache=False)
    ctx = P.Context(rules, index, schema, st, client, now="2026-12-20T10:00:00")
    results = P.run(list(offers.values()), ctx)
    return {r["case_id"]: r for r in results}, ctx, client


def facts_of(kit, case):
    rules, _, _, _, offers = kit
    return F.extract(offers[case], rules)


def test_query_catalogue_verified(kit):
    rules, catalog, *_ = kit
    assert rules.version == "2.0"
    assert catalog.status == "verified" and catalog.complete and not catalog.problems
    assert len(catalog.rows) == 9969 and catalog.rows[0]["csv_row"] == 2


@pytest.mark.parametrize("case,query,reason", [
    ("02", "юбка миди женская", "midi"),
    ("07", "трусы мужские хлопок", "cotton"),
    ("10", "пижама женская с шортами", "shorts"),
    ("12", "топ с пайетками женский", "sequins"),
    ("15", "блузка белая женская", "white"),
    ("17", "трусы женские высокая посадка", "high"),
    ("18", "носки мужские", "men"),
])
def test_kit_rejections(kit, case, query, reason):
    rules = kit[0]
    f = facts_of(kit, case)
    _, _, reasons, _ = R.evaluate(ru_text.tokens(query), f, f.get("type_key") or f.get("live_type"), rules)
    assert any(reason in r for r in reasons), reasons
    assert benchmark.MUST_REJECT[case] == query


def test_case_03_no_pairs_no_acrylic_and_row_762(kit, replay):
    rules = kit[0]
    f = facts_of(kit, "03")
    assert f.get("pack_count") == 5 and f.get("pack_unit") is None
    assert "acrylic" not in {fb for fbs in f.composition.values() for fb, _ in fbs}
    for q, why in [("носки женские 10 пар", "pairs not verified"),
                   ("носки женские акриловые", "acrylic")]:
        assert any(why in r for r in R.evaluate(ru_text.tokens(q), f, "T055", rules)[2])
    res = replay[0]["03"]
    assert res["status"] == "hold" and res["changes"] == []
    terms = res["history"]["primary_and_supporting_terms"]
    row = next(t for t in terms if t["csv_row"] == 762)
    assert row["query"] == "носки женские короткие"
    sup = next(s for s in res["secondary_concepts"] if s["csv_row"] == 762)
    assert sup["popularity"] == 5208 and sup["order_conversion_pct"] == pytest.approx(10.25)


def test_maternity_query_found_for_verified_set_only(kit, replay):
    rules = kit[0]
    res = replay[0]["16"]
    assert res["primary_query"] == "костюм для беременных" and res["primary_metrics"]["csv_row"] == 2466
    f = facts_of(kit, "16")
    del f.items["maternity"]                                  # the same set without verified maternity
    _, _, reasons, _ = R.evaluate(ru_text.tokens("костюм для беременных"), f, "T097", rules)
    assert any("maternity" in r for r in reasons)
    for case in ("13", "15", "20"):                           # never forced onto another product
        other = replay[0][case]
        rows = [t["csv_row"] for t in other["history"]["primary_and_supporting_terms"]]
        assert 2466 not in rows


def test_replay_statuses_and_export_guard(kit, replay):
    results, ctx, client = replay
    schema = kit[3]
    offers = kit[4]
    held = {c for c, r in results.items() if r["status"] == "hold"}
    assert held == {"03", "17"}
    for case in held:
        assert results[case]["changes"] == [] and results[case]["copy"] is None
    assert client.calls <= 2 * (len(results) - len(held))   # at most one repair retry per offer
    for r in results.values():
        assert r["status"] in decide.STATUSES
        for c in r["changes"]:
            assert c["field_id"] not in ("10097", "10096", "4655")      # protected / review-only fields
            assert c["field_id"] != "4191"                              # no approved bases exist yet
            assert c["field_id"] not in r["withheld_fields"]
            if isinstance(c["value"], list):
                entry = schema.for_type(offers[r["case_id"]]["ozon_type_id"])
                assert FL.validate_ids(entry, c["field_id"], c["value"]) == []
    injected = copy.deepcopy(results["17"])
    injected["changes"] = [{"field_id": "4180", "value": "Трусы женские набор 2 шт"}]
    assert decide.export_changes([injected]) == []
    assert all(row["offer_id"] not in (results["03"]["offer_id"], results["17"]["offer_id"])
               for row in decide.export_changes(list(results.values())))


def test_acceptance_checks_all_pass(kit, replay):
    rules, _, index, _, offers = kit
    facts_by_case = {c: F.extract(o, rules) for c, o in offers.items()}
    acc = benchmark.acceptance(replay[0], index, rules, facts_by_case)
    assert acc and all(a["ok"] for a in acc), [a for a in acc if not a["ok"]]


def test_benchmark_reads_baseline_for_scoring_only():
    """baseline.json, review cases and examples never reach generation or ranking; no SKU-specific code."""
    for path in glob.glob(os.path.join(PKG, "*.py")):
        name = os.path.basename(path)
        text = open(path, encoding="utf-8").read()
        if name not in ("benchmark.py", "cli.py", "data.py"):
            for word in ("baseline.json", "load_baseline", "review_cases", "illustrative_examples"):
                assert word not in text, f"{name} mentions {word}"
        if name != "benchmark.py":
            assert not re.search(r"\b(?:MS|HM)-[A-Z0-9]{6,}", text), f"{name} names an offer id"


def test_kit_files_not_modified_by_a_replay(kit, replay):
    rules = Rules.load()
    assert rules.fingerprint == kit[0].fingerprint


def test_faux_fur_needs_its_adjective(kit):
    """Case 08 has a removable faux-fur scarf: "искусственный мех" is verified, a bare "мех" (real fur) is not."""
    rules = kit[0]
    f = facts_of(kit, "08")
    assert "faux_fur" in f.values("fabric")
    assert not R.evaluate(ru_text.tokens("шарф из искусственного меха"), f, "T073", rules, mode="copy")[2]
    assert any("fur" in r for r in R.evaluate(ru_text.tokens("куртка женская с мехом"), f, "T073", rules)[2])
