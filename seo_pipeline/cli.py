"""Command line for the SEO dry-run pipeline. Nothing here writes to Ozon.

  python -m seo_pipeline verify-data
  python -m seo_pipeline replay   [--offers F] [--out DIR] [--limit N] [--no-cache] [--xlsx F]   (offline, fake copy)
  python -m seo_pipeline estimate [--offers F] [--model M] [--products N]                       (offline, no call)
  python -m seo_pipeline trial --paid --cap USD [--model claude-haiku-5-5] [--limit 20] [--out DIR] [--xlsx F]
                               [--escalate-model M --escalate-cap USD]                          (paid dry run)
  python -m seo_pipeline benchmark --results DIR_OR_FILE                                        (scoring only)
  python -m seo_pipeline approve --offer-id X --base-file F --by NAME                           (a person's approval)
  python -m seo_pipeline observe [--offers F]                                                   (record live baseline)

A paid run needs BOTH --paid and --cap; the cap is checked before every call (worst case of that call).
Outputs go to <repo>/seo_state/runs/<time>/ (git-ignored): results.jsonl, summary.json, changes_preview.csv.
"""
import argparse
import csv
import json
import os
import sys
from datetime import datetime

from . import PIPELINE_VERSION, PROMPT_VERSION, benchmark, copygen, costs, decide, facts as F, lexicon
from . import pipeline as P, retrieval, state as S
from .data import QueryCatalog, Rules, SchemaSnapshot, kit_dir, load_baseline, load_offers

DEFAULT_MODEL = "claude-haiku-5-5"
EXPECTED_OUTPUT_TOKENS = 600     # assumption: JSON answer (~350 tokens) + low-effort thinking; see `estimate`
REPAIR_RATE = 0.3                # assumption for the expected case: 3 in 10 answers need the one repair retry


def _load(args):
    rules = Rules.load()
    catalog = QueryCatalog.load(rules)
    index = retrieval.QueryIndex(catalog)
    schema = SchemaSnapshot.load()
    offers = load_offers(path=getattr(args, "offers", None))
    if getattr(args, "limit", None):
        offers = offers[:args.limit]
    return rules, catalog, index, schema, offers


def _out_dir(args, kind):
    d = args.out or os.path.join(S.state_dir(), "runs", datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + kind)
    os.makedirs(d, exist_ok=True)
    S._write(os.path.join(d, ".keep.json"), {})          # makes sure the folder is git-ignored
    return d


