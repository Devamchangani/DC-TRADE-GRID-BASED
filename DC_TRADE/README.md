# DC TRADE

A bidirectional linear-lot **grid** trading system for MetaTrader 5, with a
built-in **loss-management** layer and a self-contained **futuristic dashboard**
so you can run, monitor and analyse everything without opening MT5.

The strategy logic (entries, averaging, profit-taking) is identical to the
original "Private EA V1.13" reconstruction. The new pieces only *limit losses* —
they never change how the bot enters or takes profit.

```
DC_TRADE/
├─ run_bot.py            # start the bot      ->  python run_bot.py
├─ run_dashboard.py      # start the dashboard ->  python run_dashboard.py
├─ config.yaml           # all settings (symbols, profit, loss control, safety)
├─ requirements.txt
├─ src/                  # strategy engine + bot runner + backtester
│  ├─ strategy.py        #   grid logic + per-side loss stop + cooldown
│  ├─ bot.py             #   24/7 runner, equity floor, SQLite logging
│  ├─ mt5_client.py      #   MetaTrader 5 wrapper
│  └─ backtest.py        #   replay bars through the SAME engine
├─ mt5/
│  └─ DC_Trade_EA.mq5    # the same logic as an MT5 Expert Advisor
└─ dashboard/            # DC TRADE dashboard (Flask + Jinja)
   ├─ app.py             #   web server + JSON API
   ├─ data_provider.py   #   reads MT5 live OR the SQLite fallback
   ├─ backtest_service.py#   Backtest tab: free-API / file / MT5 data -> engine
   ├─ demo_data.py       #   synthetic data so the UI works with no broker
   ├─ fx.py              #   live USD->INR (no static rate)
   ├─ templates/index.html
   └─ static/css, static/js
```

## Two machines, one codebase

DC TRADE is built to **run live on Windows** and be **developed on macOS/Linux**:

| | Windows (live) | macOS / Linux (development) |
|---|---|---|
| MetaTrader5 package | installed automatically | skipped automatically |
| `python run_bot.py` | trades on the real broker | prints a "Windows-only" note |
| `python run_dashboard.py` | shows real account data | shows demo data (no broker) |

The same `requirements.txt` works on both — a platform marker
(`MetaTrader5 ; platform_system == "Windows"`) installs the broker package only
on Windows, so `pip install -r requirements.txt` never errors on a Mac. The
remaining deps are cross-platform: Flask + PyYAML (dashboard/config), pandas +
numpy (backtester), and `openpyxl` + `certifi` for the Backtest tab (reading
`.xlsx` uploads and making the free-data HTTPS calls work everywhere).

## Quick start — Windows (live trading)

1. Install Python 3.10+ on the **same Windows machine** as your MT5 terminal,
   and make sure the terminal is open and logged in.
2. Install dependencies (this installs MetaTrader5 automatically):
   ```
   pip install -r requirements.txt
   ```
3. Edit `config.yaml` — set your symbol(s), and your loss limits (see below).
4. Run the bot (in one terminal):
   ```
   python run_bot.py
   ```
5. Run the dashboard (in another terminal):
   ```
   python run_dashboard.py
   ```
   Open **http://127.0.0.1:8765**

> Tip: start with `enable_trading: false` in `config.yaml` for a dry run — the
> bot logs every decision but sends no orders.

## Quick start — macOS / Linux (development only)
The `MetaTrader5` package is **Windows-only**, so it is skipped here
automatically. Everything else installs and the **dashboard runs with no
broker** thanks to a built-in demo mode:

```
pip install -r requirements.txt     # MetaTrader5 skipped on Mac/Linux
python run_dashboard.py             # open http://127.0.0.1:8765
```

`python run_bot.py` will not trade here — it prints a short note explaining the
bot must run on Windows. Use the Mac to **write and preview code**, then deploy
to the Windows machine to run it live.

When there is no MT5 terminal *and* no `data/bot.sqlite`, the dashboard
auto-fills every tab with realistic **synthetic** data (`dashboard/demo_data.py`)
so you can build and test the UI. Control it explicitly with an env var:

- `DC_TRADE_DEMO=1` — force demo data on (even on the live Windows box).
- `DC_TRADE_DEMO=0` — force it off (show real/empty data only).
- `DC_TRADE_NO_FX=1` — skip the live USD→INR network call (offline dev).

Demo mode is entirely separate from the live path — uncommenting `MetaTrader5`
on the Windows machine, or simply having a real `data/bot.sqlite`, uses real data
with no code changes.

## The dashboard (5 tabs)

- **01 Account** — balance, equity, floating P/L, margin, etc.; a live
  equity/balance chart; bot status + error log; open Buy/Sell baskets you can
  click to expand into their individual trades.
- **02 Active** — every open position with side/symbol filters and live P/L.
- **03 Analysis** — overall, buy-side and sell-side win rate, profit factor,
  expectancy and a plain "is the bot worth it?" read, plus cumulative P/L and a
  P/L distribution chart, and a per-symbol breakdown.
