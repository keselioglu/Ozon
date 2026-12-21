"""
Elastic Boosting campaign price rule (owner 2026-12-15; new rule 2026-12-17), used by the 05:00 price job (daily_price_update.py).

Ozon's unified price logic (October 2026): a product has ONE price. In the Elastic Boosting campaign a
product takes part while that price is at or below the campaign's shallow price (15% boost); the lower the
price, the bigger the boost, up to 55% at the deep price. Ozon works the deep / shallow prices out from its own
reference, not from our price (2026-12-15: one article's sizes priced 80.00 and 88.89 had the same deep 98.34).

Owner's rule, per offer (owner 2026-12-17, replaces the 2026-12-15 deep / shallow rule; cost = today's cost in
USD, step = the offer's ladder stage, which counts in-stock days without a sale):
    step price       = 2.4 x cost at step 0, 2.3 x cost after 7 unsold days (step 1), 2.2 x cost after 7 more
                       (step 2 and 3)                                                   ELASTIC_STEPS
    A  Ozon's 55% price (deep) above the step price   -> the step price (55% boost)       kind "step"
    B  deep between 2.2 x cost and the step price     -> the deep price (55% boost)       kind "deep"
    C  deep below 2.2 x cost                          -> 2.2 x cost (above deep: a smaller boost while it is at or
                                                         under Ozon's shallow price, else not in the campaign)
                                                                                        kind "floor"
    the Elastic price above the offer's own ladder price -> the ladder price (the campaign never raises a price;
                                                         only when cost rose since the first price)  kind "own"
    not in the campaign's lists (or no deep price)   -> the ladder price                kind "not_eligible"
Never below the limit (cost / 0.48 = 2.08 x cost, under the 2.2 x floor). The product is entered in the campaign
when the price is at or under Ozon's shallow price (the most the campaign allows); above it, it is priced but not
entered. Ozon's shallow price no longer chooses the price.

Ozon methods (2026-12-15, the v1 activate is "blocked due to unified price logic"):
    POST /v2/actions/products, /v2/actions/candidates  {action_id, limit <= 100, last_id}  -> {products, total,
         last_id}; money fields are {"amount": "91.81", "currency": "USD"}
    POST /v1/actions/products/update  {action_id, products: [{product_id, action_price: {amount, currency}}]}
         (<= 1000 a call; no stock for this campaign type) -> {active_product_ids, deactivated_product_ids,
         rejected: [{product_id, reason}], warnings}; "Product update has no changes" = already at that price.
"""
from enroll_campaigns import list_active_campaigns   # GET /v1/actions (still served)

ELASTIC_TYPE = "ELASTIC_BOOSTING"
ELASTIC_STEPS = (2.4, 2.3, 2.2)   # x cost at ladder stage 0, 1, 2 (stage 3 = the last one), owner 2026-12-17
ELASTIC_FLOOR = 2.2               # x cost: the lowest Elastic price, also when Ozon's 55% price is lower
FLOOR_RATIO = 0.48
PAGE = 100            # /v2/actions/products and /candidates: limit must be in (0, 100]
UPDATE_BATCH = 100
NO_CHANGE = "no changes"
EPS = 0.005
PAUSE_S = 0.25        # between calls: Ozon answers 429 "request rate limit per second" on fast paging

KINDS = ("step", "deep", "floor", "own", "not_eligible")
OLD_KINDS = ("shallow", "none")   # the 2026-12-15 rule's kinds: history keys kept (0 from 2026-12-17)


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


def step_multiple(stage):
    """2.4 / 2.3 / 2.2 (x cost) for ladder stage 0 / 1 / 2 and up. Pure."""
    try:
        stage = int(stage)
    except (TypeError, ValueError):
        stage = 0
    return ELASTIC_STEPS[min(max(stage, 0), len(ELASTIC_STEPS) - 1)]


def rule(deep, cost_usd, stage):
    """('step' | 'deep' | 'floor', Elastic price) or ('none', None) without a deep price or a cost. Pure.
    A: deep above the step price -> the step price; B: deep between 2.2x and the step -> deep; C: deep under
    2.2x -> 2.2x."""
    if not deep or not cost_usd:
        return "none", None
    top = round(step_multiple(stage) * cost_usd, 2)
    floor = round(ELASTIC_FLOOR * cost_usd, 2)
    if deep > top + EPS:
        return "step", top
    if deep >= floor - EPS:
        return "deep", round(deep, 2)
    return "floor", floor


def final_price(ladder_price, rec, cost_usd, limit, stage=0):
    """(kind, price to push, campaign price or None). kind in KINDS:
      step / deep / floor: the Elastic price (rule), below the ladder price, pushed;
      own: the Elastic price is at or above the ladder price -> the ladder price;
      not_eligible: not in the campaign's lists, or Ozon gives no deep price -> the ladder price.
    The campaign price (= the price, entered in the campaign) is None when the price is above Ozon's shallow
    price (the most the campaign allows; deep when Ozon gives no shallow) or the offer is not eligible.
    Never below the limit. Pure."""
    if not rec or not rec.get("deep"):
        return "not_eligible", round(ladder_price, 2), None
    kind, target = rule(rec.get("deep"), cost_usd, stage)
    if target is None:
        return "not_eligible", round(ladder_price, 2), None
    price = round(max(target, limit), 2)
    if price >= ladder_price - EPS:
        kind, price = "own", round(ladder_price, 2)
    top = rec.get("shallow") or rec.get("deep")
    return kind, price, (price if price <= top + EPS else None)


def push(call, action_id, items, log=print):
    """items: [(product_id, price)]. Sets each product's campaign price (= its one Ozon price) and enters it.
    Returns {sent, active, deactivated, no_change, rejected: {product_id: reason}, deactivated_ids: [...],
    no_change_ids: [...]}. A batch that raises is retried 3 times, then counted as rejected with the error (the run
    goes on). no_change_ids (task #447) = the products Ozon answered "no changes" for: under the unified price logic
    that is the normal answer for an enrolled product, but for one the campaign re-read showed NOT enrolled it means
    Ozon did not take it (daily_price_update.campaign_followup -> not_taken)."""
    import time
    res = {"sent": 0, "active": 0, "deactivated": 0, "no_change": 0, "rejected": {}, "deactivated_ids": [],
           "no_change_ids": []}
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
                res["no_change_ids"].append(rj.get("product_id"))
            else:
                res["rejected"][rj.get("product_id")] = reason[:200]
    return res
