"""Token and cost accounting, and the spend cap checked before every paid call.

Prices come from the repo's ai_usage.PRICES (Haiku 5.5 $0.10 / $0.50 per MTok; cache read 0.1x, write 1.25x).
A model without a price gives cost None ("unknown"): it is never shown as $0, and a capped run counts the call's
worst case against the cap instead.
"""
import time

try:
    import ai_usage
except Exception:          # the package is also usable outside the repo folder
    ai_usage = None

FALLBACK_PRICES = {"claude-haiku-5-5": (0.10, 0.50)}


class BudgetExceeded(Exception):
    pass


def price(model):
    if ai_usage is not None and model in ai_usage.PRICES:
        return ai_usage.PRICES[model]
    return FALLBACK_PRICES.get(model)


def cost(model, tokens_in, tokens_out, cache_read=0, cache_write=0):
    if ai_usage is not None:
        return ai_usage.cost_usd(model, tokens_in, tokens_out, cache_read, cache_write)
    p = price(model)
    if p is None:
        return None
    return (tokens_in * p[0] + tokens_out * p[1] + cache_read * p[0] * 0.1 + cache_write * p[0] * 1.25) / 1e6


def estimate_tokens(text):
    """Rough upper estimate for a prompt (Cyrillic/JSON heavy): 1 token per 2 characters."""
    return max(1, len(text or "") // 2)


class Budget:
    """Spend cap for one paid run. check() before each call with the call's worst case; add() after."""

    def __init__(self, cap_usd):
        if cap_usd is None or cap_usd <= 0:
            raise ValueError("a paid run needs a positive spend cap (--cap)")
        self.cap = float(cap_usd)
        self.spent = 0.0
        self.unknown_calls = 0

    def worst_case(self, model, prompt_text, max_tokens):
        c = cost(model, estimate_tokens(prompt_text), max_tokens)
        return c

    def check(self, model, prompt_text, max_tokens):
        wc = self.worst_case(model, prompt_text, max_tokens)
        if wc is None:
            raise BudgetExceeded(f"model {model} has no price: a capped run cannot call it")
        if self.spent + wc > self.cap:
            raise BudgetExceeded(f"next call could cost up to ${wc:.4f}; spent ${self.spent:.4f} of the "
                                 f"${self.cap:.2f} cap")
        return wc

    def add(self, actual, worst):
        if actual is None:
            self.unknown_calls += 1
            self.spent += worst or 0.0
        else:
            self.spent += actual


class UsageLog:
    """Per-call records: model, billing classes, cache use, retries, time, cost (None = unknown)."""

    def __init__(self):
        self.calls = []

    def add(self, offer_id, kind, model, usage, seconds, retry=0, cached=False, simulated=False):
        u = usage or {}
        tin, tout = int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
        cr, cw = int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0)
        c = None if cached else cost(model, tin, tout, cr, cw)
        rec = {"offer_id": offer_id, "kind": kind, "model": model, "input_tokens": tin, "output_tokens": tout,
               "cache_read_tokens": cr, "cache_write_tokens": cw, "retry": retry, "seconds": round(seconds, 3),
               "cached": cached, "simulated": simulated,
               "cost_usd": (0.0 if cached else (round(c, 6) if c is not None else None))}
        self.calls.append(rec)
        return rec

    def summary(self):
        paid = [c for c in self.calls if not c["cached"] and not c["simulated"]]
        sim = [c for c in self.calls if c["simulated"]]
        known = [c["cost_usd"] for c in paid if c["cost_usd"] is not None]
        return {"calls": len(self.calls), "paid_calls": len(paid), "simulated_calls": len(sim),
                "cached_calls": sum(1 for c in self.calls if c["cached"]),
                "retries": sum(1 for c in self.calls if c["retry"]),
                "input_tokens": sum(c["input_tokens"] for c in self.calls),
                "output_tokens": sum(c["output_tokens"] for c in self.calls),
                "cache_read_tokens": sum(c["cache_read_tokens"] for c in self.calls),
                "cache_write_tokens": sum(c["cache_write_tokens"] for c in self.calls),
                "cost_usd": round(sum(known), 6) if len(known) == len(paid) else None,
                "cost_usd_known_part": round(sum(known), 6), "unknown_cost_calls": len(paid) - len(known),
                "seconds": round(sum(c["seconds"] for c in self.calls), 2)}


class Timer:
    def __enter__(self):
        self.t = time.monotonic()
        return self

    def __exit__(self, *a):
        self.seconds = time.monotonic() - self.t
