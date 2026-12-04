from datetime import datetime, timedelta, timezone

import pytest

from kalshi_agent import config, execution
from kalshi_agent.db import Journal


def test_v2_body_buy_yes_and_buy_no():
    b = execution.v2_order_body("T-1", "yes", 2, 0.30, "ka-x")
    assert b["side"] == "bid" and b["price"] == "0.3000" and b["count"] == "2.00"
    assert b["time_in_force"] == "immediate_or_cancel"
    b = execution.v2_order_body("T-1", "no", 1.5, 0.86, "ka-x")
    assert b["side"] == "ask" and b["price"] == "0.1400" and b["count"] == "1.50"  # sell YES >= 0.14


def test_cutover(monkeypatch):
    cut = config.LIVE_CUTOVER
    monkeypatch.setattr(config, "MODE", "live")
    assert config.effective_mode(cut - timedelta(minutes=1)) == "paper"
    assert config.effective_mode(cut) == "live"
    monkeypatch.setattr(config, "MODE", "paper")
    assert config.effective_mode(cut + timedelta(hours=1)) == "off"   # never paper after cutover


class FakeClient:
    def __init__(self, ask_no_bid=0.14, fill="1.50"):
        self.posted = []
        self.ask_no_bid = ask_no_bid
        self.fill = fill

    def get_balance(self):
        return {"balance_dollars": "63.28"}

    def get_positions(self):
        return {"market_positions": [{"ticker": "LEGACY-1-A", "position_fp": "100", "market_exposure_dollars": "9.14"}]}

    def get_orderbook(self, t):
        # buying NO: best YES bid 0.14 -> NO ask 0.86
        return {"orderbook_fp": {"yes_dollars": [["0.1400", "500"]], "no_dollars": [["0.8500", "10"]]}}

    def request(self, method, path, auth=False, params=None, body=None):
        if method == "GET":
            return {"orders": []}
        self.posted.append((path, body))
        return {"order_id": "o1", "fill_count": self.fill, "remaining_count": "0.00",
                "average_fill_price": "0.1400", "average_fee_paid": "0.0084"}


OPP = dict(ticker="KXBTCD-26DEC0417-T53999.99", event_ticker="KXBTCD-26DEC0417", category="crypto",
           side="no", price=0.86, p_est=1.0, p_low=0.99, p_high=1.0, market_mid=0.85, sources=[])


@pytest.fixture
def live(monkeypatch, tmp_path):
    monkeypatch.setattr(execution, "effective_mode", lambda: "live")
    monkeypatch.setattr(execution, "AUTO_EXECUTE", True)
    monkeypatch.setattr(execution, "KILL_SWITCH", tmp_path / "KILL")
    j = Journal(tmp_path / "j.db")
    return j


def test_live_fill_is_journaled_and_legacy_excluded(live):
    c = FakeClient()
    assert execution.init_live_baseline(c, live)
    assert live.get("live_legacy_tickers") == ["LEGACY-1-A"]
    status, r = execution.execute(c, live, OPP, 1.5)
    assert status == "FILLED"
    path, body = c.posted[0]
    assert path == "/portfolio/events/orders" and body["side"] == "ask" and body["price"] == "0.1400"
    t = live.rows("SELECT * FROM trades WHERE mode='live'")[0]
    assert t["side"] == "no" and abs(t["price"] - 0.86) < 1e-9 and t["count"] == 1.5


def test_risk_cap_shrinks_live_order(live):
    c = FakeClient()
    execution.init_live_baseline(c, live)
    execution.execute(c, live, OPP, 50)                  # wants 50 contracts
    count = float(c.posted[0][1]["count"])
    from kalshi_agent.fees import taker_fee
    worst = count * 0.86 + taker_fee(count, 0.86) + count * 0.01
    assert 1 <= count and worst <= 0.02 * 63.28 + 1e-9   # 2% of baseline equity, fees included


def test_kill_switch_blocks(live, tmp_path):
    (tmp_path / "KILL").write_text("on")
    c = FakeClient()
    assert execution.execute(c, live, OPP, 1)[0] == "BLOCKED" and not c.posted


def test_price_moved_blocks(live):
    c = FakeClient()
    execution.init_live_baseline(c, live)
    assert execution.execute(c, live, dict(OPP, price=0.80), 1)[0] == "BLOCKED" and not c.posted


def test_without_auto_needs_approval(live, monkeypatch):
    monkeypatch.setattr(execution, "AUTO_EXECUTE", False)
    c = FakeClient()
    assert execution.execute(c, live, OPP, 1)[0] == "NEEDS APPROVAL" and not c.posted


def test_drawdown_halts_live(live):
    c = FakeClient()
    execution.init_live_baseline(c, live)
    live.set("live_peak_equity", 80.0)                   # equity 63.28 is >10% below peak
    assert execution.execute(c, live, OPP, 1)[0] == "BLOCKED" and not c.posted
