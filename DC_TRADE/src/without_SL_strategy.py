"""
src/without_SL_strategy.py
Variant of the grid engine WITHOUT per-side stop-loss control.
This strategy does not enforce max_loss_per_side - it only uses the equity floor.

Ported from strategy.py with loss_control logic disabled.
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


class WithoutSLStrategy:
    """Evaluates one symbol WITHOUT per-side stop-loss; emits actions.
    Does NOT talk to MT5 directly except for reading symbol_info."""

    def __init__(self, client, symbol_cfg, exit_cfg, magic_buy, magic_sell, enable_trading, loss_cfg=None, clock=None):
        self.c = client
        self.scfg = symbol_cfg
        self.ecfg = exit_cfg
        self.magic_buy = magic_buy
        self.magic_sell = magic_sell
        self.enable_trading = enable_trading
        self.symbol = symbol_cfg["name"]
        # loss_cfg is accepted but ignored (for compatibility)
        self._info_unavail_warned = False
        # Clock for backtesting compatibility (unused in this strategy)
        self._clock = clock if clock is not None else time.time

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

    def _should_add(self, st: SideState, is_buy, point):
        step = self.scfg["grid_step_pts"] * point
        tk = self.c.tick(self.symbol)
        if tk is None or st.last_price == 0:
            return False
        if is_buy:
            return tk.ask <= st.last_price - step
        return tk.bid >= st.last_price + step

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

        # 1) seed level 0
        if st.count == 0:
            if not allow:
                return
            lot = lot_for_level(self.scfg, 0, si)
            log(f"{self.symbol} {side}: SEED L0 lot={lot}")
            if self.enable_trading:
                self.c.market_order(self.symbol, is_buy, lot, magic, f"{side} L0")
            return

        # 2) auto-close the whole side
        if self._should_close(st, is_buy, point):
            log(f"{self.symbol} {side}: CLOSE basket  n={st.count} "
                f"floatPL={st.float_pl:.2f}")
            if self.enable_trading:
                for p in mine:
                    self.c.close_position(p)
            return

        # 3) average down one more level (NO per-side stop-loss check)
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

