"""
Daily lookalike colour merge on Ozon, photo-checked (task #407, owner 2026-12-15).

Single-colour Ozon product pages whose product is the same design as another single-colour page (same garment
in another colour, sold under a different source article) are put on ONE page, so the colours show as tiles.
Proven by hand 2026-12-15 (merge_colour_pages_log.jsonl, rollout "lookalike test"): T41004007J black onto
mands-T43004007J, T07005251 navy onto mands-T07005250.

Each run:
  0. Checks earlier days' merges (lookalike_merge_log.jsonl, action "merged", not yet checked): if Ozon put a
     NEW ERROR-level error on a moved offer (e.g. SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT) or split it off the
     page (8292 rewritten to "<key>_<offer_id>", or a model_id other than the target page's), its old 8292 is
     re-imported (with --apply) and the pair is marked rejected in the verdict cache. Else "verified".
  1. Candidates: pages (model_id, else the 8292 key) whose offers all have ONE colour (10096) and at least one
     offer for sale. Pairs: same brand, description_category_id, type_id and normalised name (colour words
     removed), different source article (M&S T-code / H&M 7-digit product), different colour (else distinct
     10097). Never: mixed offer_id families (MS-/SML-/MAR-/...), old (< 2026-08-01) with new M&S listings, any
     offer with an ERROR-level error (SPU duplicate included), a non-unique aspect tuple on the merged page.
  2. Photo check (Claude vision, ANTHROPIC_API_KEY, model LOOKALIKE_MODEL default claude-haiku-5-5, effort low): the main
     image + 1 more of both pages; merge only on same_design true with confidence "high". Every verdict is
     cached in lookalike_verdicts.json (pair -> verdict, reason, model, date): a pair is judged once.
  3. Merge (--apply): the smaller page's offers get the bigger page's 8292, nothing else
     (fix_product_errors.build_item + fix_variant_conflicts.make_item / submit; old_price only when > price;
     asserted that only 8292 differs). At most MAX_PAGES (30) pages a day and UPDATE_SHARE (20%) of the
     remaining daily_update quota. Every offer is logged with its before value (undo = re-import it).

Dry run by default (reads Ozon, judges photos, sends nothing to Ozon). Last line:
  Done. Lookalike merge YYYY-MM-DD: candidates N pair(s), judged J (yes Y, no X), merged M page(s) (K offer(s)),
  refused R, reverted V.
`--judge-fixtures` judges the 8 hand-checked pairs (lookalike_fixtures.json) and prints verdict vs expected.
Note: merge_colour_pages.py (the colour-merge rollout) must skip offers in lookalike_merge_log.jsonl.
"""
import argparse
import base64
import json
import math
import os
import re
import sys
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (ValueError, OSError):
        pass

TASK = "#407"
ATTR_COLOUR = 10096
ATTR_COLOUR_NAME = 10097
ATTR_MERGE = 8292
MAX_PAGES = 30
UPDATE_SHARE = 0.20
MAX_JUDGE = 80                       # new photo verdicts a run (Claude calls)
OLD_MS_BEFORE = "2026-08-01"
DEFAULT_MODEL = "claude-haiku-5-5"   # owner 2026-12-18: Haiku for cost (Sonnet was $2.75/day)
EFFORT = "low"                       # thinking counts against max_tokens; low keeps the short JSON answer whole
ERROR_LEVEL = "ERROR_LEVEL_ERROR"

HERE = Path(__file__).resolve().parent
LOG = HERE / "lookalike_merge_log.jsonl"
VERDICTS = HERE / "lookalike_verdicts.json"
HISTORY = HERE / "lookalike_merge_history.jsonl"
FIXTURES = HERE / "lookalike_fixtures.json"

_MS_ART = re.compile(r"(T\d{5,9}[A-Z]{0,2})")
_HM_ART = re.compile(r"(\d{7})(\d{3})")


# ---------- pure helpers ----------

def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def family(offer_id):
    """Offer_id family: the part before the first '-' (MS, SML, MAR, HM, ...), upper case."""
    return (offer_id or "").split("-", 1)[0].upper()


def brand(offer_id):
    from daily_plan import brand_for_offer_id
    return brand_for_offer_id(offer_id)


