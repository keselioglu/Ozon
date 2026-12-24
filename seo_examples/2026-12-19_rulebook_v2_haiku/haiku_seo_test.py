"""Ozon SEO rulebook v2: the same 20 offers as Dev Manager #434, written by Claude Haiku 5.5 (effort low) via the API.

Read-only: nothing is sent to Ozon, no M&S / H&M page is opened. Every call is logged with ai_usage.record().
  python -I -X utf8 haiku_seo_test.py --count   # token count per product + expected cost (count_tokens, free)
  python -I -X utf8 haiku_seo_test.py --run     # the 20 calls (one retry when a house check fails)
"""
import json, os, re, sys, time, argparse, concurrent.futures as cf
REPO = r"C:\Git\mands-product-crawl"
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dotenv import load_dotenv
load_dotenv(os.path.join(REPO, ".env"))
import jiter_fallback  # noqa: F401  (Windows Smart App Control may block the jiter DLL, task #470)
import anthropic
import ai_usage, content_text
import haiku_ctx as hc

MODEL, EFFORT, JOB = "claude-haiku-5-5", "low", "seo_test"
DUMP = hc.DUMP
OUT_DIR = os.path.join(REPO, "seo_examples", "2026-12-19_rulebook_v2_haiku")

def dump(name):
    return open(os.path.join(DUMP, name), encoding="utf-8").read()

INSTRUCTIONS = """You write Ozon (Russian marketplace) SEO content proposals for one clothing product at a time, following the owner's rulebook below exactly as written. The rulebook has 8 sheets: Guide, Categories, Examples, Matrix, Copy, Queries, Translate, Fields. Guide, Fields, Translate, Examples and Categories are given in full here; for each product you also get that product type's Matrix, Copy and Queries rows, and the Ozon fields that are active for its type with their dictionary values.

Rules for this work:
1. Follow the rulebook. Use only facts in the product's `source_page_content` (the supplier page). The live Ozon fields are the current card, not evidence.
2. Status: Draft / Review / Hold, as the rulebook defines them, with the reason.
3. Ozon type check: is the current Ozon type right for this product? Say so; never change it.
4. Primary query: an exact phrase from the Queries rows, with its CSV row, popularity and order CVR exactly as listed. If no measured row fits, say so (csv_row 0).
5. Fields: 4180 title, 4191 annotation, 10097 colour name, 23078 features, 23171 hashtags, and every other active SEO field the rulebook covers. For each field give the action: "change" (new value proposed), "unchanged" (with the reason), "withheld" (uncertain, not proposed) or "hold" (drafted but the offer is on Hold). Dictionary fields: use only the ids and values listed for this type, copied exactly. Only fields listed as active for this type.
6. 4191 annotation: show the base text, the added paragraph, its position (Before/After/None) and the Copy option id if one was used. The final 4191 text must pass the house checks: 300-480 characters, Cyrillic only (no Latin letters), no brand or sub-brand names, no sizes or measurements, percentages only exactly as in the source page.
7. For every changed field: old value, new value, the evidence (which source text) and the rule applied.
8. Where the rulebook is unclear, contradicts itself or does not cover the case, do not guess silently: add a rulebook note.

Answer with the JSON object only."""

