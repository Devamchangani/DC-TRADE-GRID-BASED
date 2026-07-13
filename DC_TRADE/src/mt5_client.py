"""
mt5_client.py
Thin wrapper around the official MetaTrader5 package: connect, read
account/positions/ticks, send market orders, close positions.
Docs: https://www.mql5.com/en/docs/python_metatrader5
"""
import time
import MetaTrader5 as mt5


class MT5Client:
    def __init__(self, cfg: dict):
        self.cfg = cfg

    # ---------- connection ----------
    def connect(self) -> bool:
        m = self.cfg["mt5"]
        # mt5.initialize accepts only the optional `path` argument.
        # Do not pass login/password/server to initialize() — call mt5.login()
        init_kwargs = {}
        if m.get("terminal_path"):
            init_kwargs["path"] = m["terminal_path"]
        ok = mt5.initialize(**init_kwargs) if init_kwargs else mt5.initialize()
        if not ok:
            print("[MT5] initialize() failed:", mt5.last_error())
            return False
        # explicit login if credentials were given
        if m.get("login"):
            if not mt5.login(int(m["login"]), password=m["password"], server=m["server"]):
                print("[MT5] login() failed:", mt5.last_error())
                return False
        ai = mt5.account_info()
        if ai is None:
            print("[MT5] account_info() is None:", mt5.last_error())
            return False
        print(f"[MT5] connected: #{ai.login}  {ai.server}  "
              f"balance={ai.balance:.2f} {ai.currency}")
        return True

    def shutdown(self):
        mt5.shutdown()

    def ensure(self) -> bool:
        """Reconnect if the terminal dropped."""
        try:
            if mt5.terminal_info() is None or mt5.account_info() is None:
                print("[MT5] connection lost, reconnecting...")
                try:
                    mt5.shutdown()
                except Exception:
                    pass
                time.sleep(2)
                return self.connect()
        except (OSError, ConnectionRefusedError, ConnectionResetError):
            # Re-raise connection errors so main loop can handle them
            raise
        except Exception:
            # Other errors - try to reconnect
            pass
        return True

    # ---------- market data ----------
    def select(self, symbol: str):
        # Try to make the symbol available in Market Watch. Return True when
        # selection succeeded so callers can decide how to proceed.
        # Quiet=False will suppress logging of failures during internal retries.
        try:
            ok = mt5.symbol_select(symbol, True)
        except Exception:
            ok = False
        return ok

    def tick(self, symbol: str):
        tk = mt5.symbol_info_tick(symbol)
        # If no tick is available, try to select the symbol silently and retry once.
        if tk is None:
            try:
                mt5.symbol_select(symbol, True)
            except Exception:
                pass
            tk = mt5.symbol_info_tick(symbol)
        return tk

    def info(self, symbol: str):
        si = mt5.symbol_info(symbol)
        # If symbol_info is None, try selecting the symbol silently and re-query once.
        if si is None:
            try:
                mt5.symbol_select(symbol, True)
            except Exception:
                pass
            si = mt5.symbol_info(symbol)
        return si

    def point(self, symbol: str) -> float:
        si = mt5.symbol_info(symbol)
        return si.point if si else 0.0

    # ---------- positions ----------
    def positions(self, symbol: str = None, magic: int = None):
        pos = mt5.positions_get(symbol=symbol) if symbol else mt5.positions_get()
        pos = list(pos) if pos else []
        if magic is not None:
            pos = [p for p in pos if p.magic == magic]
        return pos

    def account(self):
        return mt5.account_info()

    # ---------- order helpers ----------
    def _filling(self, symbol: str):
        si = mt5.symbol_info(symbol)
        mode = si.filling_mode if si else 0
        # prefer IOC, fall back to FOK, then RETURN
        if mode & 2:
            return mt5.ORDER_FILLING_IOC
        if mode & 1:
            return mt5.ORDER_FILLING_FOK
        return mt5.ORDER_FILLING_RETURN

    def market_order(self, symbol, is_buy, volume, magic, comment, deviation=30):
        tk = mt5.symbol_info_tick(symbol)
        price = tk.ask if is_buy else tk.bid
        req = {
            "action":       mt5.TRADE_ACTION_DEAL,
            "symbol":       symbol,
            "volume":       float(volume),
            "type":         mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL,
            "price":        price,
            "deviation":    deviation,
            "magic":        magic,
            "comment":      comment,
            "type_time":    mt5.ORDER_TIME_GTC,
            "type_filling": self._filling(symbol),
        }
        r = mt5.order_send(req)
        if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
            print(f"[ORDER] {comment} FAILED:", getattr(r, "retcode", None), getattr(r, "comment", ""))
        return r

    def close_position(self, pos, deviation=30):
        tk = mt5.symbol_info_tick(pos.symbol)
        is_buy = (pos.type == mt5.POSITION_TYPE_BUY)
        price = tk.bid if is_buy else tk.ask
        req = {
            "action":       mt5.TRADE_ACTION_DEAL,
            "symbol":       pos.symbol,
            "volume":       pos.volume,
            "type":         mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
            "position":     pos.ticket,
            "price":        price,
            "deviation":    deviation,
            "magic":        pos.magic,
            "comment":      "basket close",
            "type_time":    mt5.ORDER_TIME_GTC,
            "type_filling": self._filling(pos.symbol),
        }
        return mt5.order_send(req)
