"""Re-price open positions and recommend HOLD / REDUCE / EXIT / NO ACTION."""

from .fees import fee_per_contract


def recommend(trade, p_now, p_low_now, bid_now, minutes_to_close):
    """Compare holding to settlement against selling now at the bid.

    hold value / contract  = p_now (expected $ payout)
    exit value / contract  = bid - fee
    Exit orders are not guaranteed to fill; the bid size must be checked first.
    """
    if bid_now is None or bid_now <= 0:
        return "HOLD", "no bid to sell into; holding to settlement is the only option"
    exit_val = bid_now - fee_per_contract(trade["count"], bid_now)
    if exit_val > p_now + 0.02:
        return "EXIT", f"selling at {bid_now:.2f} (net {exit_val:.3f}) beats expected hold value {p_now:.3f}"
    if exit_val > p_low_now:
        return "REDUCE", f"exit value {exit_val:.3f} is above the conservative hold value {p_low_now:.3f}"
    if p_now < trade["p_est"] - 0.15:
        return "HOLD", f"probability fell {trade['p_est']:.2f} -> {p_now:.2f}, but selling at {bid_now:.2f} is worse"
    return "NO ACTION", f"hold value {p_now:.3f} vs exit {exit_val:.3f}; thesis intact"
