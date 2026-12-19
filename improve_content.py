"""
Daily, rating-driven content improvement job (task #43).

Picks the lowest-rated (article, color) groups from Ozon's content rating,
builds the content they are missing, and pushes it as ONE merged
/v3/product/import item per offer_id, one item at a time, each verified by
re-reading the product.

  1. Loads content_rating_snapshot.json. If it is missing or not from today,
     runs content_rating.py first (subprocess, read-only).
  2. Groups offer_ids by (article, color) (offer_ids are REBUILT from
     products.csv via content_media.rebuild_offer_id, never parsed; only
     MS- offer_ids are in scope). Archived offers are dropped. Each group is
     scored by its lowest rating, then by its missing points (sum of the
     unmet conditions' cost). Groups with real stock
     (margin_pricing.get_real_stock) come first; lowest rating first inside
     each tier. Groups improved (or found with nothing to do) in the last
     CONTENT_COOLDOWN_DAYS days are skipped (content_improvement_log.jsonl).
     Since task #396 a "nothing_to_do" only counts when it carries "rule" >=
     CONTENT_RULE (2) and its page facts weren't "unreadable" (the older
     untagged entries don't block the new pick rule); "verified" always counts.
     Groups holding an offer from description_test_push_log.jsonl (the owner's
     2026-12-14 test pushes) are skipped.
  3. Unmet conditions -> actions, per offer_id:
       photo-count condition unmet   -> zoom crops up to the threshold in the
                                        condition text (default
                                        TARGET_PHOTO_COUNT, capped at
                                        MAX_PHOTO_COUNT)
       video link (21841) empty      -> slideshow video + title (21837)
       rich content (11254) empty    -> content_media.build_rich_content
       size table (13164) empty and
       the category has a chart      -> content_media.size_table_for
       improve_attributes asked      -> content_attributes.suggest_attributes
       description (4191) outside 100-500 characters or the 100-500 condition
       unmet, or (task #396) under ANNOTATION_REWRITE_BELOW (300) characters
       while the M&S page has real facts -> content_text.build_annotation,
                                        300-480 characters from those facts
  4. One merged import item per offer_id, pushed and verified one at a
     time. Each offer_id's result (actions, before rating, verified flag,
     errors) is appended to content_improvement_log.jsonl. A group stops on
     its first failed push.
  5. When every offer_id of a group verified, the group's generated files and
     their R2 copies are deleted (business instruction 2026-08-27). A group
     with a failed offer keeps its files and is logged "retry".
  6. Limits: --limit-groups (DAILY_CONTENT_GROUPS), never more than
     CONTENT_UPDATE_SHARE of the remaining /v4/product/info/limit
     daily_update (re-checked before each group, so upload_to_ozon.py and
     the 5am/10:15 runs keep their headroom), and --max-minutes.
  7. --dry-run: builds the items (placeholder media URLs, no crops/video
     rendered) and prints the planned actions; no R2 upload, no import, no
     log written.
  8. Prints the rating change of yesterday's verified batch, measured
     against today's snapshot.

Descriptions from the M&S page (task #396). When a group has an offer whose
description is under 300 characters (and --only allows annotation), its source
facts are read first: products.csv specs_json if the row already carries the
page texts (crawled after task #396), else the group's M&S page
(fetch_page_facts: crawler.extract_product, read-only, the page's article code
must be the group's, cached, 1-2 s apart, at most MAX_PAGE_FETCHES per run).
content_facts.has_source_facts (a description paragraph or detail lines) makes
the short description a candidate. One text per article+colour group is written
from those facts (exact fabric mix, fit, length, sleeve, details, care, colour)
and checked by content_text.validate (300-480 characters, percentages only as
given, no measurements) again right before the push; nothing over 500 is ever
put in 4191. The same push corrects Состав (4604) / Уход (4655) to the source
label (content_text.build_label, one per group) where composition_differs /
care_differs say so. Offer log entries add annotation_chars, composition_changed,
care_changed and before/after of the changed attributes (undo); group entries
add "rule" and "source_facts". A group whose description could not be built is
"text_failed" (no cooldown); after MAX_TEXT_FAILURES no more are tried this run.
--preview-texts N (dry run only) prints the real texts of the first N groups.
improve_content_hm.py (task #397: H&M descriptions from hm_product_facts.json) reuses add_annotation,
annotation_log_fields and GroupMedia's text part (its translation / product_name / colour overridden).

Idempotent: actions are always derived from the LIVE record, so a re-run
after a crash only redoes what is still missing.

Last two lines:
  Descriptions (M&S): candidates N offer(s), rewritten M offer(s), composition corrected C, care corrected R, groups without page facts G.
  Done. G groups / O offers improved (photos P, videos V, rich R, size-table S, attrs A), F failed, descriptions D, avg rating X -> Y (yesterday's batch).
(a dry run prints "Descriptions (M&S, dry run): ..."; health_content_check.py reads the Descriptions line).
"""
import argparse
import csv
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import content_media as cm
import price_push_lock  # task #432

if __name__ == "__main__" and sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SNAPSHOT_FILE = "content_rating_snapshot.json"
LOG_FILE = "content_improvement_log.jsonl"
PRODUCTS_CSV = "products.csv"

CONTENT_COOLDOWN_DAYS = 7
MEDIA_KEEP_DAYS = 3  # generated photos/videos stay on R2 this long so Ozon can fetch them
TARGET_PHOTO_COUNT = 8
MAX_PHOTO_COUNT = 15
DAILY_CONTENT_GROUPS = 150
CONTENT_UPDATE_SHARE = 0.5
DEFAULT_MAX_MINUTES = 50

ACTION_KEYS = ("photos", "video", "rich", "size_table", "attrs", "annotation")
ATTR_ANNOTATION = 4191          # Ozon "Аннотация" (product description)
ATTR_COMPOSITION = 4604         # Ozon "Состав" (fabric composition)
ATTR_CARE = 4655                # Ozon "Уход" (care)
ATTR_COLOUR, ATTR_COLOUR_NAME = 10096, 10097
# Ozon's text score (content_text.py): 100-500 characters = full 100 points, over 500 = only 50.
ANNOTATION_OK_MIN, ANNOTATION_OK_MAX = 100, 500
BATCH_DROP_STOP = 2.0          # yesterday's batch lost more than this (avg rating) -> push nothing today

# Task #396: a description under this many characters is rewritten (300-480) when the M&S page has facts.
ANNOTATION_REWRITE_BELOW = 300
CONTENT_RULE = 2               # written as "rule" on every group log entry (rule 2 = task #396's pick rule)
MAX_PAGE_FETCHES = 300         # M&S product pages read per run for their facts (read-only)
PAGE_FETCH_PAUSE_S = (1.0, 2.0)
MAX_TEXT_FAILURES = 10         # groups without a valid description before no more are tried this run
TEST_PUSH_LOG = "description_test_push_log.jsonl"   # the owner's 2026-12-14 test pushes: never touched

# Group statuses that start the cooldown.
COOLDOWN_STATUSES = ("verified", "nothing_to_do")

_PHOTO_RE = re.compile(r"image|photo|picture|фото|изображ|снимк|картин", re.IGNORECASE)
_VIDEO_RE = re.compile(r"video|видео", re.IGNORECASE)
_INT_RE = re.compile(r"\d+")


# ---------------------------------------------------------------------------
# Snapshot / log files
# ---------------------------------------------------------------------------

