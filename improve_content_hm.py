"""
Daily content improvement for H&M listings (HM-<10-digit article>-<size>), the H&M twin of
improve_content.py (business instruction 2026-11-25: "M&S and H&M together").

Scheduled mode (run_content.bat, 07:30, task #397): --only annotation --limit-offers 50 --max-minutes 50,
descriptions only, after the M&S part. The facts come from hm_product_facts.json
(content_facts.HM_FACTS_FILE), written by the 02:00 H&M stock job (refresh_hm_stock.py) from the product
pages it already reads: the H&M description, composition, care, colour and product attributes (fit,
length, sleeve, neckline, weight, ...). In this mode the job never imports hm_site / HMBrowser and sends
no H&M request.
  - Pick rule (improve_content.select_actions, facts_ok): a live description under 300 characters
    (ANNOTATION_REWRITE_BELOW) when the article has H&M facts (content_facts.has_source_facts: a
    description or attributes), or one outside 100-500 characters / the 100-500 condition unmet (as for
    M&S). A 300-500 character description (e.g. 464) is never picked by the new rule.
  - One text per 10-digit article (= product + colour): content_text.build_annotation with the facts and
    the colour (the H&M colour plus the record's 10096 / 10097 values), 300-480 characters, checked again
    right before the push (improve_content.add_annotation): nothing over 500 is ever sent as 4191.
  - The same push corrects Состав (4604) / Уход (4655) to the H&M label (content_text.build_label),
    only where composition_differs / care_differs say the live value differs.
  - An article without an entry in the file: source_facts "not_read_yet" (no cooldown, no log line: it
    is looked at again once the 02:00 job has read it); an entry without usable facts: "missing"
    (nothing_to_do, 7-day cooldown).
  - Offer log entries add annotation_chars, composition_changed, care_changed, before / after (undo);
    group entries add "rule" (improve_content.CONTENT_RULE) and "source_facts"; "text_failed" (no
    cooldown), MAX_TEXT_FAILURES; cooldown_groups(..., min_rule=CONTENT_RULE).
  - Articles with an offer from description_test_push_log.jsonl (the owner's 2026-12-14 test pushes:
    HM-1351001001-*, HM-1350704002-*) are skipped.
  - Safety brake: yesterday's verified H&M batch lost more than BATCH_DROP_STOP rating points on average
    -> "STOP: ..." plus the Done line, nothing pushed, exit code 2 (not in a dry run).
  - Last two lines:
      Descriptions (H&M): candidates N offer(s), rewritten M offer(s), composition corrected C, care corrected R, articles without H&M facts G.
      Done. G groups / O offers improved (...), F failed, descriptions D, avg rating X -> Y (yesterday's batch).
    (a dry run prints "Descriptions (H&M, dry run): ..."; health_content_check.py reads the Descriptions line).

Other --only modes (manual use only) read the H&M product page through hm_site (the H&M Chrome profile,
not while the 02:00 H&M stock job runs), per article, lowest Ozon content rating first, in-stock first:
  photos        H&M's OWN real photos (image.hm.com) when H&M has more than Ozon shows
  video         slideshow of the real photos -- only with a media host Ozon can download from
                (improve_content.media_host_usable: MEDIA_S3_* / Yandex)
  rich content  content_media.build_rich_content from the translation + first H&M photo
  attributes    content_attributes.suggest_attributes with the H&M page as the source
  description   as above, 300-480 characters, the facts from the page just read
No size table (the size charts are M&S's).

Same safety rails as improve_content.py: one merged import per offer, pushed and re-read one at a time,
a group stops at its first failed push, shared content_improvement_log.jsonl (keys HM_<article>),
7-day cooldown, CONTENT_UPDATE_SHARE of the remaining daily_update quota, --limit-offers, time budget,
--dry-run (nothing pushed or written; the description is a placeholder unless --preview-texts N).

The translation for an article is the auto_translate entry if one exists (products added by
run_new_products.py), else it is read back from the live Ozon record (name, annotation, composition,
care) -- text that is already on the listing.
"""
import argparse
import json
import os
import sys
import time
from datetime import date, datetime

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import content_facts as cf
import content_media as cm
import improve_content as ic

