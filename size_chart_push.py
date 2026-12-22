"""
The size edit of live Ozon products (owner 2026-12-19): each M&S / H&M listing gets, in ONE product edit,
  1. the Russian size chart photo of its brand x gender x category (size_guides.py) as its LAST photo, and
  2. its Russian size (attribute 4295) by the approved rules (ru_size_rules.py), where the rules change it.
Owner: "we will do all these changes but we will edit other things with the product same day to stay under edit
limit". One edit a listing, not two: the charts show the new sizes, so a chart never goes on a listing whose size
still waits, and a size never changes without its page.

PLAN ONLY unless --apply. Nothing here runs on a schedule.

A whole Ozon page in one run, never part of one: the listings whose size changes first, in an order in which no
step makes two different brand sizes of one colour share a Russian size (ru_size_rules.push_order), then the
page's other listings (chart only). One colour of a page (the size tiles a buyer sees together) waits completely
(no chart, no size) when one of its size changes can't be sent: an old-style offer id outside the checked edit's
scope (MARKS-, SML-, HM1- ...), a size Ozon does not list, no safe order; so does a colour the rules hold
themselves (two brand sizes would share a size). If a listing's edit fails, the rest of that colour's size
changes wait for the next run.

Photos: each chart is uploaded ONCE to the Yandex bucket (media_storage.upload_shared_photo, key
shared/size-charts/<sha16>.jpg) and that one URL goes on every listing of the chart; a listing's own photos and
main photo stay. Ozon copies each photo to its own server (ir.ozone.ru) within minutes, so the live record no
longer shows our URL: a listing the log has as verified with the same chart URL is skipped ("already has its
chart"). After a chart is rebuilt (new file, new URL) the old copy is replaced: it is the photo after the ones the
listing had at that push (the log's images_before / images_sent); a listing that has exactly those photos again
lost its chart since and simply gets the new one; when the photo list changed in any other way, the listing is
skipped and reported instead of getting two charts. A log line with removal_verified (a chart taken off a
listing on purpose) cancels the pushes logged before it for that listing.

Ozon's /v3/product/import replaces the whole record, so every edit sends the listing's full live record with
only `images` and attribute 4295 changed (content_media.build_merged_import_item) and is verified by re-reading
it (content_media.push_one_and_verify): the chart is on the record and the Russian size is the new one.
/v1/product/pictures/import is obsolete ("code 9").

A run lasts hours (about 5 s a listing), so nothing is sent from the run's first read: just before a page is
pushed its listings are read again and the page is planned again from that read (refresh_page), under the
price-push lock of task #432 (price_push.lock, from the page's price read to its last edit; the price job
still pushing after 45 min ends the run). An edit therefore carries the listing's record, price and crossed-out
price of that minute, and never undoes what another job changed since the plan (a description, a price step, a
page merge). A page that is no longer the planned one (a listing gone or moved) waits for the next run.
Other jobs re-import listings from their own reads too (05:00-10:00: lookalike merge, error fixer, content
job): an edit made while one of them holds an older read can be undone by it and then shows in the next plan
again, so run this after 10:00.

Skipped for the chart (reported): no chart for its category, a chart built before the size rules, already 15
photos (Ozon's limit, main photo counted), offer id outside the scope, and a listing whose own size is an age
("18-24 Ay", "7-8 Yaş": about 200 children's and baby products are filed as adult clothing; an adult size chart
would be wrong on them, and the size rules leave them alone too). A listing that can't get a chart still gets
its size.

  python size_chart_push.py                       plan only: what would change, size_edit_plan.csv (every edit)
                                                  and size_chart_offers.csv (media_storage.py --csv input)
  python size_chart_push.py --upload              plan + upload the charts and check their public URLs
  python size_chart_push.py --offer-id X          plan of one page only: the whole Ozon page of listing X
  python size_chart_push.py --apply --offer-id X  the test: that page's edits (repeatable)
  python size_chart_push.py --apply --limit N     up to N listings, whole pages only
      --share PCT    share of what is left of Ozon's daily edit limit (daily_update) this run may use
                     (default 20, at most 90)

EVERY --apply is refused (exit 2, before any read) until ru_size_rules.NEW_PRODUCTS_LIVE is True: that switch is
the owner's go. This edit changes live listings' Russian sizes, and new listings must get the same sizes from
the day the live ones change. The one-page test comes after the switch, not before it.

Test 2026-12-19 11:25 (chart only, before the size rules): MS-T57009282-BEIGE-44 (sku 5755810452) got
ms_women_trousers; Ozon copied it within 3 min, no error, moderation approved. That old-design chart was taken
off again at 17:22 (the log's removal line), so no listing carries a chart now.

Log: size_chart_push_log.jsonl, one line per edit: at, offer_id, chart, url, images_before, images_sent,
verified, status, errors, and for a size change page, ru_size (the brand size), ru_before, ru_after. Undo of a
size: the same edit with ru_before.
"""
import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
GROUP = "size-charts"
MAX_IMAGES = 15
UPDATE_SHARE = 0.20
MAX_SHARE = 0.90
OFFERS_CSV = HERE / "size_chart_offers.csv"
EDIT_PLAN_CSV = HERE / "size_edit_plan.csv"
PUSH_LOG = HERE / "size_chart_push_log.jsonl"
RU_SIZE_ATTR = 4295