def snapshot_is_fresh(path=SNAPSHOT_FILE, today=None):
    """True if the snapshot file exists and was written today."""
    today = today or date.today()
    if not os.path.exists(path):
        return False
    return date.fromtimestamp(os.path.getmtime(path)) == today


def ensure_snapshot(path=SNAPSHOT_FILE):
    """Runs content_rating.py (read-only) when the snapshot is missing or
    stale, then loads it. Returns {} if it still can't be read."""
    if not snapshot_is_fresh(path):
        print(f"{path} missing or not from today -- running content_rating.py first...")
        try:
            subprocess.run([sys.executable, "content_rating.py"], timeout=3600, check=False)
        except Exception as e:
            print(f"  ! content_rating.py failed: {e}")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f) or {}
    except (OSError, ValueError) as e:
        print(f"  ! could not read {path}: {e}")
        return {}


def load_log(path=LOG_FILE):
    entries = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    continue
    except FileNotFoundError:
        pass
    return entries


def append_log(entry, path=LOG_FILE):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _rule_of(entry):
    r = entry.get("rule")
    return r if isinstance(r, int) and not isinstance(r, bool) else 0


def cooldown_groups(log_entries, today=None, days=CONTENT_COOLDOWN_DAYS, min_rule=None):
    """Group keys whose LATEST group record, within the last `days` days,
    is verified / nothing_to_do. A later "retry" (or "text_failed") lifts the cooldown.
    min_rule (task #396): a "nothing_to_do" only counts when it was written under that pick rule or a
    later one ("rule" >= min_rule) and its page facts weren't unreadable; "verified" always counts.
    None = every nothing_to_do counts (the behaviour before task #396)."""
    today = today or date.today()
    cutoff = today - timedelta(days=days)
    latest = {}
    for e in log_entries:
        if e.get("type") != "group" or not e.get("group") or e.get("dry_run"):
            continue
        latest[e["group"]] = e  # file order == time order
    out = set()
    for key, e in latest.items():
        try:
            d = date.fromisoformat(e.get("date", ""))
        except ValueError:
            continue
        if d <= cutoff or e.get("status") not in COOLDOWN_STATUSES:
            continue
        if (min_rule is not None and e.get("status") == "nothing_to_do"
                and (_rule_of(e) < min_rule or e.get("source_facts") == "unreadable")):
            continue
        out.add(key)
    return out


def load_test_push_offer_ids(path=TEST_PUSH_LOG):
    """offer_ids in the owner's description test-push log (missing / unreadable file = none)."""
    out = set()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and isinstance(e.get("offer_id"), str) and e["offer_id"].strip():
                    out.add(e["offer_id"].strip())
    except OSError:
        pass
    return out


# ---------------------------------------------------------------------------
# Rating helpers
# ---------------------------------------------------------------------------

def missing_points(rating_record):
    """Sum of the cost of every unmet condition."""
    total = 0.0
    for g in (rating_record or {}).get("groups") or []:
        for c in g.get("unmet_conditions") or []:
            try:
                total += float(c.get("cost") or 0)
            except (TypeError, ValueError):
                continue
    return total


def _rating(rec):
    r = (rec or {}).get("rating")
    return float(r) if isinstance(r, (int, float)) else None


def photo_target_from_conditions(rating_record, default=TARGET_PHOTO_COUNT, cap=MAX_PHOTO_COUNT):
    """Photo count to aim for if a photo-count condition is unmet, else None.
    Ozon lists photo conditions as TIERS ("1 to 2 images", "3 to 4", "5 to 7", "8+") and leaves
    several unmet at once, so the target is the HIGHEST tier's lower bound (8+ -> 8), capped at
    `cap`. (Taking the first unmet tier aimed at 2 and skipped 4-photo products -- 2026-11-25.)"""
    best = None
    for g in (rating_record or {}).get("groups") or []:
        for c in g.get("unmet_conditions") or []:
            text = f"{c.get('key') or ''} {c.get('description') or ''}"
            if not _PHOTO_RE.search(text) or _VIDEO_RE.search(text):
                continue
            target = default
            for source in (c.get("key") or "", c.get("description") or ""):
                nums = [int(n) for n in _INT_RE.findall(source) if int(n) >= 1]
                if nums:
                    target = nums[0]  # tier's lower bound: "5_7" -> 5, "8+" -> 8
                    break
            best = target if best is None else max(best, target)
    return None if best is None else max(1, min(int(best), int(cap)))


_R2_MISSING_CACHE = {}


def r2_object_missing(url):
    """True if `url` is a generated-media link Ozon can't use: on Cloudflare's *.r2.dev address
    (unreachable from Russia, 2026-11-25) or one of our storage files that no longer exists.
    Any other URL, or the store can't be asked -> False (don't redo)."""
    if not isinstance(url, str):
        return False
    if ".r2.dev/" in url:
        return True
    if url in _R2_MISSING_CACHE:
        return _R2_MISSING_CACHE[url]
    try:
        import r2_storage
        key = r2_storage.key_for_url(url)
        missing = bool(key) and r2_storage.object_exists(key) is False
    except Exception:
        missing = False
    _R2_MISSING_CACHE[url] = missing
    return missing


def media_host_usable():
    """Generated photos/videos only help if Ozon can download them: a configured store that is
    not on *.r2.dev (unreachable from Russia, 2026-11-25)."""
    try:
        import r2_storage
        return r2_storage.is_configured() and ".r2.dev" not in (r2_storage.PUBLIC_BASE_URL or "")
    except Exception:
        return False


def annotation_length(record):
    """Characters of the live description (4191), stripped; 0 when there is none."""
    return len(str(cm.attr_value(record or {}, ATTR_ANNOTATION) or "").strip())


def select_actions(rating_record, record, size_table_available, photo_default=TARGET_PHOTO_COUNT,
                   photo_cap=MAX_PHOTO_COUNT, media_ok=True, facts_ok=False):
    """Planned actions for one offer_id from its rating and live record:
    {"photos": target, "video": True, "rich": True, "size_table": True,
     "attrs": [attr_id, ...], "annotation": True} -- only the keys that apply. media_ok False (no host
    Ozon can download from) -> no photo/video actions. Description: outside 100-500 characters or the
    100-500 condition unmet (as before), or (task #396) facts_ok -- the source page has real facts --
    and the live text is under ANNOTATION_REWRITE_BELOW (300) characters."""
    from content_attributes import improve_attribute_ids_from_rating

    actions = {}
    target = photo_target_from_conditions(rating_record, photo_default, photo_cap)
    if media_ok and target and len((record or {}).get("images") or []) < target:
        actions["photos"] = target
    video = cm.attr_value(record or {}, cm.ATTR_VIDEO_LINK)
    if media_ok and (not video or r2_object_missing(video)):
        actions["video"] = True
    if not cm.attr_value(record or {}, cm.ATTR_RICH_CONTENT):
        actions["rich"] = True
    if size_table_available and not cm.attr_value(record or {}, cm.ATTR_SIZE_TABLE):
        actions["size_table"] = True
    attr_ids = improve_attribute_ids_from_rating(rating_record)
    if attr_ids:
        actions["attrs"] = attr_ids
    unmet = {c.get("key") for g in (rating_record or {}).get("groups") or [] for c in g.get("unmet_conditions") or []}
    current = cm.attr_value(record or {}, ATTR_ANNOTATION) or ""
    length = len(str(current).strip())
    if "text_annotation_100_chars" in unmet or not ANNOTATION_OK_MIN < length <= ANNOTATION_OK_MAX:
        actions["annotation"] = True  # missing, too short or too long: 300-480 characters scores 100
    elif facts_ok and length < ANNOTATION_REWRITE_BELOW:
        actions["annotation"] = True  # short, and the page has the facts for 300-480 characters
    return actions