SNAPSHOT_FILE = "content_rating_snapshot_hm.json"
MAX_PHOTOS = 15
ATTR_COMPOSITION, ATTR_CARE = ic.ATTR_COMPOSITION, ic.ATTR_CARE
NO_FACTS_LABEL = "articles without H&M facts"
NOT_READ_YET = "not_read_yet"     # source_facts: the article has no entry in hm_product_facts.json yet


def hm_snapshot(path=SNAPSHOT_FILE, today=None):
    """{offer_id: rating record} for live HM- offers -- today's file, or a fresh read-only read."""
    import content_rating as cr
    today = (today or date.today()).isoformat()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("_date") == today:
            return {k: v for k, v in data.items() if not k.startswith("_")}
    except (OSError, ValueError):
        pass
    products = cr.fetch_live_products("HM-")
    snap = cr.fetch_ratings(cr.fetch_skus(products.values()))
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"_date": today, **snap}, f, ensure_ascii=False)
    print(f"H&M content rating: {len(snap)} offer(s) rated -> {path}")
    return snap


def build_groups(snapshot):
    groups = {}
    for oid, rec in snapshot.items():
        if not cm.is_hm_offer_id(oid):
            continue
        art = oid.split("-")[1]
        g = groups.setdefault(art, {"key": f"HM_{art}", "article": art, "color": "", "offer_ids": [],
                                    "min_rating": None})
        g["offer_ids"].append(oid)
        r = rec.get("rating")
        if isinstance(r, (int, float)):
            g["min_rating"] = r if g["min_rating"] is None else min(g["min_rating"], r)
    return list(groups.values())


def rank(groups, stock, skip):
    def key(g):
        in_stock = any((stock or {}).get(o, 0) > 0 for o in g["offer_ids"]) if stock is not None else True
        return (0 if in_stock else 1, g["min_rating"] if g["min_rating"] is not None else 999)
    return sorted((g for g in groups if g["key"] not in skip), key=key)


def translation_for(article, record):
    from ozon_translations import PRODUCT_TRANSLATIONS
    tr = PRODUCT_TRANSLATIONS.get(article)
    if tr:
        return tr
    name = (record.get("name") or "")
    name = name[4:] if name.startswith("H&M ") else name
    desc = cm.attr_value(record, ic.ATTR_ANNOTATION) or ""
    if not name or not desc:
        return None
    comp = cm.attr_value(record, ATTR_COMPOSITION) or ""
    return {"name": name, "description": desc, "material_text": comp, "material_composition": comp,
            "care_text": cm.attr_value(record, ATTR_CARE) or ""}


def hm_source(detail):
    v = (detail or {}).get("variation") or {}
    return {"name": (detail or {}).get("details", {}).get("productName"), "description": v.get("description"),
            "specs": {"composition": v.get("compositions"), "care": v.get("careInstructions"), "colour": v.get("name")}}


def plan_offer(rating, record, hm_images, media_ok, facts_ok=False):
    """Actions for one H&M offer -- improve_content.select_actions (facts_ok: the article has H&M facts, so
    a description under 300 characters is rewritten, task #397), with photos meaning 'more real H&M photos'
    and no size table."""
    actions = ic.select_actions(rating, record, False, media_ok=media_ok, facts_ok=facts_ok)
    actions.pop("photos", None)
    have = len(record.get("images") or [])
    target = ic.photo_target_from_conditions(rating)
    if target and have < target and len(hm_images) > have:
        actions["photos"] = min(len(hm_images), MAX_PHOTOS)
    return actions


