"""
Real Historical Data Collector for MacroPulse Stage 1 (Historical Analysis).
- Seeds official data_sources metadata.
- Fetches real multi-year FRED historical observations (+ optional ALFRED first-release vintage).
- Strictly separates reference_period (period measured) from scheduled_release_date / publication_date.
- Captures real FairEconomy weekly calendar snapshots (Actual, Forecast, Previous) without overwriting
  first-release actuals with later revisions.
- NEVER fabricates or simulates missing data.
"""

import asyncio
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .catalog import (
    DATA_SOURCES_CATALOG,
    SUPPORTING_INDICATORS_CATALOG,
    TARGET_EVENTS_CATALOG,
)
from .db import HistoricalDB
from .quality import check_event_revision, log_quality_issue, validate_series_observations

FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
WIB_TZ = timezone(timedelta(hours=7))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_http_err(exc: Exception) -> str:
    cls_name = type(exc).__name__
    resp = getattr(exc, "response", None)
    status_code = getattr(resp, "status_code", None)
    if status_code is not None:
        return f"HTTP {status_code}"
    if "Timeout" in cls_name:
        return "Request timeout"
    return cls_name


def _format_reference_period(obs_date_str: str, frequency: str) -> str:
    """
    Convert FRED observation date ('YYYY-MM-DD') into canonical reference_period:
    - Bulanan -> 'YYYY-MM'
    - Kuartalan -> 'YYYY-QN'
    - Mingguan / Harian -> 'YYYY-MM-DD'
    """
    freq = (frequency or "").lower()
    if len(obs_date_str) >= 7 and "bulanan" in freq:
        return obs_date_str[:7]
    if len(obs_date_str) >= 7 and "kuartalan" in freq:
        y = obs_date_str[:4]
        m = int(obs_date_str[5:7])
        q = ((m - 1) // 3) + 1
        return f"{y}-Q{q}"
    return obs_date_str[:10]


def _estimate_release_date(obs_date_str: str, lag_days: int) -> str:
    """
    Estimate publication/release date strictly AFTER reference_period when exact ALFRED vintage
    is unavailable. Explicitly marked vintage_verified=0 in DB so limitations are transparent.
    """
    try:
        d = date.fromisoformat(obs_date_str[:10])
        return (d + timedelta(days=lag_days)).isoformat()
    except ValueError:
        return obs_date_str[:10]


def seed_data_sources(db: HistoricalDB) -> int:
    now_iso = _utc_now_iso()
    count = 0
    for src in DATA_SOURCES_CATALOG:
        db.execute(
            """
            INSERT INTO data_sources
                (source_id, name, provider, category, requires_api_key, api_status, docs_url, notes, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET
                name=excluded.name,
                provider=excluded.provider,
                category=excluded.category,
                requires_api_key=excluded.requires_api_key,
                api_status=excluded.api_status,
                docs_url=excluded.docs_url,
                notes=excluded.notes,
                updated_at=excluded.updated_at
            """,
            (
                src["source_id"], src["name"], src["provider"], src["category"],
                src["requires_api_key"], src["api_status"], src["docs_url"], src["notes"], now_iso,
            ),
        )
        count += 1
    return count


async def _fetch_fred_observations(
    client: Any,
    series_id: str,
    api_key: str,
    units: str,
    observation_start: str,
    semaphore: asyncio.Semaphore,
    first_release_only: bool = False,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """
    Fetch historical observations from FRED.
    If first_release_only=True, uses FRED ALFRED output_type=4 (Initial Release Only)
    with realtime_start=observation_start so we get the exact first-release actual and
    its real-time publication date!
    """
    params: Dict[str, Any] = {
        "series_id": series_id,
        "api_key": api_key,
        "file_type": "json",
        "observation_start": observation_start,
        "units": units,
        "sort_order": "asc",
    }
    if first_release_only:
        params["output_type"] = 4  # FRED ALFRED Initial Release Only
        params["realtime_start"] = observation_start

    try:
        async with semaphore:
            resp = await client.get(FRED_OBS_URL, params=params, timeout=12.0)
            resp.raise_for_status()
            payload = resp.json()
            return payload.get("observations", []), None
    except Exception as exc:
        return [], _safe_http_err(exc)


async def ingest_fred_target_events(
    db: HistoricalDB,
    api_key: str,
    observation_start: str = "2016-01-01",
    include_vintages: bool = True,
) -> Dict[str, Any]:
    """
    Ingest real multi-year historical target events (NFP, CPI, Core CPI, PCE, Core PCE, GDP, FOMC)
    from FRED + ALFRED (output_type=4 for initial release vs latest revised actual).
    """
    import httpx

    seed_data_sources(db)
    summary = {"events_upserted": 0, "vintage_verified_events": 0, "errors": []}
    if not api_key:
        log_quality_issue(
            db, "api_failure", "error", "source", "FRED_API",
            "FRED_API_KEY tidak tersedia — ingesti historis target events tidak dapat dijalankan.",
        )
        summary["errors"].append("FRED_API_KEY missing")
        return summary

    semaphore = asyncio.Semaphore(12)
    now_iso = _utc_now_iso()

    async def _fetch_target(client: Any, cfg: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Optional[str], List[Dict[str, Any]], Optional[str]]:
        sid = cfg["series_id"]
        if include_vintages:
            (latest_raw, err_latest), (init_raw, err_init) = await asyncio.gather(
                _fetch_fred_observations(client, sid, api_key, cfg["units"], observation_start, semaphore, first_release_only=False),
                _fetch_fred_observations(client, sid, api_key, cfg["units"], observation_start, semaphore, first_release_only=True),
            )
            return cfg, latest_raw, err_latest, init_raw, err_init
        latest_raw, err_latest = await _fetch_fred_observations(
            client, sid, api_key, cfg["units"], observation_start, semaphore, first_release_only=False
        )
        return cfg, latest_raw, err_latest, [], None

    timeout = httpx.Timeout(8.0, connect=4.0)
    limits = httpx.Limits(max_connections=20, max_keepalive_connections=15)
    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
        fetched = await asyncio.gather(*[_fetch_target(client, cfg) for cfg in TARGET_EVENTS_CATALOG])

    batch_params: List[Tuple[Any, ...]] = []
    for cfg, latest_raw, err_latest, init_raw, err_init in fetched:
        sid = cfg["series_id"]
        if err_latest:
            log_quality_issue(
                db, "api_failure", "error", "event", cfg["key_prefix"],
                f"Gagal menarik seri target {sid} dari FRED: {err_latest}",
            )
            summary["errors"].append(f"{sid}: {err_latest}")
            continue

        clean_latest, _ = validate_series_observations(db, sid, latest_raw, cfg["unit_label"])

        initial_map: Dict[str, Dict[str, Any]] = {}
        if include_vintages:
            if err_init or not init_raw:
                log_quality_issue(
                    db, "vintage_unavailable", "warning", "event", cfg["key_prefix"],
                    f"Data vintage rilis pertama (ALFRED output_type=4) tidak tersedia untuk {sid} ({err_init or 'empty'}). "
                    "Nilai disimpan sebagai latest_actual dengan vintage_verified=0.",
                )
            else:
                clean_init, _ = validate_series_observations(db, f"{sid}:vint", init_raw, cfg["unit_label"])
                for row in clean_init:
                    initial_map[row["reference_period"]] = row

        prev_val: Optional[float] = None
        for row in clean_latest:
            obs_date = row["reference_period"]
            ref_period = _format_reference_period(obs_date, cfg["frequency"])
            event_key = f"{cfg['key_prefix']}:{ref_period}"
            latest_val = round(row["value"], 4)

            init_row = initial_map.get(obs_date)
            if init_row is not None:
                first_val = round(init_row["value"], 4)
                release_date = init_row["vintage_start"]
                vintage_verified = 1
                summary["vintage_verified_events"] += 1
            else:
                first_val = None
                release_date = _estimate_release_date(obs_date, cfg["typical_release_lag_days"])
                vintage_verified = 0

            rev_delta = check_event_revision(db, event_key, first_val, latest_val)

            batch_params.append((
                event_key, cfg["event_name"], cfg["category"], cfg["target_metric"],
                ref_period, release_date, f"{release_date}T12:30:00+00:00" if vintage_verified else None,
                first_val, latest_val, rev_delta,
                prev_val,
                cfg["unit_label"], cfg["frequency"], cfg["source_id"], vintage_verified,
                now_iso, now_iso,
            ))
            prev_val = latest_val
            summary["events_upserted"] += 1

    if batch_params:
        db.execute_many(
            """
            INSERT INTO economic_events (
                event_key, event_name, event_category, target_metric,
                reference_period, scheduled_release_date, publication_timestamp,
                first_release_actual, latest_actual, revision_delta,
                forecast, previous, revised_previous, surprise,
                unit, frequency, release_source, vintage_verified, data_status,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL, NULL, ?, ?, ?, ?, 'valid', ?, ?)
            ON CONFLICT(event_key) DO UPDATE SET
                latest_actual = excluded.latest_actual,
                first_release_actual = COALESCE(economic_events.first_release_actual, excluded.first_release_actual),
                revision_delta = CASE
                    WHEN COALESCE(economic_events.first_release_actual, excluded.first_release_actual) IS NOT NULL
                    THEN ROUND(excluded.latest_actual - COALESCE(economic_events.first_release_actual, excluded.first_release_actual), 4)
                    ELSE NULL
                END,
                scheduled_release_date = CASE
                    WHEN excluded.vintage_verified = 1 THEN excluded.scheduled_release_date
                    ELSE COALESCE(economic_events.scheduled_release_date, excluded.scheduled_release_date)
                END,
                vintage_verified = MAX(economic_events.vintage_verified, excluded.vintage_verified),
                previous = COALESCE(economic_events.previous, excluded.previous),
                updated_at = excluded.updated_at
            """,
            batch_params,
        )

    return summary


async def ingest_fred_supporting_indicators(
    db: HistoricalDB,
    api_key: str,
    observation_start: str = "2016-01-01",
    include_vintages: bool = False,
) -> Dict[str, Any]:
    """
    Ingest real multi-year FRED supporting indicator observations into `indicator_observations`,
    recording publication_date strictly AFTER reference_period so point-in-time queries never leak future data.
    """
    import httpx

    seed_data_sources(db)
    summary = {"observations_upserted": 0, "series_ok": 0, "series_failed": 0, "errors": []}
    if not api_key:
        summary["errors"].append("FRED_API_KEY missing")
        return summary

    fred_indicators = [i for i in SUPPORTING_INDICATORS_CATALOG if i["availability"] == "fred_official"]
    semaphore = asyncio.Semaphore(12)
    now_iso = _utc_now_iso()

    async def _fetch_ind(client: Any, cfg: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Optional[str]]:
        raw_obs, err = await _fetch_fred_observations(
            client, cfg["series_id"], api_key, cfg["units"], observation_start, semaphore,
            first_release_only=include_vintages,
        )
        return cfg, raw_obs, err

    timeout = httpx.Timeout(8.0, connect=4.0)
    limits = httpx.Limits(max_connections=24, max_keepalive_connections=16)
    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
        fetched = await asyncio.gather(*[_fetch_ind(client, cfg) for cfg in fred_indicators])

    batch_params: List[Tuple[Any, ...]] = []
    for cfg, raw_obs, err in fetched:
        sid = cfg["series_id"]
        if err:
            log_quality_issue(
                db, "api_failure", "error", "indicator", sid,
                f"Gagal menarik indikator pendukung {sid}: {err}",
            )
            summary["series_failed"] += 1
            summary["errors"].append(f"{sid}: {err}")
            continue

        clean_obs, _ = validate_series_observations(db, sid, raw_obs, cfg["unit"])
        if not clean_obs:
            summary["series_failed"] += 1
            continue

        vals_window: List[float] = []
        for row in clean_obs:
            val = round(row["value"], 4)
            prev_v = round(vals_window[-1], 4) if vals_window else None
            mom_chg = round(val - prev_v, 4) if prev_v is not None else None
            trend_3p = (
                round(val - (sum(vals_window[-3:]) / len(vals_window[-3:])), 4)
                if len(vals_window) >= 3
                else None
            )
            yoy_chg = round(val - vals_window[-12], 4) if len(vals_window) >= 12 and cfg["frequency"] == "Bulanan" else None

            obs_date = row["reference_period"]
            if include_vintages and row.get("vintage_start"):
                pub_date = row["vintage_start"]
                ver_status = "verified"
                is_first = 1
            else:
                pub_date = _estimate_release_date(obs_date, cfg["lag_days"])
                ver_status = "unverified_vintage"
                is_first = 0

            batch_params.append((
                sid, cfg["name"], cfg["group"], obs_date,
                val, prev_v, mom_chg, yoy_chg, trend_3p,
                pub_date, pub_date, row.get("vintage_end"), is_first,
                cfg["unit"], cfg["frequency"], cfg["source_id"], ver_status, now_iso,
            ))
            vals_window.append(val)
            summary["observations_upserted"] += 1

        summary["series_ok"] += 1

    if batch_params:
        db.execute_many(
            """
            INSERT INTO indicator_observations (
                series_id, indicator_name, indicator_group, reference_period,
                value, previous_value, mom_change, yoy_change, trend_3p, forecast,
                publication_date, vintage_start, vintage_end, is_first_release,
                unit, frequency, source_id, verification_status, ingested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(series_id, reference_period, vintage_start) DO UPDATE SET
                value = excluded.value,
                previous_value = excluded.previous_value,
                mom_change = excluded.mom_change,
                yoy_change = excluded.yoy_change,
                trend_3p = excluded.trend_3p,
                publication_date = excluded.publication_date,
                verification_status = excluded.verification_status,
                ingested_at = excluded.ingested_at
            """,
            batch_params,
        )

    return summary


def _parse_cal_num(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s in ("-", "N/A", "n/a", "None"):
        return None
    s = s.replace(",", "").replace("$", "").strip()
    mult = 1.0
    if s.endswith("%"):
        s = s[:-1]
    elif s.upper().endswith("K"):
        s = s[:-1]
    elif s.upper().endswith("M"):
        mult = 1e3  # Normalize M to K where needed, or raw float
        s = s[:-1]
    elif s.upper().endswith("B"):
        mult = 1e6
        s = s[:-1]
    try:
        v = float(s) * mult
        return v if math.isfinite(v) else None
    except ValueError:
        m = re.search(r"-?\d+(?:\.\d+)?", s)
        return float(m.group(0)) * mult if m else None


def _derive_reference_period_from_release(release_iso: str) -> str:
    """
    A monthly USD release published in month M almost always measures reference month M-1
    (e.g. NFP released in Nov 2026 measures Oct 2026 -> '2026-10').
    """
    try:
        dt = datetime.fromisoformat(release_iso)
        first_of_month = dt.replace(day=1)
        prev_month_end = first_of_month - timedelta(days=1)
        return prev_month_end.strftime("%Y-%m")
    except Exception:
        return release_iso[:7] if len(release_iso) >= 7 else "unknown"


def capture_calendar_snapshot(db: HistoricalDB, usd_events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Persist real FairEconomy weekly USD calendar events into `consensus_snapshots`
    and update matching `economic_events` (preserving Forecast, Previous, and first_release_actual!).
    """
    seed_data_sources(db)
    now_iso = _utc_now_iso()
    snapshots_saved = 0
    events_updated = 0

    title_map = [
        ("non-farm employment change", "NFP", "Non-Farm Payrolls (Headline MoM)", "PAYEMS_MOM", "K (Ribuan Pekerja)"),
        ("core cpi y/y", "CPI", "Core CPI (YoY)", "CORE_CPI_YOY", "% YoY"),
        ("cpi y/y", "CPI", "Headline CPI (YoY)", "CPI_YOY", "% YoY"),
        ("core pce price index y/y", "PCE", "Core PCE Price Index (YoY)", "CORE_PCE_YOY", "% YoY"),
        ("advance gdp q/q", "GDP", "US Real GDP Growth (QoQ Annualized)", "GDPC1_QOQ", "% QoQ Ann."),
        ("federal funds rate", "FOMC", "Federal Funds Effective Rate", "DFF_RATE", "%"),
    ]

    cal_indicator_map = [
        ("adp non-farm", "CAL_ADP_NFP", "ADP Nonfarm Employment Change", "NFP", "K"),
        ("ism services pmi", "CAL_ISM_SRV_EMP", "ISM Services PMI / Employment", "NFP", "Index"),
        ("ism manufacturing pmi", "CAL_ISM_MFG_EMP", "ISM Manufacturing PMI / Employment", "NFP", "Index"),
        ("challenger job cuts", "CAL_CHALLENGER", "Challenger Job Cuts", "NFP", "K"),
        ("nfib small business", "CAL_NFIB_HIRING", "NFIB Small Business Hiring Plans", "NFP", "%"),
        ("ism manufacturing prices", "CAL_ISM_MFG_PRICES", "ISM Manufacturing Prices Paid", "CPI", "Index"),
        ("ism services prices", "CAL_ISM_SRV_PRICES", "ISM Services Prices Paid", "CPI", "Index"),
    ]

    for ev in usd_events:
        title = str(ev.get("title", "")).strip()
        t_low = title.lower()
        release_iso = str(ev.get("date_raw") or ev.get("wib_iso") or "").strip()
        if not release_iso:
            continue

        ref_period = _derive_reference_period_from_release(release_iso)
        fc_val = _parse_cal_num(ev.get("forecast"))
        prev_val = _parse_cal_num(ev.get("previous"))
        act_val = _parse_cal_num(ev.get("actual"))

        # 1. Match target High-Impact event (exclude ADP from matching Headline NFP!)
        for kw, cat, ev_name, metric, unit_lbl in title_map:
            if kw in t_low:
                if metric == "PAYEMS_MOM" and "adp" in t_low:
                    continue
                prefix = "CPI_HEADLINE" if metric == "CPI_YOY" else "CORE_CPI" if metric == "CORE_CPI_YOY" else "CORE_PCE" if metric == "CORE_PCE_YOY" else "GDP_Q" if cat == "GDP" else "FOMC_RATE" if cat == "FOMC" else "NFP"
                event_key = f"{prefix}:{ref_period}"
                db.execute(
                    """
                    INSERT OR IGNORE INTO consensus_snapshots
                        (event_key, event_title, forecast_raw, forecast_value, previous_raw, previous_value,
                         actual_raw, actual_value, scheduled_release_iso, source_id, captured_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'FAIRECONOMY', ?)
                    """,
                    (
                        event_key, title, ev.get("forecast"), fc_val, ev.get("previous"), prev_val,
                        ev.get("actual"), act_val, release_iso, now_iso[:13],  # hourly dedup
                    ),
                )
                snapshots_saved += 1

                surprise = round(act_val - fc_val, 4) if (act_val is not None and fc_val is not None) else None
                status = "valid" if act_val is not None else "waiting_release"
                db.execute(
                    """
                    INSERT INTO economic_events (
                        event_key, event_name, event_category, target_metric,
                        reference_period, scheduled_release_date, publication_timestamp,
                        first_release_actual, latest_actual, revision_delta,
                        forecast, previous, revised_previous, surprise,
                        unit, frequency, release_source, vintage_verified, data_status,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, NULL, ?, ?, 'Bulanan', 'FAIRECONOMY', ?, ?, ?, ?)
                    ON CONFLICT(event_key) DO UPDATE SET
                        scheduled_release_date = excluded.scheduled_release_date,
                        publication_timestamp = COALESCE(economic_events.publication_timestamp, excluded.publication_timestamp),
                        forecast = COALESCE(excluded.forecast, economic_events.forecast),
                        previous = COALESCE(excluded.previous, economic_events.previous),
                        first_release_actual = COALESCE(economic_events.first_release_actual, excluded.first_release_actual),
                        latest_actual = COALESCE(excluded.latest_actual, economic_events.latest_actual),
                        surprise = COALESCE(excluded.surprise, economic_events.surprise),
                        vintage_verified = MAX(economic_events.vintage_verified, excluded.vintage_verified),
                        data_status = CASE WHEN COALESCE(economic_events.first_release_actual, excluded.first_release_actual) IS NOT NULL THEN 'valid' ELSE 'waiting_release' END,
                        updated_at = excluded.updated_at
                    """,
                    (
                        event_key, ev_name, cat, metric,
                        ref_period, release_iso[:10], release_iso,
                        act_val, act_val,
                        fc_val, prev_val, surprise,
                        unit_lbl, 1 if act_val is not None else 0, status,
                        now_iso, now_iso,
                    ),
                )
                events_updated += 1
                break

        # 2. Capture calendar-only supporting indicators (ADP, ISM, Challenger, NFIB) once Actual is released!
        if act_val is not None:
            for kw, sid, ind_name, grp, unit in cal_indicator_map:
                if kw in t_low:
                    pub_date = release_iso[:10]
                    mom = round(act_val - prev_val, 4) if prev_val is not None else None
                    db.execute(
                        """
                        INSERT INTO indicator_observations (
                            series_id, indicator_name, indicator_group, reference_period,
                            value, previous_value, mom_change, yoy_change, trend_3p, forecast,
                            publication_date, vintage_start, vintage_end, is_first_release,
                            unit, frequency, source_id, verification_status, ingested_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, NULL, 1, ?, 'Bulanan', 'FAIRECONOMY', 'verified', ?)
                        ON CONFLICT(series_id, reference_period, vintage_start) DO UPDATE SET
                            value = excluded.value,
                            forecast = COALESCE(excluded.forecast, indicator_observations.forecast),
                            ingested_at = excluded.ingested_at
                        """,
                        (sid, ind_name, grp, ref_period, act_val, prev_val, mom, fc_val, pub_date, pub_date, unit, now_iso),
                    )
                    break

    return {"snapshots_saved": snapshots_saved, "events_updated": events_updated}
