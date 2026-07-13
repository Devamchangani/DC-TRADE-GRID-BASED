# DC TRADE Strategy Specification

This file documents both strategies currently present in the project so they can be recreated exactly:

1. `GridStrategy` in `src/strategy.py`: bidirectional linear-lot grid with per-side stop-loss and cooldown.
2. `WithoutSLStrategy` in `src/without_SL_strategy.py`: same grid entries and profit exits, but no per-side stop-loss and no cooldown.

The project currently selects the active live strategy with:

```yaml
bot:
  strategy_type: "without_sl"
```

So the live bot currently uses `WithoutSLStrategy`. The `GridStrategy` still exists and is used when `strategy_type` is anything other than `"without_sl"` in the live bot, and it is also the current default for dashboard backtests.

## Shared Concepts

Both strategies manage one symbol at a time.

They do not directly import or call MetaTrader5. They interact through a `client` object that must expose this surface:

- `select(symbol)`
- `positions(symbol=None)`
- `info(symbol)`
- `tick(symbol)`
- `market_order(symbol, is_buy, volume, magic, comment)`
- `close_position(position)`

This is why the same strategy can run against:

- live MT5 through `MT5Client`
- simulated backtesting through `SimBroker`

## Position Type Constants

Both strategy files define:

```python
POSITION_TYPE_BUY = 0
POSITION_TYPE_SELL = 1
```

These match MT5 position type values.

## Side State

Both strategies use a `SideState` class:

```python
class SideState:
    def __init__(self):
        self.count = 0
        self.vol_sum = 0.0
        self.wap = 0.0
        self.last_price = 0.0
        self.float_pl = 0.0
```

Meaning:

- `count`: number of open positions on this side.
- `vol_sum`: total volume/lots on this side.
- `wap`: volume-weighted average open price.
- `last_price`: open price of the newest position on this side.
- `float_pl`: total floating P/L plus swap for this side.

## Side Statistics

Function:

```python
side_stats(positions, is_buy) -> SideState
```

Algorithm:

1. Pick position type:
   - BUY side uses `POSITION_TYPE_BUY`.
   - SELL side uses `POSITION_TYPE_SELL`.
2. Iterate positions.
3. Skip positions whose `p.type` does not match.
4. Add:
   - `count += 1`
   - `vol_sum += p.volume`
   - price-volume contribution `p.price_open * p.volume`
   - floating P/L `p.profit + getattr(p, "swap", 0.0)`
5. Track newest position by `p.time >= newest`; newest open price becomes `last_price`.
6. If `vol_sum > 0`, compute `wap = price_volume_sum / vol_sum`.

Important:

- The strategy filters positions by magic before calling `side_stats`.
- `side_stats` filters only by BUY/SELL type.

## Lot Formula

Function:

```python
lot_for_level(symbol_cfg, level, symbol_info)
```

Formula:

```text
raw_lot = base_lot + lot_step * level
```

Then normalize:

1. Clamp to at least `symbol_info.volume_min`.
2. Round to nearest `symbol_info.volume_step`.
3. Round to 8 decimals.
4. Clamp to at most `symbol_info.volume_max`.

Python logic:

```python
lot = symbol_cfg["base_lot"] + symbol_cfg["lot_step"] * level
vmin = symbol_info.volume_min
vstep = symbol_info.volume_step
vmax = symbol_info.volume_max
lot = max(lot, vmin)
lot = round(round(lot / vstep) * vstep, 8)
return min(lot, vmax)
```

With current XAUUSD config:

- L0 = `0.02 + 0.02 * 0 = 0.02`
- L1 = `0.02 + 0.02 * 1 = 0.04`
- L2 = `0.02 + 0.02 * 2 = 0.06`
- etc.

This is linear lot sizing, not martingale multiplication.

## Shared Entry Logic

Each side is managed independently.

When side has zero open positions:

1. Check whether that side is allowed:
   - BUY side uses `symbol_cfg["trade_buy_side"]`
   - SELL side uses `symbol_cfg["trade_sell_side"]`
2. If allowed, calculate L0 lot with `lot_for_level(symbol_cfg, 0, symbol_info)`.
3. Log:
   - `SYMBOL BUY: SEED L0 lot=...`
   - or `SYMBOL SELL: SEED L0 lot=...`
4. If `enable_trading` is true, place market order:
   - BUY side: `client.market_order(symbol, True, lot, magic_buy, "BUY L0")`
   - SELL side: `client.market_order(symbol, False, lot, magic_sell, "SELL L0")`

Difference:

