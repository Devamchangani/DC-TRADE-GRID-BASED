# DC TRADE Project Specification

This file documents the DC TRADE project so another Codex session can understand and recreate the same project structure, runtime behavior, strategy wiring, dashboard behavior, and operational assumptions.

## Project Purpose

DC TRADE is a Python and MetaTrader 5 trading system built around a bidirectional linear-lot grid strategy. It can run live on Windows with MetaTrader 5, and it also includes a Flask dashboard for monitoring, analysis, history, and strategy backtesting.

The project has three main surfaces:

1. Live Python bot: runs continuously, connects to MT5, manages enabled symbols, places and closes market orders, logs status/equity/events to SQLite.
2. Web dashboard: Flask app with a single-page UI, JSON APIs, charts, demo mode, MT5 live data, SQLite fallback, FX conversion, and on-demand backtesting.
3. MT5 Expert Advisor: MQL5 implementation of the same grid logic with loss controls, intended to be attached directly to a symbol chart in MT5.

## Current Repository Layout

```text
DC_TRADE/
  run_bot.py
  run_dashboard.py
  config.yaml
  config.example.yaml
  requirements.txt
  README.md
  Project.md
  strategy.md
  data/
    .gitkeep
    bot.sqlite
  src/
    __init__.py
    bot.py
    mt5_client.py
    strategy.py
    without_SL_strategy.py
    backtest.py
  dashboard/
    __init__.py
    app.py
    data_provider.py
    backtest_service.py
    demo_data.py
    fx.py
    templates/
      index.html
    static/
      css/
        dc_trade.css
      js/
        dc_trade.js
        vendor/
          chart.umd.min.js
  mt5/
    DC_Trade_EA.mq5
```

Ignored/generated/local files include `.git`, `.idea`, `.claude`, `.DS_Store`, `venv`, `__pycache__`, and the SQLite runtime database.

## Technology Stack

- Python 3.10+ expected.
- MetaTrader5 Python package on Windows only.
- PyYAML for configuration.
- Flask for the dashboard web server.
- pandas and numpy for backtesting/data handling.
- openpyxl for uploaded Excel files in the Backtest tab.
- certifi for HTTPS market-data downloads.
- SQLite for local bot telemetry.
- Chart.js vendored as `dashboard/static/js/vendor/chart.umd.min.js`.
- MQL5 EA in `mt5/DC_Trade_EA.mq5`.

The `requirements.txt` uses a platform marker so `MetaTrader5` installs only on Windows:

```text
MetaTrader5>=5.0.45 ; platform_system == "Windows"
PyYAML>=6.0
pandas>=2.0
numpy>=1.24
Flask>=3.0
openpyxl>=3.1
certifi>=2023.0
```

## Runtime Entry Points

### `run_bot.py`

Starts the live trading bot.

Behavior:

- Checks whether the `MetaTrader5` package can be imported.
- If the package is missing, prints a Windows-only explanation and exits cleanly.
- If available, imports and runs `src.bot.main()`.

The live bot must run on the same Windows machine as an open/logged-in MT5 terminal.

### `run_dashboard.py`

Starts the Flask dashboard.

Behavior:

- Imports `dashboard.app.main`.
- Runs the server at `http://127.0.0.1:8765` by default.
- Port can be overridden with `DC_TRADE_PORT`.

## Configuration

Main config file: `config.yaml`.

Example config file: `config.example.yaml`.

Important note: `config.yaml` contains live MT5 credentials. Do not commit or share real credentials. A recreated project should include `config.example.yaml` with placeholders or demo values and keep real credentials private.

### Main Config Sections

