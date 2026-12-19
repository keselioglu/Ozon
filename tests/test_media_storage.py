"""media_storage.py and size_chart_push.py: S3 and Ozon are faked; nothing reaches the network.
The optional live test (MEDIA_LIVE_TEST=1) uploads a tiny image to the real bucket, checks it, deletes it."""

import os
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError
from PIL import Image

import media_storage as ms
import size_chart_push as scp

BASE = "https://storage.yandexcloud.net/test-bucket"


class FakeS3:
    def __init__(self):
        self.objects, self.puts, self.heads = {}, [], []

    def head_object(self, Bucket, Key):
        self.heads.append(Key)
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {}

    def upload_file(self, path, Bucket, Key, ExtraArgs=None):
        assert "ACL" not in (ExtraArgs or {}), "no ACL: the bucket makes objects public itself"
        self.puts.append((Key, dict(ExtraArgs or {})))
        self.objects[Key] = ExtraArgs

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def list_objects_v2(self, **kw):  # listing is restricted on purpose
        raise AssertionError("the bucket must never be listed")


def fake_get(status=200, ctype="image/jpeg", calls=None):
    def get(method, url):
        if calls is not None:
            calls.append((method, url))
        return SimpleNamespace(status_code=status, headers={"Content-Type": ctype})
    return get


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3()
    store = SimpleNamespace(PROVIDER="s3", BUCKET="test-bucket", PUBLIC_BASE_URL=BASE, client=lambda: fake)
    monkeypatch.setattr(ms, "_store", lambda: store)
    return fake


def img(tmp_path, name="a.jpg", size=(900, 1200), fmt="JPEG", color="red"):
    p = tmp_path / name
    Image.new("RGB", size, color).save(p, fmt)
    return p


# --- image checks ---

def test_check_image_accepts_a_3x4_clothing_jpeg(tmp_path):
    assert ms.check_image(img(tmp_path)) == ([], [])


def test_check_image_rejects_small_wrong_format_and_mismatch(tmp_path):
    small, _ = ms.check_image(img(tmp_path, "s.jpg", (300, 400)))
    assert any("at least 900 x 1200" in p for p in small)
    gif = tmp_path / "x.gif"
    Image.new("RGB", (900, 1200)).save(gif, "GIF")
    assert "not accepted" in ms.check_image(gif)[0][0]
    fake = img(tmp_path, "png.jpg", fmt="PNG")
    assert any("content is PNG" in p for p in ms.check_image(fake)[0])
    assert ms.check_image(tmp_path / "missing.jpg")[0] == ["file not found"]


def test_check_image_size_limits_and_ratio_note(tmp_path):
    big, _ = ms.check_image(img(tmp_path, "b.jpg", (4400, 7700)))
    assert any("at most 4320 x 7680" in p for p in big)
    problems, notes = ms.check_image(img(tmp_path, "sq.jpg", (1200, 1200)))
    assert problems == [] and "not 3:4" in notes[0]
    assert ms.check_image(img(tmp_path, "tiny.png", (250, 250), "PNG"), clothing=False)[0] == []


def test_check_image_rejects_over_10_mb(tmp_path, monkeypatch):
    p = img(tmp_path)
    monkeypatch.setitem(ms.OZON_PHOTO_RULES, "max_bytes", 10)
    assert any("10 MB" in x for x in ms.check_image(p)[0])


# --- keys and URLs ---

def test_object_key_is_stable_per_content_and_lowercase_ext(tmp_path):
    a = img(tmp_path, "A.JPG")
    b = img(tmp_path, "copy.jpg")
    k = ms.object_key(a, "MS-T123-BLACK-46")
    assert k.startswith("products/MS-T123-BLACK-46/") and k.endswith(".jpg") and len(k.split("/")[2]) == 20
    assert ms.object_key(b, "MS-T123-BLACK-46") == k        # same bytes, same key
    assert ms.object_key(img(tmp_path, "c.jpg", color="blue"), "MS-T123-BLACK-46") != k
    assert ms.shared_key(a, "size-charts").startswith("shared/size-charts/")


def test_bad_offer_id_is_refused(tmp_path):
    with pytest.raises(ValueError):
        ms.object_key(img(tmp_path), "../etc")
    with pytest.raises(ValueError):
        ms.object_key(img(tmp_path), "")


def test_public_url_is_encoded():
    assert ms.public_url("products/A B/x.jpg", BASE) == f"{BASE}/products/A%20B/x.jpg"


# --- upload ---