- `GridStrategy` also checks side cooldown before seeding.
- `WithoutSLStrategy` does not have cooldown and seeds immediately when flat and allowed.

## Shared Profit Exit Logic

Function:

```python
_should_close(st, is_buy, point)
```

There are two profit-exit modes.

### Money Take-Profit Mode

Enabled when:

```python
exit_cfg["use_money_tp"] is True
```

Target formula:

```text
target_profit = profit_per_001lot * (side_total_volume / 0.01)
```

Close condition:

```text
side_float_pl >= target_profit
```

Current config:

```yaml
exit:
  use_money_tp: true
  profit_per_001lot: 3.0
```

Examples:

- If side volume is 0.01 lot, target = 3.0.
- If side volume is 0.02 lot, target = 6.0.
- If side volume is 0.06 lot, target = 18.0.
- If side volume is 0.12 lot, target = 36.0.

When condition is true:

1. Log `SYMBOL SIDE: CLOSE basket n=COUNT floatPL=...`.
2. If trading is enabled, close every position in that side's magic-filtered basket.
3. Return immediately.

### Price/WAP Take-Profit Mode

Used when:

```python
exit_cfg["use_money_tp"] is False
```

TP distance:

```text
tp_distance = take_profit_pts * point
```

BUY close condition:

```text
tick.bid >= side_wap + tp_distance
```

SELL close condition:

```text
tick.ask <= side_wap - tp_distance
```

If tick is unavailable, do not close.

## Shared Add-Level Logic

Function:

```python
_should_add(st, is_buy, point)
```

Grid step:

```text
step_distance = grid_step_pts * point
```

BUY add condition:

```text
tick.ask <= side_last_price - step_distance
```

SELL add condition:

```text
tick.bid >= side_last_price + step_distance
```

Meaning:

- BUY side averages down when ask price falls at least one grid step below the newest BUY position.
- SELL side averages up when bid price rises at least one grid step above the newest SELL position.

An add is placed only when:

```text
_should_add(...) is true AND side_count < max_levels
```

Next level lot:

```python
lot_for_level(symbol_cfg, st.count, symbol_info)
```

Because `st.count` is the number of existing positions:

- If only L0 exists, `st.count == 1`, next add is L1.
- If L0 and L1 exist, `st.count == 2`, next add is L2.

Log:

```text
SYMBOL SIDE: ADD L{st.count} lot={lot} (wap={wap} floatPL={float_pl})
```

If trading is enabled:

```python
client.market_order(symbol, is_buy, lot, magic, f"{side} L{st.count}")
```

## GridStrategy

File:

```text
src/strategy.py
```

Class:

```python
GridStrategy
```

Purpose:

- Bidirectional linear-lot grid.
- Profit exit by money target or WAP/points target.
- Optional per-side floating loss stop.
- Optional per-side cooldown after stop.

Constructor signature:

```python
GridStrategy(
    client,
    symbol_cfg,
    exit_cfg,
    magic_buy,
    magic_sell,
    enable_trading,
    loss_cfg=None,
    clock=None
)
```

Stored fields:

- `self.c`: client.
- `self.scfg`: symbol config.
- `self.ecfg`: exit config.
- `self.loss_cfg`: loss control config or `{}`.
- `self.magic_buy`: BUY magic.
- `self.magic_sell`: SELL magic.
- `self.enable_trading`: whether to place orders.
- `self.symbol`: symbol name from config.
- `self._info_unavail_warned`: prevents repeated market-data warning spam.
- `self._clock`: wall clock by default, injected simulated bar time in backtests.
- `self._cooldown_until`: dict keyed by side boolean:
  - `True` for BUY.
  - `False` for SELL.

Initial cooldown state:

```python
self._cooldown_until = {True: 0.0, False: 0.0}
```

### Per-Side Loss Stop

Function:

```python
_should_stop_loss(st)
```

Enabled only when:

```python
loss_cfg.get("use_side_stop") is truthy
```

Maximum side loss:

```python
max_loss = float(loss_cfg.get("max_loss_per_side", 0.0))
```

Disabled if `max_loss <= 0`.

Stop condition:

```text
side_float_pl <= -abs(max_loss)
```

With current config:

```yaml
loss_control:
  use_side_stop: true
  max_loss_per_side: 5000.0
```

The side stop triggers when a single side basket reaches floating P/L `-5000.0` or worse.

### Cooldown

Functions:

```python
_in_cooldown(is_buy)
_start_cooldown(is_buy)
```

`_in_cooldown`:

```python
return self._clock() < self._cooldown_until.get(is_buy, 0.0)
```

`_start_cooldown`:

