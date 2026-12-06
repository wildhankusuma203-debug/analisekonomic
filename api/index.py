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
from fastapi import FastAPI, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

# Load local .env if present (Vercel injects environment variables natively)
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

WIB_TZ = timezone(timedelta(hours=7))

FAIRECONOMY_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
FAIRECONOMY_XML_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.xml"
FCS_CALENDAR_URL = "https://fcsapi.com/api-v3/forex/economy_cal"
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
    # 4. Klaster Risk Regime & Safe-Haven (Detektor Stres Pasar — Berbasis Level)
    {
        "series_id": "VIXCLS",
        "name": "CBOE Volatility Index (VIX)",
        "short_name": "VIX Fear Index",
        "cluster": "regime",
        "cluster_label": "Risk Regime & Safe-Haven (Stres Pasar)",
        "units": "lin",
        "direction": -1,  # Inversi level: VIX tinggi (>16.5) = Risk-Off / Safe-Haven Bid (Bullish Gold)
        "score_mode": "level",
        "level_neutral": 16.5,
        "weight": 55,
        "scale": 8.0,
        "display_format": "pts",
        "frequency": "Harian",
        "target_line": 20.0,
        "description": "Indeks ketakutan pasar saham AS (Berbasis Level: VIX > 20 memicu arus Safe-Haven ke Emas).",
        "education": "Dinilai berdasarkan LEVEL (bukan sekadar delta harian). Saat VIX tinggi (>20-25), investor global cenderung memburu emas sebagai Safe-Haven Bid meskipun VIX sedikit terkoreksi dari puncaknya.",
    },
    {
        "series_id": "BAMLH0A0HYM2",
        "name": "US High-Yield Credit Spread",
        "short_name": "HY Credit Spread",
        "cluster": "regime",
        "cluster_label": "Risk Regime & Safe-Haven (Stres Pasar)",
        "units": "lin",
        "direction": -1,  # Inversi level: Spread lebar (>3.5%) = stres kredit (Dovish Fed / Bullish Gold)
        "score_mode": "level",
        "level_neutral": 3.5,
        "weight": 45,
        "scale": 1.5,
        "display_format": "pct",
        "frequency": "Harian",
        "target_line": 4.0,
        "description": "Selisih yield obligasi korporasi High-Yield vs Treasury (Berbasis Level: >4% = stres pasar).",
        "education": "Dinilai berdasarkan LEVEL stres kredit. Melebarnya credit spread menandakan pengetatan likuiditas & risiko kredit meningkat yang mendukung XAUUSD.",
    },
]

CLUSTER_WEIGHTS = {
    "labor": 0.30,
    "inflation": 0.35,
    "growth": 0.25,
    "regime": 0.10,
}

APP_VERSION = "4.1.0"

