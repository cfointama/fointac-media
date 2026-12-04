from kalshi_agent import notify
from kalshi_agent.ev import evaluate


def test_no_webhook_means_no_post(monkeypatch):
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    ok, msg = notify.post_slack("hi")
    assert not ok and "not set" in msg


def test_rejects_non_slack_url(monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://example.com/steal")
    assert not notify.post_slack("hi")[0]


def test_posts_and_never_echoes_url(monkeypatch):
    secret = "https://hooks.slack.com/services/T000/B000/SECRET"
    sent = {}

    class R:
        ok, status_code = True, 200

    def fake_post(url, json, timeout):
        sent.update(url=url, json=json)
        return R()

    monkeypatch.setenv("SLACK_WEBHOOK_URL", secret)
    monkeypatch.setattr(notify.requests, "post", fake_post)
    ok, msg = notify.post_slack("hello")
    assert ok and sent["json"] == {"text": "hello"} and "SECRET" not in msg


def test_scan_summary_no_trade_and_trade():
    assert "NO TRADE" in notify.scan_summary("ab", "paper", [], [], {})
    o = {"ticker": "KXHIGHNY-26DEC04-B58.5", "side": "yes", "price": 0.3}
    v = {"decision": "PAPER TRADE", "count": 1.2, "ev": evaluate("yes", 0.3, 0.45, 0.4, 0.5)}
    s = notify.scan_summary("ab", "paper", [(o, v)], ["drawdown"], {"weather/quant: x": 3})
    assert "PAPER YES" in s and "suspended" in s and "max loss $" in s