def describe_actions(actions, record=None):
    parts = []
    if "photos" in actions:
        have = len((record or {}).get("images") or [])
        parts.append(f"photos {have}->{actions['photos']}")
    for key, label in (("video", "video"), ("rich", "rich"), ("size_table", "size-table")):
        if key in actions:
            parts.append(label)
    if "attrs" in actions:
        attrs = actions["attrs"]
        ids = sorted(attrs) if isinstance(attrs, dict) else attrs
        parts.append(f"attrs {list(ids)}")
    if "annotation" in actions:
        new = actions["annotation"]
        if isinstance(new, int) and not isinstance(new, bool) and record is not None:
            parts.append(f"description {annotation_length(record)}->{new} chars")
        elif record is not None:
            parts.append(f"description {annotation_length(record)}->300-480 chars")
        else:
            parts.append("description 300-480 chars")
    for key in ("composition", "care"):
        if actions.get(key):
            parts.append(key)
    return ", ".join(parts) or "nothing"


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------

def load_products(path=PRODUCTS_CSV):
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        print(f"  ! {path} not found")
        return []


def build_offer_index(rows):
    """offer_id -> (article, color) and (article, color) -> group info, from
    products.csv rows. offer_ids are rebuilt (MS- only), never parsed."""
    offer_to_group = {}
    groups = {}
    for row in rows:
        article = (row.get("ms_article_code") or "").strip()
        if not article:
            continue
        color = row.get("color") or ""
        try:
            oid = cm.rebuild_offer_id(article, color, row.get("size_label"))
        except ValueError:
            oid = None
        key = cm.folder_key_for(article, color)
        info = groups.setdefault(key, {
            "key": key, "article": article, "color": color,
            "name": row.get("name") or "", "url": row.get("url") or "", "image_urls": [],
            "specs_json": row.get("specs_json") or "",
        })
        if not info["image_urls"]:
            info["image_urls"] = cm.split_image_urls(row.get("image_urls"))
        if oid and oid not in offer_to_group:
            offer_to_group[oid] = key
    return offer_to_group, groups


def build_groups(snapshot, offer_to_group, group_info, live_offer_ids=None):
    """Scored groups from the rating snapshot. Non-MS offer_ids, offer_ids
    not rebuildable from products.csv, and (if live_offer_ids is given)
    archived / no-longer-live offer_ids are left out."""
    live = set(live_offer_ids) if live_offer_ids is not None else None
    groups = {}
    for oid, rec in (snapshot or {}).items():
        if not cm.is_ms_offer_id(oid):
            continue
        if live is not None and oid not in live:
            continue
        key = offer_to_group.get(oid)
        if not key:
            continue
        g = groups.get(key)
        if g is None:
            g = dict(group_info[key])
            g.update({"offer_ids": [], "min_rating": None, "missing_points": 0.0})
            groups[key] = g
        g["offer_ids"].append(oid)
        r = _rating(rec)
        if r is not None and (g["min_rating"] is None or r < g["min_rating"]):
            g["min_rating"] = r
        g["missing_points"] = max(g["missing_points"], missing_points(rec))
    for g in groups.values():
        g["offer_ids"].sort()
    return list(groups.values())


def rank_groups(groups, stock=None, skip_keys=()):
    """In-stock groups first, then lowest rating, then most missing points.
    Groups in skip_keys (cooldown) are dropped. With stock=None (unknown)
    every group is treated alike."""
    skip_keys = set(skip_keys)
    out = []
    for g in groups:
        if g["key"] in skip_keys:
            continue
        in_stock = True if stock is None else any((stock.get(o) or 0) > 0 for o in g["offer_ids"])
        g["in_stock"] = in_stock
        out.append(g)
    out.sort(key=lambda g: (
        0 if g["in_stock"] else 1,
        g["min_rating"] if g["min_rating"] is not None else 101.0,
        -g["missing_points"],
        g["key"],
    ))
    return out


# ---------------------------------------------------------------------------
# Quota
# ---------------------------------------------------------------------------

def allowed_updates(limit_response, share=CONTENT_UPDATE_SHARE):
    """How many daily_update slots this job may use: floor(share x what
    remains). 0 when the response is missing/unreadable or exhausted."""
    du = (limit_response or {}).get("daily_update") or {}
    limit, usage = du.get("limit"), du.get("usage")
    if not isinstance(limit, (int, float)) or not isinstance(usage, (int, float)):
        return 0
    remaining = max(0, int(limit) - int(usage))
    return max(0, int(math.floor(remaining * float(share))))


def read_update_budget(api_call, share=CONTENT_UPDATE_SHARE):
    try:
        return allowed_updates(api_call("/v4/product/info/limit", {}), share)
    except Exception as e:
        print(f"  ! could not read /v4/product/info/limit: {e} -- no pushes")
        return 0


class UpdateBudget:
    """Caps pushes at the share computed at start, re-checked live before
    each group (the live usage lags, so the smaller of the two wins)."""

    def __init__(self, api_call, share=CONTENT_UPDATE_SHARE):
        self.api_call = api_call
        self.share = share
        self.start_allowed = read_update_budget(api_call, share)
        self.used = 0

    def available(self):
        live = read_update_budget(self.api_call, self.share)
        return max(0, min(self.start_allowed - self.used, live))

    def spend(self, n=1):
        self.used += n


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

def new_stats():
    return {"groups": 0, "offers": 0, "failed": 0, **{k: 0 for k in ACTION_KEYS},
            "composition": 0, "care": 0, "desc_candidates": 0, "groups_no_facts": 0}


def format_descriptions_line(stats, dry_run=False, brand="M&S", no_facts_label="groups without page facts"):
    """Task #396: the description summary printed before the Done line (read by health_content_check.py).
    candidates = offers planned for a description rewrite in the groups looked at; rewritten = verified
    (planned, in a dry run) description pushes. H&M (task #397): brand "H&M", no_facts_label "articles
    without H&M facts"."""
    tag = f"{brand}, dry run" if dry_run else brand
    return (f"Descriptions ({tag}): candidates {stats.get('desc_candidates', 0)} offer(s), "
            f"rewritten {stats.get('annotation', 0)} offer(s), "
            f"composition corrected {stats.get('composition', 0)}, care corrected {stats.get('care', 0)}, "
            f"{no_facts_label} {stats.get('groups_no_facts', 0)}.")


def _fmt_avg(v):
    return f"{v:.1f}" if isinstance(v, (int, float)) else "n/a"


def format_done_line(stats, before_avg=None, after_avg=None):
    return (
        f"Done. {stats['groups']} groups / {stats['offers']} offers improved "
        f"(photos {stats['photos']}, videos {stats['video']}, rich {stats['rich']}, "
        f"size-table {stats['size_table']}, attrs {stats['attrs']}), "
        f"{stats['failed']} failed, descriptions {stats.get('annotation', 0)}, "
        f"avg rating {_fmt_avg(before_avg)} -> {_fmt_avg(after_avg)} "
        f"(yesterday's batch)."
    )


