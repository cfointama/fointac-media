"""Learning from results: backtest logged opportunities and gate live trading by evidence.

Every candidate the scanner priced with positive EV is in the `opportunities` table with the
model's probability and the ask at that moment. Once those markets settle we know whether the
model was right. That gives a far larger sample than our own trades, and it is what the gate
below uses to decide whether a segment has earned real money.

Segment = the kind of market a model prices: "weather", "crypto_daily", "btc15m".

Gate (enforced in code, before any live order):
  * a segment trades LIVE only if its evidence shows the model beats the market:
      - at least MIN_EVIDENCE settled samples (backtest + paper/shadow + live trades)
      - model Brier score better than the market price's Brier score
      - net ROI after fees of at least MIN_ROI
  * otherwise it trades SHADOW: the order is recorded as a simulated fill at the live ask and
    settled against the real result, so evidence keeps accumulating with no money at risk.
"""

import collections
from datetime import datetime, timedelta, timezone

from .config import FAST_SERIES
from .db import now
from .fees import taker_fee
from .models.crypto import SERIES_SYMBOL

MIN_EVIDENCE = 100          # settled samples before a segment may trade real money (owner, Dec 15; was 30)
MIN_ROI = 0.03              # net ROI after fees a segment must show (owner, Dec 15; was > 0)
MODEL_FIXES = {             # ignore backtest samples priced by a model version since replaced
    "crypto_daily": "2026-12-05T00:00:00+00:00",   # vol = max(implied, realized), Dec 4 23:53 UTC
    "btc15m": "2026-12-09T17:10:00+00:00",         # priced from the live order book from here on;
                                                    # earlier samples used a lagging summary price
}
GAP_LIMIT = {"crypto_daily": 0.08}                 # current validator rule; 0.15 otherwise
DEFAULT_GAP = 0.15
SLIPPAGE = 0.01

RESULTS_SCHEMA = "CREATE TABLE IF NOT EXISTS results (ticker TEXT PRIMARY KEY, result TEXT, fetched TEXT)"


def segment(ticker, category=None):
    series = ticker.split("-")[0]
    if series in FAST_SERIES:
        return "btc15m"
    if series in SERIES_SYMBOL:
        return "crypto_daily"
    return category or "other"


# ---------------- settlement results for logged opportunities ----------------

def fetch_results(j, client, log=print, min_interval_min=None):
    """Cache final results for every event that has logged opportunities and has closed."""
    j.con.execute(RESULTS_SCHEMA)
    if min_interval_min is not None:
        last = j.get("results_fetched_at")
        if last and datetime.fromisoformat(last) > datetime.now(timezone.utc) - timedelta(minutes=min_interval_min):
            return 0
        j.set("results_fetched_at", now())
    have = {r["ticker"] for r in j.rows("SELECT ticker FROM results")}
    events = [r["event_ticker"] for r in j.rows(
        "SELECT DISTINCT event_ticker FROM opportunities WHERE ticker NOT IN (SELECT ticker FROM results)")]
    added = 0
    for ev in events:
        try:
            mk = client.request("GET", "/markets", params={"event_ticker": ev, "limit": 1000}).get("markets", [])
        except Exception as e:  # a failed lookup is retried next run
            log(f"  results for {ev}: {type(e).__name__}")
            continue
        for m in mk:
            if m.get("result") in ("yes", "no") and m["ticker"] not in have:
                j.con.execute("INSERT OR REPLACE INTO results VALUES (?,?,?)", (m["ticker"], m["result"], now()))
                added += 1
        j.con.commit()
    return added


