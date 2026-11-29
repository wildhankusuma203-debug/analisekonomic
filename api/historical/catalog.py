"""
Official catalog of Data Sources, Target Economic Events, and Supporting Indicators
for MacroPulse Stage 1 (Historical Analysis).

Strictly separates:
- Official FRED series (real historical data + ALFRED vintage support when available)
- Calendar snapshot-only series (captured forward-only from FairEconomy; no fabricated backfill)
- Unavailable proprietary series (explicitly marked unavailable, NEVER fabricated)
"""

from typing import Any, Dict, List

DATA_SOURCES_CATALOG: List[Dict[str, Any]] = [
    {
        "source_id": "FRED_BLS",
        "name": "Bureau of Labor Statistics (via FRED/ALFRED)",
        "provider": "Federal Reserve Bank of St. Louis / BLS",
        "category": "Official Labor & Inflation",
        "requires_api_key": 1,
        "api_status": "active",
        "docs_url": "https://fred.stlouisfed.org/docs/api/fred/",
        "notes": "Menyediakan seri resmi NFP (PAYEMS), Unemployment (UNRATE), Wages (CES0500000003), CPI, Core CPI, PPI, JOLTS, ECI, Import Prices, dan Shelter.",
    },
    {
        "source_id": "FRED_BEA",
        "name": "Bureau of Economic Analysis (via FRED/ALFRED)",
        "provider": "Federal Reserve Bank of St. Louis / BEA",
        "category": "Official PCE & GDP",
        "requires_api_key": 1,
        "api_status": "active",
        "docs_url": "https://fred.stlouisfed.org/docs/api/fred/",
        "notes": "Menyediakan seri resmi Headline PCE, Core PCE (PCEPILFE), Real GDP (GDPC1), Personal Income, Personal Consumption, dan Personal Saving Rate.",
    },
    {
        "source_id": "FRED_DOL",
        "name": "Department of Labor (via FRED)",
        "provider": "Federal Reserve Bank of St. Louis / US DOL",
        "category": "Weekly Jobless Claims",
        "requires_api_key": 1,
        "api_status": "active",
        "docs_url": "https://fred.stlouisfed.org/docs/api/fred/",
        "notes": "Menyediakan Initial Jobless Claims (ICSA) dan Continuing Claims (CCSA) mingguan.",
    },
    {
        "source_id": "FRED_FED",
        "name": "Federal Reserve Board & Regional Feds (via FRED)",
        "provider": "Federal Reserve",
        "category": "Rates, Yields & Regional Surveys",
        "requires_api_key": 1,
        "api_status": "active",
        "docs_url": "https://fred.stlouisfed.org/docs/api/fred/",
        "notes": "Menyediakan Fed Funds Rate (DFF), US2Y (DGS2), US10Y (DGS10), Real Yield TIPS (DFII10), Breakeven (T5YIE), Industrial Production, dan Regional Fed surveys.",
    },
    {
        "source_id": "FRED_UMICH",
        "name": "University of Michigan Surveys (via FRED)",
        "provider": "University of Michigan / FRED",
        "category": "Consumer Sentiment & Inflation Expectations",
        "requires_api_key": 1,
        "api_status": "active",
        "docs_url": "https://fred.stlouisfed.org/series/UMCSENT",
        "notes": "Menyediakan Consumer Sentiment (UMCSENT) dan 1Y Inflation Expectations (MICH).",
    },
    {
        "source_id": "FRED_INDEED",
        "name": "Indeed Hiring Lab (via FRED)",
        "provider": "Indeed / FRED",
        "category": "High-Frequency Job Postings",
        "requires_api_key": 1,
        "api_status": "active",
        "docs_url": "https://fred.stlouisfed.org/series/IHLIDXUS",
        "notes": "Menyediakan Indeed Job Postings Index AS (IHLIDXUS).",
    },
    {
        "source_id": "FAIRECONOMY",
        "name": "FairEconomy Economic Calendar (USD Weekly Feed)",
        "provider": "FairEconomy",
        "category": "Calendar Consensus & Live Releases",
        "requires_api_key": 0,
        "api_status": "snapshot_only",
        "docs_url": "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
        "notes": "Hanya menyediakan jadwal minggu berjalan (Actual, Forecast, Previous). Disimpan sebagai snapshot persisten setiap minggu; tidak menyediakan arsip konsensus 5-10 tahun.",
    },
    {
        "source_id": "PROPRIETARY_UNAVAILABLE",
        "name": "Proprietary / Paid Historical Archives (ISM, ADP, Challenger, CB, NFIB, Zillow, CME FedWatch)",
        "provider": "Various Proprietary Providers",
        "category": "Unavailable in Free Public API",
        "requires_api_key": 1,
        "api_status": "unavailable_free",
        "docs_url": None,
        "notes": "Arsip historis 5-10 tahun untuk ISM Employment/Prices Paid, ADP, Challenger Job Cuts, Conference Board Jobs Plentiful, NFIB, Zillow ZORI, dan CME FedWatch tidak tersedia gratis melalui FRED API. Sistem hanya merekam rilis ke depan dari FairEconomy dan menandai arsip historisnya secara jujur sebagai 'Data tidak tersedia'.",
    },
]

