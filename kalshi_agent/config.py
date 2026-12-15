"""All tunable settings in one place. Risk limits are enforced in code (risk.py),
never by the AI model, and can only be changed by editing this file."""

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class RiskLimits:
    max_trade_pct: float = 0.02       # worst-case loss per trade (raised from 0.5% by owner, Dec 4)
    max_event_pct: float = 0.02       # combined worst-case loss per correlated group (raised from 1%)
    # Owner, Dec 4 evening: BTC 15-minute markets may use up to 20% of equity in ONE trade;
    # 10% daily stop, 20% weekly, 25% drawdown. Other markets keep the 2% limits above.
    fast_trade_pct: float = 0.20      # per trade, FAST_SERIES only
    fast_event_pct: float = 0.20      # per 15-minute window, FAST_SERIES only
    max_total_pct: float = 0.80       # total open worst-case loss (owner, Dec 8; was 25%)
    daily_loss_pct: float = 0.25      # halt new trades after this loss today (owner, Dec 8; was 10%)
    weekly_loss_pct: float = 0.40     # (owner, Dec 8; was 20%)
    max_drawdown_pct: float = 0.40    # suspend everything below peak * (1 - this) (owner, Dec 8; was 25%)
    # Owner, Dec 4 night: when BTC's realized 1-hour volatility is extreme, cap
    # one 15-minute trade (and one window) at 5% instead of 20%.
    extreme_vol_ann: float = 2.00     # 200% annualized
    extreme_vol_fast_pct: float = 0.05
    # Owner, Dec 15: the first real BTC 15-minute trades are capped at 5% per trade (and window)
    # until this many live 15-minute trades have been placed; then fast_trade_pct applies.
    fast_starter_trades: int = 50
    fast_starter_pct: float = 0.05


@dataclass(frozen=True)
class StrategyConfig:
    min_conservative_ev: float = 0.02  # $ per contract, using the LOW end of the probability range
    min_price: float = 0.03            # skip near-zero longshots: model tails are least reliable there
    max_price: float = 0.97            # skip near-certain contracts: upside too small for the risk
    max_spread: float = 0.08           # yes_ask - yes_bid
    min_minutes_to_close: int = 20
    max_data_age_minutes: int = 45
    max_hours_to_close: int = 36
    kelly_fraction: float = 0.25       # fraction of Kelly, then capped by RiskLimits
    slippage: float = 0.01             # $ per contract assumed on top of the quoted ask
    contract_step: float = 0.01        # Kalshi allows fractional contracts in 0.01 steps
    max_spot_disagreement: float = 0.002  # crypto: Coinbase vs Kraken
    # A simple model that disagrees with a liquid, tight-spread market by more than
    # this is more likely wrong than the market. Treated as conflicting evidence.
    liquid_spread: float = 0.03
    max_unexplained_gap: float = 0.15
    # BTC/ETH daily markets (KXBTCD/KXBTC/KXETHD/KXETH): tighter. On Dec 4 the model said
    # ~0.99 vs a liquid market at 0.88-0.90 on five trades and 4 of 5 lost.
    crypto_daily_gap: float = 0.08


LIMITS = RiskLimits()
STRATEGY = StrategyConfig()

# 15-minute markets: settle on a 60-second BRTI average vs the previous window's
# average. Priced minute by minute with tighter data-freshness rules.
FAST_SERIES = {"KXBTC15M"}
FAST_STRATEGY = StrategyConfig(
    min_conservative_ev=0.03,   # higher bar: fast, efficient, heavily traded market
    min_price=0.05, max_price=0.95,
    max_spread=0.03,
    min_minutes_to_close=2,     # no entries in the final averaging window
    max_data_age_minutes=2,
    max_hours_to_close=1,
    max_unexplained_gap=0.12,
)


def is_fast(ticker):
    return ticker.split("-")[0] in FAST_SERIES

MODE = os.environ.get("KALSHI_AGENT_MODE", "paper")  # "paper" or "live"
# Owner authorised automatic live orders within the risk limits (no per-order approval).
AUTO_EXECUTE = os.environ.get("KALSHI_AGENT_AUTO") == "1"
# Real trading starts here; paper trading stops here.
LIVE_CUTOVER = datetime.fromisoformat(os.environ.get("KALSHI_LIVE_CUTOVER", "2026-12-04T15:00:00+00:00"))


def effective_mode(at=None):
    """'live' only when MODE=live AND the cutover has passed; 'paper' before cutover;
    'off' after cutover when live is not enabled (no paper trades after cutover)."""
    at = at or datetime.now(timezone.utc)
    if at < LIVE_CUTOVER:
        return "paper"
    return "live" if MODE == "live" else "off"
DATA_DIR = Path(os.environ.get("KALSHI_AGENT_DATA", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "journal.db"
KILL_SWITCH = DATA_DIR / "KILL_SWITCH"

# Markets that move together share one exposure bucket (limit: max_event_pct).
CORRELATION_GROUPS = {
    "KXBTCD": "BTC", "KXBTC": "BTC", "KXBTC15M": "BTC",
    "KXETHD": "ETH", "KXETH": "ETH", "KXETH15M": "ETH",
}

USER_AGENT = "kalshi-agent-research/0.1"