def yesterday_batch_change(log_entries, snapshot, today=None):
    """(count, avg before, avg after) for offer_ids verified yesterday,
    before = rating logged at push time, after = today's snapshot."""
    today = today or date.today()
    yday = (today - timedelta(days=1)).isoformat()
    pairs = {}
    for e in log_entries:
        if e.get("type") != "offer" or e.get("date") != yday or not e.get("verified") or e.get("dry_run"):
            continue
        before = e.get("before_rating")
        after = _rating((snapshot or {}).get(e.get("offer_id")))
        if isinstance(before, (int, float)) and after is not None:
            pairs[e["offer_id"]] = (float(before), after)
    if not pairs:
        return 0, None, None
    n = len(pairs)
    return n, sum(b for b, _ in pairs.values()) / n, sum(a for _, a in pairs.values()) / n


# ---------------------------------------------------------------------------
# Group processing
# ---------------------------------------------------------------------------

def fetch_stock(offer_ids):
    from margin_pricing import get_real_stock
    return get_real_stock(offer_ids)


def _load_translation(article):
    from content_attributes import load_translation
    return load_translation(article)


_PAGE_FACTS_CACHE = {}
_PAGE_FETCHES = {"count": 0}


def reset_page_fetches():
    """New run: empty page cache, MAX_PAGE_FETCHES available again."""
    _PAGE_FACTS_CACHE.clear()
    _PAGE_FETCHES["count"] = 0


def fetch_page_facts(url, article, sleep=None, extract=None):
    """(facts | None, state) from the group's M&S product page (read-only, task #396).
    state: 'ok' (the page has a description paragraph or detail lines), 'missing' (read fine, no such
    facts; facts still carry its JSON-LD properties), 'other_product' (the page's article code is another
    product's: no facts, counted like 'missing'), 'unreadable' (no URL, the read failed, the page has no
    article code, or MAX_PAGE_FETCHES pages were already read this run). Cached per run; a pause of
    PAGE_FETCH_PAUSE_S seconds before every read but the first. Never raises."""
    import random
    from content_facts import has_source_facts, ms_facts_from_specs
    article = (article or "").strip()
    key = ((url or "").strip(), article)
    if key in _PAGE_FACTS_CACHE:
        return _PAGE_FACTS_CACHE[key]
    if not key[0] or not article:
        return None, "unreadable"
    if _PAGE_FETCHES["count"] >= MAX_PAGE_FETCHES:
        return None, "unreadable"   # not cached: a later run reads it
    if _PAGE_FETCHES["count"]:
        try:
            (sleep or time.sleep)(random.uniform(*PAGE_FETCH_PAUSE_S))
        except Exception:
            pass
    _PAGE_FETCHES["count"] += 1
    try:
        if extract is None:
            from crawler import extract_product as extract
        rows = extract(key[0]) or []
        row = rows[0] if rows else None
        code = str((row or {}).get("ms_article_code") or "").strip()
        if not row or not code or code.lower() == "nan":
            result = (None, "unreadable")
        elif code.upper() != article.upper():
            result = (None, "other_product")
        else:
            facts = ms_facts_from_specs(row.get("specs_json"))
            result = (facts, "ok" if has_source_facts(facts) else "missing")
    except Exception:
        result = (None, "unreadable")
    _PAGE_FACTS_CACHE[key] = result
    return result


def group_facts(group):
    """(facts, state) for a group whose description may be rewritten: the products.csv specs_json facts
    (rows crawled after task #396 already carry the page texts: state 'ok', no page read), else the M&S
    page's facts merged over them (fetch_page_facts). facts is never None (at least the csv facts)."""
    from content_facts import has_source_facts, merge_facts, ms_facts_from_specs
    csv_facts = ms_facts_from_specs(group.get("specs_json"))
    if has_source_facts(csv_facts):
        return csv_facts, "ok"
    page, state = fetch_page_facts(group.get("url"), group.get("article"))
    if page is None:
        return csv_facts, state
    return merge_facts(csv_facts, page), state


def _suggest_attributes(article, color, record, attr_ids, api_call):
    from content_attributes import suggest_attributes
    return suggest_attributes(article, color, record, attr_ids, api_call=api_call)


def _checks_for(applied, item):
    checks = []
    if "photos" in applied:
        checks.append(cm.check_images_at_least(len(item["images"])))
    if "video" in applied:
        checks.append(cm.check_attr_present(cm.ATTR_VIDEO_LINK))
    if "rich" in applied:
        checks.append(cm.check_attr_present(cm.ATTR_RICH_CONTENT))
    if "size_table" in applied:
        checks.append(cm.check_attr_present(cm.ATTR_SIZE_TABLE))
    for attr_id in applied.get("attrs") or {}:
        checks.append(cm.check_attr_present(int(attr_id)))
    if "annotation" in applied:
        checks.append(cm.check_attr_present(ATTR_ANNOTATION))
    for key, attr_id in (("composition", ATTR_COMPOSITION), ("care", ATTR_CARE)):
        if isinstance(applied.get(key), str):
            checks.append(_check_attr_stripped(attr_id, applied[key]))
    return checks


def _check_attr_stripped(attr_id, expected):
    want = (expected or "").strip()
    return lambda record: str(cm.attr_value(record, attr_id) or "").strip() == want


def _attr_texts(record, attr_id):
    """Every non-empty value of an attribute on a live record, as text."""
    out = []
    for attr in (record or {}).get("attributes") or []:
        if attr.get("id") == attr_id:
            for v in attr.get("values") or []:
                text = str((v or {}).get("value") or "").strip()
                if text and text not in out:
                    out.append(text)
    return out