def source_article(offer_id):
    """M&S T-code, H&M 7-digit product; else the offer_id without its last (size) part."""
    b = brand(offer_id)
    if b == "H&M":
        m = _HM_ART.search(offer_id or "")
        if m:
            return m.group(1)
    if b == "M&S":
        m = _MS_ART.search(offer_id or "")
        if m:
            return m.group(1)
    return (offer_id or "").rsplit("-", 1)[0]


def attr(record, aid):
    """Sorted tuple of a record's values for one attribute (dictionary ids as '#id', else lower text)."""
    import variant_conflicts_report as vc
    return vc.attr_values((record or {}).get("attributes"), aid)


def attr_words(record, aid):
    import variant_conflicts_report as vc
    return vc.attr_text((record or {}).get("attributes"), aid)


def merge_key(record):
    import variant_conflicts_report as vc
    return vc.merge_group(record)[0]


def norm_name(name, colour_texts=()):
    s = (name or "").lower().replace("ё", "е")
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"\d+", " ", s)
    drop = set()
    for t in colour_texts:
        drop.update(w for w in re.split(r"[^\w]+", (t or "").lower().replace("ё", "е")) if w)
    return " ".join(w for w in s.split() if w not in drop and len(w) > 1)


def has_error(info):
    return any(e.get("level") == ERROR_LEVEL for e in (info or {}).get("errors") or [])


def error_set(info):
    return sorted({e.get("code") or "" for e in (info or {}).get("errors") or [] if e.get("level") == ERROR_LEVEL})


def for_sale(info):
    return ((info or {}).get("statuses") or {}).get("status_name", "") in ("Продаётся", "Готов к продаже")


def is_old(info):
    return ((info or {}).get("created_at") or "9999")[:10] < OLD_MS_BEFORE


def images_of(record):
    out = []
    p = (record or {}).get("primary_image")
    for x in ([p] if isinstance(p, str) else list(p or [])) + list((record or {}).get("images") or []):
        url = x if isinstance(x, str) else (x or {}).get("file_name") or (x or {}).get("url")
        if url and url not in out:
            out.append(url)
    return out


def build_pages(records, infos):
    """records: product_id -> /v4 attributes record; infos: product_id -> /v3 info item.
    -> {page_id: page}; page = {id, key, offers [records], infos, brand, family, cat, type, colour, colour_name,
    article, name, old, on_sale, error, sku}. Only offers with a merge key."""
    by_page = defaultdict(list)
    for pid, rec in records.items():
        info = infos.get(pid) or {}
        key = merge_key(rec)
        if not key or info.get("is_archived"):
            continue
        mid = ((info.get("model_info") or {}).get("model_id")) or None
        by_page[("m", mid) if mid else ("k", key, rec.get("description_category_id"), rec.get("type_id"))].append(
            (rec, info))
    pages = {}
    for pid_key, items in by_page.items():
        recs = [r for r, _ in items]
        ifs = [i for _, i in items]
        oids = [r.get("offer_id") for r in recs]
        pages[str(pid_key)] = {
            "id": str(pid_key), "key": merge_key(recs[0]), "offers": recs, "infos": ifs,
            "keys": sorted({merge_key(r) for r in recs}),
            "brands": sorted({brand(o) for o in oids}), "families": sorted({family(o) for o in oids}),
            "cats": sorted({(r.get("description_category_id"), r.get("type_id")) for r in recs}, key=str),
            "colours": sorted({attr(r, ATTR_COLOUR) for r in recs}),
            "colour_names": sorted({attr(r, ATTR_COLOUR_NAME) for r in recs}),
            "articles": sorted({source_article(o) for o in oids}),
            "names": sorted({norm_name(r.get("name"), [attr_words(r, ATTR_COLOUR), attr_words(r, ATTR_COLOUR_NAME)])
                             for r in recs}),
            "old": sorted({is_old(i) for i in ifs}),
            "on_sale": any(for_sale(i) for i in ifs), "error": any(has_error(i) for i in ifs),
            "sku": next((i.get("sku") for i in ifs if for_sale(i) and i.get("sku")),
                        next((i.get("sku") for i in ifs if i.get("sku")), None)),
            "model_id": pid_key[1] if pid_key[0] == "m" else None,
        }
    return pages


