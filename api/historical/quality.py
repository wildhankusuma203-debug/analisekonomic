"""Data Quality Checker for MacroPulse Stage 1 (Historical Analysis)."""

import json
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .db import HistoricalDB


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def log_quality_issue(
    db: HistoricalDB,
    check_type: str,
    severity: str,
    entity_type: str,
    entity_key: str,
    message: str,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    db.execute(
        """
        INSERT INTO data_quality_logs
            (check_type, severity, entity_type, entity_key, message, details_json, logged_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            check_type,
            severity,
            entity_type,
            entity_key,
            message,
            json.dumps(details, ensure_ascii=False) if details else None,
            _utc_now_iso(),
        ),
    )


def validate_series_observations(
    db: HistoricalDB,
    series_id: str,
    raw_observations: List[Dict[str, Any]],
    expected_unit: str,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """
    Validates raw FRED/calendar observations:
    - Filters missing/non-finite values (logs 'missing_value')
    - Deduplicates by (reference_period, vintage_start) (logs 'duplicate')
    - Flags statistical outliers > 4.0 SD (logs 'outlier', keeps real extreme events like COVID-19!)
    Returns: (clean_observations, issue_counts)
    """
    counts = {
        "missing_value": 0,
        "duplicate": 0,
        "outlier": 0,
        "unit_mismatch": 0,
    }
    clean: List[Dict[str, Any]] = []
    seen_keys = set()

    for obs in raw_observations:
        ref = str(obs.get("date") or obs.get("reference_period") or "").strip()
        val_raw = obs.get("value")
        vintage = str(obs.get("realtime_start") or obs.get("vintage_start") or ref).strip()

        if not ref or val_raw in (None, "", ".", "NaN", "nan", "None"):
            counts["missing_value"] += 1
            continue
        try:
            val = float(val_raw)
            if not math.isfinite(val):
                counts["missing_value"] += 1
                continue
        except (TypeError, ValueError):
            counts["missing_value"] += 1
            continue

        dedup_key = (ref, vintage)
        if dedup_key in seen_keys:
            counts["duplicate"] += 1
            continue
        seen_keys.add(dedup_key)

        obs_unit = obs.get("unit")
        if obs_unit and expected_unit and obs_unit != expected_unit:
            counts["unit_mismatch"] += 1

        clean.append({
            "reference_period": ref,
            "value": val,
            "vintage_start": vintage,
            "vintage_end": obs.get("realtime_end") or obs.get("vintage_end"),
            "publication_date": obs.get("publication_date"),
        })

    if counts["missing_value"] > 0:
        log_quality_issue(
            db, "missing_value", "warning", "indicator", series_id,
            f"Ditemukan {counts['missing_value']} observasi kosong/tidak valid pada {series_id} (dikecualikan).",
            {"count": counts["missing_value"]},
        )
    if counts["duplicate"] > 0:
        log_quality_issue(
            db, "duplicate", "warning", "indicator", series_id,
            f"Ditemukan {counts['duplicate']} observasi duplikat pada {series_id} (deduplikasi diterapkan).",
            {"count": counts["duplicate"]},
        )
    if counts["unit_mismatch"] > 0:
        log_quality_issue(
            db, "unit_mismatch", "warning", "indicator", series_id,
            f"Ketidaksesuaian unit pada {counts['unit_mismatch']} baris {series_id} (diharapkan {expected_unit}).",
            {"expected_unit": expected_unit, "count": counts["unit_mismatch"]},
        )

    # Outlier check (>4.0 SD) — logged as info/warning without deleting true macro shocks (e.g. 2020)
    if len(clean) >= 12:
        vals = [c["value"] for c in clean]
        mean_v = sum(vals) / len(vals)
        var_v = sum((v - mean_v) ** 2 for v in vals) / len(vals)
        std_v = math.sqrt(var_v)
        if std_v > 1e-9:
            outliers = [
                {"period": c["reference_period"], "value": c["value"], "z": round((c["value"] - mean_v) / std_v, 2)}
                for c in clean
                if abs((c["value"] - mean_v) / std_v) > 4.0
            ]
            if outliers:
                counts["outlier"] = len(outliers)
                log_quality_issue(
                    db, "outlier", "info", "indicator", series_id,
                    f"Terdeteksi {len(outliers)} outlier ekstrem (|Z|>4) pada {series_id} — dipertahankan sebagai kejutan makro nyata.",
                    {"samples": outliers[:5]},
                )

    return clean, counts


def check_event_revision(
    db: HistoricalDB,
    event_key: str,
    first_release: Optional[float],
    latest_actual: Optional[float],
) -> Optional[float]:
    if first_release is None or latest_actual is None:
        return None
    delta = round(latest_actual - first_release, 4)
    if abs(delta) > 1e-6:
        log_quality_issue(
            db, "revision", "info", "event", event_key,
            f"Revisi terdeteksi pada {event_key}: rilis pertama {first_release} -> terbaru {latest_actual} (delta {delta:+}).",
            {"first_release": first_release, "latest_actual": latest_actual, "revision_delta": delta},
        )
    return delta