class GroupMedia:
    """Builds each group-level asset once (lazily) and remembers what was
    uploaded so it can be cleaned up."""

    def __init__(self, group, dry_run, notes, facts=None, preview=False):
        self.group = group
        self.dry_run = dry_run
        self.notes = notes
        self.facts = facts          # content_facts dict (task #396), None = from products.csv
        self.preview = preview      # --preview-texts: real texts in a dry run (nothing pushed)
        self.generated_any = False
        self._crops = None
        self._video = False
        self._rich = False
        self._size = False
        self._annotation = False
        self._label = False
        self.text_failed = False    # the model was asked but no valid description came back

    def _source_images(self, record):
        return self.group.get("image_urls") or list((record or {}).get("images") or [])

    def crop_urls(self, needed, record):
        """Up to `needed` public crop URLs (fewer if the group lacks distinct
        real photos)."""
        if self._crops is None or len(self._crops) < needed:
            key = self.group["key"]
            if self.dry_run:
                self._crops = [f"dry-run://extra_photos/{key}/zoom_{i}.jpg" for i in range(1, needed + 1)]
            else:
                src = self._source_images(record)
                try:
                    paths = cm.generate_crops(self.group["article"], self.group["color"], src,
                                              target=len(src) + needed)
                    self.generated_any = True
                    self._crops = [cm.upload_to_r2(p) for p in paths]
                except Exception as e:
                    self.notes.append(f"crops failed: {e}")
                    self._crops = []
        return self._crops[:needed]

    def video_url(self, record):
        if self._video is False:
            key = self.group["key"]
            if self.dry_run:
                self._video = f"dry-run://videos/{key}/video.mp4"
            else:
                try:
                    path = cm.generate_video(self.group["article"], self.group["color"],
                                             self._source_images(record))
                    self.generated_any = True
                    self._video = cm.upload_to_r2(path) if path else None
                    if not path:
                        self.notes.append("video: nothing rendered")
                except Exception as e:
                    self.notes.append(f"video failed: {e}")
                    self._video = None
        return self._video

    def rich_content(self, record):
        if self._rich is False:
            translation = _load_translation(self.group["article"])
            if not translation:
                self.notes.append("rich: no translation on file")
                self._rich = None
            else:
                try:
                    self._rich = cm.build_rich_content(self.group["article"], translation,
                                                       self._source_images(record))
                except Exception as e:
                    self.notes.append(f"rich failed: {e}")
                    self._rich = None
        return self._rich

    def translation(self, record):
        """The on-file translation the description writer is given (improve_content_hm overrides it)."""
        return _load_translation(self.group["article"])

    def product_name(self, record):
        """The product name the description writer is given (improve_content_hm overrides it)."""
        return (record or {}).get("name") or self.group.get("name")

    def _facts(self):
        if self.facts is None:
            from content_facts import ms_facts_from_specs
            self.facts = ms_facts_from_specs(self.group.get("specs_json"))
        return self.facts

    def colour(self, record):
        """The item's colour as we know it: the group colour plus the record's 10096 / 10097 values."""
        parts = []
        for text in [str(self.group.get("color") or "").strip()] + _attr_texts(record, ATTR_COLOUR) \
                + _attr_texts(record, ATTR_COLOUR_NAME):
            if text and text not in parts:
                parts.append(text)
        return " / ".join(parts) or None

    def long_annotation(self, record):
        """300-480 character description from the source facts (content_text), once per article+colour
        group. Dry run: a 360-character placeholder, no model call (unless --preview-texts)."""
        if self._annotation is False:
            if self.dry_run and not self.preview:
                self._annotation = "Проверка " * 40
            else:
                from content_facts import has_source_facts
                translation = self.translation(record)
                facts = self._facts()
                if not translation and not has_source_facts(facts):
                    self.notes.append("annotation: no translation on file and no page facts")
                    self._annotation = None
                else:
                    try:
                        from content_text import build_annotation
                        text, err = build_annotation(self.product_name(record), translation, facts,
                                                     colour=self.colour(record))
                        if err:
                            self.notes.append(f"annotation: {err}")
                        self._annotation = text
                    except Exception as e:
                        self.notes.append(f"annotation failed: {e}")
                        self._annotation = None
                    self.text_failed = not self._annotation
        return self._annotation

    def label(self):
        """{"composition", "care"} (Russian Состав / Уход) from the source label, once per group; a part
        is None when the source has none or no valid text was built. Dry run: no model call."""
        if self._label is False:
            empty = {"composition": None, "care": None}
            facts = self._facts() or {}
            if (self.dry_run and not self.preview) or not (facts.get("composition") or facts.get("care")):
                self._label = empty
            else:
                try:
                    from content_text import build_label
                    label, notes = build_label(facts.get("composition"), facts.get("care"))
                    self.notes.extend(notes or [])
                    self._label = {**empty, **{k: v for k, v in (label or {}).items() if k in empty}}
                except Exception as e:
                    self.notes.append(f"label failed: {e}")
                    self._label = empty
        return self._label

    def size_table(self):
        if self._size is False:
            try:
                self._size = cm.size_table_for(self.group.get("name"), url=self.group.get("url") or None)
            except Exception as e:
                self.notes.append(f"size-table failed: {e}")
                self._size = None
        return self._size

    def cleanup(self):
        """Deletes the group's generated files locally and on R2."""
        if self.dry_run or not self.generated_any:
            return
        a, c = self.group["article"], self.group["color"]
        cm.cleanup_group_media(a, c, cm.PHOTOS_DIR, cm.R2_PREFIX_BY_LOCAL_DIR[cm.PHOTOS_DIR])
        cm.cleanup_group_media(a, c, cm.VIDEOS_DIR, cm.R2_PREFIX_BY_LOCAL_DIR[cm.VIDEOS_DIR])


def plan_group(group, snapshot, records, photo_default=TARGET_PHOTO_COUNT, photo_cap=MAX_PHOTO_COUNT):
    """[(offer_id, actions)] for offer_ids of the group that need anything.
    Size-table availability is resolved by the caller via `group['_size']`."""
    planned = []
    for oid in group["offer_ids"]:
        if not cm.is_ms_offer_id(oid):
            continue
        record = records.get(oid)
        if not record:
            continue
        actions = select_actions(snapshot.get(oid), record, group.get("_size_available", False),
                                 photo_default, photo_cap, group.get("_media_ok", True),
                                 facts_ok=group.get("_facts_ok", False))
        if actions:
            planned.append((oid, actions))
    return planned


def checked_annotation(text, notes=None):
    """The description as it may go into 4191: content_text.validate() (300-480 characters, Cyrillic, no
    measurements, ...) passed and never over ANNOTATION_OK_MAX (500). None otherwise (nothing is sent)."""
    from content_text import validate
    try:
        text = validate(text)
    except ValueError as e:
        note = f"annotation rejected before the push: {e}"
        if notes is not None and note not in notes:
            notes.append(note)
        return None
    return text if 0 < len(text) <= ANNOTATION_OK_MAX else None


def add_annotation(record, media, overrides, applied):
    """The description for one offer (media.long_annotation, checked again: 300-480, never over 500) into
    overrides[4191] / applied["annotation"], plus Состав (4604) / Уход (4655) from the source label
    (media.label) in the same push, only where the live value differs; applied["changes"] = {before, after}
    of the changed attributes (undo). Returns True when a description was added. Shared with
    improve_content_hm.py (task #397): media needs long_annotation(record), label(), notes, dry_run,
    preview and text_failed."""
    text = media.long_annotation(record)
    if text:
        text = checked_annotation(text, media.notes)   # last guard: 300-480, never > 500
        if not text:
            media.text_failed = True
    if not text:
        return False
    before, after = {}, {}
    overrides[ATTR_ANNOTATION] = text
    applied["annotation"] = True if media.dry_run and not media.preview else len(text)
    before[str(ATTR_ANNOTATION)] = cm.attr_value(record, ATTR_ANNOTATION)
    after[str(ATTR_ANNOTATION)] = text
    # Состав / Уход from the source label, in the same push, only where the live value differs
    import content_text
    label = media.label() or {}
    for key, attr_id, differs in (("composition", ATTR_COMPOSITION, content_text.composition_differs),
                                  ("care", ATTR_CARE, content_text.care_differs)):
        new = label.get(key)
        if not new:
            continue
        live = cm.attr_value(record, attr_id)
        if differs(live, new):
            overrides[attr_id] = new
            applied[key] = new
            before[str(attr_id)] = live
            after[str(attr_id)] = new
    applied["changes"] = {"before": before, "after": after}
    return True


def annotation_log_fields(applied):
    """The offer log entry's description keys (task #396) for an applied description, else {}:
    annotation_chars, composition_changed, care_changed, before, after."""
    if "annotation" not in (applied or {}):
        return {}
    changes = applied.get("changes") or {}
    text = (changes.get("after") or {}).get(str(ATTR_ANNOTATION)) or ""
    return {"annotation_chars": len(text), "composition_changed": bool(applied.get("composition")),
            "care_changed": bool(applied.get("care")), "before": changes.get("before") or {},
            "after": changes.get("after") or {}}


