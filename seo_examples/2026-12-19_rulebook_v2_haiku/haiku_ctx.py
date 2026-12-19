"""Build per-product rulebook context for the Haiku SEO test (read-only, no model call)."""
import json, os, re, collections, openpyxl
PACK = r"C:\Users\Tugberk\AppData\Local\Temp\ozon_seo_agent_test"
DUMP = r"C:\Users\Tugberk\AppData\Local\Temp\claude\s\175314792818\scratchpad\seo_dump_v2"
prods = json.load(open(os.path.join(PACK, "products.json"), encoding="utf-8"))
allowed = json.load(open(os.path.join(PACK, "allowed_values.json"), encoding="utf-8"))
wb = openpyxl.load_workbook(os.path.join(PACK, "Ozon_SEO_Rules_v2.xlsx"), read_only=True)

def table(name):
    rows = [list(r) for r in wb[name].iter_rows(values_only=True)]
    hi = next(i for i, r in enumerate(rows) if r and r[0] == "x")
    head = [str(h) if h is not None else "" for h in rows[hi]]
    out = []
    for r in rows[hi + 1:]:
        if not r or all(v in (None, "") for v in r): continue
        out.append({head[i]: r[i] for i in range(1, len(head)) if i < len(r)})
    return head[1:], out

CAT_H, CAT = table("Categories"); MAT_H, MAT = table("Matrix"); COPY_H, COPY = table("Copy"); Q_H, Q = table("Queries")

def stem(w):
    w = w.lower().replace("ё", "е")
    return w[:max(4, len(w) - 2)]

def rows_text(head, rows):
    lines = [" | ".join(head)]
    for r in rows:
        lines.append(" | ".join("" if r.get(h) is None else str(r.get(h)) for h in head))
    return "\n".join(lines)

def context(p):
    t = p["ozon_type"]["type_ru"]
    words = [w for w in re.findall(r"[А-Яа-яЁё]+", t)]
    stems = {stem(w) for w in words if len(w) > 3}
    shorts = [re.compile(r"(?<![а-яё])" + w.lower() + r"(?![а-яё])") for w in words if len(w) <= 3]
    hit = lambda txt: any(s_ in txt for s_ in stems) or any(r.search(txt) for r in shorts)
    keys = {c["Key"] for c in CAT if c.get("Product type · RU") == t}
    # related types: any rulebook type whose name or preferred noun shares a stem with the Ozon type
    for c in CAT:
        txt = f'{c.get("Product type · RU") or ""} {c.get("Preferred noun") or ""}'.lower().replace("ё", "е")
        if hit(txt): keys.add(c["Key"])
    cats = [c for c in CAT if c["Key"] in keys]
    mats = [m for m in MAT if m["Key"] in keys]
    copies = [c for c in COPY if c["Key"] in keys]
    qs = [q for q in Q if q.get("Key") in keys or
          hit(str(q.get("Exact query · RU") or "").lower().replace("ё", "е"))]
    qs.sort(key=lambda q: -(q.get("Popularity") or 0))
    a = allowed[p["allowed_fields_key"]]
    return {"keys": sorted(keys), "categories": rows_text(CAT_H, cats), "matrix": rows_text(MAT_H, mats),
            "copy": rows_text(COPY_H, copies), "queries": rows_text(Q_H, qs), "n_queries": len(qs),
            "allowed": json.dumps(a, ensure_ascii=False)}

if __name__ == "__main__":
    for p in prods:
        c = context(p)
        print(p["case"], p["ozon_type"]["type_ru"], c["keys"], "| cat", len(c["categories"]), "mat", len(c["matrix"]),
              "copy", len(c["copy"]), "q", c["n_queries"], len(c["queries"]), "allowed", len(c["allowed"]),
              "product", len(json.dumps(p, ensure_ascii=False)))
