"""
dashboard/fx.py  -  live USD <-> INR rate for DC TRADE.

The dashboard reports money in the account currency (assumed USD). When the
user switches the dashboard to INR, every value is multiplied by the LIVE
USD->INR rate fetched here - never a hard-coded 80.

Strategy:
  * try several free, no-API-key providers in order
  * cache the result for CACHE_TTL seconds so we don't hammer the APIs
  * if every provider fails, fall back to the last known rate (or a clearly
    flagged default) and tell the UI the rate is stale.
"""
import os
import time
import urllib.request
import json

CACHE_TTL = 300          # seconds (5 min) - FX doesn't need per-second polling
_FALLBACK_RATE = 83.0    # only used if all providers fail AND no cached value

_PROVIDERS = [
    # (url, function that extracts the USD->INR float from parsed json)
    ("https://open.er-api.com/v6/latest/USD",
     lambda d: float(d["rates"]["INR"])),
    ("https://api.frankfurter.app/latest?from=USD&to=INR",
     lambda d: float(d["rates"]["INR"])),
    ("https://api.exchangerate.host/latest?base=USD&symbols=INR",
     lambda d: float(d["rates"]["INR"])),
]

_cache = {"rate": None, "ts": 0.0, "source": None, "stale": True}


def _fetch_once(url, extract):
    req = urllib.request.Request(url, headers={"User-Agent": "DC-TRADE/1.0"})
    with urllib.request.urlopen(req, timeout=4) as r:
        data = json.loads(r.read().decode("utf-8"))
    rate = extract(data)
    if rate and rate > 0:
        return rate
    raise ValueError("invalid rate")


def get_usd_inr(force=False):
    """Return a dict: {rate, source, stale, ts}. Cached for CACHE_TTL."""
    now = time.time()
    if (not force) and _cache["rate"] and (now - _cache["ts"] < CACHE_TTL):
        return dict(_cache)

    # Escape hatch for offline/restricted environments: skip network entirely.
    if os.environ.get("DC_TRADE_NO_FX") == "1":
        if not _cache["rate"]:
            _cache.update(rate=_FALLBACK_RATE, ts=now, source="offline", stale=True)
        return dict(_cache)

    for url, extract in _PROVIDERS:
        try:
            rate = _fetch_once(url, extract)
            _cache.update(rate=rate, ts=now,
                          source=url.split("/")[2], stale=False)
            return dict(_cache)
        except Exception:
            continue

    # all providers failed - keep last good value if we have one
    if _cache["rate"]:
        _cache["stale"] = True
        return dict(_cache)

    _cache.update(rate=_FALLBACK_RATE, ts=now, source="fallback", stale=True)
    return dict(_cache)
