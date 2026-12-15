"""Command line:

  python -m kalshi_agent init [--equity X]   start the paper account (default: real account equity)
  python -m kalshi_agent audit               read-only audit of the real account
  python -m kalshi_agent scan [--top N]      research, validate, rank, paper-trade the validated ones
  python -m kalshi_agent monitor             settle finished paper trades, re-check open ones
  python -m kalshi_agent report              performance metrics, backtest, and the live/shadow gate
  python -m kalshi_agent fast                BTC 15-minute markets: settle, sell early if better, enter (run every minute)
  python -m kalshi_agent kill on|off         emergency kill switch (blocks all new trades)
"""

import argparse
import dataclasses
import json
import uuid
from datetime import datetime, timezone

from kalshi_client import KalshiClient

from . import account, execution, learning, notify, paper, performance
from .config import AUTO_EXECUTE, FAST_STRATEGY, LIMITS, KILL_SWITCH, MODE, effective_mode, is_fast
from .db import Journal, now
from .monitor import recommend
from .risk import RiskEngine
from .scanner import scan, scan_fast
from .validator import validate


def fmt_opp(o, v):
    e = v["ev"]
    lines = [
        f"{o['title']} [{o.get('subtitle')}]",
        f"  ticker {o['ticker']}  side {o['side'].upper()}  ask {o['price']:.2f} (size {o['ask_size']:.0f}, spread {o['spread']:.2f})"
        f"  closes {o['close_time'][5:16]}Z",
        f"  P(win) {e.p_win:.3f}  range {e.p_low:.3f}-{e.p_high:.3f}  market-implied {o['market_mid'] if o['market_mid'] is None else round(o['market_mid'], 3)}",
        f"  cost/contract {e.cost:.3f}  net EV {e.ev:+.3f}  conservative EV {e.ev_conservative:+.3f}"
        f"  max loss/contract {e.cost:.3f}  profit if win {e.profit_if_win:.3f}",
        f"  model inputs: {json.dumps(o['model'])}",
    ]
    for name in ("research", "quant", "risk"):
        ok, notes = v[name][0], v[name][1]
        lines.append(f"  {name:8} {'PASS' if ok else 'FAIL'}: " + " | ".join(notes))
    lines.append(f"  DECISION: {v['decision']}" + (f"  size {v['count']:.2f} (max loss ${v['count'] * e.cost:.2f})"
                                                     if v["count"] else ""))
    if v.get("execution"):
        lines.append(f"  EXECUTION: {v['execution'][0]} {str(v['execution'][1])[:300]}")
    return "\n".join(lines)


def cmd_init(a, j, c):
    eq = a.equity
    if eq is None:
        b = c.get_balance()
        eq = float(b["balance_dollars"]) + float(b.get("portfolio_value_dollars", 0))
    j.set("paper_start_equity", round(eq, 2))
    j.audit("init", {"paper_start_equity": eq})
    print(f"paper account initialised with ${eq:.2f}")


def cmd_audit(a, j, c):
    r = account.audit(c)
    j.audit("account_audit", {k: v for k, v in r.items() if k != "open_positions"})
    print(json.dumps(r, indent=1, default=str))