# Target Economic Events tracked in `economic_events`
# `typical_release_lag_days` is used ONLY as fallback estimate when ALFRED vintage release date is unavailable
TARGET_EVENTS_CATALOG: List[Dict[str, Any]] = [
    {
        "category": "NFP",
        "event_name": "Non-Farm Payrolls (Headline MoM)",
        "key_prefix": "NFP",
        "target_metric": "PAYEMS_MOM",
        "series_id": "PAYEMS",
        "units": "chg",
        "unit_label": "K (Ribuan Pekerja)",
        "frequency": "Bulanan",
        "source_id": "FRED_BLS",
        "typical_release_lag_days": 36,  # Released first Friday of the following month
    },
    {
        "category": "CPI",
        "event_name": "Headline CPI (YoY)",
        "key_prefix": "CPI_HEADLINE",
        "target_metric": "CPI_YOY",
        "series_id": "CPIAUCSL",
        "units": "pc1",
        "unit_label": "% YoY",
        "frequency": "Bulanan",
        "source_id": "FRED_BLS",
        "typical_release_lag_days": 43,  # Released ~12th-14th of following month
    },
    {
        "category": "CPI",
        "event_name": "Core CPI (YoY)",
        "key_prefix": "CORE_CPI",
        "target_metric": "CORE_CPI_YOY",
        "series_id": "CPILFESL",
        "units": "pc1",
        "unit_label": "% YoY",
        "frequency": "Bulanan",
        "source_id": "FRED_BLS",
        "typical_release_lag_days": 43,
    },
    {
        "category": "PCE",
        "event_name": "Headline PCE Price Index (YoY)",
        "key_prefix": "PCE_HEADLINE",
        "target_metric": "PCE_YOY",
        "series_id": "PCEPI",
        "units": "pc1",
        "unit_label": "% YoY",
        "frequency": "Bulanan",
        "source_id": "FRED_BEA",
        "typical_release_lag_days": 58,  # Released last week of following month
    },
    {
        "category": "PCE",
        "event_name": "Core PCE Price Index (YoY)",
        "key_prefix": "CORE_PCE",
        "target_metric": "CORE_PCE_YOY",
        "series_id": "PCEPILFE",
        "units": "pc1",
        "unit_label": "% YoY",
        "frequency": "Bulanan",
        "source_id": "FRED_BEA",
        "typical_release_lag_days": 58,
    },
    {
        "category": "GDP",
        "event_name": "US Real GDP Growth (QoQ Annualized)",
        "key_prefix": "GDP_Q",
        "target_metric": "GDPC1_QOQ",
        "series_id": "GDPC1",
        "units": "pca",
        "unit_label": "% QoQ Ann.",
        "frequency": "Kuartalan",
        "source_id": "FRED_BEA",
        "typical_release_lag_days": 120,  # Advance estimate ~30 days after quarter end
    },
    {
        "category": "FOMC",
        "event_name": "Federal Funds Effective Rate (Monthly Avg)",
        "key_prefix": "FOMC_RATE",
        "target_metric": "DFF_RATE",
        "series_id": "FEDFUNDS",
        "units": "lin",
        "unit_label": "%",
        "frequency": "Bulanan",
        "source_id": "FRED_FED",
        "typical_release_lag_days": 32,
    },
]

