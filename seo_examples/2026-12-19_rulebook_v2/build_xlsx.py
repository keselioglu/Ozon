"""
Ozon SEO rulebook v2 test (Dev Manager task #434): checks drafts.json and builds the Excel file.

    python seo_examples/2026-12-19_rulebook_v2/build_xlsx.py --check     checks only
    python seo_examples/2026-12-19_rulebook_v2/build_xlsx.py             checks, then writes the .xlsx

drafts.json holds the 20 proposals and the rulebook notes, written by hand by the Coder agent.
This script writes no proposal text: it reads drafts.json and the test inputs (products.json,
allowed_values.json, the rulebook workbook), checks them against each other and lays the
result out in the layout of the format reference (sheets Findings, 20 examples, Field by field).

Read-only: local files only, nothing is sent anywhere, no model is called.
Inputs: --inputs FOLDER (default: the owner's test folder in Temp); they are never changed.
"""
import argparse
import json
import re
import sys
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEFAULT_INPUTS = Path(r"C:\Users\Tugberk\AppData\Local\Temp\ozon_seo_agent_test")
OUT_NAME = "Ozon SEO content - 20 examples by agents 2026-12-19.xlsx"
RULEBOOK = "Ozon_SEO_Rules_v2.xlsx"

STATUSES = ("Draft", "Review", "Hold")
ACTIONS = ("change", "unchanged", "withheld", "hold")
TEXT_FIELDS = ("4180", "4191", "10097", "23171")
SEO_FIELDS = ["4180", "4191", "10097", "23078", "23171", "11254", "21837", "4501", "4495", "9168", "9437",
              "21531", "4596", "4613", "23077", "4309", "4496", "4389", "4300", "4619"]
LIST_FIELDS = ["4501", "4495", "9168", "9437", "21531", "4596", "4613", "23077", "4309", "4496", "4619", "23078"]
BRAND_IN_TITLE = {"M&S": "Marks & Spencer", "H&M": "H&M"}
CHANGED_TEXT = {"change": "yes", "unchanged": "no", "withheld": "withheld (uncertain)", "hold": "on hold (drafted, not to apply)"}


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read_rulebook(path):
    """-> (queries {phrase: [(csv_row, popularity, cvr)]}, copy_ids set, category_keys set)."""
    wb = load_workbook(path, read_only=True, data_only=True)
    queries, copy_ids, cat_keys = {}, set(), set()
    for row in wb["Queries"].iter_rows(values_only=True):
        if len(row) >= 7 and isinstance(row[3], str) and isinstance(row[4], (int, float)) and isinstance(row[6], (int, float)):
            queries.setdefault(row[3].strip(), []).append((int(row[6]), row[4], row[5]))
    for row in wb["Copy"].iter_rows(values_only=True):
        if len(row) >= 4 and isinstance(row[3], str) and re.fullmatch(r"T\d{3}-\d{2}", row[3].strip()):
            copy_ids.add(row[3].strip())
    for row in wb["Categories"].iter_rows(values_only=True):
        if len(row) >= 2 and isinstance(row[1], str) and re.fullmatch(r"T\d{3}", row[1].strip()):
            cat_keys.add(row[1].strip())
    wb.close()
    return queries, copy_ids, cat_keys


def live_value(product, fid):
    return (product["live_ozon_fields_now"].get(fid) or {}).get("value", "")


def sentences(text):
    return [s for s in re.split(r"(?<=[.!?…])\s+", text.strip()) if s]


def values_text(values):
    return "; ".join("%s [%s]" % (v["value"], v["id"]) for v in values)


def proposed_text(fid, entry):
    """What the sheet shows as the proposed content of one field."""
    if entry["action"] == "unchanged":
        return "unchanged"
    if "values" in entry:
        return values_text(entry["values"]) or "— (nothing proposed)"
    new = entry.get("new")
    return new if new else "— (nothing proposed)"


