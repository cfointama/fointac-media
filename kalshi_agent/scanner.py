"""Market scanner: pull open markets in supported series, price both YES and NO
with the independent models, and emit opportunity records."""

from datetime import datetime, timedelta, timezone

from .config import STRATEGY
from .ev import evaluate
from .models.crypto import SERIES_SYMBOL, CryptoInputs
from .models.crypto_fast import FastBTCInputs
from .models.weather import STATIONS, WeatherInputs

WEATHER_SERIES = list(STATIONS)
CRYPTO_SERIES = list(SERIES_SYMBOL)


def _f(x):
    return float(x) if x not in (None, "") else 0.0


def open_markets(client, series):
    out, cursor = [], None
    while True:
        p = {"series_ticker": series, "status": "open", "limit": 1000}
        if cursor:
            p["cursor"] = cursor
        r = client.request("GET", "/markets", params=p)
        out += r["markets"]
        cursor = r.get("cursor")
        if not cursor:
            return out


def _sides(m, p_yes, p_lo, p_hi):
    """Executable buy prices for YES and NO from the top of book."""
    yes_ask, yes_bid = _f(m["yes_ask_dollars"]), _f(m["yes_bid_dollars"])
    mid = (yes_ask + yes_bid) / 2 if yes_ask > 0 and yes_bid > 0 else None
    spread = yes_ask - yes_bid if yes_ask > 0 and yes_bid > 0 else 1.0
    out = []
    if 0 < yes_ask < 1:
        out.append(("yes", yes_ask, _f(m.get("yes_ask_size_fp")), p_yes, p_lo, p_hi, mid))
    if 0 < yes_bid < 1:
        out.append(("no", round(1 - yes_bid, 4), _f(m.get("yes_bid_size_fp")),
                    1 - p_yes, 1 - p_hi, 1 - p_lo, None if mid is None else 1 - mid))
    return out, spread


def with_book_quotes(client, m):
    """Replace the market summary's top-of-book with the live order book.

    The /markets summary lags the book (BTC 15-min: 7-25c on every candidate that
    passed validation on Dec 6-9), so candidates priced from it were mostly stale
    and were blocked at the pre-send check. The book lists bids only:
    best YES bid = top of yes_dollars; best YES ask = 1 - top NO bid."""
    ob = client.get_orderbook(m["ticker"])
    ob = ob.get("orderbook_fp") or ob.get("orderbook") or {}
    yes = [(float(p), float(s)) for p, s in (ob.get("yes_dollars") or [])]
    no = [(float(p), float(s)) for p, s in (ob.get("no_dollars") or [])]
    q = dict(m)
    if yes:
        p, s = max(yes)
        q["yes_bid_dollars"], q["yes_bid_size_fp"] = f"{p:.4f}", s
    else:
        q["yes_bid_dollars"], q["yes_bid_size_fp"] = "0", 0
    if no:
        p, s = max(no)
        q["yes_ask_dollars"], q["yes_ask_size_fp"] = f"{1 - p:.4f}", s
    else:
        q["yes_ask_dollars"], q["yes_ask_size_fp"] = "0", 0
    return q


def _build(m, category, p, lo, hi, sources, model_summary, warnings, cfg):
    close = datetime.fromisoformat(m["close_time"].replace("Z", "+00:00"))
    mins = (close - datetime.now(timezone.utc)).total_seconds() / 60
    sides, spread = _sides(m, p, lo, hi)
    opps = []
    for side, price, size, pw, pl, ph, mid in sides:
        e = evaluate(side, price, pw, pl, ph, count=1, slippage=cfg.slippage)
        opps.append(dict(
            ticker=m["ticker"], event_ticker=m["event_ticker"], title=m.get("title"),
            subtitle=m.get("yes_sub_title"), category=category, side=side, price=price,
            ask_size=size, spread=spread, market_mid=mid, p_est=pw, p_low=pl, p_high=ph,
            ev=e.ev, ev_conservative=e.ev_conservative, cost=e.cost, slippage=cfg.slippage,
            minutes_to_close=mins, close_time=m["close_time"], rules=m.get("rules_primary", ""),
            sources=sources, model=model_summary, warnings=warnings))
    return opps


MACRO_SERIES = {"KXPAYROLLS": "jobs report", "KXCPI": "CPI", "KXFED": "Fed decision",
                "KXGDP": "GDP", "KXU3": "unemployment"}


