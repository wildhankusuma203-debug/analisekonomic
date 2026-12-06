"""
Economic Reference Period Engine — Core Period Math, Alignment & Classification.

Guarantees:
1. Strict separation between `publication_date` (when data becomes known) and
   `reference_period` (economic period measured).
2. Zero hardcoded dates: release dates, reference periods, and BLS survey weeks
   are computed dynamically from official cadence rules or live calendar timestamps.
3. Strict anti-leakage invariant: `publication_date < data_availability_cutoff`
   and `indicator_reference_period <= target_reference_period`.
4. Exact 6-state relevance classification:
   MATCHED PERIOD | LAGGED DATA | HISTORICAL CONTEXT | AWAITING RELEASE | UNAVAILABLE | STALE DATA
"""

import calendar
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .configs import (
    EVENT_REFERENCE_RULES,
    RELEVANCE_STATUSES,
    get_event_rules,
    get_indicator_rule,
)


# ---------------------------------------------------------------------------
# Date & Period Helpers (Zero Hardcoding)
# ---------------------------------------------------------------------------
def shift_month(year: int, month: int, delta: int) -> Tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta
    return total // 12, (total % 12) + 1


def format_ym(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def parse_iso_date(raw: Optional[str]) -> Optional[date]:
    if not raw:
        return None
    s = str(raw).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            return None
    if len(s) == 7 and s[4] == "-":
        try:
            return date(int(s[:4]), int(s[5:7]), 1)
        except ValueError:
            return None
    return None


def parse_period_to_ym(period: Optional[str]) -> Optional[Tuple[int, int]]:
    if not period:
        return None
    s = str(period).strip()
    if len(s) >= 7 and s[4] == "-":
        if s[5:6].upper() == "Q" and len(s) >= 7:
            try:
                y = int(s[:4])
                q = int(s[6:7])
                return y, (q - 1) * 3 + 1
            except ValueError:
                return None
        try:
            return int(s[:4]), int(s[5:7])
        except ValueError:
            return None
    return None


def period_to_quarter(period: Optional[str]) -> Optional[str]:
    if not period:
        return None
    s = str(period).strip()
    if "-Q" in s.upper():
        return s.upper()[:7]
    ym = parse_period_to_ym(s)
    if not ym:
        return None
    q = ((ym[1] - 1) // 3) + 1
    return f"{ym[0]:04d}-Q{q}"


def months_in_quarter(quarter_str: str) -> List[str]:
    s = quarter_str.strip().upper()
    if "-Q" not in s:
        return []
    try:
        y = int(s[:4])
        q = int(s.split("-Q")[1][:1])
        start_m = (q - 1) * 3 + 1
        return [format_ym(y, start_m + i) for i in range(3)]
    except (ValueError, IndexError):
        return []


def month_bounds(year: int, month: int) -> Tuple[date, date]:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def months_diff(period_a: Optional[str], period_b: Optional[str]) -> Optional[int]:
    """Return (period_a - period_b) in months. Positive if period_a is newer."""
    ym_a = parse_period_to_ym(period_a)
    ym_b = parse_period_to_ym(period_b)
    if not ym_a or not ym_b:
        return None
    return (ym_a[0] * 12 + ym_a[1]) - (ym_b[0] * 12 + ym_b[1])


def quarters_diff(q_a: Optional[str], q_b: Optional[str]) -> Optional[int]:
    qa = period_to_quarter(q_a)
    qb = period_to_quarter(q_b)
    if not qa or not qb:
        return None
    try:
        ya, na = int(qa[:4]), int(qa[6])
        yb, nb = int(qb[:4]), int(qb[6])
        return (ya * 4 + na) - (yb * 4 + nb)
    except (ValueError, IndexError):
        return None


def get_bls_survey_week(year: int, month: int) -> Dict[str, str]:
    """
    Compute the official BLS establishment & CPS survey reference week for (year, month):
    the Sunday–Saturday week that includes the 12th day of the reference month.
    FRED weekly claims (ICSA/CCSA) are dated by their week-ending Saturday.
    """
    d12 = date(year, month, 12)
    days_to_saturday = (5 - d12.weekday()) % 7
    week_ending_sat = d12 + timedelta(days=days_to_saturday)
    week_start_sun = week_ending_sat - timedelta(days=6)
    return {
        "reference_month": format_ym(year, month),
        "twelfth_date": d12.isoformat(),
        "week_start": week_start_sun.isoformat(),
        "week_ending_saturday": week_ending_sat.isoformat(),
    }


def get_month_saturdays(year: int, month: int) -> List[date]:
    """Return all week-ending Saturdays falling inside (year, month) in ascending order."""
    d_start, d_end = month_bounds(year, month)
    offset = (5 - d_start.weekday()) % 7
    cur = d_start + timedelta(days=offset)
    out: List[date] = []
    while cur <= d_end:
        out.append(cur)
        cur += timedelta(days=7)
    return out


def compute_bls_nfp_release_date(ref_year: int, ref_month: int) -> date:
    """
    Official BLS Employment Situation release rule:
    3rd Friday after the conclusion of the survey reference week (week including the 12th).
    Usually the 1st Friday of the following month (occasionally the 2nd Friday when the 12th is late).
    """
    sat = date.fromisoformat(get_bls_survey_week(ref_year, ref_month)["week_ending_saturday"])
    return sat + timedelta(days=20)


def _nth_business_day(year: int, month: int, n: int) -> date:
    d = date(year, month, 1)
    count = 0
    while True:
        if d.weekday() < 5:
            count += 1
            if count == n:
                return d
        d += timedelta(days=1)


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    _, d_end = month_bounds(year, month)
    offset = (d_end.weekday() - weekday) % 7
    return d_end - timedelta(days=offset)


def derive_reference_period(release_date: date, reference_rule: str) -> str:
    """
    Map an official release date to the economic reference period it measures.
    Explicitly avoids the broken assumption that every release in month M measures M-1.
    """
    rule = (reference_rule or "PREV_MONTH").upper()
    if rule == "PREV_MONTH":
        y, m = shift_month(release_date.year, release_date.month, -1)
        return format_ym(y, m)
    if rule == "SAME_MONTH":
        return format_ym(release_date.year, release_date.month)
    if rule == "TWO_MONTHS_PRIOR":
        y, m = shift_month(release_date.year, release_date.month, -2)
        return format_ym(y, m)
    if rule == "PREV_QUARTER":
        q_cur = ((release_date.month - 1) // 3) + 1
        if q_cur == 1:
            return f"{release_date.year - 1:04d}-Q4"
        return f"{release_date.year:04d}-Q{q_cur - 1}"
    if rule == "WEEK_ENDING_PREV_SATURDAY":
        days_back = (release_date.weekday() - 5) % 7
        if days_back == 0:
            days_back = 7
        return (release_date - timedelta(days=days_back)).isoformat()
    if rule == "WEEK_ENDING_TWO_SATURDAYS_PRIOR":
        days_back = (release_date.weekday() - 5) % 7
        if days_back == 0:
            days_back = 7
        return (release_date - timedelta(days=days_back + 7)).isoformat()
    if rule == "MEETING_DATE":
        return release_date.isoformat()
    return format_ym(release_date.year, release_date.month)


def estimate_publication_date(obs_period: str, frequency: str, pub_lag_days: int) -> str:
    """
    Estimate publication date strictly AFTER the reference period when exact vintage date
    is unavailable. Monthly/quarterly lag counts from the 1st day of the reference period;
    weekly/daily lag counts from the observation date.
    """
    freq = (frequency or "monthly").lower()
    if freq in ("quarterly", "kuartalan"):
        ym = parse_period_to_ym(obs_period)
        if ym:
            return (date(ym[0], ym[1], 1) + timedelta(days=max(1, int(pub_lag_days)))).isoformat()
    if freq in ("monthly", "bulanan"):
        ym = parse_period_to_ym(obs_period)
        if ym:
            return (date(ym[0], ym[1], 1) + timedelta(days=max(1, int(pub_lag_days)))).isoformat()
    d = parse_iso_date(obs_period)
    if d:
        return (d + timedelta(days=max(1, int(pub_lag_days)))).isoformat()
    return str(obs_period)


def normalize_obs_reference_period(raw_period: str, frequency: str) -> str:
    """Normalise an observation period string to YYYY-MM, YYYY-QN, or YYYY-MM-DD."""
    freq = (frequency or "monthly").lower()
    if freq in ("monthly", "bulanan"):
        ym = parse_period_to_ym(raw_period)
        return format_ym(ym[0], ym[1]) if ym else str(raw_period)
    if freq in ("quarterly", "kuartalan"):
        q = period_to_quarter(raw_period)
        return q or str(raw_period)
    d = parse_iso_date(raw_period)
    return d.isoformat() if d else str(raw_period)


def resolve_target_context(
    event_id: str,
    as_of_date: Optional[date] = None,
    cal_event: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Determine the active target event's release_date, official reference_period,
    data_availability_cutoff, and (for NFP/Unemployment) BLS survey reference week.
    Never hardcodes dates; prefers live calendar schedule when available.
    """
    cfg = get_event_rules(event_id)
    if not cfg:
        raise ValueError(f"Unknown event_id: {event_id}")

    today = as_of_date or datetime.now(timezone.utc).date()
    rel_date: Optional[date] = None
    schedule_basis = "estimated"

    if cal_event:
        cal_d = parse_iso_date(cal_event.get("wib_iso") or cal_event.get("date_raw"))
        if cal_d:
            rel_date = cal_d
            schedule_basis = "calendar"

    if rel_date is None:
        sched = cfg["release_schedule"]
        if sched == "BLS_NFP":
            # Find the upcoming (or current-day) BLS NFP release
            prev_y, prev_m = shift_month(today.year, today.month, -1)
            cand = compute_bls_nfp_release_date(prev_y, prev_m)
            if cand < today:
                cand = compute_bls_nfp_release_date(today.year, today.month)
            rel_date = cand
        elif sched == "ADP_BEFORE_NFP":
            prev_y, prev_m = shift_month(today.year, today.month, -1)
            cand = compute_bls_nfp_release_date(prev_y, prev_m) - timedelta(days=2)
            if cand < today:
                cand = compute_bls_nfp_release_date(today.year, today.month) - timedelta(days=2)
            rel_date = cand
        elif sched == "FIRST_BUSINESS_DAY":
            cand = _nth_business_day(today.year, today.month, 1)
            if cand < today:
                ny, nm = shift_month(today.year, today.month, 1)
                cand = _nth_business_day(ny, nm, 1)
            rel_date = cand
        elif sched == "THIRD_BUSINESS_DAY":
            cand = _nth_business_day(today.year, today.month, 3)
            if cand < today:
                ny, nm = shift_month(today.year, today.month, 1)
                cand = _nth_business_day(ny, nm, 3)
            rel_date = cand
        elif sched == "LAST_TUESDAY_SAME_MONTH":
            cand = _last_weekday_of_month(today.year, today.month, 1)
            if cand < today:
                ny, nm = shift_month(today.year, today.month, 1)
                cand = _last_weekday_of_month(ny, nm, 1)
            rel_date = cand
        elif sched == "WEEKLY_CLAIMS":
            days_to_thu = (3 - today.weekday()) % 7
            rel_date = today + timedelta(days=days_to_thu)
        elif sched == "FOMC_CALENDAR":
            # Dynamic proxy: next 3rd Wednesday (replaced automatically when calendar has FOMC)
            d1 = date(today.year, today.month, 1)
            first_wed = d1 + timedelta(days=(2 - d1.weekday()) % 7)
            cand = first_wed + timedelta(days=14)
            if cand < today:
                ny, nm = shift_month(today.year, today.month, 1)
                d1n = date(ny, nm, 1)
                cand = d1n + timedelta(days=(2 - d1n.weekday()) % 7 + 14)
            rel_date = cand
        else:
            # TYPICAL_LAG monthly or quarterly
            lag = int(cfg["typical_release_lag_days"])
            if cfg["frequency"] == "quarterly":
                q_cur = ((today.month - 1) // 3) + 1
                prev_q_y, prev_q = (today.year - 1, 4) if q_cur == 1 else (today.year, q_cur - 1)
                cand = date(prev_q_y, (prev_q - 1) * 3 + 1, 1) + timedelta(days=lag)
                if cand < today:
                    cand = date(today.year, (q_cur - 1) * 3 + 1, 1) + timedelta(days=lag)
                rel_date = cand
            else:
                # Monthly: if ref_rule is TWO_MONTHS_PRIOR, step back 2 months, else 1 month
                step = -2 if cfg["reference_rule"] == "TWO_MONTHS_PRIOR" else -1
                ry, rm = shift_month(today.year, today.month, step)
                cand = date(ry, rm, 1) + timedelta(days=lag)
                if cand < today:
                    ry2, rm2 = shift_month(ry, rm, 1)
                    cand = date(ry2, rm2, 1) + timedelta(days=lag)
                rel_date = cand

    ref_period = derive_reference_period(rel_date, cfg["reference_rule"])
    survey_week: Optional[Dict[str, str]] = None
    if event_id in ("NFP", "UNEMPLOYMENT_RATE", "ADP_EMPLOYMENT"):
        ym = parse_period_to_ym(ref_period)
        if ym:
            survey_week = get_bls_survey_week(ym[0], ym[1])

    return {
        "target_event": event_id,
        "event_name": cfg["name"],
        "category": cfg["category"],
        "frequency": cfg["frequency"],
        "reference_rule": cfg["reference_rule"],
        "release_date": rel_date.isoformat(),
        "reference_period": ref_period,
        "data_availability_cutoff": rel_date.isoformat(),
        "as_of_date": today.isoformat(),
        "schedule_basis": schedule_basis,
        "bls_survey_week": survey_week,
        "approach": cfg["approach"],
        "comparison_basis": cfg["comparison_basis"],
    }


# ---------------------------------------------------------------------------
# Strict Reference-Period Observation Selector (Historical & Live)
# ---------------------------------------------------------------------------
def _period_is_after_target(obs_period: str, target_ref_period: str, target_freq: str) -> bool:
    """Prevent selecting observations from periods strictly AFTER the target reference period."""
    if target_freq == "quarterly":
        dq = quarters_diff(obs_period, target_ref_period)
        return dq is not None and dq > 0
    if target_freq == "monthly":
        dm = months_diff(obs_period, target_ref_period)
        return dm is not None and dm > 0
    if target_freq == "weekly":
        da = parse_iso_date(obs_period)
        db = parse_iso_date(target_ref_period)
        return bool(da and db and da > db)
    return False


def select_aligned_observation(
    observations: Sequence[Dict[str, Any]],
    ind_rule: Dict[str, Any],
    target_ref_period: str,
    cutoff_date: str,
    target_freq: str = "monthly",
    stale_after_periods: int = 2,
    exclude_same_period: bool = False,
) -> Dict[str, Any]:
    """
    Select the reference-period-aligned observation from a chronological list of observations.

    Each item in `observations` must have:
      - `reference_period`: 'YYYY-MM-DD' | 'YYYY-MM' | 'YYYY-QN'
      - `value`: float
      - `publication_date`: 'YYYY-MM-DD' (strictly checked `< cutoff_date`)

    Returns a dictionary containing:
      value, indicator_reference_period, publication_date, publication_lag_days,
      relevance_status, data_freshness, selection_detail, obs_count
    """
    cutoff_iso = str(cutoff_date)[:10]
    alignment = ind_rule["alignment"]
    ind_freq = ind_rule["frequency"]
    pub_lag_expected = int(ind_rule.get("pub_lag_days", 30))

    # 1. Strict anti-leakage gate: ONLY observations published strictly BEFORE cutoff_date
    visible: List[Dict[str, Any]] = []
    for o in observations:
        if o.get("value") is None:
            continue
        pub_d = str(o.get("publication_date") or "")[:10]
        if not pub_d or pub_d >= cutoff_iso:
            continue
        obs_p = str(o["reference_period"])
        if _period_is_after_target(obs_p, target_ref_period, target_freq):
            continue
        if exclude_same_period:
            norm_p = normalize_obs_reference_period(obs_p, target_freq)
            if norm_p == target_ref_period:
                continue
        visible.append(o)

    if not visible:
        return {
            "value": None,
            "indicator_reference_period": None,
            "publication_date": None,
            "publication_lag_days": None,
            "relevance_status": "UNAVAILABLE" if ind_rule["source"] == "UNAVAILABLE" else "AWAITING RELEASE",
            "data_freshness": "Unavailable" if ind_rule["source"] == "UNAVAILABLE" else "Pending",
            "selection_detail": "Tidak ada observasi yang dipublikasikan sebelum tanggal rilis target.",
            "obs_count": 0,
        }

    # Sort visible by reference_period ASC, publication_date ASC
    visible.sort(key=lambda x: (str(x["reference_period"]), str(x["publication_date"])))

    def _lag_days(obs_p: str, pub_d: str) -> Optional[int]:
        d_pub = parse_iso_date(pub_d)
        if ind_freq in ("monthly", "bulanan"):
            ym = parse_period_to_ym(obs_p)
            if ym and d_pub:
                _, m_end = month_bounds(ym[0], ym[1])
                return max(0, (d_pub - m_end).days)
        elif ind_freq in ("quarterly", "kuartalan"):
            ms = months_in_quarter(period_to_quarter(obs_p) or "")
            if ms and d_pub:
                ym_end = parse_period_to_ym(ms[-1])
                if ym_end:
                    _, q_end = month_bounds(ym_end[0], ym_end[1])
                    return max(0, (d_pub - q_end).days)
        d_obs = parse_iso_date(obs_p)
        if d_obs and d_pub:
            return max(0, (d_pub - d_obs).days)
        return None

    # --- Alignment 1: BLS Survey Week (weekly indicator for monthly target) ---
    if alignment == "SURVEY_WEEK":
        ym = parse_period_to_ym(target_ref_period)
        if ym:
            sw = get_bls_survey_week(ym[0], ym[1])
            sw_sat = date.fromisoformat(sw["week_ending_saturday"])
            best_sw = None
            best_diff = 999
            for o in visible:
                od = parse_iso_date(o["reference_period"])
                if od:
                    diff = abs((od - sw_sat).days)
                    if diff <= 2 and diff < best_diff:
                        best_diff = diff
                        best_sw = o
            if best_sw is not None:
                return {
                    "value": float(best_sw["value"]),
                    "indicator_reference_period": str(best_sw["reference_period"])[:10],
                    "publication_date": str(best_sw["publication_date"])[:10],
                    "publication_lag_days": _lag_days(best_sw["reference_period"], best_sw["publication_date"]),
                    "relevance_status": "MATCHED PERIOD",
                    "data_freshness": "Fresh (Survey Week)",
                    "selection_detail": f"Minggu survei BLS (incl. tgl 12 {target_ref_period}): pekan berakhir {str(best_sw['reference_period'])[:10]}",
                    "obs_count": 1,
                }
            # Fallback to any week inside the target month
            in_month = [o for o in visible if str(o["reference_period"])[:7] == target_ref_period]
            if in_month:
                pick = in_month[-1]
                return {
                    "value": float(pick["value"]),
                    "indicator_reference_period": str(pick["reference_period"])[:10],
                    "publication_date": str(pick["publication_date"])[:10],
                    "publication_lag_days": _lag_days(pick["reference_period"], pick["publication_date"]),
                    "relevance_status": "MATCHED PERIOD",
                    "data_freshness": "Current Month",
                    "selection_detail": f"Pekan dalam bulan referensi {target_ref_period} (minggu tgl 12 belum tersedia): {str(pick['reference_period'])[:10]}",
                    "obs_count": 1,
                }

    # --- Alignment 2: Period Average (daily/weekly inside monthly or quarterly period) ---
    if alignment == "PERIOD_AVERAGE":
        if target_freq == "monthly":
            in_period = [o for o in visible if str(o["reference_period"])[:7] == target_ref_period]
        elif target_freq == "quarterly":
            q_months = set(months_in_quarter(target_ref_period))
            in_period = [o for o in visible if str(o["reference_period"])[:7] in q_months]
        else:
            # FOMC / meeting date: trailing 21 calendar days before cutoff
            c_dt = parse_iso_date(cutoff_iso)
            in_period = [
                o for o in visible
                if c_dt and parse_iso_date(o["reference_period"])
                and 0 <= (c_dt - parse_iso_date(o["reference_period"])).days <= 21
            ]

        if in_period:
            avg_val = round(sum(float(o["value"]) for o in in_period) / len(in_period), 4)
            latest_o = in_period[-1]
            return {
                "value": avg_val,
                "indicator_reference_period": target_ref_period,
                "publication_date": str(latest_o["publication_date"])[:10],
                "publication_lag_days": _lag_days(latest_o["reference_period"], latest_o["publication_date"]),
                "relevance_status": "MATCHED PERIOD",
                "data_freshness": "Fresh (Period Avg)",
                "selection_detail": f"Rata-rata {len(in_period)} observasi di dalam periode {target_ref_period} ({str(in_period[0]['reference_period'])[:10]} s/d {str(latest_o['reference_period'])[:10]})",
                "obs_count": len(in_period),
            }

    # --- Alignment 3: Months in Quarter (monthly series -> quarterly GDP) ---
    if alignment == "MONTHS_IN_QUARTER":
        q_months = months_in_quarter(target_ref_period)
        in_q = [o for o in visible if normalize_obs_reference_period(o["reference_period"], "monthly") in q_months]
        if in_q:
            # Deduplicate by month (keep latest vintage before cutoff)
            by_m: Dict[str, Dict[str, Any]] = {}
            for o in in_q:
                by_m[normalize_obs_reference_period(o["reference_period"], "monthly")] = o
            vals = [float(o["value"]) for o in by_m.values()]
            latest_o = max(by_m.values(), key=lambda x: str(x["reference_period"]))
            months_covered = sorted(by_m.keys())
            return {
                "value": round(sum(vals) / len(vals), 4),
                "indicator_reference_period": f"{target_ref_period} ({len(months_covered)}/3 bln)",
                "publication_date": str(latest_o["publication_date"])[:10],
                "publication_lag_days": _lag_days(latest_o["reference_period"], latest_o["publication_date"]),
                "relevance_status": "MATCHED PERIOD",
                "data_freshness": "Fresh" if len(months_covered) == 3 else f"Partial ({len(months_covered)}/3 bln)",
                "selection_detail": f"Rata-rata bulan {', '.join(months_covered)} dalam kuartal {target_ref_period}",
                "obs_count": len(months_covered),
            }

    # --- Alignment 4: Quarter Containing target month (quarterly series -> monthly target, e.g. ECI) ---
    if alignment == "QUARTER_CONTAINING":
        target_q = period_to_quarter(target_ref_period)
        matched_q = [o for o in visible if period_to_quarter(o["reference_period"]) == target_q]
        if matched_q:
            pick = matched_q[-1]
            return {
                "value": float(pick["value"]),
                "indicator_reference_period": target_q,
                "publication_date": str(pick["publication_date"])[:10],
                "publication_lag_days": _lag_days(pick["reference_period"], pick["publication_date"]),
                "relevance_status": "MATCHED PERIOD",
                "data_freshness": "Fresh (Quarter Match)",
                "selection_detail": f"Kuartal {target_q} yang mencakup bulan {target_ref_period}",
                "obs_count": 1,
            }
        pick = visible[-1]
        pick_q = period_to_quarter(pick["reference_period"])
        q_lag = quarters_diff(target_q, pick_q)
        is_stale = q_lag is not None and q_lag > 2
        return {
            "value": float(pick["value"]),
            "indicator_reference_period": pick_q or str(pick["reference_period"]),
            "publication_date": str(pick["publication_date"])[:10],
            "publication_lag_days": _lag_days(pick["reference_period"], pick["publication_date"]),
            "relevance_status": "STALE DATA" if is_stale else "LAGGED DATA",
            "data_freshness": "Stale" if is_stale else f"Lagged {q_lag or 1}Q",
            "selection_detail": f"Kuartal {target_q} belum terbit sebelum {cutoff_iso}; memakai {pick_q} (lag {q_lag or '?'} kuartal)",
            "obs_count": 1,
        }

    # --- Alignment 5: History / Multi-Period Trend ---
    if alignment in ("HISTORY", "MULTI_PERIOD_TREND"):
        pick = visible[-1]
        norm_p = normalize_obs_reference_period(pick["reference_period"], ind_freq)
        return {
            "value": float(pick["value"]),
            "indicator_reference_period": norm_p,
            "publication_date": str(pick["publication_date"])[:10],
            "publication_lag_days": _lag_days(pick["reference_period"], pick["publication_date"]),
            "relevance_status": "HISTORICAL CONTEXT",
            "data_freshness": "Historical Context",
            "selection_detail": f"Konteks historis/tren multi-periode hingga {norm_p} (terbit {str(pick['publication_date'])[:10]} < {cutoff_iso})",
            "obs_count": len(visible),
        }

    # --- Alignment 6: SAME_PERIOD / LATEST_LAGGED (and fallback for SURVEY_WEEK / PERIOD_AVERAGE / MONTHS_IN_QUARTER) ---
    exact_matches = [
        o for o in visible
        if normalize_obs_reference_period(o["reference_period"], ind_freq) == target_ref_period
    ]
    if exact_matches:
        pick = exact_matches[-1]
        norm_p = normalize_obs_reference_period(pick["reference_period"], ind_freq)
        return {
            "value": float(pick["value"]),
            "indicator_reference_period": norm_p,
            "publication_date": str(pick["publication_date"])[:10],
            "publication_lag_days": _lag_days(pick["reference_period"], pick["publication_date"]),
            "relevance_status": "MATCHED PERIOD",
            "data_freshness": "Fresh",
            "selection_detail": f"Periode referensi sama persis ({norm_p}), dipublikasikan {str(pick['publication_date'])[:10]} < {cutoff_iso}",
            "obs_count": 1,
        }

    # Not matched -> use latest observation genuinely published before cutoff_date
    pick = visible[-1]
    norm_p = normalize_obs_reference_period(pick["reference_period"], ind_freq)
    if target_freq == "quarterly":
        gap = quarters_diff(target_ref_period, norm_p)
        normal_lag_periods = 1
        unit_lbl = "kuartal"
    elif target_freq == "weekly":
        da = parse_iso_date(target_ref_period)
        db = parse_iso_date(norm_p)
        gap = ((da - db).days // 7) if (da and db) else None
        normal_lag_periods = 1
        unit_lbl = "minggu"
    else:
        gap = months_diff(target_ref_period, norm_p)
        normal_lag_periods = 2 if pub_lag_expected >= 55 else 1
        unit_lbl = "bulan"

    stale_limit = max(stale_after_periods, normal_lag_periods + 1)
    if gap is not None and gap > stale_limit:
        status = "STALE DATA"
        freshness = f"Stale ({gap} {unit_lbl} tertinggal)"
    else:
        status = "LAGGED DATA"
        freshness = f"Lagged ({gap} {unit_lbl})" if gap is not None else "Lagged"

    return {
        "value": float(pick["value"]),
        "indicator_reference_period": norm_p,
        "publication_date": str(pick["publication_date"])[:10],
        "publication_lag_days": _lag_days(pick["reference_period"], pick["publication_date"]),
        "relevance_status": status,
        "data_freshness": freshness,
        "selection_detail": (
            f"Periode target {target_ref_period} belum tersedia sebelum {cutoff_iso}; "
            f"memakai periode terbaru yang benar-benar terbit: {norm_p} (tertinggal {gap if gap is not None else '?'} {unit_lbl})"
        ),
        "obs_count": 1,
    }


# ---------------------------------------------------------------------------
# CPI Base Effect Calculator (for Headline & Core CPI YoY)
# ---------------------------------------------------------------------------
def compute_cpi_base_effect(
    mom_observations: Sequence[Dict[str, Any]],
    target_ref_period: str,
    cutoff_date: Optional[str] = None,
    latest_yoy_pct: Optional[float] = None,
    label: str = "Headline CPI",
) -> Dict[str, Any]:
    """
    Compute exact CPI YoY Base Effect for `target_ref_period` (YYYY-MM):
    When period `t` enters the 12-month YoY window, period `t-12` drops out:
        YoY_t ≈ YoY_{t-1} + MoM_t - MoM_{t-12}
    Therefore:
      - High dropping `MoM_{t-12}` (> recent pace) -> Disinflationary base effect (pulls YoY DOWN)
      - Low/negative dropping `MoM_{t-12}` (< recent pace) -> Inflationary base effect (pushes YoY UP)

    Strict anti-leakage: filters `publication_date < cutoff_date` when `cutoff_date` is provided.
    """
    ym = parse_period_to_ym(target_ref_period)
    if not ym:
        return {"status": "unavailable", "reason": "Periode referensi target tidak valid."}

    drop_y, drop_m = shift_month(ym[0], ym[1], -12)
    drop_period = format_ym(drop_y, drop_m)
    cutoff_iso = str(cutoff_date)[:10] if cutoff_date else None

    clean: List[Tuple[str, float]] = []
    for o in mom_observations:
        val = o.get("value")
        if val is None:
            continue
        ref_raw = o.get("reference_period") or o.get("date")
        norm_p = normalize_obs_reference_period(str(ref_raw), "monthly")
        if cutoff_iso:
            pub_d = str(o.get("publication_date") or "")[:10]
            if pub_d and pub_d >= cutoff_iso:
                continue
        dm = months_diff(norm_p, target_ref_period)
        if dm is not None and dm >= 0:
            # Never include target month itself or future months!
            continue
        clean.append((norm_p, float(val)))

    clean.sort(key=lambda x: x[0])
    by_period = {p: v for p, v in clean}

    dropping_mom = by_period.get(drop_period)
    recent_3 = [v for _, v in clean[-3:]] if clean else []
    recent_3m_avg = round(sum(recent_3) / len(recent_3), 3) if recent_3 else None

    if dropping_mom is None:
        return {
            "status": "insufficient_history",
            "label": label,
            "target_reference_period": target_ref_period,
            "dropping_period": drop_period,
            "dropping_mom_pct": None,
            "recent_3m_avg_mom_pct": recent_3m_avg,
            "base_effect_pp": None,
            "direction": "Data t-12 Tidak Tersedia",
            "explanation": f"Belum tersedia data MoM periode {drop_period} (t-12) untuk menghitung base effect {label}.",
        }

    # Base effect relative to neutral 2% YoY monthly pace (0.165%/mo) and recent 3M pace
    neutral_pace = 0.165
    vs_neutral_pp = round(neutral_pace - dropping_mom, 3)
    vs_recent3_pp = round(recent_3m_avg - dropping_mom, 3) if recent_3m_avg is not None else vs_neutral_pp
    implied_yoy_if_recent_pace = (
        round(latest_yoy_pct + vs_recent3_pp, 2) if latest_yoy_pct is not None else None
    )

    if dropping_mom >= 0.30:
        direction = "Disinflationary Base Effect (Menekan YoY)"
    elif dropping_mom <= 0.05:
        direction = "Inflationary Base Effect (Mendorong YoY)"
    else:
        direction = "Base Effect Moderat / Netral"

    return {
        "status": "ok",
        "label": label,
        "target_reference_period": target_ref_period,
        "dropping_period": drop_period,
        "dropping_mom_pct": round(dropping_mom, 3),
        "recent_3m_avg_mom_pct": recent_3m_avg,
        "base_effect_vs_2pct_pace_pp": vs_neutral_pp,
        "base_effect_vs_3m_pace_pp": vs_recent3_pp,
        "implied_yoy_at_3m_pace_pct": implied_yoy_if_recent_pace,
        "direction": direction,
        "explanation": (
            f"Saat {target_ref_period} masuk jendela YoY, angka MoM {drop_period} ({dropping_mom:+.2f}%) keluar. "
            f"Dengan rata-rata MoM 3 bulan terakhir {recent_3m_avg:+.2f}%, efek basis (base effect) "
            f"menggeser YoY sebesar {vs_recent3_pp:+.2f} pp → {direction}."
            if recent_3m_avg is not None
            else f"Angka MoM {drop_period} ({dropping_mom:+.2f}%) keluar dari jendela 12 bulan → {direction}."
        ),
    }


# ---------------------------------------------------------------------------
# Live Dashboard Indicator Annotator (NFP / CPI / FOMC / GDP)
# ---------------------------------------------------------------------------
def annotate_live_indicator(
    item: Dict[str, Any],
    event_id: str,
    indicator_key: str,
    target_ctx: Dict[str, Any],
    fred_item: Optional[Dict[str, Any]] = None,
    cal_event: Optional[Dict[str, Any]] = None,
    historical_contribution: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Enrich a live predictor indicator item (from `_build_strict_indicator_item`) with
    complete Economic Reference Period Engine metadata without breaking any legacy keys.

    For weekly/daily FRED indicators whose rule is `SURVEY_WEEK` or `PERIOD_AVERAGE`,
    inspects `fred_item['history']` to compute the aligned reference-period reading
    (e.g., BLS week-of-12th claims or reference-month average gasoline/oil price).
    """
    ind_rule = get_indicator_rule(event_id, indicator_key)
    target_ref = target_ctx["reference_period"]
    target_rel = target_ctx["release_date"]
    target_freq = target_ctx["frequency"]
    cfg = get_event_rules(event_id) or {}
    stale_after = int(cfg.get("stale_after_periods", 2))

    # Extract forecast from calendar event if available
    forecast_fmt = "-"
    if cal_event:
        fc_raw = str(cal_event.get("forecast", "-") or "-").strip()
        if fc_raw and fc_raw != "-":
            forecast_fmt = fc_raw

    # Format historical contribution honestly (NEVER invent manual weights!)
    hist_contrib_label = "Belum diuji (data historis/backtest)"
    hist_contrib_detail: Optional[Dict[str, Any]] = None
    if historical_contribution:
        mae_imp = (historical_contribution.get("incremental_oos_value") or {}).get("mae_improvement")
        p_r = (historical_contribution.get("statistical_correlation") or {}).get("pearson_r")
        n_samp = historical_contribution.get("sample_size")
        if mae_imp is not None and p_r is not None:
            sign = "+" if mae_imp > 0 else ""
            hist_contrib_label = f"ΔMAE {sign}{mae_imp:.3f} | r={p_r:+.2f} (n={n_samp})"
        elif p_r is not None:
            hist_contrib_label = f"r={p_r:+.2f} (n={n_samp})"
        hist_contrib_detail = historical_contribution

    if not ind_rule:
        item.update({
            "target_event": event_id,
            "target_reference_period": target_ref,
            "target_release_date": target_rel,
            "indicator_reference_period": item.get("date", "-"),
            "publication_date": item.get("date", "-"),
            "publication_lag_days": None,
            "publication_lag_label": "-",
            "data_source": item.get("source", "-"),
            "data_freshness": "Unknown",
            "historical_contribution": hist_contrib_label,
            "historical_contribution_detail": hist_contrib_detail,
            "relevance_status": "HISTORICAL CONTEXT" if item.get("included_in_score") else "UNAVAILABLE",
            "relevance_reason": item.get("function", ""),
            "alignment_rule": "DEFAULT",
            "period_selection_detail": "",
            "forecast_fmt": forecast_fmt,
        })
        return item

    # Determine indicator status cleanly for Calendar-only vs FRED series
    release_status = item.get("release_status", "")
    aligned_actual_override: Optional[str] = None
    sel_result: Optional[Dict[str, Any]] = None

    if ind_rule["source"] == "UNAVAILABLE":
        rel_status = "UNAVAILABLE"
        ind_ref = "-"
        pub_date = "-"
        pub_lag_days = None
        freshness = "Unavailable"
        sel_detail = "Data proprietary tidak tersedia dari sumber API resmi/gratis."
    elif release_status in ("waiting", "waiting_schedule"):
        rel_status = "AWAITING RELEASE"
        ind_ref = target_ref
        pub_date = str(cal_event.get("wib_date", "-")) if cal_event else "Belum terjadwal"
        pub_lag_days = None
        freshness = "Awaiting Release"
        sel_detail = (
            f"Menunggu publikasi periode {target_ref} sebelum rilis target {target_rel}."
            if cal_event
            else f"Belum dirilis pada kalender minggu ini untuk periode {target_ref}."
        )
    elif release_status == "unavailable":
        rel_status = "UNAVAILABLE"
        ind_ref = "-"
        pub_date = "-"
        pub_lag_days = None
        freshness = "Unavailable"
        sel_detail = "Sumber data sedang tidak mengembalikan observasi valid."
    elif ind_rule["source"] == "CALENDAR" and cal_event:
        cal_dt = parse_iso_date(cal_event.get("wib_iso") or cal_event.get("date_raw"))
        pub_date = cal_dt.isoformat() if cal_dt else str(cal_event.get("wib_date", "-"))
        ind_ref = derive_reference_period(cal_dt, ind_rule.get("release_rule") or "PREV_MONTH") if cal_dt else target_ref
        if cal_dt and ind_ref:
            ym_i = parse_period_to_ym(ind_ref)
            if ym_i:
                _, mend = month_bounds(ym_i[0], ym_i[1])
                pub_lag_days = max(0, (cal_dt - mend).days)
            else:
                pub_lag_days = 0
        else:
            pub_lag_days = None

        if ind_ref == target_ref:
            rel_status = "MATCHED PERIOD"
            freshness = "Fresh (Live Release)"
            sel_detail = f"Rilis aktual kalender periode {ind_ref} cocok dengan target {target_ref} (terbit {pub_date})."
        else:
            dm = months_diff(target_ref, ind_ref)
            if dm is not None and dm < 0:
                # Calendar release is for a LATER month than target_ref — do NOT treat as matched!
                rel_status = "HISTORICAL CONTEXT"
                freshness = "Next Cycle"
                sel_detail = f"Rilis kalender mengukur {ind_ref} (siklus berbeda dari target {target_ref})."
            elif dm is not None and dm > stale_after:
                rel_status = "STALE DATA"
                freshness = f"Stale ({dm} bln)"
                sel_detail = f"Rilis kalender periode {ind_ref} tertinggal {dm} bulan dari target {target_ref}."
            else:
                rel_status = "LAGGED DATA"
                freshness = f"Lagged ({dm} bln)" if dm is not None else "Lagged"
                sel_detail = f"Rilis kalender periode {ind_ref} (target {target_ref}, lag {dm or '?'} bln)."
    elif fred_item and fred_item.get("status") == "ok" and fred_item.get("history"):
        # Build pseudo-observations from FRED history with estimated publication dates
        pseudo_obs = []
        for h in fred_item["history"]:
            obs_d = str(h["date"])[:10]
            pseudo_obs.append({
                "reference_period": obs_d,
                "value": float(h["value"]),
                "publication_date": estimate_publication_date(obs_d, ind_rule["frequency"], ind_rule["pub_lag_days"]),
            })
        sel_result = select_aligned_observation(
            pseudo_obs,
            ind_rule,
            target_ref_period=target_ref,
            cutoff_date=target_rel,
            target_freq=target_freq,
            stale_after_periods=stale_after,
            exclude_same_period=(ind_rule["alignment"] == "HISTORY"),
        )
        rel_status = sel_result["relevance_status"]
        ind_ref = sel_result["indicator_reference_period"] or "-"
        pub_date = sel_result["publication_date"] or "-"
        pub_lag_days = sel_result["publication_lag_days"]
        freshness = sel_result["data_freshness"]
        sel_detail = sel_result["selection_detail"]

        # Surface aligned value (e.g. survey week claims or reference-month average energy price)
        if sel_result["value"] is not None and ind_rule["alignment"] in ("SURVEY_WEEK", "PERIOD_AVERAGE", "MONTHS_IN_QUARTER"):
            val = sel_result["value"]
            disp = fred_item.get("display_format", "")
            if disp == "K_div1000":
                aligned_actual_override = f"{val / 1000.0:.0f}K"
            elif disp == "M_div1000000":
                aligned_actual_override = f"{val / 1e6:.2f}M"
            elif disp in ("pct", "pct_signed"):
                aligned_actual_override = f"{val:+.2f}%" if disp == "pct_signed" else f"{val:.2f}%"
            else:
                aligned_actual_override = f"{val:.2f}"
    else:
        # Composite / fallback FRED without detailed history
        raw_d = str(item.get("date") or "-")
        ind_ref = normalize_obs_reference_period(raw_d, ind_rule["frequency"]) if raw_d != "-" else "-"
        pub_date = estimate_publication_date(raw_d, ind_rule["frequency"], ind_rule["pub_lag_days"]) if raw_d != "-" else "-"
        pub_lag_days = int(ind_rule.get("pub_lag_days", 0))
        if ind_ref == target_ref:
            rel_status = "MATCHED PERIOD"
            freshness = "Fresh"
        elif ind_rule["alignment"] in ("HISTORY", "MULTI_PERIOD_TREND"):
            rel_status = "HISTORICAL CONTEXT"
            freshness = "Historical Context"
        else:
            rel_status = "LAGGED DATA"
            freshness = "Lagged"
        sel_detail = f"Periode indikator {ind_ref} terhadap target {target_ref}."

    pub_lag_label = f"{pub_lag_days} hari (est.)" if (pub_lag_days is not None and ind_rule["source"] == "FRED") else (
        f"{pub_lag_days} hari" if pub_lag_days is not None else "-"
    )

    if aligned_actual_override is not None:
        item["latest_unaligned_actual_fmt"] = item.get("actual_fmt")
        item["actual_fmt"] = aligned_actual_override
        item["date"] = ind_ref

    item.update({
        "target_event": event_id,
        "target_reference_period": target_ref,
        "target_release_date": target_rel,
        "indicator_reference_period": ind_ref,
        "publication_date": pub_date,
        "publication_lag_days": pub_lag_days,
        "publication_lag_label": pub_lag_label,
        "data_source": item.get("source", "-"),
        "data_freshness": freshness,
        "historical_contribution": hist_contrib_label,
        "historical_contribution_detail": hist_contrib_detail,
        "relevance_status": rel_status,
        "relevance_reason": ind_rule["reason"],
        "alignment_rule": ind_rule["alignment"],
        "period_selection_detail": sel_detail,
        "forecast_fmt": forecast_fmt,
    })
    return item


def summarize_period_completeness(items: Sequence[Dict[str, Any]], target_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Compute data completeness & relevance breakdown across all indicators for a target event."""
    counts = {s: 0 for s in RELEVANCE_STATUSES}
    for it in items:
        st = it.get("relevance_status")
        if st in counts:
            counts[st] += 1
    total = len(items)
    usable = counts["MATCHED PERIOD"] + counts["LAGGED DATA"] + counts["HISTORICAL CONTEXT"]
    matched_pct = round(counts["MATCHED PERIOD"] / total * 100.0, 1) if total else 0.0
    completeness_pct = round(usable / total * 100.0, 1) if total else 0.0
    return {
        "target_event": target_ctx["target_event"],
        "event_name": target_ctx["event_name"],
        "release_date": target_ctx["release_date"],
        "reference_period": target_ctx["reference_period"],
        "data_availability_cutoff": target_ctx["data_availability_cutoff"],
        "schedule_basis": target_ctx["schedule_basis"],
        "bls_survey_week": target_ctx.get("bls_survey_week"),
        "total_indicators": total,
        "usable_indicators": usable,
        "data_completeness_pct": completeness_pct,
        "matched_period_pct": matched_pct,
        "status_counts": counts,
    }
