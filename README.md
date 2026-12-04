# fointac-media
This is the very beginning of my coding experience.

## Kalshi connection

`kalshi_client.py` connects to the Kalshi Trade API. Install the libraries with
`pip install requests cryptography`, then run `python kalshi_client.py markets`.
For your own balance and positions, create an API key in Kalshi and set
`KALSHI_API_KEY_ID` and `KALSHI_PRIVATE_KEY_PATH` (instructions at the top of the file).
Never commit your `.pem` key file.

## Kalshi research agent (`kalshi_agent/`)

A paper-trading research system. It never places real orders on its own.

```
python -m kalshi_agent init        # start a paper account at your real equity
python -m kalshi_agent audit       # read-only audit of your real account
python -m kalshi_agent scan        # research -> validate -> rank -> paper-trade
python -m kalshi_agent monitor     # settle paper trades, HOLD/REDUCE/EXIT advice
python -m kalshi_agent report      # ROI, win rate, drawdown, Brier vs market baseline
python -m kalshi_agent kill on     # emergency stop for all new trades
python -m pytest tests             # automated tests
```

| Module | Job |
|---|---|
| `scanner.py` | Pulls open weather and BTC/ETH markets, prices YES and NO from the top of book |
| `data_sources.py` | NWS forecasts and station observations, Coinbase, Kraken, Deribit implied vol (each with URL and timestamp) |
| `models/weather.py`, `models/crypto.py` | Independent probabilities with a low/high range from alternative assumptions |
| `ev.py`, `fees.py` | Net EV = P(win) - price - fee - slippage; fee 0.07*C*P*(1-P), checked against your fills |
| `validator.py` | Research, quant and risk passes; any failure blocks the trade |
| `risk.py` | Hard limits in code: 0.5%/trade, 1%/event or underlying, 5% total, 2% day, 5% week, 10% drawdown, kill switch |
| `paper.py`, `db.py` | Simulated fills and real settlement results in SQLite (`data/journal.db`, not committed) |
| `monitor.py`, `performance.py` | Position advice; ROI, profit factor, drawdown, Brier score, calibration |
| `execution.py` | Live orders only with `KALSHI_AGENT_MODE=live`, a per-order approval code, fresh order book and risk re-check. Untested against the live endpoint |

Model assumptions (forecast bias and spread, volatility scaling) are starting
guesses. Before any real money is used they need backtesting on settled
markets, and at least ~100 settled paper trades should beat the market-price
baseline on Brier score after fees.

### Slack updates

`scan --slack` and `monitor --slack` post a short summary to Slack through an
incoming webhook. Set the webhook URL in the `SLACK_WEBHOOK_URL` environment
variable. Anyone with the URL can post to your channel, so never commit it or
paste it in chat. If posting fails, the scan still runs.
