import asyncio
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

# Load local .env if present (Vercel injects environment variables natively)
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

WIB_TZ = timezone(timedelta(hours=7))

FAIRECONOMY_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
FRED_BASE_URL = "https://api.stlouisfed.org/fred/series/observations"

HARI_ID = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]
BULAN_ID = [
    "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
    "Jul", "Agu", "Sep", "Okt", "Nov", "Des",
]

# 16 Official FRED Leading Indicator Series grouped into 3 Macro Clusters
FRED_SERIES_CONFIG: List[Dict[str, Any]] = [
    # 1. Klaster Tenaga Kerja (Prediktor NFP)
    {
        "series_id": "ICSA",
        "name": "Initial Jobless Claims",
        "short_name": "Initial Claims",
        "cluster": "labor",
        "cluster_label": "Tenaga Kerja (Prediktor NFP)",
        "units": "lin",
        "direction": -1,  # Inversi: klaim turun = pasar kerja kuat (Hawkish USD / Bearish Gold)
        "weight": 20,
        "scale": 15000.0,
        "display_format": "K_div1000",
        "frequency": "Mingguan",
        "description": "Klaim tunjangan pengangguran awal (Inversi: turun = NFP cenderung kuat).",
    },
    {
        "series_id": "CCSA",
        "name": "Continuing Jobless Claims",
        "short_name": "Continuing Claims",
        "cluster": "labor",
        "cluster_label": "Tenaga Kerja (Prediktor NFP)",
        "units": "lin",
        "direction": -1,  # Inversi
        "weight": 15,
        "scale": 50000.0,
        "display_format": "K_div1000",
        "frequency": "Mingguan",
        "description": "Klaim pengangguran lanjutan (Inversi: turun = penyerapan kerja membaik).",
    },
    {
        "series_id": "JTSJOL",
        "name": "JOLTS Job Openings",
        "short_name": "JOLTS Openings",
        "cluster": "labor",
        "cluster_label": "Tenaga Kerja (Prediktor NFP)",
        "units": "lin",
        "direction": 1,
        "weight": 15,
        "scale": 300.0,
        "display_format": "M_div1000",
        "frequency": "Bulanan",
        "description": "Jumlah lowongan kerja terbuka AS (dalam juta).",
    },
    {
        "series_id": "CES0500000003",
        "name": "Average Hourly Earnings (YoY)",
        "short_name": "Wage Growth YoY",
        "cluster": "labor",
        "cluster_label": "Tenaga Kerja (Prediktor NFP)",
        "units": "pc1",
        "direction": 1,
        "weight": 15,
        "scale": 0.25,
        "display_format": "pct",
        "frequency": "Bulanan",
        "description": "Pertumbuhan upah rata-rata per jam tahunan (pendorong inflasi jasa).",
    },
    {
        "series_id": "PAYEMS",
        "name": "Non-Farm Payrolls (MoM)",
        "short_name": "NFP MoM",
        "cluster": "labor",
        "cluster_label": "Tenaga Kerja (Prediktor NFP)",
        "units": "chg",
        "direction": 1,
        "weight": 20,
        "scale": 60.0,
        "display_format": "K_raw",
        "frequency": "Bulanan",
        "description": "Perubahan bulanan lapangan kerja non-pertanian (dalam ribuan).",
    },
    {
        "series_id": "UNRATE",
        "name": "Unemployment Rate",
        "short_name": "Unemployment",
        "cluster": "labor",
        "cluster_label": "Tenaga Kerja (Prediktor NFP)",
        "units": "lin",
        "direction": -1,  # Inversi
        "weight": 15,
        "scale": 0.20,
        "display_format": "pct",
        "frequency": "Bulanan",
        "description": "Tingkat pengangguran AS (Inversi: turun = Fed cenderung Hawkish).",
    },
    # 2. Klaster Inflasi (Prediktor CPI/PCE)
    {
        "series_id": "WPSFD49207",
        "name": "PPI Final Demand (YoY)",
        "short_name": "PPI Final YoY",
        "cluster": "inflation",
        "cluster_label": "Inflasi (Prediktor CPI/PCE)",
        "units": "pc1",
        "direction": 1,
        "weight": 20,
        "scale": 0.40,
        "display_format": "pct",
        "frequency": "Bulanan",
        "description": "Inflasi tingkat produsen/grosir — indikator awal langsung menuju CPI & PCE.",
    },
    {
        "series_id": "CPIAUCSL",
        "name": "Headline CPI (YoY)",
        "short_name": "Headline CPI",
        "cluster": "inflation",
        "cluster_label": "Inflasi (Prediktor CPI/PCE)",
        "units": "pc1",
        "direction": 1,
        "weight": 20,
        "scale": 0.25,
        "display_format": "pct",
        "frequency": "Bulanan",
        "description": "Indeks harga konsumen keseluruhan tahunan.",
    },
    {
        "series_id": "CPILFESL",
        "name": "Core CPI (YoY)",
        "short_name": "Core CPI",
        "cluster": "inflation",
        "cluster_label": "Inflasi (Prediktor CPI/PCE)",
        "units": "pc1",
        "direction": 1,
        "weight": 25,
        "scale": 0.20,
        "display_format": "pct",
        "frequency": "Bulanan",
        "description": "Inflasi konsumen inti (tanpa pangan & energi) — fokus utama pasar.",
    },
    {
        "series_id": "PCEPILFE",
        "name": "Core PCE Price Index (YoY)",
        "short_name": "Core PCE",
        "cluster": "inflation",
        "cluster_label": "Inflasi (Prediktor CPI/PCE)",
        "units": "pc1",
        "direction": 1,
        "weight": 25,
        "scale": 0.20,
        "display_format": "pct",
        "frequency": "Bulanan",
        "description": "Indikator inflasi resmi acuan FOMC / The Fed (Target 2.0%).",
    },
    {
        "series_id": "T5YIE",
        "name": "5-Year Breakeven Inflation",
        "short_name": "5Y Breakeven",
        "cluster": "inflation",
        "cluster_label": "Inflasi (Prediktor CPI/PCE)",
        "units": "lin",
        "direction": 1,
        "weight": 10,
        "scale": 0.10,
        "display_format": "pct",
        "frequency": "Harian",
        "description": "Ekspektasi inflasi 5 tahun ke depan dari pasar obligasi TIPS (real-time).",
    },
    # 3. Klaster Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)
    {
        "series_id": "RSAFS",
        "name": "Retail Sales (MoM)",
        "short_name": "Retail Sales",
        "cluster": "growth",
        "cluster_label": "Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)",
        "units": "pch",
        "direction": 1,
        "weight": 25,
        "scale": 0.50,
        "display_format": "pct_signed",
        "frequency": "Bulanan",
        "description": "Penjualan ritel AS (~68% komponen GDP berasal dari belanja konsumen).",
    },
    {
        "series_id": "DGORDER",
        "name": "Durable Goods Orders (MoM)",
        "short_name": "Durable Goods",
        "cluster": "growth",
        "cluster_label": "Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)",
        "units": "pch",
        "direction": 1,
        "weight": 15,
        "scale": 1.50,
        "display_format": "pct_signed",
        "frequency": "Bulanan",
        "description": "Pesanan barang tahan lama — indikator belanja modal (Capex) korporasi.",
    },
    {
        "series_id": "INDPRO",
        "name": "Industrial Production (MoM)",
        "short_name": "Industrial Prod",
        "cluster": "growth",
        "cluster_label": "Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)",
        "units": "pch",
        "direction": 1,
        "weight": 15,
        "scale": 0.50,
        "display_format": "pct_signed",
        "frequency": "Bulanan",
        "description": "Output riil sektor manufaktur, pertambangan, dan utilitas AS.",
    },
    {
        "series_id": "UMCSENT",
        "name": "UoM Consumer Sentiment",
        "short_name": "Consumer Sent.",
        "cluster": "growth",
        "cluster_label": "Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)",
        "units": "lin",
        "direction": 1,
        "weight": 15,
        "scale": 3.00,
        "display_format": "pts",
        "frequency": "Bulanan",
        "description": "Indeks sentimen & ekspektasi konsumen University of Michigan.",
    },
    {
        "series_id": "DGS10",
        "name": "US 10-Year Treasury Yield",
        "short_name": "US10Y Yield",
        "cluster": "growth",
        "cluster_label": "Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)",
        "units": "lin",
        "direction": 1,
        "weight": 30,
        "scale": 0.15,
        "display_format": "pct",
        "frequency": "Harian",
        "description": "Imbal hasil obligasi AS 10 tahun — korelasi terbalik terkuat terhadap XAUUSD.",
    },
]

