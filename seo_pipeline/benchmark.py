"""Score a run's results against the rulebook test's baseline.json (scoring only).

baseline.json holds what the earlier Haiku API test and the Fable agents reported for the same 20 offers. It is read
here and nowhere else: never by generation, retrieval or ranking. The score compares statuses, primary queries and
the fields each run proposed, plus the kit's fixed acceptance checks (the rejections it names per case).
"""
from collections import Counter

from . import retrieval, ru_text

# The kit's acceptance checks: case -> a query that must be rejected for that product (prompt section 6).
MUST_REJECT = {
    "02": "юбка миди женская",
    "07": "трусы мужские хлопок",
    "10": "пижама женская с шортами",
    "12": "топ с пайетками женский",
    "15": "блузка белая женская",
    "17": "трусы женские высокая посадка",
    "18": "носки мужские",
}
# case -> (query, csv_row) that must be selectable (primary or supporting) for that product
MUST_FIND = {
    "03": ("носки женские короткие", 762),
    "16": ("костюм для беременных", 2466),
}


def _primary_text(reported):
    return (reported or "").split(" (row")[0].strip() or None


def acceptance(results_by_case, index, rules, facts_by_case):
    """Fixed checks on the deterministic layer. -> list of {case, check, ok, detail}"""
    out = []
    for case, q in sorted(MUST_REJECT.items()):
        f = facts_by_case.get(case)
        if f is None:
            out.append({"case": case, "check": f"reject '{q}'", "ok": None, "detail": "case not in this run"})
            continue
        tk = f.get("type_key") or f.get("live_type")
        core, exact, reasons, _ = retrieval.evaluate(ru_text.tokens(q), f, tk, rules)
        out.append({"case": case, "check": f"reject '{q}'", "ok": bool(reasons),
                    "detail": "; ".join(reasons) or "accepted (wrong)"})
    for case, (q, row) in sorted(MUST_FIND.items()):
        res = results_by_case.get(case)
        if res is None:
            out.append({"case": case, "check": f"find '{q}' (row {row})", "ok": None, "detail": "case not in this run"})
            continue
        rows = [t["csv_row"] for t in res["history"]["primary_and_supporting_terms"]]
        cand_rows = [c["csv_row"] for c in res.get("candidates") or []]
        ok = row in rows
        out.append({"case": case, "check": f"find '{q}' (row {row})", "ok": ok,
                    "detail": ("selected" if ok else ("among candidates only" if row in cand_rows else "not found"))})
    return out


def score(results, baseline):
    """-> dict: per-case comparison and totals for this run vs the baseline's haiku / fable entries."""
    cases = {c["case_id"]: c for c in baseline.get("cases") or []}
    rows = []
    for r in results:
        b = cases.get(r.get("case_id")) or {}
        h, fa = b.get("haiku") or {}, b.get("fable") or {}
        fields = sorted({str(c["field_id"]) for c in r.get("changes") or []})
        rows.append({
            "case_id": r.get("case_id"), "offer_id": r["offer_id"], "status": r["status"],
            "haiku_status": h.get("status"), "fable_status": fa.get("status"),
            "primary": r.get("primary_query"),
            "haiku_primary": _primary_text(h.get("reported_primary_text")),
            "fable_primary": _primary_text(fa.get("reported_primary_text")),
            "fields": fields,
            "haiku_fields": sorted(h.get("proposed_change_fields") or []),
            "fable_fields": sorted(fa.get("proposed_change_fields") or []),
            "same_primary_as_fable": bool(r.get("primary_query")) and
                                     r.get("primary_query") == _primary_text(fa.get("reported_primary_text")),
            "changes_on_hold": len(r.get("changes") or []) if r["status"] == "hold" else 0,
        })
    status_counts = Counter(x["status"] for x in rows)
    field_counts = Counter(f for x in rows for f in x["fields"])
    summary = {
        "this_run": {"status_counts": dict(status_counts), "proposed_change_count": sum(len(x["fields"]) for x in rows),
                     "changes_on_hold": sum(x["changes_on_hold"] for x in rows), "field_counts": dict(field_counts)},
        "baseline": baseline.get("summary"),
        "same_primary_as_fable": sum(1 for x in rows if x["same_primary_as_fable"]),
    }
    return {"rows": rows, "summary": summary}
