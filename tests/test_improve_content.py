"""Offline tests for improve_content.py -- Ozon, R2, ffmpeg and Claude are mocked."""
import json
import os
import re
from datetime import date

import pytest

import content_media as cm
import improve_content as ic
import price_push_lock

TODAY = date(2026, 11, 24)


def _cond(key, description, cost=5):
    return {"key": key, "description": description, "cost": cost}


def _rating(rating, unmet=(), improve_attrs=()):
    return {
        "rating": rating,
        "groups": [
            {"key": "media", "unmet_conditions": [c for c in unmet if c["key"].startswith("media")],
             "improve_attributes": []},
            {"key": "important_attributes",
             "unmet_conditions": [c for c in unmet if not c["key"].startswith("media")],
             "improve_attributes": [{"id": a, "name": f"attr {a}"} for a in improve_attrs]},
        ],
    }


PHOTO_UNMET = _cond("media_images_count", "Добавьте не менее 10 фото", 10)


def _record(offer_id, images=3, video=None, rich=None, size=None, annotation="Платье из вискозы. " * 10):
    """A live Ozon record; by default with a 190-character description (scores the full 100, no action)."""
    attrs = [{"id": 9163, "values": [{"dictionary_value_id": 1, "value": "Женский"}]}]
    if annotation:
        attrs.append({"id": ic.ATTR_ANNOTATION, "values": [{"value": annotation}]})
    if video:
        attrs.append({"id": cm.ATTR_VIDEO_LINK, "values": [{"value": video}]})
    if rich:
        attrs.append({"id": cm.ATTR_RICH_CONTENT, "values": [{"value": rich}]})
    if size:
        attrs.append({"id": cm.ATTR_SIZE_TABLE, "values": [{"value": size}]})
    return {
        "offer_id": offer_id, "name": "Платье", "description_category_id": 200000933,
        "type_id": 1, "attributes": attrs,
        "images": [f"https://ms/{offer_id}/{i}.jpg" for i in range(images)],
        "primary_image": None,
        "weight": 1, "weight_unit": "g", "depth": 1, "width": 1, "height": 1, "dimension_unit": "mm",
    }


# --- pure helpers ------------------------------------------------------------

def test_photo_target_reads_threshold_and_caps():
    assert ic.photo_target_from_conditions(_rating(50, [PHOTO_UNMET])) == 10
    big = _cond("media_images", "Нужно 20 изображений")
    assert ic.photo_target_from_conditions(_rating(50, [big])) == ic.MAX_PHOTO_COUNT
    plain = _cond("media_photo", "Добавьте больше фото")
    assert ic.photo_target_from_conditions(_rating(50, [plain])) == ic.TARGET_PHOTO_COUNT
    video_only = _cond("media_video", "Добавьте видео")
    assert ic.photo_target_from_conditions(_rating(50, [video_only])) is None
    assert ic.photo_target_from_conditions(_rating(50, [])) is None


def test_select_actions_photo_unmet_gives_crops_and_video_set_gives_no_video():
    rec = _record("MS-A-BLACK-40", images=3, video="https://v.mp4", rich="{}", size="{}")
    actions = ic.select_actions(_rating(40, [PHOTO_UNMET]), rec, size_table_available=True)
    assert actions == {"photos": 10}


def test_select_actions_fills_missing_video_rich_size_and_attrs():
    rec = _record("MS-A-BLACK-40", images=12)
    rating = _rating(40, [PHOTO_UNMET, _cond("imp_attr", "Заполните атрибуты")],
                     improve_attrs=[4495, 31, cm.ATTR_RICH_CONTENT])
    actions = ic.select_actions(rating, rec, size_table_available=True)
    # 12 images already >= 10 -> no crops; protected/managed attrs filtered out
    assert actions == {"video": True, "rich": True, "size_table": True, "attrs": [4495]}
    no_chart = ic.select_actions(rating, rec, size_table_available=False)
    assert "size_table" not in no_chart


def test_missing_points_sums_unmet_cost():
    rating = _rating(40, [_cond("media_a", "x", 10), _cond("imp", "y", 2.5)])
    assert ic.missing_points(rating) == 12.5


def test_allowed_updates_cap_math():
    assert ic.allowed_updates({"daily_update": {"limit": 1000, "usage": 400}}) == 300
    assert ic.allowed_updates({"daily_update": {"limit": 1000, "usage": 999}}) == 0  # floor(0.5)
    assert ic.allowed_updates({"daily_update": {"limit": 1000, "usage": 1000}}) == 0
    assert ic.allowed_updates({"daily_update": {"limit": 1000, "usage": 1200}}) == 0
    assert ic.allowed_updates({}) == 0
    assert ic.allowed_updates(None) == 0
    assert ic.allowed_updates({"daily_update": {"limit": 11, "usage": 0}}, share=0.5) == 5


def test_update_budget_takes_smaller_of_start_and_live():
    usage = {"v": 0}

    def api(path, payload=None):
        assert path == "/v4/product/info/limit"
        return {"daily_update": {"limit": 100, "usage": usage["v"]}}

    b = ic.UpdateBudget(api)
    assert b.start_allowed == 50
    b.spend(10)
    assert b.available() == 40          # live usage lags -> own counter wins
    usage["v"] = 80
    assert b.available() == 10          # live usage caught up and is smaller


def test_cooldown_skip_and_retry_lifts_it():
    log = [
        {"type": "group", "group": "A_BLACK", "date": "2026-11-20", "status": "verified"},
        {"type": "group", "group": "B_RED", "date": "2026-11-10", "status": "verified"},   # too old
        {"type": "group", "group": "C_BLUE", "date": "2026-11-22", "status": "verified"},
        {"type": "group", "group": "C_BLUE", "date": "2026-11-23", "status": "retry"},
        {"type": "group", "group": "D_GREEN", "date": "2026-11-23", "status": "nothing_to_do"},
        {"type": "group", "group": "E_WHITE", "date": "2026-11-23", "status": "verified", "dry_run": True},
    ]
    assert ic.cooldown_groups(log, TODAY, 7) == {"A_BLACK", "D_GREEN"}


def test_rank_groups_in_stock_first_then_lowest_rating():
    groups = [
        {"key": "g1", "offer_ids": ["MS-1"], "min_rating": 20.0, "missing_points": 5},
        {"key": "g2", "offer_ids": ["MS-2"], "min_rating": 40.0, "missing_points": 5},
        {"key": "g3", "offer_ids": ["MS-3"], "min_rating": 40.0, "missing_points": 30},
        {"key": "g4", "offer_ids": ["MS-4"], "min_rating": 10.0, "missing_points": 5},
    ]
    ranked = ic.rank_groups(groups, stock={"MS-1": 0, "MS-2": 3, "MS-3": 1, "MS-4": 2}, skip_keys={"g4"})
    assert [g["key"] for g in ranked] == ["g3", "g2", "g1"]


