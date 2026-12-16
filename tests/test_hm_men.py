import pytest

import hm_catalog as hc
import product_rules as pr


@pytest.fixture(autouse=True)
def size_dict(monkeypatch):
    """Ozon's RU size dictionary stubbed (as in test_hm_catalog.py): no Ozon call, no credentials needed."""
    sizes = {str(n): 1000 + n for n in range(32, 66, 2)}
    sizes["universal"] = 35646
    monkeypatch.setattr(hc, "_load_size_dict", lambda: sizes)


def test_men_letter_sizes_follow_the_human_table():
    assert hc.ru_size("M", men=True) == hc.ru_size("M")


def test_men_skip_small_plain_numbers():
    assert hc.ru_size("38", men=True) == (None, None, None)


def test_unset_men_category_defaults_to_never():
    assert pr.default_level("H&M/Men Trousers") == "never"
    assert pr.default_level("H&M/T-Shirt") == "medium"


def test_priority_of_uses_the_key_default():
    assert pr.priority_of({"priorities": {}}, "H&M", "Men Trousers") == "never"
    assert pr.priority_of({"priorities": {"H&M/Men T-Shirt": "medium"}}, "H&M", "Men T-Shirt") == "medium"


# --- 2026-12-15: more clothing types (ozon_mapping.EXTRA_TYPES) -------------------------------------------

def test_bra_and_one_size_sizes(monkeypatch):
    import ozon_mapping as om
    sizes = {"75B": 11, "80D": 12, "75DD": 13}
    monkeypatch.setattr(om, "load_size_dict_for", lambda t: sizes)
    monkeypatch.setattr(hc, "load_size_dict_for", lambda t: sizes)
    assert hc.ru_size("75B", type_id=om.TYPE_ID_BRA) == (11, "75B", "75B")
    assert hc.ru_size("75B") == (None, None, None)                      # a cup size only for a bra
    assert hc.ru_size("95K", type_id=om.TYPE_ID_BRA) == (None, None, None)
    assert hc.ru_size("ONESIZE", type_id=97151) == (om.RU_SIZE_UNIVERSAL_ID, "universal", "ONESIZE")
    assert hc.ru_size("ONESIZE") == (None, None, None)
    assert om.map_bra_size_to_ozon("75 (UK 34B)") == (11, "75B", None)
    assert om.map_bra_size_to_ozon("80 D (UK 36D)")[:2] == (12, "80D")
    assert om.map_bra_size_to_ozon("75 (UK 34DD)")[:2] == (13, "75DD")
    assert om.map_bra_size_to_ozon("75 (UK 34E)")[0] is None            # UK E is not EU E: skipped
    assert om.map_bra_size_to_ozon("S (UK S)")[0] is None


def test_every_new_type_has_a_label_dims_and_a_category():
    import daily_plan
    import ozon_mapping as om
    import upload_to_ozon as u
    for label, (cat, tid) in om.EXTRA_TYPES.items():
        assert daily_plan.CATEGORY_LABELS[tid] == label and om.TYPE_CATEGORY[tid] == cat and tid in u.TYPE_DIMS
        assert pr.default_level(f"M&S/{label}") == "never" and pr.default_level(f"H&M/Men {label}") == "never"
    assert pr.default_level("M&S/Dress") == "medium"


def test_names_that_must_not_become_clothing():
    import site_categories as sc
    home = sc.classify("M&S", "12 Parça Seramik Yemek Takımı", url="https://www.marksandspencer.com.tr/ev-yesil-x-1/")
    assert home["department"] == "Home" and not home["supported"]
    assert sc.classify("M&S", "Body Invisibles Şort")["label"] == "Shorts"
    assert sc.classify("M&S", "Body Losyonu")["department"] == "Beauty"
    assert sc.classify("H&M", "Takım Yeleği Slim Fit", hc.classify("Takım Yeleği Slim Fit")[1])["label"] == "Waistcoat"
    assert sc.classify("H&M", "Şort Mayo", hc.classify("Şort Mayo")[1], men=True)["label"] == "Men Swim Shorts"
    assert sc.classify("M&S", "Deri Çizme")["supported"] is False        # shoes: not yet


# --- 2026-12-15: New Product Adding texts (planner_ui) -----------------------------------------------------

def _ui():
    import importlib.machinery
    import importlib.util
    import os
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    loader = importlib.machinery.SourceFileLoader("planner_ui_texts", os.path.join(here, "planner_ui.pyw"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("planner_ui_texts", loader))
    loader.exec_module(mod)
    return mod


def test_next_run_and_planned_texts():
    from datetime import datetime
    ui = _ui()
    now = datetime(2026, 12, 15, 17, 40)
    # no scheduler info: the next 00:10 (owner 2026-12-16: the job starts at 00:10, was 03:00)
    assert ui.next_run_at(now) == datetime(2026, 12, 16, 0, 10)
    assert ui.next_run_at(datetime(2026, 12, 16, 1, 0)) == datetime(2026, 12, 17, 0, 10)
    assert ui.next_run_at(now, "16/12/2026 03:00:00") == datetime(2026, 12, 16, 3, 0)
    assert ui.next_run_at(now, "12/16/2026 3:00:00 AM") == datetime(2026, 12, 16, 3, 0)
    assert ui.next_run_at(now, "N/A") == datetime(2026, 12, 16, 0, 10)
    assert ui.next_run_label(datetime(2026, 12, 16, 3, 0), now) == "Wed 16 Dec 03:00 · in 9 h 20 min"
    assert ui.next_run_label(datetime(2026, 12, 15, 17, 52), now) == "Tue 15 Dec 17:52 · in 12 min"
    plan = {"products": [{"brand": "H&M", "offers": 6}, {"brand": "H&M", "offers": 4}, {"brand": "M&S", "offers": 5}]}
    assert ui.planned_totals_text(plan) == "15 offers · 3 products (H&M 10 · M&S 5)"
    assert ui.planned_totals_text({"products": [{"brand": "M&S", "offers": 5}]}) == "5 offers · 1 products"
    assert ui.planned_totals_text(None) == ""
    assert ui.last_run_text({"started_at": "2026-12-15T03:00:09", "state": "completed",
                             "created": {"M&S/Pajama": 81, "H&M/Top": 1500}}) == \
        "Last run Tue 15 Dec 03:00: 1,581 offers created"
    assert ui.last_run_text({}) == "" and ui.last_run_text({"started_at": "x"}) == ""