```python
secs = max(0, int(loss_cfg.get("cooldown_seconds", 0)))
self._cooldown_until[is_buy] = self._clock() + secs
```

Current config:

```yaml
cooldown_seconds: 3600
```

Meaning:

- After side stop, that side waits 1 hour before seeding again.
- Other side continues normally.
- Cooldown only blocks seeding when the side has no open positions.
- Cooldown does not block profit closes or add-level logic for an already-open side.

Backtest detail:

- `GridStrategy` accepts an injected `clock`.
- Backtest passes `clock=lambda: broker._cur_epoch`.
- This makes cooldown run in simulated bar time instead of real wall-clock time.

### GridStrategy Side Management Order

Method:

```python
manage_side(positions, is_buy, log)
```

Exact behavior order:

1. Get symbol info with `client.info(symbol)`.
2. If info missing:
   - Log waiting warning once.
   - Return.
3. If info becomes available after being unavailable:
   - Log market data available once.
4. Determine point size from symbol info.
5. Determine magic number for side.
6. Filter positions by magic.
7. Compute side stats.
8. Determine side label `"BUY"` or `"SELL"`.
9. Determine whether side is allowed by config.
10. If no positions:
    - If side not allowed, return.
    - If side is in cooldown, return.
    - Seed L0.
    - Return.
11. Check profit close.
    - If hit, close basket and return.
12. Check per-side loss stop.
    - If hit, close basket, start cooldown, and return.
13. Check add-level condition and `count < max_levels`.
    - If true, add next level.

Priority is important:

```text
seed -> profit close -> side stop -> add level
```

For an already-open side, profit close has priority over stop-loss.

### GridStrategy Step

Method:

```python
step(log)
```

Behavior:

1. `client.select(symbol)`
2. `positions = client.positions(symbol=symbol)`
3. `manage_side(positions, True, log)` for BUY side.
4. `manage_side(positions, False, log)` for SELL side.

BUY side is always evaluated before SELL side.

## WithoutSLStrategy

File:

```text
src/without_SL_strategy.py
```

Class:

```python
WithoutSLStrategy
```

Purpose:

- Same grid engine as `GridStrategy`.
- Same money TP / price TP.
- Same linear lot formula.
- Same add-level rules.
- No per-side stop-loss.
- No cooldown.
- Account equity floor still applies outside the strategy in `src.bot`.

Constructor signature:

```python
WithoutSLStrategy(
    client,
    symbol_cfg,
    exit_cfg,
    magic_buy,
    magic_sell,
    enable_trading,
    loss_cfg=None,
    clock=None
)
```

Compatibility:

- Accepts `loss_cfg` but ignores it.
- Accepts `clock` but does not use it for strategy decisions.

### WithoutSLStrategy Side Management Order

Method:

```python
manage_side(positions, is_buy, log)
```

Exact behavior order:

1. Get symbol info with `client.info(symbol)`.
2. If info missing:
   - Log waiting warning once.
   - Return.
3. If info becomes available after being unavailable:
   - Log market data available once.
4. Determine point size from symbol info.
5. Determine magic number for side.
6. Filter positions by magic.
7. Compute side stats.
8. Determine side label `"BUY"` or `"SELL"`.
9. Determine whether side is allowed by config.
10. If no positions:
    - If side not allowed, return.
    - Seed L0.
    - Return.
11. Check profit close.
    - If hit, close basket and return.
12. Check add-level condition and `count < max_levels`.
    - If true, add next level.

There is no side loss check between profit close and add-level.

### WithoutSLStrategy Step

Method:

```python
step(log)
```

Behavior:

1. `client.select(symbol)`
2. `positions = client.positions(symbol=symbol)`
3. `manage_side(positions, True, log)` for BUY side.
4. `manage_side(positions, False, log)` for SELL side.

BUY side is always evaluated before SELL side.

## Current Config Strategy Parameters

The live bot currently uses this XAUUSD setup:

```yaml
name: "XAUUSD"
enabled: true
base_lot: 0.02
lot_step: 0.02
max_levels: 10
grid_step_pts: 180
take_profit_pts: 600
trade_buy_side: true
trade_sell_side: true
```

With `point = 0.01`, this means:

- Grid step = `180 * 0.01 = 1.80` price units.
- Price TP distance = `600 * 0.01 = 6.00` price units when money TP is off.
- Both BUY and SELL sides can seed.
- Max open positions per side = 10.

Current BTCUSDc setup exists but is disabled:

```yaml
name: "BTCUSDc"
enabled: false
base_lot: 0.01
lot_step: 0.02
max_levels: 10
grid_step_pts: 4000
take_profit_pts: 30000
trade_buy_side: true
trade_sell_side: true
```