def cmd_scan(a, j, c):
    scan_id = uuid.uuid4().hex[:8]
    mode = effective_mode()
    print(f"scan {scan_id} at {now()} (mode: {mode}{', automatic' if mode == 'live' and AUTO_EXECUTE else ''})")
    if mode == "live" and execution.init_live_baseline(c, j):
        print("live baseline set:", j.get("live_peak_equity"), "legacy excluded:", j.get("live_legacy_tickers"))
    for t, side, res, pnl in paper.settle_trades(j, c, "shadow"):
        print(f"settled SHADOW {t} {side}: result {res}, pnl {pnl:+.2f}")
    learning.fetch_results(j, c, log=lambda *_: None, min_interval_min=60)
    gk = learning.Gatekeeper(j)
    opps = [o for o in scan(c) if not is_fast(o["ticker"])]
    get_state = (lambda: execution.live_state(c, j)) if mode == "live" else (lambda: paper.paper_state(j))
    state = get_state()
    engine = RiskEngine()
    halt = engine.halt_reasons(state)
    if halt:
        print("TRADING SUSPENDED:", halt)
    # Rank by conservative EV, then validate in order so the strongest get capital first.
    opps.sort(key=lambda o: o["ev_conservative"], reverse=True)
    results = []
    for o in opps:
        if o["ev"] <= 0:
            continue  # negative even at our own point estimate: reject without full write-up
        v = validate(o, state, engine)
        j.insert("opportunities", dict(
            ts=now(), scan_id=scan_id, ticker=o["ticker"], event_ticker=o["event_ticker"],
            category=o["category"], side=o["side"], price=o["price"], p_est=o["p_est"],
            p_low=o["p_low"], p_high=o["p_high"], ev=o["ev"], ev_conservative=o["ev_conservative"],
            decision=v["decision"], validation={k: v[k] for k in ("research", "quant", "risk")},
            sources=o["sources"], model=o["model"]))
        if v["decision"] == "PAPER TRADE":
            if mode == "paper":
                thesis = (f"model P(win) {o['p_est']:.3f} [{o['p_low']:.3f}-{o['p_high']:.3f}] vs cost "
                          f"{v['ev'].cost:.3f}; inputs {json.dumps(o['model'])}")
                paper.open_trade(j, o, v["count"], thesis)
                v["execution"] = ("PAPER", "simulated fill at ask")
            elif mode == "live":
                verdict, why = gk.check(o["ticker"], o["category"])
                if verdict == "LIVE":
                    v["decision"] = "LIVE TRADE"
                    v["execution"] = execution.execute(c, j, o, v["count"])
                    print(f"LIVE ORDER {o['ticker']} {o['side']} x{v['count']}: {v['execution']}")
                else:
                    v["decision"] = "SHADOW"
                    tid = learning.open_shadow(j, o, v["count"], why)
                    v["execution"] = ("SHADOW", f"no real order: {why}")
                    if tid:
                        print(f"SHADOW {o['ticker']} {o['side']} x{v['count']} @ {o['price']:.2f} "
                              f"(P {o['p_est']:.3f} vs market {o['market_mid']}): {why}")
            else:
                v["decision"] = "WATCH"
                v["execution"] = ("NONE", "after live cutover but live mode not enabled: no trade")
            state = get_state()  # exposure changed
        results.append((o, v))
    n_pos = sum(o["ev"] > 0 for o in opps)
    print(f"\n{len(opps)} priced contract sides; {n_pos} with positive point EV; "
          f"decisions: " + json.dumps({d: sum(v['decision'] == d for _, v in results)
                                       for d in ("PAPER TRADE", "LIVE TRADE", "SHADOW", "WATCH", "REJECT")}))
    tally = {}
    for o, v in results:
        if v["decision"] not in ("PAPER TRADE", "LIVE TRADE", "SHADOW"):
            for name in ("research", "quant", "risk"):
                for n in v[name][1]:
                    if n.startswith("FAIL"):
                        key = f"{o['category']}/{name}: " + n[5:].split(":")[0].split(" by ")[0].split(" at ")[0][:60]
                        tally[key] = tally.get(key, 0) + 1
    print("why candidates failed (count of contract sides):")
    for k, n in sorted(tally.items(), key=lambda x: -x[1])[:15]:
        print(f"  {n:4}  {k}")
    shown = sorted(results, key=lambda r: ({"LIVE TRADE": 0, "PAPER TRADE": 0, "SHADOW": 0, "WATCH": 1, "REJECT": 2}[r[1]["decision"]],
                                           -r[0]["ev_conservative"]))[: a.top]
    for o, v in shown:
        print("\n" + fmt_opp(o, v))
    if not any(v["decision"] in ("PAPER TRADE", "LIVE TRADE", "SHADOW") for _, v in results):
        print("\nRESULT: NO TRADE - nothing passed all three validation passes.")
    print("gate: " + "; ".join(f"{k} {v[0]}" for k, v in sorted(gk.verdicts.items())))
    if a.slack:
        ok, msg = notify.post_slack(notify.scan_summary(scan_id, mode, results, halt, tally))
        j.audit("slack", {"ok": ok, "detail": msg})
        print(f"\nSlack: {msg}")