```yaml
mt5:
  login: 108110507
  password: "..."
  server: "MetaQuotes-Demo"
  terminal_path: ""

bot:
  enable_trading: true
  loop_seconds: 2
  magic_base: 159887200
  strategy_type: "without_sl"

symbols:
  - name: "XAUUSD"
    enabled: true
    base_lot: 0.02
    lot_step: 0.02
    max_levels: 10
    grid_step_pts: 180
    take_profit_pts: 600
    trade_buy_side: true
    trade_sell_side: true

  - name: "BTCUSDc"
    enabled: false
    base_lot: 0.01
    lot_step: 0.02
    max_levels: 10
    grid_step_pts: 4000
    take_profit_pts: 30000
    trade_buy_side: true
    trade_sell_side: true

exit:
  use_money_tp: true
  profit_per_001lot: 3.0

loss_control:
  use_side_stop: true
  max_loss_per_side: 5000.0
  cooldown_seconds: 3600

safety:
  use_equity_floor: true
  equity_floor_pct: 70.0
  max_spread_pts: 0
```

### Current Bot Mode

The current `config.yaml` sets:

- `enable_trading: true`
- `loop_seconds: 2`
- `strategy_type: "without_sl"`
- XAUUSD enabled.
- BTCUSDc disabled.
- Money take-profit enabled at `3.0` account-currency units per `0.01` lot.
- Per-side loss control exists in config but is ignored by `WithoutSLStrategy`.
- Account equity floor is enabled at 70 percent.

## Live Bot Architecture

Main file: `src/bot.py`.

Responsibilities:

- Load `config.yaml`.
- Initialize `data/bot.sqlite`.
- Connect to MT5 through `MT5Client`.
- Select enabled symbols.
- Build one strategy object per enabled symbol.
- Evaluate each strategy on every loop.
- Enforce account-wide equity floor.
- Write equity snapshots, event logs, and status heartbeat to SQLite.
- Reconnect if MT5 drops.

### SQLite Database

Path: `data/bot.sqlite`.

Created/used by `src.bot`.

Tables:

```sql
CREATE TABLE IF NOT EXISTS equity(
  ts TEXT,
  balance REAL,
  equity REAL,
  margin REAL,
  profit REAL
)
```

```sql
CREATE TABLE IF NOT EXISTS events(
  ts TEXT,
  text TEXT
)
```

```sql
CREATE TABLE IF NOT EXISTS status(
  k TEXT PRIMARY KEY,
  v TEXT
)
```

The dashboard reads these tables for account/equity fallback, bot heartbeat, and event/error logs.

### Strategy Selection

`src.bot.get_strategy_class(strategy_type)`:

- `"without_sl"` returns `WithoutSLStrategy`.
- Any other value defaults to `GridStrategy`.

### Magic Numbers

Each enabled symbol gets two magic numbers:

- Buy magic: `magic_base + i * 10 + 1`
- Sell magic: `magic_base + i * 10 + 2`

Example with `magic_base = 159887200`:

- First symbol buy: `159887201`
- First symbol sell: `159887202`
- Second symbol buy: `159887211`
- Second symbol sell: `159887212`

The dashboard uses the same mapping to identify buy/sell sides from MT5 deal magic numbers.

### Equity Floor

Function: `equity_floor_breached(cfg, acc)`.

If `safety.use_equity_floor` is true and account balance is positive:

```text
breached when account.equity < account.balance * equity_floor_pct / 100
```

If breached:

- Event logged: `EQUITY FLOOR breached ... -> FLATTEN`
- If trading is enabled, `flatten_all(client)` closes all open positions returned by `client.positions()`.

The equity floor is live-bot account-wide. It is not included in per-symbol dashboard backtests.

## MT5 Client

File: `src/mt5_client.py`.

This is a thin wrapper around the official `MetaTrader5` Python package.

Main methods:

- `connect()`: initialize MT5, optionally log in, verify account info.
- `shutdown()`: call `mt5.shutdown()`.
- `ensure()`: reconnect if terminal/account info disappears.
- `select(symbol)`: add/select symbol in Market Watch.
- `tick(symbol)`: get `symbol_info_tick`, retry after selecting symbol.
- `info(symbol)`: get `symbol_info`, retry after selecting symbol.
- `point(symbol)`: get symbol point size.
- `positions(symbol=None, magic=None)`: read current positions, optionally filtered.
- `account()`: read account info.
- `market_order(symbol, is_buy, volume, magic, comment, deviation=30)`: send BUY/SELL market order.
- `close_position(pos, deviation=30)`: close one MT5 position by sending the opposite order.

