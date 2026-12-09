import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kalshi_agent.config import RiskLimits
from kalshi_agent.ev import evaluate, kelly_fraction
from kalshi_agent.fees import taker_fee
from kalshi_agent.models import norm_cdf, strike_prob
from kalshi_agent.monitor import recommend
from kalshi_agent.performance import metrics
from kalshi_agent.risk import PortfolioState, Position, RiskEngine, correlation_group
from kalshi_agent.validator import validate


# ---------- fees / EV ----------

def test_taker_fee_matches_kalshi_formula_rounded_up():
    assert taker_fee(100, 0.50) == 1.75          # 0.07*100*0.25
    assert taker_fee(1, 0.50) == 0.02            # 0.0175 rounds up to a cent
    assert taker_fee(10, 0.90) == 0.07           # 0.063 -> 0.07
    assert taker_fee(0, 0.5) == 0


def test_ev_subtracts_price_fee_and_slippage():
    e = evaluate("yes", 0.60, 0.70, 0.65, 0.75, count=100, slippage=0.01)
    assert math.isclose(e.cost, 0.60 + taker_fee(100, 0.60) / 100 + 0.01)
    assert math.isclose(e.ev, 0.70 - e.cost)
    assert math.isclose(e.ev_conservative, 0.65 - e.cost)


def test_high_probability_is_not_the_same_as_positive_ev():
    e = evaluate("no", 0.97, 0.97, 0.95, 0.99)
    assert e.p_win > 0.9 and e.ev < 0


def test_kelly():
    assert kelly_fraction(0.5, 0.6) == 0
    assert math.isclose(kelly_fraction(0.6, 0.5), 0.2)


# ---------- models ----------

def test_discrete_temperature_buckets_sum_to_one():
    mu, sd = 58.3, 2.0
    cdf = lambda x: norm_cdf((x + 0.5 - mu) / sd)
    buckets = [("less", None, 56), ("between", 56, 57), ("between", 58, 59),
               ("between", 60, 61), ("between", 62, 63), ("greater", 63, None)]
    total = sum(strike_prob(cdf, t, f, c, discrete=True) for t, f, c in buckets)
    assert math.isclose(total, 1.0, abs_tol=1e-9)


def test_continuous_greater_less_complement():
    cdf = lambda x: norm_cdf((x - 100) / 5)
    assert math.isclose(strike_prob(cdf, "greater", 103, None) + strike_prob(cdf, "less", None, 103), 1)


# ---------- risk engine ----------

def state(**kw):
    base = dict(equity=100.0, cash=100.0, peak_equity=100.0, day_start_equity=100.0,
                week_start_equity=100.0, open=[])
    base.update(kw)
    return PortfolioState(**base)


@pytest.fixture
def engine(tmp_path):
    return RiskEngine(RiskLimits(max_trade_pct=0.005, max_event_pct=0.01, max_total_pct=0.05,
                                 daily_loss_pct=0.02, weekly_loss_pct=0.05, max_drawdown_pct=0.10),
                      kill_switch_path=tmp_path / "KILL")


def test_per_trade_cap(engine):
    d = engine.size(state(), "KXHIGHNY-26DEC04-B58.5", "KXHIGHNY-26DEC04", "yes", 0.25, 1000)
    assert d.ok and d.max_count * 0.25 <= 0.5 + 1e-9       # 0.5% of $100


def test_event_cap_counts_existing_exposure(engine):
    held = [Position("KXHIGHNY-26DEC04-B56.5", "KXHIGHNY-26DEC04", "yes", 1, 0.9)]
    d = engine.size(state(open=held), "KXHIGHNY-26DEC04-B58.5", "KXHIGHNY-26DEC04", "yes", 0.25, 1000)
    assert d.max_count * 0.25 <= 0.1 + 1e-9                 # $1 event cap - $0.90 used


def test_btc_markets_on_same_day_share_a_bucket():
    assert correlation_group("KXBTCD-26DEC0417-T50000", "KXBTCD-26DEC0417") == \
           correlation_group("KXBTC-26DEC0409-B50000", "KXBTC-26DEC0409")


def test_total_cap(engine):
    held = [Position(f"X{i}-A-B", f"X{i}-A", "yes", 1, 0.99) for i in range(5)]
    d = engine.size(state(open=held), "Y-A-B", "Y-A", "yes", 0.25, 1000)
    assert "total" in d.reasons[0] and d.max_count * 0.25 <= 0.05 + 1e-9   # 4.95 of $5 used


@pytest.mark.parametrize("kw,reason", [
    (dict(equity=89.0, peak_equity=100.0, day_start_equity=89.0, week_start_equity=89.0), "drawdown"),
    (dict(equity=97.9, day_start_equity=100.0), "daily"),
    (dict(equity=94.9, day_start_equity=94.9, week_start_equity=100.0), "weekly"),
])
def test_loss_limits_halt_trading(engine, kw, reason):
    d = engine.size(state(**kw), "A-B-C", "A-B", "yes", 0.25, 1)
    assert not d.ok and any(reason in r for r in d.reasons)


