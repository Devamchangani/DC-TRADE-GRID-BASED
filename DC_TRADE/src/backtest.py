"""
backtest.py  -  Strategy-Tester-style replay for the YoGrid engine.

It feeds historical bars through the SAME GridStrategy used live, via a
simulated broker (SimBroker) that mimics the MT5Client interface. Each bar is
expanded into an intrabar price path (open->high->low->close, ordered by bar
direction) so grid adds and basket closes can trigger within the bar.

Run:
  # from a CSV with columns: time,open,high,low,close   (any source)
  python -m src.backtest --symbol XAUUSDc --csv data/xau_m1.csv

  # or pull bars straight from a running MT5 terminal:
  python -m src.backtest --symbol XAUUSDc --mt5 --bars 50000 --tf M1
"""
import os
import argparse
import datetime as dt

import yaml
import pandas as pd

from .strategy import GridStrategy, POSITION_TYPE_BUY, POSITION_TYPE_SELL
from .without_SL_strategy import WithoutSLStrategy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------- simulated broker ----------------
class _Tick:
    __slots__ = ("ask", "bid")
    def __init__(self, ask, bid): self.ask = ask; self.bid = bid


class _Info:
    def __init__(self, point, vmin, vstep, vmax):
        self.point = point
        self.volume_min = vmin
        self.volume_step = vstep
        self.volume_max = vmax


class SimPosition:
    _seq = 0
    def __init__(self, symbol, ptype, volume, price_open, magic, comment, t):
        SimPosition._seq += 1
        self.ticket = SimPosition._seq
        self.symbol = symbol
        self.type = ptype
        self.volume = volume
        self.price_open = price_open
        self.magic = magic
        self.comment = comment
        self.time = t
        self.profit = 0.0
        self.swap = 0.0


class SimBroker:
    """Implements just enough of the MT5Client surface for GridStrategy."""
    def __init__(self, symbol, point, contract_size, spread_pts=0,
                 vmin=0.01, vstep=0.01, vmax=100.0):
        self.symbol = symbol
        self._point = point
        self.contract_size = contract_size
        self.spread = spread_pts * point
        self._info = _Info(point, vmin, vstep, vmax)
        self._pos = []
        self._price = 0.0
        # accounting
        self.realized = 0.0
        self.closed_trades = []   # list of dicts
        self.equity_curve = []    # (time, equity)

    # ---- market data ----
    def set_price(self, price, t):
        self._price = price
        self._mark(t)

    def select(self, symbol): pass
    def info(self, symbol): return self._info

    def tick(self, symbol):
        half = self.spread / 2.0
        return _Tick(ask=self._price + half, bid=self._price - half)

    # ---- positions ----
    def positions(self, symbol=None, magic=None):
        out = self._pos
        if magic is not None:
            out = [p for p in out if p.magic == magic]
        return list(out)

    def _mark(self, t):
        eq = self.realized
        for p in self._pos:
            d = (self._price - p.price_open)
            if p.type == POSITION_TYPE_SELL:
                d = -d
            p.profit = d * p.volume * self.contract_size
            eq += p.profit
        self.equity_curve.append((t, eq))

    # ---- orders ----
    def market_order(self, symbol, is_buy, volume, magic, comment, deviation=30):
        ptype = POSITION_TYPE_BUY if is_buy else POSITION_TYPE_SELL
        half = self.spread / 2.0
        price = self._price + half if is_buy else self._price - half
        self._pos.append(SimPosition(symbol, ptype, volume, price, magic, comment, self._cur_epoch))
        return True

    def close_position(self, pos, deviation=30):
        d = (self._price - pos.price_open)
        if pos.type == POSITION_TYPE_SELL:
            d = -d
        pl = d * pos.volume * self.contract_size
        self.realized += pl
        self.closed_trades.append({
            "symbol": pos.symbol,
            "side": "BUY" if pos.type == POSITION_TYPE_BUY else "SELL",
            "level": pos.comment, "volume": pos.volume,
            "open": pos.price_open, "close": self._price, "profit": pl,
            "open_time": dt.datetime.fromtimestamp(pos.time),
            "close_time": self._cur_t,
        })
        self._pos.remove(pos)
        return True

    # set by backtester each step
    _cur_t = None
    _cur_epoch = 0


def get_strategy_class(strategy_type):
    """Load strategy class based on config strategy_type."""
    if strategy_type == "without_sl":
        return WithoutSLStrategy
    # Default to GridStrategy
    return GridStrategy


# ----------------  ----------------
def load_csv(path):
    df = pd.read_csv(path)
    df.columns = [c.lower() for c in df.columns]
    tcol = "time" if "time" in df.columns else df.columns[0]
    df[tcol] = pd.to_datetime(df[tcol])
    return df.rename(columns={tcol: "time"})[["time", "open", "high", "low", "close"]]