def schema():
    s = lambda: {"type": "string"}
    q = {"type": "object", "properties": {"query": s(), "csv_row": {"type": "integer"}, "popularity": {"type": "number"},
         "order_cvr": {"type": "number"}, "why": s()}, "required": ["query", "csv_row", "popularity", "order_cvr", "why"],
         "additionalProperties": False}
    sq = {"type": "object", "properties": {"query": s(), "csv_row": {"type": "integer"}, "popularity": {"type": "number"},
          "order_cvr": {"type": "number"}, "role": s()}, "required": ["query", "csv_row", "popularity", "order_cvr", "role"],
          "additionalProperties": False}
    val = {"type": "object", "properties": {"id": {"type": "integer"}, "value": s()}, "required": ["id", "value"],
           "additionalProperties": False}
    fld = {"type": "object", "properties": {"field_id": s(), "name": s(),
           "action": {"type": "string", "enum": ["change", "unchanged", "withheld", "hold"]},
           "old": s(), "new_text": s(), "values": {"type": "array", "items": val}, "evidence": s(), "rule_or_reason": s()},
           "required": ["field_id", "name", "action", "old", "new_text", "values", "evidence", "rule_or_reason"],
           "additionalProperties": False}
    note = {"type": "object", "properties": {"kind": {"type": "string", "enum": ["contradiction", "unclear", "missing"]},
            "ref": s(), "issue": s(), "suggest": s()}, "required": ["kind", "ref", "issue", "suggest"], "additionalProperties": False}
    return {"type": "object", "properties": {
        "status": {"type": "string", "enum": ["Draft", "Review", "Hold"]}, "status_reason": s(),
        "type_check": {"type": "object", "properties": {"verdict": {"type": "string", "enum": ["ok", "wrong", "unsure"]}, "note": s()},
                       "required": ["verdict", "note"], "additionalProperties": False},
        "category_key": s(), "primary_query": q, "supporting_queries": {"type": "array", "items": sq},
        "annotation": {"type": "object", "properties": {"base": s(), "base_origin": s(), "paragraph": s(),
                       "paragraph_position": {"type": "string", "enum": ["Before", "After", "None"]}, "copy_option_id": s(), "final": s()},
                       "required": ["base", "base_origin", "paragraph", "paragraph_position", "copy_option_id", "final"],
                       "additionalProperties": False},
        "fields": {"type": "array", "items": fld}, "flags": {"type": "array", "items": s()},
        "rulebook_notes": {"type": "array", "items": note}},
        "required": ["status", "status_reason", "type_check", "category_key", "primary_query", "supporting_queries",
                     "annotation", "fields", "flags", "rulebook_notes"], "additionalProperties": False}

SCHEMA = schema()

def system_blocks():
    rulebook = "\n\n".join(dump(f) for f in ("1_Guide.txt", "8_Fields.txt", "7_Translate.txt", "3_Examples.txt", "2_Categories.txt"))
    return [{"type": "text", "text": INSTRUCTIONS + "\n\n=== RULEBOOK (owner's Ozon_SEO_Rules.xlsx v2) ===\n\n" + rulebook,
             "cache_control": {"type": "ephemeral"}}]

def allowed_text(a):
    lines = [f'Ozon type: {a["type_ru"]} ({a["type_id"]}), category {a["description_category_id"]}', "Active fields:"]
    for fid, f in a["active_fields"].items():
        lines.append(f'- {fid} {f["name"]}' + (f' (dictionary, {"multi" if f["multi"] else "single"}'
                     + (f', max {f["max_values"]}' if f["max_values"] else "") + ")" if f["dictionary"] else " (text)"))
    lines.append("Dictionary values (id=value):")
    for fid, vals in a["dictionary_values"].items():
        lines.append(f'{fid}: ' + "; ".join(f'{v["id"]}={v["value"]}' for v in vals))
    return "\n".join(lines)

def user_text(p):
    c = hc.context(p)
    a = hc.allowed[p["allowed_fields_key"]]
    return ("=== PRODUCT ===\n" + json.dumps(p, ensure_ascii=False, indent=1) +
            f"\n\n=== MATRIX rows for the related rulebook types {', '.join(c['keys'])} ===\n" + c["matrix"] +
            "\n\n=== COPY options for those types ===\n" + c["copy"] +
            f"\n\n=== QUERIES rows that may fit ({c['n_queries']} rows: the types' own rows plus unassigned rows with the type word; highest popularity first) ===\n" + c["queries"] +
            "\n\n=== ACTIVE FIELDS AND DICTIONARY VALUES for this Ozon type ===\n" + allowed_text(a) +
            "\n\nWrite the proposal for this product.")