SKIP_OLD_CHART = "an older size chart on it can't be told apart (its photos changed since)"
SKIP_OLD_RULES = "its chart was built before the size rules (run python size_guides.py --no-hm-read)"
SKIP_KIDS = "its size is an age in months / years (a children's product filed as adult): no adult chart"
WAIT_CHANGED = "its page is not the one the plan read any more (a listing gone or moved) - next run"
MORNING_JOBS = (5, 10)      # 05:00-10:00: price job, lookalike merge, error fixer, content job
WAIT_SCOPE = "a listing of the page has an old-style offer id the checked edit can't send"
WAIT_NO_ID = "Ozon's size list does not have the new Russian size"
WAIT_ORDER = "no order of edits keeps the page's sizes apart"
WAIT_CLASH = "two brand sizes of the page would get the same Russian size"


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


def _log_lines(log_path):
    try:
        with open(log_path, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict):
                    yield e
    except FileNotFoundError:
        return


def pushed_before(log_path=PUSH_LOG):
    """{(offer_id, url)} the log has as verified. A later line that says the chart was taken off that listing
    again (removal_verified) cancels them: the listing counts as never pushed."""
    done = set()
    for e in _log_lines(log_path):
        if e.get("removal_verified"):
            done = {d for d in done if d[0] != e.get("offer_id")}
        elif e.get("verified"):
            done.add((e.get("offer_id"), e.get("url")))
    return done


def last_chart_pushes(log_path=PUSH_LOG):
    """{offer_id: the last verified log entry that put a chart on it}, without the listings whose chart a later
    line took off again (removal_verified)."""
    last = {}
    for e in _log_lines(log_path):
        if e.get("removal_verified"):
            last.pop(e.get("offer_id"), None)
        elif e.get("verified") and e.get("url"):
            last[e.get("offer_id")] = e
    return last


def _photos_before(entry, base_url):
    """The listing's own photos at the edit `entry` logged (the chart it added not counted), or None when the
    entry does not say: images_sent without its last one; older log lines: images_before."""
    prefix = chart_prefix(base_url)
    sent = entry.get("images_sent")
    if sent:
        return list(sent[:-1])
    if isinstance(entry.get("images_before"), list):
        return [u for u in entry["images_before"] if u and not str(u).startswith(prefix)]
    return None


def old_chart_index(record, entry, base_url):
    """Where the chart an earlier edit added sits in the listing's photo list now, or None when the list is no
    longer the one that edit left. Ozon's copy of the chart has no URL of ours: it is the photo right after the
    ones the listing had then."""
    kept = _photos_before(entry, base_url)
    imgs = [u for u in record.get("images") or [] if u]
    if kept is not None and len(imgs) == len(kept) + 1 and imgs[:len(kept)] == kept:
        return len(kept)
    return None


def old_chart_gone(record, entry, base_url):
    """True when the listing has exactly the photos it had before that edit again: the chart it added was taken
    off since (by hand, or by an edit this log does not know), so there is nothing to replace."""
    kept = _photos_before(entry, base_url)
    return kept is not None and [u for u in record.get("images") or [] if u] == kept


KIDS_SIZE_RE = re.compile(r"\b(ay|yaş)\b", re.I)          # M&S: "18-24 Ay (UK 18-24)", "7-8 Yaş (UK 7-8 Y)"
KIDS_TOKEN_RE = re.compile(r"\d(ay|yaş)$", re.I)           # the offer id's size token: "...-18-24Ay", "...-7-8Yaş"


def kids_size(record):
    """True when the listing's own size is an age in months (Ay) or years (Yaş): a children's product, whatever
    category it was filed under. Read from the maker size (9533), else from the offer id's last part."""
    maker = ""
    for a in record.get("attributes") or []:
        if a.get("id") == 9533 and a.get("values"):
            maker = str(a["values"][0].get("value") or "")
    token = str(record.get("offer_id") or "").rsplit("-", 1)[-1]
    return bool(KIDS_SIZE_RE.search(maker) or KIDS_TOKEN_RE.search(token))


def chart_url(path, base_url):
    import media_storage
    return media_storage.public_url(media_storage.shared_key(path, GROUP), base_url)


NO_CHART = "no chart for its category"