def test_build_groups_mixed_prefixes_only_ms_and_live():
    rows = [
        {"ms_article_code": "T1", "color": "Black", "size_label": "40 (UK 12)", "name": "Платье",
         "url": "u", "image_urls": "a|b"},
        {"ms_article_code": "T1", "color": "Black", "size_label": "42 (UK 14)", "name": "Платье",
         "url": "u", "image_urls": "a|b"},
        {"ms_article_code": "T1", "color": "Black", "size_label": "44 (UK 16)", "name": "Платье",
         "url": "u", "image_urls": "a|b"},
    ]
    offer_to_group, info = ic.build_offer_index(rows)
    snapshot = {
        "MS-T1-BLACK-40": _rating(30), "MS-T1-BLACK-42": _rating(50),
        "MS-T1-BLACK-44": _rating(10),            # archived -> not live
        "MAR-T1-BLACK-40": _rating(5),            # legacy prefix
    }
    offer_to_group["MAR-T1-BLACK-40"] = "T1_BLACK"  # even if it were mapped
    groups = ic.build_groups(snapshot, offer_to_group, info,
                             live_offer_ids={"MS-T1-BLACK-40", "MS-T1-BLACK-42", "MAR-T1-BLACK-40"})
    assert len(groups) == 1
    g = groups[0]
    assert g["offer_ids"] == ["MS-T1-BLACK-40", "MS-T1-BLACK-42"]
    assert g["min_rating"] == 30.0
    assert g["image_urls"] == ["a", "b"]


def test_yesterday_batch_change_and_summary_line():
    log = [
        {"type": "offer", "date": "2026-11-23", "offer_id": "MS-1", "verified": True, "before_rating": 40},
        {"type": "offer", "date": "2026-11-23", "offer_id": "MS-2", "verified": True, "before_rating": 60},
        {"type": "offer", "date": "2026-11-23", "offer_id": "MS-3", "verified": False, "before_rating": 10},
        {"type": "offer", "date": "2026-11-22", "offer_id": "MS-4", "verified": True, "before_rating": 10},
    ]
    snap = {"MS-1": {"rating": 70}, "MS-2": {"rating": 80}, "MS-3": {"rating": 99}, "MS-4": {"rating": 99}}
    n, before, after = ic.yesterday_batch_change(log, snap, TODAY)
    assert (n, before, after) == (2, 50.0, 75.0)

    stats = {"groups": 3, "offers": 7, "failed": 1, "photos": 2, "video": 3, "rich": 4,
             "size_table": 5, "attrs": 6}
    line = ic.format_done_line(stats, before, after)
    assert line == ("Done. 3 groups / 7 offers improved (photos 2, videos 3, rich 4, size-table 5, "
                    "attrs 6), 1 failed, descriptions 0, avg rating 50.0 -> 75.0 (yesterday's batch).")
    assert re.match(r"^Done\. \d+ groups / \d+ offers improved \(photos \d+, videos \d+, rich \d+, "
                    r"size-table \d+, attrs \d+\), \d+ failed, descriptions \d+, avg rating \S+ -> \S+ "
                    r"\(yesterday's batch\)\.$",
                    ic.format_done_line(ic.new_stats()))


# --- end-to-end run with mocks -----------------------------------------------

ROWS = [
    {"ms_article_code": "T1", "color": "Black", "size_label": f"{s} (UK {s - 28})", "name": "Elbise",
     "url": "https://ms/elbise", "image_urls": "https://ms/1.jpg|https://ms/2.jpg|https://ms/3.jpg"}
    for s in (40, 42)
] + [
    {"ms_article_code": "T2", "color": "Red", "size_label": "40 (UK 12)", "name": "Elbise",
     "url": "https://ms/elbise2", "image_urls": "https://ms/x.jpg"},
]


class FakeOzon:
    def __init__(self, limit=1000, usage=0):
        self.calls = []
        self.limit = limit
        self.usage = usage
        self.records = {
            "MS-T1-BLACK-40": _record("MS-T1-BLACK-40", images=3),
            "MS-T1-BLACK-42": _record("MS-T1-BLACK-42", images=3),
            "MS-T2-RED-40": _record("MS-T2-RED-40", images=1),
        }

    def __call__(self, path, payload=None):
        self.calls.append(path)
        if path == "/v4/product/info/limit":
            return {"daily_update": {"limit": self.limit, "usage": self.usage}}
        if path == "/v3/product/list":
            return {"result": {"items": [{"offer_id": o} for o in self.records], "last_id": ""}}
        if path == "/v4/product/info/attributes":
            ids = payload["filter"]["offer_id"]
            return {"result": [self.records[o] for o in ids if o in self.records]}
        if path == "/v5/product/info/prices":
            ids = payload["filter"]["offer_id"]
            return {"items": [{"offer_id": o, "price": {"price": "10", "currency_code": "USD", "vat": "0"}}
                              for o in ids]}
        raise AssertionError(f"unexpected Ozon call {path}")


@pytest.fixture
def env(tmp_path, monkeypatch):
    snap = {
        "MS-T1-BLACK-40": _rating(30, [PHOTO_UNMET], improve_attrs=[4495]),
        "MS-T1-BLACK-42": _rating(35, [PHOTO_UNMET], improve_attrs=[4495]),
        "MS-T2-RED-40": _rating(60, [PHOTO_UNMET]),
    }
    snap_path = tmp_path / "snap.json"
    snap_path.write_text(json.dumps(snap), encoding="utf-8")
    log_path = tmp_path / "log.jsonl"

    calls = {"crops": 0, "video": 0, "r2": [], "cleanup": [], "push": [], "delete_r2": 0}

    def fake_crops(article, color, urls, target=None, output_dir=None):
        calls["crops"] += 1
        return [f"generated_photos/{article}_{color.upper()}/zoom_{i}.jpg" for i in range(1, target - len(urls) + 1)]

    def fake_video(article, color, urls, output_dir=None):
        calls["video"] += 1
        return f"generated_videos/{article}_{color.upper()}/video.mp4"

    def fake_upload(path, key=None):
        calls["r2"].append(path)
        return "https://r2/" + cm.r2_object_key_for(path)

    monkeypatch.setattr(ic, "ensure_snapshot", lambda path: json.loads(open(path, encoding="utf-8").read()))
    monkeypatch.setattr(ic, "fetch_stock", lambda oids: {o: 5 for o in oids})
    monkeypatch.setattr(ic, "_load_translation", lambda a: {"name": "Платье"})
    monkeypatch.setattr(ic, "_suggest_attributes",
                        lambda a, c, rec, ids, api: {4495: [{"dictionary_value_id": 7, "value": "Лето"}]})
    monkeypatch.setattr(cm, "generate_crops", fake_crops)
    monkeypatch.setattr(cm, "generate_video", fake_video)
    monkeypatch.setattr(cm, "upload_to_r2", fake_upload)
    monkeypatch.setattr(cm, "build_rich_content", lambda a, t, u: '{"content": []}')
    monkeypatch.setattr(cm, "size_table_for", lambda name, url=None: '{"table": 1}')
    monkeypatch.setattr(cm, "cleanup_group_media", lambda a, c, d, p: calls["cleanup"].append((a, c, d, p)))
    monkeypatch.setattr(ic, "media_host_usable", lambda: True)  # tests don't depend on the .env host
    import content_text
    monkeypatch.setattr(content_text, "build_annotation",
                        lambda *a, **k: ("Платье из вискозы, свободный крой. " * 10, None))  # no model calls
    monkeypatch.setattr(ic, "r2_object_missing", lambda url: False)

    def no_delete(keys):
        calls["delete_r2"] += 1
    monkeypatch.setattr(cm, "delete_r2", no_delete)

    def args(*extra):
        return ic.parse_args(["--snapshot", str(snap_path), "--log", str(log_path), *extra])

    return {"args": args, "calls": calls, "log": log_path, "snap": snap}


def _push_ok(calls, fail_offer=None):
    def push(item, checks, api_call=None):
        calls["push"].append(item)
        return {"verified": item["offer_id"] != fail_offer, "status": "imported",
                "errors": [] if item["offer_id"] != fail_offer else [{"code": "BR_x"}]}
    return push


