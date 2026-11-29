"""
Point-in-Time Historical Analysis Service (Stage 1).
Strictly enforces anti-leakage: for any historical event, ONLY indicator observations
published strictly BEFORE event.scheduled_release_date (publication_date < release_date)
are returned. Missing or proprietary data is explicitly reported as 'Data tidak tersedia'.
"""

from datetime import date
from typing import Any, Dict, List, Optional

from .catalog import DATA_SOURCES_CATALOG, SUPPORTING_INDICATORS_CATALOG
from .collector import seed_data_sources
from .db import HistoricalDB


def get_historical_status(db: HistoricalDB) -> Dict[str, Any]:
    seed_data_sources(db)
    db_info = db.get_info()

    tables = [
        "data_sources",
        "economic_events",
        "indicator_observations",
        "indicator_releases",
        "consensus_snapshots",
        "data_quality_logs",
    ]
    counts: Dict[str, int] = {}
    for t in tables:
        row = db.query_one(f"SELECT COUNT(*) AS cnt FROM {t}")
        counts[t] = int(row["cnt"]) if row else 0

    coverage_rows = db.query_all(
        """
        SELECT
            event_category,
            COUNT(*) AS event_count,
            MIN(reference_period) AS min_period,
            MAX(reference_period) AS max_period,
            SUM(CASE WHEN vintage_verified = 1 THEN 1 ELSE 0 END) AS vintage_verified_count,
            SUM(CASE WHEN forecast IS NOT NULL THEN 1 ELSE 0 END) AS with_forecast_count,
            SUM(CASE WHEN revision_delta IS NOT NULL AND ABS(revision_delta) > 0.000001 THEN 1 ELSE 0 END) AS revised_count
        FROM economic_events
        GROUP BY event_category
        ORDER BY event_category
        """
    )

    quality_rows = db.query_all(
        """
        SELECT check_type, severity, COUNT(*) AS cnt
        FROM data_quality_logs
        GROUP BY check_type, severity
        ORDER BY cnt DESC
        """
    )

    unavailable_indicators = [
        {
            "series_id": i["series_id"],
            "name": i["name"],
            "group": i["group"],
            "availability": i["availability"],
            "reason": (
                "Hanya tersedia sebagai snapshot mingguan ke depan dari FairEconomy (arsip historis tidak tersedia gratis)."
                if i["availability"] == "calendar_snapshot_only"
                else "Sumber proprietary/berbayar — tidak tersedia gratis via FRED API."
            ),
        }
        for i in SUPPORTING_INDICATORS_CATALOG
        if i["availability"] != "fred_official"
    ]

    return {
        "stage": "Stage 1 — Historical Analysis",
        "database": db_info,
        "table_counts": counts,
        "event_coverage": coverage_rows,
        "quality_summary": quality_rows,
        "data_sources": DATA_SOURCES_CATALOG,
        "unavailable_or_snapshot_only": unavailable_indicators,
        "total_catalog_indicators": len(SUPPORTING_INDICATORS_CATALOG),
        "fred_official_indicators": sum(1 for i in SUPPORTING_INDICATORS_CATALOG if i["availability"] == "fred_official"),
    }


def list_historical_events(
    db: HistoricalDB,
    category: Optional[str] = None,
    year: Optional[str] = None,
    month: Optional[str] = None,
    limit: int = 60,
) -> Dict[str, Any]:
    clauses: List[str] = []
    params: List[Any] = []

    if category and category.upper() != "ALL":
        clauses.append("event_category = ?")
        params.append(category.upper())
    if year and year.isdigit():
        clauses.append("reference_period LIKE ?")
        params.append(f"{year}-%")
    if month and month.isdigit():
        mm = month.zfill(2)
        clauses.append("reference_period LIKE ?")
        params.append(f"%-{mm}")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    safe_limit = max(1, min(int(limit), 250))

    rows = db.query_all(
        f"""
        SELECT
            event_key, event_name, event_category, target_metric,
            reference_period, scheduled_release_date, publication_timestamp,
            first_release_actual, latest_actual, revision_delta,
            forecast, previous, revised_previous, surprise,
            unit, frequency, release_source, vintage_verified, data_status
        FROM economic_events
        {where_sql}
        ORDER BY reference_period DESC, event_key ASC
        LIMIT ?
        """,
        tuple(params) + (safe_limit,),
    )

    years_rows = db.query_all(
        "SELECT DISTINCT SUBSTR(reference_period, 1, 4) AS yr FROM economic_events ORDER BY yr DESC"
    )
    available_years = [r["yr"] for r in years_rows if r.get("yr")]

    return {
        "count": len(rows),
        "available_years": available_years,
        "events": rows,
    }


