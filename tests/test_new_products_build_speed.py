"""Task #475: the new-products build makes no Ozon call per product (2026-12-24: 66 products in 4h11m on a
slow-network night, 284 of 1,995 offers created).
- the 'already exists' check is against the account's offer_ids read once; one batched check before the upload
  drops a product created since and a spare takes its place; a failing final check keeps everything
- the Anthropic client has a bounded timeout and one retry
- the build's time is logged ("Build: ...") and kept in report["build_timing"]
- a product-list timeout kills site_products.py's process tree
No network: the item builders, translations and Ozon reads are fakes."""
import subprocess
import sys
import types
from datetime import datetime
from types import SimpleNamespace

import pytest

import health_new_products_fill_check as fill
import hm_catalog
import ozon_translations
import run_new_products as rnp
import upload_to_ozon


def _fake_anthropic(factory):
    """A stand-in anthropic module (no SDK import: its compiled parts may be blocked on this PC)."""
    mod = types.ModuleType("anthropic")
    mod.Anthropic = factory
    return mod


def _hm(article, sizes=2):
    return {"rec": {"article": article, "title": "t"}, "detail": {"sizes": sizes}}


def _remaining(total):
    return {"total": total, "plan_total": total, "per_category": {}, "fill_remainder": False}


@pytest.fixture
def builds(monkeypatch):
    box = {"log": [], "find_calls": 0}
    monkeypatch.setattr(ozon_translations, "PRODUCT_TRANSLATIONS", {})
    monkeypatch.setattr(hm_catalog, "specs_for_translation", lambda det: "{}")
    monkeypatch.setattr(hm_catalog, "build_items", lambda rec, det, tr, rate, dims: [
        {"offer_id": f"HM-{rec['article']}-{i}", "price": "1", "name": "n", "_stock": 2}
        for i in range(det["sizes"])])

    def find(ids):
        box["find_calls"] += 1
        return set()
    monkeypatch.setattr(upload_to_ozon, "find_existing_offer_ids", find)
    monkeypatch.setattr(upload_to_ozon, "package_dimensions", lambda title: {})
    monkeypatch.setattr(upload_to_ozon, "fetch_live_article_codes_by_prefix", lambda: {})
    monkeypatch.setattr(upload_to_ozon, "fetch_live_offer_ids_by_article", lambda: {})
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic(lambda *a, **k: SimpleNamespace(fake=True)))
    monkeypatch.setattr(rnp, "translate", lambda brand, article, *a, **k: ({"name": article}, None))
    monkeypatch.setattr(rnp, "log", lambda msg="": box["log"].append(msg))
    return box


def test_the_build_makes_no_per_product_existence_call_and_uses_the_account_set(builds):
    report = {}
    hm = {"Dress": [_hm(f"a{i}") for i in range(30)]}
    chosen, spares = rnp.pick_and_build({}, hm, {("H&M", "Dress"): 20}, set(), _remaining(20), False, report,
                                        account_ids={"HM-a3-1", "HM-a7-0"})
    assert builds["find_calls"] == 0                          # no /v3/product/list call per product
    built = [e[3] for e in chosen + spares]
    assert "a3" not in built and "a7" not in built
    assert report["skipped_at_build"]["offer_id already exists on Ozon"] == 2
    assert sum(len(e[2]) for e in chosen) == 20


def test_the_account_set_is_read_once_when_not_given(builds, monkeypatch):
    reads = []
    monkeypatch.setattr(rnp, "account_offer_ids_for_build", lambda: reads.append(1) or {"HM-a0-0"})
    report = {}
    chosen, _sp = rnp.pick_and_build({}, {"Dress": [_hm(f"a{i}") for i in range(5)]}, {("H&M", "Dress"): 4},
                                     set(), _remaining(4), False, report)
    assert reads == [1] and builds["find_calls"] == 0
    assert report["skipped_at_build"] == {"offer_id already exists on Ozon": 1}


def test_account_offer_ids_for_build_reads_once_and_never_raises(monkeypatch):
    monkeypatch.setattr(rnp, "log", lambda msg="": None)
    monkeypatch.setattr(rnp, "ozon_offer_ids_incl_archived", lambda: ["A", "B", "A"])
    assert rnp._real_account_offer_ids_for_build() == {"A", "B"}
    monkeypatch.setattr(rnp, "ozon_offer_ids_incl_archived",
                        lambda: (_ for _ in ()).throw(RuntimeError("Ozon slow")))
    assert rnp._real_account_offer_ids_for_build() is None


