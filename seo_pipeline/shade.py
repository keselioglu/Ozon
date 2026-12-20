"""10097 (colour name): a Russian shade preview from controlled translations, never a write.

Order: the rulebook's 10097 translations (exact English shade), then the house shade table (lexicon.HOUSE_SHADES).
A marketing name with no controlled translation (NIGHTSHADE), a mixed colourway (BLACK MIX) or a two-colour pack
gives no preview. Applying a shade needs a verified same-colour group (every size of the colour, one shade) and a
coordinated approval; until then the field is "review".
"""
from . import facts as F, lexicon


def preview(facts, rules):
    """-> {"preview": str|None, "source": str, "notes": [..]}"""
    name = facts.get("colour_name")
    if not name:
        return {"preview": None, "source": None, "notes": ["no supplier colour"]}
    fams = facts.get("colour_family")
    folded = F.fold(name)
    notes = []
    if not fams:
        return {"preview": None, "source": None,
                "notes": [f"'{name}' has no controlled translation; never derived from a URL or photo alone"]}
    if "multi" in fams or "mix" in folded.split():
        return {"preview": None, "source": None,
                "notes": [f"'{name}' is a mixed colourway: list the exact colours or approve a mixed-shade wording"]}
    if len(fams) > 1:
        return {"preview": None, "source": None,
                "notes": [f"'{name}' names {len(fams)} colours: a fixed list for the pack needs approval"]}
    fam = next(iter(fams))
    # 1. rulebook translations (English shade words)
    best = None
    for row in rules.translations_for("10097"):
        for eng in [e.strip() for e in str(row.get("english") or "").split(",")]:
            if eng and _contains(folded, eng) and (best is None or len(eng) > len(best[0])):
                best = (eng, row)
    if best:
        eng, row = best
        ru = row.get("preferred_ru")
        restriction = row.get("restriction") or ""
        if eng.startswith("navy") and "navy" not in folded and "lacivert" not in folded:
            return {"preview": None, "source": None, "notes": ["navy needs 'navy' or 'lacivert' in the source"]}
        if ru and not any("a" <= ch <= "z" for ch in ru.lower()):
            keep_supplier = folded != eng and _is_english(name)
            text = f"{ru} ({name})" if keep_supplier else ru
            if restriction:
                notes.append(f"rulebook: {restriction}")
            return {"preview": text, "source": f"rulebook translation '{eng}'", "notes": notes}
        return {"preview": None, "source": None, "notes": [f"rulebook row '{eng}' keeps the shade pending: "
                                                           f"{restriction}"]}
    # 2. house table
    base = lexicon.HOUSE_SHADES.get(fam)
    if not base:
        return {"preview": None, "source": None, "notes": [f"no house shade for {fam}"]}
    mods = facts.get("colour_modifiers") or []
    prefix = next((lexicon.HOUSE_SHADE_MODIFIERS[m] for m in mods if m in lexicon.HOUSE_SHADE_MODIFIERS), "")
    if prefix and base.startswith(("тёмно-", "светло-")):
        prefix = ""
    text = prefix + base
    if _is_english(name) and F.fold(name) not in ("black", "white", "red", "green", "blue", "grey", "pink"):
        text = f"{text} ({name})"
    return {"preview": text, "source": f"house shade table '{fam}'", "notes": notes}


def group_check(group):
    """group: [{"offer_id", "size", "live_10097", "colour_name"}] for one article and colour, plus the supplier's
    size list under key "supplier_sizes" of the first entry. -> (state, note): "complete", "incomplete" or
    "conflict" (different shades in one colour group = hold)."""
    if not group:
        return "incomplete", "no offers of this colour group were supplied"
    shades = {F.fold(g.get("live_10097") or "") for g in group if g.get("live_10097")}
    names = {F.fold(g.get("colour_name") or "") for g in group if g.get("colour_name")}
    if len(names) > 1:
        return "conflict", f"one colour group carries different supplier colours: {sorted(names)}"
    if len(shades) > 1:
        return "conflict", f"one colour group carries different colour names on Ozon: {sorted(shades)}"
    wanted = set(group[0].get("supplier_sizes") or [])
    have = {g.get("size") for g in group}
    if not wanted or not wanted <= have:
        missing = sorted(wanted - have) if wanted else ["(supplier size list unknown)"]
        return "incomplete", f"colour group incomplete: {len(have)} offer(s) here, missing {missing[:6]}"
    return "complete", f"all {len(have)} sizes share one colour name"


def _contains(folded, eng):
    import re
    return re.search(r"\b" + re.escape(eng.lower()) + r"\b", folded) is not None


def _is_english(name):
    f = F.fold(name)
    return f in F.fold(name) and all(w in _ENGLISH for w in f.split())


_ENGLISH = {"black", "white", "ivory", "cream", "green", "bright", "navy", "midnight", "blue", "light", "dark",
            "burgundy", "red", "grey", "gray", "pink", "beige", "brown", "gold", "silver", "khaki", "mix", "off",
            "ecru", "charcoal", "marl", "nightshade", "mole", "yellow", "purple", "orange"}
