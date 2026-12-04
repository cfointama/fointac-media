import math

from kalshi_agent import paper
from kalshi_agent.db import Journal
from kalshi_agent.fees import taker_fee


class FakeClient:
    def __init__(self, results):
        self.results = results

    def get_market(self, ticker):
        return {"market": {"ticker": ticker, "result": self.results.get(ticker, "")}}


def test_paper_open_settle_cycle(tmp_path):
    j = Journal(tmp_path / "j.db")
    j.set("paper_start_equity", 100.0)
    opp = dict(ticker="KXHIGHNY-26DEC04-B58.5", event_ticker="KXHIGHNY-26DEC04", category="weather",
               side="yes", price=0.30, slippage=0.01, p_est=0.45, p_low=0.40, p_high=0.5,
               market_mid=0.31, ev=0.1, sources=[])
    paper.open_trade(j, opp, 1.5, "test")
    s = paper.paper_state(j)
    cost = 1.5 * 0.30 + taker_fee(1.5, 0.30) + 1.5 * 0.01
    assert math.isclose(s.open[0].worst_case_loss, cost)
    assert math.isclose(s.cash, 100 - cost)

    assert paper.settle_trades(j, FakeClient({})) == []           # not settled yet
    done = paper.settle_trades(j, FakeClient({"KXHIGHNY-26DEC04-B58.5": "yes"}))
    assert math.isclose(done[0][3], 1.5 - cost)
    s = paper.paper_state(j)
    assert s.open == [] and math.isclose(s.equity, 100 + 1.5 - cost)
    assert j.rows("SELECT count(*) n FROM audit_log")[0]["n"] == 2