Order filling logic:

- Prefer IOC if supported.
- Else FOK if supported.
- Else RETURN.

## Dashboard Architecture

Main Flask file: `dashboard/app.py`.

Single page:

- Route `/` renders `dashboard/templates/index.html`.

JSON API routes:

- `/api/fx`
- `/api/status`
- `/api/overview`
- `/api/positions`
- `/api/analysis`
- `/api/history`
- `/api/backtest/run`
- `/api/backtest/upload`

The dashboard serves a five-tab command-deck style UI:

1. Account
2. Active
3. Analysis
4. History
5. Backtest

### Dashboard Data Provider

File: `dashboard/data_provider.py`.

Data source priority:

1. Demo mode if forced or no MT5 and no SQLite DB.
2. Live MT5 if available.
3. SQLite fallback for equity/status/events.

Demo mode:

- Forced on with `DC_TRADE_DEMO=1`.
- Forced off with `DC_TRADE_DEMO=0`.
- Auto-on when no MT5 package exists and `data/bot.sqlite` does not exist.

Live MT5 data used for:

- Account details.
- Open baskets.
- Active positions.
- Closed deal history.
- Analysis metrics.

SQLite data used for:

- Latest account snapshot fallback.
- Equity curve.
- Bot status heartbeat.
- Events/error log.

Closed-deal history:

- Pulls from MT5 with `mt5.history_deals_get`.
- Uses `EARLIEST = datetime(2000, 1, 1)` for all-time history.
- Caches closed deals for 20 seconds to avoid repeatedly querying years of account history.
- Includes OUT/INOUT/OUT_BY style realized deals, skips entry deals and balance operations.
- Adds commission and swap to realized profit.

### Dashboard Analysis Metrics

The analysis and history summaries include:

- trade count
- wins
- losses
- win rate
- gross profit
- gross loss
- net
- profit factor
- average win
- average loss
- expectancy
- largest win
- largest loss

Analysis also splits results by:

- overall
- BUY side
- SELL side
- per symbol
- cumulative realized P/L curve
- P/L distribution values

### Dashboard Frontend

Files:

- `dashboard/templates/index.html`
- `dashboard/static/css/dc_trade.css`
- `dashboard/static/js/dc_trade.js`
- `dashboard/static/js/vendor/chart.umd.min.js`

Frontend behavior:

- Maintains global state: currency, FX rate, refresh interval, active tab, expanded basket IDs, cached charts, cached last backtest result.
- Polls only the active tab.
- Refresh intervals: 1s, 2s, 5s, 10s, 30s, or off.
- Currency toggle: USD or INR.
- Uses Chart.js for equity, cumulative P/L, distribution, and backtest charts.
- Backtest is on-demand; auto-refresh only re-renders the last result for currency changes.

Dashboard CSS theme:

- Dark command-deck look.
- Cyan/gold accent palette.
- KPI cards, panels, side nav, status pills, expandable baskets, scrollable tables.

## FX Conversion

File: `dashboard/fx.py`.

Purpose:

- Fetch live USD to INR rate.
- Cache for 300 seconds.
- Convert dashboard display values in the browser.

Providers tried in order:

1. `open.er-api.com`
2. `api.frankfurter.app`
3. `api.exchangerate.host`

Fallback:

- Last cached rate if available.
- Otherwise hard fallback rate `83.0`, marked stale.

Environment:

- `DC_TRADE_NO_FX=1` skips network calls and uses fallback/cached rate.

## Backtesting

There are two backtest paths:

1. CLI engine in `src/backtest.py`.
2. Dashboard service wrapper in `dashboard/backtest_service.py`.

