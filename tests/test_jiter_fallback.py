"""Task #470: the Claude client stays importable when Windows blocks the jiter DLL."""
import builtins
import importlib
import sys

import pytest

import jiter_fallback as jf


def test_from_json_full_bytes_and_str():
    assert jf.from_json(b'{"a": [1, 2.5, "x"], "b": null}') == {"a": [1, 2.5, "x"], "b": None}
    assert jf.from_json('[true, false]') == [True, False]


def test_from_json_partial_trailing_strings():
    assert jf.from_json(b'{"a": "hel', partial_mode="trailing-strings") == {"a": "hel"}
    assert jf.from_json(b'{"a": [1, 2', partial_mode="trailing-strings") == {"a": [1, 2]}
    assert jf.from_json(b'{"a": 1, "b": ', partial_mode="trailing-strings") == {"a": 1}
    assert jf.from_json(b'{"a": 1, "b"', partial_mode="trailing-strings") == {"a": 1}
    assert jf.from_json(b'{"a": 1,', partial_mode="trailing-strings") == {"a": 1}


def test_from_json_partial_on_drops_last_string():
    assert jf.from_json(b'{"a": 1, "b": "hel', partial_mode="on") == {"a": 1}


def test_from_json_invalid_raises_value_error():
    with pytest.raises(ValueError):
        jf.from_json(b'{"a": }')
    with pytest.raises(ValueError):
        jf.from_json(b'{"a": "hel')   # incomplete without partial_mode


def test_float_modes_and_helpers():
    import decimal
    assert jf.from_json(b'1.5', float_mode="decimal") == decimal.Decimal("1.5")
    lf = jf.from_json(b'1.25', float_mode="lossless-float")
    assert float(lf) == 1.25 and bytes(lf) == b"1.25"
    assert jf.cache_usage() == 0 and jf.cache_clear() is None


def _reload_with_blocked_jiter(monkeypatch):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "jiter" or name.startswith("jiter."):
            raise ImportError("DLL load failed while importing jiter: An Application Control policy has "
                              "blocked this file.")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "jiter", raising=False)
    monkeypatch.delitem(sys.modules, "jiter.jiter", raising=False)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    return importlib.reload(jf)


def test_blocked_jiter_installs_stand_in(monkeypatch):
    saved = sys.modules.get("jiter")
    try:
        mod = _reload_with_blocked_jiter(monkeypatch)
        assert mod.ACTIVE is True
        assert "Application Control" in mod.REASON
        stand_in = sys.modules["jiter"]
        assert getattr(stand_in, "JITER_FALLBACK", False)
        assert stand_in.from_json(b'{"x": 1}') == {"x": 1}
    finally:
        monkeypatch.undo()
        if saved is not None:
            sys.modules["jiter"] = saved
        importlib.reload(jf)


def test_working_jiter_is_kept(monkeypatch):
    import types
    real = types.ModuleType("jiter")
    real.from_json = lambda *a, **k: "real"
    monkeypatch.setitem(sys.modules, "jiter", real)
    mod = importlib.reload(jf)
    assert mod.ACTIVE is False
    assert sys.modules["jiter"] is real
    monkeypatch.undo()
    importlib.reload(jf)


def test_anthropic_imports_after_ensure():
    jf.ensure()
    import anthropic
    anthropic.Anthropic(api_key="test-not-used")
    import jiter
    assert jiter.from_json(b'{"a": 1}') == {"a": 1}


def test_check_prints_status():
    lines = []
    assert jf.check(out=lines.append) == 0
    assert lines[0].startswith("jiter: ")
    assert lines[-1].startswith("anthropic ") and lines[-1].endswith("imports OK")
