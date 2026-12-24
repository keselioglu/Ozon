"""Keep the Claude client importable when Windows blocks the jiter DLL (task #470).

Since 2026-12-24 08:47 Windows Smart App Control blocks site-packages\\jiter\\jiter.cp314-win_amd64.pyd
("DLL load failed while importing jiter: An Application Control policy has blocked this file"). The anthropic
SDK imports jiter when it is imported (anthropic.lib.streaming), so every `import anthropic` failed: the unit
tests (8 collection errors) and the 07:30 content job (20 descriptions not written) broke.

jiter is only used by the SDK to parse partial JSON while STREAMING tool input; this repo never streams (only
messages.create). So, when the real jiter can't be imported, ensure() registers a small pure-Python stand-in
module named "jiter" (from_json via json.loads, with a best-effort close of incomplete JSON for partial_mode,
cache_clear, cache_usage, LosslessFloat) in sys.modules before anthropic is imported. With a working jiter the
real module is kept and nothing changes.

Import this module before `import anthropic` (stdlib only, never raises at import):
    import jiter_fallback  # noqa: F401

`python jiter_fallback.py --check` (health check claude-client-import) prints `jiter: real` or `jiter: fallback
(<reason>)`, then `anthropic <version> imports OK`; exit 0, or exit 1 when anthropic still can't be imported.
"""
import decimal
import json
import sys
import types

ACTIVE = False   # True when the stand-in is in use
REASON = None    # the real jiter's import error, one line


def _one_line(exc):
    return " ".join(f"{type(exc).__name__}: {exc}".split())[:300]


def _close_partial(text, keep_last_string=True):
    """Best-effort completion of truncated JSON: drop a dangling key / colon / comma, close the open string,
    arrays and objects. Returns the completed text (may still be invalid)."""
    stack = []
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            stack.append(ch)
        elif ch in "]}":
            if stack:
                stack.pop()
    out = text
    if in_str:
        if esc:
            out = out[:-1]
        if keep_last_string:
            out += '"'
        else:
            # discard the unfinished string
            idx = out.rfind('"')
            out = out[:idx] if idx >= 0 else out
    out = out.rstrip()
    # an unfinished literal (tru / nul / 12.) or dangling separators
    for _ in range(4):
        stripped = out.rstrip()
        if stripped.endswith(","):
            out = stripped[:-1]
            continue
        if stripped.endswith(":"):
            # drop the key too
            body = stripped[:-1].rstrip()
            if body.endswith('"'):
                start = body.rfind('"', 0, len(body) - 1)
                out = body[:start] if start >= 0 else body
            else:
                out = body
            continue
        if stack and stack[-1] == "{" and stripped.endswith('"'):
            # a key without a value: '{"a": 1, "b"'
            start = stripped.rfind('"', 0, len(stripped) - 1)
            before = stripped[:start].rstrip() if start >= 0 else ""
            if before.endswith(",") or before.endswith("{"):
                out = before
                continue
        break
    for opener in reversed(stack):
        out += "}" if opener == "{" else "]"
    return out


class LosslessFloat:
    """Stand-in for jiter.LosslessFloat: holds the JSON bytes of a float."""

    def __init__(self, json_float):
        self._raw = bytes(json_float) if not isinstance(json_float, str) else json_float.encode("utf-8")

    def as_decimal(self):
        return decimal.Decimal(self._raw.decode("utf-8"))

    def __float__(self):
        return float(self._raw.decode("utf-8"))

    def __bytes__(self):
        return self._raw

    def __repr__(self):
        return f"LosslessFloat({self._raw.decode('utf-8')})"


def from_json(json_data, /, *, allow_inf_nan=True, cache_mode="all", partial_mode=False,
              catch_duplicate_keys=False, float_mode="float"):
    """Pure-Python stand-in for jiter.from_json. Raises ValueError on JSON it can't parse."""
    if isinstance(json_data, (bytes, bytearray, memoryview)):
        text = bytes(json_data).decode("utf-8")
    else:
        text = str(json_data)
    kwargs = {}
    if float_mode == "decimal":
        kwargs["parse_float"] = decimal.Decimal
    elif float_mode == "lossless-float":
        kwargs["parse_float"] = lambda s: LosslessFloat(s.encode("utf-8"))
    if not allow_inf_nan:
        def _no_const(name):
            raise ValueError(f"{name} not allowed")
        kwargs["parse_constant"] = _no_const
    if catch_duplicate_keys:
        def _pairs(pairs):
            seen = {}
            for k, v in pairs:
                if k in seen:
                    raise ValueError(f'Detected duplicate key "{k}"')
                seen[k] = v
            return seen
        kwargs["object_pairs_hook"] = _pairs
    try:
        return json.loads(text, **kwargs)
    except json.JSONDecodeError as exc:
        if not partial_mode or partial_mode == "off":
            raise ValueError(str(exc)) from None
        if not text.strip():
            raise ValueError("EOF while parsing a value") from None
    keep = partial_mode == "trailing-strings"
    try:
        return json.loads(_close_partial(text, keep_last_string=keep), **kwargs)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError(str(exc)) from None


def cache_clear():
    return None


def cache_usage():
    return 0


def _stand_in():
    mod = types.ModuleType("jiter")
    mod.__doc__ = "Pure-Python stand-in for jiter (jiter_fallback.py, task #470)."
    mod.from_json = from_json
    mod.cache_clear = cache_clear
    mod.cache_usage = cache_usage
    mod.LosslessFloat = LosslessFloat
    mod.__all__ = ["from_json", "cache_clear", "cache_usage", "LosslessFloat"]
    mod.JITER_FALLBACK = True
    return mod


def ensure():
    """Make `import jiter` work: the real module when it loads, else the stand-in. Never raises."""
    global ACTIVE, REASON
    try:
        existing = sys.modules.get("jiter")
        if existing is not None:
            ACTIVE = bool(getattr(existing, "JITER_FALLBACK", False))
            return ACTIVE
        sys.modules.pop("jiter", None)   # a None entry blocks imports
        try:
            import jiter  # noqa: F401
            ACTIVE = False
            REASON = None
            return False
        except (ImportError, OSError) as exc:
            sys.modules.pop("jiter", None)
            sys.modules.pop("jiter.jiter", None)
            REASON = _one_line(exc)
            sys.modules["jiter"] = _stand_in()
            ACTIVE = True
            return True
    except Exception as exc:   # never raise at import
        REASON = _one_line(exc)
        return ACTIVE


ensure()


def check(out=print):
    ensure()
    out(f"jiter: fallback ({REASON})" if ACTIVE else "jiter: real")
    try:
        import anthropic
        anthropic.Anthropic(api_key="test-not-used")   # builds the client, no network call
    except Exception as exc:
        out(f"PROBLEM: anthropic does not import: {_one_line(exc)}")
        return 1
    out(f"anthropic {getattr(anthropic, '__version__', '?')} imports OK")
    return 0


if __name__ == "__main__":
    sys.exit(check())