def build_offer_item(oid, actions, record, price_info, media, group, api_call):
    """(item, applied_actions) for one offer_id; applied omits actions whose
    content couldn't be built. item is None when nothing is left."""
    overrides = {}
    generated = []
    applied = {}
    if "photos" in actions:
        needed = actions["photos"] - len(record.get("images") or [])
        urls = media.crop_urls(needed, record) if needed > 0 else []
        if urls:
            generated = urls
            applied["photos"] = actions["photos"]
    if actions.get("video"):
        url = media.video_url(record)
        if url:
            overrides[cm.ATTR_VIDEO_LINK] = url
            overrides[cm.ATTR_VIDEO_TITLE] = record.get("name") or ""
            overrides[cm.ATTR_VIDEO_COVER] = None  # stays unset (business decision)
            applied["video"] = True
    if actions.get("rich"):
        rich = media.rich_content(record)
        if rich:
            overrides[cm.ATTR_RICH_CONTENT] = rich
            applied["rich"] = True
    if actions.get("size_table"):
        table = media.size_table()
        if table:
            overrides[cm.ATTR_SIZE_TABLE] = table
            applied["size_table"] = True
    if actions.get("attrs"):
        try:
            suggested = _suggest_attributes(group["article"], group["color"], record,
                                            actions["attrs"], api_call) or {}
        except Exception as e:
            media.notes.append(f"attrs failed: {e}")
            suggested = {}
        suggested = {int(k): v for k, v in suggested.items() if v}
        if suggested:
            for k, v in suggested.items():
                overrides.setdefault(k, v)
            applied["attrs"] = suggested
    if actions.get("annotation"):
        add_annotation(record, media, overrides, applied)
    if not any(k in applied for k in ACTION_KEYS):
        return None, {}
    if ATTR_ANNOTATION in overrides and len(str(overrides[ATTR_ANNOTATION])) > ANNOTATION_OK_MAX:
        raise ValueError(f"{oid}: description over {ANNOTATION_OK_MAX} characters -- not sent")
    item = cm.build_merged_import_item(record, price_info, attr_overrides=overrides,
                                       generated_images=generated)
    return item, applied


PRICE_LOCKED = "price_locked"   # task #432: the price job kept price_push.lock for the whole wait


def take_price_lock(ctx, name):
    """Task #432: takes price_push.lock before a group's price read (never in a dry run), waiting at most
    CONTENT_PRICE_LOCK_WAIT_S (45 min) for the price job's push. Still held -> one line, ctx["price_lock_stopped"]
    set, False: no more content pushes this run. -> True when the group may read prices and push."""
    if ctx.get("dry_run"):
        return True
    if ctx.get("price_lock_stopped"):
        return False
    wait_s = ctx.get("price_lock_wait_s", price_push_lock.CONTENT_PRICE_LOCK_WAIT_S)
    got, _ = price_push_lock.hold_for_prices(
        name, wait_s, waiting_text=lambda i: f"  waiting for the price job's push (lock since {price_push_lock._since(i)})",
        **(ctx.get("price_lock_kw") or {}))
    if not got:
        ctx["price_lock_stopped"] = True
        print(f"Price job still pushing after {int(wait_s // 60)} min - no more content pushes this run")
    return got


def process_group(group, ctx):
    """Plans, builds, pushes and verifies one group. Returns the group status:
    "verified", "retry", "nothing_to_do", "text_failed", "text_stopped", "offer_cap", "no_quota",
    "price_locked" (task #432) or "dry_run". Task #396: when a description may be rewritten (an offer under 300 characters, annotation
    allowed by --only), the group's source facts are read first (products.csv, else the M&S page)."""
    api_call, dry_run = ctx["api_call"], ctx["dry_run"]
    snapshot, stats = ctx["snapshot"], ctx["stats"]
    today = ctx["today"]

    offer_ids = [o for o in group["offer_ids"] if cm.is_ms_offer_id(o)]
    records = cm.fetch_attributes(offer_ids, api_call=api_call)
    notes = []
    only = ctx.get("only")
    no_text = bool(ctx.get("no_text"))
    text_allowed = (not only or "annotation" in only) and not no_text
    facts, facts_state = None, None
    short = [o for o in offer_ids if records.get(o) and annotation_length(records[o]) < ANNOTATION_REWRITE_BELOW]
    cap = ctx.get("offer_cap")
    if (short and text_allowed and only == {"annotation"} and cap is not None
            and stats["offers"] + stats["failed"] + len(short) > cap):
        # descriptions only: the group can't fit under --limit-offers -- don't read its page for nothing
        print(f"  {group['key']}: {len(short)} short description(s) would pass the --limit-offers {cap} cap "
              f"-- skipped")
        return "offer_cap"
    if text_allowed and short:
        facts, facts_state = group_facts(group)
        if facts_state != "ok":
            stats["groups_no_facts"] = stats.get("groups_no_facts", 0) + 1
    from content_facts import describe_facts, has_source_facts
    group["_facts_ok"] = facts_state == "ok" and has_source_facts(facts)
    preview = bool(dry_run and ctx.get("preview_left", 0) > 0)
    media = GroupMedia(group, dry_run, notes, facts=facts, preview=preview)
    group["_size_available"] = bool(media.size_table()) if not only or "size_table" in only else False
    group["_media_ok"] = ctx.get("media_ok", True)
    planned = plan_group(group, snapshot, records, ctx["photo_default"], ctx["photo_cap"])
    if only:  # --only: keep just those actions (e.g. descriptions only)
        planned = [(o, a) for o, a in ((o, {k: v for k, v in a.items() if k in only}) for o, a in planned) if a]
    if no_text:  # MAX_TEXT_FAILURES reached: no more description attempts this run
        wanted_text = any("annotation" in a for _, a in planned)
        planned = [(o, a) for o, a in ((o, {k: v for k, v in a.items() if k != "annotation"}) for o, a in planned) if a]
        if wanted_text and not planned:
            return "text_stopped"   # not logged: the group is looked at again on the next run

    def log_group(status, extra=None):
        if dry_run:
            return
        entry = {"type": "group", "date": today.isoformat(), "ts": datetime.now().isoformat(timespec="seconds"),
                 "group": group["key"], "article": group["article"], "color": group["color"],
                 "offers": len(planned), "status": status, "notes": notes,
                 "rule": CONTENT_RULE, "source_facts": facts_state}
        entry.update(extra or {})
        append_log(entry, ctx["log_path"])

    if not planned:
        log_group("nothing_to_do")
        return "nothing_to_do"

    if cap is not None and stats["offers"] + stats["failed"] + len(planned) > cap:
        print(f"  {group['key']}: {len(planned)} offer(s) would pass the --limit-offers {cap} cap -- skipped")
        return "offer_cap"

    budget = ctx["budget"]
    available = budget.available()
    if available < len(planned):
        print(f"  {group['key']}: needs {len(planned)} update(s), only {available} allowed -- skipped")
        return "no_quota"

    text_planned = sum(1 for _, a in planned if "annotation" in a)
    stats["desc_candidates"] = stats.get("desc_candidates", 0) + text_planned
    # Task #432: no price read just before the price job's push (the import would put the old price back)
    if not take_price_lock(ctx, "improve_content"):
        return PRICE_LOCKED
    try:
        prices = cm.fetch_prices([o for o, _ in planned], api_call=api_call)
        print(f"{group['key']} (min rating {_fmt_avg(group['min_rating'])}, "
              f"{len(planned)} offer(s)){' [DRY RUN]' if dry_run else ''}")
        if facts_state is not None:
            print(f"  source facts: {describe_facts(facts)} (page {facts_state})")
        if preview and text_planned:
            ctx["preview_left"] -= 1
            _print_preview(media, records[next(o for o, a in planned if "annotation" in a)])

        all_ok = True
        pushed_ok = 0
        for oid, actions in planned:
            record = records[oid]
            before = _rating(snapshot.get(oid))
            entry = {"type": "offer", "date": today.isoformat(), "ts": None, "group": group["key"],
                     "offer_id": oid, "before_rating": before, "actions": [], "verified": False,
                     "errors": None}
            try:
                item, applied = build_offer_item(oid, actions, record, prices.get(oid), media, group, api_call)
            except Exception as e:
                item, applied = None, {}
                entry["errors"] = [str(e)]
            entry["actions"] = [k for k in ACTION_KEYS if k in applied]
            entry.update(annotation_log_fields(applied))
            if item is None:
                print(f"  {oid}: nothing buildable ({describe_actions(actions, record)})"
                      + (f" -- {entry['errors'][0]}" if entry["errors"] else ""))
                if entry["errors"]:
                    all_ok = False
                    stats["failed"] += 1
                    entry["ts"] = datetime.now().isoformat(timespec="seconds")
                    if not dry_run:
                        append_log(entry, ctx["log_path"])
                    break
                continue

            if dry_run:
                print(f"  {oid}: {describe_actions(applied, record)} "
                      f"({len(item['images'])} images, {len(item['attributes'])} attributes)")
                pushed_ok += 1
                _count(stats, applied)
                continue

            budget.spend(1)
            try:
                result = cm.push_one_and_verify(item, _checks_for(applied, item), api_call=api_call)
                entry["verified"] = bool(result.get("verified"))
                entry["status"] = result.get("status")
                entry["errors"] = result.get("errors") or None
            except Exception as e:
                entry["errors"] = [str(e)]
            entry["ts"] = datetime.now().isoformat(timespec="seconds")
            append_log(entry, ctx["log_path"])
            mark = "OK " if entry["verified"] else "FAIL"
            print(f"  {mark} {oid}: {describe_actions(applied, record)}"
                  + ("" if entry["verified"] else f" -- {entry['errors']}"))
            if entry["verified"]:
                pushed_ok += 1
                _count(stats, applied)
            else:
                stats["failed"] += 1
                all_ok = False
                break  # stop the group on the first rejection

        for note in notes:
            if note.startswith(("annotation", "label")):
                print(f"  ! {note}")

        if dry_run:
            if pushed_ok:
                stats["groups"] += 1
            return "dry_run"

        if all_ok and pushed_ok:
            # Ozon downloads photos/videos from our URLs LATER, on its own schedule: deleting right
            # after the push left Ozon nothing to fetch (2026-11-25). Files stay on R2 for
            # MEDIA_KEEP_DAYS and are removed by cleanup_old_media() on a later run.
            stats["groups"] += 1
            log_group("verified", {"verified_offers": pushed_ok, "media_pending_cleanup": media.generated_any})
            return "verified"
        if all_ok and text_planned and media.text_failed:
            # a description was planned but no valid text could be built: tried again on the next run
            log_group("text_failed")
            return "text_failed"
        if all_ok:
            log_group("nothing_to_do")
            return "nothing_to_do"
        log_group("retry", {"verified_offers": pushed_ok})
        return "retry"
    finally:
        if not dry_run:
            price_push_lock.release()