def check(doc, products, allowed, queries, copy_ids, cat_keys, validate):
    """-> (problems [str], info [str]). Never raises on a bad draft: every finding is a line."""
    problems, info = [], []
    props = doc.get("proposals") or []
    notes = doc.get("rulebook_notes") or []
    all_unchanged = doc.get("fields_unchanged_for_all") or {}
    if len(props) != 20 or len(products) != 20:
        problems.append("expected 20 proposals for 20 products, found %d / %d" % (len(props), len(products)))
    if [p.get("offer_id") for p in props] != [p["offer_id"] for p in products]:
        problems.append("proposals do not match the offer_ids of products.json, in order")
    note_ids = [n.get("id") for n in notes]
    if not notes:
        problems.append("rulebook_notes is empty")
    if len(set(note_ids)) != len(note_ids):
        problems.append("rulebook_notes has a repeated id")
    for n in notes:
        for key in ("id", "kind", "ref", "issue", "cases", "did", "suggest"):
            if not n.get(key):
                problems.append("note %s has no '%s'" % (n.get("id"), key))
    by_offer = {p["offer_id"]: p for p in products}
    unmeasured = []
    for pr in props:
        tag = "case %s %s" % (pr.get("case"), pr.get("offer_id"))
        product = by_offer.get(pr.get("offer_id"))
        if product is None:
            continue
        if pr.get("case") != product["case"] or pr.get("brand") != product["brand"]:
            problems.append("%s: case or brand differs from products.json" % tag)
        key = product["allowed_fields_key"]
        active = allowed[key]["active_fields"]
        dicts = {fid: {v["id"]: v["value"] for v in vals} for fid, vals in allowed[key]["dictionary_values"].items()}
        if pr.get("status") not in STATUSES or not pr.get("status_reason"):
            problems.append("%s: status must be Draft / Review / Hold with a reason" % tag)
        if not (pr.get("type_check") or {}).get("verdict"):
            problems.append("%s: no type check" % tag)
        if pr.get("category_key") not in cat_keys:
            problems.append("%s: category key %r is not on the Categories sheet" % (tag, pr.get("category_key")))
        for ref in set(re.findall(r"\bN\d{2}\b", json.dumps(pr, ensure_ascii=False))):
            if ref not in note_ids:
                problems.append("%s: refers to note %s, which does not exist" % (tag, ref))

        # queries: the exact phrase, CSV row, popularity and order CVR of the Queries sheet
        pq = pr.get("primary_query") or {}
        rows = [pq] + list(pr.get("supporting_queries") or [])
        for i, q in enumerate(rows):
            what = "primary query" if i == 0 else "supporting query"
            if i == 0 and not q.get("measured", True):
                if not q.get("full_search_failed") or q.get("csv_row") is not None or not q.get("why"):
                    problems.append("%s: an unmeasured primary query needs full_search_failed, no CSV row and a reason" % tag)
                unmeasured.append(pr["case"])
                continue
            hits = queries.get(q.get("query") or "", [])
            ok = any(r == q.get("csv_row") and p == q.get("popularity") and abs((c or 0) - (q.get("order_cvr") or 0)) < 5e-5
                     for r, p, c in hits)
            if not ok:
                problems.append("%s: %s %r (row %s, %s, %s) is not a row of the Queries sheet (found: %s)"
                                % (tag, what, q.get("query"), q.get("csv_row"), q.get("popularity"), q.get("order_cvr"), hits))

        # 4191 = base + at most one paragraph of 2-3 sentences, and the house validator
        a = pr.get("annotation") or {}
        base, para, pos = a.get("base") or "", a.get("paragraph"), a.get("paragraph_position")
        if para:
            if pos not in ("Before", "After"):
                problems.append("%s: paragraph position must be Before or After" % tag)
            expected = "\n\n".join([para, base] if pos == "Before" else [base, para])
            if "\n" in para or not 2 <= len(sentences(para)) <= 3:
                problems.append("%s: the paragraph must be one paragraph of 2-3 sentences (found %d)" % (tag, len(sentences(para))))
        else:
            expected = base
            if pos or a.get("copy_option_id"):
                problems.append("%s: position / Copy option given without a paragraph" % tag)
        if a.get("final") != expected or "\n" in base:
            problems.append("%s: final 4191 is not base + at most one paragraph" % tag)
        if a.get("copy_option_id") and a["copy_option_id"] not in copy_ids:
            problems.append("%s: Copy option %s is not on the Copy sheet" % (tag, a["copy_option_id"]))
        try:
            validate(a.get("final"), source_text=json.dumps(product["source_page_content"], ensure_ascii=False))
        except ValueError as e:
            problems.append("%s: 4191 fails content_text.validate: %s" % (tag, e))
        if not a.get("base_origin"):
            problems.append("%s: base_origin (how the base relates to the live text) is missing" % tag)

        # fields: only active ones, every active SEO field covered, ids from this type's dictionaries
        fields = pr.get("fields") or {}
        for fid in SEO_FIELDS:
            if fid in active and fid not in fields and fid not in all_unchanged:
                problems.append("%s: active field %s is not covered" % (tag, fid))
        for fid, e in fields.items():
            ftag = "%s field %s" % (tag, fid)
            if fid not in active:
                problems.append("%s: not active for %s" % (ftag, allowed[key]["type_ru"]))
                continue
            if e.get("action") not in ACTIONS:
                problems.append("%s: unknown action %r" % (ftag, e.get("action")))
            if e.get("old") != live_value(product, fid):
                problems.append("%s: 'old' is not the current Ozon value" % ftag)
            if e.get("action") == "unchanged":
                if not e.get("reason"):
                    problems.append("%s: unchanged without a reason" % ftag)
                continue
            if not e.get("evidence") or not e.get("rule"):
                problems.append("%s: needs evidence and the rule applied" % ftag)
            if e.get("action") == "hold" and pr.get("status") != "Hold":
                problems.append("%s: action 'hold' on an offer that is not on Hold" % ftag)
            if e.get("action") == "change" and pr.get("status") == "Hold":
                problems.append("%s: a change on an offer that is on Hold" % ftag)
            if active[fid]["dictionary"]:
                vals = e.get("values")
                if not isinstance(vals, list) or "new" in e:
                    problems.append("%s: a dictionary field takes 'values' (id + value)" % ftag)
                    continue
                if e["action"] == "change" and not vals:
                    problems.append("%s: a change without values" % ftag)
                for v in vals:
                    if dicts.get(fid, {}).get(v.get("id")) != v.get("value"):
                        problems.append("%s: value %r [%s] is not in allowed_values.json for this type" % (ftag, v.get("value"), v.get("id")))
                limit = active[fid]["max_values"] if active[fid]["multi"] else 1
                if limit and len(vals) > limit:
                    problems.append("%s: %d values, at most %d" % (ftag, len(vals), limit))
                if e["action"] == "change" and values_text(vals) and sorted(v["value"] for v in vals) == sorted(
                        x.strip() for x in (e.get("old") or "").split(";") if x.strip()):
                    problems.append("%s: marked as a change but equals the current value" % ftag)
            else:
                if "values" in e:
                    problems.append("%s: a text field takes 'new', not 'values'" % ftag)
                if e["action"] == "change" and (not e.get("new") or e["new"] == e.get("old")):
                    problems.append("%s: a change needs a new value that differs from the current one" % ftag)
        f4191 = fields.get("4191") or {}
        if f4191.get("action") == "unchanged" and a.get("final") != live_value(product, "4191"):
            problems.append("%s: 4191 marked unchanged but the final text differs from the live text" % tag)
        if f4191.get("action") != "unchanged" and (f4191.get("new") != a.get("final") or a.get("final") == live_value(product, "4191")):
            problems.append("%s: 4191 'new' must be the final text and differ from the live text" % tag)
        title = (fields.get("4180") or {}).get("new") or ""
        if title:
            art = str(product["source_page_content"].get("article") or "")
            if BRAND_IN_TITLE[product["brand"]] not in title or "#" in title or pr["offer_id"] in title or (art and art in title):
                problems.append("%s: title must carry the approved brand spelling and no offer id, article or hashtag" % tag)
            if not re.match(r"[А-ЯЁ]", title):
                problems.append("%s: title must start with the Russian type noun" % tag)
        tags = (fields.get("23171") or {}).get("new") or ""
        for t in tags.split():
            if not re.fullmatch(r"#[0-9A-Za-zА-Яа-яЁё_]{1,29}", t):
                problems.append("%s: hashtag %r breaks the format of Fields 23171" % (tag, t))
    info.append("%d proposals, %d rulebook notes" % (len(props), len(notes)))
    if unmeasured:
        info.append("no measured query fits case(s) %s: unmeasured phrase used, as Guide step 03 allows when the full search fails"
                    % ", ".join(unmeasured))
    return problems, info


