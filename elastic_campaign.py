"""
Elastic Boosting campaign price rule (owner 2026-12-15), used by the 05:00 price job (daily_price_update.py).

Ozon's unified price logic (October 2026): a product has ONE price. In the Elastic Boosting campaign a
product takes part while that price is at or below the campaign's shallow price (15% boost); the lower the
price, the bigger the boost, up to 55% at the deep price. Ozon works the deep / shallow prices out from its own
reference, not from our price (2026-12-15: one article's sizes priced 80.00 and 88.89 had the same deep 98.34).

Owner's rule, per offer (cost = today's cost in USD, limit = cost / 0.48):
    deep price (55% boost) > 2.3 x cost             -> campaign price = deep price
    else shallow price (15% boost) > limit          -> campaign price = shallow price
    else                                            -> no campaign price (not entered)
    campaign price above the offer's own (ladder) price -> its own price (owner: "use own price")
So the price the job pushes = min(ladder price, campaign price); never below the limit.

Ozon methods (2026-12-15, the v1 activate is "blocked due to unified price logic"):
    POST /v2/actions/products, /v2/actions/candidates  {action_id, limit <= 100, last_id}  -> {products, total,
         last_id}; money fields are {"amount": "91.81", "currency": "USD"}
    POST /v1/actions/products/update  {action_id, products: [{product_id, action_price: {amount, currency}}]}
         (<= 1000 a call; no stock for this campaign type) -> {active_product_ids, deactivated_product_ids,
         rejected: [{product_id, reason}], warnings}; "Product update has no changes" = already at that price.
"""
from enroll_campaigns import list_active_campaigns   # GET /v1/actions (still served)

ELASTIC_TYPE = "ELASTIC_BOOSTING"
DEEP_MULTIPLE = 2.3
FLOOR_RATIO = 0.48
PAGE = 100            # /v2/actions/products and /candidates: limit must be in (0, 100]
UPDATE_BATCH = 100
NO_CHANGE = "no changes"
EPS = 0.005
PAUSE_S = 0.25        # between calls: Ozon answers 429 "request rate limit per second" on fast paging

KINDS = ("deep", "shallow", "own", "none", "not_eligible")


def _pause():
    if PAUSE_S:
        import time
        time.sleep(PAUSE_S)


def amount(v):
    """A v2 money object {"amount": "91.81"} or a plain number -> float, or None. Pure."""
    if isinstance(v, dict):
        v = v.get("amount")
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def pick_campaign(campaigns):
    """The Elastic Boosting campaign with the most participating products, or None. Pure."""
    el = [c for c in campaigns or [] if c.get("action_type") == ELASTIC_TYPE]
    if not el:
        return None
    return max(el, key=lambda c: (int(c.get("participating_products_count") or 0), -int(c.get("id") or 0)))


def _page_all(call, path, action_id):
    """Every product of one v2 list, paged by last_id; checks the count against `total`."""
    rows, last_id, total = [], "", None
    for _ in range(10_000):
        body = {"action_id": action_id, "limit": PAGE}
        if last_id:
            body["last_id"] = last_id
        r = call(path, body)
        _pause()
        if total is None:
            total = int(r.get("total") or 0)
        batch = r.get("products") or []
        rows.extend(batch)
        last_id = r.get("last_id") or ""
        if not batch or not last_id:
            break
    ids = {p.get("id") for p in rows}
    return rows, total, len(ids)