def chart_file(entry, chart_dir, rules_date=None):
    """A manifest chart entry -> (its JPEG's path, None) when a listing may get it, else (None, why not): no
    entry / no file, or (rules_date given) a chart of a category with a body-size rule that was built with
    other size rules. Shared by the size edit's plan and the new products job (task #441)."""
    path = Path(chart_dir) / (entry or {}).get("file", "")
    if not entry or not path.is_file():
        return None, NO_CHART
    if rules_date is not None and entry.get("ru_rules") != rules_date:
        import ru_size_rules as rr
        if rr.measure_for(entry.get("gender"), entry.get("category")):
            return None, SKIP_OLD_RULES
    return path, None


def plan(records, charts, chart_dir, base_url, done=frozenset(), last=None, rules_date=None):
    """records + manifest charts -> (rows, skips). rows: [{offer_id, chart, file, record, drop_image}] of offers
    that can get their chart; skips: Counter of reasons. `done` = pushed_before(); `last` = last_chart_pushes()
    (an offer that carries an older chart gets it replaced: drop_image = its place in the photo list);
    `rules_date` = the size rules' date: a chart of a category with a body-size rule built with other rules is
    not used. Pure apart from reading the chart files."""
    import content_media as cm
    prefix = chart_prefix(base_url)
    rows, skips, urls = [], Counter(), {}
    for r in records:
        oid = r.get("offer_id") or ""
        key = chart_for(r)
        if not key:
            continue
        path, why = chart_file(charts.get(key), chart_dir, rules_date)
        if why:
            skips[why] += 1
            continue
        if kids_size(r):
            skips[SKIP_KIDS] += 1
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
        images = [u for u in r.get("images") or [] if u]
        drop = None
        prev = (last or {}).get(oid)
        if prev and prev.get("url") != urls[path] and not any(str(u).startswith(prefix) for u in images):
            drop = old_chart_index(r, prev, base_url)
            if drop is None and not old_chart_gone(r, prev, base_url):
                skips[SKIP_OLD_CHART] += 1
                continue
        others = [u for i, u in enumerate(images) if not str(u).startswith(prefix) and i != drop]
        if photo_count({**r, "images": others}) >= MAX_IMAGES:
            skips[f"already {MAX_IMAGES} photos"] += 1
            continue
        rows.append({"offer_id": oid, "chart": key, "file": str(path), "record": r, "drop_image": drop})
    return rows, skips


def new_images(record, url, base_url, drop=None):
    """The offer's photo list with our chart last (an older chart of ours dropped: by its URL, or the photo at
    index `drop`, Ozon's copy of it)."""
    prefix = chart_prefix(base_url)
    return [u for i, u in enumerate(u for u in record.get("images") or [] if u)
            if not str(u).startswith(prefix) and i != drop] + [url]


def has_image(url):
    return lambda rec: url in (rec.get("images") or []) or rec.get("primary_image") == url


# Attributes another approved change may NOT carry in the size edit (`extra`): the listing's identity and size
# (the edit sets 4295 itself), and 10096 / 4655, which the SEO rulebook v3 keeps review-only.
EXTRA_FORBIDDEN = {8292: "Ozon page key", 31: "brand", 8229: "type", 9163: "gender", 9024: "article",
                   RU_SIZE_ATTR: "Russian size (set by this edit)", 9533: "maker size",
                   10096: "base colour (review only)", 4655: "care (review only)"}


