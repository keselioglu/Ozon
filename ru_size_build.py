"""
Builds ru_size_rules.json: the Russian size (Ozon attribute 4295) of every brand size of every size chart.

Input: the decision record ru_size_approved.json (the rows the owner approved on 2026-12-19 and the reference
tables: Ozon's own size chart + four other Russian tables per gender) and the size charts' own tables (M&S:
marksandspencer.com.tr/size-chart through size_guides.MS_CHARTS; H&M: the size guides cached in
size_guides/hm_guides.json for the categories in size_guides/size_guides.json).

Per chart and brand size:
  1. body = the body range the brand makes the size for, by the category's measure (ru_size_rules.measure_for):
     H&M gives ranges; M&S gives one value per size, which runs to halfway to its neighbours.
  2. each reference table "accepts" the Russian sizes whose own range overlaps the body by a third or more of the
     narrower of the two; a table the body's middle is off does not vote. ok = the sizes more than half of the
     voting tables accept.
  3. ru = the approved row's size when the owner's decision has this brand size and body ("approved"; a body
     Ozon's chart does not cover, men's XS, keeps its size: no_data). A brand size no listing had on 2026-12-18
     (a chart row without offers) is worked out the same way: the old table's size when it is in ok ("kept"),
     else the size Ozon's chart accepts that the most tables accept ("ozon"), always rising with the body inside
     the chart. Such a size on a body Ozon's chart does not reach, a size we never list (H&M 3XS) and a size
     under Russian 38 (H&M EUR 30) get no rule (the chart's "uncovered" list).

Changes nothing on Ozon and reads nothing from it. Run it again when a size chart is added or a brand changes its
table; it prints every row that differs from the file in git, and `python ru_size_rules.py --check` must pass.

  python ru_size_build.py [--ms-page FILE] [--dry-run]
      --ms-page FILE   a saved copy of the M&S size chart page (default: read the page)
      --dry-run        print the result and the differences, write nothing
"""
import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import ru_size_rules as rr

HERE = Path(__file__).resolve().parent
EPS = 1e-9
NUM = re.compile(r"\d+(?:[.,]\d+)?")
MEASURE_COLUMN = {"bust": 0, "chest": 0, "waist": 1, "hips": 2}      # column of a reference table row
HEADER_WORDS = {"bust": ("GÖĞÜS",), "chest": ("GÖĞÜS",), "hips": ("BASEN", "ALT KALÇA"), "waist": ("BEL",)}
# the brands' own letter sizes in numbers
MS_W_LETTER_UK = {"XS": [6], "S": [8, 10], "M": [12, 14], "L": [16, 18], "XL": [20, 22], "XXL": [24]}
HM_LETTER_EUR = {"XXS": [32], "XS": [34], "S": [36, 38], "M": [40, 42], "L": [44, 46], "XL": [48, 50],
                 "XXL": [52, 54]}
# the old table (ozon_mapping.LETTER_TO_RU_SIZE, UK + 34, EUR + 6): what a listing got before the rules
OLD_LETTER_RU = {"XXS": 40, "XS": 42, "S": 44, "M": 46, "L": 48, "XL": 50, "XXL": 52, "3XL": 54, "4XL": 56,
                 "5XL": 58}
PIN_TOLERANCE_CM = 1.5      # an approved row still fits a body whose ends moved less than this


def old_rule(size):
    """The Russian size the old table gave a brand size, or None. Pure."""
    if size in OLD_LETTER_RU:
        return OLD_LETTER_RU[size]
    m = re.fullmatch(r"(UK|EUR) (\d+)", size)
    if not m:
        return None
    return int(m.group(2)) + (34 if m.group(1) == "UK" else 6)


# --- the brand's body range per size -------------------------------------------------------------------

def nums(v):
    return [float(x.replace(",", ".")) for x in NUM.findall(v or "")]


def col_of(header, measure):
    for i, h in enumerate(header):
        hu = h.upper().replace("İ", "I")
        if any(k.replace("İ", "I") in hu for k in HEADER_WORDS[measure]):
            return i
    return None


