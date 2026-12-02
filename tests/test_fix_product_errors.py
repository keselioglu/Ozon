"""Task #240: the daily fixer archives error offers created more than 3 months ago and records error
counts (history keys, Done line). Offline: every Ozon read/write and every state file is faked."""
import json
import re
import zlib
from datetime import datetime, timedelta, timezone

import pytest

import content_media
import fix_product_errors as fpe
import upload_to_ozon

REF = datetime(2026, 12, 2, 6, 30, tzinfo=timezone.utc)
TYPE_TSHIRT = 93244
TYPE_NO_RULE = 11111
DIMS = {TYPE_TSHIRT: {"weight": 200, "depth": 25, "width": 20, "height": 3}}
UNKNOWN = "SOME_NEW_OZON_CODE"


def _ts(days, ref=REF):
    return (ref - timedelta(days=days)).isoformat()


def make_info(oid, codes=(), age=None, *, created_at=None, pid=None, type_id=TYPE_TSHIRT, status="",
              status_description="", status_updated_days=10, spu_dups=None, ref=REF):
    errors = []
    for c in codes:
        e = {"code": c, "level": "ERROR_LEVEL_ERROR"}
        if c == fpe.C_SPU:
            e["texts"] = {"params": [{"name": "Duplicates", "value": ", ".join(spu_dups or [])}]}
        errors.append(e)
    errors.append({"code": "SOME_WARNING", "level": "ERROR_LEVEL_WARNING"})   # warnings never count
    return {
        "id": pid if pid is not None else zlib.crc32(oid.encode()), "offer_id": oid, "name": "Футболка",
        "type_id": type_id, "is_archived": False,
        "created_at": created_at if created_at is not None else (_ts(age, ref) if age is not None else None),
        "statuses": {"status_name": "Не продаётся", "status": status, "status_description": status_description,
                     "status_updated_at": _ts(status_updated_days, ref)},
        "errors": errors,
    }


def by_oid(decisions):
    return {d["offer_id"]: d for d in decisions}


# The code rules' cases (offer_id, codes, extra make_info kwargs, state entry).
SPENT = {"attempts": {fpe.C_WEIGHT: fpe.MAX_FIX_ATTEMPTS}, "last_fix_at": _ts(5)}
CASES = [
    ("MS-WEIGHT", [fpe.C_WEIGHT], {}, None),
    ("MS-DESC", [fpe.C_DESC], {}, None),
    ("MS-SPU-FOREIGN", [fpe.C_SPU], {"spu_dups": ["OTHER-1 - 999999"]}, None),
    ("MS-UNKNOWN", [UNKNOWN], {}, None),
    ("MS-SPENT", [fpe.C_WEIGHT], {}, SPENT),
    ("MS-RANGE", [fpe.C_RANGE], {}, None),
    ("MS-NO-RULE", [fpe.C_WEIGHT], {"type_id": TYPE_NO_RULE}, None),
]


def _case_plan(age=None, created_at=None, **kw):
    infos, state = [], {}
    for oid, codes, extra, st in CASES:
        infos.append(make_info(oid, codes, age, created_at=created_at, **{**extra, **kw}))
        if st:
            state[oid] = st
    return by_oid(fpe.plan(infos, {}, state, DIMS, ref=REF))


# ---------- pure helpers ----------

def test_taken_off_sale():
    assert fpe.taken_off_sale({"statuses": {"status": "price_sent"}})
    assert fpe.taken_off_sale({"statuses": {"status_description": "Убран из продажи"}})
    assert not fpe.taken_off_sale({"statuses": {"status": "moderating"}})
    assert not fpe.taken_off_sale({})


def test_is_stuck_unchanged_for_taken_off_sale():
    base = make_info("MS-X", (), 30, status_updated_days=10)
    assert fpe.is_stuck(base, REF)
    assert not fpe.is_stuck(make_info("MS-X", (), 30, status="price_sent"), REF)
    assert not fpe.is_stuck(make_info("MS-X", (), 30, status_description="Убран из продажи"), REF)


