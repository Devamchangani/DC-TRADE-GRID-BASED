"""
dashboard/backtest_service.py  -  on-demand backtesting for the DC TRADE UI.

The "05 Backtest" tab replays historical OHLC bars through the SAME GridStrategy
the live bot uses (via src/backtest.py's SimBroker), so what you see backtested
is exactly what runs live — grid entries, money take-profit, per-side loss stop
and cooldown included.

Three ways to get the bars:
  * AUTO   - download free, no-API-key OHLC from Binance (fallback Coinbase).
             BTCUSD -> BTCUSDT ;  XAUUSD -> PAXGUSDT (PAX Gold tracks spot gold).
  * UPLOAD - a .csv / .xlsx file the user provides (time,open,high,low,close).
  * MT5    - pulled straight from a connected MetaTrader 5 terminal (Windows).

Everything is defensive: network/format failures raise BacktestError with a
clear, user-facing message instead of crashing the dashboard.
"""
import io
import os
import sys
import ssl
import csv
import math
import json
import time
import datetime as dt
import urllib.request
import urllib.error

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# The live strategy engine + the simulated broker (single source of truth).
from src import backtest as engine   # noqa: E402

import yaml  # noqa: E402

# --- optional MT5 (only present on a Windows box with the terminal) ----------
try:
    import MetaTrader5 as mt5
    _HAS_MT5 = True
except Exception:
    mt5 = None
    _HAS_MT5 = False


class BacktestError(Exception):
    """User-facing error (bad symbol, no data, unreachable API, bad file…)."""


# ============================================================
#  symbol catalogue
# ============================================================
# point     : price increment of one "point" (matches the broker quote)
# contract  : contract size used for P/L = price_move * volume * contract
# spread    : default modelled spread in points (overridable from the UI)
# binance   : Binance spot symbol used for the AUTO source
# coinbase  : Coinbase product id used as the AUTO fallback
SYMBOLS = {
    "XAUUSD": {"point": 0.01, "contract": 100.0, "spread_pts": 30,
               "binance": "PAXGUSDT", "coinbase": "PAXG-USD",
               "label": "Gold (XAUUSD · via PAX Gold)"},
    "BTCUSD": {"point": 0.01, "contract": 1.0, "spread_pts": 200,
               "binance": "BTCUSDT", "coinbase": "BTC-USD",
               "label": "Bitcoin (BTCUSD)"},
}

# Used when config.yaml has no matching symbol block (so the tab always works).
DEFAULT_CFG = {
    "XAUUSD": {"name": "XAUUSD", "base_lot": 0.02, "lot_step": 0.02,
               "max_levels": 8, "grid_step_pts": 180, "take_profit_pts": 600,
               "trade_buy_side": True, "trade_sell_side": True},
    "BTCUSD": {"name": "BTCUSD", "base_lot": 0.01, "lot_step": 0.02,
               "max_levels": 10, "grid_step_pts": 4000, "take_profit_pts": 30000,
               "trade_buy_side": True, "trade_sell_side": True},
}

INTERVALS = ["5m", "15m", "1h", "4h", "1d"]   # offered in the UI
MAX_BARS = 5000
MIN_BARS = 50

# Binance kline interval -> seconds (for sanity + Coinbase mapping).
_BINANCE_SECS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600,
                 "4h": 14400, "1d": 86400}
# Coinbase only supports these granularities (seconds).
_COINBASE_GRAN = {60, 300, 900, 3600, 21600, 86400}

_HTTP_HEADERS = {"User-Agent": "DC-TRADE/1.0 (+backtest)"}


# ============================================================
#  config + symbol resolution
# ============================================================
def _load_cfg():
    try:
        with open(os.path.join(ROOT, "config.yaml")) as f:
            return yaml.safe_load(f) or {}
    except Exception:
        return {}


def _key_for(symbol):
    s = (symbol or "").upper()
    if s.startswith("BTC"):
        return "BTCUSD"
    if s.startswith("XAU") or "GOLD" in s or s.startswith("PAXG"):
        return "XAUUSD"
    raise BacktestError(f"Unknown symbol '{symbol}'. Use XAUUSD or BTCUSD.")