# ---------------------------------------------------------------- Excel

GREY, RED, AMBER, GREEN, BLUE = "4A5568", "9B2C2C", "975A16", "276749", "2B6CB0"
LIGHT_RED, LIGHT_AMBER, LIGHT_GREEN = "FFF5F5", "FFFAF0", "F0FFF4"
THIN = Side(style="thin", color="CBD5E0")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def put(ws, row, col, value, bold=False, fill=None, header=False, valign="top"):
    c = ws.cell(row=row, column=col, value=value)
    c.font = Font(name="Arial", size=10 if header else 9, bold=bold or header, color="FFFFFF" if header else None)
    if fill:
        c.fill = PatternFill("solid", fgColor=fill)
    c.alignment = Alignment(wrap_text=True, vertical=valign)
    c.border = BORDER
    return c


def source_text(product):
    """Every source text of the product, as labelled lines."""
    s = product["source_page_content"]
    lines = []
    if "specs" in s:  # M&S page
        specs = dict(s.get("specs") or {})
        lines.append("Name: %s" % s.get("name", ""))
        lines.append("Colour: %s" % s.get("colour", ""))
        lines.append("Description (Ürün Açıklaması): %s" % (specs.pop("Ürün Açıklaması", None) or "— (not on the page)"))
        det = specs.pop("Ürün Detayı", None)
        lines.append("Details (Ürün Detayı): %s" % (" • ".join(det) if det else "— (not on the page)"))
        lines.append("Fabric (Kumaş İçeriği): %s" % (specs.pop("Kumaş İçeriği", None) or "— (not on the page)"))
        care = specs.pop("Bakım Talimatları", None)
        lines.append("Care (Bakım Talimatları): %s" % (" • ".join(care) if care else "— (not on the page)"))
        lines.append("Page specs: %s" % "; ".join("%s: %s" % kv for kv in specs.items()))
        lines.append("Page meta text: %s" % s.get("jsonld_description", ""))
        lines.append("Sizes on the page: %s" % ", ".join(x.strip() for x in s.get("sizes") or []))
        lines.append("Article: %s" % s.get("article", ""))
    else:  # H&M listing card + page facts
        listing, facts = s.get("listing") or {}, s.get("facts") or {}
        lines.append("Name: %s" % (listing.get("title") or "— (listing card empty in the inputs)"))
        lines.append("Colour: %s" % (facts.get("colour") or listing.get("colour") or ""))
        lines.append("Description: %s" % (facts.get("description") or "—"))
        lines.append("Composition: %s" % (" • ".join(facts.get("composition") or []) or "—"))
        lines.append("Care: %s" % (" • ".join(facts.get("care") or []) or "— (none in the page read)"))
        lines.append("Attributes: %s" % ("; ".join("%s: %s" % kv for kv in (facts.get("attributes") or {}).items()) or "—"))
        lines.append("Colours on the page: %s" % (", ".join(listing.get("swatches") or []) or "—"))
        lines.append("Sizes: %s" % (", ".join(listing.get("sizes") or []) or "—"))
        lines.append("H&M category: %s" % (listing.get("category") or "—"))
        lines.append("Article: %s; page read at %s" % (s.get("article", ""), s.get("read_at", "")))
    return "\n".join(lines)


