"""Performance metrics for settled trades, with a market-price baseline."""

import collections


def metrics(trades, start_equity):
    t = [x for x in trades if x["status"] in ("settled", "closed")]
    if not t:
        return {"trades": 0}
    pnl = [x["pnl"] for x in t]
    wins = [p for p in pnl if p > 0]
    losses = [-p for p in pnl if p < 0]
    staked = sum(x["cost"] * x["count"] for x in t)
    eq, peak, mdd = start_equity, start_equity, 0.0
    for x in sorted(t, key=lambda x: x["closed_ts"]):
        eq += x["pnl"]; peak = max(peak, eq); mdd = max(mdd, (peak - eq) / peak if peak else 0)

    settled = [x for x in t if x["status"] == "settled"]
    outcome = [1.0 if x["result"] == x["side"] else 0.0 for x in settled]
    brier = (sum((x["p_est"] - o) ** 2 for x, o in zip(settled, outcome)) / len(settled)) if settled else None
    base = [(x["market_mid"], o) for x, o in zip(settled, outcome) if x["market_mid"] is not None]
    brier_market = sum((m - o) ** 2 for m, o in base) / len(base) if base else None

    calib = collections.defaultdict(lambda: [0, 0.0, 0.0])
    for x, o in zip(settled, outcome):
        b = calib[min(int(x["p_est"] * 10), 9)]
        b[0] += 1; b[1] += x["p_est"]; b[2] += o
    by_cat = collections.defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for x in t:
        by_cat[x["category"]]["n"] += 1; by_cat[x["category"]]["pnl"] += x["pnl"]

    return {
        "trades": len(t), "net_pnl": sum(pnl), "staked": staked,
        "roi": sum(pnl) / staked if staked else None,
        "win_rate": len(wins) / len(t),
        "profit_factor": sum(wins) / sum(losses) if losses else None,
        "max_drawdown": mdd,
        "brier_model": brier, "brier_market_baseline": brier_market,
        "calibration": {f"{k / 10:.1f}-{(k + 1) / 10:.1f}": {"n": v[0], "avg_p": v[1] / v[0], "hit_rate": v[2] / v[0]}
                        for k, v in sorted(calib.items())},
        "by_category": dict(by_cat),
        "small_sample_warning": len(t) < 100,
    }