# Supporting Indicators linked to each target category (Point-in-Time Historical Analysis)
# availability: 'fred_official' | 'calendar_snapshot_only' | 'unavailable_proprietary'
SUPPORTING_INDICATORS_CATALOG: List[Dict[str, Any]] = [
    # --- NFP CLUSTER (16 indicators) ---
    {"series_id": "CAL_ADP_NFP", "name": "ADP Nonfarm Employment Change", "group": "NFP", "availability": "calendar_snapshot_only", "source_id": "FAIRECONOMY", "unit": "K", "frequency": "Bulanan", "lag_days": 33},
    {"series_id": "CAL_ISM_SRV_EMP", "name": "ISM Services Employment", "group": "NFP", "availability": "calendar_snapshot_only", "source_id": "FAIRECONOMY", "unit": "Index", "frequency": "Bulanan", "lag_days": 34},
    {"series_id": "CAL_ISM_MFG_EMP", "name": "ISM Manufacturing Employment", "group": "NFP", "availability": "calendar_snapshot_only", "source_id": "FAIRECONOMY", "unit": "Index", "frequency": "Bulanan", "lag_days": 32},
    {"series_id": "ICSA", "name": "Initial Jobless Claims", "group": "NFP", "availability": "fred_official", "source_id": "FRED_DOL", "units": "lin", "unit": "Claims", "frequency": "Mingguan", "lag_days": 5},
    {"series_id": "CCSA", "name": "Continuing Jobless Claims", "group": "NFP", "availability": "fred_official", "source_id": "FRED_DOL", "units": "lin", "unit": "Claims", "frequency": "Mingguan", "lag_days": 12},
    {"series_id": "JTSJOL", "name": "JOLTS Job Openings", "group": "NFP", "availability": "fred_official", "source_id": "FRED_BLS", "units": "lin", "unit": "K", "frequency": "Bulanan", "lag_days": 62},
    {"series_id": "JTSHIL", "name": "JOLTS Hires", "group": "NFP", "availability": "fred_official", "source_id": "FRED_BLS", "units": "lin", "unit": "K", "frequency": "Bulanan", "lag_days": 62},
    {"series_id": "JTSQUL", "name": "JOLTS Quits", "group": "NFP", "availability": "fred_official", "source_id": "FRED_BLS", "units": "lin", "unit": "K", "frequency": "Bulanan", "lag_days": 62},
    {"series_id": "CAL_CHALLENGER", "name": "Challenger Job Cuts", "group": "NFP", "availability": "calendar_snapshot_only", "source_id": "FAIRECONOMY", "unit": "K", "frequency": "Bulanan", "lag_days": 34},
    {"series_id": "UNAVAIL_CB_JOBS", "name": "Conference Board Jobs Plentiful vs Hard to Get", "group": "NFP", "availability": "unavailable_proprietary", "source_id": "PROPRIETARY_UNAVAILABLE", "unit": "Index", "frequency": "Bulanan", "lag_days": 28},
    {"series_id": "UMCSENT", "name": "University of Michigan Consumer/Employment Sentiment", "group": "NFP", "availability": "fred_official", "source_id": "FRED_UMICH", "units": "lin", "unit": "Index", "frequency": "Bulanan", "lag_days": 28},
    {"series_id": "CAL_NFIB_HIRING", "name": "NFIB Small Business Hiring Plans", "group": "NFP", "availability": "calendar_snapshot_only", "source_id": "FAIRECONOMY", "unit": "%", "frequency": "Bulanan", "lag_days": 40},
    {"series_id": "IHLIDXUS", "name": "Indeed Job Postings Index (US)", "group": "NFP", "availability": "fred_official", "source_id": "FRED_INDEED", "units": "lin", "unit": "Index", "frequency": "Mingguan", "lag_days": 7},
    {"series_id": "TEMPHELPS", "name": "Temporary Help Services Employment (MoM)", "group": "NFP", "availability": "fred_official", "source_id": "FRED_BLS", "units": "chg", "unit": "K", "frequency": "Bulanan", "lag_days": 36},
    {"series_id": "AWHAETP", "name": "Average Weekly Hours (Private)", "group": "NFP", "availability": "fred_official", "source_id": "FRED_BLS", "units": "lin", "unit": "Hours", "frequency": "Bulanan", "lag_days": 36},
    {"series_id": "GACDFSA066MSFRBPHI", "name": "Regional Fed Activity/Employment (Philly Fed)", "group": "NFP", "availability": "fred_official", "source_id": "FRED_FED", "units": "lin", "unit": "Index", "frequency": "Bulanan", "lag_days": 20},

    # --- CPI CLUSTER ---
    {"series_id": "WPSFD49207", "name": "PPI Final Demand (YoY)", "group": "CPI", "availability": "fred_official", "source_id": "FRED_BLS", "units": "pc1", "unit": "% YoY", "frequency": "Bulanan", "lag_days": 44},
    {"series_id": "WPSFD4131", "name": "PPI Core (Ex Food & Energy YoY)", "group": "CPI", "availability": "fred_official", "source_id": "FRED_BLS", "units": "pc1", "unit": "% YoY", "frequency": "Bulanan", "lag_days": 44},
    {"series_id": "IR", "name": "Import Price Index (YoY)", "group": "CPI", "availability": "fred_official", "source_id": "FRED_BLS", "units": "pc1", "unit": "% YoY", "frequency": "Bulanan", "lag_days": 45},
    {"series_id": "CAL_ISM_MFG_PRICES", "name": "ISM Manufacturing Prices Paid", "group": "CPI", "availability": "calendar_snapshot_only", "source_id": "FAIRECONOMY", "unit": "Index", "frequency": "Bulanan", "lag_days": 32},
    {"series_id": "CAL_ISM_SRV_PRICES", "name": "ISM Services Prices Paid", "group": "CPI", "availability": "calendar_snapshot_only", "source_id": "FAIRECONOMY", "unit": "Index", "frequency": "Bulanan", "lag_days": 34},
    {"series_id": "CES0500000003", "name": "Average Hourly Earnings (YoY)", "group": "CPI", "availability": "fred_official", "source_id": "FRED_BLS", "units": "pc1", "unit": "% YoY", "frequency": "Bulanan", "lag_days": 36},
    {"series_id": "ECIWAG", "name": "Employment Cost Index — Wages (YoY)", "group": "CPI", "availability": "fred_official", "source_id": "FRED_BLS", "units": "pc1", "unit": "% YoY", "frequency": "Kuartalan", "lag_days": 120},
    {"series_id": "DCOILWTICO", "name": "WTI Crude Oil Price", "group": "CPI", "availability": "fred_official", "source_id": "FRED_FED", "units": "lin", "unit": "USD/bbl", "frequency": "Harian", "lag_days": 1},
    {"series_id": "GASREGW", "name": "US Regular Gasoline Price", "group": "CPI", "availability": "fred_official", "source_id": "FRED_FED", "units": "lin", "unit": "USD/gal", "frequency": "Mingguan", "lag_days": 4},
    {"series_id": "CUSR0000SEHA", "name": "CPI Rent of Primary Residence (YoY)", "group": "CPI", "availability": "fred_official", "source_id": "FRED_BLS", "units": "pc1", "unit": "% YoY", "frequency": "Bulanan", "lag_days": 43},
    {"series_id": "CUSR0000SEHC", "name": "Owners' Equivalent Rent — OER (YoY)", "group": "CPI", "availability": "fred_official", "source_id": "FRED_BLS", "units": "pc1", "unit": "% YoY", "frequency": "Bulanan", "lag_days": 43},
    {"series_id": "UNAVAIL_ZILLOW", "name": "Zillow Observed Rent Index (ZORI)", "group": "CPI", "availability": "unavailable_proprietary", "source_id": "PROPRIETARY_UNAVAILABLE", "unit": "USD", "frequency": "Bulanan", "lag_days": 45},
    {"series_id": "EXPINF1YR", "name": "1-Year Expected Inflation (Fed Model)", "group": "CPI", "availability": "fred_official", "source_id": "FRED_FED", "units": "lin", "unit": "%", "frequency": "Bulanan", "lag_days": 15},
    {"series_id": "MICH", "name": "University of Michigan 1Y Inflation Expectations", "group": "CPI", "availability": "fred_official", "source_id": "FRED_UMICH", "units": "lin", "unit": "%", "frequency": "Bulanan", "lag_days": 28},
    {"series_id": "PALLFNFINDEXM", "name": "Global Commodity Price Index (YoY)", "group": "CPI", "availability": "fred_official", "source_id": "FRED_FED", "units": "pc1", "unit": "% YoY", "frequency": "Bulanan", "lag_days": 45},
    {"series_id": "TSIFRGHT", "name": "Freight Transportation Services Index (YoY)", "group": "CPI", "availability": "fred_official", "source_id": "FRED_FED", "units": "pc1", "unit": "% YoY", "frequency": "Bulanan", "lag_days": 55},

    # --- PCE CLUSTER ---
    {"series_id": "PI", "name": "Personal Income (MoM %)", "group": "PCE", "availability": "fred_official", "source_id": "FRED_BEA", "units": "pch", "unit": "% MoM", "frequency": "Bulanan", "lag_days": 58},
    {"series_id": "PCE", "name": "Personal Consumption Expenditures (MoM %)", "group": "PCE", "availability": "fred_official", "source_id": "FRED_BEA", "units": "pch", "unit": "% MoM", "frequency": "Bulanan", "lag_days": 58},
    {"series_id": "PSAVERT", "name": "Personal Saving Rate", "group": "PCE", "availability": "fred_official", "source_id": "FRED_BEA", "units": "lin", "unit": "%", "frequency": "Bulanan", "lag_days": 58},
    {"series_id": "RSAFS", "name": "Retail Sales (MoM %)", "group": "PCE", "availability": "fred_official", "source_id": "FRED_FED", "units": "pch", "unit": "% MoM", "frequency": "Bulanan", "lag_days": 46},

    # --- FOMC & GDP CLUSTER ---
    {"series_id": "UNRATE", "name": "Unemployment Rate", "group": "FOMC", "availability": "fred_official", "source_id": "FRED_BLS", "units": "lin", "unit": "%", "frequency": "Bulanan", "lag_days": 36},
    {"series_id": "DGS2", "name": "US 2-Year Treasury Yield", "group": "FOMC", "availability": "fred_official", "source_id": "FRED_FED", "units": "lin", "unit": "%", "frequency": "Harian", "lag_days": 1},
    {"series_id": "DGS10", "name": "US 10-Year Treasury Yield", "group": "FOMC", "availability": "fred_official", "source_id": "FRED_FED", "units": "lin", "unit": "%", "frequency": "Harian", "lag_days": 1},
    {"series_id": "DFII10", "name": "US 10-Year Real Yield (TIPS)", "group": "FOMC", "availability": "fred_official", "source_id": "FRED_FED", "units": "lin", "unit": "%", "frequency": "Harian", "lag_days": 1},
    {"series_id": "T5YIE", "name": "5-Year Breakeven Inflation", "group": "FOMC", "availability": "fred_official", "source_id": "FRED_FED", "units": "lin", "unit": "%", "frequency": "Harian", "lag_days": 1},
    {"series_id": "UNAVAIL_CME_FEDWATCH", "name": "CME FedWatch Implied Probabilities", "group": "FOMC", "availability": "unavailable_proprietary", "source_id": "PROPRIETARY_UNAVAILABLE", "unit": "%", "frequency": "Harian", "lag_days": 0},
    {"series_id": "DGORDER", "name": "Durable Goods Orders (MoM %)", "group": "GDP", "availability": "fred_official", "source_id": "FRED_FED", "units": "pch", "unit": "% MoM", "frequency": "Bulanan", "lag_days": 56},
    {"series_id": "INDPRO", "name": "Industrial Production (MoM %)", "group": "GDP", "availability": "fred_official", "source_id": "FRED_FED", "units": "pch", "unit": "% MoM", "frequency": "Bulanan", "lag_days": 46},
    {"series_id": "HOUST", "name": "Housing Starts", "group": "GDP", "availability": "fred_official", "source_id": "FRED_FED", "units": "lin", "unit": "K", "frequency": "Bulanan", "lag_days": 48},
    {"series_id": "PERMIT", "name": "Building Permits", "group": "GDP", "availability": "fred_official", "source_id": "FRED_FED", "units": "lin", "unit": "K", "frequency": "Bulanan", "lag_days": 48},
    {"series_id": "UNAVAIL_GDPNOW", "name": "Atlanta Fed GDPNow", "group": "GDP", "availability": "unavailable_proprietary", "source_id": "PROPRIETARY_UNAVAILABLE", "unit": "%", "frequency": "Mingguan", "lag_days": 0},
]
