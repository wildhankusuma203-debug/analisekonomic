import asyncio
import math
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
FAIRECONOMY_XML_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.xml"
FRED_BASE_URL = "https://api.stlouisfed.org/fred/series/observations"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"

HARI_ID = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]
BULAN_ID = [
    "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
    "Jul", "Agu", "Sep", "Okt", "Nov", "Des",
]

# 20 Official FRED Leading Indicator Series grouped into 4 Macro Clusters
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
        "target_line": None,
        "description": "Klaim tunjangan pengangguran awal (Inversi: turun = NFP cenderung kuat).",
        "education": "Mengukur jumlah warga AS yang baru mengajukan tunjangan pengangguran tiap minggu. Bersifat INVERSI: angka turun berarti PHK rendah & pasar kerja ketat (Hawkish USD / Bearish XAUUSD).",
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
        "target_line": None,
        "description": "Klaim pengangguran lanjutan (Inversi: turun = penyerapan kerja membaik).",
        "education": "Menunjukkan seberapa sulit penganggur mendapatkan pekerjaan baru. Jika terus naik, pasar tenaga kerja mulai mendingin dan mendorong ekspektasi Fed Dovish (Bullish XAUUSD).",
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
        "target_line": None,
        "description": "Jumlah lowongan kerja terbuka AS (dalam juta).",
        "education": "Indikator favorit The Fed untuk melihat permintaan tenaga kerja. Lowongan tinggi memicu persaingan upah dan inflasi jasa (Hawkish USD).",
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
        "target_line": 3.5,
        "description": "Pertumbuhan upah rata-rata per jam tahunan (pendorong inflasi jasa).",
        "education": "Kenaikan upah di atas ~3.5% YoY membuat inflasi sektor jasa sulit turun, memaksa The Fed menahan suku bunga tinggi lebih lama.",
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
        "target_line": 150.0,
        "description": "Perubahan bulanan lapangan kerja non-pertanian (dalam ribuan).",
        "education": "Rilis tenaga kerja paling berdampak bagi USD & XAUUSD. Penambahan kerja kuat mendukung DXY dan menekan harga emas.",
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
        "target_line": 4.2,
        "description": "Tingkat pengangguran AS (Inversi: turun = Fed cenderung Hawkish).",
        "education": "Bersifat INVERSI: lonjakan tingkat pengangguran menjadi sinyal utama perlambatan ekonomi yang memicu spekulasi pemangkasan suku bunga (Bullish XAUUSD).",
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
        "target_line": 2.0,
        "description": "Inflasi tingkat produsen/grosir — indikator awal langsung menuju CPI & PCE.",
        "education": "Kenaikan biaya di tingkat produsen (PPI) biasanya diteruskan ke konsumen dalam 1-2 bulan berikutnya, menjadi prediktor awal CPI & Core PCE.",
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
        "target_line": 2.0,
        "description": "Indeks harga konsumen keseluruhan tahunan (termasuk energi & pangan).",
        "education": "Mengukur biaya hidup total konsumen AS. CPI di atas target 2% menjaga bias Hawkish The Fed dan mendorong yield obligasi naik.",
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
        "target_line": 2.0,
        "description": "Inflasi konsumen inti (tanpa pangan & energi) — fokus utama pasar.",
        "education": "Menghilangkan volatilitas pangan & energi agar tren inflasi struktural terlihat jelas. Kejutan Core CPI adalah salah satu pemicu volatilitas terbesar XAUUSD.",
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
        "target_line": 2.0,
        "description": "Indikator inflasi resmi acuan FOMC / The Fed (Target 2.0%).",
        "education": "Tolok ukur inflasi resmi The Fed dalam menentukan suku bunga FOMC. Penurunan konsisten menuju 2.0% adalah katalis Bullish kuat untuk emas.",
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
        "target_line": 2.0,
        "description": "Ekspektasi inflasi 5 tahun ke depan dari pasar obligasi TIPS (real-time).",
        "education": "Selisih yield US 5Y Nominal dikurangi 5Y TIPS. Mencerminkan ekspektasi inflasi pasar obligasi secara harian sebelum data resmi CPI/PCE dirilis.",
    },
    # 3. Klaster Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)
    {
        "series_id": "DFII10",
        "name": "US 10Y Real Yield (TIPS)",
        "short_name": "US10Y Real Yield",
        "cluster": "growth",
        "cluster_label": "Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)",
        "units": "lin",
        "direction": 1,
        "weight": 25,
        "scale": 0.12,
        "display_format": "pct",
        "frequency": "Harian",
        "target_line": 1.5,
        "description": "Imbal hasil riil obligasi AS 10 tahun (TIPS) — penggerak terkuat XAUUSD.",
        "education": "Karena emas tidak memberikan bunga/kupon, kenaikan Real Yield meningkatkan opportunity cost memegang emas (korelasi negatif sangat kuat dengan XAUUSD).",
    },
    {
        "series_id": "DGS2",
        "name": "US 2-Year Treasury Yield",
        "short_name": "US2Y Yield",
        "cluster": "growth",
        "cluster_label": "Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)",
        "units": "lin",
        "direction": 1,
        "weight": 18,
        "scale": 0.15,
        "display_format": "pct",
        "frequency": "Harian",
        "target_line": None,
        "description": "Imbal hasil obligasi AS 2 tahun — cerminan langsung ekspektasi suku bunga FOMC.",
        "education": "Obligasi 2 tahun paling sensitif terhadap arah suku bunga The Fed dalam 12-24 bulan ke depan. Lonjakan US2Y menandakan pasar mem-price-in sikap Hawkish.",
    },
    {
        "series_id": "DGS10",
        "name": "US 10-Year Treasury Yield",
        "short_name": "US10Y Yield",
        "cluster": "growth",
        "cluster_label": "Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)",
        "units": "lin",
        "direction": 1,
        "weight": 15,
        "scale": 0.15,
        "display_format": "pct",
        "frequency": "Harian",
        "target_line": None,
        "description": "Imbal hasil obligasi AS 10 tahun nominal — acuan suku bunga global.",
        "education": "Benchmark imbal hasil global. Kenaikan US10Y yang didorong pertumbuhan/Fed Hawkish biasanya mengangkat DXY dan menekan XAUUSD.",
    },
    {
        "series_id": "RSAFS",
        "name": "Retail Sales (MoM)",
        "short_name": "Retail Sales",
        "cluster": "growth",
        "cluster_label": "Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)",
        "units": "pch",
        "direction": 1,
        "weight": 15,
        "scale": 0.50,
        "display_format": "pct_signed",
        "frequency": "Bulanan",
        "target_line": 0.0,
        "description": "Penjualan ritel AS (~68% komponen GDP berasal dari belanja konsumen).",
        "education": "Belanja konsumen adalah mesin utama ekonomi AS. Penjualan ritel yang kuat menjaga GDP tetap panas dan menunda pemangkasan suku bunga.",
    },
    {
        "series_id": "DGORDER",
        "name": "Durable Goods Orders (MoM)",
        "short_name": "Durable Goods",
        "cluster": "growth",
        "cluster_label": "Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)",
        "units": "pch",
        "direction": 1,
        "weight": 9,
        "scale": 1.50,
        "display_format": "pct_signed",
        "frequency": "Bulanan",
        "target_line": 0.0,
        "description": "Pesanan barang tahan lama — indikator belanja modal (Capex) korporasi.",
        "education": "Mencerminkan kepercayaan bisnis terhadap prospek ekonomi. Kontraksi berkelanjutan menandakan perlambatan sektor industri AS.",
    },
    {
        "series_id": "INDPRO",
        "name": "Industrial Production (MoM)",
        "short_name": "Industrial Prod",
        "cluster": "growth",
        "cluster_label": "Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)",
        "units": "pch",
        "direction": 1,
        "weight": 9,
        "scale": 0.50,
        "display_format": "pct_signed",
        "frequency": "Bulanan",
        "target_line": 0.0,
        "description": "Output riil sektor manufaktur, pertambangan, dan utilitas AS.",
        "education": "Mengukur kesehatan produksi riil AS. Ekspansi output mendukung ketahanan GDP dan penguatan US Dollar.",
    },
    {
        "series_id": "UMCSENT",
        "name": "UoM Consumer Sentiment",
        "short_name": "Consumer Sent.",
        "cluster": "growth",
        "cluster_label": "Pertumbuhan, Konsumsi & Yield (Prediktor GDP/FOMC)",
        "units": "lin",
        "direction": 1,
        "weight": 9,
        "scale": 3.00,
        "display_format": "pts",
        "frequency": "Bulanan",
        "target_line": None,
        "description": "Indeks sentimen & ekspektasi konsumen University of Michigan.",
        "education": "Survei kepercayaan rumah tangga AS terhadap kondisi keuangan & prospek ekonomi. Penurunan tajam sering mendahului pelemahan belanja ritel.",
    },
    # 4. Klaster Risk Regime & Safe-Haven (Detektor Stres Pasar)
    {
        "series_id": "VIXCLS",
        "name": "CBOE Volatility Index (VIX)",
        "short_name": "VIX Fear Index",
        "cluster": "regime",
        "cluster_label": "Risk Regime & Safe-Haven (Stres Pasar)",
        "units": "lin",
        "direction": -1,  # Inversi: VIX naik = Risk-Off / Safe-Haven Bid (Bullish Gold)
        "weight": 55,
        "scale": 4.0,
        "display_format": "pts",
        "frequency": "Harian",
        "target_line": 20.0,
        "description": "Indeks ketakutan pasar saham AS (Inversi: VIX > 20 memicu arus Safe-Haven ke Emas).",
        "education": "Saat VIX melonjak (>20-25), investor global cenderung keluar dari aset berisiko dan memburu emas sebagai aset lindung nilai (Safe-Haven Bid), bahkan saat USD sedang kuat.",
    },
    {
        "series_id": "BAMLH0A0HYM2",
        "name": "US High-Yield Credit Spread",
        "short_name": "HY Credit Spread",
        "cluster": "regime",
        "cluster_label": "Risk Regime & Safe-Haven (Stres Pasar)",
        "units": "lin",
        "direction": -1,  # Inversi: Spread melebar = stres kredit (Dovish Fed / Bullish Gold)
        "weight": 45,
        "scale": 0.45,
        "display_format": "pct",
        "frequency": "Harian",
        "target_line": 4.0,
        "description": "Selisih yield obligasi korporasi High-Yield vs Treasury (Inversi: melebar = stres pasar).",
        "education": "Melebarnya credit spread menandakan pengetatan likuiditas & risiko kredit meningkat. Kondisi ini menekan The Fed untuk melonggar dan mendukung XAUUSD.",
    },
]