def _e(article, n):
    return ("H&M", "Dress", [{"offer_id": f"HM-{article}-{i}"} for i in range(n)], article)


def test_a_hit_in_the_final_batched_check_drops_the_product_and_a_spare_takes_its_place(monkeypatch):
    monkeypatch.setattr(rnp, "log", lambda msg="": None)
    calls = []
    chosen = [_e("a", 2), _e("b", 2), _e("c", 2)]
    spares = [_e("s1", 2), _e("s2", 3), _e("s3", 2)]
    report = {"skipped_at_build": {"translation: x": 1}}

    def find(ids):
        calls.append(list(ids))
        return {"HM-b-1", "HM-s3-0"}
    c2, s2, n = rnp.drop_existing_before_upload(chosen, spares, report, find=find)
    assert len(calls) == 1 and len(calls[0]) == 13           # chosen and spares in ONE call
    assert [e[3] for e in c2] == ["a", "c", "s1"] and n == 1
    assert [e[3] for e in s2] == ["s2"]                      # the hit spare is gone too
    assert report["skipped_at_build"] == {"translation: x": 1, "offer_id already exists on Ozon": 1}


def test_a_failing_final_check_keeps_every_product(monkeypatch):
    lines = []
    monkeypatch.setattr(rnp, "log", lambda msg="": lines.append(msg))
    chosen, spares = [_e("a", 2)], [_e("s", 1)]

    def boom(ids):
        raise RuntimeError("Failed after 7 attempts")
    c2, s2, n = rnp.drop_existing_before_upload(chosen, spares, {}, find=boom)
    assert (c2, s2, n) == (chosen, spares, 0)
    assert any("check before the upload failed" in m for m in lines)


def test_run_makes_one_existence_call_before_the_upload(builds, monkeypatch):
    """The whole run: pick_and_build makes no call, run() makes the one batched call before the upload."""
    monkeypatch.setattr(rnp, "drop_existing_before_upload", rnp._real_drop_existing_before_upload)
    monkeypatch.setattr(rnp, "db_path_state", lambda: (False, "test", None))
    monkeypatch.setattr(rnp, "targets_for_today", lambda *a, **k: (
        {"total": 4, "plan_total": 4, "created_before": 0, "quota_left": 100, "per_category": {},
         "fill_remainder": False}, {("M&S", "Top"): 4}, set()))
    ms = [{"url": f"u{i}", "name": "Kazak", "rows": [{"ms_article_code": f"T{i}", "specs_json": "{}"}]}
          for i in range(3)]
    monkeypatch.setattr(rnp, "ms_candidates", lambda *a, **k: {"Top": ms})
    monkeypatch.setattr(rnp, "ms_items_for", lambda p, tr, dry, dup: (
        [{"offer_id": f"MS-{p['url']}-{i}", "price": "1", "name": "x", "_stock": 2} for i in range(2)], None))
    monkeypatch.setattr(rnp, "ms_top_up", lambda *a, **k: None)
    sent = []
    monkeypatch.setattr(rnp, "save_ms_rows", lambda ps: None)
    monkeypatch.setattr(rnp, "log_new_items", lambda its, today: None)
    monkeypatch.setattr(rnp, "upload", lambda its: sent.append([i["offer_id"] for i in its]) or [])
    monkeypatch.setattr(rnp, "wait_for_import", lambda tids: ({}, {}))
    report = rnp.run(dry_run=False, today="2026-12-24")
    assert builds["find_calls"] == 1
    assert sent and sent[0] == ["MS-u0-0", "MS-u0-1", "MS-u1-0", "MS-u1-1"]
    assert isinstance(report.get("build_timing"), dict)


# --- the translation call is bounded ---------------------------------------------------------------------------

def test_the_anthropic_client_has_a_timeout_and_one_retry(monkeypatch):
    made = []
    monkeypatch.setitem(sys.modules, "anthropic",
                        _fake_anthropic(lambda *a, **k: made.append(k) or SimpleNamespace()))
    rnp.anthropic_client({})
    assert made == [{"timeout": 120, "max_retries": 1}]
    assert rnp.TRANSLATE_TIMEOUT_S == 120