def single_colour(page):
    return (len(page["colours"]) == 1 and page["colours"][0] and len(page["keys"]) == 1
            and len(page["brands"]) == 1 and len(page["families"]) == 1 and len(page["cats"]) == 1
            and len(page["articles"]) == 1 and len(page["names"]) == 1 and len(page["old"]) == 1)


def pair_id(a, b):
    return " | ".join(sorted([a["key"], b["key"]]))


def candidate_pairs(pages):
    """-> [(page_a, page_b, skip_reason or None)], pairs of single-colour pages that may be one design."""
    groups = defaultdict(list)
    for p in pages.values():
        if single_colour(p) and p["on_sale"] and p["names"][0]:
            groups[(p["brands"][0], p["cats"][0], p["names"][0])].append(p)
    out = []
    for g in groups.values():
        g.sort(key=lambda p: p["key"])
        for i in range(len(g)):
            for j in range(i + 1, len(g)):
                a, b = g[i], g[j]
                if a["articles"] == b["articles"] or a["key"] == b["key"]:
                    continue
                out.append((a, b, pair_problem(a, b)))
    return out


def pair_problem(a, b):
    """Why two single-colour pages must not be merged (None = may be merged after the photo check)."""
    if a["families"] != b["families"]:
        return f"offer_id families differ ({a['families'][0]} / {b['families'][0]})"
    if a["brands"][0] == "M&S" and a["old"] != b["old"]:
        return "old (before 2026-08) and new M&S listings"
    if a["error"] or b["error"]:
        return "an offer has an ERROR-level Ozon error"
    if a["colours"] == b["colours"] and (a["colour_names"] == b["colour_names"] or not all(
            x and x[0] for x in a["colour_names"] + b["colour_names"])):
        return "same colour and no distinct colour name"
    return None


def target_and_moved(a, b):
    """(bigger page, smaller page): more offers wins, ties -> the smaller key."""
    big, small = sorted([a, b], key=lambda p: (-len(p["offers"]), p["key"]))
    return big, small


def tuples_unique(big, small, aspects_by_type):
    import variant_conflicts_report as vc
    seen = set()
    for r in big["offers"] + small["offers"]:
        ids = aspects_by_type.get(r.get("type_id"))
        t = vc.aspect_tuple(r, ids) if ids else None
        if t is None or t in seen:
            return False
        seen.add(t)
    return True


def only_merge_differs(before_item, after_item):
    """True when the two import items differ only in attribute 8292."""
    def strip(item):
        d = dict(item)
        d["attributes"] = [a for a in item.get("attributes") or [] if a.get("id") != ATTR_MERGE]
        return json.dumps(d, sort_keys=True, ensure_ascii=False)
    return strip(before_item) == strip(after_item)


def allowed_updates(limit_response, share=UPDATE_SHARE):
    du = (limit_response or {}).get("daily_update") or {}
    lim, use = du.get("limit"), du.get("usage")
    if not isinstance(lim, (int, float)) or not isinstance(use, (int, float)):
        return 0
    return max(0, int(math.floor(max(0, lim - use) * share)))


def choose_merges(approved, max_pages, budget_offers):
    """approved: [(big, small)] in order. Each page at most once; stop at max_pages or the offer budget."""
    used, out, n = set(), [], 0
    for big, small in approved:
        if len(out) >= max_pages:
            break
        if big["id"] in used or small["id"] in used:
            continue
        if n + len(small["offers"]) > budget_offers:
            continue
        used.update((big["id"], small["id"]))
        out.append((big, small))
        n += len(small["offers"])
    return out


def check_merge(entry, info, target_model_id, record):
    """'ok' | 'refused' | 'split' | 'missing' for one merged offer, read back on a later day."""
    if not info:
        return "missing"
    new_errors = set(error_set(info)) - set(entry.get("errors_before") or [])
    if new_errors:
        return "refused"
    import variant_conflicts_report as vc
    key, split = vc.merge_group(record or {})
    mid = (info.get("model_info") or {}).get("model_id")
    if split or (record and vc.merge_value(record.get("attributes")) != entry.get("set")) or (
            target_model_id and mid and mid != target_model_id):
        return "split"
    return "ok"