def resolve_symbol(symbol):
    """Return (key, symbol_cfg, meta). symbol_cfg carries the grid params the
    live bot uses for this instrument (taken from config.yaml when present)."""
    key = _key_for(symbol)
    meta = SYMBOLS[key]
    cfg = _load_cfg()
    scfg = None
    for s in cfg.get("symbols", []) or []:
        nm = str(s.get("name", "")).upper()
        if (key == "BTCUSD" and nm.startswith("BTC")) or \
           (key == "XAUUSD" and nm.startswith("XAU")):
            scfg = dict(s)
            break
    if scfg is None:
        scfg = dict(DEFAULT_CFG[key])
    return key, scfg, meta


# ============================================================
#  HTTP helper
# ============================================================
def _ssl_contexts():
    """SSL contexts to try, in order of preference.

    Some Python installs (notably the macOS python.org build) ship without the
    system CA bundle wired in, so a verifying request to a perfectly valid host
    fails with CERTIFICATE_VERIFY_FAILED. We try, in order:
      1) certifi's CA bundle (correct + verified) if the package is installed,
      2) the default verifying context,
      3) an UNVERIFIED context as a last resort.
    Step 3 is acceptable here because we only fetch PUBLIC, read-only market
    data (no credentials, no account access) — the same bytes `curl` returns.
    """
    ctxs = []
    try:
        import certifi
        ctxs.append(ssl.create_default_context(cafile=certifi.where()))
    except Exception:
        pass
    try:
        ctxs.append(ssl.create_default_context())
    except Exception:
        pass
    ctxs.append(ssl._create_unverified_context())
    return ctxs


def _http_json(url, timeout=10):
    req = urllib.request.Request(url, headers=_HTTP_HEADERS)
    last_err = None
    for ctx in _ssl_contexts():
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError:
            raise                       # a real HTTP status — don't retry TLS
        except (ssl.SSLError, urllib.error.URLError) as e:
            last_err = e
            continue                    # TLS/conn problem — try the next context
    raise last_err if last_err else urllib.error.URLError("request failed")


# ============================================================
#  AUTO data — Binance (primary) then Coinbase (fallback)
# ============================================================
_BINANCE_HOSTS = ["https://data-api.binance.vision", "https://api.binance.com"]


def _fetch_binance(bsym, interval, bars):
    """Paginate Binance klines backwards until we have `bars` bars (max 1000/req)."""
    bars = max(MIN_BARS, min(int(bars), MAX_BARS))
    rows = []
    end_ms = None
    guard = 0
    while len(rows) < bars and guard < 12:
        guard += 1
        lim = min(1000, bars - len(rows))
        suffix = f"/api/v3/klines?symbol={bsym}&interval={interval}&limit={lim}"
        if end_ms is not None:
            suffix += f"&endTime={end_ms}"
        data = None
        last_err = None
        for host in _BINANCE_HOSTS:
            try:
                data = _http_json(host + suffix, timeout=10)
                break
            except Exception as e:        # try the next host
                last_err = e
                continue
        if data is None:
            raise BacktestError(f"Binance unreachable ({last_err}).")
        if not isinstance(data, list) or not data:
            break
        rows = data + rows                 # prepend older batch
        end_ms = int(data[0][0]) - 1       # 1ms before the oldest we got
        if len(data) < lim:
            break                          # no more history available
    if not rows:
        raise BacktestError(f"Binance returned no data for {bsym}.")
    # kline: [openTime, open, high, low, close, volume, closeTime, ...]
    df = pd.DataFrame(rows, columns=[
        "t", "open", "high", "low", "close", "v",
        "ct", "qv", "n", "tb", "tq", "ig"])
    df["time"] = pd.to_datetime(df["t"].astype("int64"), unit="ms")
    return _normalize(df[["time", "open", "high", "low", "close"]])


