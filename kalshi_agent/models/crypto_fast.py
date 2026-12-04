"""BTC 15-minute "up or down" model (KXBTC15M).

Settlement: YES if the 60-second average of CF Benchmarks' BRTI before the window
close is >= the 60-second average before the window open (floor_strike, known once
the window starts).

Model: lognormal, zero drift, from the current spot (Coinbase/Kraken average).
Volatility comes from two independent estimates:
  * realized: last 60 one-minute Coinbase returns (what BTC is doing right now)
  * implied:  Deribit DVOL (what options traders expect)
The final 60-second average has less variance than a point price: an average over
the last T minutes adds T/3 of variance instead of T, so effective time = time to
the averaging window + 1/3 minute.

Scenario range (not model confidence):
  * volatility from 0.8x the lower estimate to 1.5x the higher one (fat tails, jumps)
  * spot vs BRTI basis +/-0.03%
"""

import math
import statistics
from datetime import datetime, timezone

from .. import data_sources as ds
from . import norm_cdf, strike_prob

MIN_PER_YEAR = 365 * 24 * 60


class FastBTCInputs:
    def __init__(self, symbol="BTC"):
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
        self.rv_min = statistics.pstdev(rets)                  # per-minute stdev
        self.iv_min = self.dvol["value"] / 100 / math.sqrt(MIN_PER_YEAR)
        self.sources = [self.cb, self.kr, self.dvol, self.candles]

    def _cdf(self, sd_min, minutes, basis):
        s0 = self.spot * (1 + basis)
        eff = max(minutes - 1.0, 0.0) + (min(minutes, 1.0) / 3)
        sd = sd_min * math.sqrt(eff)

        def cdf(x):
            if sd <= 0:
                return 1.0 if s0 <= x else 0.0
            return norm_cdf((math.log(x / s0) + 0.5 * sd * sd) / sd)
        return cdf

    def prob(self, strike_type, floor, cap, close_time):
        close = datetime.fromisoformat(close_time.replace("Z", "+00:00"))
        minutes = max((close - datetime.now(timezone.utc)).total_seconds() / 60, 0)
        lo_v, hi_v = min(self.rv_min, self.iv_min), max(self.rv_min, self.iv_min)
        central = math.sqrt(self.rv_min * self.iv_min)          # geometric blend
        vals = [strike_prob(self._cdf(v, minutes, b), strike_type, floor, cap)
                for v in (0.8 * lo_v, central, 1.5 * hi_v) for b in (-0.0003, 0.0, 0.0003)]
        p = strike_prob(self._cdf(central, minutes, 0.0), strike_type, floor, cap)
        return p, min(vals), max(vals)

    def summary(self):
        return {"spot": round(self.spot, 2), "coinbase": self.cb["value"], "kraken": self.kr["value"],
                "spot_disagreement": round(self.disagreement, 5),
                "realized_vol_ann_pct": round(self.rv_min * math.sqrt(MIN_PER_YEAR) * 100, 1),
                "dvol_pct": self.dvol["value"]}
