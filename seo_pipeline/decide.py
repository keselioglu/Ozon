"""Status precedence and the export guard.

hold      -> changes = [] always (identity, article, variant, URL, colour or category conflict; unresolved pack
             count / unit). Nothing a model or an escalation says can lift it.
review    -> the affected fields are withheld; independent valid proposals are kept.
draft     -> at least one valid proposal and no unresolved issue.
no_change -> nothing to propose and nothing to review.
Every export goes through enforce(); an exporter never reads `changes` of a held result directly.
"""
import copy

STATUSES = ("hold", "review", "draft", "no_change")


def status_for(holds, reviews, changes):
    if holds:
        return "hold"
    if reviews:
        return "review"
    if changes:
        return "draft"
    return "no_change"


def enforce(result):
    """A copy of the result that obeys the precedence (hold -> no changes; withheld fields never in changes)."""
    r = copy.deepcopy(result)
    if r.get("status") == "hold":
        r["changes"] = []
        return r
    withheld = set(r.get("withheld_fields") or [])
    r["changes"] = [c for c in (r.get("changes") or []) if str(c.get("field_id")) not in withheld]
    if r.get("status") == "draft" and not r["changes"]:
        r["status"] = "no_change"
    return r


def export_changes(results):
    """Rows for a change-request preview file: only from enforce()d results."""
    rows = []
    for res in results:
        r = enforce(res)
        for c in r["changes"]:
            rows.append({"offer_id": r["offer_id"], "status": r["status"], "field_id": c["field_id"],
                         "before": c.get("before"), "value": c.get("value"),
                         "value_names": c.get("value_names"), "reason": c.get("reason"),
                         "evidence": " | ".join(c.get("evidence") or [])})
    return rows