def backtest_samples(j):
    """First sighting of each (ticker, side), with its settled outcome, as 1-contract trades."""
    j.con.execute(RESULTS_SCHEMA)
    rows = j.rows("""
        SELECT o.ticker, o.category, o.side, o.price, o.p_est, o.p_low, o.ts, r.result
        FROM opportunities o JOIN results r ON r.ticker = o.ticker
        WHERE o.id IN (SELECT MIN(id) FROM opportunities GROUP BY ticker, side)""")
    out = []
    for r in rows:
        seg = segment(r["ticker"], r["category"])
        if r["ts"] < MODEL_FIXES.get(seg, ""):
            continue
        cost = r["price"] + taker_fee(1, r["price"]) + SLIPPAGE
        win = r["result"] == r["side"]
        out.append(dict(segment=seg, ticker=r["ticker"], side=r["side"], price=r["price"],
                        p_est=r["p_est"], p_low=r["p_low"], market=r["price"], win=win,
                        pnl=(1.0 if win else 0.0) - cost, staked=cost, fee=taker_fee(1, r["price"]),
                        gap=r["p_est"] - r["price"], source="backtest"))
    return out


def trade_samples(j, modes=("live", "paper", "shadow")):
    out = []
    q = "SELECT * FROM trades WHERE status='settled' AND mode IN (%s)" % ",".join("?" * len(modes))
    for t in j.rows(q, *modes):
        mid = t["market_mid"] if t["market_mid"] is not None else t["price"]
        n = t["count"] or 1.0
        # Per contract, like backtest samples: every result counts once, whatever its size
        # (Dec 9: two 4-contract shadow wins outweighed 32 one-contract backtest results).
        out.append(dict(segment=segment(t["ticker"], t["category"]), ticker=t["ticker"], side=t["side"],
                        price=t["price"], p_est=t["p_est"], p_low=t["p_low"], market=mid,
                        win=t["result"] == t["side"], pnl=t["pnl"] / n, staked=t["cost"],
                        fee=(t["fee"] or 0.0) / n, gap=t["p_est"] - mid, source=t["mode"],
                        pnl_total=t["pnl"], staked_total=t["cost"] * n))
    return out


def passes_current_rules(s):
    """Approximation of today's validator on a backtest sample (gap check vs the ask)."""
    return abs(s["gap"]) <= GAP_LIMIT.get(s["segment"], DEFAULT_GAP)


# ---------------- statistics ----------------

def stats(samples):
    n = len(samples)
    if not n:
        return {"n": 0}
    wins = sum(s["win"] for s in samples)
    pnl = sum(s["pnl"] for s in samples)
    staked = sum(s["staked"] for s in samples)
    return {
        "n": n, "wins": wins, "win_rate": wins / n,
        "avg_model_p": sum(s["p_est"] for s in samples) / n,
        "avg_market_p": sum(s["market"] for s in samples) / n,
        "net_pnl": pnl, "staked": staked, "roi": pnl / staked if staked else None,
        "fees": sum(s["fee"] for s in samples),
        "brier_model": sum((s["p_est"] - s["win"]) ** 2 for s in samples) / n,
        "brier_market": sum((s["market"] - s["win"]) ** 2 for s in samples) / n,
    }


def evidence(j, include_backtest=True):
    """Samples per segment that the gate judges. Backtest samples count only if today's rules
    would also have let them through, so the evidence matches what the agent would now trade."""
    samples = trade_samples(j)
    if include_backtest:
        samples += [s for s in backtest_samples(j) if passes_current_rules(s)]
    by = collections.defaultdict(list)
    for s in samples:
        by[s["segment"]].append(s)
    return by


def gate(seg_stats):
    """('LIVE' | 'SHADOW', reason) for one segment's stats."""
    st = seg_stats
    if st.get("n", 0) < MIN_EVIDENCE:
        return "SHADOW", f"insufficient evidence ({st.get('n', 0)} of {MIN_EVIDENCE} settled samples)"
    if st["brier_model"] >= st["brier_market"]:
        return "SHADOW", (f"model less accurate than market price (Brier {st['brier_model']:.3f} vs "
                          f"{st['brier_market']:.3f}, n={st['n']})")
    if st["roi"] is None or st["roi"] < MIN_ROI:
        roi = "n/a" if st["roi"] is None else f"{st['roi']:+.1%}"
        return "SHADOW", f"net ROI {roi} below {MIN_ROI:+.0%} after fees (n={st['n']})"
    return "LIVE", (f"evidence: n={st['n']}, ROI {st['roi']:+.1%}, Brier {st['brier_model']:.3f} "
                    f"vs market {st['brier_market']:.3f}")