# ---------- verdict cache / log ----------

def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path, data):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def read_log(path=None):
    path = path or LOG
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def write_log(entry, path=None):
    path = path or LOG
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": now_iso(), "task": TASK, **entry}, ensure_ascii=False) + "\n")


def logged_offer_ids(path=None):
    """Offer_ids this job moved (for merge_colour_pages.py: skip them, never undo these merges)."""
    return {e.get("offer_id") for e in read_log(path) if e.get("action") == "merged" and e.get("offer_id")}


# ---------- photo check ----------

PROMPT = ("You see product photos of two clothing listings, A (first images) and B (last images). Are A and B the "
          "SAME garment design (same cut, pattern, neckline, sleeves, length, details) differing ONLY in colour? "
          "Different print, pattern, cut or details means no. Answer only JSON: {\"same_design\": true|false, "
          "\"confidence\": \"high\"|\"medium\"|\"low\", \"reason\": \"<one short sentence>\"}")


def parse_verdict(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    same = d.get("same_design") is True
    conf = str(d.get("confidence") or "").lower()
    return {"verdict": "yes" if same and conf == "high" else "no", "same_design": same, "confidence": conf,
            "reason": str(d.get("reason") or ("unreadable answer: " + (text or "")[:120]))[:300]}


def _image_block(url, fetch):
    if fetch:
        data, mtype = fetch(url)
        return {"type": "image", "source": {"type": "base64", "media_type": mtype,
                                            "data": base64.b64encode(data).decode()}}
    return {"type": "image", "source": {"type": "url", "url": url}}


MAX_IMAGE_BYTES = 4_500_000


def http_fetch(url, timeout=30):
    """Download one photo here and send it inline: Anthropic's servers time out fetching Ozon's CDN URLs
    (2026-12-15: every --fixtures call failed with "timed out while trying to download the file")."""
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(MAX_IMAGE_BYTES + 1)
        ctype = (r.headers.get_content_type() or "").lower()
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"photo over {MAX_IMAGE_BYTES} bytes: {url}")
    if ctype not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        ctype = "image/png" if data[:4] == b"\x89PNG" else "image/webp" if data[8:12] == b"WEBP" else "image/jpeg"
    return data, ctype


def judge(images_a, images_b, *, client=None, model=None, fetch=None):
    """Claude vision verdict for two pages' photos (main image + 1 more each). Raises on an API error.
    With the real client the photos are downloaded here (http_fetch) and sent as base64."""
    model = model or os.environ.get("LOOKALIKE_MODEL") or DEFAULT_MODEL
    if client is None:
        import jiter_fallback  # noqa: F401  (Windows Smart App Control may block the jiter DLL, task #470)
        import anthropic
        client = anthropic.Anthropic()
        fetch = fetch or http_fetch
    content = [{"type": "text", "text": "Listing A:"}] + [_image_block(u, fetch) for u in images_a[:2]]
    content += [{"type": "text", "text": "Listing B:"}] + [_image_block(u, fetch) for u in images_b[:2]]
    content.append({"type": "text", "text": PROMPT})
    resp = client.messages.create(model=model, max_tokens=1000, output_config={"effort": EFFORT},
                                  messages=[{"role": "user", "content": content}])
    import ai_usage
    ai_usage.record(resp, "lookalike")
    text = "".join(getattr(b, "text", "") for b in resp.content)
    return {**parse_verdict(text), "model": model}


# ---------- Ozon (read-only + the merge import) ----------

def ozon_call():
    import fix_product_errors as fpe
    return fpe.call


def read_catalog(call, product_ids=None):
    import fix_product_errors as fpe
    pids = product_ids if product_ids is not None else fpe.all_product_ids()
    records = fpe.attributes_by_product(pids)
    infos = {}
    pids = list(records)
    for i in range(0, len(pids), 1000):
        for it in call("/v3/product/info/list", {"product_id": pids[i:i + 1000]}).get("items", []):
            infos[it["id"]] = it
    return records, infos