def query_text(pr):
    pq = pr["primary_query"]
    if pq.get("measured", True):
        head = "%s  (CSV row %s · %s / %.1f%%)" % (pq["query"], pq["csv_row"], format(pq["popularity"], ","), pq["order_cvr"] * 100)
    else:
        head = "%s  (unmeasured: no row of the Queries sheet fits)" % pq["query"]
    lines = ["PRIMARY: " + head, pq["why"]]
    for q in pr.get("supporting_queries") or []:
        lines.append("• %s  (CSV row %s · %s / %.1f%%): %s"
                     % (q["query"], q["csv_row"], format(q["popularity"], ","), q["order_cvr"] * 100, q["role"]))
    lines.append("Supporting concepts: " + " · ".join(pr.get("supporting_concepts") or []))
    return "\n".join(lines)


def copy_text(pr):
    a = pr["annotation"]
    if not a.get("paragraph"):
        head = "No paragraph."
    elif a.get("copy_option_id"):
        head = "Paragraph %s the base: Copy option %s, adapted." % (a["paragraph_position"].lower(), a["copy_option_id"])
    else:
        head = "Paragraph %s the base: custom (no Copy option)." % a["paragraph_position"].lower()
    return "%s\n%s\n\nBase: %s" % (head, a.get("paragraph_note", ""), a.get("base_origin", ""))


