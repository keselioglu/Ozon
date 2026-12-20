"""Local state (git-ignored folder <repo>/seo_state, env SEO_STATE_DIR): copy cache, approved 4191 bases, observed
baselines. Model answers stay here, never in git.

- Cache key = sha256 of the normalised request (facts, terms, schema, prompt version) + model + rules / query /
  schema fingerprints: an identical rerun makes no paid call.
- Approved bases: written only by the `approve` command (a person), never inferred from live text.
- Baseline: the live values first observed for an offer (published_before). Written only by the `observe` command;
  a dry run never advances it. A live value that differs from both the baseline and our last proposal is a human
  edit: that field is locked.
"""
import hashlib
import json
import os
from datetime import datetime

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def state_dir():
    return os.environ.get("SEO_STATE_DIR") or os.path.join(REPO, "seo_state")


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    gi = os.path.join(os.path.dirname(path), ".gitignore")
    if not os.path.exists(gi):
        with open(gi, "w", encoding="utf-8") as f:
            f.write("*\n")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def cache_key(request, model, fingerprints):
    norm = json.dumps({"system": request["system"], "user": request["user"], "schema": request["schema"],
                       "max_tokens": request["max_tokens"], "prompt_version": request["prompt_version"],
                       "model": model, "fingerprints": fingerprints}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


class State:
    def __init__(self, folder=None, use_cache=True):
        self.folder = folder or state_dir()
        self.use_cache = use_cache
        self.cache = _read(self._p("copy_cache.json"), {}) if use_cache else {}
        self.approved = _read(self._p("approved_bases.json"), {})
        self.baseline = _read(self._p("baseline_observed.json"), {})
        self._cache_dirty = False

    def _p(self, name):
        return os.path.join(self.folder, name)

    # cache
    def cache_get(self, key):
        return self.cache.get(key) if self.use_cache else None

    def cache_put(self, key, entry):
        if not self.use_cache:
            return
        self.cache[key] = dict(entry, cached_at=datetime.now().isoformat(timespec="seconds"))
        self._cache_dirty = True

    def save_cache(self):
        if self._cache_dirty:
            _write(self._p("copy_cache.json"), self.cache)
            self._cache_dirty = False

    # approvals (a person's decision)
    def approved_base(self, offer_id):
        a = self.approved.get(offer_id)
        return a.get("base_ru") if a else None

    def approve(self, offer_id, base_ru, by, source_ref=None, supplier_revision=None):
        self.approved[offer_id] = {"base_ru": base_ru.replace("\r\n", "\n").strip(), "by": by,
                                   "approved_at": datetime.now().isoformat(timespec="seconds"),
                                   "source_ref": source_ref, "supplier_revision": supplier_revision}
        _write(self._p("approved_bases.json"), self.approved)

    # baseline (first observation; never advanced by a dry run)
    def observe(self, offer_id, live_fields):
        if offer_id in self.baseline:
            return False
        self.baseline[offer_id] = {"observed_at": datetime.now().isoformat(timespec="seconds"),
                                   "published_before": dict(live_fields or {}), "proposed": {}}
        _write(self._p("baseline_observed.json"), self.baseline)
        return True

    def manual_edits(self, offer_id, live_fields):
        """Fields whose live value changed since the observed baseline and is not our own proposal."""
        b = self.baseline.get(offer_id)
        if not b:
            return {}
        out = {}
        before, proposed = b.get("published_before") or {}, b.get("proposed") or {}
        for fid, now in (live_fields or {}).items():
            if fid in before and now != before[fid] and now != proposed.get(fid):
                out[fid] = {"was": before[fid], "now": now, "since": b.get("observed_at")}
        return out