def get_event_case_study(db: HistoricalDB, event_key: str) -> Optional[Dict[str, Any]]:
    """
    Reconstruct the EXACT point-in-time historical state before `event_key` was released.
    Anti-leakage invariant: ONLY observations with `publication_date < event.scheduled_release_date`
    are included. Future observations and post-release revisions are strictly excluded.
    """
    event = db.query_one(
        "SELECT * FROM economic_events WHERE event_key = ?",
        (event_key,),
    )
    if not event:
        return None

    release_date = event.get("scheduled_release_date")
    category = event["event_category"]

    # Select supporting indicators belonging to this event's category
    relevant_catalog = [i for i in SUPPORTING_INDICATORS_CATALOG if i["group"] == category]
    if not relevant_catalog:
        relevant_catalog = SUPPORTING_INDICATORS_CATALOG[:10]

    supporting_results: List[Dict[str, Any]] = []
    available_count = 0

    for cfg in relevant_catalog:
        sid = cfg["series_id"]
        obs = None
        if release_date and cfg["availability"] != "unavailable_proprietary":
            # STRICT POINT-IN-TIME FILTER: publication_date < release_date (no look-ahead bias!)
            obs = db.query_one(
                """
                SELECT *
                FROM indicator_observations
                WHERE series_id = ?
                  AND publication_date < ?
                ORDER BY publication_date DESC, reference_period DESC
                LIMIT 1
                """,
                (sid, release_date),
            )

        if obs is not None:
            available_count += 1
            lead_days: Optional[int] = None
            try:
                d_rel = date.fromisoformat(str(release_date)[:10])
                d_pub = date.fromisoformat(str(obs["publication_date"])[:10])
                lead_days = (d_rel - d_pub).days
            except ValueError:
                pass

            supporting_results.append({
                "series_id": sid,
                "name": cfg["name"],
                "available": True,
                "status": "Tersedia Sebelum Rilis",
                "reference_period": obs["reference_period"],
                "publication_date": obs["publication_date"],
                "lead_days_before_event": lead_days,
                "value": obs["value"],
                "previous_value": obs["previous_value"],
                "mom_change": obs["mom_change"],
                "yoy_change": obs["yoy_change"],
                "trend_3p": obs["trend_3p"],
                "forecast": obs["forecast"],
                "unit": obs["unit"],
                "source_id": obs["source_id"],
                "verification_status": obs["verification_status"],
            })
        else:
            reason = (
                "Data tidak tersedia (sumber proprietary/berbayar)."
                if cfg["availability"] == "unavailable_proprietary"
                else (
                    "Data tidak tersedia (hanya snapshot kalender mingguan ke depan)."
                    if cfg["availability"] == "calendar_snapshot_only"
                    else "Data tidak tersedia sebelum tanggal rilis event ini di database."
                )
            )
            supporting_results.append({
                "series_id": sid,
                "name": cfg["name"],
                "available": False,
                "status": "Data tidak tersedia",
                "reason": reason,
                "reference_period": None,
                "publication_date": None,
                "lead_days_before_event": None,
                "value": None,
                "previous_value": None,
                "mom_change": None,
                "yoy_change": None,
                "trend_3p": None,
                "forecast": None,
                "unit": cfg["unit"],
                "source_id": cfg["source_id"],
                "verification_status": "missing",
            })

    total_ind = len(relevant_catalog)
    completeness_pct = round((available_count / total_ind) * 100.0, 1) if total_ind else 0.0

    snapshots = db.query_all(
        "SELECT * FROM consensus_snapshots WHERE event_key = ? ORDER BY captured_at ASC",
        (event_key,),
    )
    quality_logs = db.query_all(
        "SELECT * FROM data_quality_logs WHERE entity_key = ? ORDER BY logged_at DESC LIMIT 20",
        (event_key,),
    )

    return {
        "event": event,
        "anti_leakage_cutoff": release_date,
        "data_completeness": {
            "available_indicators": available_count,
            "total_catalog_indicators": total_ind,
            "completeness_pct": completeness_pct,
        },
        "supporting_indicators_before_release": supporting_results,
        "consensus_snapshots": snapshots,
        "quality_logs": quality_logs,
        "methodology_note": (
            "Tahap 1 (Historical Analysis): hanya menampilkan fakta historis dan indikator yang "
            "dipublikasikan SEBELUM tanggal rilis event (publication_date < scheduled_release_date). "
            "Belum menghasilkan prediksi berbobot manual."
        ),
    }


def get_quality_logs(
    db: HistoricalDB,
    check_type: Optional[str] = None,
    limit: int = 80,
) -> Dict[str, Any]:
    safe_limit = max(1, min(int(limit), 300))
    if check_type and check_type != "ALL":
        rows = db.query_all(
            "SELECT * FROM data_quality_logs WHERE check_type = ? ORDER BY logged_at DESC LIMIT ?",
            (check_type, safe_limit),
        )
    else:
        rows = db.query_all(
            "SELECT * FROM data_quality_logs ORDER BY logged_at DESC LIMIT ?",
            (safe_limit,),
        )
    return {"count": len(rows), "logs": rows}