CLUSTER_WEIGHTS = {
    "labor": 0.30,
    "inflation": 0.35,
    "growth": 0.25,
    "regime": 0.10,
}

app = FastAPI(
    title="MacroPulse API v3.0 — Full-Spectrum USD & XAUUSD Auto-Analyzer",
    version="3.0.0",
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

    inverse_keywords = [
        "unemployment", "jobless", "claims", "challenger job cuts",
        "layoff", "crude oil inventories", "natural gas storage",
    ]
    direction = -1 if any(k in t for k in inverse_keywords) else 1

    labor_kw = [
        "non-farm", "nonfarm", "nfp", "adp", "jolts", "unemployment",
        "jobless", "claims", "employment", "payroll", "hourly earnings",
        "labor", "labour", "challenger", "unit labor", "wage",
    ]
    if any(k in t for k in labor_kw):
        return ("[LABOR -> NFP]", "labor", direction)

    inflation_kw = [
        "cpi", "ppi", "pce", "inflation", "price index", "prices",
        "import price", "export price", "crude oil", "natural gas",
        "api weekly", "energy", "deflator",
    ]
    if any(k in t for k in inflation_kw):
        return ("[INFLATION -> CPI/PCE]", "inflation", direction)

    fed_kw = [
        "fomc", "fed ", "federal reserve", "powell", "beige book",
        "treasury", "bond auction", "note auction", "bill auction",
        "interest rate", "rate statement", "monetary policy", "minutes",
        "bank holiday", "tic long-term", "budget balance",
    ]
    if any(k in t for k in fed_kw) or t.startswith("fed"):
        return ("[FED/TREASURY -> FOMC]", "fed", direction)

    housing_consumer_kw = [
        "home", "housing", "hpi", "building permits", "mortgage",
        "consumer", "sentiment", "confidence", "personal income",
        "personal spending", "retail", "credit", "michigan", "uom",
        "construction", "nahb", "case-shiller", "s&p/cs",
    ]
    if any(k in t for k in housing_consumer_kw):
        return ("[HOUSING/CONSUMER -> FOMC]", "housing_consumer", direction)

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
_MARKET_CACHE: Optional[Tuple[float, Dict[str, Any]]] = None
CACHE_TTL_SECONDS = 300.0
MARKET_CACHE_TTL_SECONDS = 60.0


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
        "limit": 18,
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

            # 1-period delta score (70% weight)
            mom_raw = (delta_val / cfg["scale"]) * cfg["direction"] * 100.0
            mom_score = clamp(mom_raw, -100.0, 100.0)

            # 3-period moving average trend score (30% weight, anti-noise)
            vals_desc = [float(o["value"]) for o in observations]
            ma3_slice = vals_desc[1:4] if len(vals_desc) >= 4 else vals_desc[1:]
            ma3_val = sum(ma3_slice) / len(ma3_slice) if ma3_slice else prev_val
            trend_delta = actual_val - ma3_val
            trend_raw = (trend_delta / (cfg["scale"] * 1.25)) * cfg["direction"] * 100.0
            trend_score = clamp(trend_raw, -100.0, 100.0)

            # Hybrid anti-noise score
            score = round(clamp((mom_score * 0.70) + (trend_score * 0.30), -100.0, 100.0), 1)
            sig = signal_from_score(score)

            # 3-period trend direction label
            if abs(trend_delta) <= cfg["scale"] * 0.12:
                trend_3p = "Datar"
            elif trend_delta > 0:
                trend_3p = "Naik 3P"
            else:
                trend_3p = "Turun 3P"

            # Historical Z-score (over available window up to 18 obs)
            z_score: Optional[float] = None
            if len(vals_desc) >= 6:
                mean_v = sum(vals_desc) / len(vals_desc)
                variance = sum((v - mean_v) ** 2 for v in vals_desc) / len(vals_desc)
                std_v = math.sqrt(variance)
                if std_v > 1e-9:
                    z_score = round((actual_val - mean_v) / std_v, 2)

            # Chronological history for sparklines & chart modal
            history = [
                {"date": obs["date"], "value": round(float(obs["value"]), 4)}
                for obs in reversed(observations)
            ]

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
                "display_format": cfg["display_format"],
                "target_line": cfg.get("target_line"),
                "description": cfg["description"],
                "education": cfg.get("education", cfg["description"]),
                "date": latest["date"],
                "previous_date": prev["date"],
                "actual": round(actual_val, 4),
                "previous": round(prev_val, 4),
                "delta": round(delta_val, 4),
                "ma3": round(ma3_val, 4),
                "trend_3p": trend_3p,
                "z_score": z_score,
                "actual_fmt": format_fred_value(actual_val, cfg["display_format"]),
                "previous_fmt": format_fred_value(prev_val, cfg["display_format"]),
                "delta_fmt": format_fred_value(delta_val, cfg["display_format"], signed=True),
                "score": score,
                "usd_signal": sig["usd_signal"],
                "gold_signal": sig["gold_signal"],
                "tone": sig["tone"],
                "history": history,
                "status": "ok",
                "error": None,
            }
            _FRED_CACHE[series_id] = (time.time(), result)
            return result
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                await asyncio.sleep(0.30)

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
        "display_format": cfg["display_format"],
        "target_line": cfg.get("target_line"),
        "description": cfg["description"],
        "education": cfg.get("education", cfg["description"]),
        "date": "-",
        "previous_date": "-",
        "actual": None,
        "previous": None,
        "delta": None,
        "ma3": None,
        "trend_3p": "-",
        "z_score": None,
        "actual_fmt": "ERR",
        "previous_fmt": "-",
        "delta_fmt": "-",
        "score": 0.0,
        "usd_signal": "NO DATA",
        "gold_signal": "NO DATA",
        "tone": "neutral",
        "history": [],
        "status": "error",
        "error": str(last_exc) if last_exc else "Unknown error",
    }