def read_campaign(call, action_id, attempts=2):
    """product_id -> {enrolled, deep, shallow, action_price, boost, quarantined} for every product enrolled in
    or a candidate for the campaign. Raises RuntimeError when a list comes back shorter than its `total` on
    every attempt, so the price job pushes nothing on an incomplete read."""
    last = None
    for _ in range(attempts):
        enrolled, t_e, n_e = _page_all(call, "/v2/actions/products", action_id)
        cands, t_c, n_c = _page_all(call, "/v2/actions/candidates", action_id)
        if n_e >= t_e and n_c >= t_c:
            break
        last = f"read {n_e:,} of {t_e:,} enrolled and {n_c:,} of {t_c:,} candidate products"
    else:
        raise RuntimeError(f"Elastic Boosting campaign {action_id}: incomplete list ({last})")
    out = {}
    for is_in, rows in ((False, cands), (True, enrolled)):      # enrolled wins if a product is in both
        for p in rows:
            pid = p.get("id")
            if pid is None:
                continue
            out[pid] = {"enrolled": is_in, "deep": amount(p.get("price_max_elastic")),
                        "shallow": amount(p.get("price_min_elastic")),
                        "action_price": amount(p.get("action_price")), "boost": p.get("current_boost"),
                        "quarantined": bool(p.get("is_quarantined"))}
    return out


def load(call):
    """(campaign dict, product_id -> record) or (None, {}) when there is no Elastic Boosting campaign."""
    camp = pick_campaign(list_active_campaigns())
    if not camp:
        return None, {}
    return camp, read_campaign(call, camp["id"])


def rule(deep, shallow, cost_usd, limit):
    """('deep' | 'shallow', campaign price) or ('none', None). Pure."""
    if deep and cost_usd and deep > DEEP_MULTIPLE * cost_usd + EPS:
        return "deep", round(deep, 2)
    if shallow and limit and shallow > limit + EPS:
        return "shallow", round(shallow, 2)
    return "none", None


def final_price(ladder_price, rec, cost_usd, limit):
    """(kind, price to push, campaign price or None). kind in KINDS:
      deep / shallow: the campaign price is below the ladder price and is pushed;
      own: the campaign price is at or above the ladder price -> the ladder price, entered in the campaign;
      none: the rule gives no campaign price -> ladder price, not entered;
      not_eligible: not in the campaign's lists -> ladder price.
    Never below the limit. Pure."""
    if not rec:
        return "not_eligible", round(ladder_price, 2), None
    kind, target = rule(rec.get("deep"), rec.get("shallow"), cost_usd, limit)
    if target is None:
        return "none", round(ladder_price, 2), None
    if target >= ladder_price - EPS:
        return "own", round(ladder_price, 2), round(ladder_price, 2)
    price = round(max(target, limit), 2)
    return kind, price, price


def push(call, action_id, items, log=print):
    """items: [(product_id, price)]. Sets each product's campaign price (= its one Ozon price) and enters it.
    Returns {sent, active, deactivated, no_change, rejected: {product_id: reason}, deactivated_ids: [...]}. A batch that raises is
    retried 3 times, then counted as rejected with the error (the run goes on)."""
    import time
    res = {"sent": 0, "active": 0, "deactivated": 0, "no_change": 0, "rejected": {}, "deactivated_ids": []}
    for i in range(0, len(items), UPDATE_BATCH):
        batch = items[i:i + UPDATE_BATCH]
        body = {"action_id": action_id,
                "products": [{"product_id": pid, "action_price": {"amount": f"{price:.2f}", "currency": "USD"}}
                             for pid, price in batch]}
        r = None
        for attempt in range(3):
            try:
                r = call("/v1/actions/products/update", body)
                _pause()
                break
            except RuntimeError as e:
                if attempt == 2:
                    for pid, _ in batch:
                        res["rejected"][pid] = f"error: {e}"[:200]
                    log(f"  ! campaign batch {i // UPDATE_BATCH + 1} failed 3 times: {e}")
                else:
                    time.sleep(10)
        res["sent"] += len(batch)
        if r is None:
            continue
        res["active"] += len(r.get("active_product_ids") or [])
        res["deactivated"] += len(r.get("deactivated_product_ids") or [])
        res["deactivated_ids"] += [int(x) for x in r.get("deactivated_product_ids") or [] if str(x).isdigit()]
        for rj in r.get("rejected") or []:
            reason = str(rj.get("reason") or "")
            try:
                rj["product_id"] = int(rj.get("product_id"))
            except (TypeError, ValueError):
                pass
            if NO_CHANGE in reason.lower():
                res["no_change"] += 1
            else:
                res["rejected"][rj.get("product_id")] = reason[:200]
    return res