def _fetch_coinbase(csym, interval, bars):
    """Coinbase fallback. One request, up to 300 most-recent candles."""
    secs = _BINANCE_SECS.get(interval, 3600)
    if secs not in _COINBASE_GRAN:        # snap 4h -> 1h (Coinbase has no 4h)
        secs = 3600
    url = (f"https://api.exchange.coinbase.com/products/{csym}/candles"
           f"?granularity={secs}")
    try:
        data = _http_json(url, timeout=10)
    except Exception as e:
        raise BacktestError(f"Coinbase unreachable ({e}).")
    if not isinstance(data, list) or not data:
        raise BacktestError(f"Coinbase returned no data for {csym}.")
    # candle: [time(s), low, high, open, close, volume]
    df = pd.DataFrame(data, columns=["t", "low", "high", "open", "close", "v"])
    df["time"] = pd.to_datetime(df["t"].astype("int64"), unit="s")
    return _normalize(df[["time", "open", "high", "low", "close"]])


def fetch_auto(symbol, interval, bars):
    """Return (DataFrame, source_label). Binance first, Coinbase as fallback."""
    if interval not in INTERVALS:
        raise BacktestError(f"Unsupported timeframe '{interval}'.")
    _, _, meta = resolve_symbol(symbol)
    try:
        df = _fetch_binance(meta["binance"], interval, bars)
        return df, f"auto · Binance {meta['binance']}"
    except BacktestError as primary_err:
        # fall back to Coinbase; if that also fails, report the original error
        try:
            df = _fetch_coinbase(meta["coinbase"], interval, bars)
            return df, f"auto · Coinbase {meta['coinbase']} (fallback)"
        except BacktestError:
            raise primary_err


# ============================================================
#  MT5 data (only on a connected Windows terminal)
# ============================================================
def mt5_available():
    if not _HAS_MT5:
        return False
    try:
        return mt5.account_info() is not None or mt5.terminal_info() is not None
    except Exception:
        return False


def fetch_mt5(symbol, interval, bars):
    if not _HAS_MT5:
        raise BacktestError("MetaTrader5 is not installed on this machine "
                            "(it is Windows-only). Use Auto or Upload instead.")
    tfmap = {"5m": mt5.TIMEFRAME_M5, "15m": mt5.TIMEFRAME_M15,
             "1h": mt5.TIMEFRAME_H1, "4h": mt5.TIMEFRAME_H4,
             "1d": mt5.TIMEFRAME_D1}
    tf = tfmap.get(interval, mt5.TIMEFRAME_H1)
    bars = max(MIN_BARS, min(int(bars), MAX_BARS))
    try:
        if mt5.terminal_info() is None:
            mt5.initialize()
        # the broker's own symbol name (e.g. XAUUSD, BTCUSDc) — resolve loosely
        _, scfg, _ = resolve_symbol(symbol)
        mt5_sym = scfg.get("name", symbol)
        mt5.symbol_select(mt5_sym, True)
        rates = mt5.copy_rates_from_pos(mt5_sym, tf, 0, bars)
    except Exception as e:
        raise BacktestError(f"MT5 history pull failed: {e}")
    if rates is None or len(rates) == 0:
        raise BacktestError(f"MT5 returned no bars for {symbol}. Is the symbol "
                            "in Market Watch?")
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s")
    return _normalize(df[["time", "open", "high", "low", "close"]]), \
        f"MT5 · {symbol}"


# ============================================================
#  UPLOAD parsing  (.csv / .xlsx / .xls)
# ============================================================
_COL_ALIASES = {
    "time": "time", "date": "time", "datetime": "time", "timestamp": "time",
    "open": "open", "o": "open", "<open>": "open",
    "high": "high", "h": "high", "<high>": "high",
    "low": "low", "l": "low", "<low>": "low",
    "close": "close", "c": "close", "price": "close", "<close>": "close",
}


def parse_upload(filename, raw):
    """Parse uploaded bytes into a normalized OHLC DataFrame."""
    name = (filename or "").lower()
    if not raw:
        raise BacktestError("Uploaded file is empty.")
    try:
        if name.endswith((".xlsx", ".xls")):
            try:
                df = pd.read_excel(io.BytesIO(raw))
            except ImportError:
                raise BacktestError(
                    "Reading Excel needs the 'openpyxl' package "
                    "(pip install openpyxl) — or upload a .csv instead.")
        else:
            # CSV/TSV: sniff the delimiter from a text sample.
            text = raw.decode("utf-8-sig", errors="replace")
            try:
                dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
                sep = dialect.delimiter
            except Exception:
                sep = ","
            df = pd.read_csv(io.StringIO(text), sep=sep)
    except BacktestError:
        raise
    except Exception as e:
        raise BacktestError(f"Could not read the file: {e}")
    return _normalize(df, from_upload=True)