def cmd_monitor(a, j, c):
    out = []
    for mode in ("paper", "live", "shadow"):
        for t, side, res, pnl in paper.settle_trades(j, c, mode):
            out.append(f"settled {mode.upper()} {t} {side}: result {res}, pnl {pnl:+.2f}")
    open_ = j.rows("SELECT * FROM trades WHERE status='open'")
    if not open_:
        out.append("no open paper positions")
    else:
        out += _monitor_open(j, c, open_)
    print("\n".join(out))
    if a.slack and (len(out) > 1 or out[0] != "no open paper positions"):
        ok, msg = notify.post_slack("*Kalshi agent monitor*\n" + "\n".join(f"• {x}" for x in out))
        j.audit("slack", {"ok": ok, "detail": msg})
        print(f"Slack: {msg}")


def _monitor_open(j, c, open_):
    out = []
    opps = {(o["ticker"], o["side"]): o for o in scan(c, log=lambda *_: None)}
    for t in open_:
        o = opps.get((t["ticker"], t["side"]))
        m = c.get_market(t["ticker"])["market"]
        bid = float(m["yes_bid_dollars"] if t["side"] == "yes" else m["no_bid_dollars"])
        if o is None:
            out.append(f"{t['ticker']} {t['side']}: market no longer priceable by the model -> HOLD (awaiting settlement)")
            continue
        mins = (datetime.fromisoformat(m["close_time"].replace("Z", "+00:00")) - datetime.now(timezone.utc)).total_seconds() / 60
        action, why = recommend(t, o["p_est"], o["p_low"], bid, mins)
        j.audit("monitor", {"trade_id": t["id"], "action": action, "why": why})
        out.append(f"{t['mode'].upper()} {t['ticker']} {t['side']} x{t['count']}: {action} - {why}")
    return out


