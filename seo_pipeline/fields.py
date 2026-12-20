"""Dictionary (enum) field proposals: rulebook fields ∩ the type's active Ozon fields, values from verified facts.

Each value is a dictionary name looked up in the schema snapshot and turned into its live ID; a name that is not in
the dictionary is never invented (the field goes to review). Cardinality follows the schema (multi, max_values).
A live value that differs is never overwritten (review); an empty proposal never clears a live value.
10096 and 4655 are review-only; 4619 only with explicit rise evidence; 4300 / 4389 / 4495 need a source this
supplier data does not have.
"""
import re

from . import facts as F, lexicon

TEXT_FIELDS = {"4180", "4191", "10097", "23171", "11254", "21837"}
REVIEW_ONLY = {"10096", "4655"}

SLEEVE = {"long": "Длинный", "short": "Короткий", "sleeveless": "Без рукавов"}
CLOSURE = {"buttons": "Пуговицы", "zip": "Молния", "snaps": "Кнопки", "elastic": "Резинка",
           "drawstring": "Затягивающийся шнурок"}
RISE = {"high": "Высокая", "low": "Низкая", "mid": "Средняя"}
DECORATION = {"embroidery": "Вышивка", "beads": "Бисер", "lace": "Кружево", "ruffles": "Рюши", "pleats": "Складки",
              "pockets": "Карманы", "belt": "Пояс/ремень", "sequins": "Пайетки"}
FEATURES = {"seamless": "бесшовная модель", "breathable": "дышащий материал", "moisture_wicking": "впитывает влагу",
            "slit": "с разрезом", "cutout": "с вырезом", "hidden_pocket": "потайной карман",
            "family_look": "family look"}
PATTERN = {"stripes": "Полоска", "check": "Клетка", "polka": "Горох", "floral": "Цветочный"}


class FieldResult:
    def __init__(self, field_id, label):
        self.field_id = field_id
        self.label = label
        self.change = None      # {"field_id", "before", "value", "value_names", "evidence", "reason"}
        self.review = None      # text
        self.note = None

    def as_dict(self):
        return {"field_id": self.field_id, "label": self.label, "change": self.change, "review": self.review,
                "note": self.note}


def _ev(facts, *names):
    out = []
    for n in names:
        for p, t in facts.fact(n).evidence:
            s = f"{p}: {t}"
            if s not in out:
                out.append(s)
    return out[:4]


def _names_for(fid, facts, type_key):
    """-> (names list, evidence list, problem text or None)."""
    f = facts
    if fid == "4496":
        if f.composition_status != F.CONFIRMED:
            return [], [], "composition not confirmed"
        shell = sorted(f.shell_fibres(), key=lambda x: -x[1])
        names = []
        for fibre, _ in shell:
            ru = lexicon.FIBRE_RU.get(fibre)
            if ru is None:
                return [], [], f"no dictionary name for fibre '{fibre}'"
            if ru not in names:
                names.append(ru)
        ev = [f"{p}: {t}" for p, t in f.composition_evidence]
        return names, ev, None
    if fid == "4309":
        lining = f.composition.get("lining")
        if not lining or f.composition_status != F.CONFIRMED:
            return [], [], None
        names = []
        for fibre, _ in sorted(lining, key=lambda x: -x[1]):
            ru = lexicon.FIBRE_RU.get(fibre)
            if ru and ru not in names:
                names.append(ru)
        return names, [f"{p}: {t}" for p, t in f.composition_evidence], None
    if fid == "4596":
        s = f.get("sleeve")
        if f.fact("sleeve").status == F.DISPUTED:
            return [], [], "sleeve stated differently"
        return ([SLEEVE[s]] if s in SLEEVE else []), _ev(f, "sleeve"), None
    if fid == "4613":
        names = [CLOSURE[c] for c in sorted(f.values("closure")) if c in CLOSURE]
        if "Пуговицы" in names or "Молния" in names or "Кнопки" in names:
            names = [n for n in names if n not in ("Резинка",)]
        return names, _ev(f, "closure"), None
    if fid == "4619":
        if f.fact("rise").status == F.DISPUTED:
            return [], [], "rise stated differently"
        r = f.get("rise")
        return ([RISE[r]] if r in RISE else []), _ev(f, "rise"), None
    if fid == "23077":
        if f.fact("fit").status == F.DISPUTED:
            return [], [], "fit stated differently: " + f.fact("fit").note
        shape, length, fit = f.values("shape"), f.values("length"), f.get("fit")
        if "a_line" in shape:
            return ["А-силуэт"], _ev(f, "shape"), None
        if "cropped" in length:
            return ["укороченный"], _ev(f, "length"), None
        if fit == "oversized":
            return ["оверсайз"], _ev(f, "fit"), None
        if fit in ("loose",):
            return ["свободный"], _ev(f, "fit"), None
        if fit in ("fitted", "slim"):
            return ["облегающий"], _ev(f, "fit"), None
        return [], [], None
    if fid == "9168":
        names = []
        if f.get("maternity"):
            names.append("для беременных")
        if "training" in f.values("feature"):
            names.append("для спорта")
        if f.values("occasion") & {"home"}:
            names.append("для дома")
        return names, _ev(f, "maternity", "feature", "occasion"), None
    if fid == "9437":
        pats = f.values("pattern")
        if (f.get("pack_count") or 0) >= 2 and pats:
            return [], [], "multipack: the pattern of every item is not confirmed"
        names = [PATTERN[p] for p in sorted(pats) if p in PATTERN]
        if "print" in pats and "new_year" in f.values("occasion"):
            names.append("Новогодний")
        return names, _ev(f, "pattern", "colour_name"), None
    if fid == "21531":
        names = [DECORATION[d] for d in sorted(f.values("decoration")) if d in DECORATION]
        return names, _ev(f, "decoration"), None
    if fid == "23078":
        vals = (f.values("feature") | f.values("decoration")) & set(FEATURES)
        return [FEATURES[v] for v in sorted(vals)], _ev(f, "feature", "decoration"), None
    if fid == "4501":
        if "training" in f.values("feature"):
            return ["Спортивный"], _ev(f, "feature"), None
        return [], [], None
    return [], [], None


