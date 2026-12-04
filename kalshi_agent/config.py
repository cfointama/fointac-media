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
    max_total_pct: float = 0.05       # total open worst-case loss
    daily_loss_pct: float = 0.02      # halt new trades after this realized+open loss today
    weekly_loss_pct: float = 0.05
    max_drawdown_pct: float = 0.10    # suspend everything below peak * (1 - this)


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


LIMITS = RiskLimits()
STRATEGY = StrategyConfig()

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