CLUSTER_WEIGHTS = {
    "labor": 0.35,
    "inflation": 0.40,
    "growth": 0.25,
}

app = FastAPI(
    title="MacroPulse API — Full-Spectrum USD & XAUUSD Auto-Analyzer",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)


def clamp(val: float, low: float = -100.0, high: float = 100.0) -> float:
    return max(low, min(high, val))


def format_fred_value(val: Optional[float], fmt: str, signed: bool = False) -> str:
    if val is None:
        return "N/A"
    sign = "+" if signed and val > 0 else ""
    if fmt == "K_div1000":
        return f"{sign}{val / 1000.0:,.1f}K"
    if fmt == "M_div1000":
        return f"{sign}{val / 1000.0:.2f}M"
    if fmt == "K_raw":
        return f"{'+' if val > 0 else ''}{val:,.0f}K"
    if fmt == "pct_signed":
        return f"{'+' if val > 0 else ''}{val:.2f}%"
    if fmt == "pct":
        return f"{sign}{val:.2f}%"
    if fmt == "pts":
        return f"{sign}{val:.1f}"
    return f"{sign}{val:.2f}"


def parse_calendar_number(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s in ("-", "N/A", "n/a", "None"):
        return None
    s = s.replace(",", "").replace("$", "").strip()
    multiplier = 1.0
    if s.endswith("%"):
        s = s[:-1]
    elif s.upper().endswith("K"):
        multiplier = 1e3
        s = s[:-1]
    elif s.upper().endswith("M"):
        multiplier = 1e6
        s = s[:-1]
    elif s.upper().endswith("B"):
        multiplier = 1e9
        s = s[:-1]
    elif s.upper().endswith("T"):
        multiplier = 1e12
        s = s[:-1]
    try:
        return float(s) * multiplier
    except ValueError:
        match = re.search(r"-?\d+(?:\.\d+)?", s)
        return float(match.group(0)) * multiplier if match else None


def classify_usd_event(title: str) -> Tuple[str, str, int]:
    """
    Auto-tag setiap event USD (High, Medium, Low) ke klaster target High-Impact-nya.
    Returns: (cluster_tag, cluster_key, default_direction)
    """
    t = title.lower()

    # Determine inverse direction for indicators where higher number = weaker USD
    inverse_keywords = [
        "unemployment", "jobless", "claims", "challenger job cuts",
        "layoff", "crude oil inventories", "natural gas storage",
    ]
    direction = -1 if any(k in t for k in inverse_keywords) else 1

    # 1. [LABOR -> NFP]
    labor_kw = [
        "non-farm", "nonfarm", "nfp", "adp", "jolts", "unemployment",
        "jobless", "claims", "employment", "payroll", "hourly earnings",
        "labor", "labour", "challenger", "unit labor", "wage",
    ]
    if any(k in t for k in labor_kw):
        return ("[LABOR -> NFP]", "labor", direction)

    # 2. [INFLATION -> CPI/PCE]
    inflation_kw = [
        "cpi", "ppi", "pce", "inflation", "price index", "prices",
        "import price", "export price", "crude oil", "natural gas",
        "api weekly", "energy", "deflator",
    ]
    if any(k in t for k in inflation_kw):
        return ("[INFLATION -> CPI/PCE]", "inflation", direction)

    # 3. [FED/TREASURY -> FOMC]
    fed_kw = [
        "fomc", "fed ", "federal reserve", "powell", "beige book",
        "treasury", "bond auction", "note auction", "bill auction",
        "interest rate", "rate statement", "monetary policy", "minutes",
        "bank holiday", "tic long-term", "budget balance",
    ]
    if any(k in t for k in fed_kw) or t.startswith("fed"):
        return ("[FED/TREASURY -> FOMC]", "fed", direction)

    # 4. [HOUSING/CONSUMER -> FOMC]
    housing_consumer_kw = [
        "home", "housing", "hpi", "building permits", "mortgage",
        "consumer", "sentiment", "confidence", "personal income",
        "personal spending", "retail", "credit", "michigan", "uom",
        "construction", "nahb", "case-shiller", "s&p/cs",
    ]
    if any(k in t for k in housing_consumer_kw):
        return ("[HOUSING/CONSUMER -> FOMC]", "housing_consumer", direction)

    # 5. [GROWTH/PMI -> GDP/FOMC]
    growth_kw = [
        "gdp", "pmi", "ism", "manufacturing", "services", "durable",
        "industrial", "factory", "trade balance", "wholesale",
        "inventories", "empire state", "philly", "richmond", "dallas",
        "kansas", "chicago", "nfib", "capacity utilization", "leading index",
        "business", "productivity", "current account",
    ]
    if any(k in t for k in growth_kw):
        return ("[GROWTH/PMI -> GDP/FOMC]", "growth", direction)

    return ("[GROWTH/PMI -> GDP/FOMC]", "growth", direction)


def format_wib_datetime(iso_str: str) -> Dict[str, Any]:
    try:
        dt = datetime.fromisoformat(iso_str)
        dt_wib = dt.astimezone(WIB_TZ)
        now_wib = datetime.now(WIB_TZ)
        day_name = HARI_ID[dt_wib.weekday()]
        month_name = BULAN_ID[dt_wib.month - 1]
        date_label = f"{day_name}, {dt_wib.day:02d} {month_name}"
        time_label = dt_wib.strftime("%H:%M WIB")
        full_label = f"{date_label} • {time_label}"

        if dt_wib.date() == now_wib.date():
            status = "Hari Ini"
        elif dt_wib < now_wib:
            status = "Sudah Lewat"
        else:
            status = "Akan Datang"

        return {
            "wib_full": full_label,
            "wib_date": date_label,
            "wib_time": time_label,
            "wib_iso": dt_wib.isoformat(),
            "timestamp": dt_wib.timestamp(),
            "status": status,
        }
    except Exception:
        return {
            "wib_full": iso_str or "-",
            "wib_date": "-",
            "wib_time": "-",
            "wib_iso": iso_str or "",
            "timestamp": 0.0,
            "status": "N/A",
        }


def signal_from_score(score: float) -> Dict[str, str]:
    if score >= 35:
        return {
            "usd_signal": "STRONG BULLISH USD",
            "gold_signal": "STRONG BEARISH XAUUSD",
            "tone": "hawkish_strong",
        }
    if score >= 12:
        return {
            "usd_signal": "BULLISH USD (Hawkish)",
            "gold_signal": "BEARISH XAUUSD",
            "tone": "hawkish",
        }
    if score <= -35:
        return {
            "usd_signal": "STRONG BEARISH USD",
            "gold_signal": "STRONG BULLISH XAUUSD",
            "tone": "dovish_strong",
        }
    if score <= -12:
        return {
            "usd_signal": "BEARISH USD (Dovish)",
            "gold_signal": "BULLISH XAUUSD",
            "tone": "dovish",
        }
    return {
        "usd_signal": "NETRAL / MIXED",
        "gold_signal": "NETRAL / TWO-WAY",
        "tone": "neutral",
    }


_FRED_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_CALENDAR_CACHE: Optional[Tuple[float, Dict[str, Any]]] = None
CACHE_TTL_SECONDS = 300.0
FAIRECONOMY_XML_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.xml"


async def fetch_fred_series(
    client: httpx.AsyncClient,
    cfg: Dict[str, Any],
    api_key: str,
    semaphore: asyncio.Semaphore,
    refresh: bool = False,
) -> Dict[str, Any]:
    series_id = cfg["series_id"]
    now_ts = time.time()
    cached = _FRED_CACHE.get(series_id)
    if not refresh and cached and (now_ts - cached[0]) < CACHE_TTL_SECONDS:
        return cached[1]

    params = {
        "series_id": series_id,
        "api_key": api_key,
        "file_type": "json",
        "sort_order": "desc",
        "limit": 12,
        "units": cfg["units"],
    }
    last_exc: Optional[Exception] = None
    for attempt in range(2):
        try:
            async with semaphore:
                resp = await client.get(FRED_BASE_URL, params=params)
                resp.raise_for_status()
                payload = resp.json()

            observations = [
                obs for obs in payload.get("observations", [])
                if obs.get("value") not in (None, "", ".")
            ]
            if len(observations) < 2:
                raise ValueError(f"Insufficient valid observations for {series_id}")

            latest = observations[0]
            prev = observations[1]

            actual_val = float(latest["value"])
            prev_val = float(prev["value"])
            delta_val = actual_val - prev_val

            raw_score = (delta_val / cfg["scale"]) * cfg["direction"] * 100.0
            score = round(clamp(raw_score, -100.0, 100.0), 1)
            sig = signal_from_score(score)

            result = {
                "series_id": series_id,
                "name": cfg["name"],
                "short_name": cfg["short_name"],
                "cluster": cfg["cluster"],
                "cluster_label": cfg["cluster_label"],
                "frequency": cfg["frequency"],
                "direction": cfg["direction"],
                "is_inverse": cfg["direction"] == -1,
                "weight": cfg["weight"],
                "description": cfg["description"],
                "date": latest["date"],
                "previous_date": prev["date"],
                "actual": round(actual_val, 4),
                "previous": round(prev_val, 4),
                "delta": round(delta_val, 4),
                "actual_fmt": format_fred_value(actual_val, cfg["display_format"]),
                "previous_fmt": format_fred_value(prev_val, cfg["display_format"]),
                "delta_fmt": format_fred_value(delta_val, cfg["display_format"], signed=True),
                "score": score,
                "usd_signal": sig["usd_signal"],
                "gold_signal": sig["gold_signal"],
                "tone": sig["tone"],
                "status": "ok",
                "error": None,
            }
            _FRED_CACHE[series_id] = (time.time(), result)
            return result
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                await asyncio.sleep(0.35)

    # Fallback to stale cache if available
    if cached:
        return cached[1]

    return {
        "series_id": series_id,
        "name": cfg["name"],
        "short_name": cfg["short_name"],
        "cluster": cfg["cluster"],
        "cluster_label": cfg["cluster_label"],
        "frequency": cfg["frequency"],
        "direction": cfg["direction"],
        "is_inverse": cfg["direction"] == -1,
        "weight": cfg["weight"],
        "description": cfg["description"],
        "date": "-",
        "previous_date": "-",
        "actual": None,
        "previous": None,
        "delta": None,
        "actual_fmt": "ERR",
        "previous_fmt": "-",
        "delta_fmt": "-",
        "score": 0.0,
        "usd_signal": "NO DATA",
        "gold_signal": "NO DATA",
        "tone": "neutral",
        "status": "error",
        "error": str(last_exc) if last_exc else "Unknown error",
    }


def _parse_xml_calendar(xml_text: str) -> List[Dict[str, Any]]:
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_text)
    events: List[Dict[str, Any]] = []
    for item in root.findall(".//event"):
        date_str = (item.findtext("date") or "").strip()
        time_str = (item.findtext("time") or "").strip()
        iso_date = ""
        if date_str:
            try:
                # FairEconomy XML uses MM-DD-YYYY and 12h time in GMT/UTC (e.g. 1:30pm)
                t_clean = time_str.lower() if time_str else "12:00am"
                dt_naive = datetime.strptime(f"{date_str} {t_clean}", "%m-%d-%Y %I:%M%p")
                iso_date = dt_naive.replace(tzinfo=timezone.utc).isoformat()
            except Exception:
                try:
                    dt_naive = datetime.strptime(date_str, "%m-%d-%Y")
                    iso_date = dt_naive.replace(tzinfo=timezone.utc).isoformat()
                except Exception:
                    iso_date = date_str
        events.append({
            "title": (item.findtext("title") or "").strip(),
            "country": (item.findtext("country") or "").strip(),
            "date": iso_date,
            "impact": (item.findtext("impact") or "").strip(),
            "forecast": (item.findtext("forecast") or "").strip(),
            "previous": (item.findtext("previous") or "").strip(),
            "actual": (item.findtext("actual") or "").strip(),
        })
    return events