@pytest.mark.parametrize("age,expected", [(91, True), (90.01, True), (90, False), (89, False)])
def test_is_old_error_age(age, expected):
    assert fpe.is_old_error(make_info("MS-X", [UNKNOWN], age), REF) is expected


def test_is_old_error_needs_code_and_created_at():
    assert not fpe.is_old_error(make_info("MS-X", (), 200), REF)                       # no error code
    assert not fpe.is_old_error(make_info("MS-X", [UNKNOWN]), REF)                     # no created_at
    for bad in ("garbage", "", "2026-13-45T00:00:00Z", "2025-01-01T00:00:00", 12345):  # naive / not a str
        assert not fpe.is_old_error(make_info("MS-X", [UNKNOWN], created_at=bad), REF), bad
    assert not fpe.is_old_error(make_info("MS-X", [UNKNOWN], 200, status="price_sent"), REF)
    assert not fpe.is_old_error(make_info("MS-X", [UNKNOWN], 200, status_description="Убран из продажи"), REF)


# ---------- plan(): the age rule ----------

def test_old_error_offers_archived_whatever_the_code():
    out = _case_plan(age=91)
    assert set(out) == {c[0] for c in CASES}
    for oid, codes, _, _ in CASES:
        d = out[oid]
        assert d["action"] == "archive", oid
        assert d["old_error"] is True and d["age_days"] == 91
        assert d["codes"] == sorted(codes)
        assert d["reason"] == f"{fpe.OLD_ERROR}: created 91 days ago (> 90) with Ozon errors: {', '.join(codes)}"


def test_old_spu_duplicate_of_live_twin_also_age_rule():
    info = make_info("MS-SPU-OURS", [fpe.C_SPU], 120, spu_dups=["MS-TWIN - 848091"])
    twin = {"offer_id": "MS-TWIN", "statuses": {"status_name": "Продаётся"}}
    d = fpe.plan([info], {"MS-TWIN": twin}, {}, DIMS, ref=REF)[0]
    assert d["action"] == "archive" and d.get("old_error") is True and d["age_days"] == 120


def _expected_young():
    return {
        "MS-WEIGHT": "fix", "MS-DESC": "fix", "MS-SPU-FOREIGN": "report", "MS-UNKNOWN": "report",
        "MS-SPENT": "report", "MS-RANGE": "archive", "MS-NO-RULE": "report",
    }


@pytest.mark.parametrize("kw", [{"age": 89}, {"age": 90}, {"created_at": "garbage"}, {"created_at": ""},
                                {"created_at": "2025-01-01T00:00:00"}, {"age": None}],
                         ids=["89d", "exactly-90d", "garbage", "empty", "naive", "missing"])
def test_young_or_unknown_age_keeps_old_decisions(kw):
    baseline = _case_plan(age=10)
    out = _case_plan(**kw)
    assert out == baseline   # same decisions as before the age rule
    assert {o: d["action"] for o, d in out.items()} == _expected_young()
    assert all("old_error" not in d and "age_days" not in d for d in out.values())
    assert out["MS-SPENT"]["reason"].startswith("needs_owner")
    assert out["MS-SPU-FOREIGN"]["reason"].endswith("kept for the owner")


@pytest.mark.parametrize("kw", [{"status": "price_sent"}, {"status_description": "Убран из продажи"}])
def test_taken_off_sale_old_error_keeps_old_decisions(kw):
    out = _case_plan(age=200, **kw)
    assert out == _case_plan(age=10, **kw)
    assert {o: d["action"] for o, d in out.items()} == _expected_young()
    assert all("old_error" not in d for d in out.values())


