"""Task #431: the app's accent palette, the shared card title and the ttk accent styles."""
import importlib.machinery
import importlib.util
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_app():
    path = os.path.join(ROOT, "planner_ui.pyw")
    loader = importlib.machinery.SourceFileLoader("planner_ui_palette", path)
    spec = importlib.util.spec_from_loader("planner_ui_palette", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ui = _load_app()


def _lum(hex_color):
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def _contrast(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_palette_constants_and_contrast():
    assert ui.OZON_BLUE == "#005bff"
    assert set(ui.BRAND_COLORS) == {"M&S", "H&M", "Other", "Oysho"}
    assert ui.ON_ACCENT == "#ffffff"
    assert _contrast(ui.ON_ACCENT, ui.OZON_BLUE) >= 4.5      # heading / selected tab text
    assert _contrast(ui.ACCENT, ui.BG) >= 4.5                # tab titles on the dark background
    assert _contrast(ui.FG, ui.ACCENT_SOFT) >= 4.5           # card title strips
    for color in ui.BRAND_COLORS.values():
        assert _contrast(color, ui.CARD) >= 4.5


def test_kpi_value_color():
    assert ui.kpi_value_color({"key": "offers", "share": "100.0%"}) == ui.ACCENT
    assert ui.kpi_value_color({"key": "for_sale", "share": "40.0%"}) == ui.ACCENT
    assert ui.kpi_value_color({"key": "stock_up_to_date", "share": "95.0%"}) == ui.STATUS["good"]
    assert ui.kpi_value_color({"key": "price_up_to_date", "share": "75.0%"}) == ui.STATUS["warning"]
    assert ui.kpi_value_color({"key": "price_up_to_date", "share": "10.0%"}) == ui.STATUS["critical"]
    assert ui.kpi_value_color({"key": "price_up_to_date", "share": "—"}) == ui.MUTED
    assert ui.kpi_value_color(None) == ui.MUTED


def test_brand_tag_and_task_bar():
    assert ui.brand_tag("M&S") == ("brand_M&S",)
    assert ui.brand_tag("Total") == ()
    assert ui.brand_tag(None) == ()
    assert ui.task_title_bar("OzonSales_DailyStockUpdate") == ui.BRAND_COLORS["M&S"]
    assert ui.task_title_bar("ozonsales_hmrollingstock") == ui.BRAND_COLORS["H&M"]
    assert ui.task_title_bar("OzonSales_DailyPriceUpdate") == ui.ACCENT
    assert ui.task_title_bar(None) == ui.ACCENT


def test_card_title_and_accent_styles_in_real_tk():
    tkinter = pytest.importorskip("tkinter")
    from tkinter import ttk
    try:
        root = tkinter.Tk()
    except tkinter.TclError:
        pytest.skip("no display")
    try:
        class H(ui._WidgetHelpers):
            pass
        h = H()
        h.tk, h.ttk, h.dpi = tkinter, ttk, 1.0
        card = tkinter.Frame(root, bg=ui.CARD)
        card.pack()
        lbl = h.card_title(card, "Brands")
        assert card.winfo_children()[0] is lbl
        assert lbl.cget("text") == "Brands"
        assert lbl.cget("bg") == ui.ACCENT_SOFT
        assert "bold" in str(lbl.cget("font"))

        head = tkinter.Frame(root, bg=ui.BG)
        head.pack(fill="x")
        title = h.tab_title(head, "Overview")
        assert title.cget("fg") == ui.ACCENT
        assert str(ui.TAB_TITLE_SIZE) in str(title.cget("font"))

        app = ui.OzonSalesApp.__new__(ui.OzonSalesApp)
        app.tk, app.ttk, app.dpi, app.root = tkinter, ttk, 1.0, root
        app._style()
        s = ttk.Style(root)
        assert s.lookup("Treeview.Heading", "background") == ui.OZON_BLUE
        assert s.lookup("Treeview.Heading", "foreground") == ui.ON_ACCENT
        assert s.lookup("TNotebook.Tab", "background", ["selected"]) == ui.OZON_BLUE
        assert s.lookup("TNotebook.Tab", "foreground", ["selected"]) == ui.ON_ACCENT
    finally:
        root.destroy()
