"""Excel: the 20 offers of #434, agents (Fable, Dev Manager) vs Claude Haiku 5.5 low (API). Read-only inputs.
  python -I -X utf8 build_compare_xlsx.py <agents drafts.json> <haiku_drafts.json> <review.json> <out.xlsx>
"""
import json, os, sys, collections
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
PACK = r"C:\Users\Tugberk\AppData\Local\Temp\ozon_seo_agent_test"
ag_doc = json.load(open(sys.argv[1], encoding="utf-8"))
hk_doc = json.load(open(sys.argv[2], encoding="utf-8"))
review = json.load(open(sys.argv[3], encoding="utf-8"))
OUT = sys.argv[4]
prods = {p["case"]: p for p in json.load(open(os.path.join(PACK, "products.json"), encoding="utf-8"))}
AG = {p["case"]: p for p in ag_doc["proposals"]}
HK = {p["case"]: p for p in hk_doc["proposals"]}
CASES = sorted(prods)

F = Font(name="Arial", size=10); FB = Font(name="Arial", size=10, bold=True); FT = Font(name="Arial", size=14, bold=True)
HEAD = PatternFill("solid", fgColor="DDE6F0"); WARN = PatternFill("solid", fgColor="FCE4D6"); OK = PatternFill("solid", fgColor="E2EFDA")
WRAP = Alignment(wrap_text=True, vertical="top"); THIN = Side(style="thin", color="BFBFBF"); BOX = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)

def table(ws, r0, head, rows, widths=None, fills=None):
    for j, h in enumerate(head, 1):
        c = ws.cell(r0, j, h); c.font = FB; c.fill = HEAD; c.alignment = WRAP; c.border = BOX
    for i, row in enumerate(rows, 1):
        for j, v in enumerate(row, 1):
            c = ws.cell(r0 + i, j, v); c.font = F; c.alignment = WRAP; c.border = BOX
            if fills and fills.get((i - 1, j - 1)):
                c.fill = fills[(i - 1, j - 1)]
    if widths:
        for j, w in enumerate(widths, 1):
            ws.column_dimensions[ws.cell(1, j).column_letter].width = w
    return r0 + len(rows) + 2

def qtxt(q):
    if not q or not q.get("query"):
        return ""
    row = q.get("csv_row")
    return f'{q["query"]} (row {row}, popularity {q.get("popularity")}, CVR {q.get("order_cvr")})' if row else f'{q["query"]} (no measured row)'

def fval(f):
    if not f:
        return ""
    if f.get("values"):
        return "; ".join(f'{v["value"]} ({v["id"]})' for v in f["values"])
    return f.get("new") or ""

def ftext(f):
    if not f:
        return "(not mentioned)"
    a = f.get("action")
    v = fval(f)
    return f"{a}: {v}" if v and a != "unchanged" else a or ""

def live(case, fid):
    return ((prods[case]["live_ozon_fields_now"].get(fid) or {}).get("value")) or ""

def final(p):
    a = p.get("annotation") or {}
    f = (p.get("fields") or {}).get("4191") or {}
    if f.get("action") == "change":
        return f'{a.get("final") or f.get("new") or ""}\n[{a.get("chars")} characters; Copy option {a.get("copy_option_id") or "none"}]'
    return f'({f.get("action") or "not mentioned"}) {f.get("reason") or ""}'

def title(p):
    f = (p.get("fields") or {}).get("4180") or {}
    return f.get("new") if f.get("action") == "change" else f'({f.get("action") or "not mentioned"}) {f.get("reason") or ""}'

wb = Workbook()
# ---- Summary
ws = wb.active; ws.title = "Summary"
ws["A1"] = "Ozon SEO rulebook v2: the same 20 offers, agents (Fable) vs Claude Haiku 5.5 (API)"; ws["A1"].font = FT
ws.column_dimensions["A"].width = 34; ws.column_dimensions["B"].width = 120
r = 3
for k, v in review["summary"]:
    a = ws.cell(r, 1, k); a.font = FB; a.alignment = WRAP
    b = ws.cell(r, 2, v); b.font = F; b.alignment = WRAP
    r += 1
r += 1
ws.cell(r, 1, "Haiku vs agents, case by case").font = FB; r += 1
rows, fills = [], {}
for i, c in enumerate(CASES):
    a, h = AG[c], HK.get(c, {})
    same = a["status"] == h.get("status")
    rows.append([c, prods[c]["offer_id"], f'{a["status"]} / {h.get("status")}', review["cases"].get(c, "")])
    fills[(i, 2)] = OK if same else WARN
r = table(ws, r, ["Case", "Offer ID", "Status: agents / Haiku", "What Haiku did (my review)"], rows, fills=fills)
for col, w in zip("ABCD", (34, 30, 22, 110)):
    ws.column_dimensions[col].width = max(ws.column_dimensions[col].width or 0, w)