Both replay OHLC bars through the same strategy classes used by the live bot, through a simulated broker.

### Simulated Broker

File: `src/backtest.py`.

Class: `SimBroker`.

It mimics enough of `MT5Client` for strategy execution:

- `select(symbol)`
- `info(symbol)`
- `tick(symbol)`
- `positions(symbol=None, magic=None)`
- `market_order(...)`
- `close_position(...)`

Accounting:

- Tracks open simulated positions.
- Marks floating P/L on every price update.
- Tracks realized P/L.
- Stores closed trades.
- Stores mark-to-market equity curve.

P/L formula:

```text
BUY profit = (current_price - open_price) * volume * contract_size
SELL profit = (open_price - current_price) * volume * contract_size
```

Spread handling:

- Spread points converted to price spread using `spread_pts * point`.
- BUY opens at ask.
- SELL opens at bid.
- Tick exposes bid/ask around the current simulated price.

### Intrabar Price Path

Function: `intrabar_path(o, h, l, c)`.

For each OHLC bar, the engine visits:

- Bullish/flat bar (`close >= open`): `open -> low -> high -> close`
- Bearish bar: `open -> high -> low -> close`

This allows adds and closes to trigger inside the bar.

### End-of-Test Liquidation

After all bars are replayed:

- Any remaining open positions are force-closed at the last simulated price.

### Dashboard Backtest Service

File: `dashboard/backtest_service.py`.

Supports three data sources:

1. Auto free API:
   - XAUUSD uses PAX Gold proxy: Binance `PAXGUSDT`, Coinbase fallback `PAXG-USD`.
   - BTCUSD uses Binance `BTCUSDT`, Coinbase fallback `BTC-USD`.
2. Upload:
   - CSV, TSV, XLSX, XLS.
   - Required OHLC columns: open, high, low, close.
   - Time column optional for uploads; synthetic hourly index is generated if absent or fully unparseable.
3. MT5:
   - Pulls bars from connected MT5 terminal.

Supported dashboard intervals:

- `5m`
- `15m`
- `1h`
- `4h`
- `1d`

Bar limits:

- Minimum 50.
- Maximum 5000.

Dashboard backtest symbols:

```python
SYMBOLS = {
  "XAUUSD": {
    "point": 0.01,
    "contract": 100.0,
    "spread_pts": 30,
    "binance": "PAXGUSDT",
    "coinbase": "PAXG-USD"
  },
  "BTCUSD": {
    "point": 0.01,
    "contract": 1.0,
    "spread_pts": 200,
    "binance": "BTCUSDT",
    "coinbase": "BTC-USD"
  }
}
```

If the live config does not contain a matching symbol block, dashboard backtest defaults are:

```python
DEFAULT_CFG = {
  "XAUUSD": {
    "name": "XAUUSD",
    "base_lot": 0.02,
    "lot_step": 0.02,
    "max_levels": 8,
    "grid_step_pts": 180,
    "take_profit_pts": 600,
    "trade_buy_side": True,
    "trade_sell_side": True
  },
  "BTCUSD": {
    "name": "BTCUSD",
    "base_lot": 0.01,
    "lot_step": 0.02,
    "max_levels": 10,
    "grid_step_pts": 4000,
    "take_profit_pts": 30000,
    "trade_buy_side": True,
    "trade_sell_side": True
  }
}
```

Important implementation note:

- `src.backtest.run()` supports `strategy_type`, but `dashboard.backtest_service.run_backtest()` currently calls `engine.run(...)` without passing `strategy_type`.
- Therefore dashboard backtests currently default to `GridStrategy`, even if `config.yaml` uses `bot.strategy_type: "without_sl"`.
- CLI backtest reads `strategy_type` from config and passes it to `engine.run(...)`.

## MT5 Expert Advisor

File: `mt5/DC_Trade_EA.mq5`.

Purpose:

- Direct MQL5 EA version of the grid strategy with loss control.
- Attach one EA instance to one chart per symbol.