# ============================================================
#  normalize any frame -> time,open,high,low,close  (clean + sorted)
# ============================================================
def _synth_index(n):
    return pd.date_range(end=pd.Timestamp.utcnow().tz_localize(None),
                         periods=n, freq="h")


def _parse_time(col):
    """Robustly parse a time column: epoch numbers OR mixed date strings."""
    s = pd.Series(col)
    # numeric column -> treat as a Unix epoch (seconds / millis / micros)
    num = pd.to_numeric(s, errors="coerce")
    if num.notna().mean() > 0.9:
        mx = num.dropna().abs().max() if num.notna().any() else 0
        unit = "ms" if mx >= 1e12 else ("s" if mx >= 1e9 else None)
        if unit:
            return pd.to_datetime(num, unit=unit, errors="coerce")
    # string dates — let pandas infer per-element ("mixed" handles ragged data)
    try:
        out = pd.to_datetime(s, errors="coerce", format="mixed")
    except Exception:
        out = pd.to_datetime(s, errors="coerce")
    return out


def _normalize(df, from_upload=False):
    if df is None or len(df) == 0:
        raise BacktestError("No rows found in the data.")
    df = df.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]
    # map aliases (and tolerate a leading index column on uploads)
    renamed = {}
    for c in df.columns:
        if c in _COL_ALIASES:
            renamed[c] = _COL_ALIASES[c]
    df = df.rename(columns=renamed)

    needed = ["open", "high", "low", "close"]
    missing = [c for c in needed if c not in df.columns]
    if missing:
        raise BacktestError(
            "File is missing column(s): " + ", ".join(missing) +
            ". Expected headers: time, open, high, low, close.")

    if "time" not in df.columns:
        if from_upload:
            # no time column — synthesize an hourly index so the engine still runs
            df["time"] = _synth_index(len(df))
        else:
            raise BacktestError("Data has no time column.")
    else:
        df["time"] = _parse_time(df["time"])
        # If the column was unparseable (e.g. an odd custom format), don't fail
        # an upload over it — fall back to a synthetic hourly index. The grid
        # only needs bar ORDER plus sensible spacing for the cooldown.
        if df["time"].isna().all() and from_upload:
            df["time"] = _synth_index(len(df))

    for c in needed:
        df[c] = pd.to_numeric(df[c], errors="coerce")

    df = df[["time", "open", "high", "low", "close"]].dropna()
    df = df.sort_values("time").drop_duplicates(subset="time")
    df = df.reset_index(drop=True)
    if len(df) < 2:
        raise BacktestError(
            "Not enough valid OHLC rows after cleaning (need at least 2).")
    return df


# ============================================================
#  run the backtest + build the JSON result
# ============================================================
def _exit_cfg():
    cfg = _load_cfg()
    e = cfg.get("exit") or {}
    return {
        "use_money_tp": bool(e.get("use_money_tp", True)),
        "profit_per_001lot": float(e.get("profit_per_001lot", 3.0)),
    }


def _loss_cfg():
    cfg = _load_cfg()
    lc = cfg.get("loss_control")
    return dict(lc) if lc else None


