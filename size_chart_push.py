"""
Adds the Russian size chart photos (size_guides.py) to live Ozon products (owner 2026-12-19).

Each live M&S / H&M offer gets the chart of its brand x gender x category (size_guides.chart_key) as its LAST
photo; its own photos and main photo stay as they are. Each chart is uploaded ONCE to the Yandex bucket
(media_storage.upload_shared_photo, key shared/size-charts/<sha16>.jpg) and that one URL goes on every offer of
the chart. Ozon copies each photo to its own server (ir.ozone.ru) within minutes, so the live record no
longer shows our URL: an offer the log (size_chart_push_log.jsonl) has as verified with the same chart URL is
skipped ("already has its chart"), so a re-run never adds a chart twice. A chart URL of ours still on the
record (not copied yet) is replaced. Known limit: after a chart is rebuilt (new file, new URL) the old copy on
Ozon can't be told apart from the offer's own photos, so a rebuilt chart would be added next to the old one;
remove the old one first (its position is the last photo at push time, `images_before` in the log).

Test 2026-12-19: MS-T57009282-BEIGE-44 (sku 5755810452) got ms_women_trousers; Ozon copied it within 3 min, no
error, moderation approved.

Ozon's /v3/product/import replaces the whole photo list, so every push sends the offer's full record with only
`images` changed (content_media.build_merged_import_item) and is verified by re-reading the offer
(content_media.push_one_and_verify). /v1/product/pictures/import is obsolete ("code 9").

Skipped (reported): offer_id outside the content scope (MS-..., HM-<10 digits>-...), no chart for its
category, already 15 photos (Ozon's limit, main photo counted), no live price.

  python size_chart_push.py                       plan only: counts per chart, size_chart_offers.csv
                                                  (offer_id, file, group: media_storage.py --csv input)
  python size_chart_push.py --upload              plan + upload the charts and check their public URLs
  python size_chart_push.py --apply --offer-id X  push one offer (the test)
  python size_chart_push.py --apply --limit N     push up to N offers (never over 20% of the remaining
                                                  daily_update quota)

Log: size_chart_push_log.jsonl (offer_id, chart, url, images_before, verified, status, errors).
"""
import argparse
import csv
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
GROUP = "size-charts"
MAX_IMAGES = 15
UPDATE_SHARE = 0.20
OFFERS_CSV = HERE / "size_chart_offers.csv"
PUSH_LOG = HERE / "size_chart_push_log.jsonl"


def chart_prefix(base_url):
    return f"{base_url.rstrip('/')}/shared/{GROUP}/"


def chart_for(record):
    """size_guides chart key of a live record, or None (another brand, no single gender, no clothing label)."""
    import daily_plan
    import size_guides as sg
    brand = daily_plan.brand_for_offer_id(record.get("offer_id") or "")
    if brand not in ("M&S", "H&M"):
        return None
    gender, label = sg.gender_of(record), sg.label_for_type(record.get("type_id"))
    if not gender or not label or label in sg.NOT_CLOTHING:
        return None
    return sg.chart_key(brand, gender, label)


def photo_count(record):
    imgs = [u for u in record.get("images") or [] if u]
    primary = record.get("primary_image")
    return len(set(imgs) | ({primary} if primary else set()))


def pushed_before(log_path=PUSH_LOG):
    """{(offer_id, url)} the log has as verified."""
    out = set()
    try:
        with open(log_path, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("verified"):
                    out.add((e.get("offer_id"), e.get("url")))
    except FileNotFoundError:
        pass
    return out


def chart_url(path, base_url):
    import media_storage
    return media_storage.public_url(media_storage.shared_key(path, GROUP), base_url)


def plan(records, charts, chart_dir, base_url, done=frozenset()):
    """records + manifest charts -> (rows, skips). rows: [{offer_id, chart, file, record}] of offers that can get
    their chart; skips: Counter of reasons. `done` = pushed_before(). Pure apart from reading the chart files."""
    import content_media as cm
    prefix = chart_prefix(base_url)
    rows, skips, urls = [], Counter(), {}
    for r in records:
        oid = r.get("offer_id") or ""
        key = chart_for(r)
        if not key:
            continue
        entry = charts.get(key)
        path = Path(chart_dir) / (entry or {}).get("file", "")
        if not entry or not path.is_file():
            skips["no chart for its category"] += 1
            continue
        try:
            cm.require_content_offer_id(oid)
        except ValueError:
            skips["offer_id outside the content scope"] += 1
            continue
        if path not in urls:
            urls[path] = chart_url(path, base_url)
        if (oid, urls[path]) in done:
            skips["already has its chart"] += 1
            continue
        others = [u for u in r.get("images") or [] if not str(u).startswith(prefix)]
        if photo_count({**r, "images": others}) >= MAX_IMAGES:
            skips[f"already {MAX_IMAGES} photos"] += 1
            continue
        rows.append({"offer_id": oid, "chart": key, "file": str(path), "record": r})
    return rows, skips


def new_images(record, url, base_url):
    """The offer's photo list with our chart last (an older chart of ours dropped)."""
    prefix = chart_prefix(base_url)
    return [u for u in record.get("images") or [] if u and not str(u).startswith(prefix)] + [url]


def has_image(url):
    return lambda rec: url in (rec.get("images") or []) or rec.get("primary_image") == url


def allowed_updates(limit_response, share=UPDATE_SHARE):
    du = (limit_response or {}).get("daily_update") or {}
    limit, usage = du.get("limit"), du.get("usage")
    if not isinstance(limit, (int, float)) or not isinstance(usage, (int, float)):
        return 0
    return max(0, int(max(0, int(limit) - int(usage)) * share))


def write_offers_csv(rows, path=OFFERS_CSV):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["offer_id", "file", "group"])
        for row in rows:
            w.writerow([row["offer_id"], row["file"], GROUP])