app = FastAPI(
    title="MacroPulse API v4.1 — Full-Spectrum USD & XAUUSD Auto-Analyzer",
    version=APP_VERSION,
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

    # Explicit disambiguation before broad keyword checks
    if "nonfarm productivity" in t or "non-farm productivity" in t:
        return ("[GROWTH/PMI -> GDP/FOMC]", "growth", direction)
    if "unit labor" in t or "employment cost" in t:
        return ("[INFLATION -> CPI/PCE]", "inflation", direction)

    labor_kw = [
        "non-farm", "nonfarm", "nfp", "adp", "jolts", "unemployment",
        "jobless", "claims", "employment", "payroll", "hourly earnings",
        "labor", "labour", "challenger", "wage",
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
_FCS_CACHE: Optional[Tuple[float, Dict[str, Any]]] = None
_MARKET_CACHE: Optional[Tuple[float, Dict[str, Any]]] = None
_LAST_FORCE_REFRESH: Dict[str, float] = {}
_LAST_FCS_FORCE_REFRESH: float = 0.0

CALENDAR_CACHE_TTL_SECONDS = 60.0
FCS_CACHE_TTL_SECONDS = 3600.0         # 60 menit in-memory cache (hemat kuota 500 kredit/bulan)
FCS_REFRESH_COOLDOWN_SECONDS = 900.0   # Cooldown minimal 15 menit untuk force-refresh FCS API
MARKET_CACHE_TTL_SECONDS = 45.0
REFRESH_COOLDOWN_SECONDS = 30.0


def _build_cache_headers(refresh: bool) -> Dict[str, str]:
    """Return strict no-store headers on refresh=true (bypassing Vercel Edge CDN too)."""
    if refresh:
        return {
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "CDN-Cache-Control": "no-store",
            "Vercel-CDN-Cache-Control": "no-store",
        }
    return {
        "Cache-Control": "s-maxage=60, stale-while-revalidate=60",
    }


def _fred_ttl_for_frequency(freq: str) -> float:
    f = (freq or "").lower()
    if "harian" in f:
        return 300.0
    if "mingguan" in f:
        return 900.0
    return 3600.0  # Bulanan / Kuartalan


def _safe_error_message(exc: Optional[Exception]) -> str:
    """Return a sanitized error label without URLs or query parameters (never leak API keys)."""
    if exc is None:
        return "Unknown error"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "Request timeout"
    if isinstance(exc, httpx.RequestError):
        return f"Network error ({type(exc).__name__})"
    return type(exc).__name__


def _can_force_refresh(route_key: str, refresh: bool, token: Optional[str] = None) -> bool:
    """Allow force-refresh only if optional REFRESH_TOKEN matches and 30s cooldown has elapsed."""
    if not refresh:
        return False
    expected_token = os.getenv("REFRESH_TOKEN", "").strip()
    if expected_token and (token or "").strip() != expected_token:
        return False
    now_ts = time.time()
    last_ts = _LAST_FORCE_REFRESH.get(route_key, 0.0)
    if (now_ts - last_ts) < REFRESH_COOLDOWN_SECONDS:
        return False
    _LAST_FORCE_REFRESH[route_key] = now_ts
    return True


def _is_valid_number(raw: Any) -> bool:
    if raw in (None, "", ".", "NaN", "nan", "None"):
        return False
    try:
        v = float(raw)
        return math.isfinite(v)
    except (TypeError, ValueError):
        return False


async def fetch_fred_series(
    client: httpx.AsyncClient,
    cfg: Dict[str, Any],
    api_key: str,
    semaphore: asyncio.Semaphore,
    refresh: bool = False,
) -> Dict[str, Any]:
    series_id = cfg["series_id"]
    now_ts = time.time()
    ttl = _fred_ttl_for_frequency(cfg.get("frequency", "Bulanan"))
    cached = _FRED_CACHE.get(series_id)
    if not refresh and cached and (now_ts - cached[0]) < ttl:
        return cached[1]

    obs_limit = 45 if cfg.get("frequency") in ("Harian", "Mingguan") else 18
    params = {
        "series_id": series_id,
        "api_key": api_key,
        "file_type": "json",
        "sort_order": "desc",
        "limit": obs_limit,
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
                if _is_valid_number(obs.get("value"))
            ]
            if len(observations) < 2:
                raise ValueError(f"Insufficient valid observations for {series_id}")

            latest = observations[0]
            prev = observations[1]

            actual_val = float(latest["value"])
            prev_val = float(prev["value"])
            delta_val = actual_val - prev_val

            vals_desc = [float(o["value"]) for o in observations]
            ma3_slice = vals_desc[1:4] if len(vals_desc) >= 4 else vals_desc[1:]
            ma3_val = sum(ma3_slice) / len(ma3_slice) if ma3_slice else prev_val
            trend_delta = actual_val - ma3_val

            if cfg.get("score_mode") == "level":
                # Level-based scoring (e.g. VIX, HY Credit Spread) so high stress stays Dovish/Safe-Haven
                neutral_lvl = float(cfg.get("level_neutral", 0.0))
                level_raw = ((actual_val - neutral_lvl) / cfg["scale"]) * cfg["direction"] * 100.0
                score = round(clamp(level_raw, -100.0, 100.0), 1)
            else:
                # 1-period delta score (70% weight) + 3-period MA trend score (30% weight, anti-noise)
                mom_raw = (delta_val / cfg["scale"]) * cfg["direction"] * 100.0
                mom_score = clamp(mom_raw, -100.0, 100.0)
                trend_raw = (trend_delta / (cfg["scale"] * 1.25)) * cfg["direction"] * 100.0
                trend_score = clamp(trend_raw, -100.0, 100.0)
                score = round(clamp((mom_score * 0.70) + (trend_score * 0.30), -100.0, 100.0), 1)

            sig = signal_from_score(score)

            if abs(trend_delta) <= cfg["scale"] * 0.12:
                trend_3p = "Datar"
            elif trend_delta > 0:
                trend_3p = "Naik 3P"
            else:
                trend_3p = "Turun 3P"

            z_score: Optional[float] = None
            if len(vals_desc) >= 6:
                mean_v = sum(vals_desc) / len(vals_desc)
                variance = sum((v - mean_v) ** 2 for v in vals_desc) / len(vals_desc)
                std_v = math.sqrt(variance)
                if std_v > 1e-9:
                    z_score = round((actual_val - mean_v) / std_v, 2)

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
        "error": _safe_error_message(last_exc),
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
            headers={"User-Agent": "Mozilla/5.0 (compatible; MacroPulse/4.1)"},
            timeout=4.0,
        )
        resp.raise_for_status()
        data = resp.json()
        result = (data.get("chart", {}).get("result") or [None])[0]
        if not result:
            raise ValueError("Empty Yahoo chart response")
        meta = result.get("meta", {})
        closes = [
            float(c) for c in (result.get("indicators", {}).get("quote", [{}])[0].get("close") or [])
            if _is_valid_number(c)
        ]

        price = meta.get("regularMarketPrice")
        if not _is_valid_number(price):
            if not closes:
                raise ValueError("No close prices")
            price = closes[-1]
        price = float(price)

        # Use yesterday's daily close (closes[-2]), NEVER chartPreviousClose (which is 5d ago!)
        if len(closes) >= 2:
            prev_close = closes[-2]
        elif _is_valid_number(meta.get("previousClose")):
            prev_close = float(meta["previousClose"])
        else:
            prev_close = price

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
            "error": _safe_error_message(exc),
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
        _fetch_single_yahoo_quote(client, "GC=F", "Gold Futures (GC=F)", decimals=2),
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


def _fcs_date_to_iso(raw_date: Any) -> str:
    s = str(raw_date or "").strip()
    if not s:
        return ""
    if "T" in s:
        return s.replace("Z", "+00:00")
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return f"{s}T13:30:00+00:00"
    if " " in s:
        parts = s.split(" ", 1)
        if len(parts[0]) == 10:
            t_part = parts[1].strip()
            if len(t_part) == 5:
                t_part = f"{t_part}:00"
            return f"{parts[0]}T{t_part}+00:00"
    return s


def _map_fcs_importance(raw_imp: Any) -> str:
    s = str(raw_imp or "").strip().lower()
    if s in ("2", "3", "high", "h"):
        return "High"
    if s in ("1", "medium", "med", "m"):
        return "Medium"
    return "Low"


def _format_fcs_value(raw_val: Any, unit: Any = "", scale: Any = "", title: str = "") -> str:
    """
    Format FCS API v3 value cleanly using its `unit` and `scale` metadata so
    `_build_strict_indicator_item` and `parse_calendar_number` parse it accurately.
    """
    if raw_val is None:
        return ""
    s = str(raw_val).strip()
    if not s or s.lower() in ("-", "n/a", "none", "null"):
        return ""

    # Already carries explicit suffix (%, K, M, B, T)
    if s.endswith("%"):
        return s
    if s[-1:].upper() in ("K", "M", "B", "T") and parse_calendar_number(s) is not None:
        return s[:-1] + s[-1].upper()

    num = parse_calendar_number(s)
    if num is None:
        return s

    unit_l = str(unit or "").strip().lower()
    scale_l = str(scale or "").strip().lower()
    title_l = (title or "").lower()

    suffix = ""
    if "%" in unit_l or "percent" in unit_l:
        suffix = "%"
    elif scale_l in ("b", "billion", "billions") or unit_l in ("b", "billion", "billions"):
        suffix = "B"
    elif scale_l in ("m", "million", "millions") or unit_l in ("m", "million", "millions"):
        suffix = "M"
    elif scale_l in ("k", "thousand", "thousands") or unit_l in ("k", "thousand", "thousands"):
        if abs(num) >= 10000:
            num = num / 1000.0
        suffix = "K"
    else:
        # Fallback inference when FCS omits unit/scale on major USD releases
        is_pct_title = any(
            k in title_l
            for k in ("mom", "yoy", "qoq", "m/m", "y/y", "q/q", "unemployment rate", "federal funds rate", "interest rate", "average hourly earnings")
        )
        is_k_title = (
            any(k in title_l for k in ("adp", "non-farm", "nonfarm", "non farm", "payroll", "jobless claims", "unemployment claims", "continuing claims", "challenger"))
            and not is_pct_title
        )
        if is_pct_title:
            suffix = "%"
        elif is_k_title:
            if abs(num) >= 10000:
                num = num / 1000.0
            suffix = "K"

    rounded = round(num, 2)
    if abs(rounded - round(rounded)) < 1e-6 and suffix in ("K", ""):
        if suffix == "K":
            return f"{int(round(rounded))}K"
        # Preserve clean decimal for index/pts if original had decimal, otherwise int
        return f"{int(round(rounded))}" if "." not in s else f"{rounded:g}"
    return f"{rounded:g}{suffix}"


def _deduplicate_fcs_events(raw_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Deduplicate FCS API v3 calendar rows per `(date_yyyy_mm_dd, normalized_title)`.
    FCS v3 frequently returns 2 rows for the same event (one with actual="" and one with actual).
    Always prioritize the row with non-empty, parseable `actual` and merge missing forecast/previous.
    """
    deduped: Dict[Tuple[str, str], Tuple[int, Dict[str, Any]]] = {}

    for item in raw_items:
        if not isinstance(item, dict):
            continue
        country = str(item.get("country", "") or "").strip().upper()
        currency = str(item.get("currency", "") or "").strip().upper()
        if currency and currency != "USD":
            continue
        if not currency and country and country not in ("US", "USA", "UNITED STATES", "USD"):
            continue

        title = str(item.get("title") or item.get("indicator") or "").strip()
        if not title:
            continue

        iso_date = _fcs_date_to_iso(item.get("date"))
        date_key = iso_date[:10] if len(iso_date) >= 10 else ""
        norm_title = re.sub(r"\s+", " ", title.lower()).strip()
        key = (date_key, norm_title)

        unit = item.get("unit", "")
        scale = item.get("scale", "")
        actual_fmt = _format_fcs_value(item.get("actual"), unit, scale, title)
        forecast_fmt = _format_fcs_value(item.get("forecast"), unit, scale, title)
        previous_fmt = _format_fcs_value(item.get("previous"), unit, scale, title)

        has_actual = bool(actual_fmt and parse_calendar_number(actual_fmt) is not None)
        has_forecast = bool(forecast_fmt and parse_calendar_number(forecast_fmt) is not None)
        has_previous = bool(previous_fmt and parse_calendar_number(previous_fmt) is not None)
        priority = (100 if has_actual else 0) + (10 if has_forecast else 0) + (5 if has_previous else 0)

        normalized_ev = {
            "title": title,
            "country": "USD",
            "date": iso_date,
            "impact": _map_fcs_importance(item.get("importance")),
            "actual": actual_fmt,
            "forecast": forecast_fmt,
            "previous": previous_fmt,
            "source": "FCS",
        }

        existing = deduped.get(key)
        if existing is None:
            deduped[key] = (priority, normalized_ev)
        else:
            prev_prio, prev_ev = existing
            if priority > prev_prio:
                # Keep missing forecast/previous from the lower-priority duplicate if absent
                if not normalized_ev["forecast"] and prev_ev["forecast"]:
                    normalized_ev["forecast"] = prev_ev["forecast"]
                if not normalized_ev["previous"] and prev_ev["previous"]:
                    normalized_ev["previous"] = prev_ev["previous"]
                deduped[key] = (priority, normalized_ev)
            else:
                if not prev_ev["forecast"] and normalized_ev["forecast"]:
                    prev_ev["forecast"] = normalized_ev["forecast"]
                if not prev_ev["previous"] and normalized_ev["previous"]:
                    prev_ev["previous"] = normalized_ev["previous"]

    return [pair[1] for pair in deduped.values()]


def _canonical_calendar_key(title: str) -> str:
    """
    Map FairEconomy and FCS API v3 titles to a shared canonical event ID so actuals merge
    reliably without confusing ISM PMI vs ISM Employment vs ISM Prices.
    """
    t = re.sub(r"\s+", " ", (title or "").strip().lower())
    if "adp" in t and any(k in t for k in ("employment", "non-farm", "nonfarm", "non farm", "payroll")):
        return "adp_employment"
    if "ism" in t and "manufacturing" in t:
        if "employment" in t:
            return "ism_mfg_employment"
        if "price" in t:
            return "ism_mfg_prices"
        if "new order" in t:
            return "ism_mfg_new_orders"
        if "pmi" in t:
            return "ism_mfg_pmi"
    if "ism" in t and ("services" in t or "non-manufacturing" in t):
        if "employment" in t:
            return "ism_srv_employment"
        if "price" in t:
            return "ism_srv_prices"
        if "new order" in t:
            return "ism_srv_new_orders"
        if "business activity" in t:
            return "ism_srv_activity"
        if "pmi" in t:
            return "ism_srv_pmi"
    if any(k in t for k in ("non-farm", "nonfarm", "non farm")) and any(k in t for k in ("payroll", "employment change")) and "adp" not in t and "private" not in t and "productivity" not in t:
        return "nfp_headline"
    if "unemployment rate" in t:
        return "unemployment_rate"
    if "average hourly earnings" in t:
        return "ahe_yoy" if ("y/y" in t or "yoy" in t) else "ahe_mom"
    if ("initial jobless claims" in t or "unemployment claims" in t) and "continuing" not in t and "4-week" not in t:
        return "initial_claims"
    if "continuing" in t and "claims" in t:
        return "continuing_claims"
    if "jolts" in t and "job openings" in t:
        return "jolts_openings"
    if "challenger" in t and "job cuts" in t:
        return "challenger_cuts"
    if ("cb consumer confidence" in t or "conference board consumer confidence" in t):
        return "cb_confidence"
    if ("michigan" in t or "uom" in t) and "sentiment" in t:
        return "uom_sentiment"
    if ("michigan" in t or "uom" in t) and "inflation expectations" in t and "5-year" not in t and "5y" not in t:
        return "uom_inflation"
    if "nfib" in t:
        return "nfib_optimism"
    if "core cpi" in t:
        return "core_cpi_yoy" if ("y/y" in t or "yoy" in t) else "core_cpi_mom"
    if "cpi" in t and "core" not in t and ("m/m" in t or "mom" in t or "y/y" in t or "yoy" in t):
        return "cpi_yoy" if ("y/y" in t or "yoy" in t) else "cpi_mom"
    if "core pce" in t:
        return "core_pce_yoy" if ("y/y" in t or "yoy" in t) else "core_pce_mom"
    if "pce" in t and "core" not in t and ("m/m" in t or "mom" in t or "y/y" in t or "yoy" in t):
        return "pce_yoy" if ("y/y" in t or "yoy" in t) else "pce_mom"
    if "core ppi" in t:
        return "core_ppi_yoy" if ("y/y" in t or "yoy" in t) else "core_ppi_mom"
    if "ppi" in t and "core" not in t and ("m/m" in t or "mom" in t or "y/y" in t or "yoy" in t):
        return "ppi_yoy" if ("y/y" in t or "yoy" in t) else "ppi_mom"
    if "import price" in t and ("m/m" in t or "mom" in t or "y/y" in t or "yoy" in t):
        return "import_prices_yoy" if ("y/y" in t or "yoy" in t) else "import_prices_mom"
    if "federal funds rate" in t or "fed interest rate decision" in t or "fomc interest rate" in t:
        return "fomc_rate"
    if "gdp" in t and any(k in t for k in ("q/q", "qoq", "growth rate")) and "price" not in t and "deflator" not in t and "atlanta" not in t:
        return "gdp_qoq"
    return "raw:" + re.sub(r"[^a-z0-9]+", " ", t).strip()


_IMPORTANT_FCS_KEYS = {
    "adp_employment",
    "ism_mfg_employment",
    "ism_mfg_prices",
    "ism_mfg_pmi",
    "ism_srv_employment",
    "ism_srv_prices",
    "ism_srv_pmi",
    "nfp_headline",
    "unemployment_rate",
    "ahe_mom",
    "ahe_yoy",
    "initial_claims",
    "continuing_claims",
    "jolts_openings",
    "challenger_cuts",
    "cb_confidence",
    "uom_sentiment",
    "uom_inflation",
    "nfib_optimism",
    "core_cpi_mom",
    "core_cpi_yoy",
    "cpi_mom",
    "cpi_yoy",
    "core_pce_mom",
    "core_pce_yoy",
    "pce_mom",
    "pce_yoy",
    "core_ppi_mom",
    "ppi_mom",
    "import_prices_mom",
    "fomc_rate",
    "gdp_qoq",
}


def _harmonize_value_scale(actual_str: str, reference_str: str) -> str:
    """
    Ensure injected FCS actual uses the same unit suffix as FairEconomy forecast/previous
    (e.g., if FairEconomy forecast is '150K' and FCS actual is '146', return '146K').
    """
    if not actual_str or not reference_str:
        return actual_str
    a = actual_str.strip()
    r = reference_str.strip()
    if not a or not r:
        return a
    if a.endswith("%") or a[-1:].upper() in ("K", "M", "B", "T"):
        return a
    if r.endswith("%"):
        return f"{a}%"
    if r[-1:].upper() in ("K", "M", "B", "T"):
        return f"{a}{r[-1].upper()}"
    return a


def _dates_within_window(date_a: str, date_b: str, max_days: int = 1) -> bool:
    if not date_a or not date_b:
        return True
    try:
        da = datetime.strptime(date_a[:10], "%Y-%m-%d").date()
        db = datetime.strptime(date_b[:10], "%Y-%m-%d").date()
        return abs((da - db).days) <= max_days
    except ValueError:
        return True


def _merge_fcs_into_faireconomy(
    fe_events: List[Dict[str, Any]],
    fcs_events: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Merge deduplicated FCS API v3 USD events into FairEconomy raw events:
    1. Inject actual (and missing forecast/previous) into matching FairEconomy USD rows.
    2. Append key macro events from FCS missing in FairEconomy (e.g., ISM Employment/Prices, ADP, NFP).
    """
    merged: List[Dict[str, Any]] = [dict(ev) for ev in fe_events]
    if not fcs_events:
        return merged

    fe_usd_indices: List[Tuple[int, str, str]] = []
    for idx, ev in enumerate(merged):
        if str(ev.get("country", "")).upper() != "USD":
            continue
        ckey = _canonical_calendar_key(str(ev.get("title", "")))
        fe_date = str(ev.get("date", ""))[:10]
        fe_usd_indices.append((idx, ckey, fe_date))

    for fcs_ev in fcs_events:
        fcs_ckey = _canonical_calendar_key(fcs_ev["title"])
        fcs_date = str(fcs_ev.get("date", ""))[:10]
        matched_idx: Optional[int] = None

        for idx, fe_ckey, fe_date in fe_usd_indices:
            if fe_ckey == fcs_ckey and _dates_within_window(fe_date, fcs_date, max_days=1):
                matched_idx = idx
                break

        if matched_idx is not None:
            target = merged[matched_idx]
            cur_actual = str(target.get("actual", "") or "").strip()
            if (not cur_actual or cur_actual == "-") and fcs_ev.get("actual"):
                ref_sample = str(target.get("forecast") or target.get("previous") or "").strip()
                target["actual"] = _harmonize_value_scale(fcs_ev["actual"], ref_sample)
            if not str(target.get("forecast", "") or "").strip() and fcs_ev.get("forecast"):
                target["forecast"] = fcs_ev["forecast"]
            if not str(target.get("previous", "") or "").strip() and fcs_ev.get("previous"):
                target["previous"] = fcs_ev["previous"]
        else:
            if fcs_ckey in _IMPORTANT_FCS_KEYS or fcs_ev.get("impact") == "High":
                new_idx = len(merged)
                merged.append({
                    "title": fcs_ev["title"],
                    "country": "USD",
                    "date": fcs_ev["date"],
                    "impact": fcs_ev["impact"],
                    "actual": fcs_ev.get("actual", ""),
                    "forecast": fcs_ev.get("forecast", ""),
                    "previous": fcs_ev.get("previous", ""),
                })
                fe_usd_indices.append((new_idx, fcs_ckey, fcs_date))

    return merged


async def fetch_fcs_usd_actuals(
    client: httpx.AsyncClient,
    api_key: str,
    refresh: bool = False,
) -> Dict[str, Any]:
    """
    Fetch recent USD economic calendar actuals from FCS API v3 (NOT v4).
    - Uses quota-friendly date window: (today - 6 days) to (today + 2 days).
    - In-memory cache TTL = 60 minutes (FCS_CACHE_TTL_SECONDS = 3600).
    - Force-refresh cooldown = 15 minutes (FCS_REFRESH_COOLDOWN_SECONDS = 900)
      so repeated Refresh clicks never burn the 500 credits/month free quota.
    """
    global _FCS_CACHE, _LAST_FCS_FORCE_REFRESH

    key = (api_key or "").strip()
    if not key:
        return {"status": "unconfigured", "events": [], "actuals_count": 0}

    now_ts = time.time()
    cache_fresh = bool(_FCS_CACHE and (now_ts - _FCS_CACHE[0]) < FCS_CACHE_TTL_SECONDS)
    can_bypass_fcs = refresh and ((now_ts - _LAST_FCS_FORCE_REFRESH) >= FCS_REFRESH_COOLDOWN_SECONDS)

    if cache_fresh and not can_bypass_fcs:
        cached = _FCS_CACHE[1]
        return {**cached, "status": "cached"}

    # Even if cache expired slightly or cooldown blocks force-refresh, never allow rapid back-to-back calls
    if refresh and _FCS_CACHE and not can_bypass_fcs:
        cached = _FCS_CACHE[1]
        return {**cached, "status": "cached"}

    today_utc = datetime.now(timezone.utc).date()
    from_date = (today_utc - timedelta(days=6)).strftime("%Y-%m-%d")
    to_date = (today_utc + timedelta(days=2)).strftime("%Y-%m-%d")

    params = {
        "symbol": "USD",
        "from": from_date,
        "to": to_date,
        "access_key": key,
    }

    try:
        resp = await client.get(
            FCS_CALENDAR_URL,
            params=params,
            headers={"User-Agent": "MacroPulse/4.1 (FastAPI Serverless)"},
            timeout=8.0,
        )
        resp.raise_for_status()
        payload = resp.json()

        raw_list = payload.get("response")
        if not isinstance(raw_list, list):
            if _FCS_CACHE:
                return {**_FCS_CACHE[1], "status": "cached"}
            return {"status": "error", "events": [], "actuals_count": 0}

        deduped = _deduplicate_fcs_events(raw_list)
        actuals_cnt = sum(1 for e in deduped if e.get("actual"))

        result = {
            "status": "ok",
            "events": deduped,
            "actuals_count": actuals_cnt,
            "window": f"{from_date}..{to_date}",
        }
        now_done = time.time()
        _FCS_CACHE = (now_done, result)
        if refresh:
            _LAST_FCS_FORCE_REFRESH = now_done
        return result
    except Exception:
        if _FCS_CACHE:
            return {**_FCS_CACHE[1], "status": "cached"}
        return {"status": "error", "events": [], "actuals_count": 0}


async def fetch_faireconomy_usd(
    client: httpx.AsyncClient,
    refresh: bool = False,
) -> Dict[str, Any]:
    global _CALENDAR_CACHE
    now_ts = time.time()
    fcs_api_key = os.getenv("FCS_API_KEY", "").strip()

    if not refresh and _CALENDAR_CACHE and (now_ts - _CALENDAR_CACHE[0]) < CALENDAR_CACHE_TTL_SECONDS:
        cached_cal = _CALENDAR_CACHE[1]
        if cached_cal.get("fcs_status") == "ok":
            return {**cached_cal, "fcs_status": "cached"}
        return cached_cal

    try:
        headers = {"User-Agent": "MacroPulse/4.1 (FastAPI Serverless)"}

        async def _get_faireconomy_raw() -> Tuple[Optional[List[Dict[str, Any]]], Optional[Exception]]:
            last_err: Optional[Exception] = None
            try:
                resp = await client.get(FAIRECONOMY_URL, headers=headers)
                resp.raise_for_status()
                return resp.json(), None
            except Exception as json_exc:
                last_err = json_exc
                try:
                    resp_xml = await client.get(FAIRECONOMY_XML_URL, headers=headers)
                    resp_xml.raise_for_status()
                    return _parse_xml_calendar(resp_xml.text), None
                except Exception as xml_exc:
                    last_err = xml_exc
            return None, last_err

        (raw_events, last_err), fcs_data = await asyncio.gather(
            _get_faireconomy_raw(),
            fetch_fcs_usd_actuals(client, fcs_api_key, refresh=refresh),
        )
        fcs_status = fcs_data.get("status", "unconfigured")
        fcs_events = fcs_data.get("events", [])

        if raw_events is None:
            if fcs_events:
                raw_events = []
            elif _CALENDAR_CACHE:
                return _CALENDAR_CACHE[1]
            else:
                raise last_err or RuntimeError("FairEconomy unavailable")

        # Merge FCS API v3 actuals & missing high-value USD indicators before computing deltas
        raw_events = _merge_fcs_into_faireconomy(raw_events, fcs_events)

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
        energy_exclude_kw = ("crude oil inventories", "natural gas storage", "api weekly")

        for ev in raw_events:
            if str(ev.get("country", "")).upper() != "USD":
                continue

            title = str(ev.get("title", "")).strip()
            title_low = title.lower()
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
                is_macro_surprise = (
                    impact == "High"
                    and forecast_num is not None
                    and not any(k in title_low for k in energy_exclude_kw)
                )
                if abs(diff) > 1e-9:
                    delta_str = _fmt_delta(diff, actual_str or forecast_str)
                    if effective_diff > 0:
                        usd_effect = "Bullish USD (Aktual > Target)" if direction == 1 else "Bullish USD (Inversi Kuat)"
                        gold_effect = "Bearish XAUUSD"
                        effect_tone = "hawkish"
                        if is_macro_surprise:
                            actual_surprises.append(1.0)
                    else:
                        usd_effect = "Bearish USD (Aktual < Target)" if direction == 1 else "Bearish USD (Inversi Lemah)"
                        gold_effect = "Bullish XAUUSD"
                        effect_tone = "dovish"
                        if is_macro_surprise:
                            actual_surprises.append(-1.0)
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
            "fcs_status": fcs_status,
            "fcs_actuals_count": fcs_data.get("actuals_count", 0),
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
            "error": _safe_error_message(exc),
            "fcs_status": "error" if fcs_api_key else "unconfigured",
            "fcs_actuals_count": 0,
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
        "service": f"MacroPulse v{APP_VERSION} FastAPI Serverless",
        "version": APP_VERSION,
        "fred_api_configured": bool(os.getenv("FRED_API_KEY")),
        "series_count": len(FRED_SERIES_CONFIG),
        "timestamp_wib": datetime.now(WIB_TZ).strftime("%d %b %Y • %H:%M:%S WIB"),
    }


@app.get("/api/macro-data")
@app.get("/macro-data")
async def get_macro_data(
    response: Response,
    refresh: bool = Query(default=False, description="Set true untuk bypass cache (cooldown 30s)"),
    token: Optional[str] = Query(default=None, description="Opsional REFRESH_TOKEN"),
) -> JSONResponse:
    started = time.perf_counter()
    fred_api_key = os.getenv("FRED_API_KEY", "").strip()
    effective_refresh = _can_force_refresh("macro-data", refresh, token)

    timeout = httpx.Timeout(8.0, connect=4.0)
    limits = httpx.Limits(max_connections=30, max_keepalive_connections=25)
    semaphore = asyncio.Semaphore(10)

    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
        fred_tasks = [
            fetch_fred_series(client, cfg, fred_api_key, semaphore, refresh=effective_refresh)
            for cfg in FRED_SERIES_CONFIG
        ]
        calendar_task = fetch_faireconomy_usd(client, refresh=effective_refresh)
        market_task = fetch_market_quotes(client, refresh=effective_refresh)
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
            "version": APP_VERSION,
            "synced_wib": synced_wib,
            "synced_iso": now_wib.isoformat(),
            "elapsed_ms": elapsed_ms,
            "fred_ok_count": len(ok_fred),
            "fred_total_count": len(FRED_SERIES_CONFIG),
            "fred_api_configured": bool(fred_api_key),
            "calendar_status": calendar_data["status"],
            "calendar_total_usd": calendar_data["total_usd_events"],
            "fcs_status": calendar_data.get("fcs_status", "unconfigured"),
            "fcs_actuals_count": calendar_data.get("fcs_actuals_count", 0),
            "refresh_forced": effective_refresh,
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

    return JSONResponse(
        content=payload,
        headers=_build_cache_headers(refresh),
    )


# =====================================================================
# STRICT VALID-ONLY / WAIT-FOR-RELEASE ENGINE FOR HIGH-IMPACT LABS
# (NFP 16 Indikator • CPI 14 Indikator • FOMC & GDP)
# =====================================================================
NFP_OFFICIAL_FRED_SERIES: List[Dict[str, Any]] = [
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
        "name": "Philly Fed Business Activity (Regional Fed)",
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
    {
        "series_id": "AWHAETP",
        "name": "Average Weekly Hours (All Private Employees)",
        "short_name": "Avg Weekly Hours",
        "cluster": "nfp_extra",
        "cluster_label": "NFP Tambahan",
        "units": "lin",
        "direction": 1,
        "weight": 15,
        "scale": 0.15,
        "display_format": "pts",
        "frequency": "Bulanan",
        "target_line": 34.3,
        "description": "Rata-rata jam kerja mingguan pekerja sektor swasta AS (BLS).",
        "education": "Perusahaan biasanya memotong atau menambah jam kerja sebelum mem-PHK atau merekrut karyawan baru. Terbit bersamaan NFP sehingga nilai periode target tidak tersedia sebelum rilis (LAGGED DATA).",
    },
]

CPI_OFFICIAL_FRED_SERIES: List[Dict[str, Any]] = [
    {
        "series_id": "IR",
        "name": "Import Price Index (YoY)",
        "short_name": "Import Prices YoY",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Utama",
        "units": "pc1",
        "direction": 1,
        "weight": 18,
        "scale": 1.2,
        "display_format": "pct",
        "frequency": "Bulanan",
        "target_line": 0.0,
        "description": "Perubahan tahunan harga barang impor AS (tekanan inflasi dari luar negeri).",
        "education": "Kenaikan harga barang impor langsung meningkatkan biaya ritel dan komponen inti CPI barang dalam 1-2 bulan.",
    },
    {
        "series_id": "ECIWAG",
        "name": "Employment Cost Index — Wages (YoY)",
        "short_name": "ECI Wages YoY",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Utama",
        "units": "pc1",
        "direction": 1,
        "weight": 18,
        "scale": 0.30,
        "display_format": "pct",
        "frequency": "Kuartalan",
        "target_line": 3.5,
        "description": "Indeks biaya tenaga kerja resmi BLS (acuan favorit The Fed untuk inflasi upah).",
        "education": "ECI mengukur biaya gaji & tunjangan perusahaan secara akurat tanpa distorsi komposisi pekerjaan. ECI panas = inflasi jasa sulit turun.",
    },
    {
        "series_id": "GASREGW",
        "name": "US Regular Gasoline Prices (Weekly)",
        "short_name": "Gasoline Price",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Utama",
        "units": "lin",
        "direction": 1,
        "weight": 15,
        "scale": 0.15,
        "display_format": "pts",
        "frequency": "Mingguan",
        "target_line": 3.2,
        "description": "Harga bensin ritel AS mingguan (USD/galon) — pendorong langsung Headline CPI.",
        "education": "Perubahan harga bensin mingguan memiliki korelasi sangat tinggi terhadap komponen energi pada Headline CPI bulanan.",
    },
    {
        "series_id": "EXPINF1YR",
        "name": "1-Year Expected Inflation (Fed Model)",
        "short_name": "1Y Expected Infl.",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Tambahan",
        "units": "lin",
        "direction": 1,
        "weight": 15,
        "scale": 0.15,
        "display_format": "pct",
        "frequency": "Bulanan",
        "target_line": 2.0,
        "description": "Ekspektasi inflasi 1 tahun ke depan (Federal Reserve Inflation Expectations).",
        "education": "Menggabungkan ekspektasi pasar obligasi, survei konsumen, dan profesional untuk membaca ekspektasi inflasi jangka pendek.",
    },
    {
        "series_id": "MICH",
        "name": "Michigan 1Y Inflation Expectations",
        "short_name": "UoM Infl. Exp.",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Tambahan",
        "units": "lin",
        "direction": 1,
        "weight": 15,
        "scale": 0.25,
        "display_format": "pct",
        "frequency": "Bulanan",
        "target_line": 2.5,
        "description": "Ekspektasi inflasi 1 tahun konsumen AS (University of Michigan).",
        "education": "Dipantau ketat oleh FOMC. Lonjakan ekspektasi inflasi konsumen dapat memicu spiral kenaikan upah-harga.",
    },
    {
        "series_id": "CUSR0000SEHA",
        "name": "Rent of Primary Residence (YoY)",
        "short_name": "CPI Rent YoY",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Tambahan",
        "units": "pc1",
        "direction": 1,
        "weight": 16,
        "scale": 0.25,
        "display_format": "pct",
        "frequency": "Bulanan",
        "target_line": 3.0,
        "description": "Inflasi sewa tempat tinggal utama (komponen terbesar Shelter di CPI).",
        "education": "Biaya sewa/tempat tinggal menyumbang lebih dari 30% bobot Headline CPI dan ~40% Core CPI.",
    },
    {
        "series_id": "CUSR0000SEHC",
        "name": "Owners' Equivalent Rent (YoY)",
        "short_name": "OER Shelter YoY",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Tambahan",
        "units": "pc1",
        "direction": 1,
        "weight": 16,
        "scale": 0.25,
        "display_format": "pct",
        "frequency": "Bulanan",
        "target_line": 3.0,
        "description": "Tekanan biaya sewa ekuivalen pemilik rumah (komponen inti Shelter CPI).",
        "education": "Pendinginan OER dan sewa penyewa baru adalah kunci utama agar Core CPI turun kembali ke target 2% The Fed.",
    },
    {
        "series_id": "PALLFNFINDEXM",
        "name": "Global Commodity Price Index (YoY)",
        "short_name": "Commodity Prices",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Tambahan",
        "units": "pc1",
        "direction": 1,
        "weight": 12,
        "scale": 4.0,
        "display_format": "pct",
        "frequency": "Bulanan",
        "target_line": 0.0,
        "description": "Indeks harga komoditas global (IMF/FRED) — indikator awal biaya bahan baku.",
        "education": "Kenaikan harga komoditas global (energi, logam, pangan) menekan margin produsen dan merembet ke PPI/CPI.",
    },
    {
        "series_id": "TSIFRGHT",
        "name": "Freight Transportation Services Index (YoY)",
        "short_name": "Freight / Shipping",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Tambahan",
        "units": "pc1",
        "direction": 1,
        "weight": 12,
        "scale": 2.0,
        "display_format": "pct",
        "frequency": "Bulanan",
        "target_line": 0.0,
        "description": "Indeks volume & tekanan logistik/pengiriman barang AS (US DOT).",
        "education": "Lonjakan aktivitas & biaya pengiriman/logistik menjadi sinyal bottleneck rantai pasok yang mendorong inflasi barang.",
    },
    {
        "series_id": "WPSFD4131",
        "name": "Core PPI (Final Demand ex Food & Energy YoY)",
        "short_name": "Core PPI YoY",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Utama",
        "units": "pc1",
        "direction": 1,
        "weight": 18,
        "scale": 0.40,
        "display_format": "pct",
        "frequency": "Bulanan",
        "target_line": 2.0,
        "description": "Inflasi produsen inti tanpa pangan & energi (BLS).",
        "education": "Core PPI menjadi indikator awal tekanan biaya produsen yang merembet ke Core CPI barang dan jasa.",
    },
    {
        "series_id": "DCOILWTICO",
        "name": "WTI Crude Oil Spot Price",
        "short_name": "WTI Crude Oil",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Utama",
        "units": "lin",
        "direction": 1,
        "weight": 14,
        "scale": 5.0,
        "display_format": "pts",
        "frequency": "Harian",
        "target_line": 75.0,
        "description": "Harga spot minyak mentah WTI harian (USD/barel, EIA/FRED).",
        "education": "Untuk analisis CPI digunakan rata-rata harga WTI di dalam bulan referensi (bukan harga spot terakhir setelah bulan berakhir).",
    },
    {
        "series_id": "DHHNGSP",
        "name": "Henry Hub Natural Gas Spot Price",
        "short_name": "Natural Gas",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Tambahan",
        "units": "lin",
        "direction": 1,
        "weight": 10,
        "scale": 0.60,
        "display_format": "pts",
        "frequency": "Harian",
        "target_line": 3.0,
        "description": "Harga spot gas alam Henry Hub harian (USD/MMBtu, EIA/FRED).",
        "education": "Mendorong komponen utilitas gas pipa rumah tangga pada Headline CPI energi.",
    },
    {
        "series_id": "CPIUFDSL",
        "name": "CPI Food (All Urban Consumers YoY)",
        "short_name": "CPI Food YoY",
        "cluster": "cpi_extra",
        "cluster_label": "CPI Tambahan",
        "units": "pc1",
        "direction": 1,
        "weight": 12,
        "scale": 0.35,
        "display_format": "pct",
        "frequency": "Bulanan",
        "target_line": 2.5,
        "description": "Inflasi komponen pangan pada CPI (BLS).",
        "education": "Terbit bersamaan dengan laporan CPI sehingga hanya periode sebelumnya yang sah dipakai sebelum rilis (LAGGED DATA).",
    },
]

FOMC_GDP_EXTRA_SERIES: List[Dict[str, Any]] = [
    {
        "series_id": "DFF",
        "name": "Federal Funds Effective Rate",
        "short_name": "Fed Funds Rate",
        "cluster": "fomc_extra",
        "cluster_label": "FOMC Policy",
        "units": "lin",
        "direction": 1,
        "weight": 20,
        "scale": 0.25,
        "display_format": "pct",
        "frequency": "Harian",
        "target_line": None,
        "description": "Suku bunga acuan efektif The Fed saat ini.",
        "education": "Suku bunga acuan resmi bank sentral AS. Perbandingan Fed Funds Rate terhadap US2Y Yield (DGS2) menunjukkan arah ekspektasi pemangkasan/kenaikan suku bunga pasar.",
    },
    {
        "series_id": "T10Y2Y",
        "name": "US Yield Curve Spread (10Y - 2Y)",
        "short_name": "10Y-2Y Spread",
        "cluster": "fomc_extra",
        "cluster_label": "FOMC Policy",
        "units": "lin",
        "direction": 1,
        "weight": 15,
        "scale": 0.20,
        "display_format": "pct_signed",
        "frequency": "Harian",
        "target_line": 0.0,
        "description": "Selisih yield US 10Y dikurangi US 2Y — indikator klasik siklus resesi & kebijakan Fed.",
        "education": "Kurva negatif (inversi) menandakan kebijakan sangat ketat; steepening cepat karena US2Y anjlok menandakan pasar mem-price-in Rate Cut agresif.",
    },
    {
        "series_id": "GDPC1",
        "name": "US Real GDP Growth (QoQ Annualized)",
        "short_name": "Real GDP QoQ",
        "cluster": "fomc_extra",
        "cluster_label": "GDP Growth",
        "units": "pca",
        "direction": 1,
        "weight": 25,
        "scale": 1.0,
        "display_format": "pct",
        "frequency": "Kuartalan",
        "target_line": 2.0,
        "description": "Pertumbuhan PDB riil AS tahunan per kuartal (resmi BEA/FRED).",
        "education": "Ukuran utama pertumbuhan ekonomi AS. GDP di atas 2.5% memberi ruang Fed tetap Hawkish; GDP di bawah 1.5% memicu kekhawatiran perlambatan (Bullish XAUUSD).",
    },
]


def _normal_cdf(x: float, mu: float, sigma: float) -> float:
    return 0.5 * (1.0 + math.erf((x - mu) / (sigma * math.sqrt(2.0))))


def _match_calendar_event(events: List[Dict[str, Any]], keywords: List[str]) -> Optional[Dict[str, Any]]:
    """
    Match calendar events strictly in keyword priority order so specific sub-indices
    (e.g., 'ism services employment') always beat broader fallbacks ('ism services pmi').
    Within the same keyword priority, prefer events that already have a valid released actual.
    """
    for k in keywords:
        kl = k.lower()
        matches = [ev for ev in events if kl in ev.get("title", "").lower()]
        if matches:
            released = [
                ev for ev in matches
                if str(ev.get("actual", "-") or "-").strip() != "-"
                and parse_calendar_number(ev.get("actual")) is not None
            ]
            return released[-1] if released else matches[-1]
    return None


def _build_strict_indicator_item(
    no: int,
    tier: str,
    name: str,
    function_desc: str,
    fred_item: Optional[Dict[str, Any]],
    cal_event: Optional[Dict[str, Any]],
    source_label: str,
    calendar_only: bool = False,
    is_inverse: bool = False,
    signal_pos_label: str = "Pro-Kuat",
    signal_neg_label: str = "Pro-Lemah",
) -> Dict[str, Any]:
    """
    Strict Valid-Only / Wait-For-Release builder:
    - If calendar_only=True: ONLY scored when calendar actual != '-' (valid release).
      Otherwise marked 'waiting' (if scheduled this week) or 'waiting_schedule' and excluded from score.
    - If FRED official series: ONLY scored when status == 'ok' with valid finite latest data.
      If calendar event for the same indicator ALSO released this week, blend live actual!
    """
    cal_note = None
    cal_released = False
    cal_scheduled_wib = None

    if cal_event:
        cal_actual = str(cal_event.get("actual", "-") or "-").strip()
        cal_fc = str(cal_event.get("forecast", "-") or "-").strip()
        cal_prev = str(cal_event.get("previous", "-") or "-").strip()
        cal_scheduled_wib = cal_event.get("wib_full", "-")
        if cal_actual != "-" and parse_calendar_number(cal_actual) is not None:
            cal_released = True
            cal_note = f"✅ Rilis Terbaru ({cal_event['wib_date']}): Actual {cal_actual} vs Forecast {cal_fc} (Prev {cal_prev})"
        else:
            cal_note = f"⏳ Menunggu Rilis: {cal_event['wib_full']} • Forecast: {cal_fc} | Prev: {cal_prev}"

    # Case 1: Calendar-only official indicator (no exact FRED series -> never fake with unrelated proxy!)
    if calendar_only:
        if cal_released and cal_event:
            tone = cal_event.get("effect_tone", "neutral")
            score = 65.0 if tone == "hawkish" else -65.0 if tone == "dovish" else 0.0
            sig = signal_from_score(score)
            return {
                "no": no,
                "tier": tier,
                "series_id": f"CAL_{no}",
                "name": name,
                "function": function_desc,
                "source": "Kalender USD Resmi",
                "release_status": "released",
                "release_badge": "RILIS TERBARU",
                "included_in_score": True,
                "is_inverse": is_inverse,
                "date": cal_event.get("wib_date", "-"),
                "actual_fmt": cal_event.get("actual", "-"),
                "previous_fmt": cal_event.get("previous", "-"),
                "delta_fmt": cal_event.get("delta", "-"),
                "trend_3p": "Rilis Live",
                "z_score": None,
                "target_line": None,
                "score": score,
                "direction_signal": signal_pos_label if score >= 12 else signal_neg_label if score <= -12 else "In-Line / Netral",
                "gold_signal": sig["gold_signal"],
                "tone": sig["tone"],
                "calendar_note": cal_note,
                "education": f"{function_desc}. Data diambil langsung dari rilis resmi Kalender USD minggu ini.",
                "history": [],
            }

        # Not released yet -> Wait for release! Exclude from score.
        is_sched = cal_event is not None
        return {
            "no": no,
            "tier": tier,
            "series_id": f"CAL_{no}",
            "name": name,
            "function": function_desc,
            "source": "Kalender USD (Menunggu Rilis)",
            "release_status": "waiting" if is_sched else "waiting_schedule",
            "release_badge": "MENUNGGU RILIS" if is_sched else "BELUM RILIS MINGGU INI",
            "included_in_score": False,
            "is_inverse": is_inverse,
            "date": cal_scheduled_wib if is_sched else "Menunggu Jadwal",
            "actual_fmt": "Menunggu",
            "previous_fmt": cal_event.get("previous", "-") if is_sched else "-",
            "delta_fmt": f"Fc: {cal_event.get('forecast', '-')}" if is_sched else "-",
            "trend_3p": "Menunggu",
            "z_score": None,
            "target_line": None,
            "score": None,
            "direction_signal": "⏳ Menunggu Rilis",
            "gold_signal": "Menunggu Data",
            "tone": "neutral",
            "calendar_note": cal_note or "⏳ Belum ada jadwal rilis di minggu ini — tidak dimasukkan ke skor agar data tetap 100% valid.",
            "education": f"{function_desc}. Sistem hanya memasukkan indikator ini ke perhitungan skor setelah angka Actual resmi dirilis.",
            "history": [],
        }

    # Case 2: Official FRED series (optionally enhanced when same-week calendar actual is released)
    fred_ok = bool(fred_item and fred_item.get("status") == "ok")
    if not fred_ok and not cal_released:
        return {
            "no": no,
            "tier": tier,
            "series_id": fred_item["series_id"] if fred_item else f"IND_{no}",
            "name": name,
            "function": function_desc,
            "source": source_label,
            "release_status": "unavailable",
            "release_badge": "BELUM TERSEDIA",
            "included_in_score": False,
            "is_inverse": is_inverse,
            "date": "-",
            "actual_fmt": "N/A",
            "previous_fmt": "-",
            "delta_fmt": "-",
            "trend_3p": "-",
            "z_score": None,
            "target_line": None,
            "score": None,
            "direction_signal": "⚠️ Data Belum Tersedia",
            "gold_signal": "Menunggu Data",
            "tone": "neutral",
            "calendar_note": cal_note or "Data resmi sedang tidak tersedia — dikecualikan dari skor.",
            "education": fred_item.get("education", function_desc) if fred_item else function_desc,
            "history": [],
        }

    score = float(fred_item["score"]) if fred_ok else 0.0
    actual_fmt = fred_item["actual_fmt"] if fred_ok else cal_event.get("actual", "-")
    prev_fmt = fred_item["previous_fmt"] if fred_ok else cal_event.get("previous", "-")
    delta_fmt = fred_item["delta_fmt"] if fred_ok else cal_event.get("delta", "-")
    date_str = fred_item["date"] if fred_ok else cal_event.get("wib_date", "-")
    release_badge = "FRED TERBARU"

    if cal_released and cal_event:
        release_badge = "RILIS LIVE + FRED"
        c_tone = cal_event.get("effect_tone", "neutral")
        if c_tone == "hawkish":
            score = round(clamp(score * 0.4 + 65.0 * 0.6, -100.0, 100.0), 1)
        elif c_tone == "dovish":
            score = round(clamp(score * 0.4 - 65.0 * 0.6, -100.0, 100.0), 1)

    sig = signal_from_score(score)
    return {
        "no": no,
        "tier": tier,
        "series_id": fred_item["series_id"] if fred_item else f"IND_{no}",
        "name": name,
        "function": function_desc,
        "source": source_label,
        "release_status": "released",
        "release_badge": release_badge,
        "included_in_score": True,
        "is_inverse": is_inverse,
        "date": date_str,
        "actual_fmt": actual_fmt,
        "previous_fmt": prev_fmt,
        "delta_fmt": delta_fmt,
        "trend_3p": fred_item.get("trend_3p", "-") if fred_ok else "Rilis Live",
        "z_score": fred_item.get("z_score") if fred_ok else None,
        "target_line": fred_item.get("target_line") if fred_ok else None,
        "score": score,
        "direction_signal": signal_pos_label if score >= 12 else signal_neg_label if score <= -12 else "Netral",
        "gold_signal": sig["gold_signal"],
        "tone": sig["tone"],
        "calendar_note": cal_note,
        "education": fred_item.get("education", function_desc) if fred_ok else function_desc,
        "history": fred_item.get("history", []) if fred_ok else [],
    }


def _avg_valid_score(items: List[Dict[str, Any]]) -> Tuple[Optional[float], int, int]:
    valid = [i["score"] for i in items if i.get("included_in_score") and i.get("score") is not None]
    waiting = sum(1 for i in items if not i.get("included_in_score"))
    if not valid:
        return (None, 0, waiting)
    return (round(sum(valid) / len(valid), 1), len(valid), waiting)


try:
    from api.reference_period.comparison import run_reference_period_comparison
    from api.reference_period.configs import (
        LOOKBACK_CANDIDATES_MONTHS,
        RELEVANCE_STATUSES,
        RELEVANCE_STATUS_DESCRIPTIONS,
        list_rules_catalog,
    )
    from api.reference_period.engine import (
        annotate_live_indicator,
        compute_cpi_base_effect,
        resolve_target_context,
        summarize_period_completeness,
    )
except ImportError:
    from reference_period.comparison import run_reference_period_comparison
    from reference_period.configs import (
        LOOKBACK_CANDIDATES_MONTHS,
        RELEVANCE_STATUSES,
        RELEVANCE_STATUS_DESCRIPTIONS,
        list_rules_catalog,
    )
    from reference_period.engine import (
        annotate_live_indicator,
        compute_cpi_base_effect,
        resolve_target_context,
        summarize_period_completeness,
    )

_FRED_MOM_CACHE: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
_CONTRIB_CACHE: Dict[str, Tuple[float, Dict[str, Dict[str, Any]]]] = {}


async def _fetch_fred_mom_history(
    client: httpx.AsyncClient,
    series_id: str,
    api_key: str,
    semaphore: asyncio.Semaphore,
    refresh: bool = False,
) -> List[Dict[str, Any]]:
    """Fetch 24 monthly MoM % observations (`units=pch`) from FRED for CPI MoM & Base Effect."""
    now_ts = time.time()
    cached = _FRED_MOM_CACHE.get(series_id)
    if not refresh and cached and (now_ts - cached[0]) < 21600.0:
        return cached[1]
    if not api_key:
        return cached[1] if cached else []
    params = {
        "series_id": series_id,
        "api_key": api_key,
        "file_type": "json",
        "sort_order": "desc",
        "limit": 24,
        "units": "pch",
    }
    try:
        async with semaphore:
            resp = await client.get(FRED_BASE_URL, params=params)
            resp.raise_for_status()
            payload = resp.json()
        rows = [
            {"date": o["date"], "reference_period": o["date"][:7], "value": round(float(o["value"]), 4)}
            for o in reversed(payload.get("observations", []))
            if _is_valid_number(o.get("value"))
        ]
        _FRED_MOM_CACHE[series_id] = (time.time(), rows)
        return rows
    except Exception:
        return cached[1] if cached else []


def _get_cached_contribution_map(target_metric: str) -> Dict[str, Dict[str, Any]]:
    """
    Non-blocking lookup of empirical Stage 2 historical indicator contributions when the
    Historical DB is already populated. Never triggers slow ingestion inside live endpoints
    and NEVER invents manual weights if no historical backtest data is available.
    """
    now_ts = time.time()
    cached = _CONTRIB_CACHE.get(target_metric)
    if cached and (now_ts - cached[0]) < 1800.0:
        return cached[1]
    try:
        db = get_historical_db()
        row = db.query_one("SELECT COUNT(*) AS c FROM economic_events WHERE target_metric = ?", (target_metric,))
        if not row or int(row.get("c") or 0) < 12:
            return {}
        report = analyze_indicator_contributions(db, target_metric=target_metric)
        if report.get("status") != "ok":
            return {}
        out = {ind["series_id"]: ind for ind in report.get("indicators", []) if ind.get("series_id")}
        _CONTRIB_CACHE[target_metric] = (now_ts, out)
        return out
    except Exception:
        return {}


@app.get("/api/nfp-predictor")
@app.get("/nfp-predictor")
async def get_nfp_predictor(
    response: Response,
    refresh: bool = Query(default=False),
    token: Optional[str] = Query(default=None),
) -> JSONResponse:
    started = time.perf_counter()
    fred_api_key = os.getenv("FRED_API_KEY", "").strip()
    effective_refresh = _can_force_refresh("nfp-predictor", refresh, token)

    core_ids = {"ICSA", "CCSA", "JTSJOL", "PAYEMS", "UMCSENT", "INDPRO"}
    core_cfgs = [c for c in FRED_SERIES_CONFIG if c["series_id"] in core_ids]
    all_needed = core_cfgs + NFP_OFFICIAL_FRED_SERIES

    timeout = httpx.Timeout(8.0, connect=4.0)
    limits = httpx.Limits(max_connections=25, max_keepalive_connections=20)
    semaphore = asyncio.Semaphore(10)

    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
        fred_tasks = [
            fetch_fred_series(client, cfg, fred_api_key, semaphore, refresh=effective_refresh)
            for cfg in all_needed
        ]
        cal_task = fetch_faireconomy_usd(client, refresh=effective_refresh)
        results = await asyncio.gather(cal_task, *fred_tasks)

    calendar_data: Dict[str, Any] = results[0]
    cal_events = calendar_data.get("events", [])
    fred_map: Dict[str, Dict[str, Any]] = {r["series_id"]: r for r in results[1:]}

    # Synthetic Conference Board ETI from 5 valid official FRED components
    eti_parts = [fred_map.get(sid) for sid in ("ICSA", "TEMPHELPS", "JTSJOL", "INDPRO", "PAYEMS")]
    eti_ok = [p for p in eti_parts if p and p["status"] == "ok"]
    eti_score = round(sum(p["score"] for p in eti_ok) / len(eti_ok), 1) if eti_ok else 0.0
    eti_synthetic = {
        "series_id": "ETI_COMP",
        "actual_fmt": f"{eti_score:+.1f} pts",
        "previous_fmt": "5 Seri Resmi",
        "delta_fmt": f"{len(eti_ok)}/5 Valid",
        "date": fred_map.get("PAYEMS", {}).get("date", "-"),
        "trend_3p": "Kuat" if eti_score >= 12 else "Lemah" if eti_score <= -12 else "Netral",
        "z_score": None,
        "target_line": 0.0,
        "score": eti_score,
        "status": "ok" if len(eti_ok) >= 3 else "error",
        "education": "Indeks gabungan tren ketenagakerjaan (Conference Board ETI) dari 5 komponen resmi FRED: Initial Claims, Temp Help, JOLTS Openings, Industrial Production, dan Payrolls.",
        "history": fred_map.get("PAYEMS", {}).get("history", []),
    }

    tier_a = [
        _build_strict_indicator_item(
            1, "utama", "ADP Non-Farm Employment Change",
            "Mengukur pertumbuhan pekerjaan sektor swasta",
            None, _match_calendar_event(cal_events, ["adp non-farm", "adp nonfarm", "adp employment"]),
            "Kalender USD Resmi", calendar_only=True, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            2, "utama", "ISM Services Employment Index",
            "Mengukur aktivitas perekrutan sektor jasa",
            None, _match_calendar_event(cal_events, ["ism services employment", "ism services pmi", "ism services"]),
            "Kalender USD Resmi", calendar_only=True, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            3, "utama", "ISM Manufacturing Employment Index",
            "Mengukur aktivitas perekrutan sektor manufaktur",
            None, _match_calendar_event(cal_events, ["ism manufacturing employment", "ism manufacturing pmi", "ism manufacturing"]),
            "Kalender USD Resmi", calendar_only=True, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            4, "utama", "Initial Jobless Claims",
            "Mengukur jumlah pengajuan tunjangan pengangguran baru",
            fred_map.get("ICSA"), _match_calendar_event(cal_events, ["unemployment claims", "jobless claims"]),
            "FRED Resmi (ICSA)", calendar_only=False, is_inverse=True,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            5, "utama", "Continuing Jobless Claims",
            "Mengukur jumlah orang yang masih menerima tunjangan pengangguran",
            fred_map.get("CCSA"), _match_calendar_event(cal_events, ["continuing claims"]),
            "FRED Resmi (CCSA)", calendar_only=False, is_inverse=True,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            6, "utama", "JOLTS Job Openings",
            "Mengukur jumlah lowongan pekerjaan terbuka AS",
            fred_map.get("JTSJOL"), _match_calendar_event(cal_events, ["jolts"]),
            "FRED Resmi (JTSJOL)", calendar_only=False, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
    ]

    tier_b = [
        _build_strict_indicator_item(
            7, "konfirmasi", "JOLTS Hires",
            "Mengukur jumlah perekrutan aktual perusahaan AS",
            fred_map.get("JTSHIL"), None,
            "FRED Resmi (JTSHIL)", calendar_only=False, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            8, "konfirmasi", "JOLTS Quits",
            "Mengukur jumlah pekerja yang mengundurkan diri sukarela",
            fred_map.get("JTSQUL"), None,
            "FRED Resmi (JTSQUL)", calendar_only=False, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            9, "konfirmasi", "Challenger Job Cuts",
            "Mengukur pengumuman rencana PHK perusahaan",
            None, _match_calendar_event(cal_events, ["challenger job cuts", "challenger"]),
            "Kalender USD Resmi", calendar_only=True, is_inverse=True,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            10, "konfirmasi", "CB Consumer Confidence – Jobs Plentiful vs Hard to Get",
            "Mengukur persepsi masyarakat terhadap ketersediaan pekerjaan",
            None, _match_calendar_event(cal_events, ["cb consumer confidence", "consumer confidence"]),
            "Kalender USD Resmi", calendar_only=True, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            11, "konfirmasi", "University of Michigan Employment Expectations",
            "Mengukur ekspektasi masyarakat mengenai pekerjaan",
            fred_map.get("UMCSENT"), _match_calendar_event(cal_events, ["uom consumer sentiment", "michigan"]),
            "FRED Resmi (UMCSENT)", calendar_only=False, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            12, "konfirmasi", "NFIB Small Business Hiring Plans",
            "Mengukur rencana perekrutan perusahaan kecil",
            None, _match_calendar_event(cal_events, ["nfib"]),
            "Kalender USD Resmi", calendar_only=True, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
    ]

    tier_c = [
        _build_strict_indicator_item(
            13, "tambahan", "Indeed Job Postings",
            "Mengukur tren lowongan pekerjaan secara mingguan/real-time",
            fred_map.get("IHLIDXUS"), None,
            "FRED Resmi (IHLIDXUS)", calendar_only=False, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            14, "tambahan", "Temporary Help Services Employment",
            "Mengukur perubahan pekerjaan tenaga sementara (indikator pelopor)",
            fred_map.get("TEMPHELPS"), None,
            "FRED Resmi (TEMPHELPS)", calendar_only=False, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            15, "tambahan", "Regional Fed Employment Indexes",
            "Mengukur kondisi ketenagakerjaan berdasarkan survei regional",
            fred_map.get("GACDFSA066MSFRBPHI"),
            _match_calendar_event(cal_events, ["empire state", "philly fed", "richmond", "dallas"]),
            "FRED Resmi (Philly Fed)", calendar_only=False, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            16, "tambahan", "Average Weekly Hours (Private)",
            "Rata-rata jam kerja mingguan pekerja swasta (terbit bersamaan NFP -> LAGGED)",
            fred_map.get("AWHAETP"), None,
            "FRED Resmi (AWHAETP)", calendar_only=False, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
        _build_strict_indicator_item(
            17, "tambahan", "ETI-Proxy (Komposit 5 Seri FRED)",
            "Proksi tren ketenagakerjaan gabungan dari 5 seri resmi FRED (bukan angka resmi Conference Board)",
            eti_synthetic, None,
            "Komposit 5 Seri FRED", calendar_only=False, is_inverse=False,
            signal_pos_label="Pro-NFP Kuat", signal_neg_label="Pro-NFP Lemah",
        ),
    ]

    # Economic Reference Period Engine annotation for NFP (survey week of 12th, same-period priority, lagged JOLTS)
    nfp_cal_target = _match_calendar_event(cal_events, ["non-farm employment change", "non-farm payrolls", "nonfarm payrolls"])
    nfp_target_ctx = resolve_target_context("NFP", cal_event=nfp_cal_target)
    nfp_contrib_map = _get_cached_contribution_map("PAYEMS_MOM")
    nfp_cal_matches = {
        "ADP": _match_calendar_event(cal_events, ["adp non-farm", "adp nonfarm", "adp employment"]),
        "ISM_SRV_EMP": _match_calendar_event(cal_events, ["ism services employment", "ism services pmi", "ism services"]),
        "ISM_MFG_EMP": _match_calendar_event(cal_events, ["ism manufacturing employment", "ism manufacturing pmi", "ism manufacturing"]),
        "ICSA": _match_calendar_event(cal_events, ["unemployment claims", "jobless claims"]),
        "CCSA": _match_calendar_event(cal_events, ["continuing claims"]),
        "JTSJOL": _match_calendar_event(cal_events, ["jolts"]),
        "CHALLENGER": _match_calendar_event(cal_events, ["challenger job cuts", "challenger"]),
        "CB_CONF": _match_calendar_event(cal_events, ["cb consumer confidence", "consumer confidence"]),
        "UMCSENT": _match_calendar_event(cal_events, ["uom consumer sentiment", "michigan"]),
        "NFIB": _match_calendar_event(cal_events, ["nfib"]),
        "PHILLY": _match_calendar_event(cal_events, ["empire state", "philly fed", "richmond", "dallas"]),
    }
    nfp_key_map = [
        (tier_a[0], "ADP", None),
        (tier_a[1], "ISM_SRV_EMP", None),
        (tier_a[2], "ISM_MFG_EMP", None),
        (tier_a[3], "ICSA", fred_map.get("ICSA")),
        (tier_a[4], "CCSA", fred_map.get("CCSA")),
        (tier_a[5], "JTSJOL", fred_map.get("JTSJOL")),
        (tier_b[0], "JTSHIL", fred_map.get("JTSHIL")),
        (tier_b[1], "JTSQUL", fred_map.get("JTSQUL")),
        (tier_b[2], "CHALLENGER", None),
        (tier_b[3], "CB_CONF", None),
        (tier_b[4], "UMCSENT", fred_map.get("UMCSENT")),
        (tier_b[5], "NFIB", None),
        (tier_c[0], "IHLIDXUS", fred_map.get("IHLIDXUS")),
        (tier_c[1], "TEMPHELPS", fred_map.get("TEMPHELPS")),
        (tier_c[2], "PHILLY", fred_map.get("GACDFSA066MSFRBPHI")),
        (tier_c[3], "AWHAETP", fred_map.get("AWHAETP")),
        (tier_c[4], "HIST_NFP", eti_synthetic),
    ]
    for it, ikey, f_obj in nfp_key_map:
        sid = it.get("series_id")
        annotate_live_indicator(
            it, "NFP", ikey, nfp_target_ctx,
            fred_item=f_obj, cal_event=nfp_cal_matches.get(ikey),
            historical_contribution=nfp_contrib_map.get(sid),
        )

    sa, valid_a, wait_a = _avg_valid_score(tier_a)
    sb, valid_b, wait_b = _avg_valid_score(tier_b)
    sc, valid_c, wait_c = _avg_valid_score(tier_c)

    tier_pairs = [(sa, 0.55), (sb, 0.30), (sc, 0.15)]
    active_w = sum(w for s, w in tier_pairs if s is not None)
    nfp_composite = round(
        clamp(sum(s * w for s, w in tier_pairs if s is not None) / active_w, -100.0, 100.0), 1
    ) if active_w > 0 else 0.0

    all_16 = tier_a + tier_b + tier_c
    nfp_ref_summary = summarize_period_completeness(all_16, nfp_target_ctx)
    valid_items = [i for i in all_16 if i["included_in_score"] and i["score"] is not None]
    waiting_count = len(all_16) - len(valid_items)
    strong_cnt = sum(1 for i in valid_items if i["score"] >= 12)
    weak_cnt = sum(1 for i in valid_items if i["score"] <= -12)
    neutral_cnt = len(valid_items) - strong_cnt - weak_cnt

    payems = fred_map.get("PAYEMS")
    base_nfp_k: Optional[float] = None
    latest_nfp_k: Optional[float] = None
    if payems and payems.get("status") == "ok" and payems.get("history"):
        hist_vals = [h["value"] for h in payems["history"]]
        latest_nfp_k = hist_vals[-1]
        recent3 = hist_vals[-3:] if len(hist_vals) >= 3 else hist_vals
        base_nfp_k = sum(recent3) / len(recent3)

    data_incomplete = (base_nfp_k is None) or (len(valid_items) < 3)
    buckets: List[Dict[str, Any]] = []
    most_likely: Optional[Dict[str, Any]] = None
    est_nfp_k: Optional[int] = None
    confidence_band = "Data Tidak Lengkap"

    if not data_incomplete and base_nfp_k is not None:
        est_f = round(base_nfp_k + (nfp_composite * 0.90), 0)
        est_nfp_k = int(est_f)
        est_low_k = int(round(est_f - 45.0, 0))
        est_high_k = int(round(est_f + 45.0, 0))
        confidence_band = f"{est_low_k}K – {est_high_k}K"
        sigma = 65.0  # Wider sigma reflecting historical NFP surprise + revision variance

        p_under_50 = _normal_cdf(50.0, est_f, sigma)
        p_50_100 = _normal_cdf(100.0, est_f, sigma) - p_under_50
        p_100_150 = _normal_cdf(150.0, est_f, sigma) - _normal_cdf(100.0, est_f, sigma)
        p_over_150 = 1.0 - _normal_cdf(150.0, est_f, sigma)

        buckets = [
            {
                "key": "under_50k", "label": "Di bawah 50K", "range": "< 50K",
                "probability_pct": round(p_under_50 * 100.0, 1),
                "regime": "Sangat Lemah / Resesi Ringan",
                "xauusd_impact": "STRONG BULLISH XAUUSD", "dxy_impact": "STRONG BEARISH DXY",
                "tone": "dovish_strong",
            },
            {
                "key": "50k_100k", "label": "50K – 100K", "range": "50K – 100K",
                "probability_pct": round(p_50_100 * 100.0, 1),
                "regime": "Melambat / Pendinginan Kerja",
                "xauusd_impact": "BULLISH XAUUSD", "dxy_impact": "BEARISH DXY",
                "tone": "dovish",
            },
            {
                "key": "100k_150k", "label": "100K – 150K", "range": "100K – 150K",
                "probability_pct": round(p_100_150 * 100.0, 1),
                "regime": "Moderat / Dekat Konsensus",
                "xauusd_impact": "NETRAL / TWO-WAY", "dxy_impact": "NETRAL / KONSOLIDASI",
                "tone": "neutral",
            },
            {
                "key": "over_150k", "label": "Di atas 150K", "range": "> 150K",
                "probability_pct": round(p_over_150 * 100.0, 1),
                "regime": "Kuat / Pasar Kerja Ketat",
                "xauusd_impact": "BEARISH XAUUSD", "dxy_impact": "BULLISH DXY",
                "tone": "hawkish",
            },
        ]
        most_likely = max(buckets, key=lambda b: b["probability_pct"])
        summary_text = (
            f"Estimasi model memakai {len(valid_items)}/{len(all_16)} data resmi valid ({waiting_count} menunggu rilis) untuk periode referensi {nfp_target_ctx['reference_period']}. "
            f"Skor NFP {nfp_composite:+.1f} + baseline 3M ({base_nfp_k:.0f}K) → kisaran {confidence_band} (titik tengah ~{est_nfp_k}K, σ=65K). "
            f"Zona kecenderungan tertinggi: {most_likely['label']} ({most_likely['probability_pct']}%) → {most_likely['xauusd_impact']}."
        )
    else:
        summary_text = (
            "⚠️ Data resmi tidak lengkap (baseline PAYEMS atau indikator inti FRED belum termuat). "
            "Estimasi rentang NFP ditunda agar tidak menampilkan angka fallback."
        )

    elapsed_ms = round((time.perf_counter() - started) * 1000)
    payload = {
        "meta": {
            "total_indicators": len(all_16),
            "valid_released_count": len(valid_items),
            "waiting_release_count": waiting_count,
            "elapsed_ms": elapsed_ms,
            "latest_official_nfp_k": round(latest_nfp_k, 0) if latest_nfp_k is not None else None,
            "baseline_3m_avg_k": round(base_nfp_k, 1) if base_nfp_k is not None else None,
            "fcs_status": calendar_data.get("fcs_status", "unconfigured"),
            "refresh_forced": effective_refresh,
        },
        "reference_period_engine": nfp_ref_summary,
        "estimate": {
            "data_incomplete": data_incomplete,
            "nfp_composite_score": nfp_composite,
            "point_estimate_k": est_nfp_k,
            "confidence_band": confidence_band,
            "most_likely_bucket": most_likely,
            "buckets": buckets,
            "counts": {
                "strong": strong_cnt,
                "neutral": neutral_cnt,
                "weak": weak_cnt,
                "waiting": waiting_count,
            },
            "summary": summary_text,
        },
        "tiers": {
            "utama": {
                "title": "A. Indikator Utama (Wajib Dipantau)",
                "weight_pct": 55, "score": sa if sa is not None else 0.0,
                "valid_count": valid_a, "waiting_count": wait_a, "items": tier_a,
            },
            "konfirmasi": {
                "title": "B. Indikator Konfirmasi (Pendukung)",
                "weight_pct": 30, "score": sb if sb is not None else 0.0,
                "valid_count": valid_b, "waiting_count": wait_b, "items": tier_b,
            },
            "tambahan": {
                "title": "C. Indikator Tambahan (Pelopor & Tren)",
                "weight_pct": 15, "score": sc if sc is not None else 0.0,
                "valid_count": valid_c, "waiting_count": wait_c, "items": tier_c,
            },
        },
    }

    return JSONResponse(content=payload, headers=_build_cache_headers(refresh))


@app.get("/api/cpi-predictor")
@app.get("/cpi-predictor")
async def get_cpi_predictor(
    response: Response,
    refresh: bool = Query(default=False),
    token: Optional[str] = Query(default=None),
) -> JSONResponse:
    started = time.perf_counter()
    fred_api_key = os.getenv("FRED_API_KEY", "").strip()
    effective_refresh = _can_force_refresh("cpi-predictor", refresh, token)

    core_ids = {"WPSFD49207", "CES0500000003", "CPIAUCSL", "CPILFESL", "T5YIE"}
    core_cfgs = [c for c in FRED_SERIES_CONFIG if c["series_id"] in core_ids]
    all_needed = core_cfgs + CPI_OFFICIAL_FRED_SERIES

    timeout = httpx.Timeout(8.0, connect=4.0)
    limits = httpx.Limits(max_connections=25, max_keepalive_connections=20)
    semaphore = asyncio.Semaphore(10)

    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
        fred_tasks = [
            fetch_fred_series(client, cfg, fred_api_key, semaphore, refresh=effective_refresh)
            for cfg in all_needed
        ]
        cal_task = fetch_faireconomy_usd(client, refresh=effective_refresh)
        mom_hl_task = _fetch_fred_mom_history(client, "CPIAUCSL", fred_api_key, semaphore, refresh=effective_refresh)
        mom_core_task = _fetch_fred_mom_history(client, "CPILFESL", fred_api_key, semaphore, refresh=effective_refresh)
        results = await asyncio.gather(cal_task, mom_hl_task, mom_core_task, *fred_tasks)

    calendar_data: Dict[str, Any] = results[0]
    cpi_mom_hist: List[Dict[str, Any]] = results[1]
    core_cpi_mom_hist: List[Dict[str, Any]] = results[2]
    cal_events = calendar_data.get("events", [])
    fred_map: Dict[str, Dict[str, Any]] = {r["series_id"]: r for r in results[3:]}

    tier_a = [
        _build_strict_indicator_item(
            1, "utama", "PPI (Producer Price Index)",
            "Mengukur perubahan harga di tingkat produsen",
            fred_map.get("WPSFD49207"), _match_calendar_event(cal_events, ["ppi y/y", "ppi m/m", "ppi"]),
            "FRED Resmi (WPSFD49207)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            2, "utama", "Core PPI (Ex Food & Energy)",
            "Mengukur tekanan harga produsen inti (pass-through ke Core CPI)",
            fred_map.get("WPSFD4131"), _match_calendar_event(cal_events, ["core ppi"]),
            "FRED Resmi (WPSFD4131)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            3, "utama", "Import Price Index",
            "Mengukur perubahan harga barang impor",
            fred_map.get("IR"), _match_calendar_event(cal_events, ["import prices", "import price"]),
            "FRED Resmi (IR)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            4, "utama", "ISM Manufacturing Prices Paid",
            "Mengukur tekanan harga bahan baku manufaktur",
            None, _match_calendar_event(cal_events, ["ism manufacturing prices paid", "ism manufacturing prices"]),
            "Kalender USD Resmi", calendar_only=True, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            5, "utama", "ISM Services Prices Paid",
            "Mengukur tekanan harga sektor jasa",
            None, _match_calendar_event(cal_events, ["ism services prices paid", "ism services prices"]),
            "Kalender USD Resmi", calendar_only=True, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            6, "utama", "Average Hourly Earnings (Wage Growth)",
            "Mengukur pertumbuhan upah pekerja",
            fred_map.get("CES0500000003"), _match_calendar_event(cal_events, ["average hourly earnings"]),
            "FRED Resmi (CES0500000003)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            7, "utama", "Employment Cost Index (ECI)",
            "Mengukur biaya tenaga kerja resmi perusahaan AS",
            fred_map.get("ECIWAG"), _match_calendar_event(cal_events, ["employment cost index"]),
            "FRED Resmi (ECIWAG)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            8, "utama", "Gasoline Prices (Rata-Rata Bulan Referensi)",
            "Harga bensin ritel AS dalam bulan referensi (komponen energi Headline CPI)",
            fred_map.get("GASREGW"), None,
            "FRED Resmi (GASREGW)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            9, "utama", "WTI Crude Oil (Rata-Rata Bulan Referensi)",
            "Harga minyak mentah WTI rata-rata dalam bulan referensi",
            fred_map.get("DCOILWTICO"), _match_calendar_event(cal_events, ["crude oil inventories"]),
            "FRED Resmi (DCOILWTICO)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
    ]

    tier_b = [
        _build_strict_indicator_item(
            10, "tambahan", "Natural Gas Prices (Henry Hub)",
            "Harga gas alam bulan referensi (komponen utilitas energi CPI)",
            fred_map.get("DHHNGSP"), None,
            "FRED Resmi (DHHNGSP)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            11, "tambahan", "Food Prices (CPI Food YoY)",
            "Tekanan inflasi pangan (terbit bersama CPI -> LAGGED DATA)",
            fred_map.get("CPIUFDSL"), None,
            "FRED Resmi (CPIUFDSL)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            12, "tambahan", "NY Fed / Cleveland 1Y Inflation Expectations",
            "Ekspektasi inflasi 1 tahun model Fed",
            fred_map.get("EXPINF1YR"), None,
            "FRED Resmi (EXPINF1YR)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            13, "tambahan", "Michigan Inflation Expectations",
            "Ekspektasi inflasi konsumen (University of Michigan)",
            fred_map.get("MICH"), _match_calendar_event(cal_events, ["uom inflation expectations"]),
            "FRED Resmi (MICH)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            14, "tambahan", "5Y Breakeven Inflation Expectations",
            "Ekspektasi inflasi pasar obligasi rata-rata bulan referensi",
            fred_map.get("T5YIE"), None,
            "FRED Resmi (T5YIE)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            15, "tambahan", "Rental Inflation (CPI Primary Rent YoY)",
            "Inflasi sewa tempat tinggal utama (terbit bersama CPI -> LAGGED)",
            fred_map.get("CUSR0000SEHA"), None,
            "FRED Resmi (CUSR0000SEHA)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            16, "tambahan", "Shelter Inflation (Owners' Equivalent Rent YoY)",
            "Tekanan shelter/OER inti CPI (terbit bersama CPI -> LAGGED)",
            fred_map.get("CUSR0000SEHC"), None,
            "FRED Resmi (CUSR0000SEHC)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            17, "tambahan", "Commodity Prices (Global Index YoY)",
            "Mengukur perubahan harga komoditas global",
            fred_map.get("PALLFNFINDEXM"), None,
            "FRED Resmi (PALLFNFINDEXM)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
        _build_strict_indicator_item(
            18, "tambahan", "Shipping / Freight Costs",
            "Mengukur biaya & tekanan pengiriman barang logistik",
            fred_map.get("TSIFRGHT"), None,
            "FRED Resmi (TSIFRGHT)", calendar_only=False, is_inverse=False,
            signal_pos_label="Inflasi Panas (Hawkish)", signal_neg_label="Disinflasi (Dovish)",
        ),
    ]

    # Economic Reference Period Engine annotation for CPI
    cpi_cal_target = _match_calendar_event(cal_events, ["cpi y/y", "cpi m/m", "core cpi m/m", "core cpi y/y"])
    cpi_target_ctx = resolve_target_context("CPI_YOY", cal_event=cpi_cal_target)
    cpi_contrib_map = _get_cached_contribution_map("CPI_YOY")
    cpi_cal_matches = {
        "PPI_YOY": _match_calendar_event(cal_events, ["ppi y/y", "ppi m/m", "ppi"]),
        "CORE_PPI_YOY": _match_calendar_event(cal_events, ["core ppi"]),
        "IMPORT_YOY": _match_calendar_event(cal_events, ["import prices", "import price"]),
        "ISM_MFG_PRICES": _match_calendar_event(cal_events, ["ism manufacturing prices paid", "ism manufacturing prices"]),
        "ISM_SRV_PRICES": _match_calendar_event(cal_events, ["ism services prices paid", "ism services prices"]),
        "AHE": _match_calendar_event(cal_events, ["average hourly earnings"]),
        "ECI": _match_calendar_event(cal_events, ["employment cost index"]),
        "WTI": _match_calendar_event(cal_events, ["crude oil inventories"]),
        "MICH": _match_calendar_event(cal_events, ["uom inflation expectations"]),
    }
    cpi_key_map = [
        (tier_a[0], "PPI_YOY", fred_map.get("WPSFD49207")),
        (tier_a[1], "CORE_PPI_YOY", fred_map.get("WPSFD4131")),
        (tier_a[2], "IMPORT_YOY", fred_map.get("IR")),
        (tier_a[3], "ISM_MFG_PRICES", None),
        (tier_a[4], "ISM_SRV_PRICES", None),
        (tier_a[5], "AHE", fred_map.get("CES0500000003")),
        (tier_a[6], "ECI", fred_map.get("ECIWAG")),
        (tier_a[7], "GASOLINE", fred_map.get("GASREGW")),
        (tier_a[8], "WTI", fred_map.get("DCOILWTICO")),
        (tier_b[0], "NATGAS", fred_map.get("DHHNGSP")),
        (tier_b[1], "FOOD", fred_map.get("CPIUFDSL")),
        (tier_b[2], "EXPINF1YR", fred_map.get("EXPINF1YR")),
        (tier_b[3], "MICH", fred_map.get("MICH")),
        (tier_b[4], "T5YIE", fred_map.get("T5YIE")),
        (tier_b[5], "RENT", fred_map.get("CUSR0000SEHA")),
        (tier_b[6], "OER", fred_map.get("CUSR0000SEHC")),
        (tier_b[7], "COMMODITY", fred_map.get("PALLFNFINDEXM")),
        (tier_b[8], "COMMODITY", fred_map.get("TSIFRGHT")),
    ]
    for it, ikey, f_obj in cpi_key_map:
        sid = it.get("series_id")
        annotate_live_indicator(
            it, "CPI_YOY", ikey, cpi_target_ctx,
            fred_item=f_obj, cal_event=cpi_cal_matches.get(ikey),
            historical_contribution=cpi_contrib_map.get(sid),
        )

    sa, valid_a, wait_a = _avg_valid_score(tier_a)
    sb, valid_b, wait_b = _avg_valid_score(tier_b)

    tier_pairs = [(sa, 0.65), (sb, 0.35)]
    active_w = sum(w for s, w in tier_pairs if s is not None)
    cpi_composite = round(
        clamp(sum(s * w for s, w in tier_pairs if s is not None) / active_w, -100.0, 100.0), 1
    ) if active_w > 0 else 0.0

    all_14 = tier_a + tier_b
    cpi_ref_summary = summarize_period_completeness(all_14, cpi_target_ctx)
    valid_items = [i for i in all_14 if i["included_in_score"] and i["score"] is not None]
    waiting_count = len(all_14) - len(valid_items)
    hot_cnt = sum(1 for i in valid_items if i["score"] >= 12)
    cool_cnt = sum(1 for i in valid_items if i["score"] <= -12)
    neutral_cnt = len(valid_items) - hot_cnt - cool_cnt

    # Baseline from latest official Headline CPI YoY (CPIAUCSL) — NO silent 2.7% fallback!
    cpi_series = fred_map.get("CPIAUCSL")
    core_cpi_series = fred_map.get("CPILFESL")
    base_cpi: Optional[float] = None
    if cpi_series and cpi_series.get("status") == "ok" and cpi_series.get("actual") is not None:
        base_cpi = float(cpi_series["actual"])
    base_core_cpi: Optional[float] = None
    if core_cpi_series and core_cpi_series.get("status") == "ok" and core_cpi_series.get("actual") is not None:
        base_core_cpi = float(core_cpi_series["actual"])

    # Compute CPI Base Effect for both Headline YoY and Core YoY
    headline_base_effect = compute_cpi_base_effect(
        cpi_mom_hist, cpi_target_ctx["reference_period"], latest_yoy_pct=base_cpi, label="Headline CPI YoY"
    )
    core_base_effect = compute_cpi_base_effect(
        core_cpi_mom_hist, cpi_target_ctx["reference_period"], latest_yoy_pct=base_core_cpi, label="Core CPI YoY"
    )
    latest_hl_mom = cpi_mom_hist[-1]["value"] if cpi_mom_hist else None
    latest_hl_mom_period = cpi_mom_hist[-1]["reference_period"] if cpi_mom_hist else "-"
    latest_core_mom = core_cpi_mom_hist[-1]["value"] if core_cpi_mom_hist else None
    latest_core_mom_period = core_cpi_mom_hist[-1]["reference_period"] if core_cpi_mom_hist else "-"

    cpi_models = {
        "target_reference_period": cpi_target_ctx["reference_period"],
        "target_release_date": cpi_target_ctx["release_date"],
        "lookback_candidates_months": LOOKBACK_CANDIDATES_MONTHS,
        "headline_mom": {
            "model_id": "CPI_MOM",
            "title": "Headline CPI MoM (SA)",
            "basis": "Perubahan indeks CPI-U seasonally adjusted bulan referensi vs bulan sebelumnya.",
            "latest_official_pct": round(latest_hl_mom, 2) if latest_hl_mom is not None else None,
            "latest_period": latest_hl_mom_period,
            "recent_3m_avg_pct": headline_base_effect.get("recent_3m_avg_mom_pct"),
            "key_drivers": ["Gasoline & WTI Crude Oil (rata-rata bulan referensi)", "Natural Gas", "PPI & Import Prices", "ISM Prices Paid"],
        },
        "headline_yoy": {
            "model_id": "CPI_YOY",
            "title": "Headline CPI YoY",
            "basis": "Perubahan indeks CPI-U terhadap bulan yang sama tahun sebelumnya + analisis Base Effect (t-12).",
            "latest_official_pct": round(base_cpi, 2) if base_cpi is not None else None,
            "latest_period": str(cpi_series.get("date", "-"))[:7] if cpi_series else "-",
            "base_effect": headline_base_effect,
            "key_drivers": ["Base Effect MoM t-12", "Shelter/Rent/OER", "Energi & Pangan", "Ekspektasi Inflasi"],
        },
        "core_mom": {
            "model_id": "CORE_CPI_MOM",
            "title": "Core CPI MoM (SA)",
            "basis": "Perubahan indeks Core CPI (ex food & energy) seasonally adjusted vs bulan sebelumnya.",
            "latest_official_pct": round(latest_core_mom, 2) if latest_core_mom is not None else None,
            "latest_period": latest_core_mom_period,
            "recent_3m_avg_pct": core_base_effect.get("recent_3m_avg_mom_pct"),
            "key_drivers": ["Core PPI", "ISM Services Prices Paid", "Average Hourly Earnings & ECI", "Shelter & OER"],
        },
        "core_yoy": {
            "model_id": "CORE_CPI_YOY",
            "title": "Core CPI YoY",
            "basis": "Perubahan indeks Core CPI terhadap bulan yang sama tahun sebelumnya + analisis Base Effect Core (t-12).",
            "latest_official_pct": round(base_core_cpi, 2) if base_core_cpi is not None else None,
            "latest_period": str(core_cpi_series.get("date", "-"))[:7] if core_cpi_series else "-",
            "base_effect": core_base_effect,
            "key_drivers": ["Base Effect Core MoM t-12", "Rent & OER (lag struktural)", "Upah (AHE & ECI)", "Core PPI"],
        },
    }

    data_incomplete = (base_cpi is None) or (len(valid_items) < 3)
    buckets: List[Dict[str, Any]] = []
    most_likely: Optional[Dict[str, Any]] = None
    est_cpi: Optional[float] = None
    confidence_band = "Data Tidak Lengkap"

    if not data_incomplete and base_cpi is not None:
        est_cpi = round(base_cpi + (cpi_composite * 0.0045), 2)
        est_low = round(est_cpi - 0.20, 2)
        est_high = round(est_cpi + 0.20, 2)
        confidence_band = f"{est_low:.2f}% – {est_high:.2f}%"
        sigma = 0.30

        # Dynamic buckets centered around current official CPI YoY (stays relevant in any inflation regime)
        center = round(base_cpi, 1)
        b_low = round(center - 0.4, 1)
        b_high = round(center + 0.4, 1)

        p_1 = _normal_cdf(b_low, est_cpi, sigma)
        p_2 = _normal_cdf(center, est_cpi, sigma) - p_1
        p_3 = _normal_cdf(b_high, est_cpi, sigma) - _normal_cdf(center, est_cpi, sigma)
        p_4 = 1.0 - _normal_cdf(b_high, est_cpi, sigma)

        buckets = [
            {
                "key": "cpi_low", "label": f"Di bawah {b_low:.1f}%", "range": f"< {b_low:.1f}% YoY",
                "probability_pct": round(p_1 * 100.0, 1),
                "regime": "Disinflasi Kuat (Di Bawah Tren)",
                "xauusd_impact": "STRONG BULLISH XAUUSD", "dxy_impact": "STRONG BEARISH DXY",
                "tone": "dovish_strong",
            },
            {
                "key": "cpi_cool", "label": f"{b_low:.1f}% – {center:.1f}%", "range": f"{b_low:.1f}% – {center:.1f}% YoY",
                "probability_pct": round(p_2 * 100.0, 1),
                "regime": "Inflasi Melandai",
                "xauusd_impact": "BULLISH XAUUSD", "dxy_impact": "BEARISH DXY",
                "tone": "dovish",
            },
            {
                "key": "cpi_sticky", "label": f"{center:.1f}% – {b_high:.1f}%", "range": f"{center:.1f}% – {b_high:.1f}% YoY",
                "probability_pct": round(p_3 * 100.0, 1),
                "regime": "Inflasi Sticky / Bertahan",
                "xauusd_impact": "BEARISH XAUUSD", "dxy_impact": "BULLISH DXY",
                "tone": "hawkish",
            },
            {
                "key": "cpi_hot", "label": f"Di atas {b_high:.1f}%", "range": f"> {b_high:.1f}% YoY",
                "probability_pct": round(p_4 * 100.0, 1),
                "regime": "Inflasi Panas (Higher-for-Longer)",
                "xauusd_impact": "STRONG BEARISH XAUUSD", "dxy_impact": "STRONG BULLISH DXY",
                "tone": "hawkish_strong",
            },
        ]
        most_likely = max(buckets, key=lambda b: b["probability_pct"])
        summary_text = (
            f"Estimasi model memakai {len(valid_items)}/{len(all_14)} data resmi valid ({waiting_count} menunggu rilis) untuk periode referensi {cpi_target_ctx['reference_period']}. "
            f"Skor tekanan inflasi {cpi_composite:+.1f} + CPI terakhir ({base_cpi:.2f}% YoY) → kisaran {confidence_band} (titik tengah ~{est_cpi:.2f}%). "
            f"Zona kecenderungan tertinggi: {most_likely['label']} ({most_likely['probability_pct']}%) → {most_likely['xauusd_impact']}."
        )
    else:
        summary_text = (
            "⚠️ Data resmi tidak lengkap (baseline CPIAUCSL atau indikator inti FRED belum termuat). "
            "Estimasi rentang CPI ditunda agar tidak menampilkan angka fallback."
        )

    elapsed_ms = round((time.perf_counter() - started) * 1000)
    payload = {
        "meta": {
            "total_indicators": len(all_14),
            "valid_released_count": len(valid_items),
            "waiting_release_count": waiting_count,
            "elapsed_ms": elapsed_ms,
            "latest_official_cpi_yoy": round(base_cpi, 2) if base_cpi is not None else None,
            "latest_official_core_cpi_yoy": round(base_core_cpi, 2) if base_core_cpi is not None else None,
            "fcs_status": calendar_data.get("fcs_status", "unconfigured"),
            "refresh_forced": effective_refresh,
        },
        "reference_period_engine": cpi_ref_summary,
        "cpi_models": cpi_models,
        "estimate": {
            "data_incomplete": data_incomplete,
            "cpi_composite_score": cpi_composite,
            "point_estimate_pct": est_cpi,
            "confidence_band": confidence_band,
            "most_likely_bucket": most_likely,
            "buckets": buckets,
            "counts": {
                "hot": hot_cnt,
                "neutral": neutral_cnt,
                "cool": cool_cnt,
                "waiting": waiting_count,
            },
            "summary": summary_text,
        },
        "tiers": {
            "utama": {
                "title": "A. Indikator Utama CPI (Wajib Dipantau)",
                "weight_pct": 65, "score": sa if sa is not None else 0.0,
                "valid_count": valid_a, "waiting_count": wait_a, "items": tier_a,
            },
            "tambahan": {
                "title": "B. Indikator Tambahan & Konfirmasi CPI",
                "weight_pct": 35, "score": sb if sb is not None else 0.0,
                "valid_count": valid_b, "waiting_count": wait_b, "items": tier_b,
            },
        },
    }

    return JSONResponse(content=payload, headers=_build_cache_headers(refresh))


@app.get("/api/fomc-gdp-predictor")
@app.get("/fomc-gdp-predictor")
async def get_fomc_gdp_predictor(
    response: Response,
    refresh: bool = Query(default=False),
    token: Optional[str] = Query(default=None),
) -> JSONResponse:
    started = time.perf_counter()
    fred_api_key = os.getenv("FRED_API_KEY", "").strip()
    effective_refresh = _can_force_refresh("fomc-gdp-predictor", refresh, token)

    core_ids = {"PCEPILFE", "DGS2", "DFII10", "UNRATE", "RSAFS", "INDPRO", "DGORDER", "UMCSENT"}
    core_cfgs = [c for c in FRED_SERIES_CONFIG if c["series_id"] in core_ids]
    all_needed = core_cfgs + FOMC_GDP_EXTRA_SERIES

    timeout = httpx.Timeout(8.0, connect=4.0)
    limits = httpx.Limits(max_connections=25, max_keepalive_connections=20)
    semaphore = asyncio.Semaphore(10)

    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
        fred_tasks = [
            fetch_fred_series(client, cfg, fred_api_key, semaphore, refresh=effective_refresh)
            for cfg in all_needed
        ]
        cal_task = fetch_faireconomy_usd(client, refresh=effective_refresh)
        results = await asyncio.gather(cal_task, *fred_tasks)

    calendar_data: Dict[str, Any] = results[0]
    cal_events = calendar_data.get("events", [])
    fred_map: Dict[str, Dict[str, Any]] = {r["series_id"]: r for r in results[1:]}

    fomc_items = [
        _build_strict_indicator_item(1, "fomc", "Core PCE Price Index (YoY)", "Indikator inflasi resmi acuan FOMC (Target 2.0%)", fred_map.get("PCEPILFE"), _match_calendar_event(cal_events, ["core pce"]), "FRED Resmi (PCEPILFE)", False, False, "Pro-Hawkish / Hold", "Pro-Rate Cut"),
        _build_strict_indicator_item(2, "fomc", "US 2-Year Treasury Yield", "Cerminan langsung ekspektasi suku bunga FOMC pasar obligasi", fred_map.get("DGS2"), None, "FRED Resmi (DGS2)", False, False, "Pro-Hawkish / Hold", "Pro-Rate Cut"),
        _build_strict_indicator_item(3, "fomc", "Federal Funds Effective Rate", "Suku bunga acuan The Fed aktif saat ini", fred_map.get("DFF"), _match_calendar_event(cal_events, ["federal funds rate", "fomc"]), "FRED Resmi (DFF)", False, False, "Ketat / Tinggi", "Longgar / Turun"),
        _build_strict_indicator_item(4, "fomc", "US 10Y Real Yield (TIPS)", "Imbal hasil riil obligasi AS — penentu utama XAUUSD", fred_map.get("DFII10"), None, "FRED Resmi (DFII10)", False, False, "Pro-Hawkish / Tekan Gold", "Pro-Dovish / Dukung Gold"),
        _build_strict_indicator_item(5, "fomc", "Unemployment Rate", "Mandat ganda The Fed (Maximum Employment)", fred_map.get("UNRATE"), _match_calendar_event(cal_events, ["unemployment rate"]), "FRED Resmi (UNRATE)", False, True, "Pasar Kerja Ketat", "Pro-Rate Cut"),
        _build_strict_indicator_item(6, "fomc", "US Yield Curve (10Y - 2Y)", "Detektor siklus pelonggaran / pengetatan moneter", fred_map.get("T10Y2Y"), None, "FRED Resmi (T10Y2Y)", False, False, "Normalisasi / Kuat", "Inversi / Ketat"),
    ]

    gdp_items = [
        _build_strict_indicator_item(1, "gdp", "US Real GDP Growth (QoQ Ann.)", "Pertumbuhan ekonomi riil AS resmi kuartal terakhir", fred_map.get("GDPC1"), _match_calendar_event(cal_events, ["gdp"]), "FRED Resmi (GDPC1)", False, False, "Ekspansi Kuat", "Perlambatan GDP"),
        _build_strict_indicator_item(2, "gdp", "Retail Sales (MoM)", "Belanja konsumen (~68% komponen GDP AS)", fred_map.get("RSAFS"), _match_calendar_event(cal_events, ["retail sales"]), "FRED Resmi (RSAFS)", False, False, "Konsumsi Kuat", "Konsumsi Lemah"),
        _build_strict_indicator_item(3, "gdp", "Industrial Production (MoM)", "Output riil sektor manufaktur & industri AS", fred_map.get("INDPRO"), _match_calendar_event(cal_events, ["industrial production"]), "FRED Resmi (INDPRO)", False, False, "Produksi Naik", "Produksi Turun"),
        _build_strict_indicator_item(4, "gdp", "Durable Goods Orders (MoM)", "Belanja modal (Capex) perusahaan AS", fred_map.get("DGORDER"), _match_calendar_event(cal_events, ["durable goods"]), "FRED Resmi (DGORDER)", False, False, "Capex Kuat", "Capex Lemah"),
        _build_strict_indicator_item(5, "gdp", "UoM Consumer Sentiment", "Kepercayaan & ekspektasi belanja rumah tangga AS", fred_map.get("UMCSENT"), _match_calendar_event(cal_events, ["uom consumer sentiment", "michigan consumer sentiment"]), "FRED Resmi (UMCSENT)", False, False, "Sentimen Kuat", "Sentimen Lemah"),
    ]

    fomc_target_ctx = resolve_target_context("FOMC_RATE", cal_event=_match_calendar_event(cal_events, ["federal funds rate", "fomc statement"]))
    gdp_target_ctx = resolve_target_context("GDP_QOQ", cal_event=_match_calendar_event(cal_events, ["advance gdp", "prelim gdp", "final gdp", "gdp q/q"]))
    fomc_contrib_map = _get_cached_contribution_map("DFF_RATE")
    gdp_contrib_map = _get_cached_contribution_map("GDPC1_QOQ")

    for it, ikey, f_obj, c_ev in [
        (fomc_items[0], "CORE_PCE_TREND", fred_map.get("PCEPILFE"), _match_calendar_event(cal_events, ["core pce"])),
        (fomc_items[1], "DGS2", fred_map.get("DGS2"), None),
        (fomc_items[2], "DGS2", fred_map.get("DFF"), _match_calendar_event(cal_events, ["federal funds rate", "fomc"])),
        (fomc_items[3], "DFII10", fred_map.get("DFII10"), None),
        (fomc_items[4], "UNRATE_TREND", fred_map.get("UNRATE"), _match_calendar_event(cal_events, ["unemployment rate"])),
        (fomc_items[5], "T5YIE_F", fred_map.get("T10Y2Y"), None),
    ]:
        annotate_live_indicator(it, "FOMC_RATE", ikey, fomc_target_ctx, fred_item=f_obj, cal_event=c_ev, historical_contribution=fomc_contrib_map.get(it.get("series_id")))

    for it, ikey, f_obj, c_ev in [
        (gdp_items[0], "HIST_GDP", fred_map.get("GDPC1"), _match_calendar_event(cal_events, ["gdp"])),
        (gdp_items[1], "RETAIL_Q", fred_map.get("RSAFS"), _match_calendar_event(cal_events, ["retail sales"])),
        (gdp_items[2], "INDPRO_Q", fred_map.get("INDPRO"), _match_calendar_event(cal_events, ["industrial production"])),
        (gdp_items[3], "DGORDER_Q", fred_map.get("DGORDER"), _match_calendar_event(cal_events, ["durable goods"])),
        (gdp_items[4], "RETAIL_Q", fred_map.get("UMCSENT"), _match_calendar_event(cal_events, ["uom consumer sentiment", "michigan consumer sentiment"])),
    ]:
        annotate_live_indicator(it, "GDP_QOQ", ikey, gdp_target_ctx, fred_item=f_obj, cal_event=c_ev, historical_contribution=gdp_contrib_map.get(it.get("series_id")))

    fomc_ref_summary = summarize_period_completeness(fomc_items, fomc_target_ctx)
    gdp_ref_summary = summarize_period_completeness(gdp_items, gdp_target_ctx)

    fomc_score, fomc_valid, _ = _avg_valid_score(fomc_items)
    gdp_score, gdp_valid, _ = _avg_valid_score(gdp_items)
    f_sc = fomc_score if fomc_score is not None else 0.0
    g_sc = gdp_score if gdp_score is not None else 0.0

    # FOMC Heuristic Tendency Score (explicitly labeled as model score, not CME FedWatch odds)
    dff_val = fred_map.get("DFF", {}).get("actual")
    dgs2_val = fred_map.get("DGS2", {}).get("actual")
    fomc_incomplete = fomc_valid < 2
    fomc_buckets: List[Dict[str, Any]] = []
    fomc_top: Optional[Dict[str, Any]] = None

    if not fomc_incomplete:
        spread_2y_ff = (float(dgs2_val) - float(dff_val)) if (dff_val is not None and dgs2_val is not None) else 0.0
        rate_signal = (f_sc * 0.6) + clamp(spread_2y_ff * 60.0, -40.0, 40.0)
        p_cut = _normal_cdf(-22.0, rate_signal, 35.0)
        p_hike = 1.0 - _normal_cdf(38.0, rate_signal, 35.0)
        p_hold = max(0.0, 1.0 - p_cut - p_hike)
        fomc_buckets = [
            {"key": "cut", "label": "Rate Cut (-25 bps)", "probability_pct": round(p_cut * 100.0, 1), "xauusd_impact": "STRONG BULLISH XAUUSD", "tone": "dovish_strong"},
            {"key": "hold", "label": "Hold / Tahan Suku Bunga", "probability_pct": round(p_hold * 100.0, 1), "xauusd_impact": "NETRAL / FOKUS NADA POWELL", "tone": "neutral"},
            {"key": "hike", "label": "Rate Hike (+25 bps)", "probability_pct": round(p_hike * 100.0, 1), "xauusd_impact": "STRONG BEARISH XAUUSD", "tone": "hawkish_strong"},
        ]
        fomc_top = max(fomc_buckets, key=lambda b: b["probability_pct"])

    # GDP Numeric Range Estimator — NO silent 2.1% fallback!
    gdp_actual = fred_map.get("GDPC1", {}).get("actual")
    gdp_incomplete = (gdp_actual is None) or (gdp_valid < 2)
    gdp_buckets: List[Dict[str, Any]] = []
    gdp_top: Optional[Dict[str, Any]] = None
    est_gdp: Optional[float] = None
    base_gdp: Optional[float] = float(gdp_actual) if gdp_actual is not None else None

    if not gdp_incomplete and base_gdp is not None:
        est_gdp = round(base_gdp + (g_sc * 0.012), 2)
        p_g1 = _normal_cdf(1.0, est_gdp, 0.75)
        p_g2 = _normal_cdf(2.0, est_gdp, 0.75) - p_g1
        p_g3 = _normal_cdf(3.0, est_gdp, 0.75) - _normal_cdf(2.0, est_gdp, 0.75)
        p_g4 = 1.0 - _normal_cdf(3.0, est_gdp, 0.75)
        gdp_buckets = [
            {"key": "under_1", "label": "Di bawah 1.0%", "probability_pct": round(p_g1 * 100.0, 1), "xauusd_impact": "STRONG BULLISH XAUUSD", "tone": "dovish_strong"},
            {"key": "1_2", "label": "1.0% – 2.0%", "probability_pct": round(p_g2 * 100.0, 1), "xauusd_impact": "BULLISH XAUUSD", "tone": "dovish"},
            {"key": "2_3", "label": "2.0% – 3.0%", "probability_pct": round(p_g3 * 100.0, 1), "xauusd_impact": "NETRAL / PRO-USD RINGAN", "tone": "neutral"},
            {"key": "over_3", "label": "Di atas 3.0%", "probability_pct": round(p_g4 * 100.0, 1), "xauusd_impact": "BEARISH XAUUSD", "tone": "hawkish"},
        ]
        gdp_top = max(gdp_buckets, key=lambda b: b["probability_pct"])

    elapsed_ms = round((time.perf_counter() - started) * 1000)
    payload = {
        "meta": {
            "elapsed_ms": elapsed_ms,
            "fomc_valid": fomc_valid,
            "gdp_valid": gdp_valid,
            "fcs_status": calendar_data.get("fcs_status", "unconfigured"),
            "refresh_forced": effective_refresh,
        },
        "fomc": {
            "data_incomplete": fomc_incomplete,
            "score": f_sc,
            "model_note": "Skor kecenderungan model berbasis FRED & spread US2Y-DFF (bukan implied odds CME FedWatch).",
            "fed_funds_rate": f"{dff_val:.2f}%" if dff_val is not None else "N/A",
            "us2y_yield": f"{dgs2_val:.2f}%" if dgs2_val is not None else "N/A",
            "most_likely": fomc_top,
            "buckets": fomc_buckets,
            "reference_period_engine": fomc_ref_summary,
            "items": fomc_items,
        },
        "gdp": {
            "data_incomplete": gdp_incomplete,
            "score": g_sc,
            "point_estimate_pct": est_gdp,
            "latest_official_gdp_pct": round(base_gdp, 2) if base_gdp is not None else None,
            "most_likely": gdp_top,
            "buckets": gdp_buckets,
            "reference_period_engine": gdp_ref_summary,
            "items": gdp_items,
        },
    }

    return JSONResponse(content=payload, headers=_build_cache_headers(refresh))


# =====================================================================
# STAGE 1 — HISTORICAL ANALYSIS API ENDPOINTS (READ-ONLY + GUARDED SYNC)
# =====================================================================
try:
    from api.historical.collector import (
        capture_calendar_snapshot,
        ingest_fred_supporting_indicators,
        ingest_fred_target_events,
    )
    from api.historical.db import get_historical_db
    from api.historical.service import (
        get_event_case_study,
        get_historical_status,
        get_quality_logs,
        list_historical_events,
    )
except ImportError:
    from historical.collector import (
        capture_calendar_snapshot,
        ingest_fred_supporting_indicators,
        ingest_fred_target_events,
    )
    from historical.db import get_historical_db
    from historical.service import (
        get_event_case_study,
        get_historical_status,
        get_quality_logs,
        list_historical_events,
    )


_HIST_BOOTSTRAP_LOCK = asyncio.Lock()
_MARKET_BOOTSTRAP_LOCK = asyncio.Lock()


async def _ensure_historical_bootstrapped(db: Any, target_metric: Optional[str] = None) -> None:
    """
    Fast parallel auto-bootstrap for ephemeral serverless environments (e.g. Vercel /tmp SQLite):
    If `economic_events` has < 12 rows (or requested `target_metric` is not yet populated) and
    FRED_API_KEY is configured, automatically pulls 6 years of real official FRED target events
    + supporting indicators concurrently so 1..60 month lookback backtests have real data.
    """
    def _needs_sync() -> bool:
        row = db.query_one("SELECT COUNT(*) AS c FROM economic_events")
        if not row or int(row.get("c") or 0) < 12:
            return True
        if target_metric:
            m_row = db.query_one("SELECT COUNT(*) AS c FROM economic_events WHERE target_metric = ?", (target_metric,))
            if not m_row or int(m_row.get("c") or 0) < 12:
                return True
        return False

    if not _needs_sync():
        return
    api_key = os.getenv("FRED_API_KEY", "").strip()
    if not api_key:
        return
    async with _HIST_BOOTSTRAP_LOCK:
        if not _needs_sync():
            return
        try:
            start_6y = (datetime.now(timezone.utc) - timedelta(days=2190)).strftime("%Y-%m-%d")
            await asyncio.gather(
                ingest_fred_target_events(db, api_key, observation_start=start_6y, include_vintages=False),
                ingest_fred_supporting_indicators(db, api_key, observation_start=start_6y, include_vintages=False),
            )
        except Exception:
            pass


async def _ensure_market_prices_bootstrapped(db: Any) -> None:
    """
    Fast parallel auto-bootstrap for Stage 5 Market Reaction Event Study:
    If `historical_market_prices` has < 100 bars, automatically pulls 3 years of official daily
    bars from Yahoo Finance (DXY, GC=F, EURUSD, USDJPY) + FRED (US02Y, US10Y) concurrently.
    """
    row = db.query_one("SELECT COUNT(*) AS c FROM historical_market_prices")
    if row and int(row.get("c") or 0) >= 100:
        return
    async with _MARKET_BOOTSTRAP_LOCK:
        row2 = db.query_one("SELECT COUNT(*) AS c FROM historical_market_prices")
        if row2 and int(row2.get("c") or 0) >= 100:
            return
        try:
            api_key = os.getenv("FRED_API_KEY", "").strip()
            start_3y = (datetime.now(timezone.utc) - timedelta(days=1095)).strftime("%Y-%m-%d")
            await asyncio.gather(
                ingest_market_prices_yahoo(db, range_str="3y", interval="1d"),
                ingest_market_prices_fred(db, api_key, observation_start=start_3y),
            )
        except Exception:
            pass


@app.get("/api/historical/status")
@app.get("/historical/status")
async def historical_status_endpoint() -> Dict[str, Any]:
    db = get_historical_db()
    await _ensure_historical_bootstrapped(db)
    return get_historical_status(db)


@app.get("/api/historical/events")
@app.get("/historical/events")
async def historical_events_endpoint(
    category: Optional[str] = Query(default="ALL"),
    year: Optional[str] = Query(default=None),
    month: Optional[str] = Query(default=None),
    limit: int = Query(default=60, ge=1, le=250),
) -> Dict[str, Any]:
    db = get_historical_db()
    await _ensure_historical_bootstrapped(db)
    return list_historical_events(db, category=category, year=year, month=month, limit=limit)


@app.get("/api/historical/event/{event_key:path}")
@app.get("/historical/event/{event_key:path}")
async def historical_event_detail_endpoint(event_key: str) -> Any:
    db = get_historical_db()
    await _ensure_historical_bootstrapped(db)
    case = get_event_case_study(db, event_key)
    if case is None:
        return JSONResponse(
            status_code=404,
            content={"detail": f"Event historis '{event_key}' tidak ditemukan di database."},
        )
    return case


@app.get("/api/historical/quality")
@app.get("/historical/quality")
async def historical_quality_endpoint(
    check_type: Optional[str] = Query(default="ALL"),
    limit: int = Query(default=80, ge=1, le=300),
) -> Dict[str, Any]:
    db = get_historical_db()
    await _ensure_historical_bootstrapped(db)
    return get_quality_logs(db, check_type=check_type, limit=limit)


@app.get("/api/historical/sync")
@app.get("/historical/sync")
async def historical_sync_endpoint(
    mode: str = Query(default="calendar", description="calendar | fred_recent"),
    token: Optional[str] = Query(default=None),
) -> Any:
    """
    Guarded lightweight sync for Stage 1 Historical DB:
    - mode=calendar: captures current FairEconomy weekly USD events & consensus snapshots.
    - mode=fred_recent: ingests recent 4-year FRED target events + indicators in parallel.
      For full 5-10 year vintage backfill, run offline CLI: python3 scripts/ingest_history.py
    """
    if not _can_force_refresh(f"hist-sync:{mode}", True, token):
        return JSONResponse(
            status_code=429,
            content={"status": "rate_limited", "detail": "Sync dibatasi cooldown 30 detik atau memerlukan REFRESH_TOKEN yang valid."},
        )

    db = get_historical_db()
    timeout = httpx.Timeout(8.0, connect=4.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        cal_data = await fetch_faireconomy_usd(client, refresh=True)

    cal_res = capture_calendar_snapshot(db, cal_data.get("events", []))
    fred_res = None
    if mode == "fred_recent":
        api_key = os.getenv("FRED_API_KEY", "").strip()
        start_4y = (datetime.now(timezone.utc) - timedelta(days=1460)).strftime("%Y-%m-%d")
        ev_res, ind_res = await asyncio.gather(
            ingest_fred_target_events(db, api_key, observation_start=start_4y, include_vintages=False),
            ingest_fred_supporting_indicators(db, api_key, observation_start=start_4y, include_vintages=False),
        )
        fred_res = {"target_events": ev_res, "supporting_indicators": ind_res}

    return {
        "status": "ok",
        "mode": mode,
        "calendar_snapshot": cal_res,
        "fred_recent": fred_res,
        "database_status": get_historical_status(db)["table_counts"],
    }


# =====================================================================
# STAGE 2 — WALK-FORWARD BACKTESTING & INDICATOR CONTRIBUTION ENDPOINTS
# =====================================================================
try:
    from api.backtesting.contribution import analyze_indicator_contributions
    from api.backtesting.engine import list_saved_backtests, run_walk_forward_backtest
except ImportError:
    from backtesting.contribution import analyze_indicator_contributions
    from backtesting.engine import list_saved_backtests, run_walk_forward_backtest


@app.get("/api/backtesting/run")
@app.get("/backtesting/run")
async def backtesting_run_endpoint(
    target_metric: str = Query(default="PAYEMS_MOM"),
    window_type: str = Query(default="expanding"),
    rolling_window: int = Query(default=36, ge=12, le=120),
    min_train: int = Query(default=18, ge=8, le=60),
    save: bool = Query(default=False),
) -> Dict[str, Any]:
    db = get_historical_db()
    await _ensure_historical_bootstrapped(db)
    return run_walk_forward_backtest(
        db,
        target_metric=target_metric,
        window_type=window_type,
        rolling_window=rolling_window,
        min_train=min_train,
        save_results=save,
    )


@app.get("/api/backtesting/results")
@app.get("/backtesting/results")
async def backtesting_results_endpoint(limit: int = Query(default=30, ge=1, le=100)) -> Dict[str, Any]:
    db = get_historical_db()
    return list_saved_backtests(db, limit=limit)


@app.get("/api/backtesting/contribution")
@app.get("/backtesting/contribution")
async def backtesting_contribution_endpoint(
    target_metric: str = Query(default="PAYEMS_MOM"),
) -> Dict[str, Any]:
    db = get_historical_db()
    await _ensure_historical_bootstrapped(db)
    return analyze_indicator_contributions(db, target_metric=target_metric)


# =====================================================================
# STAGE 3 — HISTORICAL-CALIBRATED PREDICTION ENGINE & SNAPSHOT ARCHIVE
# =====================================================================
try:
    from api.prediction.engine import generate_event_prediction, list_prediction_archive
except ImportError:
    from prediction.engine import generate_event_prediction, list_prediction_archive


@app.get("/api/prediction/run")
@app.get("/prediction/run")
async def prediction_run_endpoint(
    target_metric: str = Query(default="PAYEMS_MOM"),
    consensus: Optional[float] = Query(default=None),
    as_of_date: Optional[str] = Query(default=None),
    event_key: Optional[str] = Query(default=None),
    save: bool = Query(default=False),
) -> Dict[str, Any]:
    db = get_historical_db()
    await _ensure_historical_bootstrapped(db)
    return generate_event_prediction(
        db,
        target_metric=target_metric,
        consensus_override=consensus,
        as_of_date=as_of_date,
        upcoming_event_key=event_key,
        save_snapshot=save,
    )


@app.get("/api/prediction/archive")
@app.get("/prediction/archive")
async def prediction_archive_endpoint(
    target_metric: Optional[str] = Query(default="ALL"),
    limit: int = Query(default=30, ge=1, le=100),
) -> Dict[str, Any]:
    db = get_historical_db()
    return list_prediction_archive(db, target_metric=target_metric, limit=limit)


# =====================================================================
# STAGE 4 — FOMC POLICY RATE, STATEMENT TONE NLP & GDP NOWCAST ENDPOINTS
# =====================================================================
try:
    from api.fomc_gdp.fomc_engine import analyze_fomc_policy, analyze_fomc_statement_tone
    from api.fomc_gdp.gdp_engine import generate_gdp_nowcast
except ImportError:
    from fomc_gdp.fomc_engine import analyze_fomc_policy, analyze_fomc_statement_tone
    from fomc_gdp.gdp_engine import generate_gdp_nowcast


@app.get("/api/fomc-gdp/fomc-analysis")
@app.get("/fomc-gdp/fomc-analysis")
async def fomc_analysis_endpoint(
    as_of_date: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    db = get_historical_db()
    await _ensure_historical_bootstrapped(db)
    return analyze_fomc_policy(db, as_of_date=as_of_date)


@app.post("/api/fomc-gdp/fomc-tone")
@app.post("/fomc-gdp/fomc-tone")
async def fomc_tone_post_endpoint(request: Request) -> Any:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error", "detail": "Body JSON tidak valid."})
    stmt = str(body.get("statement_text") or "")
    prev_stmt = body.get("previous_statement_text")
    res = analyze_fomc_statement_tone(stmt, str(prev_stmt) if prev_stmt else None)
    if res.get("status") == "error":
        return JSONResponse(status_code=400, content=res)
    return res


@app.get("/api/fomc-gdp/gdp-nowcast")
@app.get("/fomc-gdp/gdp-nowcast")
async def gdp_nowcast_endpoint(
    consensus: Optional[float] = Query(default=None),
    as_of_date: Optional[str] = Query(default=None),
    save: bool = Query(default=False),
) -> Dict[str, Any]:
    db = get_historical_db()
    await _ensure_historical_bootstrapped(db)
    return generate_gdp_nowcast(
        db,
        consensus_override=consensus,
        as_of_date=as_of_date,
        save_snapshot=save,
    )


# =====================================================================
# STAGE 5 — MARKET REACTION EVENT STUDY & PRICE SYNC ENDPOINTS
# =====================================================================
try:
    from api.market_reaction.collector import ingest_market_prices_fred, ingest_market_prices_yahoo
    from api.market_reaction.event_study import run_market_reaction_study
except ImportError:
    from market_reaction.collector import ingest_market_prices_fred, ingest_market_prices_yahoo
    from market_reaction.event_study import run_market_reaction_study


@app.get("/api/market-reaction/study")
@app.get("/market-reaction/study")
async def market_reaction_study_endpoint(
    target_metric: str = Query(default="PAYEMS_MOM"),
    surprise_delta: Optional[float] = Query(default=None),
) -> Dict[str, Any]:
    db = get_historical_db()
    await asyncio.gather(
        _ensure_historical_bootstrapped(db),
        _ensure_market_prices_bootstrapped(db),
    )
    return run_market_reaction_study(
        db,
        target_metric=target_metric,
        surprise_scenario=surprise_delta,
    )


@app.get("/api/market-reaction/sync")
@app.get("/market-reaction/sync")
async def market_reaction_sync_endpoint(
    token: Optional[str] = Query(default=None),
) -> Any:
    if not _can_force_refresh("market-reaction-sync", True, token):
        return JSONResponse(
            status_code=429,
            content={"status": "rate_limited", "detail": "Sync harga pasar dibatasi cooldown 30 detik atau memerlukan REFRESH_TOKEN yang valid."},
        )
    db = get_historical_db()
    api_key = os.getenv("FRED_API_KEY", "").strip()
    start_3y = (datetime.now(timezone.utc) - timedelta(days=1095)).strftime("%Y-%m-%d")
    yahoo_res, fred_res = await asyncio.gather(
        ingest_market_prices_yahoo(db, range_str="3y", interval="1d"),
        ingest_market_prices_fred(db, api_key, observation_start=start_3y),
    )
    return {
        "status": "ok",
        "yahoo": yahoo_res,
        "fred": fred_res,
    }


# =====================================================================
# ECONOMIC REFERENCE PERIOD ENGINE — RULES & A/B/C/D BACKTEST ENDPOINTS
# =====================================================================
@app.get("/api/reference-period/rules")
@app.get("/reference-period/rules")
async def reference_period_rules_endpoint() -> Dict[str, Any]:
    rules = list_rules_catalog()
    return {
        "status": "ok",
        "total_events": len(rules),
        "relevance_statuses": RELEVANCE_STATUSES,
        "status_descriptions": RELEVANCE_STATUS_DESCRIPTIONS,
        "lookback_candidates_months": LOOKBACK_CANDIDATES_MONTHS,
        "events": rules,
    }


@app.get("/api/reference-period/compare")
@app.get("/reference-period/compare")
async def reference_period_compare_endpoint(
    target_metric: str = Query(default="PAYEMS_MOM"),
    min_train: int = Query(default=18, ge=8, le=60),
) -> Dict[str, Any]:
    db = get_historical_db()
    await _ensure_historical_bootstrapped(db, target_metric=target_metric)
    return run_reference_period_comparison(db, target_metric=target_metric, min_train=min_train)


@app.post("/api/index.py")
@app.post("/api/index")
@app.post("/api")
async def vercel_rewrite_post_dispatch(
    request: Request,
    route: str = Query(default="fomc-gdp/fomc-tone"),
) -> Any:
    if route == "fomc-gdp/fomc-tone":
        return await fomc_tone_post_endpoint(request)
    return JSONResponse(status_code=404, content={"detail": f"POST route '{route}' tidak didukung."})


@app.get("/api/index.py")
@app.get("/api/index")
@app.get("/api")
async def vercel_rewrite_dispatch(
    request: Request,
    response: Response,
    route: str = Query(default="macro-data"),
    refresh: bool = Query(default=False),
    token: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default="ALL"),
    year: Optional[str] = Query(default=None),
    month: Optional[str] = Query(default=None),
    limit: int = Query(default=60),
    check_type: Optional[str] = Query(default="ALL"),
    mode: str = Query(default="calendar"),
    target_metric: str = Query(default="PAYEMS_MOM"),
    window_type: str = Query(default="expanding"),
    rolling_window: int = Query(default=36),
    min_train: int = Query(default=18),
    save: bool = Query(default=False),
    consensus: Optional[float] = Query(default=None),
    as_of_date: Optional[str] = Query(default=None),
    event_key: Optional[str] = Query(default=None),
    surprise_delta: Optional[float] = Query(default=None),
) -> Any:
    clean_route = (route or "macro-data").split("?", 1)[0].strip("/")
    raw_ref = str(request.query_params.get("refresh", "")).strip().lower()
    effective_refresh_flag = bool(refresh) or (raw_ref in ("true", "1", "yes", "on"))
    effective_token = token if token is not None else request.query_params.get("token")

    if clean_route == "health":
        return await health_check()
    if clean_route == "nfp-predictor":
        return await get_nfp_predictor(response=response, refresh=effective_refresh_flag, token=effective_token)
    if clean_route == "cpi-predictor":
        return await get_cpi_predictor(response=response, refresh=effective_refresh_flag, token=effective_token)
    if clean_route == "fomc-gdp-predictor":
        return await get_fomc_gdp_predictor(response=response, refresh=effective_refresh_flag, token=effective_token)
    if clean_route == "historical/status":
        return await historical_status_endpoint()
    if clean_route == "historical/events":
        return await historical_events_endpoint(category=category, year=year, month=month, limit=limit)
    if clean_route.startswith("historical/event/"):
        ev_key = clean_route[len("historical/event/"):]
        return await historical_event_detail_endpoint(ev_key)
    if clean_route == "historical/quality":
        return await historical_quality_endpoint(check_type=check_type, limit=limit)
    if clean_route == "historical/sync":
        return await historical_sync_endpoint(mode=mode, token=effective_token)
    if clean_route == "backtesting/run":
        return await backtesting_run_endpoint(
            target_metric=target_metric,
            window_type=window_type,
            rolling_window=rolling_window,
            min_train=min_train,
            save=save,
        )
    if clean_route == "backtesting/results":
        return await backtesting_results_endpoint(limit=limit)
    if clean_route == "backtesting/contribution":
        return await backtesting_contribution_endpoint(target_metric=target_metric)
    if clean_route == "prediction/run":
        return await prediction_run_endpoint(
            target_metric=target_metric,
            consensus=consensus,
            as_of_date=as_of_date,
            event_key=event_key,
            save=save,
        )
    if clean_route == "prediction/archive":
        return await prediction_archive_endpoint(target_metric=target_metric, limit=limit)
    if clean_route == "fomc-gdp/fomc-analysis":
        return await fomc_analysis_endpoint(as_of_date=as_of_date)
    if clean_route == "fomc-gdp/gdp-nowcast":
        return await gdp_nowcast_endpoint(consensus=consensus, as_of_date=as_of_date, save=save)
    if clean_route == "market-reaction/study":
        return await market_reaction_study_endpoint(target_metric=target_metric, surprise_delta=surprise_delta)
    if clean_route == "market-reaction/sync":
        return await market_reaction_sync_endpoint(token=effective_token)
    if clean_route == "reference-period/rules":
        return await reference_period_rules_endpoint()
    if clean_route == "reference-period/compare":
        return await reference_period_compare_endpoint(target_metric=target_metric, min_train=min_train)
    return await get_macro_data(response=response, refresh=effective_refresh_flag, token=effective_token)


# Local development fallback: serve public/index.html at root when running via uvicorn
@app.get("/")
async def serve_local_frontend() -> Any:
    index_path = BASE_DIR / "public" / "index.html"
    if index_path.exists():
        return FileResponse(index_path)
    return {"message": f"MacroPulse API v{APP_VERSION} is running. Visit /api/macro-data"}