def list_fields_now(product):
    live = product["live_ozon_fields_now"]
    lines = ["%s %s: %s" % (live[f]["name"], f, live[f]["value"]) for f in LIST_FIELDS if f in live]
    return "\n".join(lines) or "— (none filled)"


def list_fields_new(pr):
    lines = []
    for fid in LIST_FIELDS:
        e = pr["fields"].get(fid)
        if e and e["action"] != "unchanged":
            suffix = {"change": "", "withheld": "  (WITHHELD)", "hold": "  (ON HOLD)"}[e["action"]]
            lines.append("%s %s: %s%s" % (e["name"], fid, proposed_text(fid, e), suffix))
    return "\n".join(lines) or "— (no list field proposed)"


def shown(pr, fid):
    """Proposed content of a text field for the '20 examples' sheet."""
    e = pr["fields"][fid]
    text = proposed_text(fid, e)
    if e["action"] == "withheld":
        return "WITHHELD. " + (("Suggested, not sent: " + text) if e.get("new") else "Nothing proposed.")
    if e["action"] == "hold":
        return "ON HOLD (draft, not to apply):\n" + text if e.get("new") else "ON HOLD: unchanged until the conflict is resolved."
    return text


def why_text(pr):
    lines = []
    for fid, e in pr["fields"].items():
        if e["action"] == "unchanged":
            continue
        lines.append("• %s %s [%s]: %s Evidence: %s" % (fid, e["name"], CHANGED_TEXT[e["action"]], e["rule"] + ".", e["evidence"]))
    kept = ["%s %s: %s" % (fid, e["name"], e["reason"]) for fid, e in pr["fields"].items() if e["action"] == "unchanged"]
    if kept:
        lines.append("Unchanged: " + " | ".join(kept))
    return "\n".join(lines)


def findings_rows(doc, products):
    props, notes = doc["proposals"], doc["rulebook_notes"]
    count = {s: [p["case"] for p in props if p["status"] == s] for s in STATUSES}
    lens = [p["annotation"]["chars"] for p in props]
    changed = [p for p in props if p["fields"]["4191"]["action"] != "unchanged"]
    with_para = [p for p in props if p["annotation"].get("paragraph")]
    copy_used = [p for p in with_para if p["annotation"].get("copy_option_id")]
    measured = [p for p in props if p["primary_query"].get("measured", True)]
    filled = {
        "status_counts": "; ".join("%s %d (%s)" % (s, len(count[s]), ", ".join(count[s])) for s in STATUSES),
        "annotation_counts": "%d rewritten or edited, %d left as they are" % (len(changed), len(props) - len(changed)),
        "chars_range": "%d-%d" % (min(lens), max(lens)),
        "paragraph_counts": "%d of 20 texts get one (%d custom, %d adapted from the Copy sheet), %d get none"
                            % (len(with_para), len(with_para) - len(copy_used), len(copy_used), len(props) - len(with_para)),
        "query_counts": "%d are rows of the Queries sheet, %d has no fitting row" % (len(measured), len(props) - len(measured)),
        "note_count": str(len(notes)),
    }
    rows = [(t, d.format(**filled)) for t, d in doc["findings"]]
    for n in notes:
        cases = ", ".join(n["cases"])
        rows.append(("%s · %s\n%s" % (n["id"], n["kind"], n["ref"]),
                     "%s\nCases: %s\nWhat I did: %s\nSuggested: %s" % (n["issue"], cases, n["did"], n["suggest"])))
    return rows