def cmd_fast(a, j, c):
    """One pass over BTC 15-minute markets (live only)."""
    t0 = now()
    mode = effective_mode()
    if mode != "live":
        print(f"[{t0}] fast: mode {mode}, nothing to do"); return
    execution.init_live_baseline(c, j)
    out = []
    for t, side, res, pnl in paper.settle_trades(j, c, "live"):
        out.append(f"SETTLED {t} {side}: result {res}, pnl {pnl:+.2f}")
    for t, side, res, pnl in paper.settle_trades(j, c, "shadow"):
        out.append(f"SETTLED SHADOW {t} {side}: result {res}, pnl {pnl:+.2f}")
    gk = learning.Gatekeeper(j)
    try:
        opps, f = scan_fast(c, FAST_STRATEGY, log=lambda *_: None)
    except Exception as e:
        print(f"[{t0}] fast: data feed failed ({type(e).__name__}: {e}); no entries or exits this minute")
        print("\n".join(out)); return
    by_key = {(o["ticker"], o["side"]): o for o in opps}

    # 1) manage open 15-minute positions: sell now if the bid beats holding
    for t in j.rows("SELECT * FROM trades WHERE mode='live' AND status='open'"):
        if not is_fast(t["ticker"]):
            continue
        m = c.get_market(t["ticker"])["market"]
        bid = float(m["yes_bid_dollars"] if t["side"] == "yes" else m.get("no_bid_dollars") or 0)
        o = by_key.get((t["ticker"], t["side"]))
        if o is None:
            out.append(f"HOLD {t['ticker']} {t['side']} x{t['count']}: window no longer priced (awaiting settlement)")
            continue
        action, why = recommend(t, o["p_est"], o["p_low"], bid, o["minutes_to_close"])
        if action == "EXIT":
            st, d = execution.sell(c, j, t, bid, why)
            out.append(f"EXIT {t['ticker']} {t['side']} x{t['count']} @ >= {bid:.2f}: {st} {d} ({why})")
        else:
            out.append(f"{action} {t['ticker']} {t['side']} x{t['count']}: P(win) now {o['p_est']:.3f}, bid {bid:.2f} - {why}")

    # 2) entries
    state = execution.live_state(c, j)
    rv_ann = f.rv_min * (365 * 24 * 60) ** 0.5
    limits = LIMITS
    n_live_fast = j.rows("SELECT COUNT(*) AS n FROM trades WHERE mode='live' AND ticker LIKE 'KXBTC15M-%'")[0]["n"]
    if n_live_fast < LIMITS.fast_starter_trades:
        limits = dataclasses.replace(limits, fast_trade_pct=min(limits.fast_trade_pct, LIMITS.fast_starter_pct),
                                     fast_event_pct=min(limits.fast_event_pct, LIMITS.fast_starter_pct))
    if rv_ann > LIMITS.extreme_vol_ann:
        limits = dataclasses.replace(limits, fast_trade_pct=min(limits.fast_trade_pct, LIMITS.extreme_vol_fast_pct),
                                     fast_event_pct=min(limits.fast_event_pct, LIMITS.extreme_vol_fast_pct))
        out.append(f"EXTREME VOL {rv_ann:.0%} > {LIMITS.extreme_vol_ann:.0%}: 15-min cap cut to "
                   f"{LIMITS.extreme_vol_fast_pct:.0%} per trade")
    engine = RiskEngine(limits)
    halt = engine.halt_reasons(state)
    best = None
    for o in sorted(opps, key=lambda o: -o["ev_conservative"]):
        if o["ev"] <= 0:
            continue
        v = validate(o, state, engine, FAST_STRATEGY)
        j.insert("opportunities", dict(
            ts=now(), scan_id="fast", ticker=o["ticker"], event_ticker=o["event_ticker"],
            category=o["category"], side=o["side"], price=o["price"], p_est=o["p_est"],
            p_low=o["p_low"], p_high=o["p_high"], ev=o["ev"], ev_conservative=o["ev_conservative"],
            decision=v["decision"], validation={k: v[k] for k in ("research", "quant", "risk")},
            sources=o["sources"], model=o["model"]))
        verdict, why = gk.check(o["ticker"], o["category"])
        if v["decision"] == "PAPER TRADE" and verdict != "LIVE":
            v["decision"] = "SHADOW"
            if learning.open_shadow(j, o, v["count"], why):
                e = v["ev"]
                out.append(f"SHADOW {o['ticker']} {o['side']} x{v['count']:.2f} @ {o['price']:.2f} "
                           f"(P {e.p_win:.3f} [{e.p_low:.3f}-{e.p_high:.3f}], cons. EV {e.ev_conservative:+.3f}): {why}")
        elif v["decision"] == "PAPER TRADE":
            v["decision"] = "LIVE TRADE"
            v["execution"] = execution.execute(c, j, o, v["count"], engine=engine, cfg=FAST_STRATEGY)
            e = v["ev"]
            out.append(f"LIVE ORDER {o['ticker']} {o['side']} x{v['count']:.2f} <= {o['price']:.2f} "
                       f"(P {e.p_win:.3f} [{e.p_low:.3f}-{e.p_high:.3f}], cons. EV {e.ev_conservative:+.3f}, "
                       f"max loss ${v['count'] * e.cost:.2f}): {v['execution']}")
            state = execution.live_state(c, j)
        elif best is None:
            best = (o, v)
    summ = f.summary()
    head = (f"[{t0}] fast: spot {summ['spot']:.2f} rv {summ['realized_vol_ann_pct']}% dvol {summ['dvol_pct']}% "
            f"equity ${state.equity:.2f}" + (f" HALT {halt}" if halt else ""))
    if not any(x.startswith(("LIVE ORDER", "SHADOW ")) for x in out):
        if best:
            o, v = best
            fails = [n for k in ("research", "quant", "risk") for n in v[k][1] if n.startswith("FAIL")]
            out.append(f"no entry. best: {o['ticker']} {o['side'].upper()} @ {o['price']:.2f} target "
                       f"{o['model'].get('target')} P {o['p_est']:.3f} [{o['p_low']:.3f}-{o['p_high']:.3f}] "
                       f"mid {o['market_mid'] if o['market_mid'] is None else round(o['market_mid'], 3)} "
                       f"{o['minutes_to_close']:.1f} min left | {'; '.join(fails)[:250]}")
        else:
            out.append("no entry: no side with positive EV")
    print("\n".join([head] + ["  " + x for x in out]))


