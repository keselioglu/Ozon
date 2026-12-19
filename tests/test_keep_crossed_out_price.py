"""Task #432: every /v3/product/import item built from a live price read re-sends Ozon's crossed-out price
(Ozon sets it to 0 when the item leaves old_price out: 45 offers on 2026-12-19), and the price-push lock
(price_push_lock.py) that keeps a content group's price read away from the price job's push."""
import json
import os
import time

import pytest

import content_media as cm
import fix_product_errors as fpe
import price_push_lock as ppl

RECORD = {"offer_id": "MS-T1-BLACK-40", "name": "Платье", "description_category_id": 200000933, "type_id": 1,
          "attributes": [{"id": 4191, "values": [{"value": "текст"}]}, {"id": 8292, "values": [{"value": "mands-T1"}]}],
          "images": ["https://x/1.jpg"], "primary_image": "https://x/1.jpg", "weight": 100, "weight_unit": "g",
          "depth": 1, "width": 1, "height": 1, "dimension_unit": "mm"}


def _prices_api(entries):
    def call(path, payload=None):
        assert path == "/v5/product/info/prices"
        return {"items": [{"offer_id": o, "price": p} for o, p in entries.items()]}
    return call


def test_fetch_prices_keeps_old_price_only_when_above_the_price():
    entries = {
        "A": {"price": "150.5", "old_price": "418.81", "currency_code": "USD", "vat": "0"},
        "B": {"price": "150.5", "old_price": "0", "currency_code": "USD", "vat": "0"},
        "C": {"price": "150.5", "old_price": "150.5", "currency_code": "USD", "vat": "0"},
        "D": {"price": "150.5", "old_price": "100", "currency_code": "USD", "vat": "0"},
        "E": {"price": "150.5", "currency_code": "USD", "vat": "0"},
        "F": {"price": "150.5", "old_price": "abc", "currency_code": "USD", "vat": "0"},
        "G": {"price": "150.5", "old_price": None, "currency_code": "USD", "vat": "0"},
    }
    got = cm.fetch_prices(list(entries), api_call=_prices_api(entries))
    assert got["A"] == {"price": "150.5", "currency_code": "USD", "vat": "0", "old_price": "418.81"}
    for o in "BCDEFG":
        assert "old_price" not in got[o], o


def test_build_merged_import_item_sends_old_price_as_string_or_leaves_it_out():
    item = cm.build_merged_import_item(RECORD, {"price": "150.5", "currency_code": "USD", "vat": "0",
                                                "old_price": 418.81})
    assert item["old_price"] == "418.81" and item["price"] == "150.5"
    item = cm.build_merged_import_item(RECORD, {"price": "150.5", "currency_code": "USD", "vat": "0"})
    assert "old_price" not in item


def test_fix_product_errors_build_item_sends_old_price_or_leaves_it_out():
    item = fpe.build_item(RECORD, {"price": "150.5", "currency_code": "USD", "vat": "0", "old_price": "418.81"})
    assert item["old_price"] == "418.81"
    assert "old_price" not in fpe.build_item(RECORD, {"price": "150.5", "currency_code": "USD", "vat": "0"})
    assert "old_price" not in fpe.build_item(RECORD, {"price": "150.5", "currency_code": "USD", "vat": "0",
                                                      "old_price": ""})


def test_push_hashtag_fixes_item_keeps_old_price():
    phf = pytest.importorskip("push_hashtag_fixes")
    item = phf.build_corrected_item(RECORD, "#a", "описание",
                                    {"price": "150.5", "currency_code": "USD", "vat": "0", "old_price": "418.81"})
    assert item["old_price"] == "418.81"
    assert "old_price" not in phf.build_corrected_item(RECORD, "#a", "описание",
                                                       {"price": "150.5", "currency_code": "USD", "vat": "0"})


