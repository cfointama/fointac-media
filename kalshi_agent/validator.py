"""Three independent validation passes. A trade must pass all three.

Research analyst - is the evidence present, fresh, consistent, and are settlement rules understood?
Quant analyst    - recompute EV from raw inputs; conservative EV and stress test must hold.
Risk manager     - halts, sizing limits, liquidity, spread, existing exposure.
"""

from datetime import datetime, timezone

from .config import LIMITS, STRATEGY
from .ev import evaluate, kelly_fraction, stress
from .models.crypto import SERIES_SYMBOL
from .risk import RiskEngine

EXPECTED_SETTLEMENT_SOURCE = {"weather": "Weather Company", "crypto": "CF Benchmarks"}


def _age_minutes(iso):
    if not iso:
        return None
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (datetime.now(timezone.utc) - t).total_seconds() / 60


def research_pass(opp, cfg=STRATEGY):
    notes = []
    for s in opp["sources"]:
        age = _age_minutes(s.get("observed_at"))
        if age is None:
            notes.append(f"FAIL {s['name']}: no observation time")
        elif age > cfg.max_data_age_minutes and "forecast" not in s["name"].lower():
            notes.append(f"FAIL {s['name']}: data {age:.0f} min old")
        elif "forecast" in s["name"].lower() and age > 6 * 60:
            notes.append(f"FAIL {s['name']}: forecast issued {age / 60:.1f} h ago")
    expected = EXPECTED_SETTLEMENT_SOURCE.get(opp["category"])
    if expected and expected.lower() not in opp["rules"].lower():
        notes.append(f"FAIL settlement source in rules is not '{expected}' - model may not match settlement")
    if opp["minutes_to_close"] < cfg.min_minutes_to_close:
        notes.append(f"FAIL only {opp['minutes_to_close']:.0f} min to close")
    for w in opp.get("warnings", []):
        notes.append(f"FAIL {w}")
    mid = opp.get("market_mid")
    gap_limit = cfg.max_unexplained_gap
    if opp["ticker"].split("-")[0] in SERIES_SYMBOL:      # BTC/ETH daily markets
        gap_limit = min(gap_limit, cfg.crypto_daily_gap)
    # Prices are cent values in floats: 0.99 - 0.96 == 0.030000000000000027, so compare
    # with a tolerance or a 3-cent spread wrongly counts as "not liquid" (Dec 5 bug).
    if mid is not None and opp["spread"] <= cfg.liquid_spread + 1e-9 and abs(opp["p_est"] - mid) > gap_limit:
        notes.append(f"FAIL model {opp['p_est']:.2f} vs liquid market {mid:.2f}: gap too large to trust a "
                     "single model - more likely the model is missing information; needs a second independent source")
    return not any(n.startswith("FAIL") for n in notes), notes or ["evidence present and fresh"]


def quant_pass(opp, cfg=STRATEGY):
    # Independent recomputation from raw inputs, not from the scanner's numbers.
    e = evaluate(opp["side"], opp["price"], opp["p_est"], opp["p_low"], opp["p_high"],
                 count=1, slippage=cfg.slippage)
    notes = [f"cost/contract ${e.cost:.3f} (price {e.price:.2f} + fee {e.fee:.3f} + slip {e.slippage:.2f}); "
             f"P(win) {e.p_win:.3f} [{e.p_low:.3f}-{e.p_high:.3f}]; EV {e.ev:+.3f}, conservative {e.ev_conservative:+.3f}, "
             f"stress {stress(e):+.3f}"]
    ok = True
    if abs(e.ev - opp["ev"]) > 0.005:
        notes.append(f"FAIL scanner EV {opp['ev']:+.3f} disagrees with recomputation {e.ev:+.3f}")
        ok = False
    if not (cfg.min_price <= e.price <= cfg.max_price):
        notes.append(f"FAIL price {e.price:.2f} outside [{cfg.min_price}, {cfg.max_price}]")
        ok = False
    if e.ev_conservative < cfg.min_conservative_ev:
        notes.append(f"FAIL conservative EV {e.ev_conservative:+.3f} < {cfg.min_conservative_ev}")
        ok = False
    if stress(e) < 0:
        notes.append("FAIL loses money if the probability error is 1.5x the scenario range")
        ok = False
    return ok, notes, e


def risk_pass(opp, e, state, engine: RiskEngine, cfg=STRATEGY):
    notes = []
    if opp["spread"] > cfg.max_spread:
        notes.append(f"FAIL spread {opp['spread']:.2f} > {cfg.max_spread}")
    k = kelly_fraction(e.p_low, e.cost) * cfg.kelly_fraction
    wanted = max(k * state.equity / e.cost, 0)
    wanted = min(wanted, opp["ask_size"])
    d = engine.size(state, opp["ticker"], opp["event_ticker"], opp["side"], e.cost, wanted, cfg.contract_step)
    notes += [("" if d.ok else "FAIL ") + r for r in d.reasons]
    notes.append(f"quarter-Kelly on conservative P wants {wanted:.2f} contracts; allowed {d.max_count:.2f}")
    ok = d.ok and not any(n.startswith("FAIL") for n in notes)
    return ok, notes, d.max_count


def validate(opp, state, engine=None, cfg=STRATEGY):
    engine = engine or RiskEngine(LIMITS)
    r_ok, r_notes = research_pass(opp, cfg)
    q_ok, q_notes, e = quant_pass(opp, cfg)
    k_ok, k_notes, count = risk_pass(opp, e, state, engine, cfg)
    if r_ok and q_ok and k_ok:
        decision = "PAPER TRADE"
    elif r_ok and q_ok:
        decision = "WATCH"        # good trade, blocked by risk/liquidity
    elif e.ev > 0 and r_ok:
        decision = "WATCH"        # positive point EV but not robust
    else:
        decision = "REJECT"
    return {"decision": decision, "count": count if decision == "PAPER TRADE" else 0.0, "ev": e,
            "research": (r_ok, r_notes), "quant": (q_ok, q_notes), "risk": (k_ok, k_notes)}