class HMText(ic.GroupMedia):
    """The description and Состав / Уход of one H&M article (product + colour) from its H&M facts: the text
    part of improve_content.GroupMedia (built once per article, dry-run placeholder 'Проверка ' * 40,
    --preview-texts), with the H&M translation, name (without 'H&M ') and colour."""

    def __init__(self, group, dry_run, notes, facts=None, preview=False):
        super().__init__(group, dry_run, notes, facts=facts if facts is not None else cf.empty_hm_facts(),
                         preview=preview)
        self._translation = False

    def translation(self, record):
        if self._translation is False:
            try:
                self._translation = translation_for(self.group["article"], record or {})
            except Exception as e:
                self.notes.append(f"annotation: translation read failed: {e}")
                self._translation = None
        return self._translation

    def product_name(self, record):
        name = str((record or {}).get("name") or "").strip()
        return name[4:] if name.startswith("H&M ") else name

    def colour(self, record):
        parts = []
        for text in [str((self.facts or {}).get("colour") or "").strip()] \
                + ic._attr_texts(record, ic.ATTR_COLOUR) + ic._attr_texts(record, ic.ATTR_COLOUR_NAME):
            if text and text not in parts:
                parts.append(text)
        return " / ".join(parts) or None


def group_facts(group, detail, ctx):
    """(facts | None, state) for an article whose description may be rewritten: from the H&M page just read
    (HMBrowser mode), else from hm_product_facts.json (ctx["hm_facts"]). state: 'ok' (a description or
    attributes), 'missing' (no usable facts), NOT_READ_YET (no entry in the file yet)."""
    if detail is not None:
        facts = cf.hm_facts_from_variation((detail or {}).get("variation"), (detail or {}).get("details"))
    else:
        facts = (ctx.get("hm_facts") or {}).get(group["article"])
        if facts is None:
            return None, NOT_READ_YET
    return facts, ("ok" if cf.has_source_facts(facts) else "missing")