def load_mt5(symbol, n_bars, tf):
    import MetaTrader5 as mt5
    tfmap = {"M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5,
             "M15": mt5.TIMEFRAME_M15, "H1": mt5.TIMEFRAME_H1}
    if not mt5.initialize():
        raise RuntimeError(f"mt5.initialize failed: {mt5.last_error()}")
    mt5.symbol_select(symbol, True)
    rates = mt5.copy_rates_from_pos(symbol, tfmap.get(tf, mt5.TIMEFRAME_M1), 0, n_bars)
    mt5.shutdown()
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s")
    return df[["time", "open", "high", "low", "close"]]


# ---------------- backtest ----------------
def intrabar_path(o, h, l, c):
    # bullish bars walk to the low first if they opened nearer the low; we use a
    # simple deterministic path that visits both extremes.
    return [o, l, h, c] if c >= o else [o, h, l, c]


def run(symbol_cfg, exit_cfg, bars, point, contract_size, spread_pts=0,
        loss_cfg=None, strategy_type="grid"):
    broker = SimBroker(symbol_cfg["name"], point, contract_size, spread_pts)
    # Inject the bar clock so the per-side stop's cooldown elapses in sim time.
    StrategyClass = get_strategy_class(strategy_type)
    strat = StrategyClass(broker, symbol_cfg, exit_cfg,
                          magic_buy=1, magic_sell=2, enable_trading=True,
                          loss_cfg=loss_cfg, clock=lambda: broker._cur_epoch)

    def _nolog(*a, **k): pass

    for row in bars.itertuples(index=False):
        broker._cur_t = row.time
        broker._cur_epoch = int(pd.Timestamp(row.time).timestamp())
        for px in intrabar_path(row.open, row.high, row.low, row.close):
            broker.set_price(px, row.time)
            strat.step(_nolog)

    # liquidate whatever is open at the end (mark to last close)
    for p in list(broker._pos):
        broker.close_position(p)

    return broker


def stats(broker):
    t = pd.DataFrame(broker.closed_trades)
    eq = pd.DataFrame(broker.equity_curve, columns=["time", "equity"])
    if t.empty:
        return {"trades": 0}, t, eq
    gp = t.loc[t.profit > 0, "profit"].sum()
    gl = -t.loc[t.profit < 0, "profit"].sum()
    wins = int((t.profit > 0).sum())
    losses = int((t.profit < 0).sum())
    # max drawdown on equity
    eqs = eq["equity"].cummax()
    dd = (eq["equity"] - eqs)
    maxdd = float(dd.min()) if not dd.empty else 0.0
    res = {
        "trades": len(t),
        "win_rate_pct": round(100 * wins / max(wins + losses, 1), 2),
        "profit_factor": round(gp / gl, 3) if gl else float("inf"),
        "net_profit": round(t.profit.sum(), 2),
        "gross_profit": round(gp, 2),
        "gross_loss": round(-gl, 2),
        "max_drawdown": round(maxdd, 2),
        "wins": wins, "losses": losses,
    }
    return res, t, eq


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--csv")
    ap.add_argument("--mt5", action="store_true")
    ap.add_argument("--bars", type=int, default=50000)
    ap.add_argument("--tf", default="M1")
    ap.add_argument("--point", type=float, default=0.01)
    ap.add_argument("--contract", type=float, default=100.0,
                    help="contract size: 100 for Gold, 1 for BTC")
    ap.add_argument("--spread", type=float, default=0)
    args = ap.parse_args()

    with open(os.path.join(ROOT, "config.yaml")) as f:
        cfg = yaml.safe_load(f)
    scfg = next((s for s in cfg["symbols"] if s["name"] == args.symbol), None)
    if scfg is None:
        raise SystemExit(f"symbol {args.symbol} not in config.yaml")

    bars = load_mt5(args.symbol, args.bars, args.tf) if args.mt5 else load_csv(args.csv)
    print(f"loaded {len(bars)} bars  {bars['time'].iloc[0]} -> {bars['time'].iloc[-1]}")

    strategy_type = cfg["bot"].get("strategy_type", "grid")
    broker = run(scfg, cfg["exit"], bars, args.point, args.contract, args.spread,
                 loss_cfg=cfg.get("loss_control"), strategy_type=strategy_type)
    res, trades, eq = stats(broker)

    print("\n=== BACKTEST RESULT ===")
    for k, v in res.items():
        print(f"  {k:>15}: {v}")

    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    trades.to_csv(os.path.join(ROOT, "data", "bt_trades.csv"), index=False)
    eq.to_csv(os.path.join(ROOT, "data", "bt_equity.csv"), index=False)
    print("\nsaved data/bt_trades.csv and data/bt_equity.csv")


if __name__ == "__main__":
    main()
