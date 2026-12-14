"""
Stock urgency rule (owner, 2026-12-14, task #394): after every stock check a product's stock on Ozon is
only 0, 1 or 2, so buyers see "only 1-2 left" instead of a large count.

    source has 2 or more   -> 2   (STOCK_CAP)
    source has 1           -> 1
    sold out / gone / 0    -> 0

Used wherever a daily job decides the stock it pushes, so the run history and the app's examples show
the value really pushed:
  - refresh_live_stock.main()            (M&S, 01:00): the M&S page count, capped before routing;
  - refresh_hm_stock.STOCK_IN = STOCK_CAP (H&M, 02:00): in stock 2, few left 1, sold out 0;
  - hm_catalog.STOCK_BY_CODE             (new H&M offers, 03:00): H&M stock code 2 -> 2, 1 -> 1, 0 -> 0;
  - update_stocks.push_stock_updates_for (new M&S offers, 03:00; legacy update_stocks / check_todays_stock);
  - warehouse_routing.build_routed_stock_updates(): the last guard for every stock push.

Pure, stdlib only, no network; nothing here raises.
"""
import math

STOCK_CAP = 2                  # the highest stock any product shows on Ozon
LEVEL_KEYS = ("0", "1", "2")   # stock_levels keys in the run-history lines


def _number(value):
    """value as a float, or None for None / bool / NaN / text that isn't a number. Never raises."""
    try:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, int):
            return float(min(max(value, -1), STOCK_CAP + 1))   # huge ints can't overflow float()
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return None
        number = float(value)
    except Exception:
        return None
    if math.isnan(number):
        return None
    return number


def urgency_stock(value):
    """The stock to push for a source stock value: >= 2 -> 2, from 1 up to 2 -> 1, everything else
    (0, negative, None, NaN, bool, text that isn't a number) -> 0. Numeric text is read ("3" -> 2).
    Always an int; never raises."""
    number = _number(value)
    if number is None:
        return 0
    if number >= STOCK_CAP:
        return STOCK_CAP
    if number >= 1:
        return 1
    return 0


def cap_stock_map(offer_id_to_stock):
    """{offer_id: source stock} -> ({offer_id: urgency_stock(stock)}, capped), capped = the offers whose
    numeric source stock was above STOCK_CAP (set to STOCK_CAP). Anything that isn't a mapping gives
    ({}, 0). Never raises."""
    capped_map, capped = {}, 0
    try:
        for oid, value in offer_id_to_stock.items():
            number = _number(value)
            if number is not None and number > STOCK_CAP:
                capped += 1
            capped_map[oid] = urgency_stock(value)
    except Exception:
        return {}, 0
    return capped_map, capped


def level_counts(values):
    """How many values land on each level after urgency_stock(): {"0": a, "1": b, "2": c}, always all
    three keys. A mapping counts its values. Never raises."""
    counts = {k: 0 for k in LEVEL_KEYS}
    try:
        if isinstance(values, dict):
            values = values.values()
        for value in values or ():
            counts[str(urgency_stock(value))] += 1
    except Exception:
        pass
    return counts


def max_stock(rows):
    """The largest stock in the routed /v2/products/stocks payload rows ({"offer_id", "stock",
    "warehouse_id"}); 0 when there are none. A mapping counts its values (a row or a plain stock each),
    a value that isn't a number is left out. The real number sent, NOT capped here: the stock-levels
    health check reads it. Never raises."""
    best = 0
    try:
        if isinstance(rows, dict):
            rows = rows.values()
        for row in rows or ():
            value = row.get("stock") if isinstance(row, dict) else row
            if value is None or isinstance(value, bool):
                continue
            try:
                number = float(value)
            except Exception:
                continue
            if math.isnan(number) or math.isinf(number):
                continue
            best = max(best, int(number))
    except Exception:
        pass
    return best


def levels_line(levels, capped=None):
    """One log line, e.g. "Stock levels (at most 2, task #394): 2 -> 5 offer(s), 1 -> 3, 0 -> 7; 4
    offer(s) with more than 2 at the source set to 2." The capped part only when `capped` is given.
    Never raises."""
    try:
        levels = levels if isinstance(levels, dict) else {}
        line = (f"Stock levels (at most {STOCK_CAP}, task #394): {STOCK_CAP} -> {levels.get('2', 0)} offer(s), "
                f"1 -> {levels.get('1', 0)}, 0 -> {levels.get('0', 0)}")
        if capped is not None:
            line += f"; {capped} offer(s) with more than {STOCK_CAP} at the source set to {STOCK_CAP}"
        return line + "."
    except Exception:
        return f"Stock levels (at most {STOCK_CAP}, task #394)."
