"""
Modular reference period rules for every high-impact US economic event.

Design principles
-----------------
1. Publication date and reference period are ALWAYS separate concepts.
   `reference_rule` maps an official release date -> the economic period it measures.
   Not every release in month M measures M-1:
     - PREV_MONTH                   : NFP, CPI, PPI, Retail Sales, ISM, ADP, Challenger, NFIB, PCE
     - SAME_MONTH                   : Conference Board Consumer Confidence, UMich Sentiment, Philly Fed
     - TWO_MONTHS_PRIOR             : JOLTS (published ~5 weeks after the reference month ends)
     - PREV_QUARTER                 : GDP (advance / second / third estimates)
     - WEEK_ENDING_PREV_SATURDAY    : Initial Jobless Claims (Thursday release)
     - WEEK_ENDING_TWO_SATURDAYS_PRIOR : Continuing Claims (one extra week of lag)
     - MEETING_DATE                 : FOMC decisions
2. Each supporting indicator carries its own `alignment` rule relative to the TARGET
   reference period (never "just take the newest value"):
     - SAME_PERIOD         : value of exactly the same reference month/quarter
     - SURVEY_WEEK         : weekly value of the BLS survey reference week (week incl. the 12th)
     - PERIOD_AVERAGE      : average of daily/weekly observations inside the reference period
     - LATEST_LAGGED       : structurally lagged series -> latest period really published before
                             the target release (never a period later than the target period)
     - QUARTER_CONTAINING  : quarterly series -> quarter containing the target month
     - MONTHS_IN_QUARTER   : monthly series feeding a quarterly target -> months of that quarter
     - MULTI_PERIOD_TREND  : multi-period trend ending at the target period (FOMC)
     - HISTORY             : the target's own (or sister target's) past releases -> HISTORICAL CONTEXT
3. No dates are hardcoded. Release dates are derived from rules (`release_schedule`) or taken
   from the live economic calendar when available.
4. `pub_lag_days` is ONLY used to estimate publication dates when the data source does not
   provide a real vintage date; such estimates are flagged `publication_basis="estimated"`.
   - monthly / quarterly : days counted from the first day of the reference period
   - weekly              : days counted from the week-ending date of the observation
   - daily               : days counted from the observation date
"""

from typing import Any, Dict, List, Optional

LOOKBACK_CANDIDATES_MONTHS: List[int] = [1, 3, 6, 12, 24, 36, 60]
LAG_CANDIDATES_PERIODS: List[int] = [0, 1, 2]

RELEVANCE_STATUSES: List[str] = [
    "MATCHED PERIOD",
    "LAGGED DATA",
    "HISTORICAL CONTEXT",
    "AWAITING RELEASE",
    "UNAVAILABLE",
    "STALE DATA",
]

RELEVANCE_STATUS_DESCRIPTIONS: Dict[str, str] = {
    "MATCHED PERIOD": "Indikator berasal dari periode referensi yang sama dengan target dan sudah dipublikasikan sebelum rilis target.",
    "LAGGED DATA": "Periode target belum/tidak akan terbit sebelum rilis target (publication lag); dipakai periode terbaru yang benar-benar tersedia.",
    "HISTORICAL CONTEXT": "Riwayat multi-periode (tren / rilis sebelumnya) — dipakai sebagai konteks historis, bukan data periode berjalan.",
    "AWAITING RELEASE": "Data periode target dijadwalkan terbit sebelum rilis target tetapi belum dipublikasikan saat ini.",
    "UNAVAILABLE": "Data tidak tersedia dari sumber gratis/resmi yang terhubung — tidak dikarang dan tidak dipakai.",
    "STALE DATA": "Data terakhir yang tersedia tertinggal lebih jauh dari publication lag normal — relevansi rendah.",
}


