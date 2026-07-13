"""
src/bot.py  -  DC TRADE 24/7 runner.
Run:  python run_bot.py        (from the project root)
  or  python -m src.bot

It loops every `loop_seconds`, evaluates each enabled symbol, enforces the
equity floor, and logs every snapshot to data/bot.sqlite so the DC TRADE
dashboard can show history even when the terminal is closed.
"""
import os
import sys
import time
import sqlite3
import datetime as dt
import warnings

import yaml

from .mt5_client import MT5Client
from .strategy import GridStrategy
from .without_SL_strategy import WithoutSLStrategy

warnings.filterwarnings("ignore", category=ResourceWarning)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "bot.sqlite")


def load_cfg():
    with open(os.path.join(ROOT, "config.yaml"), "r") as f:
        return yaml.safe_load(f)


def get_strategy_class(strategy_type):
    """Load strategy class based on config strategy_type."""
    if strategy_type == "without_sl":
        return WithoutSLStrategy
    # Default to GridStrategy
    return GridStrategy


def log(msg):
    print(f"{dt.datetime.now():%H:%M:%S}  {msg}", flush=True)


# ----------------------- persistence -----------------------
def init_db():
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS equity(
        ts TEXT, balance REAL, equity REAL, margin REAL, profit REAL)""")
    con.execute("""CREATE TABLE IF NOT EXISTS events(
        ts TEXT, text TEXT)""")
    # status table lets the dashboard show "bot active / stopped" reliably
    con.execute("""CREATE TABLE IF NOT EXISTS status(
        k TEXT PRIMARY KEY, v TEXT)""")
    con.commit()
    return con


def snapshot(con, acc):
    con.execute("INSERT INTO equity VALUES(?,?,?,?,?)",
                (dt.datetime.now().isoformat(timespec="seconds"),
                 acc.balance, acc.equity, acc.margin, acc.profit))
    con.commit()


def log_event(con, text):
    con.execute("INSERT INTO events VALUES(?,?)",
                (dt.datetime.now().isoformat(timespec="seconds"), text))
    con.commit()


def set_status(con, **kv):
    for k, v in kv.items():
        con.execute("INSERT INTO status(k,v) VALUES(?,?) "
                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))
    con.commit()


# ----------------------- safety -----------------------
def equity_floor_breached(cfg, acc):
    s = cfg["safety"]
    if not s["use_equity_floor"] or acc.balance <= 0:
        return False
    return acc.equity < acc.balance * s["equity_floor_pct"] / 100.0


def flatten_all(client):
    for p in client.positions():
        client.close_position(p)


# ----------------------- main loop -----------------------
def main():
    cfg = load_cfg()
    con = init_db()
    client = MT5Client(cfg)

    set_status(con, state="starting", heartbeat=dt.datetime.now().isoformat(timespec="seconds"))

    if not client.connect():
        set_status(con, state="error", last_error="MT5 connect failed")
        log_event(con, "[FATAL] MT5 connect failed")
        sys.exit(1)

    enable = cfg["bot"]["enable_trading"]
    log(f"DC TRADE bot — TRADING {'ENABLED' if enable else 'DISABLED (dry-run)'}")
    log_event(con, f"DC TRADE bot started — trading {'ENABLED' if enable else 'DRY-RUN'}")

    base = cfg["bot"]["magic_base"]
    loss_cfg = cfg.get("loss_control")
    strategy_type = cfg["bot"].get("strategy_type", "grid")
    StrategyClass = get_strategy_class(strategy_type)
    
    strategies = []
    for i, scfg in enumerate(cfg["symbols"]):
        if not scfg.get("enabled", True):
            continue
        mbuy = base + i * 10 + 1
        msell = base + i * 10 + 2
        strategies.append(
            StrategyClass(client, scfg, cfg["exit"], mbuy, msell, enable, loss_cfg))
        log(f"loaded {scfg['name']}  magicBuy={mbuy} magicSell={msell}  strategy={strategy_type}")

    for s in strategies:
        ok = False
        for _ in range(5):
            ok = client.select(s.symbol)
            if ok:
                break
            time.sleep(0.5)
        if not ok:
            log(f"⚠ symbol {s.symbol} not available in MT5 (will be skipped)")

    def evt(text):
        log(text)
        log_event(con, text)

    set_status(con, state="running", enable_trading=enable,
               heartbeat=dt.datetime.now().isoformat(timespec="seconds"))

    try:
        while True:
            try:
                if not client.ensure():
                    set_status(con, state="reconnecting",
                               heartbeat=dt.datetime.now().isoformat(timespec="seconds"))
                    time.sleep(5)
                    continue
            except (OSError, ConnectionResetError, ConnectionRefusedError) as e:
                log(f"[CONN] connection error: {e}. Reconnecting in 5s...")
                set_status(con, state="reconnecting", last_error=str(e))
                time.sleep(5)
                continue

            acc = client.account()
            if acc is None:
                time.sleep(cfg["bot"]["loop_seconds"])
                continue

            if equity_floor_breached(cfg, acc):
                evt(f"EQUITY FLOOR breached eq={acc.equity:.2f} bal={acc.balance:.2f} -> FLATTEN")
                if enable:
                    flatten_all(client)
            else:
                for s in strategies:
                    try:
                        s.step(evt)
                    except (OSError, ConnectionResetError):
                        log(f"[CONN] {s.symbol} connection interrupted, will retry")
                    except Exception as e:
                        log(f"[ERR] {s.symbol}: {e}")
                        log_event(con, f"[ERR] {s.symbol}: {e}")

            snapshot(con, acc)
            set_status(con, state="running",
                       heartbeat=dt.datetime.now().isoformat(timespec="seconds"),
                       balance=f"{acc.balance:.2f}", equity=f"{acc.equity:.2f}",
                       currency=getattr(acc, "currency", "USD"))
            time.sleep(cfg["bot"]["loop_seconds"])
    except KeyboardInterrupt:
        log("stopped by user")
        log_event(con, "DC TRADE bot stopped by user")
        set_status(con, state="stopped",
                   heartbeat=dt.datetime.now().isoformat(timespec="seconds"))
    except Exception as e:
        log(f"[FATAL] {e}")
        log_event(con, f"[FATAL] {e}")
        set_status(con, state="error", last_error=str(e))
    finally:
        log("cleaning up...")
        try:
            client.shutdown()
        except Exception:
            pass
        con.close()


if __name__ == "__main__":
    main()