async def _fetch_single_yahoo_quote(
    client: httpx.AsyncClient,
    symbol: str,
    label: str,
    decimals: int = 2,
    suffix: str = "",
) -> Dict[str, Any]:
    try:
        url = YAHOO_CHART_URL.format(symbol=symbol)
        resp = await client.get(
            url,
            params={"interval": "1d", "range": "5d"},
            headers={"User-Agent": "Mozilla/5.0 (compatible; MacroPulse/3.0)"},
            timeout=4.0,
        )
        resp.raise_for_status()
        data = resp.json()
        result = (data.get("chart", {}).get("result") or [None])[0]
        if not result:
            raise ValueError("Empty Yahoo chart response")
        meta = result.get("meta", {})
        price = meta.get("regularMarketPrice")
        prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")

        if price is None:
            closes = [c for c in (result.get("indicators", {}).get("quote", [{}])[0].get("close") or []) if c is not None]
            if not closes:
                raise ValueError("No close prices")
            price = closes[-1]
            prev_close = closes[-2] if len(closes) >= 2 else price

        price = float(price)
        prev_close = float(prev_close) if prev_close else price
        change = price - prev_close
        change_pct = (change / prev_close * 100.0) if prev_close else 0.0

        return {
            "symbol": symbol,
            "label": label,
            "price": round(price, decimals),
            "price_fmt": f"{price:,.{decimals}f}{suffix}",
            "change": round(change, decimals),
            "change_pct": round(change_pct, 2),
            "change_pct_fmt": f"{'+' if change_pct > 0 else ''}{change_pct:.2f}%",
            "status": "ok",
        }
    except Exception as exc:
        return {
            "symbol": symbol,
            "label": label,
            "price": None,
            "price_fmt": "N/A",
            "change": 0.0,
            "change_pct": 0.0,
            "change_pct_fmt": "-",
            "status": "error",
            "error": str(exc),
        }