def cmd_report(a, j, c):
    learning.fetch_results(j, c, log=lambda *_: None)
    print(learning.report(j) + "\n")
    trades = j.rows("SELECT * FROM trades WHERE mode='paper'")
    live = j.rows("SELECT * FROM trades WHERE mode='live'")
    start = j.get("paper_start_equity")
    state = paper.paper_state(j)
    if live or j.get("live_peak_equity") is not None:
        ls = execution.live_state(c, j)
        print(json.dumps({"LIVE": {"baseline_peak": j.get("live_peak_equity"), "equity": round(ls.equity, 2),
                                   "cash": ls.cash, "open_positions": len(ls.open),
                                   "halt_reasons": RiskEngine().halt_reasons(ls),
                                   "metrics": performance.metrics(live, j.get("live_peak_equity"))}}, indent=1))
        for t in live:
            print(f"  LIVE #{t['id']} {t['status']:7} {t['ticker']:32} {t['side']:3} x{t['count']:<6} @ {t['price']:.2f} "
                  f"pnl {t['pnl'] if t['pnl'] is not None else '-'}")
    print(json.dumps({"paper_start_equity": start, "equity": round(state.equity, 2),
                      "open_positions": len(state.open),
                      "open_worst_case_loss": round(sum(p.worst_case_loss for p in state.open), 2),
                      "halt_reasons": RiskEngine().halt_reasons(state),
                      "metrics": performance.metrics(trades, start)}, indent=1))
    for t in trades:
        print(f"  #{t['id']} {t['status']:7} {t['ticker']:32} {t['side']:3} x{t['count']:<6} @ {t['price']:.2f} "
              f"cost {t['cost'] * t['count']:.2f}  p {t['p_est']:.2f}  pnl {t['pnl'] if t['pnl'] is not None else '-'}")


def cmd_kill(a, j, c):
    KILL_SWITCH.parent.mkdir(parents=True, exist_ok=True)
    if a.state == "on":
        KILL_SWITCH.write_text(now())
    elif KILL_SWITCH.exists():
        KILL_SWITCH.unlink()
    j.audit("kill_switch", {"state": a.state})
    print(f"kill switch {a.state.upper()}")


def main():
    ap = argparse.ArgumentParser(prog="kalshi_agent")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init"); p.add_argument("--equity", type=float)
    sub.add_parser("audit")
    p = sub.add_parser("scan"); p.add_argument("--top", type=int, default=8)
    p.add_argument("--slack", action="store_true", help="post a summary to SLACK_WEBHOOK_URL")
    p = sub.add_parser("monitor"); p.add_argument("--slack", action="store_true")
    sub.add_parser("report")
    sub.add_parser("fast")
    p = sub.add_parser("kill"); p.add_argument("state", choices=["on", "off"])
    a = ap.parse_args()
    j = Journal()
    globals()[f"cmd_{a.cmd}"](a, j, KalshiClient())


if __name__ == "__main__":
    main()
