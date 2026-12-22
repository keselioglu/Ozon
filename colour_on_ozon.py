"""
Is THIS COLOUR of a product on Ozon? (owner 2026-12-22: "add this logic to everywhere that it wont be missed
again for any brand".)

Until 2026-12-22 an M&S colour page counted as "on Ozon" as soon as ANY offer of its T-code was on Ozon, so a
colour that was never listed was never offered for adding: 532+ colour pages on 2026-12-22 (about 1,500 offers
in stock) sat behind the "on Ozon" status of another colour. H&M was never affected: its key is the 10-digit
article, which is one colour.

The rule (RULE_TEXT), one place for every path (product list, product database, the old site read, the app's
plan, the build's duplicate check):

  a product page is on Ozon when ITS OWN COLOUR has an offer there (live or archived).

M&S, a page whose T-code is on Ozon, first match:
  1. the page SKU is in an offer id                                   -> on Ozon
  2. an offer of the T-code carries the page's colour token
     (MS-<T-code>-<COLOUR, no spaces>-<size>, upload_to_ozon.build_sku) -> on Ozon
  3. the list gave no colour for the page, or the code is not a
     T-code (its offers' colours can't be read)                       -> on Ozon (can't tell)
  4. the T-code is live under an older offer family (SML-, MAR-, ...)  -> on Ozon (the build refuses it too)
  5. every other offer colour of the T-code is a KNOWN M&S colour name
     (another name = another colour), or a colour of a clearly different
     family (white vs SIYAH, color_dedup)                             -> NOT on Ozon: a new colour
  6. otherwise (a legacy Turkish token such as MAVI that could be this
     colour, a colour that can't be read from the offer id)           -> on Ozon (duplicate risk)
Rule 6 keeps the owner's decision of 2026-09-03 ("not creating duplicate is much more important"): a Turkish
legacy token and an English page colour are only told apart when their families are clearly different.

Known M&S colour names: every colour text the M&S listing ever showed, kept in gitignored
ms_colour_names.json (the product list adds each night's names; never shrinks). A name in it is an English M&S
colour name as the pipeline writes it into offer ids, so a different one is a different colour.

Pure apart from that one file; never calls a site or Ozon; public helpers never raise.
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
KNOWN_FILE = "ms_colour_names.json"
KNOWN_PATH = None              # an absolute path here wins over the repo folder (tests/conftest.py sets it)

RULE_DATE = "2026-12-22"
RULE_TEXT = ("On Ozon is decided per colour (owner 2026-12-22): a product page counts as on Ozon only when its "
             "own colour has an offer there, live or archived. A new colour of a product that is already on "
             "Ozon is added like a new product; when the colour can't be told apart from a listed one it stays "
             "on Ozon, so no duplicate is made.")

# what each brand's "on Ozon" key is; a brand without an entry here fails tests/test_colour_on_ozon.py, so a new
# brand can't be added with a coarser key by accident
BRAND_RULES = {
    "M&S": "T-code + the page's colour (ms_verdict)",
    "H&M": "the 10-digit article, which is one colour (product_rules.live_hm_tokens, hm_inventory)",
    "Oysho": "the 10-digit article (display reference + colour id), one colour; an old hand-added offer with only "
             "the display reference counts the whole style as on Ozon (oysho_catalog.is_on_ozon)",
}

# reasons (the list entry's `ozon_colour`); ON = counts as on Ozon
NOT_ON_OZON = "not on Ozon"
NEW_COLOUR = "new colour of a product on Ozon"
SAME_COLOUR = "this colour is on Ozon"
SAME_SKU = "this page is on Ozon"
NO_COLOUR = "colour not known"
OTHER_FAMILY = "on Ozon under an older offer family"
UNCLEAR = "colour can't be told apart from a listed one"
NO_TCODE = "on Ozon by a code that is not a T-code"      # e.g. T51R16544: its offers' colours can't be read
CODE_ONLY = "product on Ozon (colour not checked)"       # the rule could not run: the T-code-level answer
ON_REASONS = (SAME_COLOUR, SAME_SKU, NO_COLOUR, OTHER_FAMILY, UNCLEAR, NO_TCODE, CODE_ONLY)
KEPT_REASONS = (NO_COLOUR, OTHER_FAMILY, UNCLEAR, NO_TCODE)     # on Ozon although the colour itself was not found there

_TCODE_IN_ID = re.compile(r"T\d{5,9}[A-Z]{0,2}")       # = ozon_mapping.ARTICLE_CODE_IN_OFFER_ID_RE
_TRAILING_LETTERS = re.compile(r"(?<=\d)[A-Z]+$")
OWN_PREFIX = "MS"


def colour_token(colour):
    """The colour as upload_to_ozon.build_sku writes it into an offer id: upper case, no spaces. '' for none."""
    try:
        return str(colour or "").replace(" ", "").strip().upper()
    except Exception:
        return ""


def _bare(code):
    return _TRAILING_LETTERS.sub("", code or "")


# --- the known M&S colour names ---------------------------------------------------------------------------

def known_path(repo=None):
    return KNOWN_PATH or os.path.join(repo or HERE, KNOWN_FILE)


def load_known(repo=None):
    """The colour tokens of every M&S colour name seen so far; an empty set for a missing / broken file."""
    try:
        with open(known_path(repo), encoding="utf-8") as f:
            names = json.load(f).get("names") or []
        return {t for t in (colour_token(n) for n in names) if t}
    except Exception:
        return set()


def save_known(names, repo=None, now=None):
    """Add colour names to the file (it never shrinks). -> (names on file, error text or None). Never raises."""
    try:
        path = known_path(repo)
        old = []
        try:
            with open(path, encoding="utf-8") as f:
                old = [n for n in json.load(f).get("names") or [] if isinstance(n, str)]
        except Exception:
            old = []
        seen = {colour_token(n) for n in old}
        added = []
        for n in names or ():
            t = colour_token(n)
            if t and t not in seen:
                seen.add(t)
                added.append(" ".join(str(n).split()).upper())
        if not added and old:
            return len(old), None
        doc = {"version": 1, "updated_at": now or "", "note": "M&S colour names seen on the listing "
               "(colour_on_ozon.py); a name here is an English M&S colour name", "names": sorted(old + added)}
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=0)
        os.replace(tmp, path)
        return len(doc["names"]), None
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}"


# --- the offers on Ozon, per T-code -----------------------------------------------------------------------

class ColourIndex:
    """The M&S offers on Ozon by T-code: {code: {segment: one offer id}} over every offer id given (live and
    archived), and the prefixes each code is LIVE under. A code is filed under itself and without its trailing
    letters (T61004006B and T61004006), as ms_listing.ozon_tokens does. live_ids None = every id counts as
    live (the stricter reading)."""

    def __init__(self, offer_ids=(), live_ids=None, known=None):
        import color_dedup
        self.segments, self.live_prefixes = {}, {}
        self.known = set(known or ())
        live = None if live_ids is None else {i for i in live_ids if isinstance(i, str)}
        for oid in offer_ids or ():
            if not isinstance(oid, str) or oid.upper().startswith(("HM-", "1-HM-")) or "-HM-" in oid.upper():
                continue
            m = _TCODE_IN_ID.search(oid)
            if not m:
                continue
            try:
                seg = color_dedup.extract_color_segment_from_offer_id(oid)
            except Exception:
                seg = ""
            prefix = oid.split("-", 1)[0].upper()
            for code in {m.group(0), _bare(m.group(0))}:
                self.segments.setdefault(code, {}).setdefault(seg, oid)
                if live is None or oid in live:
                    self.live_prefixes.setdefault(code, set()).add(prefix)

    def learn(self, colours):
        """More known M&S colour names (e.g. the colours of the listing just read). Never raises."""
        try:
            self.known |= {t for t in (colour_token(c) for c in colours or ()) if t}
        except Exception:
            pass

    def has(self, code):
        return bool(code) and code in self.segments


def _is(segment, token):
    """An offer id's colour segment is this colour token: the same text, or the token followed by size parts
    the segment parser left in ("BLUEMIX-395" for sock size 39.5-42)."""
    return bool(token) and (segment == token or segment.startswith(token + "-"))


def _known_name(segment, known):
    """The known M&S colour token a segment is (see _is), else None."""
    parts = segment.split("-")
    for n in range(len(parts), 0, -1):
        cand = "-".join(parts[:n])
        if cand in known:
            return cand
    return None


def ms_verdict(article, sku, colour, index, tokens=(), strict=True):
    """-> (on_ozon, reason) for one M&S colour page; see the module text for the rules. `tokens` = the plain
    article / SKU tokens (ms_listing.ozon_tokens): the T-code-level answer, kept as the first gate, so a page
    whose product is not on Ozon is never affected. strict False (a candidate already judged a new colour when
    the list was read): only rules 1-2 can put it on Ozon. Never raises; any problem = the T-code-level answer."""
    code_on = bool((article and article in tokens) or (sku and sku in tokens))
    try:
        if not code_on:
            return False, NOT_ON_OZON
        if sku and sku in tokens:
            return True, SAME_SKU
        if index is None:
            return True, CODE_ONLY
        if not index.has(article):
            return True, NO_TCODE
        token = colour_token(colour)
        segments = index.segments[article]
        if token and any(_is(seg, token) for seg in segments):
            return True, SAME_COLOUR
        if not strict:
            return False, NEW_COLOUR
        if not token:
            return True, NO_COLOUR
        if index.live_prefixes.get(article, set()) - {OWN_PREFIX}:
            return True, OTHER_FAMILY
        import color_dedup
        new_families = color_dedup.classify_english_color(str(colour))
        for seg, oid in segments.items():
            if seg and _known_name(seg, index.known):
                continue                                   # another M&S colour name = another colour
            old_families = color_dedup.offer_id_color_families(oid) if seg else set()
            if not color_dedup.is_clearly_different_color(new_families, old_families):
                return True, UNCLEAR
        return False, NEW_COLOUR
    except Exception:
        return code_on, CODE_ONLY if code_on else NOT_ON_OZON


def duplicate_risk(article, colour, offer_ids, known=None):
    """The build's question (upload_to_ozon.is_color_duplicate_risk): could a new offer of this colour
    duplicate one of these offers of the article? False only when no listed offer could be this colour by
    another name: each is a known M&S colour name other than this one, or of a clearly different family. An
    offer with the same colour token is a risk (this colour is listed). Never raises (a problem = risk)."""
    try:
        if not offer_ids:
            return False
        import color_dedup
        known = load_known() if known is None else set(known)
        token = colour_token(colour)
        new_families = color_dedup.classify_english_color(str(colour or ""))
        for oid in offer_ids:
            seg = color_dedup.extract_color_segment_from_offer_id(oid)
            if seg and token and _is(seg, token):
                return True
            if seg and _known_name(seg, known):
                continue
            old_families = color_dedup.offer_id_color_families(oid) if seg else set()
            if not old_families or not color_dedup.is_clearly_different_color(new_families, old_families):
                return True
        return False
    except Exception:
        return True


def summary(entries):
    """Counts over M&S list entries (dicts with on_ozon / ozon_colour): {on_ozon, by_reason {reason: n},
    new_colour, kept (on Ozon although the colour was not found there), no_colour}. Never raises."""
    out = {"products": 0, "on_ozon": 0, "new_colour": 0, "kept": 0, "no_colour": 0, "by_reason": {}}
    try:
        for e in entries or ():
            if not isinstance(e, dict):
                continue
            out["products"] += 1
            reason = e.get("ozon_colour") or (CODE_ONLY if e.get("on_ozon") else NOT_ON_OZON)
            out["by_reason"][reason] = out["by_reason"].get(reason, 0) + 1
            out["on_ozon"] += bool(e.get("on_ozon"))
            out["new_colour"] += reason == NEW_COLOUR
            out["kept"] += reason in KEPT_REASONS
            out["no_colour"] += not colour_token(e.get("colour"))
    except Exception:
        pass
    return out


def summary_line(s):
    """'M&S colours: N new colour(s) of products already on Ozon count as not on Ozon; K page(s) kept on Ozon
    (colour can't be told apart ...)'. Never raises."""
    try:
        kept = ", ".join(f"{r} {n:,}" for r, n in sorted(s["by_reason"].items()) if r in KEPT_REASONS and n)
        return (f"M&S colours: {s['new_colour']:,} new colour(s) of products already on Ozon count as not on "
                f"Ozon; {s['kept']:,} page(s) kept on Ozon without their colour found there"
                + (f" ({kept})" if kept else ""))
    except Exception as e:
        return f"M&S colours: summary not available ({type(e).__name__})"