def test_kill_switch(engine, tmp_path):
    (tmp_path / "KILL").write_text("on")
    assert not engine.size(state(), "A-B-C", "A-B", "yes", 0.25, 1).ok


def test_no_opposite_side_in_same_market(engine):
    held = [Position("A-B-C", "A-B", "no", 1, 0.3)]
    assert not engine.size(state(open=held), "A-B-C", "A-B", "yes", 0.25, 1).ok


# ---------- validator ----------

def opp(**kw):
    t = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    o = dict(ticker="KXHIGHNY-26DEC04-B58.5", event_ticker="KXHIGHNY-26DEC04", category="weather",
             side="yes", price=0.30, ask_size=500, spread=0.02, market_mid=0.31,
             p_est=0.45, p_low=0.40, p_high=0.50, slippage=0.01, minutes_to_close=300,
             rules="according to The Weather Company", warnings=[],
             sources=[{"name": "NWS observations", "observed_at": t}])
    e = evaluate(o["side"], o["price"], o["p_est"], o["p_low"], o["p_high"])
    o["ev"] = e.ev
    o.update(kw)
    return o


def test_good_trade_passes(engine):
    v = validate(opp(market_mid=0.35), state(), engine)
    assert v["decision"] == "PAPER TRADE" and 0 < v["count"] * v["ev"].cost <= 0.5


def test_stale_data_rejected(engine):
    old = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    v = validate(opp(sources=[{"name": "Coinbase spot", "observed_at": old}]), state(), engine)
    assert v["decision"] != "PAPER TRADE" and not v["research"][0]


def test_big_gap_to_liquid_market_is_not_trusted(engine):
    v = validate(opp(market_mid=0.20, p_est=0.60, p_low=0.55, p_high=0.65,
                     ev=evaluate("yes", 0.30, 0.60, 0.55, 0.65).ev), state(), engine)
    assert not v["research"][0]


def test_thin_edge_rejected(engine):
    v = validate(opp(p_est=0.33, p_low=0.30, p_high=0.36, ev=evaluate("yes", 0.30, 0.33, 0.30, 0.36).ev),
                 state(), engine)
    assert v["decision"] != "PAPER TRADE" and not v["quant"][0]


def test_macro_event_warning_rejects(engine):
    v = validate(opp(warnings=["scheduled jobs report release"]), state(), engine)
    assert v["decision"] != "PAPER TRADE"


def test_halted_account_never_trades(engine):
    v = validate(opp(), state(equity=80.0, day_start_equity=80, week_start_equity=80), engine)
    assert v["decision"] != "PAPER TRADE"


# ---------- monitor / performance ----------

def test_monitor_exit_when_bid_beats_hold():
    assert recommend({"count": 10, "p_est": 0.6}, 0.5, 0.45, 0.70, 60)[0] == "EXIT"
    assert recommend({"count": 10, "p_est": 0.6}, 0.6, 0.55, 0.40, 60)[0] == "NO ACTION"


def test_metrics_and_brier():
    trades = [dict(status="settled", side="yes", result="yes", pnl=0.5, cost=0.5, count=1, p_est=0.8,
                   market_mid=0.5, category="weather", closed_ts="2026-01-01"),
              dict(status="settled", side="yes", result="no", pnl=-0.5, cost=0.5, count=1, p_est=0.6,
                   market_mid=0.5, category="weather", closed_ts="2026-01-02")]
    m = metrics(trades, 100)
    assert m["trades"] == 2 and m["win_rate"] == 0.5
    assert math.isclose(m["brier_model"], ((0.8 - 1) ** 2 + 0.6 ** 2) / 2)
    assert math.isclose(m["brier_market_baseline"], 0.25)


# ---------- BTC 15-minute markets (owner: up to 20% per trade) ----------

def test_fast_market_allows_20pct_per_trade_others_keep_2pct(tmp_path):
    eng = RiskEngine(RiskLimits(), kill_switch_path=tmp_path / "KILL")
    d = eng.size(state(), "KXBTC15M-26DEC041500-00", "KXBTC15M-26DEC041500", "yes", 0.50, 1000)
    assert d.ok and abs(d.max_count * 0.50 - 20.0) < 0.01           # 20% of $100
    d = eng.size(state(), "KXBTCD-26DEC0417-T50000", "KXBTCD-26DEC0417", "yes", 0.50, 1000)
    assert d.ok and d.max_count * 0.50 <= 2.0 + 1e-9                 # still 2%