def client():
    return anthropic.Anthropic()

def count(cl):
    sysb = system_blocks()
    out = []
    for p in hc.prods:
        r = cl.messages.count_tokens(model=MODEL, system=sysb, messages=[{"role": "user", "content": user_text(p)}])
        out.append((p["case"], r.input_tokens))
    return out

def house_problems(p, d):
    """Hard checks a production script would retry on: 4191 validate, dictionary ids, active fields."""
    probs = []
    fin = (d.get("annotation") or {}).get("final") or ""
    f4191 = next((f for f in d.get("fields", []) if f.get("field_id") == "4191"), None)
    if fin and (f4191 is None or f4191.get("action") == "change"):
        try:
            content_text.validate(fin, source_text=json.dumps(p["source_page_content"], ensure_ascii=False))
        except ValueError as e:
            probs.append(f"4191 final text: {e}")
    a = hc.allowed[p["allowed_fields_key"]]
    for f in d.get("fields", []):
        fid = str(f.get("field_id"))
        if f.get("action") == "change" and fid not in a["active_fields"]:
            probs.append(f"field {fid} is not active for this type")
        vals = {v["id"]: v["value"] for v in a["dictionary_values"].get(fid, [])}
        for v in f.get("values") or []:
            if v.get("id") not in vals:
                probs.append(f"field {fid}: id {v.get('id')} is not in this type's dictionary")
            elif vals[v["id"]] != v.get("value"):
                probs.append(f"field {fid}: id {v['id']} is '{vals[v['id']]}', not '{v.get('value')}'")
    return probs

def call(cl, messages):
    t0 = time.time()
    r = cl.messages.create(model=MODEL, max_tokens=16000, system=system_blocks(), messages=messages,
                           output_config={"format": {"type": "json_schema", "schema": SCHEMA}, "effort": EFFORT})
    ai_usage.record(r, JOB)
    u = r.usage
    cost = ai_usage.cost_usd(MODEL, u.input_tokens, u.output_tokens, u.cache_read_input_tokens or 0, u.cache_creation_input_tokens or 0)
    info = {"in": u.input_tokens, "out": u.output_tokens, "cache_read": u.cache_read_input_tokens or 0,
            "cache_write": u.cache_creation_input_tokens or 0, "cost_usd": round(cost, 6), "seconds": round(time.time() - t0, 1),
            "stop_reason": r.stop_reason}
    text = next((b.text for b in r.content if b.type == "text"), None)
    return text, info

def one(cl, p):
    msgs = [{"role": "user", "content": user_text(p)}]
    attempts = []
    d = None
    for attempt in range(2):
        text, info = call(cl, msgs)
        try:
            d = json.loads(text)
        except (TypeError, ValueError) as e:
            info["problems"] = [f"no valid JSON: {e}"]
            attempts.append(info)
            if attempt == 0:
                continue
            break
        info["problems"] = house_problems(p, d)
        attempts.append(info)
        if not info["problems"] or attempt == 1:
            break
        msgs += [{"role": "assistant", "content": text},
                 {"role": "user", "content": "Your answer failed these house checks:\n- " + "\n- ".join(info["problems"]) +
                  "\nFix them and return the complete JSON again."}]
    return p["case"], d, attempts