def _ind(
    key: str,
    name: str,
    source: str,
    series_id: Optional[str],
    frequency: str,
    alignment: str,
    pub_lag_days: int,
    reason: str,
    release_rule: Optional[str] = None,
    calendar_keywords: Optional[List[str]] = None,
    transform: str = "level",
) -> Dict[str, Any]:
    """
    source: FRED | CALENDAR | TARGET_HISTORY | DERIVED | UNAVAILABLE
    frequency: daily | weekly | monthly | quarterly
    transform: level | mom | yoy | chg (informational; FRED units already applied at ingestion)
    """
    return {
        "key": key,
        "name": name,
        "source": source,
        "series_id": series_id,
        "frequency": frequency,
        "alignment": alignment,
        "pub_lag_days": pub_lag_days,
        "release_rule": release_rule,
        "calendar_keywords": calendar_keywords or [],
        "transform": transform,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# Re-usable indicator definitions
# ---------------------------------------------------------------------------
I_ADP = _ind("ADP", "ADP Employment Change", "CALENDAR", "CAL_ADP_NFP", "monthly", "SAME_PERIOD", 33,
             "Survei payroll swasta ADP mengukur bulan yang sama dengan NFP dan dirilis ±2 hari sebelum NFP.",
             release_rule="PREV_MONTH", calendar_keywords=["adp non-farm", "adp nonfarm", "adp employment"])
I_ISM_SRV_EMP = _ind("ISM_SRV_EMP", "ISM Services Employment", "CALENDAR", "CAL_ISM_SRV_EMP", "monthly", "SAME_PERIOD", 34,
                     "Sub-indeks ketenagakerjaan ISM Jasa bulan referensi yang sama (sektor jasa ±80% payroll).",
                     release_rule="PREV_MONTH", calendar_keywords=["ism services employment"])
I_ISM_MFG_EMP = _ind("ISM_MFG_EMP", "ISM Manufacturing Employment", "CALENDAR", "CAL_ISM_MFG_EMP", "monthly", "SAME_PERIOD", 31,
                     "Sub-indeks ketenagakerjaan ISM Manufaktur bulan referensi yang sama; terbit hari kerja pertama bulan berikutnya.",
                     release_rule="PREV_MONTH", calendar_keywords=["ism manufacturing employment"])
I_ICSA_SURVEY = _ind("ICSA", "Initial Jobless Claims (minggu survei)", "FRED", "ICSA", "weekly", "SURVEY_WEEK", 5,
                     "BLS mengukur payroll pada periode gaji yang mencakup tanggal 12; klaim minggu tersebut paling relevan.",
                     release_rule="WEEK_ENDING_PREV_SATURDAY", calendar_keywords=["unemployment claims", "jobless claims"])
I_CCSA_SURVEY = _ind("CCSA", "Continuing Jobless Claims (minggu survei)", "FRED", "CCSA", "weekly", "SURVEY_WEEK", 12,
                     "Klaim lanjutan pada minggu survei (mencakup tanggal 12) mencerminkan stok pengangguran saat survei BLS.",
                     release_rule="WEEK_ENDING_TWO_SATURDAYS_PRIOR", calendar_keywords=["continuing claims"])
I_JOLTS = _ind("JTSJOL", "JOLTS Job Openings", "FRED", "JTSJOL", "monthly", "LATEST_LAGGED", 62,
               "JOLTS terbit ±5 minggu setelah bulan referensi berakhir; dipakai periode terbaru yang benar-benar tersedia sebelum rilis.",
               release_rule="TWO_MONTHS_PRIOR", calendar_keywords=["jolts"])
I_JOLTS_HIRES = _ind("JTSHIL", "JOLTS Hires", "FRED", "JTSHIL", "monthly", "LATEST_LAGGED", 62,
                     "Perekrutan aktual JOLTS (publication lag ±5 minggu) — periode terbaru yang tersedia sebelum rilis target.",
                     release_rule="TWO_MONTHS_PRIOR")
I_JOLTS_QUITS = _ind("JTSQUL", "JOLTS Quits", "FRED", "JTSQUL", "monthly", "LATEST_LAGGED", 62,
                     "Pengunduran diri sukarela JOLTS (publication lag ±5 minggu) — periode terbaru yang tersedia sebelum rilis target.",
                     release_rule="TWO_MONTHS_PRIOR")
I_CHALLENGER = _ind("CHALLENGER", "Challenger Job Cuts", "CALENDAR", "CAL_CHALLENGER", "monthly", "SAME_PERIOD", 34,
                    "Pengumuman PHK bulan referensi yang sama, terbit ±1 hari sebelum NFP.",
                    release_rule="PREV_MONTH", calendar_keywords=["challenger job cuts", "challenger"])
I_CB_CONF = _ind("CB_CONF", "CB Consumer Confidence (Labor Differential)", "CALENDAR", "UNAVAIL_CB_JOBS", "monthly", "SAME_PERIOD", 27,
                 "Survei Conference Board dirilis Selasa terakhir bulan yang SAMA dengan yang diukur; komponen Jobs Plentiful vs Hard to Get.",
                 release_rule="SAME_MONTH", calendar_keywords=["cb consumer confidence", "consumer confidence"])
I_UMCSENT = _ind("UMCSENT", "UMich Consumer Sentiment", "FRED", "UMCSENT", "monthly", "SAME_PERIOD", 28,
                 "Survei UMich mengukur bulan yang sama dengan bulan rilisnya (prelim pertengahan bulan, final akhir bulan).",
                 release_rule="SAME_MONTH", calendar_keywords=["uom consumer sentiment", "michigan consumer sentiment"])
I_NFIB = _ind("NFIB", "NFIB Small Business Hiring Plans", "CALENDAR", "CAL_NFIB_HIRING", "monthly", "SAME_PERIOD", 40,
              "Rencana perekrutan UKM bulan referensi yang sama; umumnya terbit setelah NFP sehingga sering berstatus LAGGED.",
              release_rule="PREV_MONTH", calendar_keywords=["nfib"])
I_AWH = _ind("AWHAETP", "Average Weekly Hours (Private)", "FRED", "AWHAETP", "monthly", "LATEST_LAGGED", 36,
             "Diterbitkan BERSAMA laporan NFP, sehingga nilai periode target tidak pernah tersedia sebelum rilis; dipakai periode sebelumnya.",
             release_rule="PREV_MONTH")
I_TEMP = _ind("TEMPHELPS", "Temporary Help Services Employment", "FRED", "TEMPHELPS", "monthly", "LATEST_LAGGED", 36,
              "Bagian dari laporan NFP; nilai periode target terbit bersamaan dengan target, jadi hanya periode sebelumnya yang valid.",
              release_rule="PREV_MONTH")
I_INDEED = _ind("IHLIDXUS", "Indeed Job Postings Index", "FRED", "IHLIDXUS", "daily", "PERIOD_AVERAGE", 7,
                "Rata-rata indeks lowongan Indeed di dalam bulan referensi target (bukan nilai terbaru bulan berikutnya).")
I_PHILLY = _ind("PHILLY", "Philly Fed Business Activity", "FRED", "GACDFSA066MSFRBPHI", "monthly", "SAME_PERIOD", 20,
                "Survei Philly Fed mengukur bulan yang sama dengan bulan rilisnya (Kamis ke-3).",
                release_rule="SAME_MONTH", calendar_keywords=["philly fed"])

# Inflation block
I_PPI_YOY = _ind("PPI_YOY", "PPI Final Demand (YoY)", "FRED", "WPSFD49207", "monthly", "SAME_PERIOD", 44,
                 "PPI bulan referensi yang sama; terbit di sekitar rilis CPI sehingga bisa MATCHED atau LAGGED tergantung jadwal.",
                 release_rule="PREV_MONTH", calendar_keywords=["ppi y/y", "ppi"], transform="yoy")
I_PPI_MOM = _ind("PPI_MOM", "PPI Final Demand (MoM / Tekanan Produsen)", "FRED", "WPSFD49207", "monthly", "SAME_PERIOD", 44,
                 "Tekanan PPI pada bulan referensi yang sama — pass-through biaya produsen ke CPI MoM.",
                 release_rule="PREV_MONTH", calendar_keywords=["ppi m/m", "ppi"], transform="mom")
I_CORE_PPI_YOY = _ind("CORE_PPI_YOY", "Core PPI (YoY)", "FRED", "WPSFD4131", "monthly", "SAME_PERIOD", 44,
                      "Core PPI bulan referensi yang sama (ex food & energy).",
                      release_rule="PREV_MONTH", calendar_keywords=["core ppi"], transform="yoy")
I_CORE_PPI_MOM = _ind("CORE_PPI_MOM", "Core PPI (MoM / Tekanan Produsen Inti)", "FRED", "WPSFD4131", "monthly", "SAME_PERIOD", 44,
                      "Tekanan Core PPI pada bulan referensi yang sama.",
                      release_rule="PREV_MONTH", calendar_keywords=["core ppi m/m", "core ppi"], transform="mom")
I_IMPORT_YOY = _ind("IMPORT_YOY", "Import Price Index (YoY)", "FRED", "IR", "monthly", "SAME_PERIOD", 45,
                    "Harga impor bulan referensi yang sama; biasanya terbit setelah CPI sehingga sering LAGGED.",
                    release_rule="PREV_MONTH", calendar_keywords=["import prices"], transform="yoy")
I_IMPORT_MOM = _ind("IMPORT_MOM", "Import Price Index (MoM / Harga Impor)", "FRED", "IR", "monthly", "SAME_PERIOD", 45,
                    "Tekanan harga impor pada bulan referensi yang sama.",
                    release_rule="PREV_MONTH", calendar_keywords=["import prices m/m", "import prices"], transform="mom")
I_ISM_MFG_PRICES = _ind("ISM_MFG_PRICES", "ISM Manufacturing Prices Paid", "CALENDAR", "CAL_ISM_MFG_PRICES", "monthly", "SAME_PERIOD", 31,
                        "Harga input manufaktur bulan referensi yang sama; terbit hari kerja pertama bulan berikutnya (sebelum CPI).",
                        release_rule="PREV_MONTH", calendar_keywords=["ism manufacturing prices paid", "ism manufacturing prices"])
I_ISM_SRV_PRICES = _ind("ISM_SRV_PRICES", "ISM Services Prices Paid", "CALENDAR", "CAL_ISM_SRV_PRICES", "monthly", "SAME_PERIOD", 34,
                        "Harga input sektor jasa bulan referensi yang sama; terbit hari kerja ketiga bulan berikutnya (sebelum CPI).",
                        release_rule="PREV_MONTH", calendar_keywords=["ism services prices paid", "ism services prices"])
I_WTI = _ind("WTI", "WTI Crude Oil (rata-rata bulan referensi)", "FRED", "DCOILWTICO", "daily", "PERIOD_AVERAGE", 1,
             "Harga energi yang masuk CPI adalah rata-rata selama bulan referensi — bukan harga terbaru saat rilis.")
I_GASOLINE = _ind("GASOLINE", "US Regular Gasoline (rata-rata bulan referensi)", "FRED", "GASREGW", "weekly", "PERIOD_AVERAGE", 1,
                  "Komponen bensin CPI disurvei sepanjang bulan referensi; dipakai rata-rata mingguan di bulan tersebut.")
I_NATGAS = _ind("NATGAS", "Henry Hub Natural Gas (rata-rata bulan referensi)", "FRED", "DHHNGSP", "daily", "PERIOD_AVERAGE", 1,
                "Harga gas alam bulan referensi (komponen utilitas gas CPI energi).")
I_FOOD = _ind("FOOD", "CPI Food (YoY)", "FRED", "CPIUFDSL", "monthly", "LATEST_LAGGED", 43,
              "Komponen CPI Food terbit BERSAMA CPI, sehingga hanya periode sebelumnya yang valid sebagai input (anti-leakage).", transform="yoy")
I_RENT = _ind("RENT", "CPI Rent of Primary Residence (YoY)", "FRED", "CUSR0000SEHA", "monthly", "LATEST_LAGGED", 43,
              "Komponen shelter CPI terbit bersama CPI; periode sebelumnya dipakai sebagai tren shelter (lag struktural).", transform="yoy")
I_OER = _ind("OER", "Owners' Equivalent Rent (YoY)", "FRED", "CUSR0000SEHC", "monthly", "LATEST_LAGGED", 43,
             "OER terbit bersama CPI; periode sebelumnya dipakai (persistensi shelter sangat tinggi).", transform="yoy")
I_AHE = _ind("AHE", "Average Hourly Earnings (YoY)", "FRED", "CES0500000003", "monthly", "SAME_PERIOD", 36,
             "Upah bulan referensi yang sama terbit bersama NFP (awal bulan berikutnya), sebelum CPI.",
             release_rule="PREV_MONTH", calendar_keywords=["average hourly earnings"], transform="yoy")
I_ECI = _ind("ECI", "Employment Cost Index — Wages (YoY)", "FRED", "ECIWAG", "quarterly", "QUARTER_CONTAINING", 120,
             "ECI kuartalan: dipakai kuartal yang mencakup bulan referensi bila sudah terbit, jika belum kuartal sebelumnya (LAGGED).",
             release_rule="PREV_QUARTER", calendar_keywords=["employment cost index"], transform="yoy")
I_MICH = _ind("MICH", "UMich 1Y Inflation Expectations", "FRED", "MICH", "monthly", "SAME_PERIOD", 28,
              "Ekspektasi inflasi konsumen bulan yang sama (survei UMich mengukur bulan rilisnya).",
              release_rule="SAME_MONTH", calendar_keywords=["uom inflation expectations"])
I_EXPINF = _ind("EXPINF1YR", "1Y Expected Inflation (Cleveland Fed model)", "FRED", "EXPINF1YR", "monthly", "SAME_PERIOD", 15,
                "Ekspektasi inflasi 1 tahun model Fed untuk bulan referensi yang sama.")
I_BREAKEVEN = _ind("T5YIE", "5Y Breakeven Inflation (rata-rata bulan referensi)", "FRED", "T5YIE", "daily", "PERIOD_AVERAGE", 1,
                   "Ekspektasi inflasi pasar obligasi, dirata-rata di dalam bulan referensi.")
I_COMMODITY = _ind("COMMODITY", "Global Commodity Price Index (YoY)", "FRED", "PALLFNFINDEXM", "monthly", "SAME_PERIOD", 45,
                   "Indeks harga komoditas global bulan referensi yang sama (terbit lambat, sering LAGGED).", transform="yoy")


def _hist(key: str, name: str, target_metric: str, alignment: str, reason: str) -> Dict[str, Any]:
    return _ind(key, name, "TARGET_HISTORY", f"HIST:{target_metric}", "monthly" if "GDP" not in target_metric else "quarterly",
                alignment, 0, reason)


I_BASE_EFFECT_HEADLINE = _ind("BASE_EFFECT", "Base Effect (MoM t-12 yang keluar dari YoY)", "DERIVED", "BASE:CPI_MOM", "monthly",
                              "HISTORY", 0,
                              "YoY bulan target = YoY bulan lalu + MoM bulan target − MoM 12 bulan lalu (≈). MoM t-12 adalah base effect.")
I_BASE_EFFECT_CORE = _ind("BASE_EFFECT", "Base Effect Core (MoM t-12 yang keluar dari YoY)", "DERIVED", "BASE:CORE_CPI_MOM", "monthly",
                          "HISTORY", 0,
                          "Core YoY bulan target ≈ Core YoY bulan lalu + Core MoM target − Core MoM 12 bulan lalu (base effect).")


def _cpi_indicators(model: str) -> List[Dict[str, Any]]:
    is_mom = model.endswith("MOM")
    is_core = model.startswith("CORE")
    inds: List[Dict[str, Any]] = []
    inds += [I_PPI_MOM, I_CORE_PPI_MOM, I_IMPORT_MOM] if is_mom else [I_PPI_YOY, I_CORE_PPI_YOY, I_IMPORT_YOY]
    inds += [I_ISM_MFG_PRICES, I_ISM_SRV_PRICES, I_WTI, I_GASOLINE, I_NATGAS, I_FOOD, I_RENT, I_OER,
             I_AHE, I_ECI, I_MICH, I_EXPINF, I_BREAKEVEN, I_COMMODITY]
    sfx = "MOM" if is_mom else "YOY"
    inds.append(_hist("HIST_CPI", f"Historical Headline CPI ({sfx})", f"CPI_{sfx}", "HISTORY",
                      "Riwayat rilis Headline CPI sebelum tanggal rilis target (tren & persistensi)."))
    inds.append(_hist("HIST_CORE_CPI", f"Historical Core CPI ({sfx})", f"CORE_CPI_{sfx}", "HISTORY",
                      "Riwayat rilis Core CPI sebelum tanggal rilis target (tren inti & persistensi)."))
    if not is_mom:
        inds.append(I_BASE_EFFECT_CORE if is_core else I_BASE_EFFECT_HEADLINE)
    return inds


def _event(
    event_id: str,
    name: str,
    category: str,
    target_metric: Optional[str],
    frequency: str,
    reference_rule: str,
    release_schedule: str,
    typical_release_lag_days: int,
    approach: str,
    comparison_basis: str,
    indicators: List[Dict[str, Any]],
    calendar_keywords: List[str],
    notes: str,
    stale_after_periods: int = 2,
) -> Dict[str, Any]:
    return {
        "event_id": event_id,
        "name": name,
        "category": category,
        "target_metric": target_metric,
        "frequency": frequency,
        "reference_rule": reference_rule,
        "release_schedule": release_schedule,
        "typical_release_lag_days": typical_release_lag_days,
        "approach": approach,
        "comparison_basis": comparison_basis,
        "lookback_candidates_months": LOOKBACK_CANDIDATES_MONTHS,
        "lag_candidates_periods": LAG_CANDIDATES_PERIODS,
        "stale_after_periods": stale_after_periods,
        "calendar_keywords": calendar_keywords,
        "notes": notes,
        "indicators": indicators,
    }


EVENT_REFERENCE_RULES: Dict[str, Dict[str, Any]] = {}


def _register(cfg: Dict[str, Any]) -> None:
    EVENT_REFERENCE_RULES[cfg["event_id"]] = cfg


_register(_event(
    "NFP", "Non-Farm Payrolls", "NFP", "PAYEMS_MOM", "monthly", "PREV_MONTH", "BLS_NFP", 36,
    "Monthly reference period + BLS survey week (minggu yang mencakup tanggal 12)", "Perubahan payroll MoM (ribuan, SA)",
    [I_ADP, I_ISM_SRV_EMP, I_ISM_MFG_EMP, I_ICSA_SURVEY, I_CCSA_SURVEY, I_JOLTS, I_JOLTS_HIRES, I_JOLTS_QUITS,
     I_CHALLENGER, I_CB_CONF, I_UMCSENT, I_NFIB, I_AWH, I_TEMP, I_INDEED, I_PHILLY,
     _hist("HIST_NFP", "Historical NFP (rilis sebelumnya)", "PAYEMS_MOM", "HISTORY",
           "Riwayat NFP yang sudah dirilis sebelum tanggal rilis target (tidak pernah memakai nilai target).")],
    ["non-farm employment change", "non-farm payrolls", "nonfarm payrolls"],
    "Rilis = Jumat ke-3 setelah minggu survei (minggu yang mencakup tanggal 12) bulan referensi; mengukur bulan sebelumnya.",
))

for _model, _name, _metric, _basis, _kw in [
    ("CPI_MOM", "Headline CPI MoM", "CPI_MOM", "Perubahan indeks CPI-U SA bulan referensi vs bulan sebelumnya", ["cpi m/m"]),
    ("CPI_YOY", "Headline CPI YoY", "CPI_YOY", "Perubahan indeks CPI-U bulan referensi vs bulan yang sama tahun lalu + base effect", ["cpi y/y"]),
    ("CORE_CPI_MOM", "Core CPI MoM", "CORE_CPI_MOM", "Perubahan indeks Core CPI SA bulan referensi vs bulan sebelumnya", ["core cpi m/m"]),
    ("CORE_CPI_YOY", "Core CPI YoY", "CORE_CPI_YOY", "Perubahan indeks Core CPI bulan referensi vs bulan yang sama tahun lalu + base effect", ["core cpi y/y"]),
]:
    _register(_event(
        _model, _name, "CPI", _metric, "monthly", "PREV_MONTH", "TYPICAL_LAG", 43,
        "Monthly reference period" + (" + Year-over-year comparison + base effect" if _model.endswith("YOY") else " (basis SA MoM)"),
        _basis, _cpi_indicators(_model), _kw,
        "CPI dirilis ±hari ke-10–15 bulan berikutnya dan mengukur bulan sebelumnya. Lookback 1/3/6/12/24/36/60 bulan diuji via backtest.",
    ))

_HIST_PPI = _hist("HIST_PPI", "Historical PPI", "PPI_MOM", "HISTORY", "Riwayat PPI sebelum rilis target.")
_register(_event("PPI_MOM", "PPI MoM", "PPI", None, "monthly", "PREV_MONTH", "TYPICAL_LAG", 44,
                 "Monthly reference period", "Perubahan PPI Final Demand SA vs bulan sebelumnya",
                 [I_ISM_MFG_PRICES, I_ISM_SRV_PRICES, I_WTI, I_GASOLINE, I_NATGAS, I_IMPORT_MOM, I_COMMODITY, _HIST_PPI],
                 ["ppi m/m"], "PPI dirilis pertengahan bulan berikutnya untuk bulan sebelumnya."))
_register(_event("PPI_YOY", "PPI YoY", "PPI", None, "monthly", "PREV_MONTH", "TYPICAL_LAG", 44,
                 "Monthly reference period + Year-over-year comparison", "PPI Final Demand vs bulan yang sama tahun lalu",
                 [I_ISM_MFG_PRICES, I_WTI, I_GASOLINE, I_NATGAS, I_IMPORT_YOY, I_COMMODITY, _HIST_PPI],
                 ["ppi y/y"], "Analisis base effect PPI identik dengan CPI YoY (MoM t-12 keluar dari jendela 12 bulan)."))
_register(_event("CORE_PPI", "Core PPI MoM", "PPI", None, "monthly", "PREV_MONTH", "TYPICAL_LAG", 44,
                 "Monthly reference period", "Core PPI (ex food & energy) MoM",
                 [I_ISM_MFG_PRICES, I_ISM_SRV_PRICES, I_IMPORT_MOM, I_AHE, _HIST_PPI],
                 ["core ppi m/m"], "Core PPI mengecualikan pangan & energi sehingga indikator energi tidak dipakai."))

_HIST_PCE = _hist("HIST_PCE", "Historical PCE", "PCE_YOY", "HISTORY", "Riwayat PCE sebelum rilis target.")
_CPI_SAME = _ind("CPI_SAME", "Headline CPI bulan referensi yang sama", "TARGET_HISTORY", "HIST:CPI_YOY", "monthly", "SAME_PERIOD", 0,
                 "CPI bulan yang sama terbit ±2 minggu sebelum PCE — input utama PCE (komponen harga identik).")
_CORE_CPI_SAME = _ind("CORE_CPI_SAME", "Core CPI bulan referensi yang sama", "TARGET_HISTORY", "HIST:CORE_CPI_YOY", "monthly", "SAME_PERIOD", 0,
                      "Core CPI bulan yang sama sudah terbit sebelum PCE.")
_PCE_INDS = [_CPI_SAME, _CORE_CPI_SAME, I_PPI_YOY, I_IMPORT_YOY,
             _ind("PI", "Personal Income (MoM)", "FRED", "PI", "monthly", "LATEST_LAGGED", 58,
                  "Terbit bersama PCE — hanya periode sebelumnya yang valid."),
             _HIST_PCE]
_register(_event("PCE_MOM", "PCE Price Index MoM", "PCE", None, "monthly", "PREV_MONTH", "TYPICAL_LAG", 58,
                 "Monthly reference period", "PCE price index SA MoM", _PCE_INDS, ["pce price index m/m"],
                 "PCE dirilis akhir bulan berikutnya; CPI & PPI bulan yang sama sudah tersedia (MATCHED)."))
_register(_event("PCE_YOY", "PCE Price Index YoY", "PCE", "PCE_YOY", "monthly", "PREV_MONTH", "TYPICAL_LAG", 58,
                 "Monthly reference period + Year-over-year comparison", "PCE price index YoY", _PCE_INDS, ["pce price index y/y"],
                 "PCE dirilis akhir bulan berikutnya; CPI & PPI bulan yang sama sudah tersedia (MATCHED)."))
_register(_event("CORE_PCE", "Core PCE Price Index", "PCE", "CORE_PCE_YOY", "monthly", "PREV_MONTH", "TYPICAL_LAG", 58,
                 "Monthly reference period + Year-over-year comparison", "Core PCE YoY",
                 [_CORE_CPI_SAME, _CPI_SAME, I_CORE_PPI_YOY, I_IMPORT_YOY,
                  _hist("HIST_CORE_PCE", "Historical Core PCE", "CORE_PCE_YOY", "HISTORY", "Riwayat Core PCE sebelum rilis target.")],
                 ["core pce price index"], "Core PCE: indikator pangan & energi dikecualikan."))

_register(_event("FOMC_RATE", "FOMC Interest Rate Decision", "FOMC", "DFF_RATE", "fomc", "MEETING_DATE", "FOMC_CALENDAR", 0,
                 "Multi-period trend analysis (seluruh data yang terbit sebelum rapat)", "Level Fed Funds (rata-rata bulanan sebagai proksi historis)",
                 [_ind("CORE_PCE_TREND", "Core PCE (tren multi-periode)", "TARGET_HISTORY", "HIST:CORE_PCE_YOY", "monthly", "MULTI_PERIOD_TREND", 0,
                       "Indikator inflasi acuan FOMC — tren 3/6/12 bulan terakhir yang sudah terbit sebelum rapat."),
                  _ind("CPI_TREND", "Headline CPI (tren multi-periode)", "TARGET_HISTORY", "HIST:CPI_YOY", "monthly", "MULTI_PERIOD_TREND", 0,
                       "Tren inflasi CPI yang terbit sebelum rapat."),
                  _ind("UNRATE_TREND", "Unemployment Rate (tren)", "FRED", "UNRATE", "monthly", "MULTI_PERIOD_TREND", 36,
                       "Mandat ketenagakerjaan The Fed — tren tingkat pengangguran sebelum rapat."),
                  _ind("NFP_TREND", "NFP (tren 3 bulan)", "TARGET_HISTORY", "HIST:PAYEMS_MOM", "monthly", "MULTI_PERIOD_TREND", 0,
                       "Momentum payroll yang sudah dirilis sebelum rapat."),
                  _ind("DGS2", "US 2Y Treasury (rata-rata periode)", "FRED", "DGS2", "daily", "PERIOD_AVERAGE", 1,
                       "Ekspektasi pasar terhadap jalur suku bunga sebelum rapat."),
                  _ind("DFII10", "US 10Y Real Yield", "FRED", "DFII10", "daily", "PERIOD_AVERAGE", 1,
                       "Kondisi finansial riil sebelum rapat."),
                  _ind("T5YIE_F", "5Y Breakeven", "FRED", "T5YIE", "daily", "PERIOD_AVERAGE", 1,
                       "Ekspektasi inflasi pasar sebelum rapat."),
                  _ind("FEDWATCH", "CME FedWatch Implied Probabilities", "UNAVAILABLE", "UNAVAIL_CME_FEDWATCH", "daily", "SAME_PERIOD", 0,
                       "Data probabilitas CME berlisensi — tidak tersedia gratis, tidak dikarang.")],
                 ["federal funds rate", "fomc statement"],
                 "Referensi = tanggal rapat; FOMC menimbang tren multi-periode, bukan satu rilis. Jadwal rapat diambil dari kalender."))

_register(_event("GDP_QOQ", "GDP QoQ (Annualized)", "GDP", "GDPC1_QOQ", "quarterly", "PREV_QUARTER", "TYPICAL_LAG", 120,
                 "Quarterly reference period (bulan-bulan di dalam kuartal referensi)", "Real GDP QoQ SAAR",
                 [_ind("RETAIL_Q", "Retail Sales (bulan dalam kuartal)", "FRED", "RSAFS", "monthly", "MONTHS_IN_QUARTER", 46,
                       "Konsumsi barang di bulan-bulan kuartal referensi yang sudah terbit sebelum rilis GDP."),
                  _ind("INDPRO_Q", "Industrial Production (bulan dalam kuartal)", "FRED", "INDPRO", "monthly", "MONTHS_IN_QUARTER", 46,
                       "Output industri bulan-bulan kuartal referensi."),
                  _ind("DGORDER_Q", "Durable Goods Orders (bulan dalam kuartal)", "FRED", "DGORDER", "monthly", "MONTHS_IN_QUARTER", 56,
                       "Proksi investasi peralatan di kuartal referensi."),
                  _ind("HOUST_Q", "Housing Starts (bulan dalam kuartal)", "FRED", "HOUST", "monthly", "MONTHS_IN_QUARTER", 48,
                       "Proksi investasi residensial di kuartal referensi."),
                  _ind("PCE_SPEND_Q", "Personal Consumption (bulan dalam kuartal)", "FRED", "PCE", "monthly", "MONTHS_IN_QUARTER", 58,
                       "Konsumsi total bulan-bulan kuartal referensi (bulan ke-3 sering belum terbit saat advance GDP)."),
                  _ind("NFP_Q", "NFP (bulan dalam kuartal)", "TARGET_HISTORY", "HIST:PAYEMS_MOM", "monthly", "MONTHS_IN_QUARTER", 0,
                       "Pertumbuhan payroll bulan-bulan kuartal referensi."),
                  _ind("GDPNOW", "Atlanta Fed GDPNow", "UNAVAILABLE", "UNAVAIL_GDPNOW", "weekly", "SAME_PERIOD", 0,
                       "Tidak tersedia di FRED API gratis — tidak dikarang."),
                  _hist("HIST_GDP", "Historical GDP", "GDPC1_QOQ", "HISTORY", "Riwayat GDP kuartal sebelumnya.")],
                 ["advance gdp", "gdp q/q", "prelim gdp", "final gdp"],
                 "Rilis Jan/Feb/Mar mengukur Q4 tahun sebelumnya (advance/second/third), dst."))

_HIST_RETAIL = _hist("HIST_RETAIL", "Historical Retail Sales", "RETAIL_MOM", "HISTORY", "Riwayat retail sales sebelum rilis target.")
_RETAIL_INDS = [I_UMCSENT, I_GASOLINE, I_AHE,
                _ind("NFP_SAME", "NFP bulan yang sama", "TARGET_HISTORY", "HIST:PAYEMS_MOM", "monthly", "SAME_PERIOD", 0,
                     "Payroll bulan yang sama sudah terbit awal bulan berikutnya — sebelum Retail Sales."),
                _ind("ICSA_AVG", "Initial Claims (rata-rata bulan referensi)", "FRED", "ICSA", "weekly", "PERIOD_AVERAGE", 5,
                     "Rata-rata klaim mingguan di dalam bulan referensi."),
                _HIST_RETAIL]
_register(_event("RETAIL_SALES", "Retail Sales MoM", "RETAIL", None, "monthly", "PREV_MONTH", "TYPICAL_LAG", 45,
                 "Monthly reference period", "Advance retail sales SA MoM", _RETAIL_INDS, ["retail sales m/m"],
                 "Retail Sales dirilis ±hari ke-15 bulan berikutnya."))
_register(_event("CORE_RETAIL_SALES", "Core Retail Sales MoM", "RETAIL", None, "monthly", "PREV_MONTH", "TYPICAL_LAG", 45,
                 "Monthly reference period", "Retail sales ex autos SA MoM", [i for i in _RETAIL_INDS if i["key"] != "GASOLINE"] + [I_GASOLINE],
                 ["core retail sales m/m"], "Core (ex autos) tetap sensitif terhadap harga bensin (SPBU termasuk)."))

_register(_event("UNEMPLOYMENT_RATE", "Unemployment Rate", "NFP", None, "monthly", "PREV_MONTH", "BLS_NFP", 36,
                 "Monthly reference period + survey week (CPS minggu yang mencakup tanggal 12)", "Tingkat pengangguran U-3 SA",
                 [I_ICSA_SURVEY, I_CCSA_SURVEY, I_CB_CONF, I_JOLTS, I_UMCSENT,
                  _hist("HIST_UNRATE", "Historical Unemployment Rate", "UNRATE", "HISTORY", "Riwayat tingkat pengangguran.")],
                 ["unemployment rate"], "Dirilis bersama NFP; survei rumah tangga CPS juga memakai minggu yang mencakup tanggal 12."))

_register(_event("ADP_EMPLOYMENT", "ADP Employment Change", "NFP", None, "monthly", "PREV_MONTH", "ADP_BEFORE_NFP", 33,
                 "Monthly reference period", "Perubahan payroll swasta ADP",
                 [I_ICSA_SURVEY, I_CCSA_SURVEY, I_ISM_MFG_EMP, I_CB_CONF, I_PHILLY,
                  _hist("HIST_ADP", "Historical ADP", "ADP", "HISTORY", "Riwayat ADP (hanya snapshot kalender — arsip gratis terbatas).")],
                 ["adp non-farm", "adp employment"], "ADP dirilis Rabu sebelum NFP, mengukur bulan sebelumnya."))

_register(_event("JOLTS", "JOLTS Job Openings", "NFP", None, "monthly", "TWO_MONTHS_PRIOR", "TYPICAL_LAG", 64,
                 "Monthly reference period + publication lag adjustment (±5 minggu)", "Level lowongan kerja",
                 [I_INDEED,
                  _ind("NFP_JOLTS", "NFP bulan referensi yang sama", "TARGET_HISTORY", "HIST:PAYEMS_MOM", "monthly", "SAME_PERIOD", 0,
                       "NFP bulan yang sama sudah terbit sebelum JOLTS."),
                  _ind("ICSA_JOLTS", "Initial Claims (rata-rata bulan referensi)", "FRED", "ICSA", "weekly", "PERIOD_AVERAGE", 5,
                       "Rata-rata klaim di bulan referensi JOLTS."),
                  _hist("HIST_JOLTS", "Historical JOLTS", "JTSJOL", "HISTORY", "Riwayat JOLTS.")],
                 ["jolts job openings"], "Rilis di bulan M mengukur bulan M-2 (bukan M-1)."))

_register(_event("INITIAL_CLAIMS", "Initial Jobless Claims", "CLAIMS", None, "weekly", "WEEK_ENDING_PREV_SATURDAY", "WEEKLY_CLAIMS", 5,
                 "Weekly reference period", "Klaim awal SA minggu yang berakhir Sabtu sebelumnya",
                 [_ind("CCSA_PREV", "Continuing Claims (minggu sebelumnya)", "FRED", "CCSA", "weekly", "LATEST_LAGGED", 12,
                       "Klaim lanjutan terbit dengan lag 1 minggu tambahan — dipakai minggu terbaru yang tersedia."),
                  _hist("HIST_ICSA", "Historical Initial Claims (4 minggu)", "ICSA", "HISTORY", "Rata-rata 4 minggu & tren musiman.")],
                 ["unemployment claims", "initial jobless claims"], "Dirilis Kamis untuk minggu yang berakhir Sabtu sebelumnya."))
_register(_event("CONTINUING_CLAIMS", "Continuing Jobless Claims", "CLAIMS", None, "weekly", "WEEK_ENDING_TWO_SATURDAYS_PRIOR", "WEEKLY_CLAIMS", 12,
                 "Weekly reference period", "Klaim lanjutan SA (lag 1 minggu lebih panjang dari klaim awal)",
                 [_ind("ICSA_SAME_WEEK", "Initial Claims minggu yang sama", "FRED", "ICSA", "weekly", "SAME_PERIOD", 5,
                       "Klaim awal untuk minggu yang sama sudah terbit seminggu sebelumnya (MATCHED)."),
                  _hist("HIST_CCSA", "Historical Continuing Claims", "CCSA", "HISTORY", "Riwayat klaim lanjutan.")],
                 ["continuing claims"], "Rilis Kamis mengukur minggu yang berakhir dua Sabtu sebelumnya."))

_register(_event("ISM_MFG_PMI", "ISM Manufacturing PMI", "ISM", None, "monthly", "PREV_MONTH", "FIRST_BUSINESS_DAY", 31,
                 "Monthly reference period", "Indeks difusi PMI manufaktur",
                 [I_PHILLY,
                  _ind("EMPIRE", "Empire State Manufacturing", "CALENDAR", None, "monthly", "SAME_PERIOD", 15,
                       "Survei NY Fed bulan yang sama (terbit pertengahan bulan).", release_rule="SAME_MONTH",
                       calendar_keywords=["empire state manufacturing"]),
                  _ind("INDPRO_LAG", "Industrial Production", "FRED", "INDPRO", "monthly", "LATEST_LAGGED", 46,
                       "Output industri terbit pertengahan bulan berikutnya — dipakai periode terbaru yang tersedia."),
                  _hist("HIST_ISM_MFG", "Historical ISM Manufacturing", "ISM_MFG", "HISTORY", "Riwayat ISM (snapshot kalender).")],
                 ["ism manufacturing pmi"], "Terbit hari kerja pertama bulan berikutnya."))
_register(_event("ISM_SRV_PMI", "ISM Services PMI", "ISM", None, "monthly", "PREV_MONTH", "THIRD_BUSINESS_DAY", 34,
                 "Monthly reference period", "Indeks difusi PMI jasa",
                 [_ind("ISM_MFG_SAME", "ISM Manufacturing bulan yang sama", "CALENDAR", None, "monthly", "SAME_PERIOD", 31,
                       "ISM Manufaktur bulan yang sama terbit 2 hari kerja lebih awal.", release_rule="PREV_MONTH",
                       calendar_keywords=["ism manufacturing pmi"]),
                  I_UMCSENT, I_PHILLY,
                  _hist("HIST_ISM_SRV", "Historical ISM Services", "ISM_SRV", "HISTORY", "Riwayat ISM Jasa (snapshot kalender).")],
                 ["ism services pmi"], "Terbit hari kerja ketiga bulan berikutnya."))
_register(_event("CONSUMER_CONFIDENCE", "CB Consumer Confidence", "SENTIMENT", None, "monthly", "SAME_MONTH", "LAST_TUESDAY_SAME_MONTH", 27,
                 "Monthly reference period (bulan yang sama dengan bulan rilis)", "Indeks kepercayaan konsumen Conference Board",
                 [I_UMCSENT, I_GASOLINE,
                  _ind("ICSA_CONF", "Initial Claims (rata-rata bulan berjalan)", "FRED", "ICSA", "weekly", "PERIOD_AVERAGE", 5,
                       "Klaim mingguan di bulan yang sama yang sudah terbit sebelum rilis."),
                  _hist("HIST_CB", "Historical CB Confidence", "CB_CONF", "HISTORY", "Riwayat (snapshot kalender).")],
                 ["cb consumer confidence"], "Dirilis Selasa terakhir bulan berjalan dan MENGUKUR bulan yang sama (bukan bulan sebelumnya)."))

# Mapping between DB target metrics and their reference period rule set
TARGET_METRIC_TO_EVENT: Dict[str, str] = {
    cfg["target_metric"]: eid for eid, cfg in EVENT_REFERENCE_RULES.items() if cfg.get("target_metric")
}


def get_event_rules(event_id: str) -> Optional[Dict[str, Any]]:
    return EVENT_REFERENCE_RULES.get(event_id)


def get_indicator_rule(event_id: str, indicator_key: str) -> Optional[Dict[str, Any]]:
    cfg = EVENT_REFERENCE_RULES.get(event_id)
    if not cfg:
        return None
    for ind in cfg["indicators"]:
        if ind["key"] == indicator_key:
            return ind
    return None


def list_rules_catalog() -> List[Dict[str, Any]]:
    """Serializable rule catalog for the dashboard (all high-impact events)."""
    out: List[Dict[str, Any]] = []
    for eid, cfg in EVENT_REFERENCE_RULES.items():
        out.append({
            "event_id": eid,
            "name": cfg["name"],
            "category": cfg["category"],
            "target_metric": cfg["target_metric"],
            "backtestable": cfg["target_metric"] is not None,
            "frequency": cfg["frequency"],
            "reference_rule": cfg["reference_rule"],
            "release_schedule": cfg["release_schedule"],
            "approach": cfg["approach"],
            "comparison_basis": cfg["comparison_basis"],
            "lookback_candidates_months": cfg["lookback_candidates_months"],
            "notes": cfg["notes"],
            "indicators": [
                {
                    "key": i["key"], "name": i["name"], "source": i["source"], "series_id": i["series_id"],
                    "frequency": i["frequency"], "alignment": i["alignment"], "release_rule": i["release_rule"],
                    "pub_lag_days": i["pub_lag_days"], "reason": i["reason"],
                }
                for i in cfg["indicators"]
            ],
        })
    return out