def _norm_text(v):
    return str(v or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def has_attr_values(attr_id, values):
    """Verification check: the listing's attribute carries exactly these values (dictionary ids when the values
    have them, else the text, CRLF and outer spaces ignored)."""
    ids = sorted(v["dictionary_value_id"] for v in values if v.get("dictionary_value_id"))

    def check(rec):
        for a in rec.get("attributes") or []:
            if a.get("id") == attr_id:
                got = a.get("values") or []
                if ids:
                    return sorted(v.get("dictionary_value_id") for v in got) == ids
                return [_norm_text(v.get("value")) for v in got] == [_norm_text(v.get("value")) for v in values]
        return not values
    return check


def extra_overrides(extra):
    """{attr_id: [values]} of another approved change -> the same with int ids. Raises ValueError for an attribute
    this edit may not carry (EXTRA_FORBIDDEN) or values that are not a list of {value[, dictionary_value_id]}."""
    out = {}
    for k, vals in (extra or {}).items():
        aid = int(k)
        if aid in EXTRA_FORBIDDEN:
            raise ValueError(f"attribute {aid} ({EXTRA_FORBIDDEN[aid]}) can't ride along in the size edit")
        if not isinstance(vals, list) or not all(isinstance(v, dict) and "value" in v for v in vals):
            raise ValueError(f"attribute {aid}: values must be a list of {{'value': ..}} dicts")
        out[aid] = vals
    return out


def live_values(record, attr_id):
    for a in record.get("attributes") or []:
        if a.get("id") == attr_id:
            return a.get("values") or []
    return []


def has_ru_size(size, value_id):
    """Verification check: the listing's Russian size is `size` (Ozon sometimes answers the dictionary id with an
    empty text, so the id counts too)."""
    def check(rec):
        for a in rec.get("attributes") or []:
            if a.get("id") == RU_SIZE_ATTR:
                vals = a.get("values") or []
                return len(vals) == 1 and (str(vals[0].get("value")) == str(size)
                                           or (value_id is not None and vals[0].get("dictionary_value_id") == value_id))
        return False
    return check


def allowed_updates(limit_response, share=UPDATE_SHARE):
    du = (limit_response or {}).get("daily_update") or {}
    limit, usage = du.get("limit"), du.get("usage")
    if not isinstance(limit, (int, float)) or not isinstance(usage, (int, float)):
        return 0
    return max(0, int(max(0, int(limit) - int(usage)) * share))


# --- the Russian size changes and the pages -----------------------------------------------------------

def unit_key(record):
    """The Ozon page a listing is pushed with (model id, else its 8292 key); a listing without one is alone."""
    import ru_size_rules as rr
    return rr.page_of(record)[0] or ("", record.get("offer_id") or "")


def combined_plan(records, chart_rows, table=None, lookup=None, size_rows=None):
    """The chart rows plus the Russian size changes of the same live records -> (units, report).

    units: [[row, ...]], one list per Ozon page, in push order: the listings whose Russian size changes (per
    colour in ru_size_rules.push_order), then the page's listings that only get their chart. row = a chart row
    (chart / file None when the listing only changes its size) + "page" + "ru": None or {cur, new, size,
    value_id, group}. A colour of a page (the size tiles a buyer sees together) of which one size change can't be
    sent, or whose sizes the rules hold, is left out whole: no chart where the sizes wait.
    report: {listings, pages, pages_with_sizes, sizes, sizes_with_chart, sizes_only, charts_only, waiting
    {reason: {pages, listings, charts}}, not_looked_at {reason: n}}.
    lookup(size, type_id) -> Ozon's dictionary value id or None (default: the ids the live listings carry, else
    Ozon's list for the type, a read-only call). Changes nothing."""
    import content_media as cm
    import ru_size_rules as rr
    skipped = Counter()
    if size_rows is None:
        size_rows, skipped = rr.plan(records, table)
    if lookup is None:
        known = rr.value_ids(records)
        lookup = lambda size, type_id: rr.value_id_for(size, type_id, known)   # noqa: E731
    rec_of, group_of, members = {}, {}, defaultdict(list)
    for r in records:
        oid = r.get("offer_id")
        page, colour = rr.page_of(r)
        rec_of[oid] = r
        group_of[oid] = (page, colour) if page else ("", oid)
        members[unit_key(r)].append(oid)
    chart_of = {r["offer_id"]: r for r in chart_rows}
    waiting = {}                                    # (page, colour) -> reason: its sizes change together or not
    for row in size_rows:
        if row["held"]:
            waiting.setdefault(group_of[row["offer_id"]], WAIT_CLASH)
    ordered = defaultdict(list)                     # page -> [(group, plan row, value id)]
    for group, g in sorted(rr.page_groups(records, size_rows).items(), key=lambda x: str(x[0])):
        reason, ids = "", {}
        for row in g["changes"]:
            try:
                cm.require_content_offer_id(row["offer_id"])
            except ValueError:
                reason = WAIT_SCOPE
                break
            ids[row["offer_id"]] = lookup(str(row["new"]), row["type_id"])
            if not ids[row["offer_id"]]:
                reason = WAIT_NO_ID
                break
        if not reason:
            order, stuck = rr.push_order(g["changes"], g["others"])
            if stuck:
                reason = WAIT_ORDER
            else:
                ordered[group[0] or group] += [(group, row, ids[row["offer_id"]]) for row in order]
        if reason:
            waiting.setdefault(group, reason)
    units, seen = [], set()
    count = Counter()
    for r in records:
        page = unit_key(r)
        if page in seen:
            continue
        seen.add(page)
        rows, done = [], set()
        for group, row, value_id in ordered.get(page, []):
            oid = row["offer_id"]
            base = chart_of.get(oid) or {"offer_id": oid, "chart": None, "file": None, "record": rec_of[oid],
                                         "drop_image": None}
            rows.append({**base, "page": row["page"], "ru": {
                "cur": row["cur"], "new": row["new"], "size": row["size"], "value_id": value_id,
                "group": group}})
            done.add(oid)
            count["sizes_with_chart" if base["file"] else "sizes_only"] += 1
        for oid in members[page]:
            if oid in chart_of and oid not in done and group_of[oid] not in waiting:
                rows.append({**chart_of[oid], "page": "" if isinstance(page, tuple) else page, "ru": None})
                count["charts_only"] += 1
        if rows:
            units.append(rows)
            count["pages"] += 1
            count["pages_with_sizes"] += bool(ordered.get(page))
    changing = Counter(group_of[row["offer_id"]] for row in size_rows if row["new"] != row["cur"] or row["held"])
    charts_in = Counter(group_of[oid] for oid in chart_of)
    wait, wait_pages = {}, defaultdict(set)
    for group, reason in waiting.items():
        w = wait.setdefault(reason, {"pages": 0, "listings": 0, "charts": 0})
        wait_pages[reason].add(group[0] or group)
        w["pages"] = len(wait_pages[reason])
        w["listings"] += changing.get(group, 0)
        w["charts"] += charts_in.get(group, 0)
    report = {"listings": len(records), "pages": count["pages"], "pages_with_sizes": count["pages_with_sizes"],
              "sizes": count["sizes_with_chart"] + count["sizes_only"],
              "sizes_with_chart": count["sizes_with_chart"], "sizes_only": count["sizes_only"],
              "charts_only": count["charts_only"], "waiting": wait,
              "not_looked_at": dict(skipped.most_common())}
    return units, report


def take_units(units, n):
    """Whole pages that fit into n edits, in order (a page that does not fit waits; smaller later ones go)."""
    out, used = [], 0
    for u in units:
        if used + len(u) <= n:
            out.append(u)
            used += len(u)
    return out


def flat(units):
    return [r for u in units for r in u]


def write_offers_csv(rows, path=OFFERS_CSV):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["offer_id", "file", "group"])
        for row in rows:
            if row.get("file"):
                w.writerow([row["offer_id"], row["file"], GROUP])