async def fetch_market_quotes(
    client: httpx.AsyncClient,
    refresh: bool = False,
) -> Dict[str, Any]:
    global _MARKET_CACHE
    now_ts = time.time()
    if not refresh and _MARKET_CACHE and (now_ts - _MARKET_CACHE[0]) < MARKET_CACHE_TTL_SECONDS:
        return _MARKET_CACHE[1]

    xau, dxy, us10y = await asyncio.gather(
        _fetch_single_yahoo_quote(client, "GC=F", "XAUUSD (Gold)", decimals=2),
        _fetch_single_yahoo_quote(client, "DX-Y.NYB", "DXY (US Dollar)", decimals=2),
        _fetch_single_yahoo_quote(client, "^TNX", "US10Y Live", decimals=2, suffix="%"),
    )
    payload = {"xauusd": xau, "dxy": dxy, "us10y": us10y}
    if any(q["status"] == "ok" for q in (xau, dxy, us10y)):
        _MARKET_CACHE = (now_ts, payload)
    elif _MARKET_CACHE:
        return _MARKET_CACHE[1]
    return payload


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
        headers = {"User-Agent": "MacroPulse/3.0 (FastAPI Serverless)"}
        raw_events: Optional[List[Dict[str, Any]]] = None
        last_err: Optional[Exception] = None

        try:
            resp = await client.get(FAIRECONOMY_URL, headers=headers)
            resp.raise_for_status()
            raw_events = resp.json()
        except Exception as json_exc:
            last_err = json_exc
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
                "wib_iso": dt_info["wib_iso"],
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

        # Find next upcoming High-Impact USD event for live countdown
        now_epoch = time.time()
        upcoming_high = [
            e for e in usd_events
            if e["impact"] == "High" and e["timestamp"] > now_epoch
        ]
        next_high_impact = upcoming_high[0] if upcoming_high else None
        if next_high_impact is None:
            upcoming_med = [
                e for e in usd_events
                if e["impact"] == "Medium" and e["timestamp"] > now_epoch
            ]
            next_high_impact = upcoming_med[0] if upcoming_med else None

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
            "next_high_impact": next_high_impact,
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
            "next_high_impact": None,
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
        total_w = 1.0
    else:
        total_w = sum(i["weight"] for i in valid)
        weighted_sum = sum(i["score"] * i["weight"] for i in valid)
        score = round(clamp(weighted_sum / total_w, -100.0, 100.0), 1)

    # Annotate each indicator with its exact contribution to the composite score
    cluster_w = CLUSTER_WEIGHTS[cluster_key]
    for ind in indicators:
        if ind["status"] == "ok" and total_w > 0:
            contrib = ind["score"] * (ind["weight"] / total_w) * cluster_w
            ind["contribution_pts"] = round(contrib, 2)
        else:
            ind["contribution_pts"] = 0.0

    hawkish_count = sum(1 for i in valid if i["score"] >= 12)
    dovish_count = sum(1 for i in valid if i["score"] <= -12)
    neutral_count = len(valid) - hawkish_count - dovish_count
    sig = signal_from_score(score)

    return {
        "key": cluster_key,
        "title": title,
        "target_news": target_news,
        "weight_pct": int(cluster_w * 100),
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


def detect_market_regime(regime_indicators: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_id = {i["series_id"]: i for i in regime_indicators if i["status"] == "ok"}
    vix = by_id.get("VIXCLS")
    hy = by_id.get("BAMLH0A0HYM2")

    vix_val = vix["actual"] if vix else None
    hy_val = hy["actual"] if hy else None

    if (vix_val is not None and vix_val >= 22.0) or (hy_val is not None and hy_val >= 4.2):
        return {
            "regime": "RISK-OFF / SAFE-HAVEN BID",
            "tone": "risk_off",
            "vix": vix_val,
            "hy_spread": hy_val,
            "gold_boost": True,
            "summary": (
                f"Volatilitas tinggi (VIX {vix_val:.1f}" if vix_val is not None else "Stres pasar meningkat"
            ) + (f", HY Spread {hy_val:.2f}%" if hy_val is not None else "") +
            "). Arus Safe-Haven berpotensi menopang XAUUSD meskipun USD sedang kuat.",
        }
    if (vix_val is not None and vix_val >= 17.5) or (hy_val is not None and hy_val >= 3.5):
        return {
            "regime": "WASPADA / VOLATILITAS MENINGKAT",
            "tone": "caution",
            "vix": vix_val,
            "hy_spread": hy_val,
            "gold_boost": False,
            "summary": (
                f"Sentimen pasar mulai hati-hati (VIX {vix_val:.1f}" if vix_val is not None else "Volatilitas moderat"
            ) + (f", HY Spread {hy_val:.2f}%" if hy_val is not None else "") +
            "). Korelasi normal Yield/DXY vs XAUUSD masih berlaku, namun waspadai spike tiba-tiba.",
        }
    return {
        "regime": "RISK-ON / KORELASI NORMAL",
        "tone": "risk_on",
        "vix": vix_val,
        "hy_spread": hy_val,
        "gold_boost": False,
        "summary": (
            f"Pasar cenderung tenang (VIX {vix_val:.1f}" if vix_val is not None else "Stres pasar rendah"
        ) + (f", HY Spread {hy_val:.2f}%" if hy_val is not None else "") +
        "). Pergerakan XAUUSD dominan mengikuti arah Real Yield (DFII10) dan US Dollar (DXY).",
    }


def detect_divergence(composite_score: float, market_quotes: Dict[str, Any]) -> Dict[str, Any]:
    xau = market_quotes.get("xauusd", {})
    if xau.get("status") != "ok":
        return {
            "status": "unavailable",
            "label": "Harga Live Tidak Tersedia",
            "tone": "neutral",
            "detail": "Tidak dapat membandingkan divergensi harga karena feed kuotasi live sedang offline.",
        }

    pct = float(xau.get("change_pct", 0.0))
    # Fundamental Bullish Gold (composite <= -12), Price Down (<= -0.35%)
    if composite_score <= -12 and pct <= -0.35:
        return {
            "status": "bullish_divergence",
            "label": "DIVERGENSI BULLISH XAUUSD",
            "tone": "dovish",
            "detail": (
                f"Fundamental mendukung XAUUSD naik (Skor {composite_score:+.1f}), namun harga harian terkoreksi {pct:+.2f}%. "
                "Menarik untuk pantau area support / peluang Buy on Dip."
            ),
        }
    # Fundamental Bearish Gold (composite >= 12), Price Up (>= +0.35%)
    if composite_score >= 12 and pct >= 0.35:
        return {
            "status": "bearish_divergence",
            "label": "DIVERGENSI BEARISH XAUUSD",
            "tone": "hawkish",
            "detail": (
                f"Fundamental menekan XAUUSD (Skor {composite_score:+.1f}), namun harga harian naik {pct:+.2f}%. "
                "Waspadai false breakout atau cek apakah Safe-Haven Bid sedang aktif."
            ),
        }
    if (composite_score <= -12 and pct > 0) or (composite_score >= 12 and pct < 0):
        return {
            "status": "aligned",
            "label": "SELARAS (Konfirmasi Fundamental)",
            "tone": "aligned",
            "detail": (
                f"Arah harga XAUUSD harian ({pct:+.2f}%) bergerak searah dengan bias fundamental Makro ({composite_score:+.1f})."
            ),
        }
    return {
        "status": "neutral",
        "label": "NETRAL / KONSOLIDASI",
        "tone": "neutral",
        "detail": f"Skor fundamental ({composite_score:+.1f}) dan perubahan harga XAUUSD ({pct:+.2f}%) berada dalam fase keseimbangan.",
    }


def build_high_impact_predictions(
    labor: Dict[str, Any],
    inflation: Dict[str, Any],
    growth: Dict[str, Any],
    composite_score: float,
    calendar_events: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    labor_events = [e["title"] for e in calendar_events if e["cluster_key"] == "labor"]
    infl_events = [e["title"] for e in calendar_events if e["cluster_key"] == "inflation"]
    fomc_events = [
        e["title"] for e in calendar_events
        if e["cluster_key"] in ("growth", "housing_consumer", "fed")
    ]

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

    i_score = inflation["score"]
    if i_score >= 15:
        cpi_dir = "Tekanan Inflasi PANAS (Sticky / Naik)"
        cpi_gold = "Bearish XAUUSD • Real Yield Naik"
        cpi_tone = "hawkish"
        cpi_reason = (
            f"Klaster Inflasi mencatat skor +{i_score} ({inflation['hawkish_count']} indikator naik). "
            "Kenaikan PPI Final Demand, Core CPI/PCE, atau Breakeven mengindikasikan risiko kejutan inflasi ke atas."
        )
    elif i_score <= -15:
        cpi_dir = "Tren Disinflasi / Inflasi MELANDAI"
        cpi_gold = "Bullish XAUUSD • Real Yield Turun"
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
            "playbook": {
                "beat": "NFP > Forecast & Unemployment turun → DXY & US2Y melonjak, XAUUSD tertekan cepat.",
                "inline": "Sesuai konsensus → fokus ke revisi bulan lalu & Average Hourly Earnings (waspada whipsaw).",
                "miss": "NFP < Forecast & Unemployment naik → ekspektasi Rate Cut naik, XAUUSD berpotensi rally.",
            },
        },
        {
            "target": "CPI & Core PCE",
            "score": i_score,
            "direction": cpi_dir,
            "gold_impact": cpi_gold,
            "tone": cpi_tone,
            "reason": cpi_reason,
            "weekly_catalysts": infl_events[:4],
            "playbook": {
                "beat": "Core CPI/PCE > Forecast → Real Yield (DFII10) & DXY naik, tekanan jual pada XAUUSD.",
                "inline": "Sesuai ekspektasi → pasar menimbang tren 3 bulan & komponen inflasi jasa/shelter.",
                "miss": "Core CPI/PCE < Forecast → sinyal disinflasi kuat, US10Y turun & katalis Bullish XAUUSD.",
            },
        },
        {
            "target": "FOMC & GDP",
            "score": fomc_score,
            "direction": fomc_dir,
            "gold_impact": fomc_gold,
            "tone": fomc_tone,
            "reason": fomc_reason,
            "weekly_catalysts": fomc_events[:4],
            "playbook": {
                "beat": "Nada Powell Hawkish / GDP kuat → pasar kurangi ekspektasi pemangkasan suku bunga (USD ↑, Gold ↓).",
                "inline": "Nada Data-Dependent → volatilitas tinggi saat konferensi pers, cenderung range-bound.",
                "miss": "Nada Powell Dovish / GDP melambat → US2Y turun tajam, DXY melemah & XAUUSD menguat.",
            },
        },
    ]


@app.get("/api/health")
@app.get("/health")
async def health_check() -> Dict[str, Any]:
    return {
        "status": "ok",
        "service": "MacroPulse v3.0 FastAPI Serverless",
        "fred_api_configured": bool(os.getenv("FRED_API_KEY")),
        "series_count": len(FRED_SERIES_CONFIG),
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
    limits = httpx.Limits(max_connections=30, max_keepalive_connections=25)
    semaphore = asyncio.Semaphore(10)

    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
        fred_tasks = [
            fetch_fred_series(client, cfg, fred_api_key, semaphore, refresh=refresh)
            for cfg in FRED_SERIES_CONFIG
        ]
        calendar_task = fetch_faireconomy_usd(client, refresh=refresh)
        market_task = fetch_market_quotes(client, refresh=refresh)
        results = await asyncio.gather(calendar_task, market_task, *fred_tasks)

    calendar_data: Dict[str, Any] = results[0]
    market_quotes: Dict[str, Any] = results[1]
    fred_results: List[Dict[str, Any]] = list(results[2:])

    labor_list = [r for r in fred_results if r["cluster"] == "labor"]
    inflation_list = [r for r in fred_results if r["cluster"] == "inflation"]
    growth_list = [r for r in fred_results if r["cluster"] == "growth"]
    regime_list = [r for r in fred_results if r["cluster"] == "regime"]

    labor_cluster = compute_cluster_summary(
        "labor", "Klaster Tenaga Kerja", "Prediktor NFP", labor_list
    )
    inflation_cluster = compute_cluster_summary(
        "inflation", "Klaster Inflasi", "Prediktor CPI / PCE", inflation_list
    )
    growth_cluster = compute_cluster_summary(
        "growth", "Klaster Pertumbuhan & Yield (TIPS/2Y/10Y)", "Prediktor GDP / FOMC", growth_list
    )
    regime_cluster = compute_cluster_summary(
        "regime", "Klaster Risk Regime & Safe-Haven", "Detektor Stres Pasar", regime_list
    )

    fred_composite = (
        labor_cluster["score"] * CLUSTER_WEIGHTS["labor"]
        + inflation_cluster["score"] * CLUSTER_WEIGHTS["inflation"]
        + growth_cluster["score"] * CLUSTER_WEIGHTS["growth"]
        + regime_cluster["score"] * CLUSTER_WEIGHTS["regime"]
    )
    composite_score = round(
        clamp(fred_composite + calendar_data.get("calendar_adjustment", 0.0), -100.0, 100.0),
        1,
    )

    overall_sig = signal_from_score(composite_score)
    market_regime = detect_market_regime(regime_list)
    divergence = detect_divergence(composite_score, market_quotes)

    # Top drivers breakdown (exact weighted contributions)
    ok_fred = [r for r in fred_results if r["status"] == "ok"]
    sorted_by_contrib = sorted(ok_fred, key=lambda x: x.get("contribution_pts", 0.0), reverse=True)
    top_hawkish = [
        {
            "series_id": r["series_id"],
            "short_name": r["short_name"],
            "actual_fmt": r["actual_fmt"],
            "delta_fmt": r["delta_fmt"],
            "score": r["score"],
            "contribution_pts": r["contribution_pts"],
            "cluster": r["cluster"],
        }
        for r in sorted_by_contrib if r.get("contribution_pts", 0.0) > 0
    ][:3]
    top_dovish = [
        {
            "series_id": r["series_id"],
            "short_name": r["short_name"],
            "actual_fmt": r["actual_fmt"],
            "delta_fmt": r["delta_fmt"],
            "score": r["score"],
            "contribution_pts": r["contribution_pts"],
            "cluster": r["cluster"],
        }
        for r in reversed(sorted_by_contrib) if r.get("contribution_pts", 0.0) < 0
    ][:3]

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

    if composite_score >= 35:
        gold_bias = "STRONG BEARISH"
        dxy_bias = "STRONG BULLISH"
        gold_narrative = (
            "Tekanan makro AS kuat di seluruh klaster (tenaga kerja ketat, inflasi panas, & Real Yield TIPS naik). "
            "Ekspektasi suku bunga tinggi The Fed menjadi hambatan utama bagi XAUUSD."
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
            "selama Real Yield (DFII10) dan inflasi belum mendingin."
        )
        dxy_narrative = (
            "Bias fundamental mendukung DXY menguat secara bertahap menjelang rilis High-Impact News terdekat."
        )
    elif composite_score <= -35:
        gold_bias = "STRONG BULLISH"
        dxy_bias = "STRONG BEARISH"
        gold_narrative = (
            "Pelemahan luas pada indikator pendahulu AS (pendinginan inflasi, klaim naik, atau penurunan Real Yield) "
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

    if market_regime["gold_boost"] and composite_score > 0:
        gold_narrative += " ⚠️ Catatan: Mode RISK-OFF aktif (VIX/Credit Spread tinggi), arus Safe-Haven dapat menahan penurunan emas."

    predictions = build_high_impact_predictions(
        labor_cluster,
        inflation_cluster,
        growth_cluster,
        composite_score,
        calendar_data["events"],
    )

    # Extract Real Yield value for top ticker strip
    dfii10 = next((r for r in growth_list if r["series_id"] == "DFII10" and r["status"] == "ok"), None)
    market_quotes["real_yield_10y"] = {
        "label": "US10Y Real Yield (TIPS)",
        "price_fmt": dfii10["actual_fmt"] if dfii10 else "N/A",
        "delta_fmt": dfii10["delta_fmt"] if dfii10 else "-",
        "status": "ok" if dfii10 else "error",
    }

    now_wib = datetime.now(WIB_TZ)
    day_name = HARI_ID[now_wib.weekday()]
    month_name = BULAN_ID[now_wib.month - 1]
    synced_wib = f"{day_name}, {now_wib.day:02d} {month_name} {now_wib.year} • {now_wib.strftime('%H:%M:%S')} WIB"
    elapsed_ms = round((time.perf_counter() - started) * 1000)

    payload = {
        "meta": {
            "app": "MacroPulse",
            "version": "3.0.0",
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
        "market_quotes": market_quotes,
        "divergence": divergence,
        "market_regime": market_regime,
        "top_drivers": {
            "hawkish": top_hawkish,
            "dovish": top_dovish,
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
            "regime": regime_cluster,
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


# =====================================================================
# 16-INDICATOR NFP PREDICTOR & NUMERIC RANGE ESTIMATOR (<50K..>150K)
# =====================================================================
NFP_EXTRA_FRED_SERIES: List[Dict[str, Any]] = [
    {
        "series_id": "USPRIV",
        "name": "Total Private Payrolls (MoM — Proxy ADP)",
        "short_name": "Private Payrolls",
        "cluster": "nfp_extra",
        "cluster_label": "NFP Utama",
        "units": "chg",
        "direction": 1,
        "weight": 20,
        "scale": 60.0,
        "display_format": "K_raw",
        "frequency": "Bulanan",
        "target_line": 120.0,
        "description": "Pertumbuhan pekerjaan sektor swasta resmi BLS (padanan/proxy ADP Non-Farm).",
        "education": "Mengukur penambahan tenaga kerja sektor swasta AS. Jika kalender ADP minggu ini sudah rilis, sistem memadukan rilis ADP aktual dengan tren USPRIV.",
    },
    {
        "series_id": "SRVPRD",
        "name": "Service-Providing Employment (MoM — Proxy ISM Services)",
        "short_name": "Services Emp.",
        "cluster": "nfp_extra",
        "cluster_label": "NFP Utama",
        "units": "chg",
        "direction": 1,
        "weight": 18,
        "scale": 55.0,
        "display_format": "K_raw",
        "frequency": "Bulanan",
        "target_line": 100.0,
        "description": "Pertumbuhan tenaga kerja sektor jasa (>80% tenaga kerja AS).",
        "education": "Sektor jasa adalah penyumbang lapangan kerja terbesar di NFP. Dipadukan dengan rilis ISM Services PMI dari kalender USD minggu ini.",
    },
    {
        "series_id": "MANEMP",
        "name": "Manufacturing Employment (MoM — Proxy ISM Mfg)",
        "short_name": "Mfg Employment",
        "cluster": "nfp_extra",
        "cluster_label": "NFP Utama",
        "units": "chg",
        "direction": 1,
        "weight": 12,
        "scale": 15.0,
        "display_format": "K_raw",
        "frequency": "Bulanan",
        "target_line": 0.0,
        "description": "Perubahan lapangan kerja sektor manufaktur AS.",
        "education": "Sektor manufaktur sangat sensitif terhadap siklus suku bunga. Dipadukan dengan rilis ISM Manufacturing PMI dari kalender USD.",
    },
    {
        "series_id": "JTSHIL",
        "name": "JOLTS Hires",
        "short_name": "JOLTS Hires",
        "cluster": "nfp_extra",
        "cluster_label": "NFP Konfirmasi",
        "units": "lin",
        "direction": 1,
        "weight": 18,
        "scale": 200.0,
        "display_format": "M_div1000",
        "frequency": "Bulanan",
        "target_line": None,
        "description": "Jumlah perekrutan aktual oleh perusahaan AS (dalam juta).",
        "education": "Berbeda dari Job Openings (lowongan), JOLTS Hires mengukur perekrutan yang benar-benar terjadi sehingga mengonfirmasi kekuatan NFP.",
    },
    {
        "series_id": "JTSQUL",
        "name": "JOLTS Quits",
        "short_name": "JOLTS Quits",
        "cluster": "nfp_extra",
        "cluster_label": "NFP Konfirmasi",
        "units": "lin",
        "direction": 1,
        "weight": 18,
        "scale": 150.0,
        "display_format": "M_div1000",
        "frequency": "Bulanan",
        "target_line": None,
        "description": "Jumlah pekerja yang mengundurkan diri secara sukarela (dalam juta).",
        "education": "Pekerja hanya berani resign jika yakin mudah mendapat kerja baru dengan gaji lebih tinggi. JOLTS Quits naik = pasar kerja sangat kuat (Hawkish).",
    },
    {
        "series_id": "JTSLDL",
        "name": "JOLTS Layoffs & Discharges (Proxy Challenger)",
        "short_name": "Layoffs / PHK",
        "cluster": "nfp_extra",
        "cluster_label": "NFP Konfirmasi",
        "units": "lin",
        "direction": -1,  # Inversi: PHK naik = NFP lemah
        "weight": 18,
        "scale": 120.0,
        "display_format": "M_div1000",
        "frequency": "Bulanan",
        "target_line": None,
        "description": "Data resmi PHK & pemberhentian kerja AS (Inversi: naik = risiko NFP turun).",
        "education": "Bersifat INVERSI: lonjakan PHK resmi (dan Challenger Job Cuts) merupakan sinyal peringatan dini melemahnya angka NFP.",
    },
    {
        "series_id": "AWHAETP",
        "name": "Avg Weekly Hours Private (Proxy Hiring Plans)",
        "short_name": "Weekly Hours",
        "cluster": "nfp_extra",
        "cluster_label": "NFP Konfirmasi",
        "units": "lin",
        "direction": 1,
        "weight": 14,
        "scale": 0.15,
        "display_format": "pts",
        "frequency": "Bulanan",
        "target_line": 34.3,
        "description": "Rata-rata jam kerja mingguan sektor swasta — leading indicator perekrutan.",
        "education": "Perusahaan selalu menaikkan jam kerja staf yang ada sebelum merekrut karyawan baru (dan memangkas jam kerja sebelum PHK).",
    },
    {
        "series_id": "IHLIDXUS",
        "name": "Indeed Job Postings Index (US)",
        "short_name": "Indeed Postings",
        "cluster": "nfp_extra",
        "cluster_label": "NFP Tambahan",
        "units": "lin",
        "direction": 1,
        "weight": 25,
        "scale": 3.0,
        "display_format": "pts",
        "frequency": "Mingguan",
        "target_line": 100.0,
        "description": "Indeks lowongan kerja real-time Indeed AS (Baseline Feb 2020 = 100).",
        "education": "Data frekuensi tinggi dari platform lowongan kerja terbesar Indeed. Memberikan pembacaan lebih cepat daripada JOLTS bulanan.",
    },
    {
        "series_id": "TEMPHELPS",
        "name": "Temporary Help Services Employment (MoM)",
        "short_name": "Temp Help Emp.",
        "cluster": "nfp_extra",
        "cluster_label": "NFP Tambahan",
        "units": "chg",
        "direction": 1,
        "weight": 30,
        "scale": 15.0,
        "display_format": "K_raw",
        "frequency": "Bulanan",
        "target_line": 0.0,
        "description": "Perubahan tenaga kerja sementara/kontrak — indikator pelopor utama resesi & NFP.",
        "education": "Tenaga kerja sementara adalah yang pertama direkrut saat ekonomi ekspansi dan pertama dipangkas saat melambat.",
    },
    {
        "series_id": "GACDFSA066MSFRBPHI",
        "name": "Philly Fed Business Activity (Proxy Regional Fed)",
        "short_name": "Regional Fed",
        "cluster": "nfp_extra",
        "cluster_label": "NFP Tambahan",
        "units": "lin",
        "direction": 1,
        "weight": 20,
        "scale": 12.0,
        "display_format": "pts",
        "frequency": "Bulanan",
        "target_line": 0.0,
        "description": "Survei aktivitas & ketenagakerjaan manufaktur regional Philadelphia Fed.",
        "education": "Survei Regional Fed (Philly, Empire State, Richmond, Dallas) dirilis lebih awal tiap bulan dan memberi petunjuk arah ISM & NFP.",
    },
]


def _normal_cdf(x: float, mu: float, sigma: float) -> float:
    return 0.5 * (1.0 + math.erf((x - mu) / (sigma * math.sqrt(2.0))))


def _match_calendar_event(events: List[Dict[str, Any]], keywords: List[str]) -> Optional[Dict[str, Any]]:
    for ev in events:
        t = ev.get("title", "").lower()
        if any(k in t for k in keywords):
            return ev
    return None


def _build_nfp_item(
    no: int,
    tier: str,
    name: str,
    function_desc: str,
    fred_item: Optional[Dict[str, Any]],
    cal_event: Optional[Dict[str, Any]],
    source_label: str,
    is_inverse: bool = False,
) -> Dict[str, Any]:
    # Start with FRED data if available
    score = fred_item["score"] if (fred_item and fred_item["status"] == "ok") else 0.0
    actual_fmt = fred_item["actual_fmt"] if (fred_item and fred_item["status"] == "ok") else "-"
    prev_fmt = fred_item["previous_fmt"] if (fred_item and fred_item["status"] == "ok") else "-"
    delta_fmt = fred_item["delta_fmt"] if (fred_item and fred_item["status"] == "ok") else "-"
    date_str = fred_item["date"] if (fred_item and fred_item["status"] == "ok") else "-"
    history = fred_item.get("history", []) if fred_item else []
    series_id = fred_item["series_id"] if fred_item else f"NFP_{no}"
    education = fred_item.get("education", function_desc) if fred_item else function_desc
    trend_3p = fred_item.get("trend_3p", "-") if fred_item else "-"
    z_score = fred_item.get("z_score") if fred_item else None
    target_line = fred_item.get("target_line") if fred_item else None

    cal_note = None
    if cal_event:
        cal_actual = cal_event.get("actual", "-")
        cal_fc = cal_event.get("forecast", "-")
        cal_prev = cal_event.get("previous", "-")
        cal_note = f"Kalender Minggu Ini: {cal_event['title']} ({cal_event['wib_date']} • Act: {cal_actual} / Fc: {cal_fc})"
        # If live calendar event already has an Actual value, blend its surprise into score!
        if cal_actual != "-":
            source_label = "Kalender Live + FRED" if fred_item else "Kalender USD Live"
            if cal_event.get("effect_tone") == "hawkish":
                score = round(clamp(score * 0.4 + 65.0 * 0.6, -100.0, 100.0), 1)
            elif cal_event.get("effect_tone") == "dovish":
                score = round(clamp(score * 0.4 - 65.0 * 0.6, -100.0, 100.0), 1)
            if not fred_item or fred_item["status"] != "ok":
                actual_fmt = cal_actual
                prev_fmt = cal_prev
                delta_fmt = cal_event.get("delta", "-")
                date_str = cal_event.get("wib_date", "-")

    sig = signal_from_score(score)
    return {
        "no": no,
        "tier": tier,
        "series_id": series_id,
        "name": name,
        "function": function_desc,
        "source": source_label,
        "is_inverse": is_inverse,
        "date": date_str,
        "actual_fmt": actual_fmt,
        "previous_fmt": prev_fmt,
        "delta_fmt": delta_fmt,
        "trend_3p": trend_3p,
        "z_score": z_score,
        "target_line": target_line,
        "score": score,
        "nfp_signal": "Pro-NFP Kuat" if score >= 12 else "Pro-NFP Lemah" if score <= -12 else "Netral",
        "gold_signal": sig["gold_signal"],
        "tone": sig["tone"],
        "calendar_note": cal_note,
        "education": education,
        "history": history,
    }


@app.get("/api/nfp-predictor")
@app.get("/nfp-predictor")
async def get_nfp_predictor(
    response: Response,
    refresh: bool = Query(default=False),
) -> JSONResponse:
    started = time.perf_counter()
    fred_api_key = os.getenv("FRED_API_KEY", "").strip()

    # Reuse core FRED configs needed for NFP (ICSA, CCSA, JTSJOL, PAYEMS, UNRATE, UMCSENT, INDPRO)
    core_ids = {"ICSA", "CCSA", "JTSJOL", "PAYEMS", "UNRATE", "UMCSENT", "INDPRO"}
    core_cfgs = [c for c in FRED_SERIES_CONFIG if c["series_id"] in core_ids]
    all_needed = core_cfgs + NFP_EXTRA_FRED_SERIES

    timeout = httpx.Timeout(8.0, connect=4.0)
    limits = httpx.Limits(max_connections=25, max_keepalive_connections=20)
    semaphore = asyncio.Semaphore(10)

    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
        fred_tasks = [
            fetch_fred_series(client, cfg, fred_api_key, semaphore, refresh=refresh)
            for cfg in all_needed
        ]
        cal_task = fetch_faireconomy_usd(client, refresh=refresh)
        results = await asyncio.gather(cal_task, *fred_tasks)

    calendar_data: Dict[str, Any] = results[0]
    cal_events = calendar_data.get("events", [])
    fred_map: Dict[str, Dict[str, Any]] = {r["series_id"]: r for r in results[1:]}

    # Compute synthetic Conference Board ETI proxy from 5 official FRED components
    eti_parts = [fred_map.get(sid) for sid in ("ICSA", "TEMPHELPS", "JTSJOL", "INDPRO", "PAYEMS")]
    eti_ok = [p for p in eti_parts if p and p["status"] == "ok"]
    eti_score = round(sum(p["score"] for p in eti_ok) / len(eti_ok), 1) if eti_ok else 0.0
    eti_synthetic = {
        "series_id": "ETI_COMP",
        "actual_fmt": f"{eti_score:+.1f} pts",
        "previous_fmt": "5 Komponen",
        "delta_fmt": f"{len(eti_ok)}/5 Aktif",
        "date": fred_map.get("PAYEMS", {}).get("date", "-"),
        "trend_3p": "Kuat" if eti_score >= 12 else "Lemah" if eti_score <= -12 else "Netral",
        "z_score": None,
        "target_line": 0.0,
        "score": eti_score,
        "status": "ok" if eti_ok else "error",
        "education": "Indeks gabungan (Conference Board ETI proxy) yang menyatukan 5 komponen inti ketenagakerjaan: Initial Claims, Temp Help, JOLTS Openings, Industrial Production, dan tren Payrolls.",
        "history": fred_map.get("PAYEMS", {}).get("history", []),
    }

    # Build exact 16 indicators grouped into A (Utama), B (Konfirmasi), C (Tambahan)
    tier_a = [
        _build_nfp_item(
            1, "utama", "ADP Non-Farm Employment Change",
            "Mengukur pertumbuhan pekerjaan sektor swasta",
            fred_map.get("USPRIV"),
            _match_calendar_event(cal_events, ["adp non-farm", "adp"]),
            "FRED Proxy (USPRIV)", False,
        ),
        _build_nfp_item(
            2, "utama", "ISM Services Employment Index",
            "Mengukur aktivitas perekrutan sektor jasa",
            fred_map.get("SRVPRD"),
            _match_calendar_event(cal_events, ["ism services", "services pmi"]),
            "FRED Proxy (SRVPRD)", False,
        ),
        _build_nfp_item(
            3, "utama", "ISM Manufacturing Employment Index",
            "Mengukur aktivitas perekrutan sektor manufaktur",
            fred_map.get("MANEMP"),
            _match_calendar_event(cal_events, ["ism manufacturing", "manufacturing pmi"]),
            "FRED Proxy (MANEMP)", False,
        ),
        _build_nfp_item(
            4, "utama", "Initial Jobless Claims",
            "Mengukur jumlah pengajuan tunjangan pengangguran baru",
            fred_map.get("ICSA"),
            _match_calendar_event(cal_events, ["unemployment claims", "jobless claims"]),
            "FRED Resmi (ICSA)", True,
        ),
        _build_nfp_item(
            5, "utama", "Continuing Jobless Claims",
            "Mengukur jumlah orang yang masih menerima tunjangan pengangguran",
            fred_map.get("CCSA"),
            _match_calendar_event(cal_events, ["continuing claims"]),
            "FRED Resmi (CCSA)", True,
        ),
        _build_nfp_item(
            6, "utama", "JOLTS Job Openings",
            "Mengukur jumlah lowongan pekerjaan terbuka AS",
            fred_map.get("JTSJOL"),
            _match_calendar_event(cal_events, ["jolts"]),
            "FRED Resmi (JTSJOL)", False,
        ),
    ]

    tier_b = [
        _build_nfp_item(
            7, "konfirmasi", "JOLTS Hires",
            "Mengukur jumlah perekrutan aktual perusahaan AS",
            fred_map.get("JTSHIL"),
            None,
            "FRED Resmi (JTSHIL)", False,
        ),
        _build_nfp_item(
            8, "konfirmasi", "JOLTS Quits",
            "Mengukur jumlah pekerja yang mengundurkan diri sukarela",
            fred_map.get("JTSQUL"),
            None,
            "FRED Resmi (JTSQUL)", False,
        ),
        _build_nfp_item(
            9, "konfirmasi", "Challenger Job Cuts",
            "Mengukur pengumuman rencana PHK perusahaan",
            fred_map.get("JTSLDL"),
            _match_calendar_event(cal_events, ["challenger job cuts", "challenger"]),
            "FRED Proxy (JTSLDL)", True,
        ),
        _build_nfp_item(
            10, "konfirmasi", "CB Consumer Confidence – Jobs Plentiful vs Hard to Get",
            "Mengukur persepsi masyarakat terhadap ketersediaan pekerjaan",
            fred_map.get("UNRATE"),
            _match_calendar_event(cal_events, ["cb consumer confidence", "consumer confidence"]),
            "Kalender + UNRATE", True,
        ),
        _build_nfp_item(
            11, "konfirmasi", "University of Michigan Employment Expectations",
            "Mengukur ekspektasi masyarakat mengenai pekerjaan",
            fred_map.get("UMCSENT"),
            _match_calendar_event(cal_events, ["uom", "michigan"]),
            "FRED Resmi (UMCSENT)", False,
        ),
        _build_nfp_item(
            12, "konfirmasi", "NFIB Small Business Hiring Plans",
            "Mengukur rencana perekrutan perusahaan kecil",
            fred_map.get("AWHAETP"),
            _match_calendar_event(cal_events, ["nfib"]),
            "FRED Proxy (AWHAETP)", False,
        ),
    ]

    tier_c = [
        _build_nfp_item(
            13, "tambahan", "Indeed Job Postings",
            "Mengukur tren lowongan pekerjaan secara mingguan/real-time",
            fred_map.get("IHLIDXUS"),
            None,
            "FRED Resmi (IHLIDXUS)", False,
        ),
        _build_nfp_item(
            14, "tambahan", "Temporary Help Services Employment",
            "Mengukur perubahan pekerjaan tenaga sementara (indikator pelopor)",
            fred_map.get("TEMPHELPS"),
            None,
            "FRED Resmi (TEMPHELPS)", False,
        ),
        _build_nfp_item(
            15, "tambahan", "Regional Fed Employment Indexes",
            "Mengukur kondisi ketenagakerjaan berdasarkan survei regional",
            fred_map.get("GACDFSA066MSFRBPHI"),
            _match_calendar_event(cal_events, ["empire state", "philly fed", "richmond", "dallas"]),
            "FRED Philly Fed", False,
        ),
        _build_nfp_item(
            16, "tambahan", "Conference Board Employment Trends Index",
            "Menggabungkan sejumlah indikator untuk membaca tren ketenagakerjaan",
            eti_synthetic,
            None,
            "Komposit 5 Seri FRED", False,
        ),
    ]

    def _avg_score(items: List[Dict[str, Any]]) -> float:
        valid = [i["score"] for i in items if i["actual_fmt"] != "-"]
        return round(sum(valid) / len(valid), 1) if valid else 0.0

    score_a = _avg_score(tier_a)
    score_b = _avg_score(tier_b)
    score_c = _avg_score(tier_c)

    # Weighted 16-indicator NFP Composite Score (Utama 55%, Konfirmasi 30%, Tambahan 15%)
    nfp_composite = round(clamp(score_a * 0.55 + score_b * 0.30 + score_c * 0.15, -100.0, 100.0), 1)

    # Baseline 3-month average PAYEMS (official NFP MoM)
    payems = fred_map.get("PAYEMS")
    base_nfp_k = 130.0
    latest_nfp_k: Optional[float] = None
    if payems and payems.get("status") == "ok" and payems.get("history"):
        hist_vals = [h["value"] for h in payems["history"]]
        latest_nfp_k = hist_vals[-1]
        recent3 = hist_vals[-3:] if len(hist_vals) >= 3 else hist_vals
        base_nfp_k = sum(recent3) / len(recent3)

    # Point estimate & Gaussian 4-bucket probability distribution (sigma = 45K)
    est_nfp_k = round(base_nfp_k + (nfp_composite * 0.90), 0)
    est_low_k = round(est_nfp_k - 30.0, 0)
    est_high_k = round(est_nfp_k + 30.0, 0)
    sigma = 45.0

    p_under_50 = _normal_cdf(50.0, est_nfp_k, sigma)
    p_50_100 = _normal_cdf(100.0, est_nfp_k, sigma) - p_under_50
    p_100_150 = _normal_cdf(150.0, est_nfp_k, sigma) - _normal_cdf(100.0, est_nfp_k, sigma)
    p_over_150 = 1.0 - _normal_cdf(150.0, est_nfp_k, sigma)

    buckets = [
        {
            "key": "under_50k",
            "label": "Di bawah 50K",
            "range": "< 50K",
            "probability_pct": round(p_under_50 * 100.0, 1),
            "regime": "Sangat Lemah / Resesi Ringan",
            "xauusd_impact": "STRONG BULLISH XAUUSD",
            "dxy_impact": "STRONG BEARISH DXY",
            "tone": "dovish_strong",
        },
        {
            "key": "50k_100k",
            "label": "50K – 100K",
            "range": "50K – 100K",
            "probability_pct": round(p_50_100 * 100.0, 1),
            "regime": "Melambat / Pendinginan Kerja",
            "xauusd_impact": "BULLISH XAUUSD",
            "dxy_impact": "BEARISH DXY",
            "tone": "dovish",
        },
        {
            "key": "100k_150k",
            "label": "100K – 150K",
            "range": "100K – 150K",
            "probability_pct": round(p_100_150 * 100.0, 1),
            "regime": "Moderat / Dekat Konsensus",
            "xauusd_impact": "NETRAL / TWO-WAY",
            "dxy_impact": "NETRAL / KONSOLIDASI",
            "tone": "neutral",
        },
        {
            "key": "over_150k",
            "label": "Di atas 150K",
            "range": "> 150K",
            "probability_pct": round(p_over_150 * 100.0, 1),
            "regime": "Kuat / Pasar Kerja Ketat",
            "xauusd_impact": "BEARISH XAUUSD",
            "dxy_impact": "BULLISH DXY",
            "tone": "hawkish",
        },
    ]

    most_likely = max(buckets, key=lambda b: b["probability_pct"])
    all_16 = tier_a + tier_b + tier_c
    bullish_nfp_cnt = sum(1 for i in all_16 if i["score"] >= 12)
    bearish_nfp_cnt = sum(1 for i in all_16 if i["score"] <= -12)
    neutral_nfp_cnt = len(all_16) - bullish_nfp_cnt - bearish_nfp_cnt

    elapsed_ms = round((time.perf_counter() - started) * 1000)
    payload = {
        "meta": {
            "total_indicators": 16,
            "elapsed_ms": elapsed_ms,
            "latest_official_nfp_k": round(latest_nfp_k, 0) if latest_nfp_k is not None else None,
            "baseline_3m_avg_k": round(base_nfp_k, 1),
        },
        "estimate": {
            "nfp_composite_score": nfp_composite,
            "point_estimate_k": int(est_nfp_k),
            "confidence_band": f"{int(est_low_k)}K – {int(est_high_k)}K",
            "most_likely_bucket": most_likely,
            "buckets": buckets,
            "counts": {
                "strong": bullish_nfp_cnt,
                "neutral": neutral_nfp_cnt,
                "weak": bearish_nfp_cnt,
            },
            "summary": (
                f"Berdasarkan 16 indikator pendahulu NFP (Skor {nfp_composite:+.1f}) dan rata-rata 3 bulan NFP resmi ({base_nfp_k:.0f}K), "
                f"estimasi NFP berada di kisaran {int(est_low_k)}K – {int(est_high_k)}K (titik tengah ~{int(est_nfp_k)}K). "
                f"Rentang paling mungkin: {most_likely['label']} ({most_likely['probability_pct']}%) → {most_likely['xauusd_impact']}."
            ),
        },
        "tiers": {
            "utama": {
                "title": "A. Indikator Utama (Wajib Dipantau)",
                "weight_pct": 55,
                "score": score_a,
                "items": tier_a,
            },
            "konfirmasi": {
                "title": "B. Indikator Konfirmasi (Pendukung)",
                "weight_pct": 30,
                "score": score_b,
                "items": tier_b,
            },
            "tambahan": {
                "title": "C. Indikator Tambahan (Pelopor & Tren)",
                "weight_pct": 15,
                "score": score_c,
                "items": tier_c,
            },
        },
    }

    cache_header = (
        "no-store, no-cache, must-revalidate"
        if refresh
        else "s-maxage=300, stale-while-revalidate=600"
    )
    return JSONResponse(content=payload, headers={"Cache-Control": cache_header})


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
    if route == "nfp-predictor":
        return await get_nfp_predictor(response=response, refresh=refresh)
    return await get_macro_data(response=response, refresh=refresh)


# Local development fallback: serve public/index.html at root when running via uvicorn
@app.get("/")
async def serve_local_frontend() -> Any:
    index_path = BASE_DIR / "public" / "index.html"
    if index_path.exists():
        return FileResponse(index_path)
    return {"message": "MacroPulse API v3.5 is running. Visit /api/macro-data"}
