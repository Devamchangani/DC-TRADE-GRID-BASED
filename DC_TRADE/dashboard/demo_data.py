"""
dashboard/demo_data.py  -  synthetic data for DC TRADE dashboard DEV mode.

When the dashboard runs without a MetaTrader 5 terminal (e.g. on a Mac for
front-end development) there is no broker and no bot.sqlite to read from, so
every panel would otherwise show "MT5 terminal not reachable".

This module fabricates realistic-looking account/positions/analysis/history so
the whole UI can be exercised without a broker. It is ONLY used when demo mode
is active (see DataProvider: env var DC_TRADE_DEMO=1, or no MT5 + no DB). It
never touches a real account and is completely separate from the live code path.

All money is in the account currency (USD), exactly like the live provider.
"""
import datetime as dt
import math
import random

# Deterministic base so the dashboard looks stable across refreshes, with a
# small live wobble layered on top using the wall clock.
_SEED = 20240611
_START_BALANCE = 10000.0


def _rng(salt=0):
    return random.Random(_SEED + salt)


def _now():
    return dt.datetime.now()


def _live_wobble(amplitude):
    """A smooth pseudo-random oscillation driven by the clock (looks 'live')."""
    t = _now().timestamp()
    return amplitude * math.sin(t / 7.0) + 0.4 * amplitude * math.sin(t / 2.3)


# ------------------------------------------------------------------
#  open positions / baskets  (one grid per enabled symbol & side)
# ------------------------------------------------------------------
def _open_positions(symbols, magic_base):
    """Build a stable set of open grid positions for the enabled symbols."""
    rng = _rng(1)
    now = _now()
    out = []
    enabled = [s for s in symbols if s.get("enabled", True)] or symbols[:1]
    for i, s in enumerate(enabled):
        name = s["name"]
        base_lot = float(s.get("base_lot", 0.02))
        step_pts = float(s.get("grid_step_pts", 180))
        # a notional point size so prices look right per instrument
        point = 0.01 if "XAU" in name else (1.0 if "BTC" in name else 0.0001)
        ref = 2350.0 if "XAU" in name else (64000.0 if "BTC" in name else 1.10)

        for side in ("BUY", "SELL"):
            if side == "BUY" and not s.get("trade_buy_side", True):
                continue
            if side == "SELL" and not s.get("trade_sell_side", True):
                continue
            magic = magic_base + i * 10 + (1 if side == "BUY" else 2)
            levels = rng.randint(2, min(5, int(s.get("max_levels", 8))))
            for lvl in range(levels):
                vol = round(base_lot * (lvl + 1), 2)
                # each deeper level opened further from current price
                dist = step_pts * point * (lvl + 1)
                if side == "BUY":
                    open_px = ref - dist
                    cur_px = ref + _live_wobble(point * 30)
                    profit = (cur_px - open_px) / point * vol * 0.1
                else:
                    open_px = ref + dist
                    cur_px = ref + _live_wobble(point * 30)
                    profit = (open_px - cur_px) / point * vol * 0.1
                opened = now - dt.timedelta(hours=2 * lvl + rng.randint(0, 5))
                out.append({
                    "ticket": 100000 + len(out),
                    "symbol": name, "side": side,
                    "level": f"L{lvl + 1}", "volume": vol,
                    "open": round(open_px, 2 if point >= 0.01 else 5),
                    "current": round(cur_px, 2 if point >= 0.01 else 5),
                    "profit": round(profit, 2),
                    "swap": round(-0.12 * lvl, 2),
                    "magic": magic,
                    "time": opened.isoformat(timespec="seconds"),
                })
    return out


def positions(symbols, magic_base):
    pos = _open_positions(symbols, magic_base)
    pos.sort(key=lambda t: t["time"], reverse=True)
    return {"available": True, "positions": pos}


