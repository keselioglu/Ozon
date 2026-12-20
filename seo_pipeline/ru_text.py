"""Russian text normalisation for matching: case, ё/е, hyphens, inflections (Snowball Russian stemmer), word order.

Pure functions, stdlib only. The stemmer is the Snowball Russian algorithm (Porter-style suffix stripping in the
RV / R2 regions); it is used only to compare words, never to write copy.
"""
import re
import unicodedata

VOWELS = set("аеиоуыэюя")
_WORD_RE = re.compile(r"[0-9a-zа-я]+(?:[.,][0-9]+)?")

_PERFECTIVE_GERUND_1 = ("вшись", "вши", "в")             # preceded by а / я
_PERFECTIVE_GERUND_2 = ("ившись", "ывшись", "ивши", "ывши", "ив", "ыв")
_ADJECTIVE = ("ими", "ыми", "его", "ого", "ему", "ому", "ее", "ие", "ые", "ое", "ей", "ий", "ый", "ой", "ем", "им",
              "ым", "ом", "их", "ых", "ую", "юю", "ая", "яя", "ою", "ею")
_PARTICIPLE_1 = ("ем", "нн", "вш", "ющ", "щ")             # preceded by а / я
_PARTICIPLE_2 = ("ивш", "ывш", "ующ")
_REFLEXIVE = ("ся", "сь")
_VERB_1 = ("ете", "йте", "ешь", "нно", "ла", "на", "ли", "ем", "ло", "но", "ет", "ют", "ны", "ть", "й", "л", "н")
_VERB_2 = ("ейте", "уйте", "ила", "ыла", "ена", "ите", "или", "ыли", "ило", "ыло", "ено", "ует", "уют", "ены", "ить",
           "ыть", "ишь", "ей", "уй", "ил", "ыл", "им", "ым", "ен", "ят", "ит", "ыт", "ую", "ю")
_NOUN = ("иями", "ями", "ами", "ией", "иям", "ием", "иях", "ев", "ов", "ие", "ье", "еи", "ии", "ей", "ой", "ий", "ям",
         "ем", "ам", "ом", "ах", "ях", "ию", "ью", "ия", "ья", "а", "е", "и", "й", "о", "у", "ы", "ь", "ю", "я")
_DERIVATIONAL = ("ость", "ост")
_SUPERLATIVE = ("ейше", "ейш")


def normalize(text):
    """Lower case, ё -> е, NFC, hyphens / slashes / punctuation -> spaces, collapsed spaces. Never raises."""
    if not isinstance(text, str):
        return ""
    t = unicodedata.normalize("NFC", text).lower().replace("ё", "е")
    t = re.sub(r"[\-‐‑‒–—/\\_+&,;:!?()\[\]{}\"'«»“”’`#№*]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def tokens(text):
    """Words of normalize(text) (Cyrillic, Latin, digits; '3/4' -> '3', '4')."""
    return _WORD_RE.findall(normalize(text))


def _regions(word):
    rv = next((i + 1 for i, ch in enumerate(word) if ch in VOWELS), len(word))
    r1 = len(word)
    for i in range(1, len(word)):
        if word[i] not in VOWELS and word[i - 1] in VOWELS:
            r1 = i + 1
            break
    r2 = len(word)
    for i in range(r1 + 1, len(word)):
        if word[i] not in VOWELS and word[i - 1] in VOWELS:
            r2 = i + 1
            break
    return rv, r2


def _strip(word, rv, endings, need_a_ya=False):
    """word without the longest ending found inside RV (group-1 endings need а/я before them, which stays)."""
    for e in sorted(endings, key=len, reverse=True):
        if word.endswith(e) and len(word) - len(e) >= rv:
            if need_a_ya:
                pos = len(word) - len(e)
                if pos - 1 < rv or word[pos - 1] not in "ая":
                    continue
            return word[: len(word) - len(e)], True
    return word, False


def stem(word):
    """Snowball Russian stem of one lower-case word (ё already е). Words with no Cyrillic are returned as is."""
    if not word or not re.search("[а-я]", word):
        return word
    rv, r2 = _regions(word)
    # step 1
    w, done = _strip(word, rv, _PERFECTIVE_GERUND_1, True)
    if not done:
        w, done = _strip(word, rv, _PERFECTIVE_GERUND_2)
    if not done:
        w, _ = _strip(word, rv, _REFLEXIVE)
        w2, adj = _strip(w, rv, _ADJECTIVE)
        if adj:
            w3, part = _strip(w2, rv, _PARTICIPLE_1, True)
            if not part:
                w3, part = _strip(w2, rv, _PARTICIPLE_2)
            w = w3
        else:
            w2, verb = _strip(w, rv, _VERB_1, True)
            if not verb:
                w2, verb = _strip(w, rv, _VERB_2)
            if verb:
                w = w2
            else:
                w, _ = _strip(w, rv, _NOUN)
    # step 2
    if w.endswith("и") and len(w) - 1 >= rv:
        w = w[:-1]
    # step 3
    for e in _DERIVATIONAL:
        if w.endswith(e) and len(w) - len(e) >= r2:
            w = w[: -len(e)]
            break
    # step 4
    if w.endswith("нн") and len(w) - 2 >= rv:
        w = w[:-1]
    else:
        for e in _SUPERLATIVE:
            if w.endswith(e) and len(w) - len(e) >= rv:
                w = w[: -len(e)]
                if w.endswith("нн"):
                    w = w[:-1]
                break
        else:
            if w.endswith("ь") and len(w) - 1 >= rv:
                w = w[:-1]
    return w


def stems(text):
    """Stems of every word of `text`, in order."""
    return [stem(t) for t in tokens(text)]


def stem_key(text, drop=()):
    """Order-free key of a phrase (sorted stems, `drop` stems removed): equal keys = same words in any order."""
    return " ".join(sorted(s for s in stems(text) if s not in drop))
