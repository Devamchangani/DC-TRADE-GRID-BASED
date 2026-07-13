"""
dashboard/app.py  -  DC TRADE dashboard (Flask + Jinja).

Run from the project root:
    python run_dashboard.py
then open http://127.0.0.1:8765

Serves one page (4 tabs) plus a small JSON API the page polls on the chosen
refresh interval. All money is sent in the account currency (USD); the browser
converts to INR with the live rate from /api/fx.
"""
import os
import datetime as dt

from flask import Flask, render_template, jsonify, request

from .data_provider import DataProvider
from . import fx
from . import backtest_service as bt

app = Flask(__name__, template_folder="templates", static_folder="static")
# Allow generous uploads for big history files (25 MB).
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024
DP = DataProvider()


# ----------------------------- page -----------------------------
@app.route("/")
def index():
    meta = {
        "symbols": DP.symbols(),
        "loss_control": DP.cfg.get("loss_control", {}),
        "exit": DP.cfg.get("exit", {}),
        "safety": DP.cfg.get("safety", {}),
        "backtest": bt.catalogue(),
    }
    return render_template("index.html", meta=meta)


# ----------------------------- API -----------------------------
@app.route("/api/fx")
def api_fx():
    return jsonify(fx.get_usd_inr())


@app.route("/api/status")
def api_status():
    return jsonify({"status": DP.status(),
                    "errors": DP.events(40, errors_only=True)})


@app.route("/api/overview")
def api_overview():
    return jsonify({
        "account": DP.account(),
        "equity_curve": DP.equity_curve(500),
        "baskets": DP.baskets(),
        "status": DP.status(),
        "events": DP.events(30),
        "fx": fx.get_usd_inr(),
        "server_time": dt.datetime.now().isoformat(timespec="seconds"),
    })


@app.route("/api/positions")
def api_positions():
    return jsonify({"positions": DP.positions(),
                    "fx": fx.get_usd_inr(),
                    "server_time": dt.datetime.now().isoformat(timespec="seconds")})


@app.route("/api/analysis")
def api_analysis():
    raw = request.args.get("days", "90")
    days = None if raw == "all" else int(raw)   # None => entire account history
    return jsonify({"analysis": DP.analysis(days), "fx": fx.get_usd_inr()})


@app.route("/api/history")
def api_history():
    def _parse(s):
        if not s:
            return None
        try:
            return dt.datetime.fromisoformat(s)
        except Exception:
            return None
    date_from = _parse(request.args.get("from"))
    date_to = _parse(request.args.get("to"))
    if date_to:
        date_to = date_to.replace(hour=23, minute=59, second=59)
    side = request.args.get("side", "ALL").upper()
    symbol = request.args.get("symbol", "ALL")
    return jsonify({"history": DP.history(date_from, date_to, side, symbol),
                    "fx": fx.get_usd_inr()})


# ----------------------------- backtest -----------------------------
@app.route("/api/backtest/run", methods=["POST"])
def api_backtest_run():
    """Auto (free API) or MT5 backtest. JSON body: symbol, source, interval, bars."""
    body = request.get_json(force=True, silent=True) or {}
    symbol = body.get("symbol", "XAUUSD")
    source = (body.get("source") or "auto").lower()
    interval = body.get("interval", "1h")
    try:
        bars = int(body.get("bars", 1000))
    except (TypeError, ValueError):
        bars = 1000
    try:
        if source == "mt5":
            df, src = bt.fetch_mt5(symbol, interval, bars)
        else:
            df, src = bt.fetch_auto(symbol, interval, bars)
        result = bt.run_backtest(symbol, df, source=src)
        return jsonify({"ok": True, **result})
    except bt.BacktestError as e:
        return jsonify({"ok": False, "error": str(e)})
    except Exception as e:                         # never 500 the dashboard
        return jsonify({"ok": False, "error": f"Unexpected error: {e}"})


@app.route("/api/backtest/upload", methods=["POST"])
def api_backtest_upload():
    """Backtest an uploaded CSV/Excel file. multipart: file=<...>, symbol=<...>."""
    symbol = request.form.get("symbol", "XAUUSD")
    f = request.files.get("file")
    if f is None or not f.filename:
        return jsonify({"ok": False, "error": "No file was uploaded."})
    try:
        df = bt.parse_upload(f.filename, f.read())
        result = bt.run_backtest(symbol, df, source=f"upload · {f.filename}")
        return jsonify({"ok": True, **result})
    except bt.BacktestError as e:
        return jsonify({"ok": False, "error": str(e)})
    except Exception as e:
        return jsonify({"ok": False, "error": f"Unexpected error: {e}"})


def main():
    port = int(os.environ.get("DC_TRADE_PORT", 8765))
    print(f"\n  DC TRADE Dashboard -> http://127.0.0.1:{port}\n")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