@pytest.mark.parametrize("field", ["last_fix_at", "nudged_at"])
def test_old_error_fixed_recently_waits(field):
    info = make_info("MS-OLD", [fpe.C_DESC], 150)
    d = fpe.plan([info], {}, {"MS-OLD": {field: _ts(1)}}, DIMS, ref=REF)[0]
    assert d["action"] == "skip" and d["old_error"] is True
    assert d["reason"] == "older than 3 months but fixed 1.0 days ago, waiting for Ozon"

    d = fpe.plan([info], {}, {"MS-OLD": {field: _ts(3)}}, DIMS, ref=REF)[0]
    assert d["action"] == "archive" and d["old_error"] is True and d["age_days"] == 150


def test_old_offer_without_error_code_follows_stuck_path():
    info = make_info("MS-STUCK", (), 200, status_updated_days=10)
    assert not fpe.is_old_error(info, REF)
    d = fpe.plan([info], {}, {}, DIMS, ref=REF)[0]
    assert d["action"] == "nudge" and "old_error" not in d and d["reason"].startswith(fpe.STUCK)
    d = fpe.plan([info], {}, {"MS-STUCK": {"nudged_at": _ts(1)}}, DIMS, ref=REF)[0]
    assert d["action"] == "skip" and "old_error" not in d and d["reason"].startswith(fpe.STUCK)
    d = fpe.plan([info], {}, {"MS-STUCK": {"nudged_at": _ts(4)}}, DIMS, ref=REF)[0]
    assert d["action"] == "archive" and "old_error" not in d and d["reason"].startswith(fpe.STUCK)
    # status just changed: no decision at all, as before
    assert fpe.plan([make_info("MS-STUCK", (), 200, status_updated_days=1)], {}, {}, DIMS, ref=REF) == []


# ---------- main(): everything faked ----------

PRICE = {"price": "25.00", "currency_code": "USD", "vat": "0"}


def _record(info):
    return {"id": info["id"], "offer_id": info["offer_id"], "name": info["name"],
            "description_category_id": 200000933, "type_id": info["type_id"],
            "attributes": [{"id": fpe.ATTR_ANNOTATION, "complex_id": 0,
                            "values": [{"value": "Хлопковая футболка. #футболка"}]}],
            "images": [], "weight": 300, "weight_unit": "g", "depth": 250, "width": 200, "height": 30,
            "dimension_unit": "mm"}


class Fake:
    """Ozon I/O stand-ins. archive_result: offer_id -> "ok" | "fbo" | "failed" (default ok)."""

    def __init__(self, infos, archive_result=None, allow_writes=True):
        self.infos = infos
        self.archive_result = archive_result or {}
        self.allow_writes = allow_writes
        self.archive_calls, self.import_calls = [], []

    def all_product_ids(self):
        return [i["id"] for i in self.infos]

    def info_list(self, key, values):
        values = set(values)
        if key == "product_id":
            return [i for i in self.infos if i["id"] in values]
        return []

    def attributes_by_product(self, pids):
        pids = set(pids)
        return {i["id"]: _record(i) for i in self.infos if i["id"] in pids}

    def fetch_prices(self, oids):
        return {o: dict(PRICE) for o in oids}

    def archive(self, decisions):
        assert self.allow_writes, "dry run must not archive"
        self.archive_calls.append([d["offer_id"] for d in decisions])
        res = {"ok": [], "fbo": [], "failed": []}
        for d in decisions:
            res[self.archive_result.get(d["offer_id"], "ok")].append(d["offer_id"])
        return res["ok"], res["fbo"], res["failed"]

    def import_items(self, items):
        assert self.allow_writes, "dry run must not import"
        self.import_calls.append([d["offer_id"] for d, _ in items])
        return [(d, 777) for d, _ in items], []