def build(doc, products, out):
    by_offer = {p["offer_id"]: p for p in products}
    wb = Workbook()

    ws = wb.active
    ws.title = "Findings"
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 38, 120
    put(ws, 1, 1, "Finding", header=True)
    put(ws, 1, 2, "Detail", header=True)
    for r, (title, detail) in enumerate(findings_rows(doc, products), start=2):
        put(ws, r, 1, title, bold=True)
        put(ws, r, 2, detail)

    ws = wb.create_sheet("20 examples")
    heads = [("#", GREY, 4), ("Brand", GREY, 7), ("Offer ID (one size of the colour)", GREY, 22), ("Ozon type and type check", GREY, 16),
             ("Status (Draft / Review / Hold) and why", GREY, 34),
             ("CURRENT title (4180)", RED, 30), ("CURRENT annotation (4191)", RED, 55), ("CURRENT colour name (10097)", RED, 13),
             ("CURRENT hashtags (23171)", RED, 22), ("CURRENT list fields", RED, 22),
             ("SOURCE page: every product text", AMBER, 70), ("Source URL", AMBER, 22),
             ("NEW title (4180)", GREEN, 32), ("NEW annotation (4191)", GREEN, 60), ("NEW colour name (10097)", GREEN, 16),
             ("NEW hashtags (23171)", GREEN, 18), ("NEW list fields [Ozon value id]", GREEN, 32),
             ("Search query used (CSV row · popularity / order CVR)", BLUE, 44), ("Paragraph and Copy block (rules sheet)", BLUE, 40),
             ("What changed and why (rule, evidence)", BLUE, 70), ("Flags for you", BLUE, 44),
             ("EN meaning: new title", BLUE, 28), ("EN meaning: new annotation", BLUE, 50), ("Annotation characters (now -> new)", BLUE, 11)]
    for c, (text, fill, width) in enumerate(heads, start=1):
        put(ws, 1, c, text, header=True, fill=fill, valign="center")
        ws.column_dimensions[ws.cell(row=1, column=c).column_letter].width = width
    ws.row_dimensions[1].height = 42
    ws.freeze_panes = "D2"
    for r, pr in enumerate(doc["proposals"], start=2):
        p = by_offer[pr["offer_id"]]
        a = pr["annotation"]
        now = live_value(p, "4191")
        cells = [
            (str(int(pr["case"])), None, False), (pr["brand"], None, False), (pr["offer_id"], None, True),
            ("%s\nType check: %s. %s" % (pr["ozon_type"], pr["type_check"]["verdict"], pr["type_check"]["note"]), None, False),
            ("%s\n%s" % (pr["status"].upper(), pr["status_reason"]), None, False),
            (live_value(p, "4180"), LIGHT_RED, False), (now, LIGHT_RED, False), (live_value(p, "10097") or "— (empty)", LIGHT_RED, False),
            (live_value(p, "23171"), LIGHT_RED, False), (list_fields_now(p), LIGHT_RED, False),
            (source_text(p), LIGHT_AMBER, False), (p["source_url"], LIGHT_AMBER, False),
            (shown(pr, "4180"), LIGHT_GREEN, True),
            (shown(pr, "4191") if pr["fields"]["4191"]["action"] != "unchanged" else "unchanged (the live text stays)", LIGHT_GREEN, False),
            (shown(pr, "10097"), LIGHT_GREEN, False), (shown(pr, "23171"), LIGHT_GREEN, False), (list_fields_new(pr), LIGHT_GREEN, False),
            (query_text(pr), None, False), (copy_text(pr), None, False), (why_text(pr), None, False),
            ("\n".join("• " + f for f in pr.get("flags") or []), None, False),
            (pr.get("en_title", ""), None, False), (pr.get("en_annotation", ""), None, False),
            ("%d -> %d" % (len(now), a["chars"]), None, False),
        ]
        for c, (value, fill, bold) in enumerate(cells, start=1):
            put(ws, r, c, value, bold=bold, fill=fill)
        ws.row_dimensions[r].height = 330

    ws = wb.create_sheet("Field by field")
    heads = [("Offer ID", 24), ("Field ID", 9), ("Field", 20), ("Current Ozon content", 55), ("Source content (evidence)", 55),
             ("Proposed content", 55), ("Changed?", 14), ("Rule applied / reason", 55)]
    for c, (text, width) in enumerate(heads, start=1):
        put(ws, 1, c, text, header=True)
        ws.column_dimensions[ws.cell(row=1, column=c).column_letter].width = width
    ws.freeze_panes = "A2"
    r = 2
    for pr in doc["proposals"]:
        p = by_offer[pr["offer_id"]]
        a = pr["annotation"]
        pq = pr["primary_query"]
        rows = [("—", "Status", "(the whole card: see the fields below)", source_text(p),
                 "%s: %s" % (pr["status"], pr["status_reason"]), "", "Guide 01 / 08"),
                ("—", "Primary query", "", pq["why"], query_text(pr).split("\n")[0].replace("PRIMARY: ", ""), "", "Guide 03 / 04")]
        for fid, e in pr["fields"].items():
            rows.append((fid, e["name"], e["old"] or "— (empty)", e.get("evidence", ""), proposed_text(fid, e),
                         CHANGED_TEXT[e["action"]], e.get("rule") or e.get("reason", "")))
            if fid == "4191":
                rows.append(("4191", "Аннотация: base text", "", a["base_origin"], a["base"], "", "Guide 06: the approved translation is the base"))
                rows.append(("4191", "Аннотация: added paragraph", "", a.get("paragraph_note", ""),
                             a["paragraph"] or "— (no paragraph)", "",
                             ("Position: %s the base. %s" % (a["paragraph_position"].lower(),
                              "Copy option %s, adapted" % a["copy_option_id"] if a.get("copy_option_id") else "Custom, no Copy option"))
                             if a.get("paragraph") else "Guide 06: zero or one paragraph"))
        for fid, reason in (doc.get("fields_unchanged_for_all") or {}).items():
            name = (allowed_name(p, fid))
            rows.append((fid, name, live_value(p, fid) or "— (empty)", "", "unchanged", "no", reason))
        for fid, name, cur, src, new, changed, rule in rows:
            for c, value in enumerate((pr["offer_id"], fid, name, cur, src, new, changed, rule), start=1):
                fill = LIGHT_GREEN if c == 6 and changed == "yes" else None
                put(ws, r, c, value, bold=(c == 1 and fid == "—"), fill=fill)
            r += 1
    wb.save(out)
    return out