def read_prices(call, offer_ids):
    """offer_id -> {price, currency_code, vat[, old_price when > price]}."""
    out = {}
    offer_ids = list(offer_ids)
    for i in range(0, len(offer_ids), 1000):
        cursor = ""
        while True:
            params = {"filter": {"offer_id": offer_ids[i:i + 1000]}, "limit": 1000}
            if cursor:
                params["cursor"] = cursor
            res = call("/v5/product/info/prices", params)
            for it in res.get("items", []):
                p = it.get("price") or {}
                d = {"price": str(p.get("price", "")), "currency_code": p.get("currency_code", "USD"),
                     "vat": str(p.get("vat", "0"))}
                try:
                    if float(p.get("old_price") or 0) > float(p.get("price") or 0):
                        d["old_price"] = str(p.get("old_price"))
                except (TypeError, ValueError):
                    pass
                out[it["offer_id"]] = d
            cursor = res.get("cursor")
            if not cursor or not res.get("items"):
                break
    return out


def build_merge_item(record, price, new_key):
    """Import item = the live record + live price with only 8292 set to new_key (asserted)."""
    import fix_product_errors as fpe
    import fix_variant_conflicts as fvc
    before = fpe.build_item(record, price)
    item = fvc.make_item(record, price, {ATTR_MERGE: new_key}, fpe.build_item)
    if price.get("old_price"):
        before["old_price"] = item["old_price"] = price["old_price"]
    assert only_merge_differs(before, item), "only 8292 may change"
    return item


def submit(call, items, log=write_log):
    import fix_variant_conflicts as fvc
    pairs = {e["offer_id"]: e for e, _ in items}
    return fvc.submit(call, items, share=UPDATE_SHARE,
                      log=lambda e: log({**e, "task": TASK, "pair": (pairs.get(e.get("offer_id")) or {}).get("pair")}))


# ---------- steps ----------

def check_yesterday(call, today, apply, verdicts, log_path=None, read=None):
    """Read back earlier days' merges; revert refused / split ones (with --apply). -> (refused, reverted)."""
    entries = read_log(log_path)
    done = {(e.get("offer_id"), e.get("merged_at")) for e in entries if e.get("action") in ("verified", "reverted")}
    todo = [e for e in entries if e.get("action") == "merged" and (e.get("at") or "")[:10] < today
            and (e.get("offer_id"), e.get("at")) not in done]
    if not todo:
        return 0, 0
    read = read or (lambda oids: _read_by_offer(call, oids))
    records, infos = read(sorted({e["offer_id"] for e in todo} | {e["target_offer_id"] for e in todo if e.get("target_offer_id")}))
    bad_pairs, refused, reverted = {}, 0, 0
    target_model = {}
    for e in todo:
        tm = (infos.get(e.get("target_offer_id")) or {}).get("model_info") or {}
        target_model[e["offer_id"]] = tm.get("model_id")
    states = {}
    for e in todo:
        st = check_merge(e, infos.get(e["offer_id"]), target_model.get(e["offer_id"]), records.get(e["offer_id"]))
        states[e["offer_id"]] = st
        if st in ("refused", "split"):
            bad_pairs.setdefault(e.get("pair"), []).append((e, st))
    for e in todo:
        if states[e["offer_id"]] == "ok" and e.get("pair") not in bad_pairs:
            write_log({"action": "verified", "offer_id": e["offer_id"], "merged_at": e.get("at"),
                       "pair": e.get("pair")}, log_path)
    items = []
    for pair, bad in bad_pairs.items():
        refused += 1
        v = verdicts.get(pair) or {}
        verdicts[pair] = {**v, "verdict": "rejected", "rejected_on": today, "rejected_why": bad[0][1]}
        for e in [x for x in todo if x.get("pair") == pair]:
            rec = records.get(e["offer_id"])
            print(f"  ! {pair}: Ozon {bad[0][1]} the merge of {e['offer_id']} -> revert to {e.get('before')}")
            if apply and rec and e.get("before"):
                items.append((e, rec))
    if apply and items:
        prices = read_prices(call, [e["offer_id"] for e, _ in items])
        sub = []
        for e, rec in items:
            p = prices.get(e["offer_id"])
            if not p:
                continue
            try:
                sub.append(({"offer_id": e["offer_id"], "product_id": rec.get("id"), "before": e["set"],
                             "set": e["before"], "pair": e.get("pair")}, build_merge_item(rec, p, e["before"])))
            except AssertionError:
                continue
        res = submit(call, sub, log=lambda x: None)
        for oid, task_id in res["submitted"]:
            e = next(x for x, _ in items if x["offer_id"] == oid)
            write_log({"action": "reverted", "offer_id": oid, "merged_at": e.get("at"), "pair": e.get("pair"),
                       "before": e["set"], "set": e["before"], "task_id": task_id}, log_path)
            reverted += 1
    return refused, reverted