# ---- Side by side
ws = wb.create_sheet("Side by side")
head = ["Case", "Offer ID", "Ozon type", "Source page text (all we have)", "Status: agents", "Status: Haiku", "Type check: agents",
        "Type check: Haiku", "Primary query: agents", "Primary query: Haiku", "4180 title now", "4180 title: agents", "4180 title: Haiku",
        "4191 now", "4191: agents", "4191: Haiku", "Haiku house checks", "Haiku cost ($)"]
rows, fills = [], {}
for i, c in enumerate(CASES):
    p, a, h = prods[c], AG[c], HK.get(c, {})
    calls = h.get("calls") or []
    chk = "passed first try" if h.get("first_try_ok") else ("passed after 1 retry" if h.get("final_ok") else
          "FAILED: " + "; ".join(calls[-1].get("problems") or []) if calls else "no answer")
    rows.append([c, p["offer_id"], p["ozon_type"]["type_ru"], json.dumps(p["source_page_content"], ensure_ascii=False, indent=1),
                 f'{a["status"]}: {a["status_reason"]}', f'{h.get("status")}: {h.get("status_reason")}',
                 f'{a["type_check"]["verdict"]}: {a["type_check"]["note"]}', f'{(h.get("type_check") or {}).get("verdict")}: {(h.get("type_check") or {}).get("note")}',
                 qtxt(a.get("primary_query")), qtxt(h.get("primary_query")), live(c, "4180"), title(a), title(h) if h else "",
                 live(c, "4191"), final(a), final(h) if h else "", chk, round(sum(x["cost_usd"] for x in calls), 4)])
    fills[(i, 5)] = OK if a["status"] == h.get("status") else WARN
    fills[(i, 16)] = OK if h.get("final_ok") else WARN
table(ws, 1, head, rows, widths=[6, 26, 14, 60, 45, 45, 35, 35, 35, 35, 35, 40, 40, 55, 55, 55, 30, 10], fills=fills)
ws.freeze_panes = "C2"

# ---- Field by field
ws = wb.create_sheet("Field by field")
head = ["Case", "Offer ID", "Field", "Name", "Now on Ozon", "Agents", "Haiku", "Same?", "Haiku evidence", "Haiku rule / reason"]
rows, fills = [], {}
for c in CASES:
    a, h = AG[c]["fields"], (HK.get(c) or {}).get("fields") or {}
    for fid in sorted(set(a) | set(h), key=lambda x: int(x) if x.isdigit() else 0):
        fa, fh = a.get(fid), h.get(fid)
        name = (fa or fh or {}).get("name") or ""
        same = bool(fa and fh and fa.get("action") == fh.get("action") and fval(fa) == fval(fh))
        rows.append([c, prods[c]["offer_id"], fid, name, live(c, fid), ftext(fa), ftext(fh), "same" if same else "differs",
                     (fh or {}).get("evidence") or "", (fh or {}).get("rule") or (fh or {}).get("reason") or ""])
        fills[(len(rows) - 1, 7)] = OK if same else WARN
table(ws, 1, head, rows, widths=[6, 26, 8, 22, 40, 45, 45, 9, 40, 45], fills=fills)
ws.freeze_panes = "E2"

# ---- Haiku rulebook notes
ws = wb.create_sheet("Haiku rulebook notes")
rows = [[c, n["kind"], n["ref"], n["issue"], n["suggest"]] for c in CASES for n in (HK.get(c) or {}).get("rulebook_notes") or []]
table(ws, 1, ["Case", "Kind", "Rulebook ref", "Issue", "Suggested fix"], rows, widths=[6, 14, 22, 80, 60])

# ---- Calls
ws = wb.create_sheet("Haiku calls")
rows = []
for c in CASES:
    for k, x in enumerate((HK.get(c) or {}).get("calls") or [], 1):
        rows.append([c, k, x["in"], x["cache_read"], x["cache_write"], x["out"], x["cost_usd"], x["seconds"], x["stop_reason"],
                     "; ".join(x.get("problems") or []) or "ok"])
tot = [hk_doc["tokens"][k] for k in ("in", "cache_read", "cache_write", "out")]
rows.append(["All", len(rows), *tot, hk_doc["cost_usd"], hk_doc["run_seconds"], "", "wall-clock seconds of the run"])
table(ws, 1, ["Case", "Call", "Input tokens", "Cache read", "Cache write", "Output tokens", "Cost ($)", "Seconds", "Stop", "House check problems"],
      rows, widths=[6, 6, 12, 12, 12, 12, 10, 9, 10, 80])
wb.save(OUT)
print("saved", OUT)