_ACTIVE_NAMES = {}


def allowed_name(product, fid):
    return _ACTIVE_NAMES.get((product["allowed_fields_key"], fid), "")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check drafts.json and build the Excel file of the 20 examples.")
    ap.add_argument("--inputs", default=str(DEFAULT_INPUTS), help="folder with products.json, allowed_values.json and the rulebook")
    ap.add_argument("--drafts", default=str(HERE / "drafts.json"))
    ap.add_argument("--out", default=str(HERE / OUT_NAME))
    ap.add_argument("--check", action="store_true", help="run the checks only, write nothing")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    inputs = Path(args.inputs)
    needed = [inputs / "products.json", inputs / "allowed_values.json", inputs / RULEBOOK, Path(args.drafts)]
    missing = [str(p) for p in needed if not p.is_file()]
    if missing:
        print("BLOCKED: file(s) not found: " + "; ".join(missing))
        return 2
    sys.path.insert(0, str(REPO))
    import content_text  # the repo's own 4191 validator; validate() calls no model

    doc = load_json(args.drafts)
    products = load_json(inputs / "products.json")
    allowed = load_json(inputs / "allowed_values.json")
    for key, block in allowed.items():
        for fid, meta in block["active_fields"].items():
            _ACTIVE_NAMES[(key, fid)] = meta["name"]
    queries, copy_ids, cat_keys = read_rulebook(inputs / RULEBOOK)
    problems, info = check(doc, products, allowed, queries, copy_ids, cat_keys, content_text.validate)
    for line in info:
        print(line)
    for line in problems:
        print("PROBLEM: " + line)
    if problems:
        print("Checks: %d problem(s). Nothing written." % len(problems))
        return 1
    lens = [p["annotation"]["chars"] for p in doc["proposals"]]
    print("Checks OK: 20 annotations pass content_text.validate (%d-%d characters), every dictionary id and field is allowed "
          "for its type, every cited query row and Copy option exists." % (min(lens), max(lens)))
    if args.check:
        return 0
    out = build(doc, products, args.out)
    print("Wrote %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
