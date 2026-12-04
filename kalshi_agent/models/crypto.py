"""BTC/ETH price-at-time model for KXBTCD / KXBTC / KXETHD / KXETH markets.

Settlement = 60-second average of CF Benchmarks' real-time index before close.
Model: lognormal, zero drift, spot = average of Coinbase and Kraken.
Volatility = the HIGHER of Deribit's DVOL (30-day implied) and BTC/ETH's realized
volatility over the last hour of 1-minute Coinbase returns. (Dec 4: realized ran at
130-140% while DVOL said 80-89%; the implied-only model was overconfident and 4 of
5 trades priced at ~0.99 lost.) Scenarios span 0.8x the lower to 1.5x the higher.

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
BASIS = (-0.0015, 0.0, 0.0015)


class CryptoInputs:
    def __init__(self, symbol):
        self.symbol = symbol
        self.cb = ds.coinbase_spot(symbol)
        self.kr = ds.kraken_spot(symbol)
        self.dvol = ds.deribit_dvol(symbol)
        self.candles = ds.coinbase_minute_closes(symbol, 60)
        self.spot = (self.cb["value"] + self.kr["value"]) / 2
        self.disagreement = abs(self.cb["value"] - self.kr["value"]) / self.spot
        c = self.candles["value"]
        rets = [math.log(b / a) for a, b in zip(c, c[1:]) if a > 0 and b > 0]
        if len(rets) < 30:
            raise ValueError(f"only {len(rets)} one-minute returns available")
        self.iv = self.dvol["value"] / 100
        self.rv = (sum(r * r for r in rets) / len(rets)) ** 0.5 * math.sqrt(365 * 24 * 60)
        self.sigma = max(self.iv, self.rv)
        self.sigma_lo = min(self.iv, self.rv)
        self.sources = [self.cb, self.kr, self.dvol, self.candles]

    def _cdf(self, years, sigma, basis):
        s0 = self.spot * (1 + basis)
        sd = sigma * math.sqrt(years)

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
        vols = (0.8 * self.sigma_lo, self.sigma, 1.5 * self.sigma)
        vals = [strike_prob(self._cdf(years, v, b), strike_type, floor, cap) for v in vols for b in BASIS]
        p = strike_prob(self._cdf(years, self.sigma, 0.0), strike_type, floor, cap)
        return p, min(vals), max(vals)

    def summary(self):
        return {"spot": round(self.spot, 2), "coinbase": self.cb["value"], "kraken": self.kr["value"],
                "spot_disagreement": round(self.disagreement, 5), "dvol_pct": self.dvol["value"],
                "realized_vol_pct": round(self.rv * 100, 1), "model_vol_pct": round(self.sigma * 100, 1)}
