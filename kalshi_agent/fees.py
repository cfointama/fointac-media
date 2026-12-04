"""Kalshi trading fees.

Taker fee = 0.07 * contracts * price * (1 - price), rounded UP to the cent per order.
The 0.07 coefficient was checked against this account's own fills (median
fee / (count * p * (1 - p)) = 0.0700). Rounding up per order is the conservative
assumption; it matters for very small orders.
"""

import math

TAKER_COEFF = 0.07


def taker_fee(count: float, price: float) -> float:
    if count <= 0:
        return 0.0
    raw = TAKER_COEFF * count * price * (1 - price)
    return math.ceil(round(raw * 100, 9)) / 100


def fee_per_contract(count: float, price: float) -> float:
    return taker_fee(count, price) / count if count > 0 else 0.0
