"""A small client for the Kalshi Trade API (v2).

Public market data works with no account. Account endpoints (balance,
positions, orders) need a Kalshi API key:

  1. In Kalshi, go to Account & security -> API Keys and create a key.
  2. Kalshi shows a Key ID and downloads a private key file (.pem) once.
  3. Set these environment variables (never commit the key file):
       export KALSHI_API_KEY_ID="your-key-id"
       export KALSHI_PRIVATE_KEY_PATH="/path/to/kalshi-key.pem"

Usage:
  python kalshi_client.py markets          # list a few open markets
  python kalshi_client.py market TICKER    # one market's details
  python kalshi_client.py balance          # your balance (needs API key)
  python kalshi_client.py positions        # your positions (needs API key)
"""

import base64
import json
import os
import sys
import time
from urllib.parse import urlparse

import requests

PROD_URL = "https://api.elections.kalshi.com/trade-api/v2"
DEMO_URL = "https://demo-api.kalshi.co/trade-api/v2"


class KalshiClient:
    def __init__(self, base_url=None, key_id=None, private_key_path=None):
        self.base_url = base_url or os.environ.get("KALSHI_BASE_URL", PROD_URL)
        self.key_id = key_id or os.environ.get("KALSHI_API_KEY_ID")
        key_path = private_key_path or os.environ.get("KALSHI_PRIVATE_KEY_PATH")
        self.private_key = self._load_key(key_path) if key_path else None
        self.session = requests.Session()

    @staticmethod
    def _load_key(path):
        from cryptography.hazmat.primitives import serialization

        with open(path, "rb") as f:
            return serialization.load_pem_private_key(f.read(), password=None)

    def _auth_headers(self, method, path):
        """Kalshi signs timestamp + METHOD + path (no query).

        RSA keys sign with RSA-PSS SHA-256; Ed25519 keys sign the message directly.
        """
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ed25519, padding

        if not (self.key_id and self.private_key):
            raise RuntimeError(
                "This endpoint needs an API key: set KALSHI_API_KEY_ID and "
                "KALSHI_PRIVATE_KEY_PATH (see the top of this file)."
            )
        timestamp = str(int(time.time() * 1000))
        message = (timestamp + method.upper() + path).encode()
        if isinstance(self.private_key, ed25519.Ed25519PrivateKey):
            signature = self.private_key.sign(message)
        else:
            signature = self.private_key.sign(
                message,
                padding.PSS(
                    mgf=padding.MGF1(hashes.SHA256()),
                    salt_length=padding.PSS.DIGEST_LENGTH,
                ),
                hashes.SHA256(),
            )
        return {
            "KALSHI-ACCESS-KEY": self.key_id,
            "KALSHI-ACCESS-TIMESTAMP": timestamp,
            "KALSHI-ACCESS-SIGNATURE": base64.b64encode(signature).decode(),
        }

    def request(self, method, endpoint, auth=False, params=None, body=None):
        url = self.base_url + endpoint
        for attempt in range(5):
            headers = {"Content-Type": "application/json"}
            if auth:
                headers.update(self._auth_headers(method, urlparse(url).path))
            resp = self.session.request(
                method, url, headers=headers, params=params, json=body, timeout=30
            )
            # Retry rate limits and server errors on reads only; never blindly
            # resend an order (the caller must reconcile first).
            if method.upper() == "GET" and resp.status_code in (429, 500, 502, 503, 504) and attempt < 4:
                time.sleep(0.5 * 2 ** attempt)
                continue
            resp.raise_for_status()
            return resp.json()

    # --- Public market data ---
    def get_markets(self, limit=10, status="open", **filters):
        return self.request("GET", "/markets", params={"limit": limit, "status": status, **filters})

    def get_market(self, ticker):
        return self.request("GET", f"/markets/{ticker}")

    def get_events(self, limit=10, **filters):
        return self.request("GET", "/events", params={"limit": limit, **filters})

    def get_orderbook(self, ticker):
        return self.request("GET", f"/markets/{ticker}/orderbook")

    # --- Your account (needs API key) ---
    def get_balance(self, exchange_index=None):
        """Account balance. Kalshi keeps a separate cash balance per exchange shard
        (0 default/weather, 1 combos, 2 crypto & commodities, 3 some sports); pass
        exchange_index to get the cash that can pay for orders on that shard."""
        params = None if exchange_index is None else {"exchange_index": exchange_index}
        return self.request("GET", "/portfolio/balance", auth=True, params=params)

    def get_positions(self):
        return self.request("GET", "/portfolio/positions", auth=True)

    def get_orders(self):
        return self.request("GET", "/portfolio/orders", auth=True)


def main(argv):
    client = KalshiClient()
    cmd = argv[1] if len(argv) > 1 else "markets"
    if cmd == "markets":
        # mve_filter=exclude hides the long multi-leg "combo" markets
        for m in client.get_markets(limit=10, mve_filter="exclude")["markets"]:
            bid, ask = m.get("yes_bid_dollars"), m.get("yes_ask_dollars")
            print(f"{m['ticker']:<45} yes ${bid} / ${ask}  {m.get('title', '')[:50]}")
    elif cmd == "market" and len(argv) > 2:
        print(json.dumps(client.get_market(argv[2]), indent=2))
    elif cmd == "balance":
        bal = client.get_balance()
        print(f"Balance: ${bal['balance'] / 100:.2f}")
    elif cmd == "positions":
        print(json.dumps(client.get_positions(), indent=2))
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv)