def measure_rows(chart, measure):
    """The rows of the chart's first table that has the measure's column, or None."""
    for b in chart["blocks"]:
        if b["rows"] and col_of(b["rows"][0], measure) is not None:
            return b["rows"]
    return None


def ms_sizes(chart, gender, measure):
    """M&S chart -> {brand size: (lo, hi) or ("points", (v, ...))}: women's 'UK n' rows and the letters M&S
    sells them as; men's letters. Pure."""
    rows = measure_rows(chart, measure)
    if rows is None:
        return {}
    hdr, c, out = rows[0], col_of(rows[0], measure), {}
    if gender == "women":
        ukc = next((i for i, h in enumerate(hdr) if "İNGİLTERE" in h.upper()), 0)
        per_uk = {}
        for r in rows[1:]:
            v, uk = nums(r[c]), nums(r[ukc])
            if v and uk:
                per_uk[int(uk[0])] = (min(v), max(v))
        for uk, rg in per_uk.items():
            out[f"UK {uk}"] = rg if rg[0] != rg[1] else ("points", (rg[0],))
        for let, uks in MS_W_LETTER_UK.items():
            vs = [per_uk[u] for u in uks if u in per_uk]
            if vs:
                out[let] = ("points", tuple(sorted(v[0] for v in vs)))
        return out
    per = defaultdict(list)
    for r in rows[1:]:
        let = r[0].strip().upper()
        let = rr.ALIAS.get(let, let)
        v = nums(r[c])
        if let in rr.LETTERS and v:
            per[let].append((min(v), max(v)))
    for let, vs in per.items():
        if all(a == b for a, b in vs):
            out[let] = ("points", tuple(sorted(a for a, _ in vs)))
        else:
            out[let] = (min(v[0] for v in vs), max(v[1] for v in vs))
    return out


def hm_sizes(chart, measure):
    """H&M guide -> {brand size: (lo, hi)}: the letters and every 'EUR n' (a row "36–38" gives each number its
    half of the row's range; a chart by EUR numbers gives the letters the range of their numbers). Pure."""
    rows = chart["blocks"][0]["rows"]
    hdr = rows[0]
    c = col_of(hdr, measure)
    if c is None:
        return {}
    first = hdr[0].strip().upper()
    eurc = next((i for i, h in enumerate(hdr) if h.strip().upper() == "EUR"), None)
    out, by_eur = {}, {}
    for r in rows[1:]:
        v = nums(r[c])
        if not v:
            continue
        rg = (min(v), max(v))
        if first == "BEDEN":
            let = r[0].strip().upper()
            out[rr.ALIAS.get(let, let)] = rg
        if eurc is not None:
            es = [int(e) for e in nums(r[eurc])]
            for i, e in enumerate(es):
                w = (rg[1] - rg[0]) / len(es)
                by_eur[e] = (rg[0] + i * w, rg[0] + (i + 1) * w)
    for e, rg in by_eur.items():
        out[f"EUR {e}"] = rg
    if first == "EUR":
        for let, es in HM_LETTER_EUR.items():
            vs = [by_eur[e] for e in es if e in by_eur]
            if vs:
                out[let] = (min(v[0] for v in vs), max(v[1] for v in vs))
    return out


def span(rg):
    return (min(rg[1]), max(rg[1])) if rg[0] == "points" else rg


def intervals(tab):
    """{brand size: (lo, hi)}: the body range each size is made for. Ranges without holes stay; single values and
    ranges with holes run from the middle of the gap to the size below to the middle of the gap above. Pure."""
    fam = defaultdict(list)
    for k, rg in tab.items():
        fam[rr.family(k)].append((k, span(rg)))
    out = {}
    for lst in fam.values():
        lst.sort(key=lambda x: ((x[1][0] + x[1][1]) / 2, x[1]))
        bnd = [(lst[i][1][1] + lst[i + 1][1][0]) / 2 for i in range(len(lst) - 1)]
        for i, (k, (lo, hi)) in enumerate(lst):
            a = bnd[i - 1] if i > 0 else (lo - (bnd[0] - hi) if bnd else lo)
            b = bnd[i] if i < len(lst) - 1 else (hi + (lo - bnd[-1]) if bnd else hi)
            out[k] = (min(a, lo), max(b, hi))
    return out


