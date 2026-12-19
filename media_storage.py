"""
Photo hosting for Ozon on Yandex Object Storage (owner 2026-12-19).

Ozon takes product photos only as URLs and downloads them from Russia, where Cloudflare's r2.dev is
blocked (2026-11-25), so photos go to the Yandex bucket configured by the MEDIA_S3_* names in .env
(see r2_storage.py, which builds the S3 client: path-style, SigV4, retries with backoff). This module
refuses to upload anywhere else.

Bucket facts (set up by the owner, never changed from here): objects are public through the bucket's own
setting, listing is restricted, the service account has storage.editor only. So no ACL is sent, the bucket
is never listed, and its policy / ACL / access settings are never touched. Key id and secret are never
printed or logged.

  upload_photo(local_path, offer_id) -> public URL
      key products/<offer_id>/<sha256 first 16>.<ext>: the same file always gets the same key, so a re-run
      makes no duplicate; an object already there (HEAD) is not uploaded again.
  upload_shared_photo(local_path, group) -> public URL
      key shared/<group>/<sha256 first 16>.<ext>: ONE copy for a photo many offers use (a size chart is the
      same image on thousands of offers; one copy per offer would be ~26,000 uploads of 74 files).
  check_image(path) -> problems against Ozon's photo rules (OZON_PHOTO_RULES), checked before every upload.
  verify_public_url(url, content_type) -> an unauthenticated HEAD (then GET) like Ozon's downloader:
      status 200 and the right Content-Type, retried with backoff.

CLI (prints a CSV: offer_id, local_file, public_url, status):
  python media_storage.py --csv photos.csv [--out result.csv] [--dry-run]
      photos.csv columns: offer_id, file, and optional group (non-empty -> one shared copy for the group)
  python media_storage.py --offer-id MS-... FILE [FILE ...] [--dry-run]
"""
import argparse
import csv
import hashlib
import io
import mimetypes
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent

# Ozon's photo rules, from Ozon's seller docs (read 2026-12-19):
#   https://docs.ozon.ru/global/en/products/requirements/media/image-requirements/
#   https://docs.ozon.ru/global/products/upload/adding-content/images-3-4/
# JPEG, JPG, PNG, HEIC or WEBP; at most 10 MB; 200 x 200 up to 4320 x 7680 px; clothing, shoes and accessories
# at least 900 x 1200 px; 3:4 portrait recommended (a note, not a failure).
OZON_PHOTO_RULES = {
    "extensions": {".jpg", ".jpeg", ".png", ".heic", ".webp"},
    "pil_formats": {"JPEG", "PNG", "WEBP"},
    "max_bytes": 10 * 1024 * 1024,
    "min_px": (200, 200),
    "max_px": (4320, 7680),
    "clothing_min_px": (900, 1200),
    "ratio": 3 / 4,
}
CONTENT_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
                 ".heic": "image/heic"}
CACHE_CONTROL = "public, max-age=31536000"
SAFE_PART = re.compile(r"^[A-Za-z0-9._\-]+$")   # offer_id / group as one key segment
VERIFY_ATTEMPTS = 4
VERIFY_BACKOFF_S = 2.0


class StorageNotReady(RuntimeError):
    pass


# --- image checks --------------------------------------------------------------------------------------------

def check_image(path, clothing=True):
    """(problems, notes) for one file against OZON_PHOTO_RULES. Problems = Ozon would refuse it (skip it);
    notes = allowed but not recommended. Never raises."""
    rules = OZON_PHOTO_RULES
    p = Path(path)
    if not p.is_file():
        return ["file not found"], []
    ext = p.suffix.lower()
    if ext not in rules["extensions"]:
        return [f"format {ext or '(none)'} not accepted by Ozon (JPEG, PNG, HEIC, WEBP)"], []
    size = p.stat().st_size
    problems, notes = [], []
    if size > rules["max_bytes"]:
        problems.append(f"{size / 1048576:.1f} MB, Ozon's limit is 10 MB")
    if ext == ".heic":
        return problems + ["HEIC can't be checked here: convert it to JPEG"], notes
    try:
        from PIL import Image
        with Image.open(p) as im:
            fmt, (w, h) = im.format, im.size
    except Exception as e:
        return problems + [f"not a readable image ({type(e).__name__})"], notes
    if fmt not in rules["pil_formats"]:
        problems.append(f"content is {fmt}, not JPEG / PNG / WEBP")
    elif CONTENT_TYPES[ext] != Image.MIME.get(fmt):
        problems.append(f"extension {ext} but content is {fmt}")
    lo = rules["clothing_min_px"] if clothing else rules["min_px"]
    hi = rules["max_px"]
    if w < lo[0] or h < lo[1]:
        problems.append(f"{w} x {h} px, Ozon needs at least {lo[0]} x {lo[1]}" + (" for clothing" if clothing else ""))
    if w > hi[0] or h > hi[1]:
        problems.append(f"{w} x {h} px, Ozon allows at most {hi[0]} x {hi[1]}")
    if h and abs(w / h - rules["ratio"]) > 0.01:
        notes.append(f"{w} x {h} px is not 3:4 (Ozon recommends 3:4 portrait)")
    return problems, notes