def write_edit_plan(units, path=EDIT_PLAN_CSV):
    """Every planned edit, in push order: one line a listing."""
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["page_no", "ozon_page", "offer_id", "chart", "replaces_old_chart", "brand_size", "ru_size_now",
                    "ru_size_new"])
        for n, unit in enumerate(units, 1):
            for r in unit:
                ru = r.get("ru") or {}
                w.writerow([n, r.get("page") or "", r["offer_id"], r.get("chart") or "",
                            "yes" if r.get("drop_image") is not None else "", ru.get("size", ""),
                            ru.get("cur", ""), ru.get("new", "")])


def upload_charts(rows, upload=None):
    """{chart file: public URL} for every chart file in rows, each uploaded (or found) once."""
    import media_storage
    upload = upload or (lambda f: media_storage.upload_shared_photo(f, GROUP))
    urls = {}
    for f in sorted({r["file"] for r in rows if r.get("file")}):
        urls[f] = upload(f)
        print(f"  {Path(f).name}: {urls[f]}")
    return urls


def push_row(r, url, base_url, price, api_call, push_fn, extra=None):
    """One listing's edit -> its log entry. The chart (when the row has one) goes last in the photo list, the
    Russian size (when the row changes it) is set by its dictionary value; everything else is the live record.
    `extra` {attr_id: [values]}: another approved change of the same listing (e.g. its SEO fields) that rides
    along in the same edit (one daily_update), verified on the re-read like the size; the log keeps each one's
    live values before (`extra_before`, the undo) and the values sent (`extra_after`)."""
    import content_media as cm
    record, ru = r["record"], r.get("ru")
    entry = {"at": datetime.now().isoformat(timespec="seconds"), "offer_id": r["offer_id"], "chart": r.get("chart"),
             "url": url, "images_before": record.get("images") or []}
    if ru:
        entry.update(page=r.get("page"), ru_size=ru["size"], ru_before=ru["cur"], ru_after=ru["new"])
    try:
        if not price or not str(price.get("price") or "").strip():
            raise ValueError("no live price")
        more = extra_overrides(extra)
        if more:
            entry.update(extra_before={str(a): live_values(record, a) for a in more},
                         extra_after={str(a): v for a, v in more.items()})
        images = new_images(record, url, base_url, r.get("drop_image")) if url else None
        overrides = dict(more)
        if ru:
            overrides[RU_SIZE_ATTR] = [{"dictionary_value_id": ru["value_id"], "value": str(ru["new"])}]
        item = cm.build_merged_import_item(record, price, images=images, attr_overrides=overrides or None)
        entry["images_sent"] = item["images"]
        checks = (([has_image(url)] if url else []) + ([has_ru_size(ru["new"], ru["value_id"])] if ru else [])
                  + [has_attr_values(a, v) for a, v in more.items()])
        res = push_fn(item, checks[0] if len(checks) == 1 else checks, api_call=api_call)
        entry.update(verified=bool(res["verified"]), status=res["status"], errors=res["errors"])
    except Exception as e:
        entry.update(verified=False, status="failed", errors=[str(e)])
    return entry


