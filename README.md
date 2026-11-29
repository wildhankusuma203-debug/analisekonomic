# MacroPulse — Full-Spectrum USD Leading Indicator & XAUUSD Auto-Analyzer

Aplikasi full-stack otomatis berbasis **Python FastAPI** yang dioptimasi untuk **Vercel Serverless Functions**. MacroPulse menarik dan menganalisis **seluruh rilis ekonomi USD (High, Medium, dan Low Impact)** minggu ini dari FairEconomy Calendar secara paralel bersama **16 seri indikator pendahulu resmi FRED API (St. Louis Fed)** untuk memetakan sinyal awal menuju High-Impact News (**NFP, CPI/PCE, GDP, FOMC**) serta menentukan bias otomatis untuk **XAUUSD (Gold)** dan **DXY**.

## Struktur Proyek

```text
.
├── api/
│   └── index.py          # Backend FastAPI Async Paralel (Vercel Python Serverless)
├── public/
│   └── index.html        # Frontend Dark-Mode Trading Terminal (Tailwind CDN + Vanilla JS)
├── vercel.json           # Routing /api/(.*) -> api/index.py
├── requirements.txt      # Dependensi ringan: fastapi, httpx, python-dotenv
├── .env.example          # Template Environment Variable
└── .gitignore            # Memastikan .env tidak ter-commit
```

## Sumber Data & Klaster Analisis

1. **Kalender Ekonomi USD Lengkap (FairEconomy Weekly JSON):**
   - Menarik seluruh rilis `country == "USD"` tanpa membatasi tingkat impact (`High`, `Medium`, `Low`, dan `Holiday`).
   - Auto-tagging tiap rilis ke klaster target: `[LABOR -> NFP]`, `[INFLATION -> CPI/PCE]`, `[GROWTH/PMI -> GDP/FOMC]`, `[HOUSING/CONSUMER -> FOMC]`, atau `[FED/TREASURY -> FOMC]`.
   - Konversi otomatis ke zona waktu **WIB (`Asia/Jakarta`)**.

2. **16 Seri Indikator Pendahulu Resmi FRED API (Tarik Paralel via `asyncio.gather`):**
   - **Klaster Tenaga Kerja (35% — Prediktor NFP):** `ICSA` (inversi), `CCSA` (inversi), `JTSJOL`, `CES0500000003` (YoY %), `PAYEMS` (MoM ribuan), `UNRATE` (inversi).
   - **Klaster Inflasi (40% — Prediktor CPI/PCE):** `WPSFD49207` (PPI YoY %), `CPIAUCSL` (Headline CPI YoY %), `CPILFESL` (Core CPI YoY %), `PCEPILFE` (Core PCE YoY %), `T5YIE`.
   - **Klaster Pertumbuhan, Konsumsi & Yield (25% — Prediktor GDP/FOMC):** `RSAFS` (MoM %), `DGORDER` (MoM %), `INDPRO` (MoM %), `UMCSENT`, `DGS10`.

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
3. Deploy — Vercel otomatis melayani `public/index.html` di `/` dan menjalankan `api/index.py` untuk seluruh rute `/api/*` dengan header edge caching `Cache-Control: s-maxage=300, stale-while-revalidate=600`.