def test_upload_photo_sets_types_skips_existing_and_verifies(tmp_path, s3):
    p = img(tmp_path)
    calls = []
    url = ms.upload_photo(p, "MS-T1-RED-44", get=fake_get(calls=calls))
    key = ms.object_key(p, "MS-T1-RED-44")
    assert url == f"{BASE}/{key}"
    assert s3.puts == [(key, {"ContentType": "image/jpeg", "CacheControl": "public, max-age=31536000"})]
    assert calls == [("HEAD", url)]
    assert ms.upload_photo(p, "MS-T1-RED-44", get=fake_get()) == url
    assert len(s3.puts) == 1          # HEAD found it: no second upload


def test_upload_fails_when_public_url_is_not_served(tmp_path, s3):
    with pytest.raises(RuntimeError, match="HTTP 403"):
        ms.upload_photo(img(tmp_path), "MS-T1-RED-44", get=fake_get(status=403))
    with pytest.raises(RuntimeError, match="Content-Type"):
        ms.upload_photo(img(tmp_path, "b.jpg", color="blue"), "MS-T1-RED-44",
                        get=fake_get(ctype="application/octet-stream"))


def test_upload_refuses_a_bad_image(tmp_path, s3):
    with pytest.raises(ValueError, match="at least 900"):
        ms.upload_photo(img(tmp_path, "s.jpg", (100, 100)), "MS-T1-RED-44", get=fake_get())
    assert s3.puts == []


def test_upload_refuses_r2(monkeypatch, tmp_path):
    monkeypatch.setattr(ms, "_store", lambda: SimpleNamespace(PROVIDER="r2"))
    with pytest.raises(ms.StorageNotReady):
        ms.upload_photo(img(tmp_path), "MS-T1-RED-44")


def test_verify_retries_network_errors_with_backoff():
    seq = iter([OSError("reset"), OSError("reset"), SimpleNamespace(status_code=200,
                                                                     headers={"Content-Type": "image/jpeg"})])

    def get(method, url):
        r = next(seq)
        if isinstance(r, Exception):
            raise r
        return r
    waits = []
    assert ms.verify_public_url("u", "image/jpeg", get=get, sleep=waits.append) == (True, "200 image/jpeg")
    assert waits == [2.0, 4.0]


def test_verify_falls_back_to_get_when_head_is_refused():
    def get(method, url):
        return SimpleNamespace(status_code=200 if method == "GET" else 405, headers={"Content-Type": "image/png"})
    assert ms.verify_public_url("u", "image/png", get=get, sleep=lambda s: None)[0]


# --- CLI ---