def baskets(symbols, magic_base):
    pos = _open_positions(symbols, magic_base)
    groups = {}
    for p in pos:
        key = (p["symbol"], p["side"])
        g = groups.setdefault(key, {
            "symbol": p["symbol"], "side": p["side"], "magic": p["magic"],
            "levels": 0, "volume": 0.0, "wap": 0.0, "profit": 0.0, "trades": []})
        g["levels"] += 1
        g["volume"] = round(g["volume"] + p["volume"], 2)
        g["profit"] = round(g["profit"] + p["profit"] + p["swap"], 2)
        g["trades"].append(p)
    for g in groups.values():
        pv = sum(t["open"] * t["volume"] for t in g["trades"])
        g["wap"] = round(pv / g["volume"], 5) if g["volume"] else 0.0
        g["trades"].sort(key=lambda t: t["time"])
    return {"available": True,
            "baskets": sorted(groups.values(), key=lambda x: (x["symbol"], x["side"]))}


# ------------------------------------------------------------------
#  account + equity curve
# ------------------------------------------------------------------
def _open_profit(symbols, magic_base):
    return round(sum(p["profit"] + p["swap"]
                     for p in _open_positions(symbols, magic_base)), 2)


def account(symbols, magic_base):
    profit = _open_profit(symbols, magic_base)
    balance = round(_START_BALANCE + 1240.0, 2)         # some realized gains banked
    equity = round(balance + profit, 2)
    margin = round(sum(p["volume"] for p in _open_positions(symbols, magic_base)) * 35.0, 2)
    free = round(equity - margin, 2)
    return {
        "source": "demo", "currency": "USD", "login": 5012345,
        "server": "DC-Demo", "balance": balance, "equity": equity,
        "profit": profit, "margin": margin, "margin_free": free,
        "margin_level": round(equity / margin * 100, 2) if margin else 0.0,
        "leverage": 500,
        "open_positions": len(_open_positions(symbols, magic_base)),
        "eq_vs_bal_pct": round((equity / balance - 1) * 100, 2) if balance else 0.0,
    }


def equity_curve(symbols, magic_base, limit=500):
    """A ~7-day balance/equity curve ending at the current account values."""
    acc = account(symbols, magic_base)
    rng = _rng(3)
    n = min(limit, 240)
    now = _now()
    bal = _START_BALANCE
    curve = []
    end_bal = acc["balance"]
    for i in range(n):
        # drift balance from start toward the current banked balance
        bal = _START_BALANCE + (end_bal - _START_BALANCE) * (i / (n - 1))
        bal += rng.uniform(-25, 25)
        eq = bal + rng.uniform(-180, 220)
        ts = now - dt.timedelta(minutes=(n - i) * 30)
        curve.append({"ts": ts.isoformat(timespec="seconds"),
                      "balance": round(bal, 2), "equity": round(eq, 2)})
    # pin the final point to the live account so the chart matches the KPIs
    curve[-1]["balance"] = acc["balance"]
    curve[-1]["equity"] = acc["equity"]
    return curve