def _say(entry, r):
    ru = r.get("ru")
    what = " + ".join(x for x in [r.get("chart") or "", f"size {ru['cur']} -> {ru['new']}" if ru else ""] if x)
    print(f"  {'OK  ' if entry['verified'] else 'FAIL'} {r['offer_id']} ({what})"
          + ("" if entry["verified"] else f": {entry['status']} {entry['errors']}"))


def _write(entry, log_path):
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def push(rows, urls, base_url, api_call, budget, log_path=PUSH_LOG, push_fn=None):
    """Pushes each row (at most `budget`), one offer at a time, verified by a re-read. -> (ok, failed)."""
    import content_media as cm
    push_fn = push_fn or cm.push_one_and_verify
    todo = rows[:budget]
    prices = cm.fetch_prices([r["offer_id"] for r in todo], api_call=api_call)
    ok = failed = 0
    for r in todo:
        entry = push_row(r, urls[r["file"]] if r.get("file") else None, base_url, prices.get(r["offer_id"]),
                         api_call, push_fn)
        ok += entry["verified"]
        failed += not entry["verified"]
        _say(entry, r)
        _write(entry, log_path)
    return ok, failed


def refresh_page(unit, page_ids, replan, api_call=None):
    """The page's rows planned again from a read made NOW. A run lasts hours and Ozon's import replaces the whole
    record, so an edit built from the run's first read would undo what another job changed on the listing since
    (a description, a price step, a page merge). `page_ids` {page: [every live offer id of it at the plan]},
    `replan(records) -> units`. -> the rows to push (none: nothing is left to do), or None when the page is not
    the planned one any more: a listing gone (archived), or moved to another page."""
    import content_media as cm
    page = unit_key(unit[0]["record"])
    ids = list(page_ids.get(page) or [r["offer_id"] for r in unit])
    fresh = cm.fetch_attributes(ids, api_call=api_call)
    records = [fresh[o] for o in ids if o in fresh]
    if len(records) != len(ids) or any(unit_key(r) != page for r in records):
        return None
    units = replan(records)
    if len(units) > 1:
        return None
    return units[0] if units else []


def take_price_lock(wait_s=None, **kw):
    """Task #432's price-push lock for one page, from its price read to its last edit: an edit never carries a
    price the price job is about to change. -> True when taken (also when the lock file can't be used at all);
    False when the price job still held it after the wait (45 min)."""
    import price_push_lock as ppl
    got, _ = ppl.hold_for_prices(
        "size_chart_push", ppl.CONTENT_PRICE_LOCK_WAIT_S if wait_s is None else wait_s,
        waiting_text=lambda i: f"  waiting for the price job's push (lock since {ppl._since(i)})", **kw)
    return got


def release_price_lock():
    import price_push_lock as ppl
    ppl.release()


def morning_note(now=None):
    """One line when a push starts while the morning jobs run, else ""."""
    hour = (now or datetime.now()).hour
    if MORNING_JOBS[0] <= hour < MORNING_JOBS[1]:
        return ("Note: 05:00-10:00 the lookalike merge, the error fixer and the content job re-import listings from "
                "their own earlier reads and can undo an edit made now (it then shows in the next plan again). "
                "Best run after 10:00.")
    return ""


def _ready(unit, urls, refresh, room, api_call):
    """The page's rows and their live prices, read just now -> (rows, prices, ""), or (None, None, why the page
    waits). A read that fails (Ozon, the network) makes the page wait; the run goes on."""
    import content_media as cm
    try:
        rows = refresh(unit) if refresh else unit
        if rows is None:
            return None, None, WAIT_CHANGED
        if any(r.get("file") and r["file"] not in urls for r in rows):
            return None, None, "a chart of it is not in the bucket yet - next run"
        if len(rows) > room:
            return None, None, "no room left in today's edits - next run"
        return rows, (cm.fetch_prices([r["offer_id"] for r in rows], api_call=api_call) if rows else {}), ""
    except Exception as e:
        return None, None, f"not read ({type(e).__name__}: {str(e)[:120]}) - next run"


