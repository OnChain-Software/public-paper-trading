# OCS Trading Record

A public record of every OnChain Software trading lane across US equities and crypto: paper, simulated and real money. Every session is published, including losing days and days with no trade.

Live page: **https://onchain-software.github.io/public-paper-trading/** (GitHub Pages from `main`, folder `/`).

Built the same way as [nem-forecast-scoreboard](https://github.com/OnChain-Software/nem-forecast-scoreboard): a single static `index.html` that reads CSV files, which the trading machine updates once a day.

## Lanes

| Lane | Market | Type | What it does |
|---|---|---|---|
| IDX V1 | US equities | Paper (Alpaca) | Weekly ATM straddles on high-ranked single names, hedged with a short SPY iron fly |
| PE-1 | US equities | Paper (Alpaca) | ATM straddle on one name, hedged with shares (probes so far) |
| FWD-ALT-1 | Crypto | Simulated | Daily 1-day option trade on SOL, XRP and DOGE when x24 ≤ 0.9, $150 ticket |
| VT-1 | Crypto | Simulated | Long BTC/ETH perp book resized hourly by the volatility forecast |
| HSL1 | Crypto | Real money | 1-day BTC/ETH straddles on Bybit when x24 ≥ 1.2, hedged with Lighter perps |
| RFW30 | Crypto | Real money | 24-hour crypto options on Bybit, retired 25 Nov 2026 |

Lane descriptions live in [`config/lanes.json`](config/lanes.json). Dated notes and corrections go in [`data/notes.csv`](data/notes.csv).

## Data files

| File | Columns |
|---|---|
| `data/lanes.csv` | `lane,name,market,money,venue,started,state,unit,unit_label,description` (generated from `config/lanes.json`) |
| `data/daily.csv` | `lane,day,status,pnl,cum_pnl,fees,note`. `status` is `traded`, `no_trade`, `missed` or `settlement` (a day with realised P&L but no session) |
| `data/trades.csv` | `lane,trade_id,opened,closed,symbol,structure,qty,entry,exit,pnl,fees,status,note` |
| `data/notes.csv` | `date,lane,note`, written by hand |
| `data/updated.txt` | time of the last export |

P&L is in each lane's own unit (`unit` in `lanes.csv`): US dollars, US dollars per $150 ticket (FWD-ALT-1), or per cent return (VT-1).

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
- strips order ids, execution ids, account numbers and addresses before writing. Balances and equity are never exported; RFW30's daily figure is the change in realised P&L only.

Source paths are set with `OCS_*` environment variables (listed at the top of `export.py`) in a private env file on the trading machine, `~/.config/public-paper-trading.env`. They are not kept in this repo.

Nothing here is financial advice.