# ------------------------------------------------------------------
#  closed deals -> analysis + history
# ------------------------------------------------------------------
def _closed_deals(symbols, magic_base, days):
    """Generate a deterministic set of realized closing trades over `days`.

    days=None means 'all time' — modelled as a wide ~2-year demo span so the
    all-time view has plenty of trades, capped so it stays snappy.
    """
    rng = _rng(7)
    now = _now()
    names = [s["name"] for s in symbols if s.get("enabled", True)] or [symbols[0]["name"]]
    trades = []
    span = 730 if days is None else days
    count = min(400, max(20, span // 2))
    for k in range(count):
        name = rng.choice(names)
        side = rng.choice(("BUY", "SELL"))
        # grid strategy: many small wins, occasional larger loss, net positive
        if rng.random() < 0.72:
            profit = round(rng.uniform(12, 110), 2)
        else:
            profit = round(-rng.uniform(15, 150), 2)
        when = now - dt.timedelta(days=rng.uniform(0, span),
                                  hours=rng.uniform(0, 24))
        trades.append({
            "ticket": 200000 + k, "symbol": name, "side": side,
            "volume": round(rng.choice((0.02, 0.04, 0.06)), 2),
            "profit": profit,
            "magic": magic_base,
            "time": when.isoformat(timespec="seconds"),
            "ts": when.timestamp(),
        })
    trades.sort(key=lambda t: t["ts"], reverse=True)
    return trades


def _summary(trades):
    n = len(trades)
    wins = [t for t in trades if t["profit"] > 0]
    losses = [t for t in trades if t["profit"] < 0]
    gp = sum(t["profit"] for t in wins)
    gl = -sum(t["profit"] for t in losses)
    net = sum(t["profit"] for t in trades)
    w = len(wins)
    return {
        "trades": n, "wins": w, "losses": len(losses),
        "win_rate": round(100 * w / n, 2) if n else 0.0,
        "gross_profit": round(gp, 2), "gross_loss": round(gl, 2),
        "net": round(net, 2),
        "profit_factor": round(gp / gl, 3) if gl else (None if gp == 0 else "Infinity"),
        "avg_win": round(gp / len(wins), 2) if wins else 0.0,
        "avg_loss": round(gl / len(losses), 2) if losses else 0.0,
        "expectancy": round(net / n, 2) if n else 0.0,
        "largest_win": round(max((t["profit"] for t in trades), default=0.0), 2),
        "largest_loss": round(min((t["profit"] for t in trades), default=0.0), 2),
    }


def analysis(symbols, magic_base, days=90):
    trades = _closed_deals(symbols, magic_base, days)
    buy = [t for t in trades if t["side"] == "BUY"]
    sell = [t for t in trades if t["side"] == "SELL"]
    by_symbol = {}
    for t in trades:
        by_symbol.setdefault(t["symbol"], []).append(t)
    chron = sorted(trades, key=lambda t: t["ts"])
    cum, run = [], 0.0
    for t in chron:
        run += t["profit"]
        cum.append({"time": t["time"], "cum": round(run, 2)})
    return {
        "available": True, "days": days if days is not None else "all",
        "overall": _summary(trades),
        "buy": _summary(buy), "sell": _summary(sell),
        "by_symbol": {s: _summary(v) for s, v in by_symbol.items()},
        "cumulative": cum,
        "pnl_values": [round(t["profit"], 2) for t in chron],
    }


def history(symbols, magic_base, date_from=None, date_to=None,
            side="ALL", symbol="ALL"):
    if date_to is None:
        date_to = _now()
    if date_from is None:
        date_from = date_to - dt.timedelta(days=30)
    days = max(1, (date_to - date_from).days)
    trades = _closed_deals(symbols, magic_base, days)
    trades = [t for t in trades if date_from.timestamp() <= t["ts"] <= date_to.timestamp()]
    if side and side != "ALL":
        trades = [t for t in trades if t["side"] == side]
    if symbol and symbol != "ALL":
        trades = [t for t in trades if t["symbol"] == symbol]
    return {"available": True, "trades": trades, "summary": _summary(trades)}


# ------------------------------------------------------------------
#  status + events
# ------------------------------------------------------------------
def status():
    now = _now()
    return {
        "mt5_connected": False,
        "bot_state": "running (demo)",
        "bot_active": True,
        "heartbeat": now.isoformat(timespec="seconds"),
        "enable_trading": "demo",
        "last_error": "",
    }


_EVENT_LINES = [
    "[INFO] demo mode — no broker connected, data is synthetic",
    "[GRID] XAUUSD BUY seeded L1 0.02 @ 2348.20",
    "[GRID] XAUUSD SELL seeded L1 0.02 @ 2351.80",
    "[TP] XAUUSD BUY basket closed +42.10",
    "[GRID] XAUUSD BUY added L2 0.04 @ 2346.40",
    "[INFO] equity snapshot saved",
    "[TP] XAUUSD SELL basket closed +18.75",
    "[INFO] heartbeat ok",
]


def events(n=60, errors_only=False):
    now = _now()
    ev = []
    for i in range(min(n, len(_EVENT_LINES) * 3)):
        line = _EVENT_LINES[i % len(_EVENT_LINES)]
        ts = now - dt.timedelta(minutes=i * 4)
        ev.append({"ts": ts.isoformat(timespec="seconds"), "text": line})
    if errors_only:
        ev = [e for e in ev if any(k in e["text"] for k in
              ("[ERR", "[FATAL", "[CONN", "STOP-LOSS", "FLOOR", "FAILED"))]
    return ev