def push_units(units, urls, base_url, api_call, budget, log_path=PUSH_LOG, push_fn=None, refresh=None, lock=None,
               extra=None):
    """Pushes whole pages (take_units: never part of one) inside `budget` edits, one listing at a time, each
    verified by a re-read. Per page: `lock` = (take, release), the price-push lock, held from the page's price
    read to its last edit (take() False = the price job is still pushing: no more edits this run), and
    `refresh(unit)` = the page's rows planned again from a read made just now (refresh_page; None = the page
    changed, it waits), so no edit carries a record or a price from the start of the run. Without them (tests,
    a caller that just read) the rows are pushed as given. When a size change fails, the other size changes of
    its page and colour wait for the next run: their order counted on it. A log line that can't be written
    stops the run (the log is how the next run knows a listing has its chart). `extra` {offer_id: {attr_id:
    [values]}}: other approved changes that ride along in each listing's edit (push_row). -> (ok, failed,
    waited)."""
    import content_media as cm
    push_fn = push_fn or cm.push_one_and_verify
    ok = failed = waited = used = 0
    stopped = False
    for unit in take_units(units, budget):
        name = f"page of {unit[0]['offer_id']}"
        if stopped:
            waited += len(unit)
            continue
        if lock and not lock[0]():
            print("Price job still pushing after the wait - no more size edits this run")
            stopped = True
            waited += len(unit)
            continue
        try:
            rows, prices, why = _ready(unit, urls, refresh, budget - used, api_call)
            if rows is None:
                print(f"  WAIT {name}: {why}")
                waited += len(unit)
                continue
            if len(rows) != len(unit):
                print(f"  {name}: {len(rows)} edit(s) now (the plan had {len(unit)})")
            used += len(rows)
            broken = set()
            for r in rows:
                ru = r.get("ru")
                if ru and ru["group"] in broken:
                    waited += 1
                    print(f"  WAIT {r['offer_id']}: an earlier edit of its page failed - next run")
                    continue
                entry = push_row(r, urls[r["file"]] if r.get("file") else None, base_url,
                                 prices.get(r["offer_id"]), api_call, push_fn, (extra or {}).get(r["offer_id"]))
                ok += entry["verified"]
                failed += not entry["verified"]
                if ru and not entry["verified"]:
                    broken.add(ru["group"])
                _say(entry, r)
                _write(entry, log_path)
        finally:
            if lock:
                lock[1]()
    return ok, failed, waited


