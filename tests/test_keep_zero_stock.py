"""Owner 2026-12-17: 5-star review offers unarchived onto a zero-sale page stay at stock 0 and are never
archived (keep_zero_stock.py). Offline: the list lives in tmp_path (conftest), Ozon is faked."""
import json
from datetime import datetime, timedelta, timezone

import fix_product_errors as fpe
import keep_zero_stock as kz
import warehouse_routing as wr


def write_list(offers):
    kz.FILE.write_text(json.dumps({"version": 1, "offers": {o: {"reason": "test"} for o in offers}}),
                       encoding="utf-8")


# ---------- the list ----------

def test_missing_file_keeps_nothing():
    assert not kz.FILE.exists()
    assert kz.offer_ids() == frozenset()


def test_broken_file_keeps_nothing_with_a_warning(capsys):
    kz.FILE.write_text("{not json", encoding="utf-8")
    assert kz.offer_ids() == frozenset()
    assert "WARNING: could not read keep_zero_stock.json" in capsys.readouterr().out
    kz.FILE.write_text(json.dumps({"offers": ["MS-A"]}), encoding="utf-8")   # not a dict
    assert kz.offer_ids() == frozenset()


def test_add_merges_and_keeps_earlier_offers():
    assert kz.add({"MS-A": {"reason": "r", "page": "mands-T1"}}, today="2026-12-17") == 1
    assert kz.add({"HM-1234567001-S": {}}, today="2026-12-18") == 2
    data = json.loads(kz.FILE.read_text(encoding="utf-8"))
    assert data["offers"]["MS-A"] == {"added": "2026-12-17", "reason": "r", "page": "mands-T1"}
    assert data["offers"]["HM-1234567001-S"] == {"added": "2026-12-18"}
    assert kz.offer_ids() == {"MS-A", "HM-1234567001-S"}
    assert not kz.FILE.with_suffix(".json.tmp").exists()


def test_zero_stock_is_pure():
    stock = {"MS-A": 2, "MS-B": 1, "MS-C": 0}
    out, kept = kz.zero_stock(stock, keep={"MS-A", "MS-C", "MS-Z"})
    assert out == {"MS-A": 0, "MS-B": 1, "MS-C": 0}
    assert kept == ["MS-A"]                       # MS-C was already 0
    assert stock == {"MS-A": 2, "MS-B": 1, "MS-C": 0}


# ---------- the check ----------

def item(oid, archived=False, present=0, error=None):
    return {"offer_id": oid, "is_archived": archived,
            "stocks": {"stocks": [{"present": present, "source": "fbs"}]},
            "errors": [{"code": error, "level": "ERROR_LEVEL_ERROR"}] if error else []}


def test_check_items_problems_and_notes():
    listed = ["MS-OK", "MS-ARCH", "MS-STOCK", "MS-ERR", "MS-GONE"]
    items = [item("MS-OK"), item("MS-ARCH", archived=True), item("MS-STOCK", present=2),
             item("MS-ERR", error="double_without_merger_offer")]
    problems, notes = kz.check_items(listed, items)
    assert problems == ["1 listed offer(s) not found on Ozon: MS-GONE",
                        "1 listed offer(s) archived again (their reviews no longer show): MS-ARCH",
                        "1 listed offer(s) have stock on Ozon (owner: keep at 0): MS-STOCK (2)"]
    assert notes == ["1 listed offer(s) have an Ozon error: MS-ERR"]


def test_check_ok_and_problem_exit_codes():
    write_list(["MS-A", "MS-B"])
    lines = []
    assert kz.check(call=lambda ep, body: {"items": [item("MS-A"), item("MS-B")]}, out=lines.append) == 0
    assert lines[-1] == "Keep-at-0 offers OK"
    lines.clear()
    assert kz.check(call=lambda ep, body: {"items": [item("MS-A", present=1), item("MS-B")]}, out=lines.append) == 1
    assert lines[-1] == "Keep-at-0 offers: 1 problem(s)"


def test_check_with_no_list_passes():
    lines = []
    assert kz.check(call=lambda *a: (_ for _ in ()).throw(AssertionError("no Ozon call")), out=lines.append) == 0
    assert lines == ["Keep-at-0 offers: none listed - not checked", "Keep-at-0 offers OK"]


# ---------- the jobs ----------

def test_stock_routing_sends_0_for_a_kept_offer(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(wr, "WAREHOUSE_STATE_FILE", str(tmp_path / "warehouse_assignments.json"))
    monkeypatch.setattr(wr, "fetch_final_prices", lambda ids: {o: 30.0 for o in ids})
    write_list(["MS-KEEP"])
    updates, skipped = wr.build_routed_stock_updates({"MS-KEEP": 2, "MS-OTHER": 2})
    target = {u["offer_id"]: u["stock"] for u in updates if u["warehouse_id"] == wr.SMALL_WAREHOUSE_ID}
    assert target == {"MS-KEEP": 0, "MS-OTHER": 2}
    assert max(u["stock"] for u in updates if u["offer_id"] == "MS-KEEP") == 0
    assert "1 offer(s) on keep_zero_stock.json (owner 2026-12-17) kept at stock 0: MS-KEEP" in capsys.readouterr().out


def test_fixer_never_archives_a_kept_offer():
    ref = datetime(2026, 12, 18, 6, 30, tzinfo=timezone.utc)
    old = (ref - timedelta(days=700)).isoformat()

    def info(oid, pid):
        return {"offer_id": oid, "id": pid, "created_at": old, "name": "n", "type_id": 1,
                "errors": [{"code": "double_without_merger_offer", "level": "ERROR_LEVEL_ERROR"}],
                "statuses": {"status_name": "Не продаётся", "status_updated_at": old}}
    out = {d["offer_id"]: d for d in fpe.plan([info("MS-KEEP", 1), info("MS-OLD", 2)], {}, {}, {}, ref=ref,
                                              keep={"MS-KEEP"})}
    assert out["MS-KEEP"]["action"] == "skip" and out["MS-KEEP"]["kept"] is True
    assert out["MS-KEEP"]["reason"] == kz.KEEP_REASON
    assert out["MS-OLD"]["action"] == "archive" and out["MS-OLD"]["old_error"] is True


def test_fixer_reads_the_list_when_not_given():
    write_list(["MS-KEEP"])
    ref = datetime(2026, 12, 18, 6, 30, tzinfo=timezone.utc)
    old = (ref - timedelta(days=700)).isoformat()
    infos = [{"offer_id": "MS-KEEP", "id": 1, "created_at": old, "type_id": 1,
              "errors": [{"code": "X", "level": "ERROR_LEVEL_ERROR"}], "statuses": {"status_name": "Не продаётся"}}]
    assert fpe.plan(infos, {}, {}, {}, ref=ref)[0]["action"] == "skip"
