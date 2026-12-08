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
    def __init__(self, ask_no_bid=0.14, fill="1.50", shard=2, shard_cash=None, error=None):
        self.posted = []
        self.ask_no_bid = ask_no_bid
        self.fill = fill
        self.shard = shard
        self.shard_cash = {2: "63.28"} if shard_cash is None else shard_cash
        self.error = error

    def get_balance(self, exchange_index=None):
        if exchange_index is None:
            return {"balance_dollars": "63.28"}
        return {"balance_dollars": self.shard_cash.get(exchange_index, "0.0000")}

    def get_market(self, t):
        return {"market": {"ticker": t, "exchange_index": self.shard}}

    def get_positions(self):
        return {"market_positions": [{"ticker": "LEGACY-1-A", "position_fp": "100", "market_exposure_dollars": "9.14"}]}

    def get_orderbook(self, t):
        # buying NO: best YES bid 0.14 -> NO ask 0.86
        return {"orderbook_fp": {"yes_dollars": [["0.1400", "500"]], "no_dollars": [["0.8500", "10"]]}}

    def request(self, method, path, auth=False, params=None, body=None):
        if method == "GET":
            return {"orders": []}
        self.posted.append((path, body))
        if self.error:
            raise self.error
        return {"order_id": "o1", "fill_count": self.fill, "remaining_count": "0.00",
                "average_fill_price": "0.1400", "average_fee_paid": "0.0084"}


OPP = dict(ticker="KXBTCD-26DEC0417-T53999.99", event_ticker="KXBTCD-26DEC0417", category="crypto",
           side="no", price=0.86, p_est=1.0, p_low=0.99, p_high=1.0, market_mid=0.85, sources=[])


@pytest.fixture
def live(monkeypatch, tmp_path):
    monkeypatch.setattr(execution, "effective_mode", lambda: "live")
    monkeypatch.setattr(execution, "AUTO_EXECUTE", True)
    monkeypatch.setattr(execution, "KILL_SWITCH", tmp_path / "KILL")
    # Keep tests independent of the real data/KILL_SWITCH file.
    from kalshi_agent import risk
    monkeypatch.setattr(risk.RiskEngine.__init__, "__defaults__",
                        (risk.RiskEngine.__init__.__defaults__[0], tmp_path / "KILL"))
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
    live.set("live_peak_equity", 110.0)                  # equity 63.28 is >40% below peak
    assert execution.execute(c, live, OPP, 1)[0] == "BLOCKED" and not c.posted


def test_no_cash_on_market_shard_blocks_before_sending(live):
    # Weather markets live on shard 0; all cash sits on shard 2 (crypto).
    c = FakeClient(shard=0)
    execution.init_live_baseline(c, live)
    status, why = execution.execute(c, live, OPP, 1)
    assert status == "BLOCKED" and "shard 0" in why and not c.posted


def test_shard_cash_caps_size(live):
    c = FakeClient(shard_cash={2: "0.50"})
    execution.init_live_baseline(c, live)
    execution.execute(c, live, OPP, 50)
    count = float(c.posted[0][1]["count"])
    assert count * 0.86 <= 0.50


class _HTTPError(Exception):
    def __init__(self, code, text):
        super().__init__(f"{code} error")
        self.response = type("R", (), {"status_code": code, "text": text})()


def test_exchange_refusal_is_rejected_not_unknown(live):
    c = FakeClient(error=_HTTPError(400, '{"error":{"code":"insufficient_balance"}}'))
    execution.init_live_baseline(c, live)
    assert execution.execute(c, live, OPP, 1)[0] == "REJECTED"


def test_server_error_or_timeout_stays_unknown(live):
    c = FakeClient(error=_HTTPError(503, "unavailable"))
    execution.init_live_baseline(c, live)
    assert execution.execute(c, live, OPP, 1)[0] == "UNKNOWN"
    c = FakeClient(error=TimeoutError("timed out"))
    assert execution.execute(c, live, OPP, 1)[0] == "UNKNOWN"


def test_sell_is_reduce_only_ioc_and_splits_partial_fill(live):
    c = FakeClient(fill="1.00")
    execution.init_live_baseline(c, live)
    execution.execute(c, live, OPP, 1.5)                 # bought 1.5 NO @ 0.86
    t = live.rows("SELECT * FROM trades WHERE mode='live'")[0]
    t["count"] = 2.0; live.update("trades", t["id"], count=2.0)
    st, d = execution.sell(c, live, t, 0.90, "test")
    path, body = c.posted[-1]
    assert st == "SOLD" and body["reduce_only"] is True and body["time_in_force"] == "immediate_or_cancel"
    assert body["side"] == "bid" and body["price"] == "0.1000"      # sell NO >= 0.90 == buy YES <= 0.10
    rows = live.rows("SELECT * FROM trades WHERE mode='live' ORDER BY id")
    assert rows[0]["status"] == "closed" and rows[0]["count"] == 1.0
    assert rows[1]["status"] == "open" and abs(rows[1]["count"] - 1.0) < 1e-9