@pytest.fixture
def run(monkeypatch, tmp_path, capsys):
    """-> run(infos, argv, state=None, **fake_kw) -> (rc, fake, history line, report, stdout lines)."""
    for name in ("STATE", "LOG", "HISTORY", "REPORT", "PENDING"):
        monkeypatch.setattr(fpe, name, tmp_path / getattr(fpe, name).name)

    def no_network(*a, **k):
        raise AssertionError("tests must not call Ozon")
    monkeypatch.setattr(fpe, "call", no_network)
    monkeypatch.setattr(upload_to_ozon, "TYPE_DIMS", DIMS)

    def _run(infos, argv, state=None, **fake_kw):
        fake = Fake(infos, **fake_kw)
        for name in ("all_product_ids", "info_list", "attributes_by_product", "archive", "import_items"):
            monkeypatch.setattr(fpe, name, getattr(fake, name))
        monkeypatch.setattr(content_media, "fetch_prices", fake.fetch_prices)
        if state is not None:
            fpe.STATE.write_text(json.dumps(state), encoding="utf-8")
        capsys.readouterr()
        rc = fpe.main(argv)
        out = capsys.readouterr().out.strip().splitlines()
        lines = fpe.HISTORY.read_text(encoding="utf-8").splitlines()
        report = json.loads(fpe.REPORT.read_text(encoding="utf-8"))
        return rc, fake, json.loads(lines[-1]), report, out
    return _run


def _main_infos():
    now = datetime.now(timezone.utc)
    return [
        make_info("MS-A-OLD-WEIGHT", [fpe.C_WEIGHT], 91, pid=1, ref=now),
        make_info("MS-B-OLD-UNKNOWN", [UNKNOWN], 120, pid=2, ref=now),
        make_info("MS-C-DESC", [fpe.C_DESC], 30, pid=3, ref=now),
        make_info("MS-D-UNKNOWN", [UNKNOWN], 30, pid=4, ref=now),
        make_info("MS-E-RANGE", [fpe.C_RANGE], 30, pid=5, ref=now),
        make_info("MS-F-NO-ERROR", (), 200, pid=6, status_updated_days=1, ref=now),   # not stuck yet
        make_info("MS-G-OLD-FIXED", [fpe.C_DESC], 150, pid=7, ref=now),
    ]


def _state():
    return {"MS-G-OLD-FIXED": {"last_fix_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
                               "attempts": {fpe.C_DESC: 1}}}


OLD_KEYS = {"at", "apply", "not_for_sale", "counts", "build_problems"}
APPLY_KEYS = {"archived", "archive_fbo_pending", "archive_failed", "imported", "import_failed"}
NEW_KEYS = {"date", "with_errors", "old_errors", "reported"}
DONE_RE = re.compile(r"^Done\. \d+ with Ozon errors", re.M)


def _today_choices():
    return {datetime.now().strftime("%Y-%m-%d"), (datetime.now() - timedelta(minutes=5)).strftime("%Y-%m-%d")}


def test_main_apply_history_counts_and_done_line(run):
    rc, fake, h, report, out = run(_main_infos(), ["--apply"], state=_state(),
                                   archive_result={"MS-B-OLD-UNKNOWN": "fbo"})
    assert rc == 0
    assert OLD_KEYS | APPLY_KEYS | NEW_KEYS | {"archived_old"} <= set(h)
    assert h["apply"] is True and h["not_for_sale"] == 7 and h["with_errors"] == 6
    assert h["old_errors"] == 2 and h["reported"] == 1
    assert h["archived"] == 2 and h["archive_fbo_pending"] == 1 and h["archive_failed"] == 0
    assert h["archived_old"] == 1          # B is only FBO-pending, not archived
    assert h["imported"] == 1 and h["import_failed"] == 0 and h["build_problems"] == 0
    assert h["date"] in _today_choices()
    assert h["counts"] == {
        f"archive_old:{fpe.C_WEIGHT}": 1, f"archive_old:{UNKNOWN}": 1, f"fix:{fpe.C_DESC}": 1,
        f"report:{UNKNOWN}": 1, f"archive:{fpe.C_RANGE}": 1, f"skip_old:{fpe.C_DESC}": 1,
    }
    assert sorted(fake.archive_calls[0]) == ["MS-A-OLD-WEIGHT", "MS-B-OLD-UNKNOWN", "MS-E-RANGE"]
    assert fake.import_calls == [["MS-C-DESC"]]

    assert "7 offer(s) not for sale, 6 with Ozon errors. Plan:" in out
    assert out[-1] == ("Done. 6 with Ozon errors (7 not for sale): archived 2 (1 older than 3 months), "
                       "re-imported 1, left for the owner 1.")
    assert DONE_RE.search(out[-1])

    d = by_oid(report["decisions"])
    assert d["MS-A-OLD-WEIGHT"]["old_error"] is True and d["MS-A-OLD-WEIGHT"]["age_days"] == 91
    assert d["MS-G-OLD-FIXED"]["action"] == "skip" and d["MS-G-OLD-FIXED"]["old_error"] is True
    assert "old_error" not in d["MS-C-DESC"] and "old_error" not in d["MS-E-RANGE"]

    state = json.loads(fpe.STATE.read_text(encoding="utf-8"))
    assert "MS-A-OLD-WEIGHT" not in state and "MS-C-DESC" in state   # archived dropped, fixed stamped


