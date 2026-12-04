"""Live execution on Kalshi (Create Order V2: POST /portfolio/events/orders).

Orders are sent only when:
  * the live cutover time has passed and KALSHI_AGENT_MODE=live
  * the kill switch file is absent
  * either KALSHI_AGENT_AUTO=1 (owner authorised automatic trading within limits)
    or the exact per-order approval code is supplied
  * a fresh order book shows a price at or below the validated max price
  * EV recomputed at that executable price still clears the quant threshold
  * the risk engine, run on the REAL account state, allows the size
  * no order with the same client_order_id exists (duplicate guard)
  * the cash on the market's own exchange shard covers the order (Kalshi keeps a
    separate balance per shard; an order is paid only from its market's shard)

Orders are immediate-or-cancel limit orders: they fill now at or better than the
limit, or not at all. Nothing is left resting on the book. A failed request is
reconciled through client_order_id and never blindly retried.

V2 quotes everything on the YES leg: buying YES = side "bid" at the YES price,
buying NO = side "ask" (sell YES) at YES price 1 - NO price.
"""

import dataclasses
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

from .config import AUTO_EXECUTE, KILL_SWITCH, STRATEGY, effective_mode
from .db import Journal, now
from .ev import evaluate
from .risk import PortfolioState, Position, RiskEngine


def approval_code(p):
    raw = f"{p['ticker']}|{p['side']}|{p['count']}|{p['max_price']:.2f}"
    return hashlib.sha256(raw.encode()).hexdigest()[:8]


def client_order_id(p):
    return "ka-" + uuid.uuid5(uuid.NAMESPACE_URL, f"kalshi-agent/{p['proposal_id']}").hex[:24]


def best_ask(orderbook, side):
    """Best price to BUY `side` = 1 - best bid on the other side, and its size."""
    ob = orderbook.get("orderbook_fp") or orderbook.get("orderbook", {})
    other = ob.get("no_dollars" if side == "yes" else "yes_dollars") or []
    if not other:
        return None, 0.0
    price, size = max(((float(p), float(s)) for p, s in other), key=lambda x: x[0])
    return round(1 - price, 4), size


def v2_order_body(ticker, side, count, max_price, coid):
    """Translate 'buy <side> up to max_price' into the V2 YES-leg request."""
    if side == "yes":
        book_side, yes_price = "bid", max_price
    else:
        book_side, yes_price = "ask", 1 - max_price   # sell YES at >= 1 - max NO price
    return {"ticker": ticker, "side": book_side, "count": f"{count:.2f}",
            "price": f"{yes_price:.4f}", "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross", "client_order_id": coid,
            "cancel_order_on_pause": True}


# ---------------- real-account state with a reset baseline ----------------

def live_state(client, j: Journal) -> PortfolioState:
    """Equity = cash + cost of positions this system opened. Positions that existed
    before the live baseline (legacy) are excluded from equity and exposure caps."""
    bal = client.get_balance()
    cash = float(bal["balance_dollars"])
    legacy = set(j.get("live_legacy_tickers", []))
    pos = [p for p in client.get_positions().get("market_positions", [])
           if p["ticker"] not in legacy and float(p.get("position_fp") or 0) != 0]
    open_ = [Position(p["ticker"], p["ticker"].rsplit("-", 1)[0], "?", abs(float(p["position_fp"])),
                      float(p["market_exposure_dollars"])) for p in pos]
    equity = cash + sum(p.worst_case_loss for p in open_)

    t = datetime.now(timezone.utc)
    today, week = t.date().isoformat(), (t - timedelta(days=t.weekday())).date().isoformat()
    peak = max(j.get("live_peak_equity", equity), equity)
    j.set("live_peak_equity", peak)
    if j.get("live_day") != today:
        j.set("live_day", today); j.set("live_day_start", equity)
    if j.get("live_week") != week:
        j.set("live_week", week); j.set("live_week_start", equity)
    return PortfolioState(equity, cash, peak, j.get("live_day_start"), j.get("live_week_start"), open_)