def plan_lines(report, skips, budget=None, share=UPDATE_SHARE):
    """The plan as text lines. Pure."""
    edits = report["sizes"] + report["charts_only"]
    lines = [f"{edits:,} listing(s) to edit on {report['pages']:,} Ozon page(s), one edit each:",
             f"  Russian size changes: {report['sizes']:,} on {report['pages_with_sizes']:,} page(s) "
             f"({report['sizes_with_chart']:,} with their chart in the same edit, {report['sizes_only']:,} "
             "size only)",
             f"  chart only (the size is already right): {report['charts_only']:,}"]
    for reason, w in sorted(report["waiting"].items(), key=lambda x: -x[1]["pages"]):
        lines.append(f"  waiting, not touched: one colour or more of {w['pages']:,} page(s) - {reason} "
                     f"({w['listings']:,} size change(s), {w['charts']:,} chart(s))")
    if skips:
        lines.append("  no chart: " + "; ".join(f"{n:,} {k}" for k, n in sorted(skips.items(), key=lambda x: -x[1])))
    if budget is not None:
        days = -(-edits // budget) if budget else None
        lines.append(f"  Ozon's daily edit limit: {budget:,} edit(s) at {int(round(share * 100))}% of what is left "
                     "today" + (f" -> about {days} day(s) at this rate" if days else " -> nothing can go today"))
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description="The size edit: Russian size chart photo + Russian size (4295) by the "
                                             "approved rules, one edit a listing. Plan only without --apply.")
    ap.add_argument("--upload", action="store_true", help="upload the charts to the Yandex bucket (no Ozon change)")
    ap.add_argument("--apply", action="store_true", help="push to Ozon (needs --offer-id or --limit)")
    ap.add_argument("--offer-id", action="append", default=[], help="only the Ozon page of this listing (repeatable)")
    ap.add_argument("--limit", type=int, help="at most N listings (whole pages)")
    ap.add_argument("--share", type=float, default=UPDATE_SHARE * 100,
                    help="percent of what is left of Ozon's daily edit limit this run may use (default 20, max 90)")
    ap.add_argument("--extra-attrs", metavar="FILE",
                    help="JSON {offer_id: {attr_id: [values]}}: other approved changes (e.g. SEO fields) that ride "
                         "along in the same edit of those listings; needs --offer-id")
    a = ap.parse_args(argv)
    if a.apply and not (a.offer_id or a.limit):
        ap.error("--apply needs --offer-id or --limit")
    extra = {}
    if a.extra_attrs:
        if not a.offer_id:
            ap.error("--extra-attrs needs --offer-id (the pages those changes were approved for)")
        try:
            extra = json.loads(Path(a.extra_attrs).read_text(encoding="utf-8"))
            for oid, attrs in extra.items():
                extra_overrides(attrs)
        except (OSError, ValueError) as e:
            ap.error(f"--extra-attrs {a.extra_attrs}: {e}")
    if not 0 < a.share <= MAX_SHARE * 100:
        ap.error(f"--share must be above 0 and at most {int(MAX_SHARE * 100)}")
    share = a.share / 100

    import media_storage
    import ru_size_rules as rr
    import size_guides as sg
    from ozon_client import call
    if a.apply and not rr.NEW_PRODUCTS_LIVE:
        print("Not started, nothing sent to Ozon: ru_size_rules.NEW_PRODUCTS_LIVE is False. This edit changes live "
              "listings' Russian sizes to the rules approved on 2026-12-19 and adds the chart that shows them; it "
              "waits for the owner's go. On the go: set NEW_PRODUCTS_LIVE to True (commit + push), so tonight's "
              "new listings get the same sizes; then the one-page test (--apply --offer-id X), then --apply "
              "--limit N. Without --apply this prints the plan.")
        return 2
    store = media_storage.require_yandex()
    table = rr.load_table()

    manifest = sg.load_manifest() or {}
    charts = manifest.get("charts") or {}
    print(f"{len(charts)} chart(s) in {sg.MANIFEST.name}, size rules of {table.get('rules_date')}. Reading live "
          "offers from Ozon (read-only)...")
    records = sg.read_live_records(call)
    known = rr.value_ids(records)                    # the size ids the live listings carry (before any filter)
    lookup = lambda size, type_id: rr.value_id_for(size, type_id, known)   # noqa: E731
    if a.offer_id:
        want = set(a.offer_id)
        missing = want - {r.get("offer_id") for r in records}
        if missing:
            print(f"Not live on Ozon: {', '.join(sorted(missing))}")
        pages = {unit_key(r) for r in records if r.get("offer_id") in want}
        records = [r for r in records if unit_key(r) in pages]
    done, last = pushed_before(PUSH_LOG), last_chart_pushes(PUSH_LOG)

    def chart_rows(recs):
        return plan(recs, charts, sg.OUT_DIR, store.PUBLIC_BASE_URL, done=done, last=last,
                    rules_date=table.get("rules_date"))

    rows, skips = chart_rows(records)
    units, report = combined_plan(records, rows, table, lookup=lookup)
    page_ids = defaultdict(list)                     # every live listing of a page: its fresh read before the push
    for r in records:
        page_ids[unit_key(r)].append(r.get("offer_id"))
    try:
        budget = allowed_updates(call("/v4/product/info/limit", {}), share)
    except Exception as e:
        budget = None
        print(f"Ozon's daily edit limit not read ({type(e).__name__}: {str(e)[:100]})")
    for line in plan_lines(report, skips, budget, share):
        print(line)
    todo = take_units(units, a.limit) if a.limit else units
    if not a.offer_id:                  # a one-page run does not replace the full plan's files
        write_edit_plan(units, EDIT_PLAN_CSV)
        write_offers_csv(flat(units), OFFERS_CSV)
        print(f"Wrote {EDIT_PLAN_CSV.name} (every edit, in push order) and {OFFERS_CSV.name}.")
    else:
        for r in flat(todo):
            ru = r.get("ru")
            more = extra.get(r["offer_id"]) or {}
            print(f"  {r['offer_id']}: " + " + ".join(x for x in [
                (r.get("chart") or "") + (" (replaces the older chart)" if r.get("drop_image") is not None else ""),
                f"Russian size {ru['cur']} -> {ru['new']} ({ru['size']})" if ru else "",
                f"attributes {', '.join(sorted(more, key=int))}" if more else ""] if x))
        unplanned = sorted(set(extra) - {r["offer_id"] for r in flat(todo)})
        if unplanned:
            print(f"  not in this run's plan, their extra attributes are NOT sent: {', '.join(unplanned)}")
    if not flat(todo) or not (a.upload or a.apply):
        print("Done (plan only). Nothing uploaded, nothing sent to Ozon.")
        return 0

    print("Uploading charts (one copy each) and checking their public URLs...")
    urls = upload_charts(flat(todo))
    if not a.apply:
        print(f"Done. {len(urls)} chart(s) in the bucket; nothing sent to Ozon.")
        return 0

    if not budget:
        print("Done. Nothing sent to Ozon: no room in the daily edit limit (or it could not be read).")
        return 1
    fits = take_units(todo, budget)
    if len(fits) < len(todo):
        print(f"Only {len(flat(fits)):,} of {len(flat(todo)):,} listing(s) fit today's allowance of {budget:,}.")
    note = morning_note()
    if note:
        print(note)
    ok, failed, waited = push_units(
        todo, urls, store.PUBLIC_BASE_URL, call, budget, log_path=PUSH_LOG,
        lock=(take_price_lock, release_price_lock),
        refresh=lambda unit: refresh_page(
            unit, page_ids, lambda recs: combined_plan(recs, chart_rows(recs)[0], table, lookup=lookup)[0], call),
        extra=extra)
    print(f"Done. Size edit: {ok} listing(s) updated and verified, {failed} failed, {waited} waiting for the next "
          f"run (log {PUSH_LOG.name}).")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
