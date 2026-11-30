"""Token weighting and (notional) USD costing.

Two separate ideas live here, and they must not be confused:

1. WEIGHTS - the relative cost of each token class. Used to turn a raw token
   count into a single "weighted token" figure that is proportional to how
   hard a request leans on the plan. This is what the limit calibration runs
   on, because plan limits clearly are not linear in raw tokens (a cached
   read cannot possibly cost the same as a fresh input token).

2. USD - per-model dollar prices. On a subscription plan these are NOTIONAL:
   nothing is actually billed per token. They exist so you can compare
   devices and projects on a common scale, and to answer "what would this
   have cost on the API".

Both tables are meant to be edited. Verify prices against Anthropic's current
pricing page before treating the dollar figures as anything but indicative.
"""

# Relative weight of each token class, expressed as a multiple of one fresh
# input token. Cache reads are an order of magnitude cheaper than fresh input;
# cache writes carry a premium; output is the expensive one.
WEIGHTS = {
    "input": 1.0,
    "cache_write": 1.25,
    "cache_read": 0.1,
    "output": 5.0,
}

# USD per 1M tokens. Keys are matched by longest prefix, so "claude-opus-5-5"
# picks the opus-5-5 row and an unknown "claude-opus-9" still falls back to
# the generic opus row.
PRICES = {
    "claude-opus":   {"input": 15.00, "output": 75.00},
    "claude-fable":  {"input": 15.00, "output": 75.00},
    "claude-sonnet": {"input": 3.00,  "output": 15.00},
    "claude-haiku":  {"input": 1.00,  "output": 5.00},
}

_DEFAULT_PRICE = {"input": 15.00, "output": 75.00}


def price_for(model: str) -> dict:
    """Longest-prefix price lookup for a model id."""
    best, best_len = _DEFAULT_PRICE, -1
    for prefix, row in PRICES.items():
        if model.startswith(prefix) and len(prefix) > best_len:
            best, best_len = row, len(prefix)
    return best


def weighted(inp: int, cache_write: int, cache_read: int, output: int) -> float:
    """Collapse the four token classes into one weighted figure."""
    return (inp * WEIGHTS["input"]
            + cache_write * WEIGHTS["cache_write"]
            + cache_read * WEIGHTS["cache_read"]
            + output * WEIGHTS["output"])


def usd(model: str, inp: int, cache_write: int, cache_read: int, output: int) -> float:
    """Notional dollar cost. Cache writes bill at 1.25x input, reads at 0.1x."""
    p = price_for(model)
    in_rate = p["input"] / 1_000_000
    out_rate = p["output"] / 1_000_000
    return (inp * in_rate
            + cache_write * in_rate * WEIGHTS["cache_write"]
            + cache_read * in_rate * WEIGHTS["cache_read"]
            + output * out_rate)