- **04 History** — closed trades with date-range, side and symbol filters.
- **05 Backtest** — replays the **same live grid engine** (entries, money-TP,
  per-side stop, cooldown) over historical bars. See below.

### 05 Backtest — three ways to get data
Pick **XAUUSD** or **BTCUSD**, then a data source, then **Run backtest**. The
bars are fed through the identical `GridStrategy` the bot trades with, so the
result reflects the real strategy — not a separate model.

> **It's a historical replay, not live trading.** Each click downloads *fresh*
> past bars (up to the latest closed candle) and fast-forwards the whole sample
> through the engine in a couple of seconds. It **places no orders** and touches
> no account. To forward-test on *live* prices with no real orders, run the bot
> itself with `enable_trading: false` (see the dry-run tip above).

- **Auto · free API** — downloads OHLC with **no API key**: BTCUSD from Binance
  (`BTCUSDT`), XAUUSD via **PAX Gold** (`PAXGUSDT`, which tracks spot gold).
  Falls back to Coinbase if Binance is unreachable. Choose timeframe
  (5m–1d) and how many bars (up to 5000).
- **Upload file** — drop in a `.csv` or `.xlsx` with `time, open, high, low,
  close` columns (header names are flexible; epoch or text timestamps both work).
- **MT5** — when the dashboard runs on the Windows box with the terminal open,
  pulls bars straight from MT5 (disabled automatically when no terminal is found).

Results show a verdict, KPIs (net, win rate, profit factor, max drawdown,
expectancy…), an equity curve, the exact run parameters, a P/L distribution and
the full list of closed trades — all currency-aware (USD/INR toggle).

> The backtester models the per-side loss stop and cooldown in **simulated
> time** (driven by each bar's timestamp), so a fast replay honours the cooldown
> exactly as the live bot would. The account-wide equity floor is a live-only
> backstop and is not part of the per-symbol backtest.

Global controls (top bar):
- **Currency USD / INR** — converts the **whole** dashboard using the **live**
  USD→INR rate from `fx.py` (cached 5 min). Never a static 80.
- **Refresh** — 1 / 2 / 5 / 10 / 30 seconds, or Off.
- **Bot / MT5 status pills** — green when the bot heartbeat is recent and the
  terminal is reachable.

### Full account history + real-time + analysis
On the Windows machine (MT5 connected), the dashboard reads the account's **real
deal history** straight from the terminal via `mt5.history_deals_get`:

- **All-time view** — Analysis has an **All time** option, and History has an
  **All time** button, that pull every closed trade back to account inception
  (not just the last 30/90 days). Win rate, profit factor, expectancy, per-side
  and per-symbol breakdowns are all computed from the **real** deals.
- **Real-time** — each refresh re-queries up to *now*, so trades that just closed
  appear within the refresh interval. The query reaches slightly past *now* so a
  deal stamped in broker-server time (which can run ahead of local time) is never
  missed at the edge.
- **Efficient polling** — full-history pulls are cached ~20s, so a 5s refresh on a
  multi-year account doesn't re-query everything every tick.

(In demo mode on a Mac, the same views are exercised against synthetic data.)

### What needs MT5 vs what works offline
Open positions, baskets, active trades and trade history come **live from MT5**,
so those tabs need the dashboard running on the same machine as the terminal.
The equity chart, bot status and event/error log come from the bot's SQLite log
(`data/bot.sqlite`), so they keep working even if the terminal is briefly closed.

## Loss management (what was added)

All of this only *caps* losses; entries and profit-taking are unchanged.

1. **Per-side loss stop** (`loss_control.max_loss_per_side`) — if one basket's
   floating loss reaches your cap, that side is closed at a controlled loss. The
   other side is left alone.
2. **Cooldown after a stop** (`loss_control.cooldown_seconds`) — after a side
   stops out it waits before seeding again, so it doesn't re-enter straight into
   the same trend.
3. **Equity floor** (`safety.equity_floor_pct`) — account-wide backstop that
   flattens everything if equity drops below this % of balance.
4. **Lower `max_levels`** — caps how deep one basket can dig (8 instead of 14),
   which directly shrinks the worst case.

The MT5 EA (`mt5/DC_Trade_EA.mq5`) has the same four controls as inputs.

### Honest caveats
- A grid with no stop **cannot** avoid all large losses; this makes the loss
  **capped and survivable**, not impossible.
- A per-side stop sometimes turns a floating loss into a realized one, and in a
  choppy market can stop out just before a recovery. The cooldown reduces
  re-entry churn but also means some missed re-entries.
- **If you turn this on while a basket is already past your cap, it will close
  that side at the next check** and realize the loss up to your cap. Choose your
  number deliberately.

## Security note
`config.yaml` contains your MT5 login/password. Rotate that password and keep the
file private — don't commit it or share the project with credentials inside.

---
*Engineering tool, not financial advice. Test on a demo account before live.*
