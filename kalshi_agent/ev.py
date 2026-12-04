"""Expected value for a binary contract held to settlement.

net EV per contract = P(win) - price - fee per contract - slippage
A contract that wins often can still be a bad trade if it costs too much.
"""

from dataclasses import asdict, dataclass

from .fees import fee_per_contract


@dataclass
class EV:
    side: str
    price: float
    p_win: float
    p_low: float
    p_high: float
    fee: float
    slippage: float
    cost: float            # all-in cost per contract = worst-case loss
    ev: float              # at the point estimate
    ev_conservative: float # at the low end of the probability range
    breakeven_p: float
    profit_if_win: float
    roi_conservative: float

    def dict(self):
        return asdict(self)


def evaluate(side, price, p_win, p_low, p_high, count=1.0, slippage=0.01) -> EV:
    fee = fee_per_contract(count, price)
    cost = price + fee + slippage
    return EV(
        side=side, price=price, p_win=p_win, p_low=p_low, p_high=p_high,
        fee=fee, slippage=slippage, cost=cost,
        ev=p_win - cost, ev_conservative=p_low - cost,
        breakeven_p=cost, profit_if_win=1 - cost,
        roi_conservative=(p_low - cost) / cost if cost > 0 else 0.0,
    )


def kelly_fraction(p_win: float, cost: float) -> float:
    """Full-Kelly fraction of bankroll to risk on a $1 binary bought at `cost`."""
    if cost <= 0 or cost >= 1 or p_win <= cost:
        return 0.0
    return (p_win - cost) / (1 - cost)


def stress(side_ev: EV, widen: float = 1.5) -> float:
    """EV if the true probability is further below our estimate than the range says."""
    low = side_ev.p_win - widen * (side_ev.p_win - side_ev.p_low)
    return low - side_ev.cost
