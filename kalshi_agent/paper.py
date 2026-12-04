"""Paper trading engine: simulated fills at the live ask, real settlement results."""

from datetime import datetime, timedelta, timezone

from .db import Journal, now
from .fees import taker_fee
from .risk import PortfolioState, Position, correlation_group


def paper_state(j: Journal) -> PortfolioState:
    start = j.get("paper_start_equity")
    if start is None:
        raise RuntimeError("paper account not initialised: run `python -m kalshi_agent init`")
    closed = j.rows("SELECT pnl, closed_ts FROM trades WHERE mode='paper' AND status!='open'")
    open_ = j.rows("SELECT * FROM trades WHERE mode='paper' AND status='open'")
    realized = sum(r["pnl"] for r in closed)
    equity = start + realized
    cash = equity - sum(t["cost"] * t["count"] for t in open_)
    peak = max([start] + _equity_curve(start, closed))
    t = datetime.now(timezone.utc)
    day0 = t.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    week0 = (t - timedelta(days=t.weekday())).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    day_start = start + sum(r["pnl"] for r in closed if r["closed_ts"] < day0)
    week_start = start + sum(r["pnl"] for r in closed if r["closed_ts"] < week0)
    # Simultaneous worst-case loss of all open positions is capped by max_total_pct.
    return PortfolioState(
        equity=equity, cash=cash, peak_equity=peak,
        day_start_equity=day_start, week_start_equity=week_start,
        open=[Position(t["ticker"], t["event_ticker"], t["side"], t["count"], t["cost"] * t["count"])
              for t in open_],
    )


def _equity_curve(start, closed):
    eq, out = start, []
    for r in sorted(closed, key=lambda r: r["closed_ts"]):
        eq += r["pnl"]
        out.append(eq)
    return out


def open_trade(j: Journal, opp, count, thesis):
    fee = taker_fee(count, opp["price"])
    cost_pc = opp["price"] + fee / count + opp["slippage"]
    tid = j.insert("trades", dict(
        ts=now(), mode="paper", ticker=opp["ticker"], event_ticker=opp["event_ticker"],
        grp=correlation_group(opp["ticker"], opp["event_ticker"]), category=opp["category"],
        side=opp["side"], count=count, price=opp["price"], fee=fee, slippage=opp["slippage"],
        cost=cost_pc, p_est=opp["p_est"], p_low=opp["p_low"], p_high=opp["p_high"],
        market_mid=opp["market_mid"], ev=opp["ev"], thesis=thesis, sources=opp["sources"]))
    j.audit("paper_open", {"trade_id": tid, "ticker": opp["ticker"], "side": opp["side"],
                           "count": count, "price": opp["price"], "fee": fee})
    return tid


def settle_trades(j: Journal, client, mode="paper"):
    """Settle open trades (paper or live) whose markets have a result."""
    done = []
    for t in j.rows("SELECT * FROM trades WHERE mode=? AND status='open'", mode):
        m = client.get_market(t["ticker"])["market"]
        if m.get("result") in ("yes", "no"):
            win = m["result"] == t["side"]
            pnl = (t["count"] if win else 0.0) - t["cost"] * t["count"]
            j.update("trades", t["id"], status="settled", result=m["result"], pnl=round(pnl, 4),
                     closed_ts=now())
            j.audit(f"{mode}_settle", {"trade_id": t["id"], "result": m["result"], "pnl": pnl})
            done.append((t["ticker"], t["side"], m["result"], pnl))
    return done


def close_trade(j: Journal, t, bid):
    """Simulated early exit at the current bid for our side, minus taker fee."""
    fee = taker_fee(t["count"], bid)
    pnl = bid * t["count"] - fee - t["cost"] * t["count"]
    j.update("trades", t["id"], status="closed", exit_price=bid, pnl=round(pnl, 4), closed_ts=now())
    j.audit("paper_close", {"trade_id": t["id"], "bid": bid, "pnl": pnl})
    return pnl