def _log(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def test_run_pushes_merged_item_per_offer_and_cleans_up(env, monkeypatch, capsys):
    api = FakeOzon()
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    stats = ic.run(env["args"](), api_call=api, today=TODAY, products_rows=ROWS)

    pushes = env["calls"]["push"]
    assert [p["offer_id"] for p in pushes] == ["MS-T1-BLACK-40", "MS-T1-BLACK-42", "MS-T2-RED-40"]
    item = pushes[0]
    by_id = {a["id"]: a["values"] for a in item["attributes"]}
    assert by_id[cm.ATTR_VIDEO_LINK] == [{"value": "https://r2/videos/T1_BLACK/video.mp4"}]
    assert by_id[cm.ATTR_VIDEO_TITLE] == [{"value": "Платье"}]
    assert cm.ATTR_RICH_CONTENT in by_id and cm.ATTR_SIZE_TABLE in by_id
    assert by_id[4495] == [{"dictionary_value_id": 7, "value": "Лето"}]
    assert len(item["images"]) == 10 and item["images"][:3] == api.records["MS-T1-BLACK-40"]["images"]
    # one crop/video build per group, reused for both sizes
    assert env["calls"]["crops"] == 2 and env["calls"]["video"] == 2
    assert stats["groups"] == 2 and stats["offers"] == 3 and stats["failed"] == 0
    assert stats["photos"] == 3 and stats["attrs"] == 2
    # verified groups keep their media (Ozon fetches later); deleted MEDIA_KEEP_DAYS later
    assert env["calls"]["cleanup"] == []
    later = TODAY + __import__("datetime").timedelta(days=ic.MEDIA_KEEP_DAYS)
    ic.cleanup_old_media(_log(env["log"]), later, env["log"])
    dirs = sorted((a, d) for a, c, d, p in env["calls"]["cleanup"])
    assert dirs == [("T1", "generated_photos"), ("T1", "generated_videos"),
                    ("T2", "generated_photos"), ("T2", "generated_videos")]
    env["calls"]["cleanup"].clear()
    ic.cleanup_old_media(_log(env["log"]), later, env["log"])  # cleaned once only
    assert env["calls"]["cleanup"] == []
    log = _log(env["log"])
    offers = [e for e in log if e["type"] == "offer"]
    assert {e["offer_id"] for e in offers} == set(api.records)
    first = next(e for e in offers if e["offer_id"] == "MS-T1-BLACK-40")
    assert first["verified"] is True and first["before_rating"] == 30
    assert first["actions"] == ["photos", "video", "rich", "size_table", "attrs"]
    assert [e["status"] for e in log if e["type"] == "group"] == ["verified", "verified"]
    out = capsys.readouterr().out.strip().splitlines()
    done = [ln for ln in out if ln.startswith("Done.")]
    assert done[-1].startswith("Done. 2 groups / 3 offers improved (photos 3, videos 3, rich 3, "
                               "size-table 3, attrs 2), 0 failed")

    # re-run the same day: both groups are in cooldown -> no pushes
    env["calls"]["push"].clear()
    ic.run(env["args"](), api_call=api, today=TODAY, products_rows=ROWS)
    assert env["calls"]["push"] == []


def test_failed_verify_keeps_files_and_marks_retry(env, monkeypatch):
    api = FakeOzon()
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"], fail_offer="MS-T1-BLACK-40"))
    stats = ic.run(env["args"](), api_call=api, today=TODAY, products_rows=ROWS)

    # T1 stopped at its first failure; T2 still went through
    assert [p["offer_id"] for p in env["calls"]["push"]] == ["MS-T1-BLACK-40", "MS-T2-RED-40"]
    assert stats["failed"] == 1 and stats["groups"] == 1
    assert env["calls"]["cleanup"] == []   # nothing deleted on the push day
    later = TODAY + __import__("datetime").timedelta(days=ic.MEDIA_KEEP_DAYS)
    ic.cleanup_old_media(_log(env["log"]), later, env["log"])
    assert {a for a, *_ in env["calls"]["cleanup"]} == {"T2"}   # T1 (retry) files kept
    assert env["calls"]["delete_r2"] == 0
    groups = {e["group"]: e["status"] for e in _log(env["log"]) if e["type"] == "group"}
    assert groups == {"T1_BLACK": "retry", "T2_RED": "verified"}
    failed = next(e for e in _log(env["log"]) if e.get("offer_id") == "MS-T1-BLACK-40")
    assert failed["verified"] is False and failed["errors"] == [{"code": "BR_x"}]

    # next run: T1 is retried (not in cooldown), T2 is
    env["calls"]["push"].clear()
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"](), api_call=api, today=TODAY, products_rows=ROWS)
    assert [p["offer_id"] for p in env["calls"]["push"]] == ["MS-T1-BLACK-40", "MS-T1-BLACK-42"]


def test_quota_exhausted_means_zero_pushes(env, monkeypatch):
    api = FakeOzon(limit=1000, usage=1000)
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    stats = ic.run(env["args"](), api_call=api, today=TODAY, products_rows=ROWS)
    assert env["calls"]["push"] == []
    assert "/v3/product/import" not in api.calls
    assert stats["offers"] == 0


def test_quota_share_never_exceeded(env, monkeypatch):
    # remaining 4 -> share 2: T1 needs 2 (fits), T2 needs 1 (no room left)
    api = FakeOzon(limit=1000, usage=996)
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"](), api_call=api, today=TODAY, products_rows=ROWS)
    assert len(env["calls"]["push"]) == 2

    # remaining 2 -> share 1: T1 (2 offers) doesn't fit, T2 (1 offer) does
    env["log"].unlink()
    env["calls"]["push"].clear()
    api = FakeOzon(limit=1000, usage=998)
    ic.run(env["args"](), api_call=api, today=TODAY, products_rows=ROWS)
    assert [p["offer_id"] for p in env["calls"]["push"]] == ["MS-T2-RED-40"]


def test_limit_groups(env, monkeypatch):
    api = FakeOzon()
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"]("--limit-groups", "1"), api_call=api, today=TODAY, products_rows=ROWS)
    assert {p["offer_id"] for p in env["calls"]["push"]} == {"MS-T1-BLACK-40", "MS-T1-BLACK-42"}


def test_max_minutes_zero_stops_before_any_group(env, monkeypatch):
    api = FakeOzon()
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"]("--max-minutes", "0"), api_call=api, today=TODAY, products_rows=ROWS)
    assert env["calls"]["push"] == []


def test_dry_run_makes_no_write_calls(env, monkeypatch, capsys):
    api = FakeOzon()

    def boom(*a, **k):
        raise AssertionError("write call in dry run")
    for name in ("push_one_and_verify", "upload_to_r2", "delete_r2", "cleanup_group_media",
                 "generate_crops", "generate_video"):
        monkeypatch.setattr(cm, name, boom)

    stats = ic.run(env["args"]("--dry-run"), api_call=api, today=TODAY, products_rows=ROWS)

    assert "/v3/product/import" not in api.calls
    assert set(api.calls) <= {"/v4/product/info/limit", "/v3/product/list", "/v3/product/info/list",
                              "/v4/product/info/attributes", "/v5/product/info/prices"}
    assert not env["log"].exists()
    out = capsys.readouterr().out
    assert "MS-T1-BLACK-40: photos 3->10, video, rich, size-table, attrs [4495]" in out
    assert "DRY RUN" in out
    assert stats["offers"] == 3
    assert out.strip().splitlines()[-1].startswith("Done. 2 groups / 3 offers improved")


def test_snapshot_is_fresh(tmp_path):
    p = tmp_path / "s.json"
    assert not ic.snapshot_is_fresh(str(p))
    p.write_text("{}", encoding="utf-8")
    assert ic.snapshot_is_fresh(str(p))
    assert not ic.snapshot_is_fresh(str(p), today=date(2000, 1, 1))


def test_help_lists_required_flags(capsys):
    with pytest.raises(SystemExit):
        ic.parse_args(["--help"])
    out = capsys.readouterr().out
    for flag in ("--dry-run", "--limit-groups", "--max-minutes"):
        assert flag in out


def test_photo_target_takes_highest_unmet_tier():
    rec = {"groups": [{"key": "media", "unmet_conditions": [
        {"key": "media_images_1_2", "description": "Добавлено от 1 до 2 изображений"},
        {"key": "media_images_5_7", "description": "Добавлено от 5 до 7 изображений"},
        {"key": "media_images_8+", "description": "Добавлено от 8 изображений"},
        {"key": "media_video_or_video_cover", "description": "Добавлена видео или видеообложка"}]}]}
    assert ic.photo_target_from_conditions(rec) == 8
    assert ic.photo_target_from_conditions({"groups": []}) is None


def test_no_media_actions_without_usable_host_and_r2dev_links_count_as_missing():
    rating = {"groups": [{"key": "media", "unmet_conditions": [{"key": "media_images_8+", "description": "8"}]}]}
    record = {"images": ["a", "b"], "attributes": []}
    off = ic.select_actions(rating, record, False, media_ok=False)
    assert "photos" not in off and "video" not in off
    on = ic.select_actions(rating, record, False, media_ok=True)
    assert on["photos"] == 8 and on["video"] is True
    assert ic.r2_object_missing("https://pub-x.r2.dev/videos/a/video.mp4") is True
    assert ic.r2_object_missing("https://example.com/video.mp4") is False
    assert ic.r2_object_missing(None) is False


def test_only_keeps_just_the_named_actions(env, monkeypatch):
    api = FakeOzon()
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    stats = ic.run(env["args"]("--only", "rich"), api_call=api, today=TODAY, products_rows=ROWS)
    assert len(env["calls"]["push"]) == 3
    for item in env["calls"]["push"]:
        ids = {a["id"] for a in item["attributes"]}
        assert cm.ATTR_RICH_CONTENT in ids and cm.ATTR_VIDEO_LINK not in ids and cm.ATTR_SIZE_TABLE not in ids
    assert env["calls"]["crops"] == 0 and env["calls"]["video"] == 0
    assert stats["rich"] == 3 and stats["photos"] == 0 and stats["video"] == 0


def test_only_rejects_unknown_action():
    with pytest.raises(SystemExit):
        ic.parse_args(["--only", "descriptions"])


def test_limit_offers_never_passes_the_cap(env, monkeypatch):
    api = FakeOzon()
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"]("--limit-offers", "2"), api_call=api, today=TODAY, products_rows=ROWS)
    assert [p["offer_id"] for p in env["calls"]["push"]] == ["MS-T1-BLACK-40", "MS-T1-BLACK-42"]


def test_limit_offers_skips_a_group_that_would_pass_it(env, monkeypatch):
    api = FakeOzon()
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"]("--limit-offers", "1"), api_call=api, today=TODAY, products_rows=ROWS)
    assert [p["offer_id"] for p in env["calls"]["push"]] == ["MS-T2-RED-40"]



def _text_rating(unmet_keys):
    return {"rating": 50, "groups": [{"key": "text", "rating": 50,
                                      "unmet_conditions": [{"key": k, "cost": 50} for k in unmet_keys]}]}


def test_annotation_only_when_the_100_to_500_condition_is_unmet():
    ok = _record("MS-1", annotation="Я" * 150)
    # 100-500 chars already scores the full 100 even though '500+' and rich are unmet: leave it alone
    assert "annotation" not in ic.select_actions(_text_rating(["text_annotation_500_chars", "text_rich"]), ok,
                                                  False, media_ok=False)
    # the 100-500 condition unmet (too long / too short) -> rewrite to 300-480
    assert ic.select_actions(_text_rating(["text_annotation_100_chars", "text_rich"]), ok, False,
                             media_ok=False).get("annotation")


def test_annotation_from_live_length_even_before_ozon_recalculates():
    too_long = _record("MS-1", annotation="Я" * 1161)
    missing = _record("MS-2", annotation=None)
    assert ic.select_actions(_text_rating([]), too_long, False, media_ok=False).get("annotation")
    assert ic.select_actions(_text_rating([]), missing, False, media_ok=False).get("annotation")


def test_batch_that_got_worse_stops_the_run(env, monkeypatch, capsys):
    api = FakeOzon()
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    yday = (TODAY - __import__("datetime").timedelta(days=1)).isoformat()
    env["log"].write_text(json.dumps({"type": "offer", "date": yday, "offer_id": "MS-T1-BLACK-40",
                                      "verified": True, "before_rating": 44.5}) + "\n", encoding="utf-8")
    stats = ic.run(env["args"](), api_call=api, today=TODAY, products_rows=ROWS)   # snapshot says 30 now
    assert stats.get("stopped") is True and env["calls"]["push"] == []
    assert "STOP: yesterday's batch got WORSE" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        monkeypatch.setattr(ic, "run", lambda args: {"stopped": True})
        ic.main([])
    assert e.value.code == 2


def test_only_offers_limits_to_the_list_and_ignores_cooldown(env, monkeypatch, tmp_path):
    api = FakeOzon()
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"](), api_call=api, today=TODAY, products_rows=ROWS)      # everything now in cooldown
    env["calls"]["push"].clear()
    lst = tmp_path / "offers.json"
    lst.write_text(json.dumps(["MS-T1-BLACK-42"]), encoding="utf-8")
    ic.run(env["args"]("--only-offers", str(lst)), api_call=api, today=TODAY, products_rows=ROWS)
    assert [p["offer_id"] for p in env["calls"]["push"]] == ["MS-T1-BLACK-42"]
    assert ic.load_offer_list(str(lst)) == {"MS-T1-BLACK-42"}


# --- task #396: M&S descriptions from the full page, Состав / Уход from the label -------------------------

import content_facts as cf  # noqa: E402
import content_text as ct  # noqa: E402


@pytest.fixture(autouse=True)
def _no_label_model_calls(monkeypatch):
    """No Anthropic client in these tests (the live folder has a real API key): the label builder answers
    "no label" unless a test sets one (_label)."""
    monkeypatch.setattr(ct, "build_label", lambda *a, **k: ({"composition": None, "care": None}, []))

PAGE_FACTS = {
    "colour": "BLACK", "description": "Bu elbise viskondan yapılmıştır, rahat bir kesime sahiptir.",
    "details": ["Normal kesim", "Midi boy", "Kısa kollu"], "composition": "%64 polyester, %30 viskon ve %6 elastan",
    "care": ["30°C'de yıkayınız", "Düşük sıcaklıkta ütüleyiniz"], "other": {"Desen": "Solid"},
}
NEW_COMP = "Состав: полиэстер 64%, вискоза 30%, эластан 6%"
NEW_CARE = "Стирка при 30°C. Гладить при низкой температуре."
NEW_TEXT = ("Платье из вискозы свободного кроя, длина миди, короткий рукав. Состав: полиэстер 64%, вискоза 30%, "
            "эластан 6%. Мягкая ткань приятно ощущается на коже и сохраняет форму в течение дня. Черный цвет "
            "легко сочетается с жакетом, кардиганом или кроссовками. Стирка при 30 градусах, глажка при низкой "
            "температуре.")


def _facts_page(monkeypatch, facts=PAGE_FACTS, state="ok", calls=None):
    def fake(url, article, **k):
        if calls is not None:
            calls.append((url, article))
        return (dict(facts) if facts is not None else None), state
    monkeypatch.setattr(ic, "fetch_page_facts", fake)


def _label(monkeypatch, comp=NEW_COMP, care=NEW_CARE, calls=None):
    def fake(source_composition, source_care, client=None):
        if calls is not None:
            calls.append((source_composition, source_care))
        return {"composition": comp, "care": care}, []
    monkeypatch.setattr(ct, "build_label", fake)


def _with_attr(record, attr_id, value):
    record["attributes"] = [a for a in record["attributes"] if a["id"] != attr_id] + [
        {"id": attr_id, "values": [{"value": value}]}]
    return record


def _text_only_snapshot(env):
    """Ratings without the 100-500 condition unmet: only the task #396 rule can pick a description."""
    snap = {o: _rating(55) for o in ("MS-T1-BLACK-40", "MS-T1-BLACK-42", "MS-T2-RED-40")}
    path = env["args"]().snapshot
    with open(path, "w", encoding="utf-8") as f:
        json.dump(snap, f)


def test_pick_rule_short_description_only_with_page_facts():
    rating = _text_rating([])
    short = _record("MS-1", annotation="Я" * 190)
    assert "annotation" not in ic.select_actions(rating, short, False, media_ok=False)
    assert ic.select_actions(rating, short, False, media_ok=False, facts_ok=True)["annotation"] is True
    assert ic.select_actions(rating, _record("MS-1", annotation="Я" * 299), False, media_ok=False,
                             facts_ok=True).get("annotation")
    for n in (300, 464, 480, 500):     # 300-500 is never picked by the new rule
        assert "annotation" not in ic.select_actions(rating, _record("MS-1", annotation="Я" * n), False,
                                                     media_ok=False, facts_ok=True), n
    # the old rule is unchanged: outside 100-500 or the 100-500 condition unmet
    assert ic.select_actions(rating, _record("MS-1", annotation="Я" * 90), False, media_ok=False).get("annotation")
    assert ic.select_actions(rating, _record("MS-1", annotation="Я" * 501), False, media_ok=False).get("annotation")
    assert ic.ANNOTATION_REWRITE_BELOW == 300 and ic.CONTENT_RULE == 2
    assert ic.MAX_PAGE_FETCHES == 300 and ic.MAX_TEXT_FAILURES == 10
    assert ic.TEST_PUSH_LOG == "description_test_push_log.jsonl"


def test_cooldown_min_rule_only_counts_tagged_nothing_to_do():
    log = [
        {"type": "group", "group": "OLD", "date": "2026-11-23", "status": "nothing_to_do"},          # untagged
        {"type": "group", "group": "R2", "date": "2026-11-23", "status": "nothing_to_do", "rule": 2,
         "source_facts": "missing"},
        {"type": "group", "group": "R2NONE", "date": "2026-11-23", "status": "nothing_to_do", "rule": 2,
         "source_facts": None},
        {"type": "group", "group": "UNREAD", "date": "2026-11-23", "status": "nothing_to_do", "rule": 2,
         "source_facts": "unreadable"},
        {"type": "group", "group": "R1", "date": "2026-11-23", "status": "nothing_to_do", "rule": 1},
        {"type": "group", "group": "VER", "date": "2026-11-20", "status": "verified"},                # untagged
        {"type": "group", "group": "TF", "date": "2026-11-23", "status": "text_failed", "rule": 2},
    ]
    assert ic.cooldown_groups(log, TODAY, 7) == {"OLD", "R2", "R2NONE", "UNREAD", "R1", "VER"}
    assert ic.cooldown_groups(log, TODAY, 7, min_rule=2) == {"R2", "R2NONE", "VER"}


def test_test_push_groups_are_skipped(env, monkeypatch, tmp_path, capsys):
    tlog = tmp_path / "description_test_push_log.jsonl"
    tlog.write_text(json.dumps({"offer_id": "MS-T1-BLACK-42", "verified": True}) + "\nnot json\n\n",
                    encoding="utf-8")
    assert ic.load_test_push_offer_ids(str(tlog)) == {"MS-T1-BLACK-42"}
    assert ic.load_test_push_offer_ids(str(tmp_path / "missing.jsonl")) == set()
    api = FakeOzon()
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    _facts_page(monkeypatch)
    ic.run(env["args"]("--test-push-log", str(tlog)), api_call=api, today=TODAY, products_rows=ROWS)
    # the whole T1/BLACK group (both sizes) is left alone
    assert [p["offer_id"] for p in env["calls"]["push"]] == ["MS-T2-RED-40"]
    assert "1 group(s) with offers from description_test_push_log.jsonl" in capsys.readouterr().out
    assert {e["group"] for e in _log(env["log"]) if e["type"] == "group"} == {"T2_RED"}


def test_short_description_rewritten_with_page_facts_and_label(env, monkeypatch, capsys):
    api = FakeOzon()
    _with_attr(api.records["MS-T1-BLACK-40"], ic.ATTR_COMPOSITION, "Состав: синтетика")
    _with_attr(api.records["MS-T1-BLACK-40"], ic.ATTR_CARE, "стирка при 30°с. гладить при низкой температуре")
    _with_attr(api.records["MS-T1-BLACK-42"], ic.ATTR_COMPOSITION, NEW_COMP + ".")     # already right
    _with_attr(api.records["MS-T1-BLACK-42"], ic.ATTR_CARE, "Машинная стирка при 30°C.")
    _with_attr(api.records["MS-T1-BLACK-42"], ic.ATTR_COLOUR, "черный")
    _text_only_snapshot(env)
    fetches, labels, texts, checks_seen = [], [], [], []
    _facts_page(monkeypatch, calls=fetches)
    _label(monkeypatch, calls=labels)
    monkeypatch.setattr(ct, "build_annotation",
                        lambda name, tr, facts, client=None, colour=None: texts.append((facts, colour)) or (NEW_TEXT, None))

    def push(item, checks, api_call=None):
        env["calls"]["push"].append(item)
        rec = {"attributes": item["attributes"], "images": item["images"]}
        checks_seen.append(all(c(rec) for c in checks))
        return {"verified": True, "status": "imported", "errors": []}
    monkeypatch.setattr(cm, "push_one_and_verify", push)
    stats = ic.run(env["args"]("--only", "annotation"), api_call=api, today=TODAY, products_rows=ROWS)

    pushes = {p["offer_id"]: {a["id"]: a["values"] for a in p["attributes"]} for p in env["calls"]["push"]}
    assert set(pushes) == {"MS-T1-BLACK-40", "MS-T1-BLACK-42", "MS-T2-RED-40"}
    for attrs in pushes.values():
        assert attrs[ic.ATTR_ANNOTATION] == [{"value": NEW_TEXT}]
        assert ct.validate(attrs[ic.ATTR_ANNOTATION][0]["value"]) and len(NEW_TEXT) <= 480
    # 40: composition and care differ -> both from the label; 42: composition same, care differs
    assert pushes["MS-T1-BLACK-40"][ic.ATTR_COMPOSITION] == [{"value": NEW_COMP}]
    assert pushes["MS-T1-BLACK-40"][ic.ATTR_CARE] == [{"value": "стирка при 30°с. гладить при низкой температуре"}]
    assert pushes["MS-T1-BLACK-42"][ic.ATTR_COMPOSITION] == [{"value": NEW_COMP + "."}]      # live value kept
    assert pushes["MS-T1-BLACK-42"][ic.ATTR_CARE] == [{"value": NEW_CARE}]
    assert checks_seen == [True, True, True]          # the 4604/4655 equality checks pass on what was sent
    # one page read and one label per group; the colour is the group colour plus the Ozon colour values
    assert fetches == [("https://ms/elbise", "T1"), ("https://ms/elbise2", "T2")]
    assert len(labels) == 2 and labels[0] == (PAGE_FACTS["composition"], PAGE_FACTS["care"])
    assert len(texts) == 2 and texts[0][0]["details"] == PAGE_FACTS["details"]
    assert texts[0][1] == "Black" and texts[1][1] == "Red"
    offers = {e["offer_id"]: e for e in _log(env["log"]) if e["type"] == "offer"}
    e40, e42 = offers["MS-T1-BLACK-40"], offers["MS-T1-BLACK-42"]
    assert e40["annotation_chars"] == len(NEW_TEXT) and e40["actions"] == ["annotation"]
    assert e40["composition_changed"] is True and e40["care_changed"] is False
    assert e40["before"] == {"4191": "Платье из вискозы. " * 10, "4604": "Состав: синтетика"}
    assert e40["after"] == {"4191": NEW_TEXT, "4604": NEW_COMP}
    assert e42["composition_changed"] is False and e42["care_changed"] is True
    assert e42["after"] == {"4191": NEW_TEXT, "4655": NEW_CARE}
    groups = [e for e in _log(env["log"]) if e["type"] == "group"]
    assert [(g["status"], g["rule"], g["source_facts"]) for g in groups] == [("verified", 2, "ok")] * 2
    assert stats["annotation"] == 3 and stats["composition"] == 2 and stats["care"] == 2
    out = capsys.readouterr().out.splitlines()
    assert "  source facts: description, 3 detail line(s), composition, 2 care line(s) (page ok)" in out
    assert any(f"MS-T1-BLACK-40: description 189->{len(NEW_TEXT)} chars, composition" in ln for ln in out)
    assert out[-2] == ("Descriptions (M&S): candidates 3 offer(s), rewritten 3 offer(s), composition corrected 2, "
                       "care corrected 2, groups without page facts 0.")
    assert out[-1].startswith("Done. 2 groups / 3 offers improved") and "descriptions 3" in out[-1]


def test_no_label_keeps_the_live_composition_and_care(env, monkeypatch):
    api = FakeOzon()
    _with_attr(api.records["MS-T2-RED-40"], ic.ATTR_COMPOSITION, "Состав: синтетика")
    _text_only_snapshot(env)
    _facts_page(monkeypatch)
    _label(monkeypatch, comp=None, care=None)
    monkeypatch.setattr(ct, "build_annotation", lambda *a, **k: (NEW_TEXT, None))
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"]("--only", "annotation"), api_call=api, today=TODAY, products_rows=ROWS)
    item = next(p for p in env["calls"]["push"] if p["offer_id"] == "MS-T2-RED-40")
    attrs = {a["id"]: a["values"] for a in item["attributes"]}
    assert attrs[ic.ATTR_COMPOSITION] == [{"value": "Состав: синтетика"}] and ic.ATTR_CARE not in attrs
    entry = next(e for e in _log(env["log"]) if e.get("offer_id") == "MS-T2-RED-40")
    assert entry["composition_changed"] is False and entry["care_changed"] is False
    assert entry["after"] == {"4191": NEW_TEXT}


def test_without_page_facts_a_short_description_is_left_and_not_in_cooldown(env, monkeypatch, capsys):
    api = FakeOzon()
    _text_only_snapshot(env)
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    for facts, state in ((None, "unreadable"), (cf.ms_facts_from_specs({"Renk": "BLACK"}), "missing"),
                         (None, "other_product")):
        env["log"].unlink(missing_ok=True)
        _facts_page(monkeypatch, facts=facts, state=state)
        stats = ic.run(env["args"]("--only", "annotation"), api_call=api, today=TODAY, products_rows=ROWS)
        assert env["calls"]["push"] == [] and stats["groups_no_facts"] == 2
        groups = [e for e in _log(env["log"]) if e["type"] == "group"]
        assert {(g["status"], g["source_facts"], g["rule"]) for g in groups} == {("nothing_to_do", state, 2)}
        # an unreadable page is looked at again on the next run; missing / other_product start the cooldown
        expect = set() if state == "unreadable" else {"T1_BLACK", "T2_RED"}
        assert ic.cooldown_groups(_log(env["log"]), TODAY, 7, min_rule=ic.CONTENT_RULE) == expect
    assert "groups without page facts 2." in capsys.readouterr().out


def test_page_facts_only_read_when_a_description_may_be_rewritten(env, monkeypatch):
    api = FakeOzon()
    calls = []
    _facts_page(monkeypatch, calls=calls)
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"]("--only", "rich"), api_call=api, today=TODAY, products_rows=ROWS)     # annotation not allowed
    assert calls == []
    env["log"].unlink()
    for r in api.records.values():
        _with_attr(r, ic.ATTR_ANNOTATION, "Я" * 350)      # nothing under 300
    ic.run(env["args"]("--only", "annotation"), api_call=api, today=TODAY, products_rows=ROWS)
    assert calls == []


def test_products_csv_facts_skip_the_page_read(env, monkeypatch):
    rows = [dict(r, specs_json=json.dumps({"Renk": "BLACK", cf.MS_DESC_KEY: "Bir elbise.",
                                           cf.MS_COMPOSITION_KEY: "%100 pamuk"}, ensure_ascii=False))
            for r in ROWS]
    api = FakeOzon()
    _text_only_snapshot(env)
    calls, texts = [], []
    _facts_page(monkeypatch, calls=calls)
    _label(monkeypatch, comp="Состав: хлопок 100%", care=None)
    monkeypatch.setattr(ct, "build_annotation", lambda name, tr, facts, **k: texts.append(facts) or (NEW_TEXT, None))
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"]("--only", "annotation"), api_call=api, today=TODAY, products_rows=rows)
    assert calls == [] and len(env["calls"]["push"]) == 3
    assert texts[0]["description"] == "Bir elbise." and texts[0]["composition"] == "%100 pamuk"


def test_text_failed_is_not_a_cooldown_and_stops_after_the_limit(env, monkeypatch, capsys):
    api = FakeOzon()
    _text_only_snapshot(env)
    _facts_page(monkeypatch)
    _label(monkeypatch)
    asked = []
    monkeypatch.setattr(ct, "build_annotation",
                        lambda *a, **k: asked.append(1) or (None, "failed validation: length 520 characters"))
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    stats = ic.run(env["args"]("--only", "annotation"), api_call=api, today=TODAY, products_rows=ROWS)
    assert env["calls"]["push"] == [] and len(asked) == 2
    groups = [e for e in _log(env["log"]) if e["type"] == "group"]
    assert [g["status"] for g in groups] == ["text_failed", "text_failed"]
    assert all(g["rule"] == 2 and "failed validation" in " ".join(g["notes"]) for g in groups)
    assert ic.cooldown_groups(_log(env["log"]), TODAY, 7, min_rule=ic.CONTENT_RULE) == set()
    out = capsys.readouterr().out
    assert "candidates 3 offer(s), rewritten 0 offer(s)" in out and stats["annotation"] == 0
    # MAX_TEXT_FAILURES reached: one line, no more description attempts this run
    env["log"].unlink()
    asked.clear()
    monkeypatch.setattr(ic, "MAX_TEXT_FAILURES", 1)
    ic.run(env["args"]("--only", "annotation"), api_call=api, today=TODAY, products_rows=ROWS)
    out = capsys.readouterr().out
    assert len(asked) == 1 and out.count("no more description attempts this run") == 1
    assert [e["status"] for e in _log(env["log"]) if e["type"] == "group"] == ["text_failed"]
    # a group whose other action was pushed is "verified" (the failed description is only a note)
    env["log"].unlink()
    ic.run(env["args"]("--only", "annotation,rich"), api_call=api, today=TODAY, products_rows=ROWS)
    assert {e["status"] for e in _log(env["log"]) if e["type"] == "group"} == {"verified"}
    assert all(dict((a["id"], a["values"]) for a in p["attributes"])[ic.ATTR_ANNOTATION]
               == [{"value": "Платье из вискозы. " * 10}] for p in env["calls"]["push"])   # live text kept


def test_no_more_text_attempts_after_the_limit(env, monkeypatch):
    """ctx["no_text"] (MAX_TEXT_FAILURES reached): no page read, no description; a descriptions-only group is
    'text_stopped' and NOT logged (no nothing_to_do cooldown); other actions still go through."""
    api = FakeOzon()
    _text_only_snapshot(env)
    calls = []
    _facts_page(monkeypatch, calls=calls)
    monkeypatch.setattr(ct, "build_annotation", lambda *a, **k: pytest.fail("no description attempts"))
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    snap = json.loads(open(env["args"]().snapshot, encoding="utf-8").read())
    offer_to_group, info = ic.build_offer_index(ROWS)
    group = ic.build_groups(snap, offer_to_group, info)[0]
    ctx = {"api_call": api, "dry_run": False, "snapshot": snap, "stats": ic.new_stats(), "today": TODAY,
           "budget": ic.UpdateBudget(api), "log_path": str(env["log"]), "photo_default": 8, "photo_cap": 15,
           "only": {"annotation"}, "offer_cap": None, "no_text": True, "media_ok": False}
    group["offer_ids"] = ["MS-T1-BLACK-40"]
    _with_attr(api.records["MS-T1-BLACK-40"], ic.ATTR_ANNOTATION, "Я" * 90)    # the old rule would pick it
    assert ic.process_group(dict(group), ctx) == "text_stopped"
    assert not env["log"].exists() and calls == []
    ctx["only"] = {"annotation", "rich"}
    assert ic.process_group(dict(group), ctx) == "verified"
    item = env["calls"]["push"][0]
    assert dict((a["id"], a["values"]) for a in item["attributes"])[ic.ATTR_ANNOTATION] == [{"value": "Я" * 90}]
    assert calls == []


@pytest.mark.parametrize("text", ["Я" * 501, "Я" * 1200, "Я" * 481, "Длина 65 см. " + "Я" * 350])
def test_nothing_over_480_or_invalid_is_ever_sent_as_4191(env, monkeypatch, text):
    api = FakeOzon()
    _text_only_snapshot(env)
    _facts_page(monkeypatch)
    _label(monkeypatch)
    monkeypatch.setattr(ct, "build_annotation", lambda *a, **k: (text, None))   # a builder gone wrong
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"]("--only", "annotation"), api_call=api, today=TODAY, products_rows=ROWS)
    assert env["calls"]["push"] == []
    assert ic.checked_annotation(text) is None
    groups = [e for e in _log(env["log"]) if e["type"] == "group"]
    assert {g["status"] for g in groups} == {"text_failed"}
    assert all("rejected before the push" in " ".join(g["notes"]) for g in groups)


def test_every_4191_sent_passes_validate(env, monkeypatch):
    api = FakeOzon()
    _text_only_snapshot(env)
    _facts_page(monkeypatch)
    _label(monkeypatch)
    monkeypatch.setattr(ct, "build_annotation", lambda *a, **k: (NEW_TEXT, None))
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"](), api_call=api, today=TODAY, products_rows=ROWS)
    sent = [a["values"][0]["value"] for p in env["calls"]["push"] for a in p["attributes"]
            if a["id"] == ic.ATTR_ANNOTATION and a["values"][0]["value"] != "Платье из вискозы. " * 10]
    assert sent and all(300 <= len(ct.validate(t)) <= 480 for t in sent)


def test_dry_run_no_model_calls_prints_facts_and_descriptions_line(env, monkeypatch, capsys):
    api = FakeOzon()
    _text_only_snapshot(env)
    _facts_page(monkeypatch)

    def boom(*a, **k):
        raise AssertionError("model call in a dry run")
    monkeypatch.setattr(ct, "build_annotation", boom)
    monkeypatch.setattr(ct, "build_label", boom)
    monkeypatch.setattr(cm, "push_one_and_verify", boom)
    stats = ic.run(env["args"]("--dry-run", "--only", "annotation"), api_call=api, today=TODAY, products_rows=ROWS)
    out = capsys.readouterr().out.splitlines()
    assert not env["log"].exists() and stats["annotation"] == 3
    assert "  source facts: description, 3 detail line(s), composition, 2 care line(s) (page ok)" in out
    assert any("MS-T1-BLACK-40: description 189->300-480 chars" in ln for ln in out)
    assert out[-2] == ("Descriptions (M&S, dry run): candidates 3 offer(s), rewritten 3 offer(s), composition "
                       "corrected 0, care corrected 0, groups without page facts 0.")
    assert out[-1].startswith("Done. 2 groups / 3 offers improved")
    assert len("Проверка " * 40) == 360


def test_preview_texts_prints_real_texts_and_needs_dry_run(env, monkeypatch, capsys):
    with pytest.raises(SystemExit):
        ic.parse_args(["--preview-texts", "1"])
    api = FakeOzon()
    _text_only_snapshot(env)
    _facts_page(monkeypatch)
    _label(monkeypatch)
    asked = []
    monkeypatch.setattr(ct, "build_annotation", lambda *a, **k: asked.append(1) or (NEW_TEXT, None))
    monkeypatch.setattr(cm, "push_one_and_verify", lambda *a, **k: pytest.fail("push in a dry run"))
    ic.run(env["args"]("--dry-run", "--only", "annotation", "--preview-texts", "1"), api_call=api, today=TODAY,
           products_rows=ROWS)
    out = capsys.readouterr().out
    assert len(asked) == 1                                   # the first group only
    assert f"preview description ({len(NEW_TEXT)} chars, valid): {NEW_TEXT}" in out
    assert f"preview composition (4604): {NEW_COMP}" in out and f"preview care (4655): {NEW_CARE}" in out
    assert not env["log"].exists()


def test_cap_reached_skips_the_page_read(env, monkeypatch):
    api = FakeOzon()
    _text_only_snapshot(env)
    calls = []
    _facts_page(monkeypatch, calls=calls)
    monkeypatch.setattr(ct, "build_annotation", lambda *a, **k: (NEW_TEXT, None))
    _label(monkeypatch)
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"]("--only", "annotation", "--limit-offers", "1"), api_call=api, today=TODAY, products_rows=ROWS)
    assert calls == [("https://ms/elbise2", "T2")]           # T1 (2 short offers) can't fit: page not read
    assert [p["offer_id"] for p in env["calls"]["push"]] == ["MS-T2-RED-40"]


# --- fetch_page_facts (the real function; the conftest stub replaces it everywhere else) --------------------

def _fixture_extract(monkeypatch, name="ms_page_T38007089.html"):
    import crawler
    from pathlib import Path
    html = (Path(__file__).resolve().parent / "fixtures" / name).read_text(encoding="utf-8")

    class _R:
        text = html

        def raise_for_status(self):
            pass
    monkeypatch.setattr(crawler, "scraper", type("S", (), {"get": lambda self, url, timeout=20: _R()})())
    urls = []

    def extract(url):
        urls.append(url)
        return crawler.extract_product(url)
    return extract, urls


def test_fetch_page_facts_states_cache_pause_and_cap(monkeypatch):
    real = ic._real_fetch_page_facts
    ic.reset_page_fetches()
    extract, urls = _fixture_extract(monkeypatch)
    sleeps = []
    facts, state = real("https://ms/kazak", "T38007089", sleep=sleeps.append, extract=extract)
    assert state == "ok" and facts["composition"] == "%100 merino kuzu yünü" and len(facts["care"]) == 4
    assert facts["colour"] == "DARK AUBERGINE" and facts["details"][0] == "Normal kesim"
    assert sleeps == []                                           # no pause before the first read
    assert real("https://ms/kazak", "T38007089", sleep=sleeps.append, extract=extract) == (facts, "ok")
    assert urls == ["https://ms/kazak"]                           # cached
    assert real("https://ms/other", "T59003241J", sleep=sleeps.append, extract=extract) == (None, "other_product")
    assert len(sleeps) == 1 and 1.0 <= sleeps[0] <= 2.0
    thin = [{"ms_article_code": "T1", "specs_json": json.dumps({"Renk": "BLACK"})}]
    f, s = real("https://ms/thin", "T1", sleep=sleeps.append, extract=lambda u: thin)
    assert s == "missing" and f["colour"] == "BLACK" and not cf.has_source_facts(f)
    for bad in (lambda u: None, lambda u: [], lambda u: [{"ms_article_code": None}],
                lambda u: (_ for _ in ()).throw(RuntimeError("403"))):
        ic.reset_page_fetches()
        assert real("https://ms/x", "T1", sleep=sleeps.append, extract=bad) == (None, "unreadable")
    assert real("", "T1", extract=extract) == (None, "unreadable")
    ic.reset_page_fetches()
    monkeypatch.setattr(ic, "MAX_PAGE_FETCHES", 1)
    assert real("https://ms/a", "T38007089", sleep=sleeps.append, extract=extract)[1] == "ok"
    assert real("https://ms/b", "T38007089", sleep=sleeps.append, extract=extract) == (None, "unreadable")
    assert urls[-1] == "https://ms/a"                             # the cap: no second read
    ic.reset_page_fetches()


def test_conftest_stub_means_no_network():
    assert ic.fetch_page_facts("https://www.marksandspencer.com.tr/x/", "T1") == (None, "unreadable")


# --- task #432: the crossed-out price is re-sent, and the price-push lock ---------------------------------

_REAL_HOLD = price_push_lock.hold_for_prices

class OldPriceOzon(FakeOzon):
    """FakeOzon whose /v5/product/info/prices also gives a crossed-out price."""

    def __call__(self, path, payload=None):
        if path == "/v5/product/info/prices":
            self.calls.append(path)
            return {"items": [{"offer_id": o, "price": {"price": "150.5", "old_price": "418.81",
                                                         "currency_code": "USD", "vat": "0"}}
                              for o in payload["filter"]["offer_id"]]}
        return super().__call__(path, payload)


def test_content_push_sends_the_live_old_price(env, monkeypatch):
    """2026-12-19: 45 M&S offers lost their crossed-out price because the content import left old_price out."""
    api = OldPriceOzon()
    _text_only_snapshot(env)
    _facts_page(monkeypatch)
    _label(monkeypatch)
    monkeypatch.setattr(ct, "build_annotation", lambda *a, **k: (NEW_TEXT, None))
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    ic.run(env["args"]("--only", "annotation"), api_call=api, today=TODAY, products_rows=ROWS)
    assert env["calls"]["push"]
    for item in env["calls"]["push"]:
        assert item["price"] == "150.5" and item["old_price"] == "418.81"


def test_content_waits_for_the_price_job_lock_then_pushes(env, monkeypatch, capsys):
    import price_push_lock as ppl
    api = FakeOzon()
    _text_only_snapshot(env)
    _facts_page(monkeypatch)
    _label(monkeypatch)
    monkeypatch.setattr(ct, "build_annotation", lambda *a, **k: (NEW_TEXT, None))
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    with open(ppl.LOCK_FILE, "w", encoding="utf-8") as f:     # the price job (another live pid) holds it
        json.dump({"pid": 999999, "name": "daily_price_update", "started": "2026-12-19T07:24:00",
                   "started_ts": __import__("time").time()}, f)
    t = {"now": 0.0}

    def sleep(s):
        t["now"] += s
        if t["now"] >= 120:           # the price job ends after 2 min
            os.remove(ppl.LOCK_FILE)
    monkeypatch.setattr(ic.price_push_lock, "hold_for_prices",
                        lambda name, wait_s, **k: _REAL_HOLD(name, wait_s, sleep=sleep, clock=lambda: t["now"],
                                                             alive=lambda pid: True, **k))
    ic.run(env["args"]("--only", "annotation"), api_call=api, today=TODAY, products_rows=ROWS)
    out = capsys.readouterr().out
    assert "waiting for the price job's push (lock since 07:24)" in out
    assert env["calls"]["push"] and not os.path.exists(ppl.LOCK_FILE)     # released after each group


def test_content_stops_pushing_when_the_price_job_keeps_the_lock(env, monkeypatch, capsys):
    import price_push_lock as ppl
    api = FakeOzon()
    _text_only_snapshot(env)
    _facts_page(monkeypatch)
    _label(monkeypatch)
    monkeypatch.setattr(ct, "build_annotation", lambda *a, **k: (NEW_TEXT, None))
    monkeypatch.setattr(cm, "push_one_and_verify", _push_ok(env["calls"]))
    with open(ppl.LOCK_FILE, "w", encoding="utf-8") as f:
        json.dump({"pid": 999999, "name": "daily_price_update", "started": "2026-12-19T07:24:00",
                   "started_ts": __import__("time").time()}, f)
    t = {"now": 0.0}

    def sleep(s):
        t["now"] += s
    monkeypatch.setattr(ic.price_push_lock, "hold_for_prices",
                        lambda name, wait_s, **k: _REAL_HOLD(name, wait_s, sleep=sleep, clock=lambda: t["now"],
                                                             alive=lambda pid: True, **k))
    stats = ic.run(env["args"]("--only", "annotation"), api_call=api, today=TODAY, products_rows=ROWS)
    out = capsys.readouterr().out
    assert env["calls"]["push"] == [] and stats["annotation"] == 0
    assert out.count("Price job still pushing after 45 min - no more content pushes this run") == 1
    assert "Descriptions (M&S): candidates" in out and out.rstrip().splitlines()[-1].startswith("Done.")
    assert os.path.exists(ppl.LOCK_FILE)                                  # the price job's lock left alone


def test_content_dry_run_never_touches_the_lock(env, monkeypatch):
    import price_push_lock as ppl
    api = FakeOzon()
    _text_only_snapshot(env)
    _facts_page(monkeypatch)
    monkeypatch.setattr(ic.price_push_lock, "hold_for_prices", lambda *a, **k: pytest.fail("lock in a dry run"))
    ic.run(env["args"]("--only", "annotation", "--dry-run"), api_call=api, today=TODAY, products_rows=ROWS)
    assert not os.path.exists(ppl.LOCK_FILE)