async def fetch_faireconomy_usd(
    client: httpx.AsyncClient,
    refresh: bool = False,
) -> Dict[str, Any]:
    global _CALENDAR_CACHE
    now_ts = time.time()
    if not refresh and _CALENDAR_CACHE and (now_ts - _CALENDAR_CACHE[0]) < CACHE_TTL_SECONDS:
        return _CALENDAR_CACHE[1]

    try:
        headers = {"User-Agent": "MacroPulse/2.0 (FastAPI Serverless)"}
        raw_events: Optional[List[Dict[str, Any]]] = None
        last_err: Optional[Exception] = None

        try:
            resp = await client.get(FAIRECONOMY_URL, headers=headers)
            resp.raise_for_status()
            raw_events = resp.json()
        except Exception as json_exc:
            last_err = json_exc
            # Fallback to FairEconomy XML feed if JSON hits rate limit (429)
            try:
                resp_xml = await client.get(FAIRECONOMY_XML_URL, headers=headers)
                resp_xml.raise_for_status()
                raw_events = _parse_xml_calendar(resp_xml.text)
            except Exception as xml_exc:
                last_err = xml_exc

        if raw_events is None:
            if _CALENDAR_CACHE:
                return _CALENDAR_CACHE[1]
            raise last_err or RuntimeError("FairEconomy unavailable")

        usd_events: List[Dict[str, Any]] = []
        impact_counts = {"High": 0, "Medium": 0, "Low": 0, "Holiday": 0}
        cluster_counts = {
            "[LABOR -> NFP]": 0,
            "[INFLATION -> CPI/PCE]": 0,
            "[GROWTH/PMI -> GDP/FOMC]": 0,
            "[HOUSING/CONSUMER -> FOMC]": 0,
            "[FED/TREASURY -> FOMC]": 0,
        }

        actual_surprises: List[float] = []

        for ev in raw_events:
            if str(ev.get("country", "")).upper() != "USD":
                continue

            title = str(ev.get("title", "")).strip()
            impact = str(ev.get("impact", "Low")).strip() or "Low"
            if impact in impact_counts:
                impact_counts[impact] += 1
            else:
                impact_counts[impact] = 1

            cluster_tag, cluster_key, direction = classify_usd_event(title)
            cluster_counts[cluster_tag] = cluster_counts.get(cluster_tag, 0) + 1

            actual_str = str(ev.get("actual", "") or "").strip()
            forecast_str = str(ev.get("forecast", "") or "").strip()
            previous_str = str(ev.get("previous", "") or "").strip()

            actual_num = parse_calendar_number(actual_str)
            forecast_num = parse_calendar_number(forecast_str)
            previous_num = parse_calendar_number(previous_str)

            # Calculate delta & directional USD / XAUUSD impact
            delta_str = "-"
            usd_effect = "Menunggu Data / Pidato"
            gold_effect = "Netral"
            effect_tone = "neutral"
            comparison_basis = "Jadwal / Pidato"

            def _fmt_delta(d: float, sample: str) -> str:
                suffix = "%" if "%" in sample else ""
                if abs(d) >= 1e9:
                    return f"{'+' if d > 0 else ''}{d / 1e9:.1f}B"
                if abs(d) >= 1e6:
                    return f"{'+' if d > 0 else ''}{d / 1e6:.1f}M"
                if abs(d) >= 1e3:
                    return f"{'+' if d > 0 else ''}{d / 1e3:.1f}K"
                return f"{'+' if d > 0 else ''}{round(d, 2)}{suffix}"

            if actual_num is not None and (forecast_num is not None or previous_num is not None):
                ref_num = forecast_num if forecast_num is not None else previous_num
                comparison_basis = "Actual vs Forecast" if forecast_num is not None else "Actual vs Previous"
                diff = actual_num - ref_num
                effective_diff = diff * direction
                if abs(diff) > 1e-9:
                    delta_str = _fmt_delta(diff, actual_str or forecast_str)
                    if effective_diff > 0:
                        usd_effect = "Bullish USD (Aktual > Target)" if direction == 1 else "Bullish USD (Inversi Kuat)"
                        gold_effect = "Bearish XAUUSD"
                        effect_tone = "hawkish"
                        actual_surprises.append(1.0 if impact == "High" else 0.5)
                    else:
                        usd_effect = "Bearish USD (Aktual < Target)" if direction == 1 else "Bearish USD (Inversi Lemah)"
                        gold_effect = "Bullish XAUUSD"
                        effect_tone = "dovish"
                        actual_surprises.append(-1.0 if impact == "High" else -0.5)
                else:
                    delta_str = "0 (In-Line)"
                    usd_effect = "In-Line (Sesuai Konsensus)"
                    gold_effect = "Netral / Two-Way"
            elif forecast_num is not None and previous_num is not None:
                comparison_basis = "Ekspektasi (Forecast vs Prev)"
                diff = forecast_num - previous_num
                effective_diff = diff * direction
                if abs(diff) > 1e-9:
                    delta_str = _fmt_delta(diff, forecast_str or previous_str)

                    if effective_diff > 0:
                        usd_effect = "Konsensus Pro-USD"
                        gold_effect = "Bias Tekan XAUUSD"
                        effect_tone = "hawkish_mild"
                    else:
                        usd_effect = "Konsensus Lemahkan USD"
                        gold_effect = "Bias Dukung XAUUSD"
                        effect_tone = "dovish_mild"
                else:
                    delta_str = "0 (Stabil)"
                    usd_effect = "Konsensus Stabil"
                    gold_effect = "Netral"

            dt_info = format_wib_datetime(str(ev.get("date", "")))

            usd_events.append({
                "title": title,
                "country": "USD",
                "impact": impact,
                "cluster_tag": cluster_tag,
                "cluster_key": cluster_key,
                "is_inverse": direction == -1,
                "date_raw": ev.get("date", ""),
                "wib_full": dt_info["wib_full"],
                "wib_date": dt_info["wib_date"],
                "wib_time": dt_info["wib_time"],
                "timestamp": dt_info["timestamp"],
                "status": dt_info["status"],
                "actual": actual_str if actual_str else "-",
                "forecast": forecast_str if forecast_str else "-",
                "previous": previous_str if previous_str else "-",
                "delta": delta_str,
                "comparison_basis": comparison_basis,
                "usd_effect": usd_effect,
                "gold_effect": gold_effect,
                "effect_tone": effect_tone,
            })

        usd_events.sort(key=lambda x: x["timestamp"])

        # Live calendar surprise adjustment (capped at +-10 pts)
        calendar_adjustment = 0.0
        if actual_surprises:
            avg_surp = sum(actual_surprises) / len(actual_surprises)
            calendar_adjustment = round(clamp(avg_surp * 10.0, -10.0, 10.0), 1)

        cal_payload = {
            "status": "ok",
            "error": None,
            "total_usd_events": len(usd_events),
            "impact_counts": impact_counts,
            "cluster_counts": cluster_counts,
            "calendar_adjustment": calendar_adjustment,
            "events": usd_events,
        }
        _CALENDAR_CACHE = (time.time(), cal_payload)
        return cal_payload
    except Exception as exc:
        return {
            "status": "error",
            "error": str(exc),
            "total_usd_events": 0,
            "impact_counts": {"High": 0, "Medium": 0, "Low": 0, "Holiday": 0},
            "cluster_counts": {},
            "calendar_adjustment": 0.0,
            "events": [],
        }