def _print_preview(media, record):
    """--preview-texts: the real description and label of one group (dry run, nothing pushed)."""
    from content_text import validate
    text = media.long_annotation(record)
    if text:
        try:
            validate(text)
            verdict = "valid"
        except ValueError as e:
            verdict = f"INVALID: {e}"
        print(f"  preview description ({len(text)} chars, {verdict}): {text}")
    else:
        print("  preview description: none built")
    label = media.label() or {}
    print(f"  preview composition (4604): {label.get('composition') or '(none: live value kept)'}")
    print(f"  preview care (4655): {label.get('care') or '(none: live value kept)'}")


def _count(stats, applied):
    stats["offers"] += 1
    for k in ACTION_KEYS:
        if k in applied:
            stats[k] += 1
    for k in ("composition", "care"):
        if applied.get(k):
            stats[k] = stats.get(k, 0) + 1


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def media_due_for_cleanup(log_entries, today, keep_days=MEDIA_KEEP_DAYS):
    """[(group, article, color)] whose generated media were pushed >= keep_days ago and not yet
    cleaned up (a later 'cleanup' log entry for the group, or a newer push, resets it)."""
    pending, done = {}, set()
    for e in log_entries:
        if e.get("type") == "group" and e.get("media_pending_cleanup"):
            pending[e["group"]] = e
        elif e.get("type") == "cleanup":
            done.add((e.get("group"), e.get("pushed_date")))
    due = []
    for g, e in pending.items():
        try:
            d = date.fromisoformat(e.get("date"))
        except (TypeError, ValueError):
            continue
        if (today - d).days >= keep_days and (g, e.get("date")) not in done:
            due.append((g, e.get("article"), e.get("color"), e.get("date")))
    return due


def cleanup_old_media(log_entries, today, log_path, keep_days=MEDIA_KEEP_DAYS):
    """Deletes local + R2 copies of media pushed >= keep_days ago (business instruction
    2026-08-27: don't keep videos/crops; delayed so Ozon has fetched them first)."""
    for g, article, color, pushed in media_due_for_cleanup(log_entries, today, keep_days):
        try:
            cm.cleanup_group_media(article, color, cm.PHOTOS_DIR, cm.R2_PREFIX_BY_LOCAL_DIR[cm.PHOTOS_DIR])
            cm.cleanup_group_media(article, color, cm.VIDEOS_DIR, cm.R2_PREFIX_BY_LOCAL_DIR[cm.VIDEOS_DIR])
            append_log({"type": "cleanup", "date": today.isoformat(), "group": g, "pushed_date": pushed}, log_path)
            print(f"  cleaned up media of {g} (pushed {pushed})")
        except Exception as e:
            print(f"  ! cleanup of {g} failed: {e}")