def init_live_baseline(client, j: Journal):
    if j.get("live_peak_equity") is not None:
        return False
    legacy = [p["ticker"] for p in client.get_positions().get("market_positions", [])
              if float(p.get("position_fp") or 0) != 0]
    j.set("live_legacy_tickers", legacy)
    cash = float(client.get_balance()["balance_dollars"])
    j.set("live_peak_equity", cash)
    j.audit("live_baseline", {"equity": cash, "legacy_excluded": legacy})
    return True


# ---------------- order placement ----------------

# HTTP answers that mean the exchange rejected the order outright (nothing placed).
# Timeouts, 5xx and 409 (possible duplicate) stay UNKNOWN and stop trading.
DEFINITE_REJECT = {400, 401, 403, 404, 410, 422, 429}

def execute(client, j: Journal, opp, validated_count, code=None, engine=None, cfg=STRATEGY):
    """Try to buy `validated_count` of opp's side. Returns (status, detail)."""
    if effective_mode() != "live":
        return "BLOCKED", "not in live mode"
    if KILL_SWITCH.exists():
        return "BLOCKED", "kill switch is ON"
    proposal = {"ticker": opp["ticker"], "side": opp["side"], "count": validated_count,
                "max_price": opp["price"], "proposal_id": f"{opp['ticker']}|{opp['side']}|{now()[:16]}"}
    if not AUTO_EXECUTE and code != approval_code(proposal):
        return "NEEDS APPROVAL", approval_code(proposal)

    coid = client_order_id(proposal)
    existing = client.request("GET", "/portfolio/orders", auth=True,
                              params={"ticker": opp["ticker"], "limit": 200}).get("orders", [])
    if any(o.get("client_order_id") == coid for o in existing):
        return "BLOCKED", "duplicate: an order for this proposal already exists"

    ask, size = best_ask(client.get_orderbook(opp["ticker"]), opp["side"])
    if ask is None or ask > opp["price"] + 1e-9:
        return "BLOCKED", f"executable price {ask} above validated max {opp['price']:.2f}"
    e = evaluate(opp["side"], ask, opp["p_est"], opp["p_low"], opp["p_high"],
                 count=validated_count, slippage=cfg.slippage)
    if e.ev_conservative < cfg.min_conservative_ev:
        return "BLOCKED", f"conservative EV at executable price {e.ev_conservative:+.3f}"
    state = live_state(client, j)
    shard = int(client.get_market(opp["ticker"])["market"].get("exchange_index") or 0)
    shard_cash = float(client.get_balance(exchange_index=shard)["balance_dollars"])
    if shard_cash < e.cost * cfg.contract_step:
        return "BLOCKED", (f"no cash on exchange shard {shard} (${shard_cash:.2f}); "
                           f"account cash ${state.cash:.2f} sits on other shards")
    state = dataclasses.replace(state, cash=min(state.cash, shard_cash))
    d = (engine or RiskEngine()).size(state, opp["ticker"], opp["event_ticker"], opp["side"],
                                      e.cost, min(validated_count, size), cfg.contract_step)
    if not d.ok:
        return "BLOCKED", f"risk engine (real account): {d.reasons}"
    # Fees round up per order, so re-size with the fee at the final count.
    e2 = evaluate(opp["side"], ask, opp["p_est"], opp["p_low"], opp["p_high"],
                  count=d.max_count, slippage=cfg.slippage)
    d = (engine or RiskEngine()).size(state, opp["ticker"], opp["event_ticker"], opp["side"],
                                      e2.cost, d.max_count, cfg.contract_step)
    if not d.ok:
        return "BLOCKED", f"risk engine (real account, after fee rounding): {d.reasons}"
    count = d.max_count

    body = v2_order_body(opp["ticker"], opp["side"], count, opp["price"], coid)
    j.audit("live_order_send", {"body": body, "ev": e.dict()})
    try:
        r = client.request("POST", "/portfolio/events/orders", auth=True, body=body)
    except Exception as exc:
        resp = getattr(exc, "response", None)
        detail = getattr(resp, "text", "")[:300]
        code = getattr(resp, "status_code", None)
        j.audit("live_order_error", {"client_order_id": coid, "error": str(exc), "status": code, "body": detail})
        if code in DEFINITE_REJECT:
            # The exchange answered and refused the order: nothing was placed.
            return "REJECTED", f"exchange refused the order (HTTP {code}) {detail}"
        return "UNKNOWN", f"request failed ({exc}) {detail}; reconcile client_order_id {coid} before anything else"

    filled = float(r.get("fill_count") or 0)
    j.audit("live_order_result", r)
    if filled > 0:
        avg = float(r.get("average_fill_price") or 0)          # YES-leg price
        price = avg if opp["side"] == "yes" else 1 - avg
        fee = float(r.get("average_fee_paid") or 0) * filled
        j.insert("trades", dict(
            ts=now(), mode="live", ticker=opp["ticker"], event_ticker=opp["event_ticker"],
            grp=opp["event_ticker"], category=opp["category"], side=opp["side"], count=filled,
            price=price, fee=fee, slippage=0.0, cost=price + fee / filled, p_est=opp["p_est"],
            p_low=opp["p_low"], p_high=opp["p_high"], market_mid=opp["market_mid"], ev=e.ev,
            thesis=f"order {r.get('order_id')}", sources=opp["sources"]))
    return ("FILLED" if filled > 0 else "NOT FILLED"), r


