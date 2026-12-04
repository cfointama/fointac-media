"""Live preflight: send orders that cannot fill to confirm auth, the V2 order format
for BOTH sides, and the shard balances. Each order is IOC at a price far from the
market (buy YES at $0.01, buy NO at $0.01), so the worst case cost is $0.01 each.
Exit code 0 only if the exchange accepted both with no fill."""
import sys, uuid
sys.path.insert(0, ".")
from kalshi_client import KalshiClient
from kalshi_agent.execution import v2_order_body

c = KalshiClient()
print("cash by shard:", {b["exchange_index"]: b["balance"] for b in c.get_balance().get("balance_breakdown", [])})
ms = c.request("GET", "/markets", params={"series_ticker": "KXBTCD", "status": "open", "limit": 200})["markets"]
m = next(m for m in ms if 0.2 <= float(m["yes_bid_dollars"]) and float(m["yes_ask_dollars"]) <= 0.8)
ok = True
for side in ("yes", "no"):
    body = v2_order_body(m["ticker"], side, 1, 0.01, "ka-preflight-" + uuid.uuid4().hex[:12])
    print(side.upper(), "market", m["ticker"], "bid/ask", m["yes_bid_dollars"], m["yes_ask_dollars"], "body", body)
    try:
        r = c.request("POST", "/portfolio/events/orders", auth=True, body=body)
    except Exception as e:
        print("  FAILED:", e, getattr(getattr(e, "response", None), "text", "")[:500]); ok = False; continue
    good = float(r.get("fill_count", "1")) == 0 and r.get("order_id")
    print("  response", r, "->", "OK" if good else "UNEXPECTED"); ok = ok and bool(good)
print("PREFLIGHT OK" if ok else "PREFLIGHT FAILED"); sys.exit(0 if ok else 1)
