"""Deterministic risk engine. Every limit here is a hard rule in code.

Exposure is always measured as worst-case loss (price + fees + slippage) and
includes pending orders. Correlated markets (same event, or same underlying such
as BTC) share one bucket.
"""

import math
from dataclasses import dataclass, field

from .config import CORRELATION_GROUPS, KILL_SWITCH, LIMITS, RiskLimits, is_fast


def correlation_group(ticker: str, event_ticker: str) -> str:
    series = ticker.split("-")[0]
    if is_fast(ticker):
        return event_ticker          # each 15-minute window is its own bucket
    under = CORRELATION_GROUPS.get(series)
    if under:
        # same underlying on the same day moves together
        day = event_ticker.split("-")[1][:7] if "-" in event_ticker else ""
        return f"{under}:{day}"
    return event_ticker


@dataclass
class Position:
    ticker: str
    event_ticker: str
    side: str
    count: float
    worst_case_loss: float

    @property
    def group(self):
        return correlation_group(self.ticker, self.event_ticker)


@dataclass
class PortfolioState:
    equity: float
    cash: float
    peak_equity: float
    day_start_equity: float
    week_start_equity: float
    open: list = field(default_factory=list)      # list[Position], include pending orders


@dataclass
class RiskDecision:
    ok: bool
    max_count: float
    reasons: list


class RiskEngine:
    def __init__(self, limits: RiskLimits = LIMITS, kill_switch_path=KILL_SWITCH):
        self.limits = limits
        self.kill_switch_path = kill_switch_path

    def halt_reasons(self, s: PortfolioState) -> list:
        L, r = self.limits, []
        if self.kill_switch_path and self.kill_switch_path.exists():
            r.append("kill switch is ON")
        if s.peak_equity > 0 and s.equity < s.peak_equity * (1 - L.max_drawdown_pct):
            r.append(f"drawdown {1 - s.equity / s.peak_equity:.1%} > {L.max_drawdown_pct:.0%} limit")
        if s.day_start_equity > 0 and s.equity < s.day_start_equity * (1 - L.daily_loss_pct):
            r.append(f"daily loss {1 - s.equity / s.day_start_equity:.1%} > {L.daily_loss_pct:.0%} limit")
        if s.week_start_equity > 0 and s.equity < s.week_start_equity * (1 - L.weekly_loss_pct):
            r.append(f"weekly loss {1 - s.equity / s.week_start_equity:.1%} > {L.weekly_loss_pct:.0%} limit")
        return r

    def size(self, s: PortfolioState, ticker, event_ticker, side, cost_per_contract,
             wanted_count, step=0.01) -> RiskDecision:
        """Largest count allowed by every limit (rounded down to `step`)."""
        L = self.limits
        reasons = self.halt_reasons(s)
        if reasons:
            return RiskDecision(False, 0.0, reasons)
        if cost_per_contract <= 0:
            return RiskDecision(False, 0.0, ["invalid cost"])
        group = correlation_group(ticker, event_ticker)
        if any(p.ticker == ticker and p.side != side for p in s.open):
            return RiskDecision(False, 0.0, ["already hold the opposite side of this market"])
        total_open = sum(p.worst_case_loss for p in s.open)
        group_open = sum(p.worst_case_loss for p in s.open if p.group == group)
        fast = is_fast(ticker)
        budgets = {
            "per-trade": (L.fast_trade_pct if fast else L.max_trade_pct) * s.equity,
            "per-event": (L.fast_event_pct if fast else L.max_event_pct) * s.equity - group_open,
            "total": L.max_total_pct * s.equity - total_open,
            "cash": s.cash,
        }
        binding = min(budgets, key=budgets.get)
        budget = budgets[binding]
        max_count = math.floor(max(budget, 0) / cost_per_contract / step) * step
        count = round(min(max_count, wanted_count), 2)
        if wanted_count < step:
            return RiskDecision(False, 0.0, ["sizing rule wants no position (no edge at the conservative probability)"])
        if count < step:
            return RiskDecision(False, 0.0, [f"{binding} budget ${max(budget, 0):.2f} too small for one step"])
        return RiskDecision(True, count, [f"binding limit: {binding} (${budget:.2f})"])