## Full Trading Loop Behavior

Live bot loop in `src.bot`:

1. Ensure MT5 connection.
2. Read account info.
3. If account unavailable, sleep and continue.
4. Check account equity floor.
5. If equity floor breached:
   - Log event.
   - If live trading enabled, close all positions.
6. Else, for each enabled symbol strategy:
   - Run `strategy.step(evt)`.
   - Catch connection interruptions.
   - Catch and log other symbol-level errors.
7. Insert account snapshot into SQLite.
8. Update status heartbeat in SQLite.
9. Sleep `bot.loop_seconds`.

Current loop interval:

```yaml
loop_seconds: 2
```

## Exact Differences Between Both Strategies

| Feature | GridStrategy | WithoutSLStrategy |
|---|---|---|
| Bidirectional BUY/SELL grid | Yes | Yes |
| Linear lot sizing | Yes | Yes |
| Money take-profit | Yes | Yes |
| WAP/points take-profit | Yes | Yes |
| Add when price moves against newest level | Yes | Yes |
| Max levels cap | Yes | Yes |
| Per-side floating loss stop | Yes | No |
| Cooldown after side stop | Yes | No |
| Accepts `loss_cfg` | Yes, uses it | Yes, ignores it |
| Accepts injected clock | Yes, uses for cooldown | Yes, stores but unused |
| Account equity floor | Outside class | Outside class |

## Reimplementation Checklist

To recreate both strategies without mistakes:

1. Define the same MT5 position type constants.
2. Define the same `SideState`.
3. Implement `side_stats` exactly:
   - Filter by position type.
   - Sum volume.
   - Compute WAP.
   - Include swap in floating P/L.
   - Track newest position by `time`.
4. Implement `lot_for_level` exactly:
   - `base_lot + lot_step * level`
   - clamp min
   - round to volume step
   - round to 8 decimals
   - clamp max
5. Implement money TP:
   - `profit_per_001lot * (vol_sum / 0.01)`
6. Implement price TP:
   - BUY uses bid vs `wap + tp`
   - SELL uses ask vs `wap - tp`
7. Implement add condition:
   - BUY uses ask below newest open by grid step.
   - SELL uses bid above newest open by grid step.
8. Implement side seeding:
   - seed when count is zero and side is allowed.
   - L0 lot.
   - magic and comment must match side.
9. Implement `GridStrategy` stop:
   - enabled only by `use_side_stop`.
   - disabled if max loss is `<= 0`.
   - trigger when `float_pl <= -abs(max_loss)`.
   - close side and start cooldown.
10. Implement `GridStrategy` cooldown:
    - keyed separately for BUY and SELL.
    - only blocks seeding when side is flat.
    - uses injected clock if provided.
11. Implement `WithoutSLStrategy` without side stop and without cooldown.
12. Keep side management order exactly as documented.

## MT5 EA Strategy Match

The MQL5 EA in `mt5/DC_Trade_EA.mq5` matches the `GridStrategy`, not `WithoutSLStrategy`.

EA behavior:

- `MagicBase + 1` for BUY.
- `MagicBase + 2` for SELL.
- `LotForLevel(level) = BaseLot + LotStep * level`, normalized to symbol lot constraints.
- Money TP target: `ProfitPer001Lot * (vol_sum / 0.01)`.
- Price TP:
  - BUY closes when bid >= WAP + `TakeProfitPts * point`.
  - SELL closes when ask <= WAP - `TakeProfitPts * point`.
- Side stop:
  - enabled by `UseSideStop`.
  - triggers when `float_pl <= -abs(MaxLossPerSide)`.
- Cooldown:
  - `g_cooldownBuy`
  - `g_cooldownSell`
  - blocks only new seed orders.
- Equity floor:
  - account-wide condition.
  - EA closes only this chart symbol's BUY and SELL baskets.

Important difference from Python live bot:

- Python bot equity floor closes all positions across all symbols.
- MT5 EA equity floor closes only the current chart symbol's baskets.

## Strategy Risks

- This is a grid strategy. It can accumulate exposure as price trends against one side.
- `WithoutSLStrategy` has no per-side cap; only the account equity floor can stop runaway losses.
- `GridStrategy` caps per-side floating loss but can realize losses and can miss re-entry during cooldown.
- Lower `max_levels`, wider `grid_step_pts`, lower base lots, and equity floor reduce worst-case exposure.
- Turning on `GridStrategy` while an existing side is already past `max_loss_per_side` will close that side on the next strategy check.

