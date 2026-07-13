"""
dashboard/data_provider.py  -  the data layer for the DC TRADE dashboard.

Everything the dashboard shows comes from here. It prefers a LIVE MetaTrader 5
connection (same machine as the terminal); if MT5 is not reachable it falls back
to the SQLite snapshots written by the bot so the dashboard still works.

All monetary values are returned in the ACCOUNT currency (assumed USD). The
front-end converts to INR using the live rate from fx.py - never a static rate.
"""
import os
import time
import sqlite3
import datetime as dt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "bot.sqlite")

# Earliest date used for an "all time" query — far enough back to cover any real
# trading account's inception. MT5 returns every deal from here up to now.
EARLIEST = dt.datetime(2000, 1, 1)
# Closed-deal pulls are cached this many seconds so live polling (e.g. every 5s)
# does not re-query years of history from MT5 on every refresh.
_DEALS_TTL = 20

# --- optional MT5 (only present on a Windows machine with the terminal) ---
try:
    import MetaTrader5 as mt5
    _HAS_MT5 = True
except Exception:
    mt5 = None
    _HAS_MT5 = False

import yaml

from . import demo_data


def load_cfg():
    with open(os.path.join(ROOT, "config.yaml")) as f:
        return yaml.safe_load(f)


def _demo_enabled():
    """Demo mode: synthetic data so the whole UI works without a broker.

    On when DC_TRADE_DEMO=1, or automatically when there is no MT5 package AND
    no bot.sqlite to read from (e.g. a fresh checkout on a Mac). Force it off
    with DC_TRADE_DEMO=0 even if nothing else is available.
    """
    flag = os.environ.get("DC_TRADE_DEMO")
    if flag is not None:
        return flag == "1"
    return (not _HAS_MT5) and (not os.path.exists(DB))


