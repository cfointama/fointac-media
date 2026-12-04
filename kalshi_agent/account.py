"""Read-only audit of the real Kalshi account."""

import collections


def _all(client, endpoint, key):
    out, cursor = [], None
    while True:
        p = {"limit": 200}
        if cursor:
            p["cursor"] = cursor
        r = client.request("GET", endpoint, auth=True, params=p)
        out += r.get(key, [])
        cursor = r.get("cursor")
        if not cursor:
            return out


def audit(client):
    bal = client.get_balance()
    fills = _all(client, "/portfolio/fills", "fills")
    settlements = {s["ticker"]: s for s in _all(client, "/portfolio/settlements", "settlements")}
    orders = _all(client, "/portfolio/orders", "orders")
    positions = client.request("GET", "/portfolio/positions", auth=True, params={"limit": 200})

    # P&L per market from fills cash flow plus settlement payout.
    # "sell yes" without a holding opens the economic equivalent of NO, so a
    # negative YES count pays -$1 per contract if YES wins.
    per = collections.defaultdict(lambda: {"yes": 0.0, "no": 0.0, "cash": 0.0, "fees": 0.0})
    for f in fills:
        p, c, side = per[f["ticker"]], float(f["count_fp"]), f["side"]
        sign = 1 if f["action"] == "buy" else -1
        p[side] += sign * c
        p["cash"] -= sign * c * float(f[f"{side}_price_dollars"])
        p["fees"] += float(f["fee_cost"])
    markets = []
    for t, p in per.items():
        s = settlements.get(t)
        res = s["market_result"] if s else None
        payout = p.get(res, 0.0) if res in ("yes", "no") else 0.0
        markets.append({"ticker": t, "series": t.split("-")[0], "result": res or "open",
                        "net": p["cash"] + payout - p["fees"] if s else None, "fees": p["fees"]})
    settled = [m for m in markets if m["net"] is not None]
    by_series = collections.defaultdict(lambda: {"n": 0, "net": 0.0, "wins": 0, "fees": 0.0})
    for m in settled:
        b = by_series[m["series"]]
        b["n"] += 1; b["net"] += m["net"]; b["fees"] += m["fees"]; b["wins"] += m["net"] > 0

    n_fills = len(fills)
    habits = {
        "fills": n_fills,
        "taker_share": sum(f["is_taker"] for f in fills) / n_fills if n_fills else None,
        "market_orders": sum(o["type"] == "market" for o in orders),
        "orders": len(orders),
        "first_fill": min((f["created_time"] for f in fills), default=None),
        "last_fill": max((f["created_time"] for f in fills), default=None),
        "longshot_buys_under_5c": sum(1 for f in fills if f["action"] == "buy"
                                      and float(f[f"{f['side']}_price_dollars"]) < 0.05),
    }
    return {
        "cash": float(bal["balance_dollars"]),
        "positions_value": float(bal.get("portfolio_value_dollars", 0)),
        "open_positions": positions.get("market_positions", []),
        "resting_orders": [o for o in orders if o["status"] == "resting"],
        "settled_markets": len(settled),
        "net_pnl_settled": sum(m["net"] for m in settled),
        "fees_total": sum(m["fees"] for m in markets),
        "winning_markets": sum(m["net"] > 0 for m in settled),
        "by_series": dict(by_series),
        "habits": habits,
    }