# --- where the build time goes ---------------------------------------------------------------------------------

def test_build_timing_is_logged_and_reported(builds, monkeypatch):
    monkeypatch.setattr(rnp, "BUILD_PROGRESS_EVERY", 2)
    report = {}
    rnp.pick_and_build({}, {"Dress": [_hm(f"a{i}") for i in range(5)]}, {("H&M", "Dress"): 10}, set(),
                       _remaining(10), False, report, account_ids=set())
    bt = report["build_timing"]
    assert set(bt) == {"products", "minutes", "translation_wait_min", "chart_min", "other_min", "slowest_s"}
    assert bt["products"] == 5
    assert any(m.startswith("Build: 5 product(s) in ") and "waited for translations" in m
               and "slowest product H&M a" in m for m in builds["log"])
    assert sum(1 for m in builds["log"] if m.startswith("  build: ")) == 2


def test_the_fill_check_names_the_build_time_without_changing_its_verdict():
    rec = {"state": "done", "plan": {"total": 2000, "left": 1995}, "created": {"M&S/Top": 284},
           "build_stopped": {"reason": "run_time_limit"},
           "build_timing": {"products": 66, "minutes": 251.0, "translation_wait_min": 200.0, "chart_min": 1.0,
                            "other_min": 50.0, "slowest_s": 900.0}}
    lines, problems = fill.check(rec, "2026-12-24")
    assert "build 66 product(s) in 251 min (translations 200 min, size charts 1 min, other 50 min)" in lines[0]
    assert len(problems) == 1 and problems[0].startswith("PROBLEM: the run created 284 of the day's 1,995")
    rec.pop("build_timing")
    assert fill.check(rec, "2026-12-24")[1] == problems


# --- the product list's Chrome does not outlive a timeout -------------------------------------------------------

def test_a_product_list_timeout_kills_the_process_tree(monkeypatch, tmp_path):
    import site_products
    monkeypatch.setattr(rnp, "HERE", str(tmp_path))
    lines = []
    monkeypatch.setattr(rnp, "log", lambda msg="": lines.append(msg))
    monkeypatch.setattr(site_products, "listing_is_fresh", lambda **kw: False)
    killed = []
    monkeypatch.setattr(rnp, "kill_process_tree", lambda pid: killed.append(pid) or True)

    class Proc:
        pid = 4242

        def __init__(self, cmd, **kw):
            assert cmd == [sys.executable, "-u", str(tmp_path / "site_products.py"), "--max-minutes",
                           str(rnp.PRODUCT_LIST_MAX_MINUTES)]
            self.waits = 0

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise subprocess.TimeoutExpired("site_products.py", timeout)
            return -9

        def kill(self):
            pass
    assert rnp.refresh_product_list(now=datetime(2026, 12, 24, 0, 10), popen=Proc) == "failed"
    assert killed == [4242]
    mins = round(rnp.PRODUCT_LIST_TIMEOUT_S / 60)
    assert f"Product list: timed out after {mins} min - stopped it and its browser" in lines
    assert f"Timed out after {mins} min" in (tmp_path / "product_list_2026-12-24.log").read_text(encoding="utf-8")


def test_a_product_list_that_finishes_is_not_killed(monkeypatch, tmp_path):
    import site_products
    monkeypatch.setattr(rnp, "HERE", str(tmp_path))
    monkeypatch.setattr(rnp, "log", lambda msg="": None)
    monkeypatch.setattr(site_products, "listing_is_fresh", lambda **kw: False)
    killed = []
    monkeypatch.setattr(rnp, "kill_process_tree", lambda pid: killed.append(pid))
    proc = types.SimpleNamespace(pid=1, wait=lambda timeout=None: 0)
    assert rnp.refresh_product_list(now=datetime(2026, 12, 24, 0, 10), popen=lambda cmd, **kw: proc) == "built"
    assert killed == []


def test_kill_process_tree_never_raises(monkeypatch):
    monkeypatch.setattr(rnp.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no taskkill")))
    monkeypatch.setattr(rnp.os, "kill", lambda *a: (_ for _ in ()).throw(OSError("no such process")))
    assert rnp.kill_process_tree(999999) is False
