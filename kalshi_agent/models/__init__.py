"""Probability models. Each returns P(YES) with a low/high range and its sources.

The range comes from re-running the model under plausible alternative
assumptions (scenarios), not from the model's own confidence.
"""

import math


def norm_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def strike_prob(cdf, strike_type, floor, cap, discrete=False):
    """P(YES) for a Kalshi strike given a CDF of the settlement value.

    Kalshi fields: greater -> value > floor; less -> value < cap;
    between -> floor <= value <= cap.
    `cdf(x)` must return P(value <= x). With discrete=True (whole-degree
    temperatures) values are integers, so "< cap" means "<= cap - 1".
    """
    if strike_type in ("greater", "greater_or_equal"):
        return 1 - cdf(floor)
    if strike_type == "less":
        return cdf(cap - 1) if discrete else cdf(cap)
    if strike_type == "between":
        return cdf(cap) - (cdf(floor - 1) if discrete else cdf(floor))
    raise ValueError(f"unsupported strike_type {strike_type}")