def _read_by_offer(call, offer_ids):
    """-> ({offer_id: attributes record}, {offer_id: info}) for the given offers and their pages' targets."""
    infos = {}
    for i in range(0, len(offer_ids), 1000):
        for it in call("/v3/product/info/list", {"offer_id": offer_ids[i:i + 1000]}).get("items", []):
            infos[it["offer_id"]] = it
    import fix_product_errors as fpe
    recs = fpe.attributes_by_product([i["id"] for i in infos.values()])
    return {r.get("offer_id"): r for r in recs.values()}, infos


def run(argv=None, *, call=None, judge_fn=None, catalog=None, read=None, today=None, out=print):
    ap = argparse.ArgumentParser(description="Merge lookalike single-colour Ozon pages, photo-checked (task #407)")
    ap.add_argument("--apply", action="store_true", help="re-import 8292 (default: dry run, nothing sent)")
    ap.add_argument("--max-pages", type=int, default=MAX_PAGES)
    ap.add_argument("--max-judge", type=int, default=MAX_JUDGE, help="new photo verdicts this run")
    ap.add_argument("--judge-fixtures", "--fixtures", dest="judge_fixtures", action="store_true", help="judge the 8 hand-checked pairs, print vs expected")
    args = ap.parse_args(argv)
    today = today or date.today().isoformat()
    call = call or ozon_call()
    judge_fn = judge_fn or judge
    verdicts = load_json(VERDICTS, {})
    mode = "" if args.apply else " (dry run)"

    if args.judge_fixtures:
        return judge_fixtures(call, judge_fn, out)

    refused, reverted = check_yesterday(call, today, args.apply, verdicts, read=read)

    records, infos = catalog or read_catalog(call)
    pages = build_pages(records, infos)
    pairs = candidate_pairs(pages)
    ok_pairs = [(a, b) for a, b, why in pairs if not why]
    out(f"Pages read: {len(pages)}; single-colour lookalike pairs: {len(pairs)} ({len(ok_pairs)} allowed by the rules)")
    for a, b, why in pairs:
        if why:
            out(f"  skip {pair_id(a, b)}: {why}")

    import variant_conflicts_report as vc
    aspects = {}
    if ok_pairs:
        aspects, _ = vc.aspects_for(call, {c for a, _ in ok_pairs for c in a["cats"]})

    judged = yes = no = 0
    approved = []
    for a, b in ok_pairs:
        pid = pair_id(a, b)
        big, small = target_and_moved(a, b)
        if not tuples_unique(big, small, aspects):
            out(f"  skip {pid}: aspect tuples would not be unique on the merged page")
            continue
        v = verdicts.get(pid)
        if not v:
            if judged >= args.max_judge:
                continue
            ia, ib = images_of(a["offers"][0]), images_of(b["offers"][0])
            if not ia or not ib:
                out(f"  skip {pid}: no photos")
                continue
            try:
                v = judge_fn(ia, ib)
            except Exception as e:
                out(f"  ! photo check failed for {pid}: {type(e).__name__}: {str(e)[:200]}")
                continue
            v = {**v, "date": today, "pages": [a["key"], b["key"]]}
            verdicts[pid] = v
            judged += 1
            yes += v["verdict"] == "yes"
            no += v["verdict"] != "yes"
        out(f"  {pid}: {v['verdict']} ({v.get('confidence', '')}) {v.get('reason', '')}")
        if v["verdict"] == "yes":
            approved.append((big, small))
    save_json(VERDICTS, verdicts)

    merged_pages = merged_offers = 0
    page_lines = []
    if approved:
        budget = allowed_updates(call("/v4/product/info/limit", {}))
        chosen = choose_merges(approved, args.max_pages, budget)
        out(f"Approved {len(approved)} pair(s); {len(chosen)} fit today (max {args.max_pages} pages, "
            f"{budget} offer update(s) = {int(UPDATE_SHARE * 100)}% of the remaining daily_update)")
        prices = read_prices(call, [r["offer_id"] for _, s in chosen for r in s["offers"]]) if chosen else {}
        info_by_oid = {i.get("offer_id"): i for i in infos.values()}
        items = []
        for big, small in chosen:
            pid = pair_id(big, small)
            target_oid = big["offers"][0]["offer_id"]
            for r in small["offers"]:
                p = prices.get(r["offer_id"])
                if not p or not float(p.get("price") or 0):
                    continue
                e = {"offer_id": r["offer_id"], "product_id": r.get("id"), "before": vc.merge_value(r.get("attributes")), "set": big["key"], "pair": pid,
                     "target_offer_id": target_oid,
                     "errors_before": error_set(info_by_oid.get(r["offer_id"]))}
                items.append((e, build_merge_item(r, p, big["key"])))
            page_lines.append(f"  {small['key']} -> {big['key']}: https://www.ozon.ru/product/{big['sku']}/")
        if args.apply and items:
            meta = {e["offer_id"]: e for e, _ in items}
            res = submit(call, items, log=lambda x: None)
            for oid, task_id in res["submitted"]:
                write_log({"action": "merged", **meta[oid], "task_id": task_id})
            merged_offers = len(res["submitted"])
            merged_pages = len({meta[o]["pair"] for o, _ in res["submitted"]})
        else:
            merged_offers = len(items)
            merged_pages = len({e["pair"] for e, _ in items})
    save_json(VERDICTS, verdicts)
    if page_lines:
        out(f"Pages {'merged' if args.apply else 'that would be merged'} (open on ozon.ru):")
        for line in page_lines:
            out(line)
    with open(HISTORY, "a", encoding="utf-8") as f:
        f.write(json.dumps({"date": today, "at": now_iso(), "apply": args.apply, "candidates": len(pairs),
                            "allowed": len(ok_pairs), "judged": judged, "yes": yes, "no": no,
                            "merged_pages": merged_pages, "merged_offers": merged_offers,
                            "refused": refused, "reverted": reverted}) + "\n")
    verb = "merged" if args.apply else "would merge"
    out(f"Done{mode}. Lookalike merge {today}: candidates {len(pairs)} pair(s), judged {judged} (yes {yes}, no {no}), "
        f"{verb} {merged_pages} page(s) ({merged_offers} offer(s)), refused {refused}, reverted {reverted}.")
    return 0