Inputs:

- `BaseLot`
- `LotStep`
- `MaxLevels`
- `GridStepPts`
- `TradeBuySide`
- `TradeSellSide`
- `UseMoneyTP`
- `ProfitPer001Lot`
- `TakeProfitPts`
- `UseSideStop`
- `MaxLossPerSide`
- `CooldownSeconds`
- `UseEquityFloor`
- `EquityFloorPct`
- `MagicBase`
- `EnableTrading`

Behavior:

- Uses `MagicBase + 1` for BUY side and `MagicBase + 2` for SELL side.
- Maintains separate cooldown timestamps for BUY and SELL.
- Gathers side positions by symbol, magic, and position type.
- Closes basket on money TP or price TP.
- Optionally closes basket on per-side floating loss.
- Starts cooldown after per-side stop.
- Adds next level when price moves against newest position by grid step.
- Enforces account equity floor, but the EA closes only the current chart symbol's baskets.

## Important Behavioral Details

- The strategy is bidirectional: BUY and SELL sides are managed separately.
- Each side is a basket identified by symbol, side, and magic number.
- The bot can hold BUY and SELL baskets on the same symbol at the same time.
- Profit close always has priority before loss stop in `GridStrategy` and in the EA.
- `WithoutSLStrategy` has no per-side stop and no cooldown.
- `GridStrategy` has per-side stop and cooldown.
- Both strategy classes share the same entry, add, lot, and profit-close logic.
- Account-wide equity floor lives in `src.bot`, not in the strategy classes.
- `safety.max_spread_pts` exists in config but is not currently enforced by Python strategy/bot code.
- `enable_trading: false` is dry-run mode: strategy logs decisions but does not send orders.
- Dashboard demo mode is completely separate from live trading.
- Backtesting does not place orders and does not touch an MT5 account.

## How To Recreate This Project

To recreate the project same-to-same:

1. Create the same directory structure shown above.
2. Add Python dependencies exactly as in `requirements.txt`, including the Windows-only marker for `MetaTrader5`.
3. Implement `run_bot.py` as the Windows-only guard that calls `src.bot.main()`.
4. Implement `run_dashboard.py` as the small wrapper that calls `dashboard.app.main()`.
5. Implement `src.mt5_client.MT5Client` as the only live MT5 order/account wrapper.
6. Implement `src.strategy.GridStrategy` and `src.without_SL_strategy.WithoutSLStrategy` exactly as described in `strategy.md`.
7. Implement `src.bot` with SQLite telemetry, status heartbeat, strategy selection, equity floor, reconnect loop, and per-symbol magic mapping.
8. Implement `src.backtest` with `SimBroker`, intrabar OHLC replay, end liquidation, and stats export.
9. Implement the Flask dashboard routes in `dashboard.app`.
10. Implement `dashboard.data_provider` to prefer MT5, fall back to SQLite, and support deterministic demo data.
11. Implement `dashboard.backtest_service` with Auto/Upload/MT5 data sources and defensive user-facing errors.
12. Implement `dashboard.fx` with live USD-INR providers, caching, stale fallback, and `DC_TRADE_NO_FX`.
13. Implement the dashboard HTML/CSS/JS as a five-tab single-page app using Chart.js.
14. Implement `mt5/DC_Trade_EA.mq5` as the MQL5 version of the grid strategy with loss controls.

## Known Limitations / Caveats

- The grid system can still realize large losses if the market trends hard and risk limits are loose or disabled.
- `WithoutSLStrategy` ignores `loss_control`.
- Dashboard backtest currently defaults to `GridStrategy` because `strategy_type` is not passed in `dashboard.backtest_service.run_backtest()`.
- Dashboard live open positions/history require MT5 on the same machine.
- SQLite only contains bot telemetry, not full broker history.
- FX fallback rate is static only when all providers fail and no cached live rate exists.
- Current config uses real credential-shaped values; keep secrets out of documentation and source control.

