"""Approval-controlled live execution. NOT called by the scanner or any scheduler.

A live order is sent only when ALL of these hold:
  * KALSHI_AGENT_MODE=live and the kill switch file is absent
  * the person passes the exact approval code printed for this proposal
  * a fresh order-book check shows the price is still at or below the approved max
  * EV recomputed at the executable price still passes the quant checks
  * the risk engine, using the REAL account state, still allows the size
  * no order with the same client_order_id already exists (duplicate guard)
Orders are limit orders only. A failed request is reconciled, never blindly retried.

This module has not yet been exercised against the live order endpoint.
"""

import hashlib
import uuid

from .config import KILL_SWITCH, MODE
from .ev import evaluate
from .risk import PortfolioState, Position, RiskEngine


def approval_code(p):
    raw = f"{p['ticker']}|{p['side']}|{p['count']}|{p['max_price']:.2f}"
    return hashlib.sha256(raw.encode()).hexdigest()[:8]


def client_order_id(p):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"kalshi-agent/{p['proposal_id']}"))


def best_ask(orderbook, side):
    """Our buy price on `side` = 1 - best bid on the other side."""
    ob = orderbook.get("orderbook_fp") or orderbook.get("orderbook", {})
    other = ob.get("no_dollars" if side == "yes" else "yes_dollars") or []
    if not other:
        return None, 0.0
    price, size = max(((float(p), float(s)) for p, s in other), key=lambda x: x[0])
    return round(1 - price, 4), size


def live_state(client, peak_equity, day_start, week_start):
    bal = client.get_balance()
    cash = float(bal["balance_dollars"])
    equity = cash + float(bal.get("portfolio_value_dollars", 0))
    pos = client.get_positions().get("market_positions", [])
    open_ = [Position(p["ticker"], p["ticker"].rsplit("-", 1)[0], "yes", float(p["position_fp"]),
                      float(p["market_exposure_dollars"])) for p in pos]
    return PortfolioState(equity, cash, peak_equity, day_start, week_start, open_)


def execute(client, proposal, code, peak_equity, day_start, week_start, engine=None):
    """Returns (status, detail). Never raises after an order may have been sent."""
    if MODE != "live":
        return "BLOCKED", "KALSHI_AGENT_MODE is not 'live'"
    if KILL_SWITCH.exists():
        return "BLOCKED", "kill switch is ON"
    if code != approval_code(proposal):
        return "BLOCKED", "approval code does not match this exact proposal"
    if float(proposal["count"]) != int(proposal["count"]):
        return "BLOCKED", "live orders use whole contracts"

    coid = client_order_id(proposal)
    existing = client.request("GET", "/portfolio/orders", auth=True,
                              params={"ticker": proposal["ticker"], "limit": 200}).get("orders", [])
    if any(o.get("client_order_id") == coid for o in existing):
        return "BLOCKED", "an order for this proposal already exists (duplicate guard)"

    ask, size = best_ask(client.get_orderbook(proposal["ticker"]), proposal["side"])
    if ask is None or ask > proposal["max_price"]:
        return "BLOCKED", f"executable price {ask} is above approved max {proposal['max_price']}"
    e = evaluate(proposal["side"], ask, proposal["p_est"], proposal["p_low"], proposal["p_high"],
                 count=proposal["count"])
    if e.ev_conservative <= 0:
        return "BLOCKED", f"conservative EV at executable price is {e.ev_conservative:+.3f}"
    state = live_state(client, peak_equity, day_start, week_start)
    d = (engine or RiskEngine()).size(state, proposal["ticker"], proposal["event_ticker"],
                                      proposal["side"], e.cost, proposal["count"], step=1)
    if not d.ok or d.max_count < proposal["count"]:
        return "BLOCKED", f"risk engine: {d.reasons}"

    body = {"ticker": proposal["ticker"], "action": "buy", "side": proposal["side"],
            "count": int(proposal["count"]), "type": "limit", "client_order_id": coid,
            f"{proposal['side']}_price": int(round(proposal["max_price"] * 100))}
    try:
        return "SENT", client.request("POST", "/portfolio/orders", auth=True, body=body)
    except Exception as exc:
        # Do not retry: the order may have reached the exchange. Reconcile by client_order_id.
        return "UNKNOWN", f"request failed ({exc}); check orders for client_order_id {coid} before doing anything"