def _summary(trades, eq_values):
    """Performance summary in the same shape the Analysis tab uses, plus dd."""
    n = len(trades)
    wins = [t for t in trades if t["profit"] > 0]
    losses = [t for t in trades if t["profit"] < 0]
    gp = sum(t["profit"] for t in wins)
    gl = -sum(t["profit"] for t in losses)
    net = sum(t["profit"] for t in trades)
    w = len(wins)
    # max drawdown from the mark-to-market equity curve
    peak = None
    maxdd = 0.0
    for v in eq_values:
        peak = v if peak is None else max(peak, v)
        maxdd = min(maxdd, v - peak)
    pf = round(gp / gl, 3) if gl else None        # None == no losses (avoid inf)
    return {
        "trades": n, "wins": w, "losses": len(losses),
        "win_rate": round(100 * w / n, 2) if n else 0.0,
        "gross_profit": round(gp, 2), "gross_loss": round(gl, 2),
        "net": round(net, 2),
        "profit_factor": pf,
        "avg_win": round(gp / len(wins), 2) if wins else 0.0,
        "avg_loss": round(gl / len(losses), 2) if losses else 0.0,
        "expectancy": round(net / n, 2) if n else 0.0,
        "largest_win": round(max((t["profit"] for t in trades), default=0.0), 2),
        "largest_loss": round(min((t["profit"] for t in trades), default=0.0), 2),
        "max_drawdown": round(maxdd, 2),
    }


def _downsample(pairs, target=300):
    """Thin a list of (time, value) down to ~target points, keeping the last."""
    n = len(pairs)
    if n <= target:
        return pairs
    step = math.ceil(n / target)
    out = pairs[::step]
    if out[-1] is not pairs[-1]:
        out.append(pairs[-1])
    return out


def run_backtest(symbol, df, spread_pts=None, source="upload"):
    key, scfg, meta = resolve_symbol(symbol)
    point = meta["point"]
    contract = meta["contract"]
    spread = meta["spread_pts"] if spread_pts is None else int(spread_pts)

    exit_cfg = _exit_cfg()
    loss_cfg = _loss_cfg()

    try:
        broker = engine.run(scfg, exit_cfg, df, point, contract, spread,
                            loss_cfg=loss_cfg)
    except Exception as e:
        raise BacktestError(f"Backtest engine error: {e}")

    closed = broker.closed_trades            # list of dicts
    eq_pairs = broker.equity_curve           # list of (time, equity)
    eq_values = [v for _, v in eq_pairs]

    summary = _summary(closed, eq_values)

    # trades for the table: newest first, cap to keep the payload light
    trades = sorted(closed, key=lambda t: t["close_time"], reverse=True)
    trades_out = [{
        "close_time": t["close_time"].isoformat(timespec="seconds"),
        "open_time": t["open_time"].isoformat(timespec="seconds"),
        "symbol": t["symbol"], "side": t["side"], "level": t["level"],
        "volume": round(t["volume"], 2),
        "open": round(t["open"], 5), "close": round(t["close"], 5),
        "profit": round(t["profit"], 2),
    } for t in trades[:400]]

    # equity curve for the chart (downsampled)
    eq_ds = _downsample(eq_pairs, 300)
    equity = [{"t": (t.isoformat(timespec="seconds")
                     if hasattr(t, "isoformat") else str(t)),
               "equity": round(v, 2)} for t, v in eq_ds]

    pnl_values = [round(t["profit"], 2)
                  for t in sorted(closed, key=lambda x: x["close_time"])]

    return {
        "symbol": key, "label": meta["label"], "source": source,
        "bars": int(len(df)),
        "from": df["time"].iloc[0].isoformat(timespec="seconds"),
        "to": df["time"].iloc[-1].isoformat(timespec="seconds"),
        "params": {
            "point": point, "contract": contract, "spread_pts": spread,
            "base_lot": scfg.get("base_lot"), "lot_step": scfg.get("lot_step"),
            "max_levels": scfg.get("max_levels"),
            "grid_step_pts": scfg.get("grid_step_pts"),
            "take_profit_pts": scfg.get("take_profit_pts"),
            "use_money_tp": exit_cfg["use_money_tp"],
            "profit_per_001lot": exit_cfg["profit_per_001lot"],
            "loss_control": loss_cfg or {},
        },
        "stats": summary,
        "equity": equity,
        "trades": trades_out,
        "pnl_values": pnl_values,
    }


def catalogue():
    """Small metadata block for the UI (symbols + intervals + mt5 availability)."""
    return {
        "symbols": [{"key": k, "label": v["label"]} for k, v in SYMBOLS.items()],
        "intervals": INTERVALS,
        "mt5_available": mt5_available(),
        "max_bars": MAX_BARS,
    }
