"""BTC/ETH price-at-time model for KXBTCD / KXBTC / KXETHD / KXETH markets.

Settlement = 60-second average of CF Benchmarks' real-time index before close.
Model: lognormal, zero drift, volatility from Deribit's DVOL implied-vol index,
spot = average of Coinbase and Kraken.

Known weaknesses, covered by the scenario range:
  * DVOL is 30-day implied vol; intraday vol differs (scenarios 0.8x to 1.5x).
  * Real returns have fatter tails than lognormal; the 1.5x vol scenario widens tails.
  * Exchange spot vs CF Benchmarks index basis (scenarios +/-0.15%).
"""

import math
from datetime import datetime, timezone

from .. import data_sources as ds
from . import norm_cdf, strike_prob

SERIES_SYMBOL = {"KXBTCD": "BTC", "KXBTC": "BTC", "KXETHD": "ETH", "KXETH": "ETH"}
SCENARIOS = [(v, b) for v in (0.8, 1.0, 1.5) for b in (-0.0015, 0.0, 0.0015)]


class CryptoInputs:
    def __init__(self, symbol):
        self.symbol = symbol
        self.cb = ds.coinbase_spot(symbol)
        self.kr = ds.kraken_spot(symbol)
        self.dvol = ds.deribit_dvol(symbol)
        self.spot = (self.cb["value"] + self.kr["value"]) / 2
        self.disagreement = abs(self.cb["value"] - self.kr["value"]) / self.spot
        self.sigma = self.dvol["value"] / 100
        self.sources = [self.cb, self.kr, self.dvol]

    def _cdf(self, years, vol_mult, basis):
        s0 = self.spot * (1 + basis)
        sd = self.sigma * vol_mult * math.sqrt(years)

        def cdf(x):
            if x <= 0:
                return 0.0
            if sd <= 0:
                return 1.0 if s0 <= x else 0.0
            return norm_cdf((math.log(x / s0) + 0.5 * sd * sd) / sd)
        return cdf

    def prob(self, strike_type, floor, cap, close_time):
        close = datetime.fromisoformat(close_time.replace("Z", "+00:00"))
        years = max((close - datetime.now(timezone.utc)).total_seconds(), 0) / (365 * 86400)
        vals = [strike_prob(self._cdf(years, v, b), strike_type, floor, cap) for v, b in SCENARIOS]
        p = strike_prob(self._cdf(years, 1.0, 0.0), strike_type, floor, cap)
        return p, min(vals), max(vals)

    def summary(self):
        return {"spot": round(self.spot, 2), "coinbase": self.cb["value"], "kraken": self.kr["value"],
                "spot_disagreement": round(self.disagreement, 5), "dvol_pct": self.dvol["value"]}
