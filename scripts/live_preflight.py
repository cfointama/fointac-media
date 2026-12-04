"""Live preflight: send one order that cannot fill (buy 1 YES at $0.01, IOC, on a
market whose ask is >= $0.50) to confirm auth and the V2 order format.
Worst case cost: $0.01. Exit code 0 only if the exchange accepted it with no fill."""
import sys, uuid
sys.path.insert(0, ".")
from kalshi_client import KalshiClient
from kalshi_agent.execution import v2_order_body

c = KalshiClient()
ms = c.request("GET", "/markets", params={"series_ticker": "KXBTCD", "status": "open", "limit": 200})["markets"]
m = next(m for m in ms if 0.5 <= float(m["yes_ask_dollars"]) <= 0.95 and float(m["yes_bid_dollars"]) > 0.05)
body = v2_order_body(m["ticker"], "yes", 1, 0.01, "ka-preflight-" + uuid.uuid4().hex[:12])
print("market", m["ticker"], "yes ask", m["yes_ask_dollars"], "body", body)
try:
    r = c.request("POST", "/portfolio/events/orders", auth=True, body=body)
except Exception as e:
    print("PREFLIGHT FAILED:", e, getattr(getattr(e, "response", None), "text", "")[:500]); sys.exit(1)
print("response", r)
ok = float(r.get("fill_count", "1")) == 0 and r.get("order_id")
print("PREFLIGHT OK" if ok else "PREFLIGHT UNEXPECTED"); sys.exit(0 if ok else 1)
