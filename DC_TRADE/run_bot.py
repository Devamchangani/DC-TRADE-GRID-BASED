"""DC TRADE — start the trading bot.  Usage:  python run_bot.py

The live bot needs the Windows-only MetaTrader5 package and a running MT5
terminal, so it only runs on Windows. On macOS/Linux this prints a clear note
instead of a raw ImportError — develop here, run the bot on the Windows box.
"""
import sys


def main():
    try:
        import MetaTrader5  # noqa: F401  (presence check only)
    except ModuleNotFoundError:
        print(
            "\n  DC TRADE bot needs MetaTrader5, which is Windows-only.\n"
            f"  Detected platform: {sys.platform} — the live bot cannot run here.\n\n"
            "  • Develop/code on this machine, then run the bot on Windows\n"
            "    (with the MT5 terminal open and logged in).\n"
            "  • To preview the UI here without a broker:  python run_dashboard.py\n"
        )
        return
    from src.bot import main as bot_main
    bot_main()


if __name__ == "__main__":
    main()
