"""
Stage 5 — Historical Market Price Collector for Event Study Analysis.

Ingests real historical daily (`1d`) bars into `historical_market_prices`:
- Yahoo Finance: DXY (DX-Y.NYB), XAUUSD proxy (GC=F Gold Futures), EURUSD (EURUSD=X), USDJPY (USDJPY=X)
- FRED Official: US02Y (DGS2), US10Y (DGS10), US10Y_REAL (DFII10)

Never fabricates prices. Explicitly documents intraday limitation (free Yahoo API only keeps ~7d of 1m bars).
"""

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

try:
    from api.historical.db import HistoricalDB
except ImportError:
    from historical.db import HistoricalDB


YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
FRED_BASE_URL = "https://api.stlouisfed.org/fred/series/observations"

MARKET_INSTRUMENTS_CATALOG: List[Dict[str, Any]] = [
    {
        "instrument": "DXY",
        "label": "US Dollar Index (DXY)",
        "source": "YAHOO",
        "symbol": "DX-Y.NYB",
        "move_unit": "%",
        "expected_beat_sign": 1,   # Strong US data -> DXY tends to rise
    },
    {
        "instrument": "XAUUSD",
        "label": "Gold Futures Proxy (GC=F)",
        "source": "YAHOO",
        "symbol": "GC=F",
        "move_unit": "%",
        "expected_beat_sign": -1,  # Strong US data -> Gold tends to fall
    },
    {
        "instrument": "US02Y",
        "label": "US 2-Year Treasury Yield",
        "source": "FRED",
        "symbol": "DGS2",
        "move_unit": "bps",
        "expected_beat_sign": 1,   # Strong US data -> US2Y rises (bps)
    },
    {
        "instrument": "US10Y",
        "label": "US 10-Year Treasury Yield",
        "source": "FRED",
        "symbol": "DGS10",
        "move_unit": "bps",
        "expected_beat_sign": 1,
    },
    {
        "instrument": "EURUSD",
        "label": "EUR/USD Spot",
        "source": "YAHOO",
        "symbol": "EURUSD=X",
        "move_unit": "%",
        "expected_beat_sign": -1,
    },
    {
        "instrument": "USDJPY",
        "label": "USD/JPY Spot",
        "source": "YAHOO",
        "symbol": "USDJPY=X",
        "move_unit": "%",
        "expected_beat_sign": 1,
    },
]


async def ingest_market_prices_yahoo(
    db: HistoricalDB,
    range_str: str = "2y",
    interval: str = "1d",
) -> Dict[str, Any]:
    """
    Fetch real daily OHLC bars from Yahoo Finance for DXY, XAUUSD (GC=F), EURUSD, USDJPY
    and upsert into `historical_market_prices`.
    """
    import httpx  # Lazy import so offline tests run without httpx installed

    yahoo_items = [m for m in MARKET_INSTRUMENTS_CATALOG if m["source"] == "YAHOO"]
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; MacroPulse/5.0; +https://analisekonomic.vercel.app)",
        "Accept": "application/json",
    }
    timeout = httpx.Timeout(10.0, connect=4.0)
    summary: Dict[str, Any] = {"ingested_bars": 0, "instruments": {}}

    async with httpx.AsyncClient(timeout=timeout, headers=headers, follow_redirects=True) as client:
        for item in yahoo_items:
            inst = item["instrument"]
            sym = item["symbol"]
            try:
                url = YAHOO_CHART_URL.format(symbol=sym)
                resp = await client.get(url, params={"range": range_str, "interval": interval})
                resp.raise_for_status()
                payload = resp.json()
                result = (payload.get("chart") or {}).get("result") or []
                if not result:
                    summary["instruments"][inst] = {"status": "empty", "bars": 0}
                    continue
                res0 = result[0]
                timestamps = res0.get("timestamp") or []
                quote = ((res0.get("indicators") or {}).get("quote") or [{}])[0]
                opens = quote.get("open") or []
                highs = quote.get("high") or []
                lows = quote.get("low") or []
                closes = quote.get("close") or []

                count = 0
                for idx, ts in enumerate(timestamps):
                    c = closes[idx] if idx < len(closes) else None
                    if c is None:
                        continue
                    bar_date = datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")
                    o = opens[idx] if idx < len(opens) and opens[idx] is not None else c
                    h = highs[idx] if idx < len(highs) and highs[idx] is not None else c
                    l = lows[idx] if idx < len(lows) and lows[idx] is not None else c

                    db.execute(
                        """
                        INSERT INTO historical_market_prices (
                            instrument, timeframe, bar_timestamp,
                            open_price, high_price, low_price, close_price, source_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(instrument, timeframe, bar_timestamp, source_id) DO UPDATE SET
                            open_price = excluded.open_price,
                            high_price = excluded.high_price,
                            low_price = excluded.low_price,
                            close_price = excluded.close_price
                        """,
                        (inst, interval, bar_date, float(o), float(h), float(l), float(c), f"YAHOO:{sym}"),
                    )
                    count += 1

                summary["ingested_bars"] += count
                summary["instruments"][inst] = {"status": "ok", "bars": count, "symbol": sym}
            except Exception as exc:
                summary["instruments"][inst] = {"status": "error", "error_type": type(exc).__name__, "bars": 0}
            await asyncio.sleep(0.1)

    return summary


async def ingest_market_prices_fred(
    db: HistoricalDB,
    fred_api_key: str,
    observation_start: str = "2020-01-01",
) -> Dict[str, Any]:
    """
    Fetch official daily Treasury Yields (US02Y=DGS2, US10Y=DGS10) from FRED
    and upsert into `historical_market_prices`.
    """
    if not fred_api_key:
        return {"status": "skipped", "detail": "FRED_API_KEY tidak tersedia.", "ingested_bars": 0}

    import httpx  # Lazy import

    fred_items = [m for m in MARKET_INSTRUMENTS_CATALOG if m["source"] == "FRED"]
    timeout = httpx.Timeout(10.0, connect=4.0)
    summary: Dict[str, Any] = {"ingested_bars": 0, "instruments": {}}

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        for item in fred_items:
            inst = item["instrument"]
            sid = item["symbol"]
            try:
                resp = await client.get(
                    FRED_BASE_URL,
                    params={
                        "series_id": sid,
                        "api_key": fred_api_key,
                        "file_type": "json",
                        "observation_start": observation_start,
                        "sort_order": "asc",
                    },
                )
                resp.raise_for_status()
                obs_list = resp.json().get("observations") or []
                count = 0
                for obs in obs_list:
                    val_s = obs.get("value", ".")
                    if val_s in (".", "", None):
                        continue
                    v = float(val_s)
                    d = obs["date"]
                    db.execute(
                        """
                        INSERT INTO historical_market_prices (
                            instrument, timeframe, bar_timestamp,
                            open_price, high_price, low_price, close_price, source_id
                        ) VALUES (?, '1d', ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(instrument, timeframe, bar_timestamp, source_id) DO UPDATE SET
                            close_price = excluded.close_price
                        """,
                        (inst, d, v, v, v, v, f"FRED:{sid}"),
                    )
                    count += 1
                summary["ingested_bars"] += count
                summary["instruments"][inst] = {"status": "ok", "bars": count, "series_id": sid}
            except Exception as exc:
                summary["instruments"][inst] = {"status": "error", "error_type": type(exc).__name__, "bars": 0}
            await asyncio.sleep(0.1)

    return summary