def judge_fixtures(call, judge_fn, out=print):
    fx = load_json(FIXTURES, {}).get("pairs", [])
    recs, infos = _read_by_offer_prefix(call, fx)
    right = 0
    for p in fx:
        ia, ib = recs.get(p["a"]), recs.get(p["b"])
        if not ia or not ib:
            out(f"  {p['a']} / {p['b']}: not found on Ozon")
            continue
        v = judge_fn(images_of(ia), images_of(ib))
        ok = v["verdict"] == p["expected"]
        right += ok
        out(f"  {p['a']} / {p['b']}: {v['verdict']} (expected {p['expected']}) {'OK' if ok else 'WRONG'} - {v['reason']}")
    out(f"Done (fixtures). {right} of {len(fx)} verdict(s) as expected.")
    return 0 if right == len(fx) else 1


def _read_by_offer_prefix(call, fixtures):
    """First live offer whose offer_id contains each fixture article."""
    import fix_product_errors as fpe
    records = fpe.attributes_by_product(fpe.all_product_ids())
    out = {}
    for p in fixtures:
        for code in (p["a"], p["b"]):
            out[code] = next((r for r in records.values() if code in (r.get("offer_id") or "")), None)
    return out, {}


def main(argv=None):
    try:
        from dotenv import load_dotenv
        load_dotenv(HERE / ".env")
    except Exception:
        pass
    try:
        return run(argv)
    except Exception as e:
        print(f"ERROR: {type(e).__name__}: {e}")
        raise


if __name__ == "__main__":
    sys.exit(main())