def test_main_archived_old_counts_only_successful_archives(run):
    rc, fake, h, _, out = run(_main_infos(), ["--apply"], state=_state(),
                              archive_result={"MS-A-OLD-WEIGHT": "failed", "MS-B-OLD-UNKNOWN": "fbo"})
    assert rc == 1                             # exit codes unchanged: a failed archive -> 1
    assert h["archived"] == 1 and h["archived_old"] == 0 and h["archive_failed"] == 1
    assert out[-1].startswith("Done. 6 with Ozon errors (7 not for sale): archived 1 (0 older than 3 months)")


def test_main_dry_run_never_writes_to_ozon(run):
    rc, fake, h, report, out = run(_main_infos(), [], state=_state(), allow_writes=False)
    assert rc == 0
    assert fake.archive_calls == [] and fake.import_calls == []
    assert OLD_KEYS | NEW_KEYS <= set(h)
    assert not (APPLY_KEYS | {"archived_old"}) & set(h)
    assert h["apply"] is False and h["with_errors"] == 6 and h["old_errors"] == 2 and h["reported"] == 1
    assert out[-1] == ("Done. 6 with Ozon errors (7 not for sale): dry run: would archive 3 "
                       "(2 older than 3 months), would re-import 1, left for the owner 1.")
    assert report["apply"] is False


def test_main_codes_older_than_3_months_only_age_rule(run):
    rc, fake, h, report, out = run(_main_infos(), ["--apply", "--codes", fpe.OLD_ERROR], state=_state())
    assert rc == 0
    assert sorted(fake.archive_calls[0]) == ["MS-A-OLD-WEIGHT", "MS-B-OLD-UNKNOWN"]
    assert fake.import_calls == []
    assert all(d.get("old_error") for d in report["decisions"])
    assert set(h["counts"]) == {f"archive_old:{fpe.C_WEIGHT}", f"archive_old:{UNKNOWN}", f"skip_old:{fpe.C_DESC}"}
    assert h["old_errors"] == 2 and h["archived_old"] == 2 and h["reported"] == 0
    assert h["with_errors"] == 6           # counted before the --codes filter
    assert DONE_RE.search(out[-1])


def test_main_only_limits_with_errors(run):
    rc, _, h, _, out = run(_main_infos(), ["--only", "MS-C-DESC", "--only", "MS-F-NO-ERROR"], state=_state(),
                           allow_writes=False)
    assert h["not_for_sale"] == 2 and h["with_errors"] == 1 and h["old_errors"] == 0
    assert out[-1].startswith("Done. 1 with Ozon errors (2 not for sale): dry run:")


def test_help_lists_older_than_3_months(capsys):
    with pytest.raises(SystemExit):
        fpe.main(["--help"])
    assert fpe.OLD_ERROR in capsys.readouterr().out