def _write_outputs(out, results, ctx, catalog, kind, extra=None):
    with open(os.path.join(out, "results.jsonl"), "w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps(decide.enforce(r), ensure_ascii=False, default=str) + "\n")
    rows = decide.export_changes(results)
    with open(os.path.join(out, "changes_preview.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["offer_id", "status", "field_id", "before", "value", "value_names",
                                          "reason", "evidence"])
        w.writeheader()
        for row in rows:
            w.writerow({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
                        for k, v in row.items()})
    counts = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    summary = {"kind": kind, "at": datetime.now().isoformat(timespec="seconds"),
               "pipeline_version": PIPELINE_VERSION, "prompt_version": PROMPT_VERSION,
               "rules_version": ctx.rules.version, "rules_sha256": ctx.rules.fingerprint,
               "query_catalog": {"status": catalog.status, "rows": len(catalog.rows),
                                 "sha256": catalog.fingerprint, "problems": catalog.problems},
               "offers": len(results), "status_counts": counts, "changes_exported": len(rows),
               "usage": ctx.usage.summary(), "calls": ctx.usage.calls}
    summary.update(extra or {})
    S._write(os.path.join(out, "summary.json"), summary)
    return summary


def _print_table(results):
    print(f"{'case':4} {'status':9} {'chg':>3}  {'primary query':34} first open point")
    for r in results:
        first = (r.get("review") or [""])[0]
        print(f"{(r.get('case_id') or '')[:4]:4} {r['status']:9} {len(r['changes']):>3}  "
              f"{(r.get('primary_query') or '(' + r['search_status'] + ')')[:34]:34} {first[:90]}")


def cmd_verify_data(args):
    rules = Rules.load()
    print(f"rules: version {rules.version}, sha256 {rules.fingerprint}")
    catalog = QueryCatalog.load(rules)
    print(f"query catalog: {catalog.status}, {len(catalog.rows)} rows, sha256 {catalog.fingerprint}")
    for p in catalog.problems:
        print("  PROBLEM:", p)
    schema = SchemaSnapshot.load()
    offers = load_offers()
    missing = sorted({str(o.get("ozon_type_id")) for o in offers if schema.for_type(o.get("ozon_type_id")) is None})
    print(f"offers: {len(offers)}; schema snapshot types missing: {missing or 'none'}")
    conflicts = lexicon.lexicon_conflicts()
    print(f"lexicon conflicts: {conflicts or 'none'}")
    ok = catalog.complete and not catalog.problems and not conflicts
    print("Data OK" if ok else "Data: problems found")
    return 0 if ok else 1


def cmd_replay(args):
    rules, catalog, index, schema, offers = _load(args)
    ctx = P.Context(rules, index, schema, S.State(use_cache=not args.no_cache), copygen.FakeCopyClient())
    results = P.run(offers, ctx)
    out = _out_dir(args, "replay")
    facts_by_case = {o.get("case_id"): F.extract(o, rules) for o in offers}
    acc = benchmark.acceptance({r.get("case_id"): r for r in results}, index, rules, facts_by_case)
    summary = _write_outputs(out, results, ctx, catalog, "offline replay (simulated copy, no paid call)",
                             {"acceptance": acc})
    _print_table(results)
    print()
    for a in acc:
        print(f"  {'OK  ' if a['ok'] else ('n/a ' if a['ok'] is None else 'FAIL')} case {a['case']}: {a['check']} "
              f"-> {a['detail']}")
    u = summary["usage"]
    print(f"\nstatus: {summary['status_counts']}; changes exported: {summary['changes_exported']}")
    print(f"copy calls: {u['calls']} (simulated {u['simulated_calls']}, cached {u['cached_calls']}, paid "
          f"{u['paid_calls']}), repair retries {u['retries']}, cost $0 (offline)")
    if args.xlsx:
        write_xlsx(args.xlsx, results, summary)
        print("workbook:", args.xlsx)
    print("results:", out)
    return 0 if all(a["ok"] is not False for a in acc) else 1


def estimate_costs(offers, rules, index, model=DEFAULT_MODEL):
    """Offline cost estimate from the real prompts (built, not sent). Token counts are chars/2 (deliberately high)."""
    per = []
    p = costs.price(model)
    for o in offers:
        f = F.extract(o, rules)
        holds = [t for s, _, t in f.issues if s == "hold"]
        if holds:
            per.append({"offer_id": o["offer_id"], "case_id": o.get("case_id"), "eligible": False,
                        "reason": "hold: " + holds[0], "input_tokens": 0, "expected_usd": 0.0, "worst_usd": 0.0})
            continue
        tk = f.get("type_key") or f.get("live_type")
        search = retrieval.search(index, f, tk, rules)
        req = copygen.build_request(o, f, tk, rules, search)
        tin = costs.estimate_tokens(req["system"] + req["user"])
        exp = costs.cost(model, tin, EXPECTED_OUTPUT_TOKENS)
        rep = costs.cost(model, tin + EXPECTED_OUTPUT_TOKENS + 150, EXPECTED_OUTPUT_TOKENS)
        worst = 2 * costs.cost(model, tin + req["max_tokens"] + 150, req["max_tokens"])
        per.append({"offer_id": o["offer_id"], "case_id": o.get("case_id"), "eligible": True, "input_tokens": tin,
                    "expected_usd": exp + REPAIR_RATE * rep, "worst_usd": worst})
    elig = [x for x in per if x["eligible"]]
    tot_e = sum(x["expected_usd"] for x in per)
    tot_w = sum(x["worst_usd"] for x in per)
    return {"model": model, "price_per_mtok": p, "offers": len(per), "eligible": len(elig),
            "avg_input_tokens": round(sum(x["input_tokens"] for x in elig) / max(1, len(elig))),
            "expected_usd": tot_e, "worst_usd": tot_w,
            "expected_per_eligible_usd": tot_e / max(1, len(elig)), "worst_per_eligible_usd": tot_w / max(1, len(elig)),
            "assumptions": {"tokens": "characters / 2 (high for Russian JSON)",
                            "expected_output_tokens": EXPECTED_OUTPUT_TOKENS, "repair_rate": REPAIR_RATE,
                            "worst": "2 calls (one repair) at max_tokens each"},
            "per_offer": per}


def cmd_estimate(args):
    rules, catalog, index, schema, offers = _load(args)
    e = estimate_costs(offers, rules, index, args.model)
    for x in e["per_offer"]:
        print(f"{x['case_id'] or '':4} {x['offer_id'][:34]:34} "
              + (f"in ~{x['input_tokens']:>5} tok  expected ${x['expected_usd']:.5f}  worst ${x['worst_usd']:.5f}"
                 if x["eligible"] else f"no call ({x['reason'][:70]})"))
    print(f"\n{e['model']} at ${e['price_per_mtok'][0]}/${e['price_per_mtok'][1]} per MTok: {e['eligible']} of "
          f"{e['offers']} offers get one copy request (avg ~{e['avg_input_tokens']} input tokens)")
    print(f"this set: expected ${e['expected_usd']:.4f}, worst case ${e['worst_usd']:.4f}")
    n = args.products
    print(f"per {n} products (same mix): expected ${e['expected_per_eligible_usd'] * n * e['eligible'] / e['offers']:.2f},"
          f" worst ${e['worst_per_eligible_usd'] * n * e['eligible'] / e['offers']:.2f}")
    print("assumptions:", json.dumps(e["assumptions"]))
    return 0


def cmd_trial(args):
    if not args.paid:
        print("A paid dry run needs --paid (and --cap). Nothing was called.")
        return 2
    if not args.cap or args.cap <= 0:
        print("A paid dry run needs a positive --cap in USD. Nothing was called.")
        return 2
    if costs.price(args.model) is None:
        print(f"Model {args.model} has no known price; a capped run cannot use it. Nothing was called.")
        return 2
    rules, catalog, index, schema, offers = _load(args)
    est = estimate_costs(offers, rules, index, args.model)
    print(f"Expected cost: ${est['expected_usd']:.4f} (worst ${est['worst_usd']:.4f}) for {est['eligible']} copy "
          f"request(s) on {args.model}; cap ${args.cap:.2f}. Nothing is written to Ozon.")
    budget = costs.Budget(args.cap)
    client = copygen.AnthropicCopyClient(args.model, budget, effort="low")
    escalator = None
    if args.escalate_model:
        if not args.escalate_cap:
            print("--escalate-model needs --escalate-cap. Nothing was called.")
            return 2
        escalator = P.Escalator(client.client, args.escalate_model, costs.Budget(args.escalate_cap))
    ctx = P.Context(rules, index, schema, S.State(use_cache=not args.no_cache), client, escalator=escalator)
    results = P.run(offers, ctx)
    out = _out_dir(args, "trial")
    summary = _write_outputs(out, results, ctx, catalog, f"paid dry run ({args.model}, cap ${args.cap})",
                             {"estimate": {k: v for k, v in est.items() if k != "per_offer"},
                              "budget": {"cap": budget.cap, "spent_or_reserved": budget.spent,
                                         "unknown_cost_calls": budget.unknown_calls}})
    _print_table(results)
    u = summary["usage"]
    cost = "unknown" if u["cost_usd"] is None else f"${u['cost_usd']:.4f}"
    print(f"\nstatus: {summary['status_counts']}; paid calls {u['paid_calls']}, cached {u['cached_calls']}, "
          f"retries {u['retries']}, tokens in {u['input_tokens']} / out {u['output_tokens']}, cost {cost}")
    if args.xlsx:
        write_xlsx(args.xlsx, results, summary)
        print("workbook:", args.xlsx)
    print("results:", out)
    return 0


def _read_results(path):
    p = os.path.join(path, "results.jsonl") if os.path.isdir(path) else path
    with open(p, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def cmd_benchmark(args):
    results = _read_results(args.results)
    baseline = load_baseline()
    if not baseline:
        print("baseline.json not found in", kit_dir())
        return 1
    sc = benchmark.score(results, baseline)
    print(f"{'case':4} {'this':9} {'haiku':7} {'fable':7} {'primary (this run)':30} {'primary (fable)':30}")
    for x in sc["rows"]:
        print(f"{x['case_id'] or '':4} {x['status']:9} {x['haiku_status'] or '':7} {x['fable_status'] or '':7} "
              f"{(x['primary'] or '-')[:30]:30} {(x['fable_primary'] or '-')[:30]:30}")
    print(json.dumps(sc["summary"], ensure_ascii=False, indent=1))
    return 0


def cmd_approve(args):
    with open(args.base_file, encoding="utf-8") as f:
        base = f.read()
    from . import validate
    n = len(validate.normalize_4191(base))
    if not base.strip():
        print("empty base: nothing approved")
        return 1
    st = S.State()
    st.approve(args.offer_id, base, args.by)
    print(f"approved base for {args.offer_id} ({n} characters) by {args.by}")
    return 0


def cmd_observe(args):
    st = S.State()
    new = sum(1 for o in load_offers(path=args.offers) if st.observe(o["offer_id"], o.get("live_fields") or {}))
    print(f"baseline recorded for {new} offer(s) (existing baselines are never advanced)")
    return 0


def write_xlsx(path, results, summary):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Offers"
    head = ["case", "offer_id", "status", "changes", "primary query", "row", "popularity", "conversion %",
            "title preview", "description preview", "chars", "shade preview 10097", "open points (review / hold)"]
    ws.append(head)
    for r in results:
        m = r.get("primary_metrics") or {}
        pv = r.get("preview") or {}
        ws.append([r.get("case_id"), r["offer_id"], r["status"], len(r["changes"]),
                   r.get("primary_query") or f"({r['search_status']})", m.get("csv_row"), m.get("popularity"),
                   m.get("order_conversion_pct"), pv.get("title"), pv.get("description"),
                   len(pv.get("description") or "") or None, pv.get("shade_10097"),
                   "\n".join(r.get("review") or [])])
    ch = wb.create_sheet("Changes")
    ch.append(["offer_id", "status", "field_id", "before", "value", "value_names", "reason", "evidence"])
    for row in decide.export_changes(results):
        ch.append([json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v for v in row.values()])
    sm = wb.create_sheet("Run")
    for k in ("kind", "at", "pipeline_version", "prompt_version", "rules_version", "offers", "changes_exported"):
        sm.append([k, str(summary.get(k))])
    sm.append(["status_counts", json.dumps(summary.get("status_counts"))])
    for k, v in (summary.get("usage") or {}).items():
        sm.append([f"usage.{k}", v])
    for a in summary.get("acceptance") or []:
        sm.append([f"check case {a['case']}", f"{'OK' if a['ok'] else a['ok']}: {a['check']} -> {a['detail']}"])
    bold = Font(name="Arial", bold=True)
    for sheet in (ws, ch, sm):
        for row in sheet.iter_rows():
            for c in row:
                c.font = Font(name="Arial", bold=c.row == 1 and sheet is not sm)
                c.alignment = Alignment(wrap_text=True, vertical="top")
        sheet.freeze_panes = "A2" if sheet is not sm else None
    for c in ws[1] + ch[1]:
        c.font = bold
        c.fill = PatternFill("solid", fgColor="DDEBF7")
    widths = [5, 30, 9, 8, 30, 7, 10, 10, 45, 70, 6, 26, 80]
    for i, w in enumerate(widths):
        ws.column_dimensions[chr(65 + i)].width = w
    for i, w in enumerate([30, 9, 8, 30, 40, 30, 40, 50]):
        ch.column_dimensions[chr(65 + i)].width = w
    sm.column_dimensions["A"].width = 28
    sm.column_dimensions["B"].width = 100
    wb.save(path)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m seo_pipeline", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("verify-data")
    r = sub.add_parser("replay")
    r.add_argument("--offers")
    r.add_argument("--out")
    r.add_argument("--limit", type=int)
    r.add_argument("--no-cache", action="store_true")
    r.add_argument("--xlsx")
    e = sub.add_parser("estimate")
    e.add_argument("--offers")
    e.add_argument("--limit", type=int)
    e.add_argument("--model", default=DEFAULT_MODEL)
    e.add_argument("--products", type=int, default=1000)
    t = sub.add_parser("trial")
    t.add_argument("--paid", action="store_true")
    t.add_argument("--cap", type=float)
    t.add_argument("--model", default=DEFAULT_MODEL)
    t.add_argument("--offers")
    t.add_argument("--limit", type=int, default=20)
    t.add_argument("--out")
    t.add_argument("--no-cache", action="store_true")
    t.add_argument("--xlsx")
    t.add_argument("--escalate-model")
    t.add_argument("--escalate-cap", type=float)
    b = sub.add_parser("benchmark")
    b.add_argument("--results", required=True)
    a = sub.add_parser("approve")
    a.add_argument("--offer-id", required=True)
    a.add_argument("--base-file", required=True)
    a.add_argument("--by", required=True)
    o = sub.add_parser("observe")
    o.add_argument("--offers")
    args = ap.parse_args(argv)
    return {"verify-data": cmd_verify_data, "replay": cmd_replay, "estimate": cmd_estimate, "trial": cmd_trial,
            "benchmark": cmd_benchmark, "approve": cmd_approve, "observe": cmd_observe}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