def test_fast_window_is_its_own_group_and_total_cap_80pct(tmp_path):
    eng = RiskEngine(RiskLimits(), kill_switch_path=tmp_path / "KILL")
    held = [Position("KXBTC15M-26DEC041500-00", "KXBTC15M-26DEC041500", "yes", 40, 20.0),
            Position("X-A-B", "X-A", "yes", 1, 55.0)]
    d = eng.size(state(open=held), "KXBTC15M-26DEC041500-00", "KXBTC15M-26DEC041500", "yes", 0.5, 1000)
    assert not d.ok                                                   # window already at 20%
    d = eng.size(state(open=held), "KXBTC15M-26DEC041515-15", "KXBTC15M-26DEC041515", "yes", 0.5, 1000)
    assert d.ok and d.max_count * 0.5 <= 5.0 + 1e-9                   # only 80% - 75% left in total


def test_new_loss_stops(tmp_path):
    eng = RiskEngine(RiskLimits(), kill_switch_path=tmp_path / "KILL")
    assert eng.halt_reasons(state(equity=76.0, day_start_equity=100.0, week_start_equity=100.0)) == []
    assert any("daily" in r for r in eng.halt_reasons(state(equity=74.9, day_start_equity=100.0)))
    assert any("drawdown" in r for r in eng.halt_reasons(
        state(equity=59.0, peak_equity=100.0, day_start_equity=59.0, week_start_equity=59.0)))


def test_15m_strike_type():
    cdf = lambda x: norm_cdf((x - 100) / 5)
    assert math.isclose(strike_prob(cdf, "greater_or_equal", 100, None), 0.5)


def test_crypto_daily_gap_is_tighter_than_weather(engine):
    # model 0.99 vs liquid market 0.885 (Dec 4 losing trades): weather rule passes, crypto daily fails
    base = dict(p_est=0.99, p_low=0.95, p_high=1.0, price=0.89, market_mid=0.885,
                ev=evaluate("yes", 0.89, 0.99, 0.95, 1.0).ev)
    assert validate(opp(**base), state(), engine)["research"][0]
    crypto = opp(**base, ticker="KXBTCD-26DEC0417-T48199.99", event_ticker="KXBTCD-26DEC0417",
                 category="crypto", rules="CF Benchmarks")
    assert not validate(crypto, state(), engine)["research"][0]


def test_gap_check_applies_at_wide_spread(engine):
    # Dec 7: PHIL B68.5 NO model 0.76 vs market 0.10 at a wide spread slipped through
    o = opp(spread=0.07, market_mid=0.10, price=0.13, p_est=0.76, p_low=0.58, p_high=0.90,
            ev=evaluate("yes", 0.13, 0.76, 0.58, 0.90).ev)
    assert not validate(o, state(), engine)["research"][0]


def test_three_cent_spread_counts_as_liquid_despite_float_error(engine):
    # Dec 5: spread 0.99 - 0.96 (= 0.030000000000000027) let a 0.73 vs 0.035 gap through
    o = opp(spread=0.99 - 0.96, market_mid=0.035, price=0.05, p_est=0.73, p_low=0.34, p_high=0.95,
            ev=evaluate("yes", 0.05, 0.73, 0.34, 0.95).ev)
    assert not validate(o, state(), engine)["research"][0]


# ---------- BTC 15-min priced from the live order book ----------

def test_book_quotes_replace_lagging_summary():
    from kalshi_agent.scanner import with_book_quotes, _sides

    class C:
        def get_orderbook(self, t):
            return {"orderbook_fp": {"yes_dollars": [["0.4500", "10"], ["0.4400", "50"]],
                                     "no_dollars": [["0.5300", "7"], ["0.5000", "9"]]}}
    stale = {"ticker": "KXBTC15M-X", "yes_ask_dollars": "0.40", "yes_bid_dollars": "0.38"}
    q = with_book_quotes(C(), stale)
    sides, spread = _sides(q, 0.5, 0.45, 0.55)
    yes = [s for s in sides if s[0] == "yes"][0]
    no = [s for s in sides if s[0] == "no"][0]
    assert abs(yes[1] - 0.47) < 1e-9 and yes[2] == 7          # ask = 1 - best NO bid
    assert abs(no[1] - 0.55) < 1e-9 and no[2] == 10            # NO ask = 1 - best YES bid
    assert abs(spread - 0.02) < 1e-9


def test_empty_book_side_gives_no_quote():
    from kalshi_agent.scanner import with_book_quotes, _sides

    class C:
        def get_orderbook(self, t):
            return {"orderbook_fp": {"yes_dollars": [], "no_dollars": [["0.6000", "5"]]}}
    sides, _ = _sides(with_book_quotes(C(), {"ticker": "T", "yes_ask_dollars": "0.3", "yes_bid_dollars": "0.2"}),
                      0.5, 0.4, 0.6)
    assert [s[0] for s in sides] == ["yes"]