def test_cli_csv_dry_run_and_shared_group(tmp_path, s3, capsys):
    a = img(tmp_path, "chart.jpg")
    small = img(tmp_path, "small.jpg", (100, 100))
    rows = tmp_path / "in.csv"
    rows.write_text("offer_id,file,group\nMS-T1-RED-44,chart.jpg,size-charts\nMS-T2-RED-46,chart.jpg,size-charts\n"
                    "MS-T3-RED-48,small.jpg,\n", encoding="utf-8")
    assert ms.main(["--csv", str(rows), "--dry-run"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "offer_id,local_file,public_url,status"
    assert "dry-run" in out[1] and "/shared/size-charts/" in out[1] and "skipped" in out[3]
    assert s3.puts == []
    res = ms.run(ms.read_rows(rows), get=fake_get())
    assert [r["status"] for r in res][:2] == ["uploaded", "uploaded"] and res[0]["public_url"] == res[1]["public_url"]
    assert len(s3.puts) == 1 and str(small) == res[2]["local_file"]


# --- size_chart_push ---

CHART_PREFIX = f"{BASE}/shared/size-charts/"


def rec(oid, images=(), primary=None, gender="Женский", type_id=1):
    return {"offer_id": oid, "type_id": type_id, "images": list(images), "primary_image": primary,
            "attributes": [{"id": 9163, "values": [{"value": gender}]}], "name": "n",
            "description_category_id": 2}


@pytest.fixture
def charts(tmp_path, monkeypatch):
    import daily_plan
    import size_guides as sg
    monkeypatch.setattr(sg, "label_for_type", lambda t: {1: "Dress"}.get(t))
    monkeypatch.setattr(daily_plan, "brand_for_offer_id",
                        lambda o: "M&S" if o.startswith("MS-") else "H&M" if o.startswith("HM-") else "Other")
    img(tmp_path, "ms_women_dress.jpg", (1200, 1600))
    return {"ms_women_dress": {"file": "ms_women_dress.jpg"}}


def test_plan_picks_offers_and_counts_skips(tmp_path, charts):
    full = [f"https://cdn/{i}.jpg" for i in range(14)]
    records = [
        rec("MS-T1-RED-44", ["https://cdn/a.jpg"], "https://cdn/main.jpg"),
        rec("MS-T2-RED-44", full, "https://cdn/main.jpg"),                       # 15 with the main photo
        rec("MS-T3-RED-44", full[:13] + [CHART_PREFIX + "old.jpg"], "https://cdn/main.jpg"),  # old chart replaced
        rec("HM-0123456789-M", type_id=1),                                        # H&M chart missing
        rec("SML-123", ["x"]),                                                   # another brand: ignored
        rec("MS-T4-RED-44", gender="Мужской"),                                    # no men's chart
    ]
    rows, skips = scp.plan(records, charts, tmp_path, BASE)
    assert [r["offer_id"] for r in rows] == ["MS-T1-RED-44", "MS-T3-RED-44"]
    assert skips == {"already 15 photos": 1, "no chart for its category": 2}


def test_plan_skips_offers_the_log_has_as_pushed(tmp_path, charts):
    """Ozon copies the photo to ir.ozone.ru, so only the log tells that an offer already has its chart."""
    records = [rec("MS-T1-RED-44", ["https://ir.ozone.ru/a.jpg", "https://ir.ozone.ru/copied-chart.jpg"])]
    url = scp.chart_url(tmp_path / "ms_women_dress.jpg", BASE)
    log = tmp_path / "log.jsonl"
    log.write_text('{"offer_id": "MS-T1-RED-44", "url": "%s", "verified": true}\nnot json\n' % url, encoding="utf-8")
    rows, skips = scp.plan(records, charts, tmp_path, BASE, done=scp.pushed_before(log))
    assert rows == [] and skips == {"already has its chart": 1}
    assert scp.plan(records, charts, tmp_path, BASE, done=scp.pushed_before(tmp_path / "none"))[0]


def test_new_images_puts_the_chart_last_and_drops_an_old_one():
    r = rec("MS-T1", ["https://cdn/a.jpg", CHART_PREFIX + "old.jpg", "https://cdn/b.jpg"])
    assert scp.new_images(r, CHART_PREFIX + "new.jpg", BASE) == [
        "https://cdn/a.jpg", "https://cdn/b.jpg", CHART_PREFIX + "new.jpg"]


def test_push_sends_only_images_changed_and_respects_budget(tmp_path, charts, monkeypatch):
    import content_media as cm
    records = [rec("MS-T1-RED-44", ["https://cdn/a.jpg"], "https://cdn/a.jpg"),
               rec("MS-T2-RED-44", ["https://cdn/b.jpg"], "https://cdn/b.jpg")]
    rows, _ = scp.plan(records, charts, tmp_path, BASE)
    url = CHART_PREFIX + "abc.jpg"
    monkeypatch.setattr(cm, "fetch_prices", lambda ids, api_call=None: {
        o: {"price": "10", "currency_code": "USD", "vat": "0"} for o in ids})
    pushed = []

    def push_fn(item, check, api_call=None):
        pushed.append(item)
        return {"verified": check({"images": item["images"]}), "status": "imported", "errors": []}

    def no_api(*a, **k):
        raise AssertionError("no Ozon call in tests")
    log = tmp_path / "log.jsonl"
    ok, failed = scp.push(rows, {r["file"]: url for r in rows}, BASE, no_api, budget=1, log_path=log, push_fn=push_fn)
    assert (ok, failed) == (1, 0) and len(pushed) == 1
    assert pushed[0]["images"] == ["https://cdn/a.jpg", url] and pushed[0]["primary_image"] == "https://cdn/a.jpg"
    assert '"verified": true' in log.read_text(encoding="utf-8")


def test_allowed_updates():
    assert scp.allowed_updates({"daily_update": {"limit": 1000, "usage": 500}}) == 100
    assert scp.allowed_updates({}) == 0


def test_apply_needs_a_limit():
    with pytest.raises(SystemExit):
        scp.main(["--apply"])


# --- optional live test ---

@pytest.mark.skipif(os.getenv("MEDIA_LIVE_TEST") != "1", reason="set MEDIA_LIVE_TEST=1 to touch the real bucket")
def test_live_upload_check_delete(tmp_path):
    import importlib
    import r2_storage
    importlib.reload(r2_storage)
    ms.require_yandex()
    p = img(tmp_path, "live.jpg", (900, 1200), color=(12, 34, 56))
    key = ms.object_key(p, "LIVE-TEST")
    url = ms.upload_photo(p, "LIVE-TEST")
    try:
        assert ms.verify_public_url(url, "image/jpeg") == (True, "200 image/jpeg")
    finally:
        ms.delete_key(key)