# --- the reference tables -----------------------------------------------------------------------------

def bands(source, measure):
    """[(Russian size, lo, hi)] of one reference table for a measure (rows without it left out)."""
    c = 1 + MEASURE_COLUMN[measure]
    return [(row[0], row[c][0], row[c][1]) for row in sorted(source["rows"]) if row[c]]


def parts(bs):
    """A table as one line without holes: each Russian size from the middle of the gap below it to the middle of
    the gap above it (a table printed in whole cm, 88-92 / 93-97, means 87.5-92.5 / 92.5-97.5). Pure."""
    gaps = sorted(bs[k + 1][1] - bs[k][2] for k in range(len(bs) - 1))
    g = 1.0 if gaps and gaps[len(gaps) // 2] >= 0.5 else 0.0
    b = [bs[0][1] - g / 2] + [(bs[k][2] + bs[k + 1][1]) / 2 for k in range(len(bs) - 1)] + [bs[-1][2] + g / 2]
    return [(bs[k][0], b[k], b[k + 1]) for k in range(len(bs))]


def accept(bs, body, share):
    """The Russian sizes a table accepts for a body range: every size whose range overlaps it by `share` or more
    of the narrower of the two. None: the middle of the body is off the table (it does not vote). Pure."""
    if not bs:
        return None
    ps = parts(bs)
    a, b = body
    m = (a + b) / 2
    if m < ps[0][1] - EPS or m > ps[-1][2] + EPS:
        return None
    out = set()
    for n, lo, hi in ps:
        ov = min(b, hi) - max(a, lo)
        if ov > EPS and ov / max(min(hi - lo, b - a), EPS) >= share - EPS:
            out.add(n)
    return out


def accepted_by_most(sets):
    """The Russian sizes more than half of the voting tables accept, sorted. Pure."""
    on = [s for s in sets if s is not None]
    count = Counter(v for s in on for v in s)
    return sorted(v for v, n in count.items() if n * 2 > len(on))


def sets_text(sets):
    return ["—" if s is None else ("none" if not s else "/".join(str(v) for v in sorted(s))) for s in sets]


# --- one chart -----------------------------------------------------------------------------------------

def find_pin(approved_rows, brand, gender, measure, size, body):
    """The approved row for this brand size and body: the same body first, else the nearest one whose ends are
    within PIN_TOLERANCE_CM. -> row or None."""
    best = None
    for a in approved_rows:
        if (a["brand"], a["gender"], a["measure"], a["size"]) != (brand, gender, measure, size):
            continue
        d = max(abs(a["body"][0] - body[0]), abs(a["body"][1] - body[1]))
        if d <= PIN_TOLERANCE_CM and (best is None or d < best[0]):
            best = (d, a)
    return best[1] if best else None


class NoLadder(ValueError):
    pass


def solve_family(items, ps):
    """items (one size family of one chart, sorted by body): each {size, mid, fixed (a size or None), relaxed (its
    old size, wanted but not required), s_oz, acc, n_on, anchor}. -> {size: Russian size}: fixed rows keep their
    size, free rows take the size Ozon's chart accepts that the most tables accept (then the one whose range is
    nearest the body's middle, then the one nearest the old size), every size above the one before it.
    Raises NoLadder when no rising ladder exists."""
    zero = (0, 0, 0, 0.0, 0, 0)
    best = []
    for i, it in enumerate(items):
        if it["fixed"] is not None:
            cands = [(it["fixed"], zero)]
        else:
            cands = [(n, (0 if it.get("relaxed") in (None, n) else 1, 0 if n in it["s_oz"] else 1,
                          it["n_on"] - it["acc"].get(n, 0), round(max(lo - it["mid"], 0.0, it["mid"] - hi), 6),
                          abs(n - it["anchor"]), n)) for n, lo, hi in ps]
        row = {}
        for n, c in cands:
            if i == 0:
                row[n] = (c, None)
                continue
            prev = [(tuple(round(a + b, 6) if isinstance(a, float) or isinstance(b, float) else a + b
                           for a, b in zip(pc, c)), pn) for pn, (pc, _) in best[-1].items() if pn < n]
            if prev:
                row[n] = min(prev)
        if not row:
            raise NoLadder(f"no rising ladder at {it['size']}")
        best.append(row)
    n = min(best[-1], key=lambda k: best[-1][k][0])
    out = {}
    for i in range(len(items) - 1, -1, -1):
        out[items[i]["size"]] = n
        n = best[i][n][1]
    return out


def build_chart(brand, gender, label, chart, approved, notes=None):
    """-> {brand, gender, category, measure, sizes {size: {ru, ok, body, basis, ozon, no_data?}}} or None when the
    category has no body-size rule or the chart has no table for its measure."""
    measure = rr.measure_for(gender, label)
    if not measure:
        return None
    tab = ms_sizes(chart, gender, measure) if brand == "M&S" else hm_sizes(chart, measure)
    if not tab:
        return None
    sources, share = approved["sources"][gender], approved["method"]["overlap_share"]
    ivs = intervals(tab)
    oz_bands = bands(sources[0], measure)
    ps = [p for p in parts(oz_bands) if rr.RU_MIN <= p[0] <= rr.RU_MAX]     # only sizes every Ozon type lists
    rows, uncovered = {}, []
    for size, body in ivs.items():
        sets = [accept(bands(s, measure), body, share) for s in sources]
        on = [s for s in sets if s is not None]
        old = old_rule(size)
        pin = find_pin(approved["rows"], brand, gender, measure, size, body)
        row = {"body": [round(body[0], 3), round(body[1], 3)], "ok": accepted_by_most(sets), "old": old,
               "sets": sets, "mid": (span(tab[size])[0] + span(tab[size])[1]) / 2, "pin": pin,
               "acc": Counter(v for s in on for v in s), "n_on": len(on)}
        if pin:
            row.update(basis="approved", fixed=pin["ru"], no_data=bool(pin.get("no_data")), ozon=pin.get("ozon"))
        elif old is None or sets[0] is None or not rr.RU_MIN <= old <= rr.RU_MAX:
            # no rule: a size the old table never set (H&M 3XS: no listing can have it), a body Ozon's chart
            # does not reach that no listing had, or a size under the smallest Russian size every Ozon type lists
            # (H&M EUR 30 = 36). The chart's row shows a dash.
            uncovered.append(size)
            continue
        elif old in row["ok"]:
            row.update(basis="kept", fixed=old, no_data=False)
        else:
            row.update(basis="ozon", fixed=None, no_data=False)
        rows[size] = row
    fams = defaultdict(list)
    for size, row in rows.items():
        fams[rr.family(size)].append(size)
    for fam, sizes in fams.items():
        sizes.sort(key=lambda s: (rows[s]["mid"], rr.size_order(s)))

        def items(relax):
            return [{"size": s, "mid": rows[s]["mid"],
                     "fixed": None if (relax and rows[s]["basis"] == "kept") else rows[s]["fixed"],
                     "relaxed": rows[s]["old"] if (relax and rows[s]["basis"] == "kept") else None,
                     "s_oz": rows[s]["sets"][0] or set(), "acc": rows[s]["acc"], "n_on": rows[s]["n_on"],
                     "anchor": rows[s]["old"] if rows[s]["old"] is not None else rows[s]["fixed"]} for s in sizes]
        try:
            got = solve_family(items(False), ps)
        except NoLadder:
            got = solve_family(items(True), ps)       # a kept row may move when the ladder needs it
            if notes is not None:
                notes.append(f"{rr.chart_key(brand, gender, label)}: the {fam} ladder needed a kept row to move")
        for s in sizes:
            row = rows[s]
            if row["basis"] == "kept" and got[s] != row["fixed"]:
                row["basis"] = "ozon"
            row["ru"] = got[s]
            if row.get("ozon") is None and not row["no_data"] and row["basis"] != "approved":
                row["ozon"] = got[s] if got[s] in (row["sets"][0] or set()) else None
    out = {}
    for size in sorted(rows, key=rr.size_order):
        row = rows[size]
        e = {"ru": row["ru"], "ok": row["ok"], "body": row["body"], "basis": row["basis"]}
        if row.get("ozon") is not None and row["ozon"] != row["ru"]:
            e["ozon"] = row["ozon"]           # the size Ozon's chart alone would give
        if row["no_data"]:
            e["no_data"] = True
        e["_sets"] = sets_text(row["sets"])
        out[size] = e
    return {"brand": brand, "gender": gender, "category": label, "measure": measure, "sizes": out,
            "uncovered": sorted(uncovered, key=rr.size_order)}


# --- all charts ----------------------------------------------------------------------------------------

def read_charts(ms_page=None, manifest=None, cache=None, log=print):
    """Every size chart with a body-size rule -> [(brand, gender, label, chart, source)]: M&S for every category
    size_guides.MS_CHART_FOR knows (with or without live offers), H&M for every category of the manifest."""
    import size_guides as sg
    out = []
    tables = sg.parse_tables(ms_page if ms_page is not None else sg.read_ms_page())
    for gender, by_label in sg.MS_CHART_FOR.items():
        for label, spec in sorted(by_label.items()):
            if rr.measure_for(gender, label):
                out.append(("M&S", gender, label, sg.ms_chart(spec, tables), spec))
    manifest = manifest if manifest is not None else sg.load_manifest()
    cache = cache if cache is not None else sg.load_hm_cache()
    for key, e in sorted((manifest.get("charts") or {}).items()):
        if e.get("brand") != "H&M" or not rr.measure_for(e.get("gender"), e.get("category")):
            continue
        chart, _sig = sg.pick_guide(e.get("articles") or [], cache)
        if not chart:
            log(f"  ! {key}: its H&M size guide is not in the cache (hm_guides.json) - no rules for it")
            continue
        out.append(("H&M", e["gender"], e["category"], chart, chart.get("type") or ""))
    return out


def build(charts, approved, now=None):
    """-> (rules doc, notes, table checks [(chart, size, approved text, ours)])."""
    notes, checks, doc_charts = [], [], {}
    for brand, gender, label, chart, source in charts:
        c = build_chart(brand, gender, label, chart, approved, notes)
        if not c:
            continue
        c["table"] = source
        for size, e in c["sizes"].items():
            pin = find_pin(approved["rows"], brand, gender, c["measure"], size, e["body"])
            sets = e.pop("_sets")
            if pin and pin.get("tables_accept") != sets:
                checks.append((rr.chart_key(brand, gender, label), size, pin.get("tables_accept"), sets))
        doc_charts[rr.chart_key(brand, gender, label)] = c
    d = approved.get("decision") or {}
    doc = {"version": 1, "rules_date": d.get("on"),
           "built_at": (now or datetime.now()).isoformat(timespec="seconds"),
           "note": "Built by ru_size_build.py from ru_size_approved.json and the size charts' tables. Do not edit "
                   "by hand: change the decision record or the builder and run it again.",
           "tables": [s["name"] for s in approved["sources"]["women"]] + ["men: "] + [
               s["name"] for s in approved["sources"]["men"]],
           "charts": doc_charts}
    return doc, notes, checks


def dump(doc):
    """The rules file's text: one line per brand size, so a change reads well in git."""
    lines = ["{"]
    for k in ("version", "rules_date", "built_at", "note", "tables"):
        lines.append(f' {json.dumps(k)}: {json.dumps(doc[k], ensure_ascii=False)},')
    lines.append(' "charts": {')
    keys = sorted(doc["charts"])
    for ci, key in enumerate(keys):
        c = doc["charts"][key]
        head = ", ".join(f"{json.dumps(k)}: {json.dumps(c[k], ensure_ascii=False)}"
                         for k in ("brand", "gender", "category", "measure", "table", "uncovered"))
        lines.append(f'  {json.dumps(key)}: {{{head}, "sizes": {{')
        sizes = list(c["sizes"].items())
        for si, (size, e) in enumerate(sizes):
            lines.append(f"   {json.dumps(size)}: {json.dumps(e, ensure_ascii=False)}"
                         + ("," if si < len(sizes) - 1 else ""))
        lines.append("  }}" + ("," if ci < len(keys) - 1 else ""))
    lines += [" }", "}"]
    return "\n".join(lines) + "\n"


def differences(old, new):
    """Rows that differ between two rules docs -> [text]."""
    out = []
    oc, nc = (old or {}).get("charts") or {}, new["charts"]
    for key in sorted(set(oc) | set(nc)):
        if key not in nc:
            out.append(f"{key}: chart gone")
            continue
        if key not in oc:
            out.append(f"{key}: new chart ({len(nc[key]['sizes'])} sizes)")
            continue
        a, b = oc[key]["sizes"], nc[key]["sizes"]
        for size in sorted(set(a) | set(b), key=rr.size_order):
            x, y = a.get(size), b.get(size)
            if x != y:
                out.append(f"{key} {size}: {x and x.get('ru')} {x and x.get('ok')} -> {y and y.get('ru')} "
                           f"{y and y.get('ok')}")
        for field in ("uncovered", "table", "measure"):
            if oc[key].get(field) != nc[key].get(field):
                out.append(f"{key}: {field} {oc[key].get(field)} -> {nc[key].get(field)}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build ru_size_rules.json from the decision record and the size "
                                             "charts' tables. Changes nothing on Ozon.")
    ap.add_argument("--ms-page", help="a saved copy of the M&S size chart page (default: read the page)")
    ap.add_argument("--dry-run", action="store_true", help="print only, write nothing")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    approved = json.loads(rr.APPROVED_FILE.read_text(encoding="utf-8"))
    page = Path(a.ms_page).read_text(encoding="utf-8") if a.ms_page else None
    charts = read_charts(page)
    doc, notes, checks = build(charts, approved)
    rows = [(k, s, e) for k, c in doc["charts"].items() for s, e in c["sizes"].items()]
    by = Counter(e["basis"] for _, _, e in rows)
    print(f"{len(doc['charts'])} size chart(s), {len(rows)} brand size(s): "
          + ", ".join(f"{k} {v}" for k, v in sorted(by.items())))
    used = set()
    for k, c in doc["charts"].items():
        for s, e in c["sizes"].items():
            pin = find_pin(approved["rows"], c["brand"], c["gender"], c["measure"], s, e["body"])
            if pin:
                used.add(id(pin))
    unused = [r for r in approved["rows"] if id(r) not in used]
    print(f"Approved rows used: {len(approved['rows']) - len(unused)} of {len(approved['rows'])}")
    for r in unused:
        print(f"  ! approved row without a chart row: {r['brand']} {r['gender']} {r['measure']} {r['size']} "
              f"{r['body']} -> {r['ru']}")
    for key, size, want, got in checks:
        print(f"  ! {key} {size}: the tables' verdict differs from the decision record: {want} / now {got}")
    for n in notes:
        print(f"  note: {n}")
    seen = set()
    for k, s, e in rows:
        c = doc["charts"][k]
        sig = (c["brand"], c["gender"], c["measure"], s, tuple(e["body"]), e["ru"], e["basis"])
        if e["basis"] != "approved" and sig not in seen:
            seen.add(sig)
            print(f"  worked out ({e['basis']}): {c['brand']} {c['gender']} {c['measure']} {s} body "
                  f"{e['body'][0]:g}-{e['body'][1]:g}: old {old_rule(s)} -> {e['ru']} (accepted {e['ok']})")
    try:
        old = json.loads(rr.TABLE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = None
    diff = differences(old, doc)
    if old is None:
        print(f"No {rr.TABLE_FILE.name} yet.")
    else:
        print(f"{len(diff)} row(s) differ from {rr.TABLE_FILE.name}" + (":" if diff else "."))
        for d in diff[:60]:
            print(f"  {d}")
    if a.dry_run:
        print("Done (dry run). Nothing written.")
        return 0
    if old is not None and not diff:
        print("Done. The rules file is up to date (not rewritten).")
        return 0
    tmp = rr.TABLE_FILE.with_suffix(".tmp")
    tmp.write_text(dump(doc), encoding="utf-8")
    os.replace(tmp, rr.TABLE_FILE)
    print(f"Done. Wrote {rr.TABLE_FILE.name}. Now: python size_guides.py --no-hm-read (the photos), then python "
          "ru_size_rules.py --check.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