def to_proposal(p, d, attempts):
    fields = {}
    for f in d.get("fields", []):
        e = {"name": f["name"], "action": f["action"], "old": f["old"]}
        if f.get("values"):
            e["values"] = f["values"]
        elif f.get("new_text"):
            e["new"] = f["new_text"]
        e["evidence"] = f["evidence"]
        e["rule" if f["action"] == "change" else "reason"] = f["rule_or_reason"]
        fields[str(f["field_id"])] = e
    ann = dict(d["annotation"]); ann["chars"] = len((ann.get("final") or "").strip())
    if not ann.get("copy_option_id") or ann["copy_option_id"].lower() in ("none", "null", "-"):
        ann["copy_option_id"] = None
    pq = dict(d["primary_query"]); pq["measured"] = bool(pq.get("csv_row"))
    if not pq.get("csv_row"):
        pq["csv_row"] = None
    return {"case": p["case"], "offer_id": p["offer_id"], "brand": p["brand"],
            "ozon_type": f'{p["ozon_type"]["type_ru"]} ({p["ozon_type"]["type_id"]})', "allowed_fields_key": p["allowed_fields_key"],
            "category_key": d["category_key"], "status": d["status"], "status_reason": d["status_reason"],
            "type_check": d["type_check"], "primary_query": pq, "supporting_queries": d["supporting_queries"],
            "annotation": ann, "fields": fields, "flags": d["flags"], "rulebook_notes": d["rulebook_notes"],
            "calls": attempts, "first_try_ok": not attempts[0].get("problems"),
            "final_ok": not attempts[-1].get("problems")}

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--count", action="store_true"); ap.add_argument("--run", action="store_true")
    a = ap.parse_args()
    cl = client()
    if a.count:
        c = count(cl)
        tot = sum(t for _, t in c)
        sys_tokens = cl.messages.count_tokens(model=MODEL, system=system_blocks(), messages=[{"role": "user", "content": "x"}]).input_tokens
        for case, t in c:
            print(case, t, "tokens", "(over 100K: long-prompt price!)" if t > 100_000 else "")
        # expected: first call writes the cached rulebook, the rest read it; ~5K output tokens each; one retry in 4
        per_user = tot - 20 * sys_tokens
        exp = (sys_tokens * 0.125 + 19 * sys_tokens * 0.01 + per_user * 0.10 + 20 * 5000 * 0.50) / 1e6
        print(f"rulebook (cached) {sys_tokens} tokens; products {per_user} tokens in all; max prompt {max(t for _, t in c)}")
        print(f"expected cost: about ${exp:.2f} for 20 calls, up to ${exp * 1.5:.2f} with retries")
        return
    if a.run:
        os.makedirs(OUT_DIR, exist_ok=True)
        prods = hc.prods
        results = {}
        t0 = time.time()
        case, d, att = one(cl, prods[0])          # first call alone: it writes the cache the others read
        results[case] = (d, att); print(case, att)
        with cf.ThreadPoolExecutor(4) as ex:
            for case, d, att in ex.map(lambda p: one(cl, p), prods[1:]):
                results[case] = (d, att); print(case, [(x["cost_usd"], x["out"], x["problems"]) for x in att])
        props = [to_proposal(p, *results[p["case"]]) for p in prods if results[p["case"]][0] is not None]
        calls = [x for p in prods for x in results[p["case"]][1]]
        doc = {"title": "Ozon SEO rulebook v2 test: the 20 offers of Dev Manager #434, written by Claude Haiku 5.5 (effort low) via the API",
               "date": "2026-12-19", "model": MODEL, "effort": EFFORT, "sent_to_ozon": False,
               "inputs": "the same products.json / allowed_values.json / rulebook as #434; per product: Guide, Fields, Translate, Examples, Categories (cached) + that type's Matrix, Copy, Queries rows",
               "run_seconds": round(time.time() - t0), "calls": len(calls),
               "cost_usd": round(sum(x["cost_usd"] for x in calls), 4),
               "tokens": {k: sum(x[k] for x in calls) for k in ("in", "out", "cache_read", "cache_write")},
               "proposals": props}
        json.dump(doc, open(os.path.join(OUT_DIR, "haiku_drafts.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("DONE", len(props), "proposals,", len(calls), "calls, $", doc["cost_usd"], doc["tokens"], doc["run_seconds"], "s")

if __name__ == "__main__":
    main()