def test_lookalike_merge_item_still_changes_only_8292():
    import lookalike_merge as lm
    price = {"price": "150.5", "currency_code": "USD", "vat": "0", "old_price": "418.81"}
    item = lm.build_merge_item(RECORD, price, "mands-T2")
    assert item["old_price"] == "418.81"
    assert lm.only_merge_differs(fpe.build_item(RECORD, price), item)


def test_no_import_builder_drops_a_live_old_price():
    """grep-style guard: each /v3/product/import item builder in these files handles old_price."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ("content_media.py", "fix_product_errors.py", "push_hashtag_fixes.py"):
        src = open(os.path.join(here, name), encoding="utf-8").read()
        assert '"vat"' in src and 'item["old_price"]' in src, name


# --- the lock ----------------------------------------------------------------------------------------------

def _hold_by_other(started_ts=None, pid=999999):
    with open(ppl.LOCK_FILE, "w", encoding="utf-8") as f:
        json.dump({"pid": pid, "name": "daily_price_update", "started": "2026-12-19T07:24:00",
                   "started_ts": time.time() if started_ts is None else started_ts}, f)


class Clock:
    def __init__(self):
        self.t = time.time()
        self.slept = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s
        self.slept += s


def test_hold_waits_while_a_live_pid_holds_it_then_takes_it():
    _hold_by_other()
    c, lines = Clock(), []

    def sleep(s):
        c.sleep(s)
        if c.slept >= 60:
            os.remove(ppl.LOCK_FILE)
    got, info = ppl.hold_for_prices("improve_content", 2700, sleep=sleep, clock=c, alive=lambda pid: True,
                                    log=lines.append, waiting_text=lambda i: f"waiting (since {ppl._since(i)})")
    assert (got, info) == (True, None) and lines == ["waiting (since 07:24)"]
    assert json.load(open(ppl.LOCK_FILE, encoding="utf-8"))["pid"] == os.getpid()
    ppl.release()
    assert not os.path.exists(ppl.LOCK_FILE)


def test_hold_times_out_and_leaves_the_other_lock():
    _hold_by_other()
    c, lines = Clock(), []
    got, info = ppl.hold_for_prices("improve_content", 2700, sleep=c.sleep, clock=c, alive=lambda pid: True,
                                    log=lines.append)
    assert got is False and info["name"] == "daily_price_update"
    assert 2700 <= c.slept < 2700 + ppl.POLL_S
    assert len(lines) == 9             # one line every 5 min (0, 5, ..., 40), then the timeout
    ppl.release()                      # not ours: kept
    assert os.path.exists(ppl.LOCK_FILE)


def test_stale_lock_is_taken_over():
    _hold_by_other()
    lines = []
    got, _ = ppl.hold_for_prices("daily_price_update", 600, alive=lambda pid: False, log=lines.append)
    assert got and lines[0].startswith("Price push lock: taking over a stale lock")
    _hold_by_other(started_ts=time.time() - 4 * 3600)
    ppl.release()  # not ours
    got, _ = ppl.hold_for_prices("x", 0, alive=lambda pid: True, log=lines.append)
    assert got  # older than 3 h: stale even with a live pid


def test_take_price_push_lock_pushes_anyway_line(capsys, monkeypatch):
    import sys
    import types
    if "set_margin_floor_prices" not in sys.modules:
        try:
            import set_margin_floor_prices  # noqa: F401
        except ImportError:
            stub = types.ModuleType("set_margin_floor_prices")
            stub.fetch_all_prices = lambda: []
            monkeypatch.setitem(sys.modules, "set_margin_floor_prices", stub)
    import daily_price_update as dpu
    _hold_by_other()
    c = Clock()
    assert dpu.take_price_push_lock(sleep=c.sleep, clock=c, alive=lambda pid: True) is False
    out = capsys.readouterr().out
    assert "Price push lock held by daily_price_update (pid 999999, since 07:24) for 10 min - pushing anyway" in out
    assert 600 <= c.slept < 600 + ppl.POLL_S
