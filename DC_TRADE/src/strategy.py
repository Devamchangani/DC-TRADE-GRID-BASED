"""
strategy.py
The decoded grid engine, ported 1:1 from the MQL5 reconstruction:
  - bidirectional, linear-lot grid averaging
  - basket auto-close on net floating profit (or price/WAP distance)
  - no per-trade stop-loss (optional account-wide equity floor)

>>> LOSS-MANAGEMENT UPDATE <<<
The ENTRY and PROFIT logic below is unchanged from the original. Two safety
features were added that only LIMIT losses, they never change how the bot
buys, adds, or takes profit:

  (A) Per-side loss stop : if ONE basket's floating loss reaches
      loss_control.max_loss_per_side, that side is closed at a controlled
      loss. The other side is left alone.
  (B) Cooldown after a stop : after a side is stopped out it waits
      loss_control.cooldown_seconds before seeding that side again, so it
      does not immediately re-enter into the same trend.

This module is broker-agnostic: it talks only through the `client` object.
"""

import time

# MT5 position type values (0 = BUY, 1 = SELL)
POSITION_TYPE_BUY = 0
POSITION_TYPE_SELL = 1


class SideState:
    def __init__(self):
        self.count = 0
        self.vol_sum = 0.0
        self.wap = 0.0          # volume-weighted average open price
        self.last_price = 0.0   # open price of the newest position
        self.float_pl = 0.0


def side_stats(positions, is_buy) -> SideState:
    s = SideState()
    ptype = POSITION_TYPE_BUY if is_buy else POSITION_TYPE_SELL
    newest = 0
    pv = 0.0
    for p in positions:
        if p.type != ptype:
            continue
        s.count += 1
        s.vol_sum += p.volume
        pv += p.price_open * p.volume
        s.float_pl += p.profit + getattr(p, "swap", 0.0)
        if p.time >= newest:
            newest = p.time
            s.last_price = p.price_open
    if s.vol_sum > 0:
        s.wap = pv / s.vol_sum
    return s


def lot_for_level(symbol_cfg, level, symbol_info):
    lot = symbol_cfg["base_lot"] + symbol_cfg["lot_step"] * level
    vmin = symbol_info.volume_min
    vstep = symbol_info.volume_step
    vmax = symbol_info.volume_max
    lot = max(lot, vmin)
    lot = round(round(lot / vstep) * vstep, 8)
    return min(lot, vmax)


class GridStrategy:
    """Evaluates one symbol; emits actions. Does NOT talk to MT5 directly
    except for reading symbol_info (so it stays easy to unit-test)."""

    def __init__(self, client, symbol_cfg, exit_cfg, magic_buy, magic_sell,
                 enable_trading, loss_cfg=None, clock=None):
        self.c = client
        self.scfg = symbol_cfg
        self.ecfg = exit_cfg
        self.loss_cfg = loss_cfg or {}          # NEW: per-side loss control
        self.magic_buy = magic_buy
        self.magic_sell = magic_sell
        self.enable_trading = enable_trading
        self.symbol = symbol_cfg["name"]
        self._info_unavail_warned = False
        # Time source. Live = wall clock; the backtester injects a clock that
        # returns the CURRENT BAR's epoch so cooldowns elapse in simulated time
        # (a fast replay would never clear a wall-clock cooldown otherwise).
        self._clock = clock if clock is not None else time.time
        # NEW: per-side cooldown clock (keyed by is_buy)
        self._cooldown_until = {True: 0.0, False: 0.0}

    # -------- PROFIT exit (UNCHANGED from original) --------
    def _should_close(self, st: SideState, is_buy, point):
        if self.ecfg["use_money_tp"]:
            target = self.ecfg["profit_per_001lot"] * (st.vol_sum / 0.01)
            return st.float_pl >= target
        tp = self.scfg["take_profit_pts"] * point
        tk = self.c.tick(self.symbol)
        if tk is None:
            return False
        if is_buy:
            return tk.bid >= st.wap + tp
        return tk.ask <= st.wap - tp

    # -------- ADD level (UNCHANGED from original) --------
    def _should_add(self, st: SideState, is_buy, point):
        step = self.scfg["grid_step_pts"] * point
        tk = self.c.tick(self.symbol)
        if tk is None or st.last_price == 0:
            return False
        if is_buy:
            return tk.ask <= st.last_price - step
        return tk.bid >= st.last_price + step

    # -------- NEW: per-side loss stop --------
    def _should_stop_loss(self, st: SideState):
        if not self.loss_cfg.get("use_side_stop"):
            return False
        max_loss = float(self.loss_cfg.get("max_loss_per_side", 0.0))
        if max_loss <= 0:
            return False
        return st.float_pl <= -abs(max_loss)

    # -------- NEW: cooldown helpers --------
    def _in_cooldown(self, is_buy):
        return self._clock() < self._cooldown_until.get(is_buy, 0.0)

    def _start_cooldown(self, is_buy):
        secs = max(0, int(self.loss_cfg.get("cooldown_seconds", 0)))
        self._cooldown_until[is_buy] = self._clock() + secs

    def manage_side(self, positions, is_buy, log):
        si = self.c.info(self.symbol)
        if si is None:
            if not self._info_unavail_warned:
                log(f"⚠ {self.symbol}: waiting for market data...")
                self._info_unavail_warned = True
            return
        if self._info_unavail_warned:
            log(f"✓ {self.symbol}: market data available")
            self._info_unavail_warned = False
        point = si.point
        magic = self.magic_buy if is_buy else self.magic_sell
        mine = [p for p in positions if p.magic == magic]
        st = side_stats(mine, is_buy)
        side = "BUY" if is_buy else "SELL"

        allow = self.scfg["trade_buy_side"] if is_buy else self.scfg["trade_sell_side"]

        # 1) seed level 0  (respect cooldown after a stop)
        if st.count == 0:
            if not allow:
                return
            if self._in_cooldown(is_buy):
                # waiting out the move; do not re-seed this side yet
                return
            lot = lot_for_level(self.scfg, 0, si)
            log(f"{self.symbol} {side}: SEED L0 lot={lot}")
            if self.enable_trading:
                self.c.market_order(self.symbol, is_buy, lot, magic, f"{side} L0")
            return

        # 2) auto-close the whole side ON PROFIT  (UNCHANGED)
        if self._should_close(st, is_buy, point):
            log(f"{self.symbol} {side}: CLOSE basket  n={st.count} "
                f"floatPL={st.float_pl:.2f}")
            if self.enable_trading:
                for p in mine:
                    self.c.close_position(p)
            return

        # 3) NEW: loss control - close this side if its floating loss is too big
        if self._should_stop_loss(st):
            log(f"{self.symbol} {side}: STOP-LOSS basket  n={st.count} "
                f"floatPL={st.float_pl:.2f}  -> CLOSE side + cooldown")
            if self.enable_trading:
                for p in mine:
                    self.c.close_position(p)
            self._start_cooldown(is_buy)
            return

        # 4) average down one more level  (UNCHANGED)
        if self._should_add(st, is_buy, point) and st.count < self.scfg["max_levels"]:
            lot = lot_for_level(self.scfg, st.count, si)
            log(f"{self.symbol} {side}: ADD L{st.count} lot={lot} "
                f"(wap={st.wap:.2f} floatPL={st.float_pl:.2f})")
            if self.enable_trading:
                self.c.market_order(self.symbol, is_buy, lot, magic,
                                    f"{side} L{st.count}")

    def step(self, log):
        self.c.select(self.symbol)
        positions = self.c.positions(symbol=self.symbol)
        self.manage_side(positions, True, log)
        self.manage_side(positions, False, log)