# --- keys and URLs -------------------------------------------------------------------------------------------

def file_sha16(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _segment(value, what):
    value = str(value or "").strip()
    if not value or not SAFE_PART.match(value):
        raise ValueError(f"{what} {value!r} can't be used in a storage key (letters, digits, . _ - only)")
    return value


def object_key(local_path, offer_id):
    return f"products/{_segment(offer_id, 'offer_id')}/{file_sha16(local_path)}{Path(local_path).suffix.lower()}"


def shared_key(local_path, group):
    return f"shared/{_segment(group, 'group')}/{file_sha16(local_path)}{Path(local_path).suffix.lower()}"


def public_url(key, base_url=None):
    base = (base_url if base_url is not None else _store().PUBLIC_BASE_URL).rstrip("/")
    return f"{base}/{quote(key, safe='/')}"


def content_type_for(path):
    ext = Path(path).suffix.lower()
    return CONTENT_TYPES.get(ext) or mimetypes.guess_type(str(path))[0] or "application/octet-stream"


# --- storage -------------------------------------------------------------------------------------------------

def _store():
    import r2_storage
    return r2_storage


def require_yandex():
    """The r2_storage module when Yandex (MEDIA_S3_*) is configured, else StorageNotReady (R2 is not a host
    Ozon can download from)."""
    s = _store()
    if s.PROVIDER != "s3":
        raise StorageNotReady("Yandex storage is not configured: set the MEDIA_S3_* names in .env "
                              "(see .env.example)")
    return s


def object_exists(client, bucket, key):
    """HEAD on one key (never a listing). True / False; other errors raise."""
    from botocore.exceptions import ClientError
    try:
        client.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as e:
        if str(e.response.get("Error", {}).get("Code")) in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def _put(client, bucket, key, local_path):
    client.upload_file(str(local_path), bucket, key, ExtraArgs={
        "ContentType": content_type_for(local_path), "CacheControl": CACHE_CONTROL})


def verify_public_url(url, content_type, get=None, sleep=time.sleep, attempts=VERIFY_ATTEMPTS):
    """(ok, detail): an unauthenticated request to the public URL, as Ozon's downloader makes it. HEAD first;
    a HEAD the server doesn't answer 200 is tried once as GET. Connection errors and 5xx are retried with
    backoff (2, 4, 8 s); 200 with another Content-Type, or 403 / 404, fail at once."""
    if get is None:
        import requests

        def get(method, u):
            return requests.request(method, u, timeout=30, allow_redirects=True, stream=True)
    detail = "not tried"
    for attempt in range(max(1, attempts)):
        if attempt:
            sleep(VERIFY_BACKOFF_S * 2 ** (attempt - 1))
        try:
            r = get("HEAD", url)
            if r.status_code != 200:
                r = get("GET", url)
        except Exception as e:
            detail = f"network error: {type(e).__name__}"
            continue
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if r.status_code == 200:
            if ctype == content_type:
                return True, f"200 {ctype}"
            return False, f"200 but Content-Type {ctype or '(none)'}, expected {content_type}"
        detail = f"HTTP {r.status_code}"
        if r.status_code < 500:
            return False, detail
    return False, detail


def _upload(local_path, key, client=None, verify=True, get=None, sleep=time.sleep):
    """Shared by upload_photo / upload_shared_photo -> (url, status). Status: uploaded | exists."""
    s = require_yandex()
    client = client or s.client()
    problems, _ = check_image(local_path)
    if problems:
        raise ValueError("; ".join(problems))
    url = public_url(key, s.PUBLIC_BASE_URL)
    if object_exists(client, s.BUCKET, key):
        status = "exists"
    else:
        _put(client, s.BUCKET, key, local_path)
        status = "uploaded"
    if verify:
        ok, detail = verify_public_url(url, content_type_for(local_path), get=get, sleep=sleep)
        if not ok:
            raise RuntimeError(f"public URL check failed ({detail}): Ozon could not download it")
    return url, status


def upload_photo(local_path, offer_id, client=None, verify=True, get=None):
    """Uploads one product photo for one offer and returns its public URL (see the module docstring)."""
    return _upload(local_path, object_key(local_path, offer_id), client, verify, get)[0]


def upload_shared_photo(local_path, group, client=None, verify=True, get=None):
    """One copy for a photo many offers share (e.g. a size chart); returns its public URL."""
    return _upload(local_path, shared_key(local_path, group), client, verify, get)[0]


def delete_key(key, client=None):
    s = require_yandex()
    (client or s.client()).delete_object(Bucket=s.BUCKET, Key=key)


# --- CLI -----------------------------------------------------------------------------------------------------

def read_rows(csv_path):
    """[(offer_id, file, group)] from a CSV with columns offer_id, file[, group]; relative files are taken from
    the CSV's folder."""
    base = Path(csv_path).resolve().parent
    out = []
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            oid, file = (row.get("offer_id") or "").strip(), (row.get("file") or "").strip()
            if not oid and not file:
                continue
            p = Path(file)
            out.append((oid, str(p if p.is_absolute() else base / p), (row.get("group") or "").strip()))
    return out


def run(rows, dry_run=False, client=None, get=None):
    """[(offer_id, file, group)] -> [{offer_id, local_file, public_url, status}]. A shared file is uploaded
    once per (group, file). Status: uploaded | exists | dry-run | skipped: <why> | failed: <why>."""
    results, done = [], {}
    if not dry_run:
        s = require_yandex()
        client = client or s.client()
    for oid, path, group in rows:
        res = {"offer_id": oid, "local_file": path, "public_url": "", "status": ""}
        results.append(res)
        try:
            key = shared_key(path, group) if group else object_key(path, oid)
        except (OSError, ValueError) as e:
            res["status"] = f"skipped: {e}"
            continue
        problems, notes = check_image(path)
        if problems:
            res["status"] = "skipped: " + "; ".join(problems)
            continue
        if dry_run:
            res["public_url"] = public_url(key)
            res["status"] = "dry-run" + (f" ({'; '.join(notes)})" if notes else "")
            continue
        if key in done:
            res["public_url"], res["status"] = done[key]
            continue
        try:
            url, status = _upload(path, key, client=client, get=get)
            res["public_url"], res["status"] = url, status
        except Exception as e:
            res["status"] = f"failed: {e}"
        done[key] = (res["public_url"], res["status"])
    return results


def write_csv(results, out):
    w = csv.DictWriter(out, fieldnames=["offer_id", "local_file", "public_url", "status"], lineterminator="\n")
    w.writeheader()
    w.writerows(results)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Upload product photos to the Yandex bucket for Ozon.")
    ap.add_argument("--csv", help="CSV with columns offer_id, file[, group]")
    ap.add_argument("--offer-id", help="offer_id for the FILE arguments")
    ap.add_argument("files", nargs="*")
    ap.add_argument("--out", help="write the result CSV here (default: print it)")
    ap.add_argument("--dry-run", action="store_true", help="check the images and show the URLs, upload nothing")
    a = ap.parse_args(argv)
    if bool(a.csv) == bool(a.files):
        ap.error("give --csv, or --offer-id and files")
    rows = read_rows(a.csv) if a.csv else [(a.offer_id or "", f, "") for f in a.files]
    if a.files and not a.offer_id:
        ap.error("--offer-id is needed with files")
    try:
        results = run(rows, dry_run=a.dry_run)
    except StorageNotReady as e:
        print(e, file=sys.stderr)
        return 2
    if a.out:
        with open(a.out, "w", encoding="utf-8", newline="") as f:
            write_csv(results, f)
    buf = io.StringIO()
    write_csv(results, buf)
    print(buf.getvalue(), end="")
    bad = sum(1 for r in results if r["status"].startswith(("failed", "skipped")))
    print(f"Done. {len(results)} row(s): {len(results) - bad} ok, {bad} skipped or failed.", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
