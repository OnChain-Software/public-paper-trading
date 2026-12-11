# OCS Research trading record

A public record of every OnChain Software trading lane across US equities and crypto: paper, simulated and real money. Every session is published, including losing days and days with no trade.

Live page: **https://onchain-software.github.io/public-paper-trading/** (GitHub Pages from `main`, folder `/`).

Built the same way as [nem-forecast-scoreboard](https://github.com/OnChain-Software/nem-forecast-scoreboard): a single static `index.html` that reads CSV files, which the trading machine updates once a day.

## Lanes

| Lane | Market | Type | What it does |
|---|---|---|---|
| IDX V1 | US equities | Paper (Alpaca) | Weekly ATM straddles on high-ranked single names, hedged with a short SPY iron fly |
| PE-1 | US equities | Paper (Alpaca) | ATM straddle on one name, hedged with shares (probes so far) |
| FWD-ALT-1 | Crypto | Simulated | Daily 1-day option trade on SOL, XRP and DOGE when x24 ≤ 0.9, $150 ticket |
| HSL1 | Crypto | Real money | 1-day BTC/ETH straddles on Bybit when x24 ≥ 1.2, hedged with Lighter perps |

Lane descriptions live in [`config/lanes.json`](config/lanes.json). Dated notes and corrections go in [`data/notes.csv`](data/notes.csv).

## Data files

| File | Columns |
|---|---|
| `data/lanes.csv` | `lane,name,market,money,venue,started,state,unit,unit_label,description` (generated from `config/lanes.json`) |
| `data/daily.csv` | `lane,day,status,pnl,cum_pnl,fees,note`. `status` is `traded`, `no_trade`, `no_fill` (signal but no order filled), `missed` or `settlement` (a day with realised P&L but no session). P&L is booked on the day a position closes |
| `data/trades.csv` | `lane,trade_id,group,opened,closed,expiry,symbol,position,qty,entry,exit,risk,pnl,return_pct,fees,status,note`. `risk` is capital at risk (premium paid for a bought straddle, wider wing less credit for a sold iron fly, the $150 ticket for FWD-ALT-1); `return_pct` is `pnl / risk` |
| `data/notes.csv` | `date,lane,note`, written by hand |
| `data/updated.txt` | time of the last export |

All P&L is in US dollars. The page uses the OCS Research theme (dark, Inter and mono, square corners).

## How it updates

`publish.sh` runs from cron on the trading machine after the US close. It pulls, runs `export.py`, and commits and pushes `data/` if anything changed.

```bash
gh repo clone OnChain-Software/public-paper-trading
# crontab (UTC), after the IDX pnl report at 21:35:
#   45 21 * * *  nice -n 19 /path/to/public-paper-trading/publish.sh >> ~/logs/public-paper-trading.log 2>&1
```

`export.py`:

- uses only the Python standard library;
- only **reads** each lane's own output files and calls no broker or exchange API;
- keeps a lane's previously published rows if that lane's source is missing or fails to parse, so one broken lane never wipes another's history;
- strips order ids, execution ids, account numbers and addresses before writing. Balances and equity are never exported.

Source paths are set with `OCS_*` environment variables (listed at the top of `export.py`) in a private env file on the trading machine, `~/.config/public-paper-trading.env`. They are not kept in this repo.

Nothing here is financial advice.