def macro_calendar(client):
    """Release times of scheduled macro data, read from Kalshi's own economics
    markets (they close one minute before the release)."""
    out = set()
    for series, name in MACRO_SERIES.items():
        try:
            for m in open_markets(client, series):
                t = datetime.fromisoformat(m["close_time"].replace("Z", "+00:00"))
                out.add((name, t.replace(second=0) + timedelta(minutes=1)))
        except Exception:
            continue
    return sorted(out, key=lambda x: x[1])


def scan(client, cfg=STRATEGY, log=print):
    opps, now = [], datetime.now(timezone.utc)

    def in_window(m):
        close = datetime.fromisoformat(m["close_time"].replace("Z", "+00:00"))
        return 0 < (close - now).total_seconds() / 3600 <= cfg.max_hours_to_close

    for series in WEATHER_SERIES:
        try:
            ms = [m for m in open_markets(client, series) if in_window(m)]
            by_day = {}
            for m in ms:
                by_day.setdefault(m["event_ticker"].split("-")[1], []).append(m)
            for day, group in by_day.items():
                w = WeatherInputs(series, day)
                warn = []
                if w.obs is None and w.hours_left < 24:
                    warn.append("no station observations for a day already in progress")
                for m in group:
                    p, lo, hi = w.prob(m["strike_type"], m.get("floor_strike"), m.get("cap_strike"))
                    opps += _build(m, "weather", p, lo, hi, w.sources, w.summary(), warn, cfg)
            log(f"  {series}: {len(ms)} markets")
        except Exception as e:  # a broken feed skips the series, never guesses
            log(f"  {series}: SKIPPED ({e})")

    releases = macro_calendar(client)
    cache = {}
    for series in CRYPTO_SERIES:
        try:
            ms = [m for m in open_markets(client, series) if in_window(m)]
            sym = SERIES_SYMBOL[series]
            if sym not in cache:
                cache[sym] = CryptoInputs(sym)
            c = cache[sym]
            warn = []
            if c.disagreement > cfg.max_spot_disagreement:
                warn.append(f"Coinbase/Kraken disagree by {c.disagreement:.2%}")
            for m in ms:
                p, lo, hi = c.prob(m["strike_type"], m.get("floor_strike"), m.get("cap_strike"), m["close_time"])
                close = datetime.fromisoformat(m["close_time"].replace("Z", "+00:00"))
                ev_warn = [f"scheduled {name} release at {t:%H:%M} UTC before close: implied vol "
                           f"understates jump risk" for name, t in releases if now < t < close]
                opps += _build(m, "crypto", p, lo, hi, c.sources, c.summary(), warn + ev_warn, cfg)
            log(f"  {series}: {len(ms)} markets")
        except Exception as e:
            log(f"  {series}: SKIPPED ({e})")
    return opps


def scan_fast(client, cfg, log=print):
    """Price the open BTC 15-minute window(s). Market data is read right after the
    spot so the model and the order book describe the same moment."""
    now = datetime.now(timezone.utc)
    f = FastBTCInputs("BTC")
    warn = []
    if f.disagreement > STRATEGY.max_spot_disagreement:
        warn.append(f"Coinbase/Kraken disagree by {f.disagreement:.2%}")
    releases = macro_calendar(client)
    opps = []
    for m in open_markets(client, "KXBTC15M"):
        close = datetime.fromisoformat(m["close_time"].replace("Z", "+00:00"))
        start = datetime.fromisoformat(m["open_time"].replace("Z", "+00:00"))
        if not m.get("floor_strike") or start > now:
            continue                       # target price not fixed yet
        ev_warn = [f"scheduled {name} release at {t:%H:%M} UTC inside this window"
                   for name, t in releases if start - timedelta(minutes=1) <= t <= close]
        try:
            m = with_book_quotes(client, m)   # price from the live book, not the lagging summary
        except Exception as e:
            log(f"  {m['ticker']}: order book unavailable ({type(e).__name__}); skipped")
            continue
        p, lo, hi = f.prob(m["strike_type"], m.get("floor_strike"), m.get("cap_strike"), m["close_time"])
        summ = dict(f.summary(), target=m["floor_strike"], priced_from="order book")
        opps += _build(m, "crypto", p, lo, hi, f.sources, summ, warn + ev_warn, cfg)
    log(f"  KXBTC15M: {len(opps) // 2 or len(opps)} live window(s); spot {f.spot:.2f}")
    return opps, f
