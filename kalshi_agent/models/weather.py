"""Daily high temperature model for Kalshi KXHIGH* markets.

final high = max(observed high so far today, high over the rest of the day)
rest-of-day high ~ Normal(NWS hourly forecast max + bias, sd)

Assumptions (to be calibrated by backtesting, see README):
  * bias: hourly forecasts sample on the hour and miss peaks between hours, so the
    true max tends to run slightly above the hourly max. Base +0.5F, scenarios -1 to +1.5.
  * sd: base 2.0F for the same day, scaled down as fewer hours remain;
    scenarios 0.75x to 1.5x.
  * Kalshi settles on The Weather Company's figure; NWS can differ by a degree,
    which the scenarios are meant to cover.
"""

import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .. import data_sources as ds
from . import norm_cdf, strike_prob

# series -> (station used for settlement, lat, lon, timezone)
STATIONS = {
    "KXHIGHNY": ("KNYC", 40.7790, -73.9692, "America/New_York"),
    "KXHIGHCHI": ("KMDW", 41.7860, -87.7524, "America/Chicago"),
    "KXHIGHMIA": ("KMIA", 25.7881, -80.3169, "America/New_York"),
    "KXHIGHAUS": ("KAUS", 30.1945, -97.6699, "America/Chicago"),
    "KXHIGHLAX": ("KLAX", 33.9382, -118.3866, "America/Los_Angeles"),
    "KXHIGHDEN": ("KDEN", 39.8466, -104.6562, "America/Denver"),
    "KXHIGHPHIL": ("KPHL", 39.8733, -75.2268, "America/New_York"),
}

SCENARIOS = [(b, s) for b in (-1.0, 0.5, 1.5) for s in (0.75, 1.0, 1.5)]
BASE = (0.5, 1.0)


class WeatherInputs:
    """Fetches everything for one city-day once; reused for all its strikes."""

    def __init__(self, series, day_str):
        station, lat, lon, tz = STATIONS[series]
        self.series, self.station, self.tz = series, station, ZoneInfo(tz)
        # Climate day = local standard time midnight to midnight.
        self.day = datetime.strptime(day_str, "%y%b%d").date()
        start = datetime.combine(self.day, datetime.min.time(), self.tz)
        end = start + timedelta(days=1)
        now = datetime.now(self.tz)

        self.forecast = ds.nws_hourly_forecast(lat, lon)
        rest = [t for (st, t, u) in self.forecast["value"]
                if max(start, now) <= datetime.fromisoformat(st) < end]
        self.obs = ds.nws_observations(station, start.astimezone(ZoneInfo("UTC")).isoformat()) \
            if now > start else None
        obs_vals = [t for (ts, t) in (self.obs["value"] if self.obs else [])
                    if datetime.fromisoformat(ts) < end]
        self.obs_max = max(obs_vals) if obs_vals else None
        self.fc_rest_max = max(rest) if rest else None
        self.hours_left = max(0.0, (end - max(now, start)).total_seconds() / 3600)
        self.sources = [self.forecast] + ([self.obs] if self.obs else [])

    def _cdf(self, bias, sd_mult):
        """P(final high, rounded to whole degrees, <= x)."""
        sd = sd_mult * max(0.7, 2.0 * math.sqrt(min(self.hours_left, 16) / 16))
        mu = None if self.fc_rest_max is None else self.fc_rest_max + bias
        obs = self.obs_max

        def cdf(x):
            edge = x + 0.5  # integer x covers continuous values below x + 0.5
            if obs is not None and round(obs) > x:
                return 0.0
            return 1.0 if mu is None else norm_cdf((edge - mu) / sd)
        return cdf

    def prob(self, strike_type, floor, cap):
        if self.fc_rest_max is None and self.obs_max is None:
            raise ValueError("no forecast or observations")
        vals = [strike_prob(self._cdf(b, s), strike_type, floor, cap, discrete=True)
                for b, s in SCENARIOS]
        p = strike_prob(self._cdf(*BASE), strike_type, floor, cap, discrete=True)
        return p, min(vals), max(vals)

    def summary(self):
        return {"station": self.station, "day": str(self.day), "obs_max_so_far": self.obs_max,
                "nws_rest_of_day_max": self.fc_rest_max, "hours_left": round(self.hours_left, 1)}