def compute_cluster_summary(
    cluster_key: str,
    title: str,
    target_news: str,
    indicators: List[Dict[str, Any]],
) -> Dict[str, Any]:
    valid = [i for i in indicators if i["status"] == "ok"]
    if not valid:
        score = 0.0
    else:
        total_w = sum(i["weight"] for i in valid)
        weighted_sum = sum(i["score"] * i["weight"] for i in valid)
        score = round(clamp(weighted_sum / total_w, -100.0, 100.0), 1)

    hawkish_count = sum(1 for i in valid if i["score"] >= 12)
    dovish_count = sum(1 for i in valid if i["score"] <= -12)
    neutral_count = len(valid) - hawkish_count - dovish_count
    sig = signal_from_score(score)

    return {
        "key": cluster_key,
        "title": title,
        "target_news": target_news,
        "weight_pct": int(CLUSTER_WEIGHTS[cluster_key] * 100),
        "score": score,
        "usd_signal": sig["usd_signal"],
        "gold_signal": sig["gold_signal"],
        "tone": sig["tone"],
        "hawkish_count": hawkish_count,
        "dovish_count": dovish_count,
        "neutral_count": neutral_count,
        "total_series": len(indicators),
        "ok_series": len(valid),
        "indicators": indicators,
    }


def build_high_impact_predictions(
    labor: Dict[str, Any],
    inflation: Dict[str, Any],
    growth: Dict[str, Any],
    composite_score: float,
    calendar_events: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    # Map upcoming / weekly calendar events per high-impact focus
    labor_events = [e["title"] for e in calendar_events if e["cluster_key"] == "labor"]
    infl_events = [e["title"] for e in calendar_events if e["cluster_key"] == "inflation"]
    fomc_events = [
        e["title"] for e in calendar_events
        if e["cluster_key"] in ("growth", "housing_consumer", "fed")
    ]

    # 1. NFP Prediction
    l_score = labor["score"]
    if l_score >= 15:
        nfp_dir = "Cenderung KUAT (Beat / Di Atas Forecast)"
        nfp_gold = "Tekanan Bearish pada XAUUSD"
        nfp_tone = "hawkish"
        nfp_reason = (
            f"Klaster Tenaga Kerja mencetak skor +{l_score} ({labor['hawkish_count']} sinyal kuat vs "
            f"{labor['dovish_count']} lemah). Penurunan klaim pengangguran / ketahanan payroll menjaga momentum NFP."
        )
    elif l_score <= -15:
        nfp_dir = "Cenderung LEMAH (Miss / Di Bawah Forecast)"
        nfp_gold = "Katalis Bullish pada XAUUSD"
        nfp_tone = "dovish"
        nfp_reason = (
            f"Klaster Tenaga Kerja melemah di skor {l_score} ({labor['dovish_count']} sinyal lemah). "
            "Pendinginan pasar tenaga kerja meningkatkan risiko NFP di bawah ekspektasi."
        )
    else:
        nfp_dir = "Netral / Dekat Konsensus (Waspada Whipsaw)"
        nfp_gold = "Volatil Dua Arah pada XAUUSD"
        nfp_tone = "neutral"
        nfp_reason = (
            f"Data tenaga kerja berimbang (skor {l_score}). Arah NFP akan sangat ditentukan oleh revisi bulan lalu dan pertumbuhan upah."
        )

    # 2. CPI / PCE Prediction
    i_score = inflation["score"]
    if i_score >= 15:
        cpi_dir = "Tekanan Inflasi PANAS (Sticky / Naik)"
        cpi_gold = "Bearish XAUUSD • Yield US10Y Naik"
        cpi_tone = "hawkish"
        cpi_reason = (
            f"Klaster Inflasi mencatat skor +{i_score} ({inflation['hawkish_count']} indikator naik). "
            "Kenaikan PPI Final Demand, Core CPI/PCE, atau Breakeven mengindikasikan risiko kejutan inflasi ke atas."
        )
    elif i_score <= -15:
        cpi_dir = "Tren Disinflasi / Inflasi MELANDAI"
        cpi_gold = "Bullish XAUUSD • Yield US10Y Turun"
        cpi_tone = "dovish"
        cpi_reason = (
            f"Klaster Inflasi di skor {i_score} menunjukkan pendinginan tekanan harga produsen dan konsumen, membuka ruang pemangkasan suku bunga Fed."
        )
    else:
        cpi_dir = "Inflasi Stabil / Sesuai Ekspektasi"
        cpi_gold = "Netral / Menunggu Rilis Core CPI-PCE"
        cpi_tone = "neutral"
        cpi_reason = (
            f"Tekanan harga produsen & konsumen relatif mendatar (skor {i_score}). Pasar menunggu deviasi Core MoM."
        )

    # 3. FOMC / GDP Prediction
    fomc_score = round((composite_score * 0.7) + (growth["score"] * 0.3), 1)
    if fomc_score >= 15:
        fomc_dir = "The Fed Cenderung HAWKISH (Higher-for-Longer)"
        fomc_gold = "Headwind / Bearish untuk XAUUSD"
        fomc_tone = "hawkish"
        fomc_reason = (
            f"Kombinasi Inflasi ({i_score:+.1f}), Tenaga Kerja ({l_score:+.1f}), dan Pertumbuhan/Yield ({growth['score']:+.1f}) "
            "memberi alasan bagi FOMC mempertahankan sikap ketat."
        )
    elif fomc_score <= -15:
        fomc_dir = "The Fed Cenderung DOVISH (Peluang Rate Cut)"
        fomc_gold = "Tailwind / Bullish Kuat untuk XAUUSD"
        fomc_tone = "dovish"
        fomc_reason = (
            f"Pelemahan gabungan makro (skor FOMC {fomc_score:+.1f}) meningkatkan ekspektasi pelonggaran kebijakan moneter The Fed."
        )
    else:
        fomc_dir = "The Fed DATA-DEPENDENT (Hold / Netral)"
        fomc_gold = "Konsolidasi / Range pada XAUUSD"
        fomc_tone = "neutral"
        fomc_reason = (
            f"Sinyal antar klaster saling mengimbangi (skor {fomc_score:+.1f}). Arah FOMC sangat bergantung pada rilis inflasi & tenaga kerja terbaru."
        )

    return [
        {
            "target": "NFP (Labor Report)",
            "score": l_score,
            "direction": nfp_dir,
            "gold_impact": nfp_gold,
            "tone": nfp_tone,
            "reason": nfp_reason,
            "weekly_catalysts": labor_events[:4],
        },
        {
            "target": "CPI & Core PCE",
            "score": i_score,
            "direction": cpi_dir,
            "gold_impact": cpi_gold,
            "tone": cpi_tone,
            "reason": cpi_reason,
            "weekly_catalysts": infl_events[:4],
        },
        {
            "target": "FOMC & GDP",
            "score": fomc_score,
            "direction": fomc_dir,
            "gold_impact": fomc_gold,
            "tone": fomc_tone,
            "reason": fomc_reason,
            "weekly_catalysts": fomc_events[:4],
        },
    ]


@app.get("/api/health")
@app.get("/health")
async def health_check() -> Dict[str, Any]:
    return {
        "status": "ok",
        "service": "MacroPulse FastAPI Serverless",
        "fred_api_configured": bool(os.getenv("FRED_API_KEY")),
        "timestamp_wib": datetime.now(WIB_TZ).strftime("%d %b %Y • %H:%M:%S WIB"),
    }


@app.get("/api/macro-data")
@app.get("/macro-data")
async def get_macro_data(
    response: Response,
    refresh: bool = Query(default=False, description="Set true untuk bypass CDN cache"),
) -> JSONResponse:
    started = time.perf_counter()
    fred_api_key = os.getenv("FRED_API_KEY", "").strip()

    timeout = httpx.Timeout(8.0, connect=4.0)
    limits = httpx.Limits(max_connections=25, max_keepalive_connections=20)
    semaphore = asyncio.Semaphore(8)

    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
        fred_tasks = [
            fetch_fred_series(client, cfg, fred_api_key, semaphore, refresh=refresh)
            for cfg in FRED_SERIES_CONFIG
        ]
        calendar_task = fetch_faireconomy_usd(client, refresh=refresh)
        results = await asyncio.gather(calendar_task, *fred_tasks)

    calendar_data: Dict[str, Any] = results[0]
    fred_results: List[Dict[str, Any]] = list(results[1:])

    labor_list = [r for r in fred_results if r["cluster"] == "labor"]
    inflation_list = [r for r in fred_results if r["cluster"] == "inflation"]
    growth_list = [r for r in fred_results if r["cluster"] == "growth"]

    labor_cluster = compute_cluster_summary(
        "labor", "Klaster Tenaga Kerja", "Prediktor NFP", labor_list
    )
    inflation_cluster = compute_cluster_summary(
        "inflation", "Klaster Inflasi", "Prediktor CPI / PCE", inflation_list
    )
    growth_cluster = compute_cluster_summary(
        "growth", "Klaster Pertumbuhan, Konsumsi & Yield", "Prediktor GDP / FOMC", growth_list
    )

    fred_composite = (
        labor_cluster["score"] * CLUSTER_WEIGHTS["labor"]
        + inflation_cluster["score"] * CLUSTER_WEIGHTS["inflation"]
        + growth_cluster["score"] * CLUSTER_WEIGHTS["growth"]
    )
    composite_score = round(
        clamp(fred_composite + calendar_data.get("calendar_adjustment", 0.0), -100.0, 100.0),
        1,
    )

    overall_sig = signal_from_score(composite_score)

    # Conviction / alignment across 16 FRED indicators
    ok_fred = [r for r in fred_results if r["status"] == "ok"]
    total_hawkish = sum(1 for r in ok_fred if r["score"] >= 12)
    total_dovish = sum(1 for r in ok_fred if r["score"] <= -12)
    total_neutral = len(ok_fred) - total_hawkish - total_dovish

    dominant = max(total_hawkish, total_dovish)
    alignment_pct = round((dominant / len(ok_fred) * 100.0), 0) if ok_fred else 0
    if alignment_pct >= 65 and abs(composite_score) >= 30:
        conviction = "TINGGI (High Conviction)"
    elif alignment_pct >= 45 and abs(composite_score) >= 12:
        conviction = "MODERAT (Medium Conviction)"
    else:
        conviction = "RENDAH / MIXED (Konfluensi Terbelah)"

    # Narratives for XAUUSD & DXY
    if composite_score >= 35:
        gold_bias = "STRONG BEARISH"
        dxy_bias = "STRONG BULLISH"
        gold_narrative = (
            "Tekanan makro AS kuat di seluruh klaster (tenaga kerja ketat & inflasi panas). "
            "Ekspektasi suku bunga tinggi The Fed dan dorongan yield obligasi menjadi hambatan utama bagi XAUUSD."
        )
        dxy_narrative = (
            "Fundamental makro AS mendukung penguatan US Dollar secara luas. "
            "Probabilitas The Fed mempertahankan sikap Hawkish mendominasi sentimen pasar."
        )
    elif composite_score >= 12:
        gold_bias = "BEARISH (Cenderung Tertekan)"
        dxy_bias = "BULLISH (Cenderung Menguat)"
        gold_narrative = (
            "Mayoritas indikator pendahulu FRED mengarah pro-USD. Kenaikan pada XAUUSD rawan tertahan di area resistensi "
            "selama data inflasi dan tenaga kerja belum menunjukkan pendinginan signifikan."
        )
        dxy_narrative = (
            "Bias fundamental mendukung DXY menguat secara bertahap menjelang rilis High-Impact News terdekat."
        )
    elif composite_score <= -35:
        gold_bias = "STRONG BULLISH"
        dxy_bias = "STRONG BEARISH"
        gold_narrative = (
            "Pelemahan luas pada indikator pendahulu AS (pendinginan inflasi, klaim naik, atau konsumsi melambat) "
            "memicu ekspektasi Fed Dovish/Rate Cut — katalis Bullish kuat bagi XAUUSD."
        )
        dxy_narrative = (
            "Fundamental AS melemah di mayoritas klaster. US Dollar dan imbal hasil obligasi AS menghadapi tekanan turun."
        )
    elif composite_score <= -12:
        gold_bias = "BULLISH (Cenderung Naik)"
        dxy_bias = "BEARISH (Cenderung Melemah)"
        gold_narrative = (
            "Indikator awal menunjukkan tanda pendinginan ekonomi/inflasi AS. "
            "Penurunan XAUUSD berpeluang menarik minat beli selama bias Dovish terjaga."
        )
        dxy_narrative = (
            "DXY cenderung tertekan moderat oleh ekspektasi pelonggaran kebijakan moneter The Fed."
        )
    else:
        gold_bias = "NETRAL / TWO-WAY"
        dxy_bias = "NETRAL / KONSOLIDASI"
        gold_narrative = (
            "Indikator makro saling tarik-menarik antar klaster. XAUUSD berpotensi bergerak dua arah (whipsaw) "
            "menunggu katalis High-Impact berikutnya."
        )
        dxy_narrative = (
            "Sinyal fundamental DXY masih berimbang. Tunggu deviasi aktual pada rilis High-Impact minggu ini untuk konfirmasi arah."
        )

    predictions = build_high_impact_predictions(
        labor_cluster,
        inflation_cluster,
        growth_cluster,
        composite_score,
        calendar_data["events"],
    )

    now_wib = datetime.now(WIB_TZ)
    day_name = HARI_ID[now_wib.weekday()]
    month_name = BULAN_ID[now_wib.month - 1]
    synced_wib = f"{day_name}, {now_wib.day:02d} {month_name} {now_wib.year} • {now_wib.strftime('%H:%M:%S')} WIB"
    elapsed_ms = round((time.perf_counter() - started) * 1000)

    payload = {
        "meta": {
            "app": "MacroPulse",
            "version": "2.0.0",
            "synced_wib": synced_wib,
            "synced_iso": now_wib.isoformat(),
            "elapsed_ms": elapsed_ms,
            "fred_ok_count": len(ok_fred),
            "fred_total_count": len(FRED_SERIES_CONFIG),
            "fred_api_configured": bool(fred_api_key),
            "calendar_status": calendar_data["status"],
            "calendar_total_usd": calendar_data["total_usd_events"],
            "refresh_forced": refresh,
        },
        "summary": {
            "composite_score": composite_score,
            "fred_base_score": round(fred_composite, 1),
            "calendar_adjustment": calendar_data.get("calendar_adjustment", 0.0),
            "tone": overall_sig["tone"],
            "conviction": conviction,
            "alignment_pct": alignment_pct,
            "counts": {
                "hawkish": total_hawkish,
                "dovish": total_dovish,
                "neutral": total_neutral,
            },
            "xauusd": {
                "bias": gold_bias,
                "signal": overall_sig["gold_signal"],
                "narrative": gold_narrative,
            },
            "dxy": {
                "bias": dxy_bias,
                "signal": overall_sig["usd_signal"],
                "narrative": dxy_narrative,
            },
        },
        "high_impact_predictions": predictions,
        "clusters": {
            "labor": labor_cluster,
            "inflation": inflation_cluster,
            "growth": growth_cluster,
        },
        "calendar": calendar_data,
    }

    cache_header = (
        "no-store, no-cache, must-revalidate"
        if refresh
        else "s-maxage=300, stale-while-revalidate=600"
    )
    return JSONResponse(
        content=payload,
        headers={"Cache-Control": cache_header},
    )


@app.get("/api/index.py")
@app.get("/api/index")
@app.get("/api")
async def vercel_rewrite_dispatch(
    response: Response,
    route: str = Query(default="macro-data"),
    refresh: bool = Query(default=False),
) -> Any:
    if route == "health":
        return await health_check()
    return await get_macro_data(response=response, refresh=refresh)


# Local development fallback: serve public/index.html at root when running via uvicorn
@app.get("/")
async def serve_local_frontend() -> Any:
    index_path = BASE_DIR / "public" / "index.html"
    if index_path.exists():
        return FileResponse(index_path)
    return {"message": "MacroPulse API is running. Visit /api/macro-data"}
