"""Task #465: Ozon dictionaries loaded in one test never leak into the next (conftest resets ozon_mapping's
in-process caches), and the Oysho tab data reads them through ozon_mapping.DICT_CACHE_FILE in the code folder."""
import builtins
import json
from pathlib import Path

import ozon_mapping
import oysho_rules

CODE_DIR = Path(oysho_rules.__file__).resolve().parent


def test_a_test_may_fill_the_dictionary_caches():
    ozon_mapping._size_dict_cache = {"42": 1}
    ozon_mapping._color_dict_cache = {"белый": 2}
    ozon_mapping._type_size_dict_cache[93065] = {"75B": 3}
    ozon_mapping._OFFLINE = True
    assert ozon_mapping._size_dict_cache


def test_the_next_test_starts_with_empty_caches():
    # runs after the test above (same file, file order): its caches must be gone
    assert ozon_mapping._size_dict_cache is None
    assert ozon_mapping._color_dict_cache is None
    assert ozon_mapping._type_size_dict_cache == {}
    assert ozon_mapping._OFFLINE is False


def test_oysho_tab_data_reads_the_dictionaries_through_dict_cache_file(monkeypatch, tmp_path):
    cache = tmp_path / "dicts" / "ozon_dictionaries.json"
    cache.parent.mkdir()
    cache.write_text(json.dumps({"version": 1, "sizes": {"42": 1}, "colours": {"белый": 2}}), encoding="utf-8")
    monkeypatch.setattr(ozon_mapping, "DICT_CACHE_FILE", str(cache))
    live = str(CODE_DIR / "ozon_dictionaries.json")
    opened = []
    real_open = builtins.open

    def spy(file, *a, **k):
        opened.append(str(file))
        return real_open(file, *a, **k)
    monkeypatch.setattr(builtins, "open", spy)
    out = oysho_rules.tab_data(CODE_DIR)
    assert out["dictionaries"] is True
    assert str(cache) in opened
    assert all(Path(f).resolve() != Path(live).resolve() for f in opened if f.endswith("ozon_dictionaries.json"))


def test_another_folder_still_reads_its_own_file(tmp_path):
    assert oysho_rules.dictionaries_file(tmp_path, ozon_mapping) == str(tmp_path / "ozon_dictionaries.json")
