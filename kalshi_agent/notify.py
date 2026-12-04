"""Post summaries to Slack through an incoming webhook.

The webhook URL is a secret (anyone holding it can post). It is read only from
the SLACK_WEBHOOK_URL environment variable and never logged or committed.
Failures are reported but never stop a scan.
"""

import os

import requests


def slack_enabled():
    return bool(os.environ.get("SLACK_WEBHOOK_URL"))


def post_slack(text):
    url = os.environ.get("SLACK_WEBHOOK_URL")
    if not url:
        return False, "SLACK_WEBHOOK_URL is not set"
    if not url.startswith("https://hooks.slack.com/"):
        return False, "SLACK_WEBHOOK_URL does not look like a Slack webhook"
    try:
        r = requests.post(url, json={"text": text[:3900]}, timeout=15)
        return r.ok, f"slack responded {r.status_code}"
    except Exception as exc:
        return False, f"slack post failed: {type(exc).__name__}"


def scan_summary(scan_id, mode, results, halt, tally, top=3):
    trades = [(o, v) for o, v in results if v["decision"] in ("PAPER TRADE", "LIVE TRADE")]
    watch = sum(v["decision"] == "WATCH" for _, v in results)
    real = "REAL MONEY" if mode == "live" else "no real orders"
    lines = [f"*Kalshi agent scan {scan_id}* (mode: {mode.upper()}, {real})"]
    if halt:
        lines.append(":octagonal_sign: Trading suspended: " + "; ".join(halt))
    lines.append(f"{len(results)} candidates with positive point EV -> "
                 f"{len(trades)} trades, {watch} watch, {len(results) - len(trades) - watch} rejected")
    for o, v in trades[:top]:
        e = v["ev"]
        ex = v.get("execution", ("", ""))
        tag = "PAPER" if v["decision"] == "PAPER TRADE" else f"LIVE [{ex[0]}]"
        lines.append(f"• {tag} {o['side'].upper()} `{o['ticker']}` x{v['count']:.2f} @ {o['price']:.2f} | "
                     f"P(win) {e.p_win:.2f} [{e.p_low:.2f}-{e.p_high:.2f}] | cons. EV {e.ev_conservative:+.3f}/contract | "
                     f"max loss ${v['count'] * e.cost:.2f}")
    if not trades:
        lines.append("Result: *NO TRADE*. Nothing passed research, quant and risk validation.")
    if tally:
        lines.append("Top rejection reasons: " + "; ".join(f"{k} ({n})" for k, n in
                                                         sorted(tally.items(), key=lambda x: -x[1])[:3]))
    return "\n".join(lines)
