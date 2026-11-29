# MacroPulse v4.1 — Full-Spectrum USD Macro Terminal & XAUUSD Auto-Analyzer

Aplikasi full-stack otomatis berbasis **Python FastAPI** yang dioptimasi untuk **Vercel Serverless Functions**. MacroPulse menarik dan menganalisis **seluruh rilis ekonomi USD (High, Medium, dan Low Impact)** minggu ini dari FairEconomy Calendar secara paralel bersama **20 seri makro inti FRED API (St. Louis Fed)**, kuotasi pasar live (`Gold Futures GC=F`, `DXY`, `US10Y`), serta 3 lab prediktor High-Impact khusus (**NFP 16 Indikator**, **CPI 14 Indikator**, dan **FOMC & GDP**).

## Struktur Proyek

```text
.
├── api/
│   └── index.py          # Backend FastAPI Async Paralel (Vercel Python Serverless)
├── public/
│   └── index.html        # Frontend Dark-Mode 7-Menu Terminal (Tailwind + Chart.js)
├── vercel.json           # Routing /api/* -> api/index.py?route=...
├── requirements.txt      # Dependensi ter-pin: fastapi, httpx, python-dotenv
├── .env.example          # Template Environment Variable
└── .gitignore            # Memastikan .env tidak ter-commit
```

## Sumber Data, Klaster & Bobot Komposit

1. **20 Seri Indikator Makro Resmi FRED API (4 Klaster):**
   - **Klaster Tenaga Kerja (30% — Prediktor NFP):** `ICSA` (inversi), `CCSA` (inversi), `JTSJOL`, `CES0500000003` (YoY %), `PAYEMS` (MoM ribuan), `UNRATE` (inversi).
   - **Klaster Inflasi (35% — Prediktor CPI/PCE):** `WPSFD49207` (PPI YoY %), `CPIAUCSL` (Headline CPI YoY %), `CPILFESL` (Core CPI YoY %), `PCEPILFE` (Core PCE YoY %), `T5YIE`.
   - **Klaster Pertumbuhan & Yield (25% — Prediktor GDP/FOMC):** `DFII10` (US 10Y Real Yield TIPS), `DGS2` (US 2Y Yield), `DGS10` (US 10Y Yield), `RSAFS`, `DGORDER`, `INDPRO`, `UMCSENT`.
   - **Klaster Risk Regime & Safe-Haven (10% — Berbasis Level):** `VIXCLS` (CBOE VIX, inversi level) dan `BAMLH0A0HYM2` (US High-Yield Credit Spread, inversi level).

2. **3 Lab Prediktor High-Impact (Strict Valid-Only / Menunggu Rilis):**
   - **`/api/nfp-predictor`** — 16 indikator NFP (Utama, Konfirmasi, Tambahan) + estimasi rentang 4 zona (`<50K`, `50–100K`, `100–150K`, `>150K`).
   - **`/api/cpi-predictor`** — 14 indikator CPI (Utama & Tambahan) + estimasi rentang dinamis CPI YoY.
   - **`/api/fomc-gdp-predictor`** — Skor kecenderungan kebijakan FOMC (Cut/Hold/Hike) + estimasi rentang pertumbuhan US Real GDP.
   - Indikator kalender yang belum rilis (`Actual == "-"`) otomatis berstatus **Menunggu Rilis** dan **dikecualikan dari skor** sampai data resmi keluar.

3. **Kalender Ekonomi USD Lengkap (FairEconomy Weekly JSON + XML Fallback):**
   - Seluruh rilis `country == "USD"` (High, Medium, Low, Holiday) dalam zona waktu **WIB (`Asia/Jakarta`)**.
   - Penyesuaian `calendar_adjustment` hanya menghitung event **High-Impact yang memiliki Forecast** (tidak termasuk stok energi mingguan).

## Menjalankan Secara Lokal

```bash
pip install -r requirements.txt uvicorn
cp .env.example .env
# Isi FRED_API_KEY di dalam file .env
uvicorn api.index:app --reload --port 8000
```

Lalu buka `http://localhost:8000` (atau uji JSON API di `http://localhost:8000/api/macro-data`).

## Deploy ke Vercel

1. Hubungkan repositori ini ke dashboard Vercel.
2. Tambahkan Environment Variable di **Settings → Environment Variables**:
   - `FRED_API_KEY` = API Key FRED Anda.
   - *(Opsional)* `REFRESH_TOKEN` = Token rahasia jika ingin membatasi parameter `?refresh=true` hanya untuk pemegang token.
3. Deploy — Vercel otomatis melayani `public/index.html` di `/` dan menjalankan `api/index.py` untuk seluruh rute `/api/*`.