def _live_names(text):
    if text is None:
        return []
    return [x.strip() for x in re.split(r"[;,]", str(text)) if x.strip()]


def lookup_ids(schema_entry, fid, names):
    """-> (ids, missing names, problem). Never invents an ID."""
    if not schema_entry:
        return [], names, "no schema for this type"
    vals = (schema_entry.get("dictionary_values") or {}).get(fid)
    if vals is None:
        return [], names, f"dictionary for {fid} not available"
    by_name = {str(v["value"]).strip().lower(): v["id"] for v in vals}
    ids, missing = [], []
    for n in names:
        i = by_name.get(n.strip().lower())
        (ids.append(i) if i is not None else missing.append(n))
    return ids, missing, None


def validate_ids(schema_entry, fid, ids):
    """Every ID must exist in the field's dictionary and the count must fit the cardinality. -> list of problems."""
    probs = []
    af = (schema_entry or {}).get("active_fields", {}).get(fid)
    if af is None:
        return [f"field {fid} is not active for this type"]
    vals = (schema_entry.get("dictionary_values") or {}).get(fid)
    if af.get("dictionary"):
        if vals is None:
            return [f"dictionary for {fid} not available"]
        known = {v["id"] for v in vals}
        probs += [f"ID {i} is not in the {fid} dictionary" for i in ids if i not in known]
    if not af.get("multi") and len(ids) > 1:
        probs.append(f"{fid} takes one value, got {len(ids)}")
    mx = af.get("max_values") or 0
    if af.get("multi") and mx and len(ids) > mx:
        probs.append(f"{fid} takes at most {mx} values, got {len(ids)}")
    return probs


def propose(facts, rules, schema_entry, live_fields, type_key, locked=()):
    """-> [FieldResult] for every rulebook field that is active for the type (text fields excluded)."""
    out = []
    active = (schema_entry or {}).get("active_fields") or {}
    live_fields = live_fields or {}
    for fid, spec in rules.fields.items():
        if fid in TEXT_FIELDS:
            continue
        res = FieldResult(fid, spec.get("label"))
        if fid not in active:
            res.note = "not an active field for this type"
            out.append(res)
            continue
        if fid in ("4300", "4389", "4495"):
            res.note = {"4300": "packaging type is not in the supplier data",
                        "4389": "no label country in the supplier data",
                        "4495": "season is not stated for this SKU"}[fid]
            out.append(res)
            continue
        if fid in locked:
            res.note = "field locked by a human edit"
            out.append(res)
            continue
        names, ev, problem = _names_for(fid, facts, type_key)
        if problem:
            res.review = problem
            out.append(res)
            continue
        if not names:
            res.note = "no verified value"
            out.append(res)
            continue
        af = active[fid]
        mx = af.get("max_values") or 0
        if not af.get("multi"):
            if len(names) > 1:
                res.review = f"several values qualify ({', '.join(names)}) for a one-value field"
                out.append(res)
                continue
        elif mx and len(names) > mx:
            res.note = f"kept the first {mx} of {len(names)} values"
            names = names[:mx]
        ids, missing, prob = lookup_ids(schema_entry, fid, names)
        if prob or missing:
            res.review = prob or f"value(s) {missing} not in the Ozon dictionary for this type; never invented"
            out.append(res)
            continue
        probs = validate_ids(schema_entry, fid, ids)
        if probs:
            res.review = "; ".join(probs)
            out.append(res)
            continue
        live = _live_names(live_fields.get(fid))
        if live and {x.lower() for x in live} == {n.lower() for n in names}:
            res.note = "live value already matches"
            out.append(res)
            continue
        if live:
            res.review = (f"live value '{live_fields.get(fid)}' differs from the source-based "
                          f"{', '.join(names)}; not overwritten")
            out.append(res)
            continue
        res.change = {"field_id": fid, "before": live_fields.get(fid), "value": ids, "value_names": names,
                      "evidence": ev, "reason": f"{spec.get('label')}: verified from the supplier source"}
        out.append(res)
    return out


def review_only(facts, live_fields):
    """10096 and 4655: compared, never written. -> list of review texts."""
    out = []
    care = live_fields.get("4655") if live_fields else None
    if "4655" in (live_fields or {}):
        temps_live = set(re.findall(r"(\d{2})\s*(?:°|град)", care or ""))
        temps_src = set(re.findall(r"(\d{2})\s*(?:°|º|derece|c\b)", " ".join(facts.care)))
        if not facts.care and care:
            out.append(("4655", "care text has no supplier source to check it against (review only)"))
        elif facts.care and not care:
            out.append(("4655", "care text missing on Ozon; supplier care exists (review only)"))
        elif temps_live and temps_src and not temps_live & temps_src:
            out.append(("4655", f"care temperature {sorted(temps_live)} differs from the supplier's "
                                f"{sorted(temps_src)} (review only)"))
    return out