def process_group(group, hm, ctx):
    """Plans, builds, pushes and verifies one H&M article. hm None (--only annotation, the scheduled mode):
    no H&M request, the facts come from ctx["hm_facts"]. Returns "verified", "retry", "nothing_to_do",
    "not_read_yet", "text_failed", "text_stopped", "offer_cap", "no_quota", "price_locked"
    (task #432) or "dry_run"."""
    api_call, dry_run, stats, today = ctx["api_call"], ctx["dry_run"], ctx["stats"], ctx["today"]
    only = ctx.get("only")
    no_text = bool(ctx.get("no_text"))
    text_allowed = (not only or "annotation" in only) and not no_text
    offer_ids = [o for o in group["offer_ids"] if cm.is_hm_offer_id(o)]
    records = cm.fetch_attributes(offer_ids, api_call=api_call)
    notes = []
    detail, hm_images = None, []
    if hm is not None:
        detail = hm.product(group["article"])
        if not detail:
            notes.append("H&M page gone")
            return "nothing_to_do"
        hm_images = [u for u in __import__("hm_catalog").images_for(detail, limit=MAX_PHOTOS)]
    facts, facts_state = None, None
    short = [o for o in offer_ids if records.get(o) and ic.annotation_length(records[o]) < ic.ANNOTATION_REWRITE_BELOW]
    if text_allowed and short:
        facts, facts_state = group_facts(group, detail, ctx)
        if facts_state != "ok":
            stats["groups_no_facts"] = stats.get("groups_no_facts", 0) + 1
    facts_ok = facts_state == "ok"
    planned = []
    for oid in offer_ids:
        rec = records.get(oid)
        if rec:
            acts = plan_offer(ctx["snapshot"].get(oid), rec, hm_images, ctx["media_ok"], facts_ok=facts_ok)
            if only:  # --only: keep just those actions (the scheduled mode: descriptions only)
                acts = {k: v for k, v in acts.items() if k in only}
            if acts:
                planned.append((oid, acts))
    if no_text:  # MAX_TEXT_FAILURES reached: no more description attempts this run
        wanted_text = any("annotation" in a for _, a in planned)
        planned = [(o, a) for o, a in ((o, {k: v for k, v in a.items() if k != "annotation"}) for o, a in planned) if a]
        if wanted_text and not planned:
            return "text_stopped"   # not logged: looked at again on the next run

    def log_group(status, extra=None):
        if dry_run:
            return
        entry = {"type": "group", "date": today.isoformat(), "ts": datetime.now().isoformat(timespec="seconds"),
                 "group": group["key"], "article": group["article"], "color": "HM", "brand": "H&M",
                 "offers": len(planned), "status": status, "notes": notes,
                 "rule": ic.CONTENT_RULE, "source_facts": facts_state}
        entry.update(extra or {})
        ic.append_log(entry, ctx["log_path"])

    if not planned:
        if facts_state == NOT_READ_YET:
            return NOT_READ_YET     # no log line, no cooldown: once the 02:00 job has read it, it is a candidate
        log_group("nothing_to_do")
        return "nothing_to_do"
    cap = ctx.get("offer_cap")
    if cap is not None and stats["offers"] + stats["failed"] + len(planned) > cap:
        print(f"  {group['key']}: {len(planned)} offer(s) would pass the --limit-offers {cap} cap -- skipped")
        return "offer_cap"
    if ctx["budget"].available() < len(planned):
        print(f"  {group['key']}: needs {len(planned)} update(s), not allowed by the daily_update share -- skipped")
        return "no_quota"

    first = records[planned[0][0]]
    tr = translation_for(group["article"], first)
    src = hm_source(detail) if detail is not None else None
    preview = bool(dry_run and ctx.get("preview_left", 0) > 0)
    text_facts = facts
    if text_facts is None and text_allowed:   # e.g. a description over 500 (no short one): its facts all the same
        text_facts, _ = group_facts(group, detail, ctx)
    text = HMText(group, dry_run, notes, facts=text_facts, preview=preview)
    cache = {}

    def rich():
        if "rich" not in cache:
            cache["rich"] = cm.build_rich_content(group["article"], tr, hm_images) if tr else None
        return cache["rich"]

    def video():
        if "video" not in cache:
            if dry_run:
                cache["video"] = f"dry-run://videos/{group['key']}/video.mp4"
            else:
                try:
                    path = cm.generate_video(group["article"], "HM", hm_images)
                    cache["video"] = cm.upload_to_r2(path) if path else None
                except Exception as e:
                    notes.append(f"video failed: {e}")
                    cache["video"] = None
        return cache["video"]

    text_planned = sum(1 for _, a in planned if "annotation" in a)
    stats["desc_candidates"] = stats.get("desc_candidates", 0) + text_planned
    # Task #432: no price read just before the price job's push (the import would put the old price back)
    if not ic.take_price_lock(ctx, "improve_content_hm"):
        return ic.PRICE_LOCKED
    try:
        prices = cm.fetch_prices([o for o, _ in planned], api_call=api_call)
        print(f"{group['key']} (min rating {ic._fmt_avg(group['min_rating'])}, {len(planned)} offer(s))"
              f"{' [DRY RUN]' if dry_run else ''}")
        if facts_state is not None:
            where = "page" if detail is not None else os.path.basename(str(ctx.get("facts_path") or cf.HM_FACTS_FILE))
            print(f"  source facts: {cf.describe_facts(facts)} (H&M facts {facts_state}, {where})")
        if preview and text_planned:
            ctx["preview_left"] -= 1
            ic._print_preview(text, records[next(o for o, a in planned if "annotation" in a)])
        ok_all, pushed = True, 0
        for oid, acts in planned:
            rec = records[oid]
            overrides, applied, images = {}, {}, None
            entry = {"type": "offer", "date": today.isoformat(), "ts": None, "group": group["key"], "offer_id": oid,
                     "before_rating": ic._rating(ctx["snapshot"].get(oid)), "actions": [], "verified": False,
                     "errors": None}
            try:
                if "photos" in acts:
                    images = hm_images[:acts["photos"]]
                    applied["photos"] = len(images)
                if acts.get("video") and video():
                    overrides[cm.ATTR_VIDEO_LINK] = cache["video"]
                    overrides[cm.ATTR_VIDEO_TITLE] = rec.get("name") or ""
                    applied["video"] = True
                if acts.get("rich"):
                    try:
                        if rich():
                            overrides[cm.ATTR_RICH_CONTENT] = cache["rich"]
                            applied["rich"] = True
                    except Exception as e:
                        notes.append(f"rich failed: {e}")
                if acts.get("attrs") and tr:
                    try:
                        from content_attributes import suggest_attributes
                        sug = suggest_attributes(group["article"], "", rec, acts["attrs"], api_call=api_call,
                                                 translation=tr, source=src) or {}
                        sug = {int(k): v for k, v in sug.items() if v}
                        if sug:
                            for k, v in sug.items():
                                overrides.setdefault(k, v)
                            applied["attrs"] = sug
                    except Exception as e:
                        notes.append(f"attrs failed: {e}")
                if acts.get("annotation"):
                    ic.add_annotation(rec, text, overrides, applied)   # 4191 + Состав / Уход where they differ
                if not any(k in applied for k in ic.ACTION_KEYS):
                    print(f"  {oid}: nothing buildable ({ic.describe_actions(acts, rec)})")
                    continue
                if ic.ATTR_ANNOTATION in overrides and len(str(overrides[ic.ATTR_ANNOTATION])) > ic.ANNOTATION_OK_MAX:
                    raise ValueError(f"{oid}: description over {ic.ANNOTATION_OK_MAX} characters -- not sent")
                item = cm.build_merged_import_item(rec, prices.get(oid), images=images, attr_overrides=overrides)
            except Exception as e:
                entry["errors"] = [str(e)]
                entry["actions"] = [k for k in ic.ACTION_KEYS if k in applied]
                entry["ts"] = datetime.now().isoformat(timespec="seconds")
                print(f"  {oid}: nothing buildable -- {e}")
                stats["failed"] += 1
                ok_all = False
                if not dry_run:
                    ic.append_log(entry, ctx["log_path"])
                break
            desc = ic.describe_actions(applied, rec)
            entry["actions"] = [k for k in ic.ACTION_KEYS if k in applied]
            entry.update(ic.annotation_log_fields(applied))
            if dry_run:
                print(f"  {oid}: {desc} ({len(item['images'])} images, {len(item['attributes'])} attributes)")
                pushed += 1
                ic._count(stats, applied)
                continue
            ctx["budget"].spend(1)
            try:
                res = cm.push_one_and_verify(item, ic._checks_for(applied, item), api_call=api_call)
                entry.update(verified=bool(res.get("verified")), status=res.get("status"), errors=res.get("errors") or None)
            except Exception as e:
                entry["errors"] = [str(e)]
            entry["ts"] = datetime.now().isoformat(timespec="seconds")
            ic.append_log(entry, ctx["log_path"])
            print(f"  {'OK ' if entry['verified'] else 'FAIL'} {oid}: {desc}" + ("" if entry["verified"] else f" -- {entry['errors']}"))
            if entry["verified"]:
                pushed += 1
                ic._count(stats, applied)
            else:
                stats["failed"] += 1
                ok_all = False
                break
        for note in notes:
            if note.startswith(("annotation", "label")):
                print(f"  ! {note}")
        if dry_run:
            stats["groups"] += 1 if pushed else 0
            return "dry_run"
        if ok_all and pushed:
            stats["groups"] += 1
            log_group("verified", {"verified_offers": pushed,
                                   "media_pending_cleanup": "video" in cache and bool(cache.get("video"))})
            return "verified"
        if ok_all and text_planned and text.text_failed:
            log_group("text_failed")    # no cooldown: tried again on the next run
            return "text_failed"
        if ok_all and facts_state == NOT_READ_YET:
            return NOT_READ_YET         # no log line, no cooldown (see above)
        if ok_all:
            log_group("nothing_to_do")
            return "nothing_to_do"
        log_group("retry", {"verified_offers": pushed})
        return "retry"
    finally:
        if not dry_run:
            ic.price_push_lock.release()


