"""Loading the frozen SEO inputs: rulebook JSON, query catalogue (CSV + the rulebook's copy), schema snapshot, offers.

Everything is local and read-only. The kit folder (default <repo>/seo_kit, env SEO_KIT_DIR) is git-ignored: it holds
the owner's Ozon_SEO_Rules.json (kept unchanged), lotmi_clothes_queries_all_ru.csv, offers.jsonl, baseline.json and
schema_snapshot.json (Ozon active fields + dictionary values per type, read earlier with the read-only
/v1/description-category/attribute(/values) calls).
"""
import csv
import hashlib
import io
import json
import os

from . import SUPPORTED_RULES_VERSION

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RULES_FILE = "Ozon_SEO_Rules.json"
CSV_FILE = "lotmi_clothes_queries_all_ru.csv"
OFFERS_FILE = "offers.jsonl"
BASELINE_FILE = "baseline.json"
SCHEMA_FILE = "schema_snapshot.json"


def kit_dir():
    return os.environ.get("SEO_KIT_DIR") or os.path.join(REPO, "seo_kit")


def kit_path(name, folder=None):
    return os.path.join(folder or kit_dir(), name)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Rules:
    """The rulebook JSON (v2.0). Read-only view; the file itself is never modified."""

    def __init__(self, doc, fingerprint=None):
        self.doc = doc
        self.fingerprint = fingerprint
        self.version = str(doc.get("version"))
        if self.version != SUPPORTED_RULES_VERSION:
            raise ValueError(f"rules version {self.version}, this pipeline supports {SUPPORTED_RULES_VERSION}")
        self.fields = doc.get("fields") or {}
        self.types = doc.get("types") or {}
        self.translations = doc.get("translations") or []
        self.retrieval = doc.get("retrieval") or {}
        self.house = doc.get("house_validation") or {}
        self.change_control = doc.get("change_control") or {}

    @classmethod
    def load(cls, folder=None):
        path = kit_path(RULES_FILE, folder)
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return cls(doc, sha256_file(path))

    def keys_for_type_ru(self, type_ru):
        """Local type keys (T001-T210) whose Russian type equals `type_ru` (case-insensitive)."""
        t = (type_ru or "").strip().lower()
        return [k for k, v in self.types.items() if (v.get("type_ru") or "").strip().lower() == t]

    def translations_for(self, field_id):
        return [t for t in self.translations if str(t.get("field_id")) == str(field_id)]


class QueryCatalog:
    """All query rows: {csv_row, query, popularity, order_conversion_pct, type_hint}. csv_row is one-based including
    the header (the first query is row 2). `status`: "verified" (CSV fingerprint and count match the rulebook and
    the rulebook's copy agrees), "json_only", "csv_only", or "missing" (lookup_incomplete)."""

    def __init__(self, rows, status, problems=(), fingerprint=None):
        self.rows = rows
        self.status = status
        self.problems = list(problems)
        self.fingerprint = fingerprint
        self.by_row = {r["csv_row"]: r for r in rows}

    @property
    def complete(self):
        return self.status in ("verified", "json_only", "csv_only") and not self.problems

    @classmethod
    def load(cls, rules, folder=None):
        expected = rules.retrieval.get("expected_rows") if rules else None
        want_sha = rules.retrieval.get("csv_sha256") if rules else None
        json_rows = (rules.doc.get("query_catalog") if rules else None) or []
        hints = {r["csv_row"]: r.get("type_hint") for r in json_rows}
        path = kit_path(CSV_FILE, folder)
        problems = []
        if os.path.exists(path):
            sha = sha256_file(path)
            with open(path, "rb") as f:
                text = f.read().decode("utf-8-sig")
            rows = []
            for i, rec in enumerate(csv.reader(io.StringIO(text)), start=1):
                if i == 1:
                    continue
                if not rec or not rec[0].strip():
                    continue
                rows.append({"csv_row": i, "query": rec[0], "popularity": int(rec[1]),
                             "order_conversion_pct": float(rec[5]), "type_hint": hints.get(i)})
            if want_sha and sha != want_sha:
                problems.append(f"CSV fingerprint {sha[:12]} differs from the rulebook's {want_sha[:12]}")
            if expected and len(rows) != expected:
                problems.append(f"CSV has {len(rows)} rows, the rulebook expects {expected}")
            if json_rows:
                jr = {r["csv_row"]: r for r in json_rows}
                bad = [r["csv_row"] for r in rows if r["csv_row"] not in jr or jr[r["csv_row"]]["query"] != r["query"]
                       or jr[r["csv_row"]]["popularity"] != r["popularity"]
                       or abs(float(jr[r["csv_row"]]["order_conversion_pct"]) - r["order_conversion_pct"]) > 1e-6]
                if bad or len(jr) != len(rows):
                    problems.append(f"CSV and rulebook query_catalog disagree on {len(bad)} row(s) (first {bad[:5]})")
                status = "verified"
            else:
                status = "csv_only"
            return cls(rows, status, problems, sha)
        if json_rows:
            rows = [dict(r) for r in json_rows]
            if expected and len(rows) != expected:
                problems.append(f"rulebook query_catalog has {len(rows)} rows, expected {expected}")
            return cls(rows, "json_only", problems, rules.fingerprint)
        return cls([], "missing", ["no query catalogue available"], None)


class SchemaSnapshot:
    """Active Ozon fields and dictionary values per type key "<description_category_id>:<type_id>".
    Format = schema_snapshot.json ({key: {type_ru, type_id, description_category_id, active_fields{id: {name,
    dictionary, multi, max_values}}, dictionary_values{id: [{id, value}]}}})."""

    def __init__(self, doc):
        self.doc = doc or {}

    @classmethod
    def load(cls, folder=None, path=None):
        p = path or kit_path(SCHEMA_FILE, folder)
        if not os.path.exists(p):
            return cls({})
        with open(p, encoding="utf-8") as f:
            return cls(json.load(f))

    @classmethod
    def from_content_attr_caches(cls, schema_cache, values_cache):
        """Adapter for the repo's content_attributes caches (content_attr_schema_cache.json /
        content_attr_values_cache.json). Dictionaries the cache marked too_large stay missing."""
        doc = {}
        for key, attrs in (schema_cache or {}).items():
            cat, typ = key.split(":")
            active, dicts = {}, {}
            for a in attrs:
                aid = str(a.get("id"))
                active[aid] = {"name": a.get("name"), "dictionary": bool(a.get("dictionary_id")),
                               "multi": bool(a.get("is_collection")), "max_values": a.get("max_value_count") or 0}
                entry = (values_cache or {}).get(f"{key}:{aid}")
                if entry and not entry.get("too_large"):
                    dicts[aid] = entry.get("values") or []
            doc[key] = {"type_id": int(typ), "description_category_id": int(cat), "active_fields": active,
                        "dictionary_values": dicts}
        return cls(doc)

    def for_type(self, type_id, category_id=None):
        """The snapshot entry for an Ozon type id (and category if given), or None."""
        for key, v in self.doc.items():
            cat, typ = key.split(":")
            if str(typ) == str(type_id) and (category_id is None or str(cat) == str(category_id)):
                return v
        return None


def load_offers(folder=None, path=None):
    p = path or kit_path(OFFERS_FILE, folder)
    with open(p, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def load_baseline(folder=None):
    p = kit_path(BASELINE_FILE, folder)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)