# ---------------- early exit (sell what we hold) ----------------

def sell(client, j: Journal, trade, min_price, reason):
    """Sell an open live position now, IOC, at no worse than `min_price` for our side.
    reduce_only guarantees the order can only shrink the position, never open a new one.
    Returns (status, detail). Partial fills split the journal row."""
    if effective_mode() != "live":
        return "BLOCKED", "not in live mode"
    side, count = trade["side"], round(trade["count"], 2)
    if side == "yes":
        body_side, yes_price = "ask", min_price                # sell YES at >= min_price
    else:
        body_side, yes_price = "bid", 1 - min_price            # sell NO = buy YES at <= 1 - min NO price
    coid = "ka-x-" + uuid.uuid5(uuid.NAMESPACE_URL, f"exit/{trade['id']}/{now()[:16]}").hex[:22]
    body = {"ticker": trade["ticker"], "side": body_side, "count": f"{count:.2f}",
            "price": f"{yes_price:.4f}", "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross", "client_order_id": coid,
            "reduce_only": True, "cancel_order_on_pause": True}
    j.audit("live_exit_send", {"trade_id": trade["id"], "body": body, "reason": reason})
    try:
        r = client.request("POST", "/portfolio/events/orders", auth=True, body=body)
    except Exception as exc:
        resp = getattr(exc, "response", None)
        code, detail = getattr(resp, "status_code", None), getattr(resp, "text", "")[:300]
        j.audit("live_exit_error", {"trade_id": trade["id"], "status": code, "body": detail})
        if code in DEFINITE_REJECT:
            return "REJECTED", f"exchange refused the exit (HTTP {code}) {detail}"
        return "UNKNOWN", f"exit request failed ({exc}) {detail}; reconcile client_order_id {coid}"
    filled = float(r.get("fill_count") or 0)
    j.audit("live_exit_result", r)
    if filled <= 0:
        return "NOT FILLED", r
    avg = float(r.get("average_fill_price") or 0)
    exit_px = avg if side == "yes" else 1 - avg
    fee = float(r.get("average_fee_paid") or 0) * filled
    pnl = round(exit_px * filled - fee - trade["cost"] * filled, 4)
    if filled + 1e-9 < count:      # keep the unsold part open as its own row
        rest = {k: trade[k] for k in trade.keys() if k not in ("id",)}
        rest.update(count=round(count - filled, 2), status="open")
        j.insert("trades", rest)
    j.update("trades", trade["id"], count=filled, status="closed", exit_price=exit_px, pnl=pnl,
             closed_ts=now(), notes=f"sold early: {reason}; order {r.get('order_id')}")
    return "SOLD", {"filled": filled, "exit_price": round(exit_px, 4), "pnl": pnl, "order_id": r.get("order_id")}