def _run_groups(ranked, hm, ctx, args, deadline):
    """The group loop (limits as in improve_content.run)."""
    stats, budget = ctx["stats"], ctx["budget"]
    attempted = text_failures = 0
    for g in ranked:
        if attempted >= args.limit_groups:
            break
        if args.limit_offers is not None and stats["offers"] + stats["failed"] >= args.limit_offers:
            print(f"Offer limit ({args.limit_offers}) reached -- stopping.")
            break
        if time.monotonic() >= deadline:
            print(f"Time budget ({args.max_minutes} min) reached -- stopping cleanly.")
            break
        if budget.start_allowed - budget.used <= 0:
            print("daily_update share used up -- stopping.")
            break
        if ctx["no_text"] and ctx["only"] == {"annotation"}:
            break   # descriptions only, and no more description attempts this run
        try:
            st = process_group(g, hm, ctx)
        except Exception as e:
            print(f"  ! {g['key']}: {type(e).__name__}: {e}")
            stats["failed"] += 1
            st = "error"
        if st == ic.PRICE_LOCKED:
            break   # task #432: the price job is still pushing; nothing more this run
        if st in ("verified", "retry", "dry_run", "error", "text_failed"):
            attempted += 1
        if st == "text_failed":
            text_failures += 1
            if text_failures >= ic.MAX_TEXT_FAILURES and not ctx["no_text"]:
                ctx["no_text"] = True
                print(f"{text_failures} H&M article(s) got no valid description -- no more description attempts "
                      f"this run (they are tried again on the next run).")