def run(args, api_call=None, today=None, products_rows=None):
    if api_call is None:
        from ozon_client import call as api_call
    today = today or date.today()
    started = time.monotonic()
    deadline = started + max(0.0, float(args.max_minutes)) * 60
    reset_page_fetches()

    def finish(stats, before_avg=None, after_avg=None):
        print(format_descriptions_line(stats, args.dry_run))
        print(format_done_line(stats, before_avg, after_avg))
        return stats

    snapshot = ensure_snapshot(args.snapshot)
    log_entries = load_log(args.log)
    if not args.dry_run:
        cleanup_old_media(log_entries, today, args.log)

    n, before_avg, after_avg = yesterday_batch_change(log_entries, snapshot, today)
    if n:
        print(f"Yesterday's batch: {n} offer(s), avg rating {before_avg:.1f} -> {after_avg:.1f}")
    else:
        print("Yesterday's batch: no verified offers to compare.")

    stats = new_stats()
    if n and before_avg - after_avg > BATCH_DROP_STOP and not args.dry_run and not args.only_offers:
        # 2026-12-02: a change that lowered the rating was repeated on 150 more offers. Never again.
        print(f"STOP: yesterday's batch got WORSE ({before_avg:.1f} -> {after_avg:.1f} avg over {n} offer(s)). "
              f"Nothing is pushed today: find out why first (content_improvement_log.jsonl, "
              f"content_rating_snapshot.json). Exit code 2.")
        stats["stopped"] = True
        return finish(stats, before_avg, after_avg)
    if not snapshot:
        print("No rating snapshot -- nothing to do.")
        return finish(stats, before_avg, after_avg)

    rows = products_rows if products_rows is not None else load_products(args.products)
    offer_to_group, group_info = build_offer_index(rows)

    try:
        live = cm.find_live_ms_offer_ids(api_call=api_call)
    except Exception as e:
        print(f"  ! could not list live offer_ids: {e} -- stopping")
        return finish(stats, before_avg, after_avg)

    groups = build_groups(snapshot, offer_to_group, group_info, live)
    test_ids = load_test_push_offer_ids(args.test_push_log)
    if test_ids:   # the owner's 2026-12-14 test pushes (and their sibling sizes) are never touched
        held = {g["key"] for g in groups if any(o in test_ids for o in g["offer_ids"])}
        groups = [g for g in groups if g["key"] not in held]
        print(f"{len(held)} group(s) with offers from {os.path.basename(args.test_push_log)} "
              f"(the owner's test pushes) -- skipped")
    try:
        off_sale = cm.removed_from_sale([o for g in groups for o in g["offer_ids"]], api_call=api_call)
    except Exception as e:
        print(f"  ! status read failed ({e}) -- not filtering removed-from-sale listings")
        off_sale = set()
    if off_sale:
        for g in groups:
            g["offer_ids"] = [o for o in g["offer_ids"] if o not in off_sale]
        groups = [g for g in groups if g["offer_ids"]]
        print(f"{len(off_sale)} offer(s) are removed from sale on Ozon -- skipped")
    try:
        stock = fetch_stock(sorted({o for g in groups for o in g["offer_ids"]}))
    except Exception as e:
        print(f"  ! stock read failed ({e}) -- ranking without stock priority")
        stock = None
    skip = cooldown_groups(log_entries, today, args.cooldown_days, min_rule=CONTENT_RULE)
    if args.only_offers:  # an explicit list (e.g. a repair): just these offers, cooldown doesn't apply
        want = load_offer_list(args.only_offers)
        groups = [dict(g, offer_ids=[o for o in g["offer_ids"] if o in want]) for g in groups]
        groups = [g for g in groups if g["offer_ids"]]
        skip = set()
        print(f"Only the {len(want)} listed offer(s): {sum(len(g['offer_ids']) for g in groups)} found in "
              f"{len(groups)} group(s)")
    ranked = rank_groups(groups, stock, skip)
    print(f"{len(groups)} group(s) rated, {len(skip & {g['key'] for g in groups})} in cooldown, "
          f"{len(ranked)} candidate(s)")

    budget = UpdateBudget(api_call, args.update_share)
    print(f"daily_update allowance for this job: {budget.start_allowed}")

    media_ok = media_host_usable()
    if not media_ok:
        print("Photos/videos OFF: no media host Ozon can download from (set MEDIA_S3_* in .env).")
    ctx = {"media_ok": media_ok, "api_call": api_call, "dry_run": args.dry_run, "snapshot": snapshot, "stats": stats,
           "today": today, "budget": budget, "log_path": args.log,
           "photo_default": args.photo_target, "photo_cap": MAX_PHOTO_COUNT,
           "only": set(args.only) if args.only else None, "offer_cap": args.limit_offers,
           "preview_left": args.preview_texts if args.dry_run else 0, "no_text": False}
    if args.only:
        print(f"Only: {', '.join(sorted(args.only))}")

    attempted = 0
    text_failures = 0
    for group in ranked:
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
            status = process_group(group, ctx)
        except Exception as e:
            print(f"  ! {group['key']}: {e}")
            stats["failed"] += 1
            status = "error"
        if status == PRICE_LOCKED:
            break   # task #432: the price job is still pushing; nothing more this run
        if status in ("verified", "retry", "dry_run", "error", "text_failed"):
            attempted += 1
        if status == "text_failed":
            text_failures += 1
            if text_failures >= MAX_TEXT_FAILURES and not ctx["no_text"]:
                ctx["no_text"] = True
                print(f"{text_failures} group(s) got no valid description -- no more description attempts "
                      f"this run (they are tried again on the next run).")

    if args.dry_run:
        print("DRY RUN -- nothing uploaded or imported; counts above are planned, not pushed.")
    return finish(stats, before_avg, after_avg)


def load_offer_list(path):
    """Offer ids from a JSON list or a text file (one per line, # comments) -> set."""
    text = Path(path).read_text(encoding="utf-8-sig")
    try:
        data = json.loads(text)
        items = data if isinstance(data, list) else []
    except ValueError:
        items = [line.split("#")[0] for line in text.splitlines()]
    return {str(x).strip() for x in items if str(x).strip()}


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Daily rating-driven content improvement (photos, "
                                             "video, rich content, size table, attributes).")
    ap.add_argument("--dry-run", action="store_true",
                    help="build and print planned actions per offer_id; no R2 upload, no import")
    ap.add_argument("--limit-groups", type=int, default=DAILY_CONTENT_GROUPS,
                    help=f"max (article, color) groups to improve (default {DAILY_CONTENT_GROUPS})")
    ap.add_argument("--max-minutes", type=float, default=DEFAULT_MAX_MINUTES,
                    help=f"wall-clock budget; stops cleanly between groups (default {DEFAULT_MAX_MINUTES})")
    ap.add_argument("--cooldown-days", type=int, default=CONTENT_COOLDOWN_DAYS,
                    help=f"skip groups improved within this many days (default {CONTENT_COOLDOWN_DAYS})")
    ap.add_argument("--photo-target", type=int, default=TARGET_PHOTO_COUNT,
                    help=f"photo count when the condition gives none (default {TARGET_PHOTO_COUNT}, "
                         f"max {MAX_PHOTO_COUNT})")
    ap.add_argument("--update-share", type=float, default=CONTENT_UPDATE_SHARE,
                    help=f"max share of the remaining daily_update quota (default {CONTENT_UPDATE_SHARE})")
    ap.add_argument("--only", type=lambda v: [x.strip() for x in v.split(",") if x.strip()], default=None,
                    help=f"comma list of actions to do, others are left alone ({', '.join(ACTION_KEYS)}); "
                         f"e.g. --only annotation = descriptions only")
    ap.add_argument("--only-offers", default=None,
                    help="file with offer ids (JSON list or one per line): only these, cooldown ignored")
    ap.add_argument("--limit-offers", type=int, default=None,
                    help="max offers pushed (or failed) per run; a group that would pass it is skipped")
    ap.add_argument("--preview-texts", type=int, default=0, metavar="N",
                    help="dry run only: build the real description and Состав/Уход for the first N groups "
                         "and print them with their length and check result (model calls, nothing pushed)")
    ap.add_argument("--snapshot", default=SNAPSHOT_FILE, help=argparse.SUPPRESS)
    ap.add_argument("--log", default=LOG_FILE, help=argparse.SUPPRESS)
    ap.add_argument("--products", default=PRODUCTS_CSV, help=argparse.SUPPRESS)
    ap.add_argument("--test-push-log", default=TEST_PUSH_LOG, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.preview_texts and not args.dry_run:
        ap.error("--preview-texts needs --dry-run (it only prints, nothing is pushed)")
    args.preview_texts = max(0, args.preview_texts)
    args.photo_target = max(1, min(args.photo_target, MAX_PHOTO_COUNT))
    args.update_share = max(0.0, min(args.update_share, CONTENT_UPDATE_SHARE))
    bad = [a for a in (args.only or []) if a not in ACTION_KEYS]
    if bad:
        ap.error(f"--only: unknown action(s) {bad}; choose from {', '.join(ACTION_KEYS)}")
    return args


def main(argv=None):
    stats = run(parse_args(argv))
    if stats and stats.get("stopped"):
        sys.exit(2)


if __name__ == "__main__":
    main()