class DataProvider:
    def __init__(self):
        self.cfg = load_cfg()
        self.mt5_ready = False
        self.demo = _demo_enabled()
        self._magic_side = self._build_magic_map()
        self._deals_cache = {}      # (from_ts, to_key) -> (fetched_at, trades)
        if not self.demo:
            self._connect_mt5()

    # ---------------- demo helpers ----------------
    @property
    def _magic_base(self):
        return self.cfg["bot"]["magic_base"]

    # ---------------- magic -> side/symbol map (matches the bot) ----------
    def _build_magic_map(self):
        base = self.cfg["bot"]["magic_base"]
        m = {}
        for i, s in enumerate(self.cfg["symbols"]):
            m[base + i * 10 + 1] = ("BUY", s["name"])
            m[base + i * 10 + 2] = ("SELL", s["name"])
        return m

    def side_of_magic(self, magic):
        return self._magic_side.get(int(magic), (None, None))[0]

    # ---------------- MT5 connection ----------------
    def _connect_mt5(self):
        if not _HAS_MT5:
            self.mt5_ready = False
            return
        try:
            m = self.cfg.get("mt5", {})
            ok = mt5.initialize(path=m["terminal_path"]) if m.get("terminal_path") else mt5.initialize()
            if ok and m.get("login"):
                mt5.login(int(m["login"]), password=m.get("password", ""),
                          server=m.get("server", ""))
            self.mt5_ready = bool(ok and mt5.account_info() is not None)
        except Exception:
            self.mt5_ready = False

    def ensure(self):
        if not _HAS_MT5:
            return False
        try:
            if mt5.account_info() is None:
                self._connect_mt5()
        except Exception:
            self._connect_mt5()
        return self.mt5_ready

    # ---------------- SQLite helpers ----------------
    def _db(self):
        if not os.path.exists(DB):
            return None
        con = sqlite3.connect(DB)
        con.row_factory = sqlite3.Row
        return con

    # ============================================================
    #  TAB 1 - account overview
    # ============================================================
    def account(self):
        if self.demo:
            return demo_data.account(self.cfg["symbols"], self._magic_base)
        out = {
            "source": "none", "currency": "USD", "login": None, "server": None,
            "balance": 0.0, "equity": 0.0, "profit": 0.0, "margin": 0.0,
            "margin_free": 0.0, "margin_level": 0.0, "leverage": 0,
            "open_positions": 0, "eq_vs_bal_pct": 0.0,
        }
        if self.ensure():
            a = mt5.account_info()
            if a is not None:
                pos = mt5.positions_get() or []
                out.update(
                    source="mt5", currency=a.currency, login=a.login, server=a.server,
                    balance=a.balance, equity=a.equity, profit=a.profit,
                    margin=a.margin, margin_free=a.margin_free,
                    margin_level=a.margin_level, leverage=a.leverage,
                    open_positions=len(pos),
                    eq_vs_bal_pct=((a.equity / a.balance - 1) * 100 if a.balance else 0.0),
                )
                return out
        # fallback: latest equity snapshot
        con = self._db()
        if con:
            row = con.execute(
                "SELECT * FROM equity ORDER BY ts DESC LIMIT 1").fetchone()
            st = self._status_rows(con)
            con.close()
            if row:
                bal, eq = row["balance"], row["equity"]
                out.update(source="sqlite", balance=bal, equity=eq,
                           profit=row["profit"], margin=row["margin"],
                           currency=st.get("currency", "USD"),
                           eq_vs_bal_pct=((eq / bal - 1) * 100 if bal else 0.0))
        return out

    def equity_curve(self, limit=500):
        if self.demo:
            return demo_data.equity_curve(self.cfg["symbols"], self._magic_base, limit)
        con = self._db()
        if not con:
            return []
        rows = con.execute(
            "SELECT ts,balance,equity FROM equity ORDER BY ts DESC LIMIT ?",
            (limit,)).fetchall()
        con.close()
        rows = list(reversed(rows))
        return [{"ts": r["ts"], "balance": r["balance"], "equity": r["equity"]}
                for r in rows]

    # ---- open baskets grouped by symbol + side ----
    def baskets(self):
        if self.demo:
            return demo_data.baskets(self.cfg["symbols"], self._magic_base)
        if not self.ensure():
            return {"available": False, "baskets": []}
        pos = mt5.positions_get() or []
        groups = {}
        for p in pos:
            side = "BUY" if p.type == 0 else "SELL"
            key = (p.symbol, side)
            g = groups.setdefault(key, {
                "symbol": p.symbol, "side": side, "magic": p.magic,
                "levels": 0, "volume": 0.0, "wap": 0.0, "profit": 0.0,
                "trades": []})
            g["levels"] += 1
            g["volume"] += p.volume
            g["profit"] += p.profit + getattr(p, "swap", 0.0)
            g["trades"].append({
                "ticket": p.ticket, "level": p.comment, "volume": p.volume,
                "open": p.price_open, "current": p.price_current,
                "profit": p.profit, "swap": getattr(p, "swap", 0.0),
                "time": dt.datetime.fromtimestamp(p.time).isoformat(timespec="seconds"),
            })
        for g in groups.values():
            pv = sum(t["open"] * t["volume"] for t in g["trades"])
            g["wap"] = pv / g["volume"] if g["volume"] else 0.0
            g["trades"].sort(key=lambda t: t["time"])
        return {"available": True,
                "baskets": sorted(groups.values(),
                                  key=lambda x: (x["symbol"], x["side"]))}

    # ============================================================
    #  TAB 2 - active trades (flat list of every open position)
    # ============================================================
    def positions(self):
        if self.demo:
            return demo_data.positions(self.cfg["symbols"], self._magic_base)
        if not self.ensure():
            return {"available": False, "positions": []}
        pos = mt5.positions_get() or []
        out = []
        for p in pos:
            out.append({
                "ticket": p.ticket, "symbol": p.symbol,
                "side": "BUY" if p.type == 0 else "SELL",
                "level": p.comment, "volume": p.volume,
                "open": p.price_open, "current": p.price_current,
                "profit": p.profit, "swap": getattr(p, "swap", 0.0),
                "magic": p.magic,
                "time": dt.datetime.fromtimestamp(p.time).isoformat(timespec="seconds"),
            })
        out.sort(key=lambda t: t["time"], reverse=True)
        return {"available": True, "positions": out}

    # ============================================================
    #  closed deals (shared by analysis + history tabs)
    # ============================================================
    def _closed_deals(self, date_from, date_to):
        """Return every realized closing trade (entry==OUT) in [date_from, date_to].

        Pull the account's WHOLE history by passing date_from=EARLIEST. Results
        are cached for _DEALS_TTL seconds so live polling does not re-query MT5
        every refresh. The query reaches one day past date_to so deals stamped in
        broker-server time (which may run ahead of local time) are not missed at
        the upper edge — important for real-time freshness.
        """
        if not self.ensure():
            return None

        # When date_to is essentially "now", treat it as a live upper bound and
        # don't clamp — that keeps just-closed trades visible. Only a genuinely
        # past end date (history filter) is clamped back to its real boundary.
        now = dt.datetime.now()
        live = date_to >= now - dt.timedelta(minutes=1)
        upper_ts = None if live else date_to.timestamp()

        key = (round(date_from.timestamp()),
               "live" if live else round(date_to.timestamp()))
        cached = self._deals_cache.get(key)
        if cached and (time.time() - cached[0]) < _DEALS_TTL:
            return cached[1]

        deals = mt5.history_deals_get(date_from, date_to + dt.timedelta(days=1)) or []
        trades = []
        for d in deals:
            # entry: 0=IN, 1=OUT, 2=INOUT, 3=OUT_BY ; realized P/L on OUT
            if d.entry == 0:
                continue
            if not d.symbol:        # skip balance ops (deposits/withdrawals)
                continue
            if upper_ts is not None and d.time > upper_ts:
                continue            # respect an explicit historical end date
            side = self.side_of_magic(d.magic) or (
                "BUY" if d.type == 1 else "SELL")  # out-deal type is inverse
            trades.append({
                "ticket": d.ticket, "symbol": d.symbol, "side": side,
                "volume": d.volume,
                "profit": d.profit + getattr(d, "commission", 0.0) + getattr(d, "swap", 0.0),
                "magic": d.magic,
                "time": dt.datetime.fromtimestamp(d.time).isoformat(timespec="seconds"),
                "ts": d.time,
            })
        trades.sort(key=lambda t: t["ts"], reverse=True)
        self._deals_cache[key] = (time.time(), trades)
        return trades

    @staticmethod
    def _summary(trades):
        n = len(trades)
        wins = [t for t in trades if t["profit"] > 0]
        losses = [t for t in trades if t["profit"] < 0]
        gp = sum(t["profit"] for t in wins)
        gl = -sum(t["profit"] for t in losses)
        net = sum(t["profit"] for t in trades)
        w = len(wins)
        return {
            "trades": n,
            "wins": w, "losses": len(losses),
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

    # ============================================================
    #  TAB 3 - analysis (whole account + per side + per symbol)
    # ============================================================
    def analysis(self, days=90):
        """Realized-trade analytics. days=None => the account's entire history."""
        if self.demo:
            return demo_data.analysis(self.cfg["symbols"], self._magic_base, days)
        date_to = dt.datetime.now()
        date_from = EARLIEST if days is None else date_to - dt.timedelta(days=days)
        trades = self._closed_deals(date_from, date_to)
        if trades is None:
            return {"available": False}
        buy = [t for t in trades if t["side"] == "BUY"]
        sell = [t for t in trades if t["side"] == "SELL"]
        by_symbol = {}
        for t in trades:
            by_symbol.setdefault(t["symbol"], []).append(t)
        # cumulative realized pnl curve (oldest -> newest)
        chron = sorted(trades, key=lambda t: t["ts"])
        cum, run = [], 0.0
        for t in chron:
            run += t["profit"]
            cum.append({"time": t["time"], "cum": round(run, 2)})
        return {
            "available": True, "days": days if days is not None else "all",
            "overall": self._summary(trades),
            "buy": self._summary(buy),
            "sell": self._summary(sell),
            "by_symbol": {s: self._summary(v) for s, v in by_symbol.items()},
            "cumulative": cum,
            "pnl_values": [round(t["profit"], 2) for t in chron],
        }

    # ============================================================
    #  TAB 4 - history (date range + side + symbol filter)
    # ============================================================
    def history(self, date_from=None, date_to=None, side="ALL", symbol="ALL"):
        if self.demo:
            return demo_data.history(self.cfg["symbols"], self._magic_base,
                                     date_from, date_to, side, symbol)
        if date_to is None:
            date_to = dt.datetime.now()
        if date_from is None:
            date_from = date_to - dt.timedelta(days=30)
        trades = self._closed_deals(date_from, date_to)
        if trades is None:
            return {"available": False, "trades": [], "summary": {}}
        if side and side != "ALL":
            trades = [t for t in trades if t["side"] == side]
        if symbol and symbol != "ALL":
            trades = [t for t in trades if t["symbol"] == symbol]
        return {"available": True, "trades": trades,
                "summary": self._summary(trades)}

    # ============================================================
    #  status + events / error log
    # ============================================================
    def _status_rows(self, con):
        try:
            rows = con.execute("SELECT k,v FROM status").fetchall()
            return {r["k"]: r["v"] for r in rows}
        except Exception:
            return {}

    def status(self):
        if self.demo:
            return demo_data.status()
        con = self._db()
        st = {}
        if con:
            st = self._status_rows(con)
            con.close()
        active = False
        hb = st.get("heartbeat")
        if hb:
            try:
                last = dt.datetime.fromisoformat(hb)
                active = (dt.datetime.now() - last).total_seconds() < 30
            except Exception:
                active = False
        return {
            "mt5_connected": self.mt5_ready,
            "bot_state": st.get("state", "unknown"),
            "bot_active": active,
            "heartbeat": hb,
            "enable_trading": st.get("enable_trading", "?"),
            "last_error": st.get("last_error", ""),
        }

    def events(self, n=60, errors_only=False):
        if self.demo:
            return demo_data.events(n, errors_only)
        con = self._db()
        if not con:
            return []
        rows = con.execute(
            "SELECT ts,text FROM events ORDER BY ts DESC LIMIT ?", (n,)).fetchall()
        con.close()
        ev = [{"ts": r["ts"], "text": r["text"]} for r in rows]
        if errors_only:
            ev = [e for e in ev if any(k in e["text"] for k in
                  ("[ERR", "[FATAL", "[CONN", "STOP-LOSS", "FLOOR", "FAILED"))]
        return ev

    def symbols(self):
        return [s["name"] for s in self.cfg["symbols"]]