def run(args, api_call=None, today=None):
    if api_call is None:
        from ozon_client import call as api_call
    today = today or date.today()
    deadline = time.monotonic() + max(0.0, float(args.max_minutes)) * 60
    stats = ic.new_stats()
    only = set(args.only) if args.only else None
    facts_mode = only == {"annotation"}     # the scheduled mode: facts from hm_product_facts.json, no H&M read

    def finish(before_avg=None, after_avg=None):
        print(ic.format_descriptions_line(stats, args.dry_run, brand="H&M", no_facts_label=NO_FACTS_LABEL))
        print(ic.format_done_line(stats, before_avg, after_avg))
        return stats

    snapshot = hm_snapshot(args.snapshot, today)
    log_entries = ic.load_log(args.log)
    n, before_avg, after_avg = ic.yesterday_batch_change(log_entries, snapshot, today)
    if n:
        print(f"Yesterday's H&M batch: {n} offer(s), avg rating {before_avg:.1f} -> {after_avg:.1f}")
    else:
        print("Yesterday's H&M batch: no verified offers to compare.")
    if n and before_avg - after_avg > ic.BATCH_DROP_STOP and not args.dry_run:
        print(f"STOP: yesterday's H&M batch got WORSE ({before_avg:.1f} -> {after_avg:.1f} avg over {n} offer(s)). "
              f"Nothing is pushed today: find out why first (content_improvement_log.jsonl, "
              f"{os.path.basename(str(args.snapshot))}). Exit code 2.")
        stats["stopped"] = True
        return finish(before_avg, after_avg)

    groups = build_groups(snapshot)
    test_ids = ic.load_test_push_offer_ids(args.test_push_log)
    if test_ids:   # the owner's 2026-12-14 test pushes (and their sibling sizes) are never touched
        held = {g["key"] for g in groups if any(o in test_ids for o in g["offer_ids"])}
        groups = [g for g in groups if g["key"] not in held]
        print(f"{len(held)} H&M article(s) with offers from {os.path.basename(str(args.test_push_log))} "
              f"(the owner's test pushes) -- skipped")
    try:
        off_sale = cm.removed_from_sale([o for g in groups for o in g["offer_ids"]], api_call=api_call)
    except Exception as e:
        print(f"  ! status read failed ({e}) -- not filtering removed-from-sale listings")
        off_sale = set()
    for g in groups:
        g["offer_ids"] = [o for o in g["offer_ids"] if o not in off_sale]
    groups = [g for g in groups if g["offer_ids"]]
    print(f"{len(off_sale)} H&M offer(s) are removed from sale on Ozon -- skipped")
    try:
        from margin_pricing import get_real_stock
        stock = get_real_stock(sorted({o for g in groups for o in g["offer_ids"]}))
    except Exception as e:
        print(f"  ! stock read failed ({e}) -- ranking without stock priority")
        stock = None
    skip = ic.cooldown_groups(log_entries, today, args.cooldown_days, min_rule=ic.CONTENT_RULE)
    ranked = rank(groups, stock, skip)
    media_ok = ic.media_host_usable()
    print(f"{len(groups)} H&M group(s) rated, {len(skip & {g['key'] for g in groups})} in cooldown, "
          f"{len(ranked)} candidate(s); "
          + ("descriptions only, H&M facts from " + os.path.basename(str(args.facts)) if facts_mode else
             f"photos from H&M; videos {'on' if media_ok else 'OFF (no media host Ozon can download from)'}"))
    hm_facts = {}
    if facts_mode:
        hm_facts = cf.load_hm_facts(args.facts)
        print(f"H&M facts: {len(hm_facts)} article(s) in {os.path.basename(str(args.facts))}"
              + ("" if hm_facts else " (none yet: the 02:00 H&M stock job writes it)"))
    budget = ic.UpdateBudget(api_call, args.update_share)
    print(f"daily_update allowance for this job: {budget.start_allowed}")
    ctx = {"api_call": api_call, "dry_run": args.dry_run, "snapshot": snapshot, "stats": stats, "today": today,
           "budget": budget, "log_path": args.log, "media_ok": media_ok, "only": only,
           "offer_cap": args.limit_offers, "hm_facts": hm_facts, "facts_path": args.facts,
           "preview_left": args.preview_texts if args.dry_run else 0, "no_text": False}
    if only:
        print(f"Only: {', '.join(sorted(only))}")
    if ranked:
        if facts_mode:
            _run_groups(ranked, None, ctx, args, deadline)     # no HMBrowser, no H&M request
        else:
            from hm_site import HMBrowser
            with HMBrowser(hidden=True) as hm:   # task #422: no window, no focus
                _run_groups(ranked, hm, ctx, args, deadline)
    if args.dry_run:
        print("DRY RUN -- nothing uploaded or imported; counts above are planned, not pushed.")
    return finish(before_avg, after_avg)


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Daily content improvement for H&M listings.")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit-groups", type=int, default=75)
    ap.add_argument("--max-minutes", type=float, default=40)
    ap.add_argument("--cooldown-days", type=int, default=ic.CONTENT_COOLDOWN_DAYS)
    ap.add_argument("--update-share", type=float, default=ic.CONTENT_UPDATE_SHARE)
    ap.add_argument("--only", type=lambda v: [x.strip() for x in v.split(",") if x.strip()], default=None,
                    help=f"comma list of actions to do, others are left alone ({', '.join(ic.ACTION_KEYS)}); "
                         f"--only annotation = descriptions only, from {cf.HM_FACTS_FILE} (no H&M request)")
    ap.add_argument("--limit-offers", type=int, default=None,
                    help="max offers pushed (or failed) per run; an article that would pass it is skipped")
    ap.add_argument("--preview-texts", type=int, default=0, metavar="N",
                    help="dry run only: build the real description and Состав/Уход for the first N articles "
                         "and print them with their length and check result (model calls, nothing pushed)")
    ap.add_argument("--snapshot", default=SNAPSHOT_FILE, help=argparse.SUPPRESS)
    ap.add_argument("--log", default=ic.LOG_FILE, help=argparse.SUPPRESS)
    ap.add_argument("--facts", default=cf.HM_FACTS_FILE, help=argparse.SUPPRESS)
    ap.add_argument("--test-push-log", default=ic.TEST_PUSH_LOG, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.preview_texts and not args.dry_run:
        ap.error("--preview-texts needs --dry-run (it only prints, nothing is pushed)")
    args.preview_texts = max(0, args.preview_texts)
    args.update_share = max(0.0, min(args.update_share, ic.CONTENT_UPDATE_SHARE))
    bad = [a for a in (args.only or []) if a not in ic.ACTION_KEYS]
    if bad:
        ap.error(f"--only: unknown action(s) {bad}; choose from {', '.join(ic.ACTION_KEYS)}")
    return args


def main(argv=None):
    """-> exit code: 2 when the safety brake stopped the run (nothing pushed), else 0."""
    stats = run(parse_args(argv))
    return 2 if stats and stats.get("stopped") else 0


if __name__ == "__main__":
    sys.exit(main())