def upload_charts(rows, upload=None):
    """{chart file: public URL} for every chart file in rows, each uploaded (or found) once."""
    import media_storage
    upload = upload or (lambda f: media_storage.upload_shared_photo(f, GROUP))
    urls = {}
    for f in sorted({r["file"] for r in rows}):
        urls[f] = upload(f)
        print(f"  {Path(f).name}: {urls[f]}")
    return urls


def push(rows, urls, base_url, api_call, budget, log_path=PUSH_LOG, push_fn=None):
    """Pushes each row (at most `budget`), one offer at a time, verified by a re-read. -> (ok, failed)."""
    import content_media as cm
    push_fn = push_fn or cm.push_one_and_verify
    todo = rows[:budget]
    prices = cm.fetch_prices([r["offer_id"] for r in todo], api_call=api_call)
    ok = failed = 0
    for r in todo:
        oid, url = r["offer_id"], urls[r["file"]]
        entry = {"at": datetime.now().isoformat(timespec="seconds"), "offer_id": oid, "chart": r["chart"],
                 "url": url, "images_before": r["record"].get("images") or []}
        try:
            price = prices.get(oid)
            if not price or not str(price.get("price") or "").strip():
                raise ValueError("no live price")
            item = cm.build_merged_import_item(r["record"], price, images=new_images(r["record"], url, base_url))
            res = push_fn(item, has_image(url), api_call=api_call)
            entry.update(verified=res["verified"], status=res["status"], errors=res["errors"])
        except Exception as e:
            entry.update(verified=False, status="failed", errors=[str(e)])
        ok += entry["verified"]
        failed += not entry["verified"]
        print(f"  {'OK  ' if entry['verified'] else 'FAIL'} {oid} ({r['chart']})"
              + ("" if entry["verified"] else f": {entry['status']} {entry['errors']}"))
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return ok, failed


def main(argv=None):
    ap = argparse.ArgumentParser(description="Add the Russian size chart photos to live Ozon offers.")
    ap.add_argument("--upload", action="store_true", help="upload the charts to the Yandex bucket (no Ozon change)")
    ap.add_argument("--apply", action="store_true", help="push to Ozon (needs --offer-id or --limit)")
    ap.add_argument("--offer-id", action="append", default=[], help="only this offer (repeatable)")
    ap.add_argument("--limit", type=int, help="at most N offers")
    a = ap.parse_args(argv)
    if a.apply and not (a.offer_id or a.limit):
        ap.error("--apply needs --offer-id or --limit")

    import media_storage
    import size_guides as sg
    from ozon_client import call
    store = media_storage.require_yandex()

    manifest = sg.load_manifest() or {}
    charts = manifest.get("charts") or {}
    print(f"{len(charts)} chart(s) in {sg.MANIFEST.name}. Reading live offers from Ozon (read-only)...")
    records = sg.read_live_records(call)
    if a.offer_id:
        want = set(a.offer_id)
        records = [r for r in records if r.get("offer_id") in want]
        missing = want - {r.get("offer_id") for r in records}
        if missing:
            print(f"Not live on Ozon: {', '.join(sorted(missing))}")
    rows, skips = plan(records, charts, sg.OUT_DIR, store.PUBLIC_BASE_URL, done=pushed_before())
    if a.limit:
        rows = rows[:a.limit]
    by_chart = Counter(r["chart"] for r in rows)
    for key in sorted(by_chart):
        print(f"  {key}: {by_chart[key]} offer(s)")
    print(f"{len(rows)} offer(s) can get their chart" + (f"; skipped: {dict(skips)}" if skips else "") + ".")
    write_offers_csv(rows)
    print(f"Wrote {OFFERS_CSV.name} (media_storage.py --csv input).")
    if not rows or not (a.upload or a.apply):
        print("Done (plan only). Nothing uploaded, nothing sent to Ozon.")
        return 0

    print("Uploading charts (one copy each) and checking their public URLs...")
    urls = upload_charts(rows)
    if not a.apply:
        print(f"Done. {len(urls)} chart(s) in the bucket; nothing sent to Ozon.")
        return 0

    budget = allowed_updates(call("/v4/product/info/limit", {}))
    print(f"daily_update allowance ({int(UPDATE_SHARE * 100)}% of what remains): {budget}")
    if budget < len(rows):
        print(f"Only the first {budget} of {len(rows)} offer(s) are pushed today.")
    ok, failed = push(rows, urls, store.PUBLIC_BASE_URL, call, budget)
    print(f"Done. Size charts: {ok} offer(s) updated and verified, {failed} failed (log {PUSH_LOG.name}).")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
