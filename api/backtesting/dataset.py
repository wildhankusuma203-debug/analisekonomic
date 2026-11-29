"""
Strict Point-in-Time Dataset Builder for Stage 2 Backtesting.

Anti-Leakage Invariant:
For each chronological target event t with scheduled_release_date R_t:
- Only indicator_observations with `publication_date < R_t` are visible.
- Target y_t uses `first_release_actual` when vintage_verified=1, falling back to `latest_actual`
  with an explicit vintage limitation warning (never silently pretending revised data is first-release).
"""

from typing import Any, Dict, List, Optional, Tuple

try:
    from api.historical.catalog import SUPPORTING_INDICATORS_CATALOG, TARGET_EVENTS_CATALOG
    from api.historical.db import HistoricalDB
except ImportError:
    from historical.catalog import SUPPORTING_INDICATORS_CATALOG, TARGET_EVENTS_CATALOG
    from historical.db import HistoricalDB


TARGET_METRIC_META: Dict[str, Dict[str, Any]] = {
    t["target_metric"]: t for t in TARGET_EVENTS_CATALOG
}


def build_point_in_time_dataset(
    db: HistoricalDB,
    target_metric: str,
) -> Dict[str, Any]:
    """
    Reconstruct a strictly chronological, anti-leakage dataset for `target_metric`.
    Returns metadata, feature list, and chronological event rows.
    """
    meta = TARGET_METRIC_META.get(target_metric)
    if not meta:
        return {
            "status": "error",
            "detail": f"Target metric '{target_metric}' tidak dikenal.",
            "rows": [],
            "features": [],
        }

    category = meta["category"]
    events = db.query_all(
        """
        SELECT
            event_key, event_name, event_category, target_metric,
            reference_period, scheduled_release_date,
            first_release_actual, latest_actual, revision_delta,
            forecast, previous, unit, vintage_verified
        FROM economic_events
        WHERE target_metric = ?
          AND scheduled_release_date IS NOT NULL
          AND (first_release_actual IS NOT NULL OR latest_actual IS NOT NULL)
        ORDER BY reference_period ASC, scheduled_release_date ASC
        """,
        (target_metric,),
    )

    if not events:
        return {
            "status": "insufficient_data",
            "target_metric": target_metric,
            "event_name": meta["event_name"],
            "category": category,
            "unit": meta["unit_label"],
            "rows": [],
            "features": [],
            "vintage_verified_count": 0,
            "total_events": 0,
            "vintage_limitation_note": "Belum ada data historis event di database. Jalankan ingesti Tahap 1 terlebih dahulu.",
        }

    # Candidate supporting indicators for this category (plus core cross-indicators if PCE/GDP)
    candidate_inds = [
        i for i in SUPPORTING_INDICATORS_CATALOG
        if i["group"] == category and i["availability"] != "unavailable_proprietary"
    ]
    series_ids = [i["series_id"] for i in candidate_inds]
    series_name_map = {i["series_id"]: i["name"] for i in candidate_inds}

    # Preload all observations for candidate series once (fast single query, sorted ASC by publication_date)
    obs_by_series: Dict[str, List[Dict[str, Any]]] = {sid: [] for sid in series_ids}
    if series_ids:
        placeholders = ",".join(["?"] * len(series_ids))
        all_obs = db.query_all(
            f"""
            SELECT series_id, reference_period, value, mom_change, publication_date
            FROM indicator_observations
            WHERE series_id IN ({placeholders})
              AND value IS NOT NULL
            ORDER BY series_id ASC, publication_date ASC, reference_period ASC
            """,
            tuple(series_ids),
        )
        for o in all_obs:
            obs_by_series[o["series_id"]].append(o)

    # Two-pointer chronological alignment: O(E + O) strictly enforcing publication_date < scheduled_release_date
    pointers: Dict[str, int] = {sid: -1 for sid in series_ids}
    rows: List[Dict[str, Any]] = []
    vintage_verified_count = 0
    prev_y: Optional[float] = None

    for ev in events:
        rel_date = str(ev["scheduled_release_date"])[:10]
        use_first = bool(ev.get("vintage_verified")) and ev.get("first_release_actual") is not None
        y_val = float(ev["first_release_actual"]) if use_first else float(ev["latest_actual"])
        if use_first:
            vintage_verified_count += 1

        feat_vals: Dict[str, Optional[float]] = {}
        for sid in series_ids:
            series_obs = obs_by_series[sid]
            ptr = pointers[sid]
            # Advance pointer ONLY while next observation has publication_date < rel_date (STRICT <)
            while ptr + 1 < len(series_obs) and str(series_obs[ptr + 1]["publication_date"])[:10] < rel_date:
                ptr += 1
            pointers[sid] = ptr
            if ptr >= 0:
                feat_vals[sid] = float(series_obs[ptr]["value"])
            else:
                feat_vals[sid] = None

        rows.append({
            "event_key": ev["event_key"],
            "reference_period": ev["reference_period"],
            "scheduled_release_date": rel_date,
            "y": y_val,
            "previous_y": prev_y if prev_y is not None else ev.get("previous"),
            "forecast": ev.get("forecast"),
            "vintage_verified": use_first,
            "features": feat_vals,
        })
        prev_y = y_val

    # Keep only features that have at least 40% non-null coverage across events
    min_obs_needed = max(6, int(len(rows) * 0.40))
    active_features: List[Dict[str, Any]] = []
    for sid in series_ids:
        non_null = sum(1 for r in rows if r["features"].get(sid) is not None)
        if non_null >= min_obs_needed:
            active_features.append({
                "series_id": sid,
                "name": series_name_map[sid],
                "available_count": non_null,
                "coverage_pct": round(non_null / len(rows) * 100.0, 1),
            })

    total_ev = len(rows)
    vint_pct = round(vintage_verified_count / total_ev * 100.0, 1) if total_ev else 0.0
    if vintage_verified_count == total_ev:
        vint_note = f"100% event ({total_ev}/{total_ev}) menggunakan data rilis pertama terverifikasi (ALFRED vintage)."
    elif vintage_verified_count > 0:
        vint_note = (
            f"Sebagian event ({vintage_verified_count}/{total_ev} / {vint_pct}%) terverifikasi ALFRED vintage; "
            "sisanya memakai nilai terbaru FRED (keterbatasan data vintage tercatat eksplisit)."
        )
    else:
        vint_note = (
            "Keterbatasan Data Vintage: target menggunakan nilai terbaru FRED (bukan rilis pertama ALFRED). "
            "Jalankan scripts/ingest_history.py --vintages untuk menarik data rilis pertama."
        )

    return {
        "status": "ok",
        "target_metric": target_metric,
        "event_name": meta["event_name"],
        "category": category,
        "unit": meta["unit_label"],
        "total_events": total_ev,
        "vintage_verified_count": vintage_verified_count,
        "vintage_limitation_note": vint_note,
        "features": active_features,
        "all_candidate_series": series_ids,
        "rows": rows,
    }
