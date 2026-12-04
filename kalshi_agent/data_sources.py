"""External data, each result carrying its source URL and fetch time."""

import time
from datetime import datetime, timedelta, timezone

import requests

from .config import USER_AGENT

_S = requests.Session()
_S.headers["User-Agent"] = USER_AGENT


def _now():
    return datetime.now(timezone.utc)


def _get(url, params=None, tries=3):
    for i in range(tries):
        try:
            r = _S.get(url, params=params, timeout=20)
            if r.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"{r.status_code}")
            r.raise_for_status()
            return r.json()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(1.5 * (i + 1))


def source(name, url, value, observed_at=None):
    return {"name": name, "url": url, "value": value,
            "fetched_at": _now().isoformat(timespec="seconds"),
            "observed_at": observed_at}


# ---------------- Weather (NWS, api.weather.gov) ----------------

def nws_hourly_forecast(lat, lon):
    pts = _get(f"https://api.weather.gov/points/{lat},{lon}")
    url = pts["properties"]["forecastHourly"]
    fc = _get(url)
    periods = [(p["startTime"], p["temperature"], p["temperatureUnit"]) for p in fc["properties"]["periods"]]
    return source("NWS hourly forecast", url, periods, fc["properties"].get("updateTime")
                  or fc["properties"].get("generatedAt"))


def nws_observations(station, start_iso):
    url = f"https://api.weather.gov/stations/{station}/observations"
    data = _get(url, params={"start": start_iso})
    obs = []
    for f in data.get("features", []):
        p = f["properties"]
        t = p.get("temperature", {}).get("value")
        if t is not None:
            obs.append((p["timestamp"], t * 9 / 5 + 32))
    obs.sort()
    last = obs[-1][0] if obs else None
    return source(f"NWS observations {station}", url, obs, last)


# ---------------- Crypto ----------------

def coinbase_spot(symbol):
    url = f"https://api.coinbase.com/v2/prices/{symbol}-USD/spot"
    return source("Coinbase spot", url, float(_get(url)["data"]["amount"]), _now().isoformat(timespec="seconds"))


def kraken_spot(symbol):
    pair = {"BTC": "XBTUSD", "ETH": "ETHUSD"}[symbol]
    url = "https://api.kraken.com/0/public/Ticker"
    res = _get(url, params={"pair": pair})["result"]
    val = float(next(iter(res.values()))["c"][0])
    return source("Kraken last trade", f"{url}?pair={pair}", val, _now().isoformat(timespec="seconds"))


def deribit_dvol(symbol):
    """Deribit DVOL: 30-day implied volatility index, in annualized %."""
    url = "https://www.deribit.com/api/v2/public/get_volatility_index_data"
    end = int(time.time() * 1000)
    data = _get(url, params={"currency": symbol, "start_timestamp": end - 3 * 3600_000,
                             "end_timestamp": end, "resolution": "60"})
    rows = data["result"]["data"]  # [ts, open, high, low, close]
    ts, close = rows[-1][0], rows[-1][4]
    return source("Deribit DVOL", f"{url}?currency={symbol}", float(close),
                  datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat(timespec="seconds"))


def coinbase_minute_closes(symbol, minutes=60):
    """Last `minutes` one-minute closes from Coinbase Exchange, oldest first."""
    url = f"https://api.exchange.coinbase.com/products/{symbol}-USD/candles"
    end = _now()
    start = end - timedelta(minutes=minutes + 10)
    # An explicit range is required: without it Coinbase serves a cached copy minutes old.
    rows = _get(url, params={"granularity": 60, "start": start.isoformat(timespec="seconds"),
                             "end": end.isoformat(timespec="seconds")})   # [time, low, high, open, close, vol]
    rows = sorted(rows, key=lambda r: r[0])[-(minutes + 1):]
    closes = [float(r[4]) for r in rows]
    return source("Coinbase 1-min candles", f"{url}?granularity=60", closes,
                  datetime.fromtimestamp(rows[-1][0], timezone.utc).isoformat(timespec="seconds"))