class Gatekeeper:
    """Caches the per-segment verdict for one scan / fast pass."""

    def __init__(self, j):
        self.verdicts = {seg: gate(stats(s)) for seg, s in evidence(j).items()}

    def check(self, ticker, category=None):
        return self.verdicts.get(segment(ticker, category), gate({"n": 0}))


# ---------------- shadow trades ----------------

def open_shadow(j, opp, count, reason):
    """Record a simulated fill at the live ask (no order sent). One open shadow per ticker/side."""
    if j.rows("SELECT id FROM trades WHERE mode='shadow' AND status='open' AND ticker=? AND side=?",
              opp["ticker"], opp["side"]):
        return None
    count = max(count, 1.0)
    fee = taker_fee(count, opp["price"])
    return j.insert("trades", dict(
        ts=now(), mode="shadow", ticker=opp["ticker"], event_ticker=opp["event_ticker"],
        grp=opp["event_ticker"], category=opp["category"], side=opp["side"], count=count,
        price=opp["price"], fee=fee, slippage=SLIPPAGE, cost=opp["price"] + fee / count + SLIPPAGE,
        p_est=opp["p_est"], p_low=opp["p_low"], p_high=opp["p_high"], market_mid=opp["market_mid"],
        ev=opp["ev"], thesis=f"shadow: {reason}", sources=opp["sources"]))


# ---------------- report ----------------

def report(j):
    lines = []
    bt = backtest_samples(j)
    tr = trade_samples(j)
    live = [s for s in tr if s["source"] == "live"]

    def row(name, st):
        if not st.get("n"):
            return f"  {name:34} n=0"
        return (f"  {name:34} n={st['n']:4} win {st['win_rate']:5.1%}  model P {st['avg_model_p']:.2f} "
                f"market P {st['avg_market_p']:.2f}  net ${st['net_pnl']:+8.2f} on ${st['staked']:8.2f} "
                f"ROI {st['roi']:+7.1%}  fees ${st['fees']:.2f}  Brier model {st['brier_model']:.3f} "
                f"market {st['brier_market']:.3f}")

    live = [dict(x, pnl=x["pnl_total"], staked=x["staked_total"]) for x in live]
    lines.append("REAL MONEY (agent trades, settled):")
    lines.append(row("all", stats(live)))
    for seg in sorted({s["segment"] for s in live}):
        lines.append(row(seg, stats([s for s in live if s["segment"] == seg])))

    lines.append("\nBACKTEST (every logged positive-EV candidate, 1 contract at the ask, fees + 1c slippage):")
    for seg in sorted({s["segment"] for s in bt}):
        ss = [s for s in bt if s["segment"] == seg]
        lines.append(row(f"{seg} (all candidates)", stats(ss)))
        lines.append(row(f"{seg} (pass today's gap rule)", stats([s for s in ss if passes_current_rules(s)])))
        for lo, hi in ((-1, .08), (.08, .15), (.15, .30), (.30, .50), (.50, 1.01)):
            b = [s for s in ss if lo <= s["gap"] < hi]
            if b:
                lines.append(row(f"  {seg} gap {max(lo, 0):.2f}-{min(hi, 1):.2f}", stats(b)))

    shadow = [s for s in tr if s["source"] == "shadow"]
    if shadow:
        shadow = [dict(x, pnl=x["pnl_total"], staked=x["staked_total"]) for x in shadow]
        lines.append("\nSHADOW (simulated fills of trades the gate kept off real money):")
        for seg in sorted({s["segment"] for s in shadow}):
            lines.append(row(seg, stats([s for s in shadow if s["segment"] == seg])))

    lines.append("\nGATE (which segments may use real money now):")
    for seg, (verdict, why) in sorted(Gatekeeper(j).verdicts.items()):
        lines.append(f"  {seg:14} {verdict:6} {why}")
    for seg in ("weather", "crypto_daily", "btc15m"):
        if seg not in Gatekeeper(j).verdicts:
            lines.append(f"  {seg:14} SHADOW no settled evidence yet")
    lines.append("\nSmall samples: a few dozen results can still be luck. Past results do not guarantee future profit.")
    return "\n".join(lines)
