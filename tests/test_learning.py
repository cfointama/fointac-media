from kalshi_agent import learning
from kalshi_agent.db import Journal


def s(win, p, m, seg="weather"):
    return dict(segment=seg, win=win, p_est=p, market=m, pnl=(1 - m - 0.02) if win else -(m + 0.02),
                staked=m + 0.02, fee=0.01, gap=p - m)


def test_gate_needs_evidence_accuracy_and_profit():
    assert learning.gate(learning.stats([s(True, .9, .5)] * 5))[0] == "SHADOW"            # too few
    worse = [s(True, .6, .9)] * 20 + [s(False, .6, .1)] * 20                               # market sharper
    assert learning.gate(learning.stats(worse))[0] == "SHADOW"
    good = [s(True, .8, .5)] * 24 + [s(False, .8, .5)] * 6                                 # beats market, profits
    assert learning.gate(learning.stats(good))[0] == "SHADOW"                              # but only 30 < 100
    v, why = learning.gate(learning.stats(good * 4))
    assert v == "LIVE", why
    # beats the market on accuracy but ROI after fees is under +3%: stays SHADOW
    thin = [s(True, .55, .5)] * 53 + [s(False, .45, .5)] * 47
    st = learning.stats(thin)
    assert st["brier_model"] < st["brier_market"] and 0 < st["roi"] < learning.MIN_ROI
    assert learning.gate(st)[0] == "SHADOW"


def test_segments():
    assert learning.segment("KXBTC15M-26DEC081000-00") == "btc15m"
    assert learning.segment("KXBTCD-26DEC0817-T47000") == "crypto_daily"
    assert learning.segment("KXHIGHNY-26DEC08-T54", "weather") == "weather"


def test_shadow_is_recorded_once_and_never_live(tmp_path):
    j = Journal(tmp_path / "j.db")
    o = dict(ticker="KXHIGHNY-26DEC08-T54", event_ticker="KXHIGHNY-26DEC08", category="weather", side="no",
             price=0.30, p_est=0.6, p_low=0.5, p_high=0.7, market_mid=0.29, ev=0.2, sources=[])
    assert learning.open_shadow(j, o, 2, "test")
    assert learning.open_shadow(j, o, 2, "test") is None
    rows = j.rows("SELECT * FROM trades")
    assert len(rows) == 1 and rows[0]["mode"] == "shadow"


def test_gatekeeper_defaults_to_shadow_without_history(tmp_path):
    j = Journal(tmp_path / "j.db")
    assert learning.Gatekeeper(j).check("KXBTC15M-26DEC081000-00")[0] == "SHADOW"


def test_trade_size_does_not_outweigh_backtest(tmp_path):
    j = Journal(tmp_path / "j.db")
    for i in range(2):   # two big shadow wins
        j.insert("trades", dict(ts="2026-12-09T20:00:00+00:00", mode="shadow", ticker=f"KXBTC15M-W{i}-00",
                                category="crypto", side="no", count=4.0, price=0.42, fee=0.08, cost=0.45,
                                p_est=0.52, p_low=0.5, market_mid=0.41, status="settled", result="no",
                                pnl=2.4))
    s = learning.trade_samples(j)
    assert all(abs(x["pnl"] - 0.6) < 1e-9 and abs(x["staked"] - 0.45) < 1e-9 for x in s)
