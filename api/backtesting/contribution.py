"""
Historical Indicator Contribution & Statistical Relationship Analyzer (Stage 2).

Strictly separates:
1. Statistical Correlation (Pearson r, Spearman rho, Lagged r at lag 0/1/2)
2. Predictive Importance (Standardized Ridge coefficient + Out-of-Sample Permutation Importance)
3. Incremental Out-of-Sample Value (OOS MAE gain vs Previous-Value baseline)

Explicitly warns that correlation != causality and returns 'Insufficient Historical Data'
when fewer than 12 paired historical observations exist.
"""

import random
from typing import Any, Dict, List, Optional, Tuple

try:
    from api.historical.db import HistoricalDB
except ImportError:
    from historical.db import HistoricalDB

from .dataset import build_point_in_time_dataset
from .stats_core import (
    StandardizedRidgeModel,
    lagged_correlations,
    mean,
    pearson_corr,
    spearman_corr,
)

MIN_PAIRED_SAMPLES = 12


def _single_feature_oos_mae(
    rows: List[Dict[str, Any]],
    series_id: str,
    min_train: int = 12,
) -> Tuple[Optional[float], Optional[float]]:
    """
    Compute walk-forward OOS MAE of a 2-feature model [previous_y, indicator]
    vs Naive Previous-Value baseline on the exact same paired events.
    Returns: (model_mae, baseline_mae)
    """
    paired = [r for r in rows if r["features"].get(series_id) is not None and r["previous_y"] is not None]
    if len(paired) < max(MIN_PAIRED_SAMPLES, min_train + 3):
        return None, None

    eff_train = max(8, min(min_train, len(paired) - 4))
    errs_model: List[float] = []
    errs_base: List[float] = []

    for t in range(eff_train, len(paired)):
        tr = paired[:t]
        te = paired[t]
        X_tr = [[r["previous_y"], r["features"][series_id]] for r in tr]
        y_tr = [r["y"] for r in tr]
        m = StandardizedRidgeModel(alpha=2.0)
        m.fit(X_tr, y_tr)
        pred = m.predict_one([te["previous_y"], te["features"][series_id]])
        errs_model.append(abs(pred - te["y"]))
        errs_base.append(abs(te["previous_y"] - te["y"]))

    return round(mean(errs_model), 4), round(mean(errs_base), 4)


def analyze_indicator_contributions(
    db: HistoricalDB,
    target_metric: str = "PAYEMS_MOM",
) -> Dict[str, Any]:
    """
    Compute statistically grounded historical contribution metrics for every supporting
    indicator linked to `target_metric`, using strict point-in-time observations.
    """
    ds = build_point_in_time_dataset(db, target_metric)
    if ds["status"] != "ok":
        return ds

    rows = ds["rows"]
    if len(rows) < MIN_PAIRED_SAMPLES:
        return {
            "status": "insufficient_data",
            "target_metric": target_metric,
            "event_name": ds["event_name"],
            "total_events": len(rows),
            "detail": f"Insufficient Historical Data: tersedia {len(rows)} event (minimal {MIN_PAIRED_SAMPLES} diperlukan untuk analisis kontribusi statistik).",
            "indicators": [],
        }

    active_feats = ds["features"]
    feature_ids = [f["series_id"] for f in active_feats]

    # Fit joint Standardized Ridge model on first 75% and evaluate permutation importance on last 25% (strict OOS!)
    split_idx = max(8, int(len(rows) * 0.75))
    train_rows = rows[:split_idx]
    test_rows = rows[split_idx:]

    col_means: List[float] = []
    for fid in feature_ids:
        vals = [r["features"][fid] for r in train_rows if r["features"].get(fid) is not None]
        col_means.append(mean(vals) if vals else 0.0)

    def _to_matrix(sub_rows: List[Dict[str, Any]]) -> Tuple[List[List[float]], List[float]]:
        X_m: List[List[float]] = []
        y_m: List[float] = []
        fallback_y = mean([r["y"] for r in train_rows])
        for r in sub_rows:
            pv = r["previous_y"] if r["previous_y"] is not None else fallback_y
            X_m.append([pv] + [
                r["features"][fid] if r["features"].get(fid) is not None else col_means[idx]
                for idx, fid in enumerate(feature_ids)
            ])
            y_m.append(r["y"])
        return X_m, y_m

    joint_coefs: Dict[str, float] = {}
    perm_importance: Dict[str, Optional[float]] = {}

    if feature_ids and len(test_rows) >= 3:
        X_tr, y_tr = _to_matrix(train_rows)
        X_te, y_te = _to_matrix(test_rows)
        joint_model = StandardizedRidgeModel(alpha=3.0)
        joint_model.fit(X_tr, y_tr)

        base_preds = [joint_model.predict_one(x) for x in X_te]
        base_oos_mae = mean([abs(base_preds[i] - y_te[i]) for i in range(len(y_te))])

        rng = random.Random(42)  # Deterministic permutation seed
        for idx, fid in enumerate(feature_ids):
            col_idx = idx + 1  # col 0 is previous_y
            joint_coefs[fid] = round(joint_model.std_coefs[col_idx], 4) if col_idx < len(joint_model.std_coefs) else 0.0

            # Average MAE increase across 15 deterministic permutations
            perm_deltas: List[float] = []
            orig_col = [row[col_idx] for row in X_te]
            for _ in range(15):
                shuffled = orig_col[:]
                rng.shuffle(shuffled)
                p_errs = []
                for r_i, row in enumerate(X_te):
                    mod_row = row[:]
                    mod_row[col_idx] = shuffled[r_i]
                    p_errs.append(abs(joint_model.predict_one(mod_row) - y_te[r_i]))
                perm_deltas.append(mean(p_errs) - base_oos_mae)
            perm_importance[fid] = round(mean(perm_deltas), 4)

    # Build per-indicator breakdown
    indicator_reports: List[Dict[str, Any]] = []
    for f_meta in active_feats:
        sid = f_meta["series_id"]
        paired_x = [r["features"][sid] for r in rows if r["features"].get(sid) is not None]
        paired_y = [r["y"] for r in rows if r["features"].get(sid) is not None]
        n_paired = len(paired_x)

        if n_paired < MIN_PAIRED_SAMPLES:
            indicator_reports.append({
                "series_id": sid,
                "name": f_meta["name"],
                "sample_size": n_paired,
                "status": "Insufficient Historical Data",
                "statistical_correlation": None,
                "predictive_importance": None,
                "incremental_oos_value": None,
            })
            continue

        p_r = pearson_corr(paired_x, paired_y)
        s_rho = spearman_corr(paired_x, paired_y)
        lags = lagged_correlations(paired_x, paired_y, max_lag=2)
        best_lag_key = max(
            [k for k, v in lags.items() if v is not None],
            key=lambda k: abs(lags[k]),  # type: ignore
            default="lag_0",
        )

        mod_mae, base_mae = _single_feature_oos_mae(rows, sid)
        inc_gain = round(base_mae - mod_mae, 4) if (mod_mae is not None and base_mae is not None) else None

        indicator_reports.append({
            "series_id": sid,
            "name": f_meta["name"],
            "sample_size": n_paired,
            "coverage_pct": f_meta["coverage_pct"],
            "status": "ok",
            "statistical_correlation": {
                "pearson_r": p_r,
                "spearman_rho": s_rho,
                "lagged_r": lags,
                "strongest_lag": best_lag_key,
            },
            "predictive_importance": {
                "standardized_ridge_coef": joint_coefs.get(sid),
                "oos_permutation_mae_increase": perm_importance.get(sid),
            },
            "incremental_oos_value": {
                "single_feature_oos_mae": mod_mae,
                "naive_baseline_mae": base_mae,
                "mae_improvement": inc_gain,
                "improves_oos": bool(inc_gain is not None and inc_gain > 0),
            },
        })

    # Rank by incremental OOS improvement (then |pearson_r|)
    indicator_reports.sort(
        key=lambda item: (
            item["incremental_oos_value"]["mae_improvement"]
            if (item.get("incremental_oos_value") and item["incremental_oos_value"].get("mae_improvement") is not None)
            else -9999.0
        ),
        reverse=True,
    )

    return {
        "status": "ok",
        "target_metric": target_metric,
        "event_name": ds["event_name"],
        "category": ds["category"],
        "unit": ds["unit"],
        "total_events": len(rows),
        "vintage_limitation_note": ds["vintage_limitation_note"],
        "non_causality_disclaimer": (
            "Korelasi statistik (Pearson/Spearman) bukan hubungan sebab-akibat (kausalitas). "
            "Kemampuan prediktif diukur terpisah melalui Koefisien Ridge Terstandardisasi, "
            "Permutation Importance Out-of-Sample, dan Incremental OOS MAE vs Baseline."
        ),
        "indicators": indicator_reports,
    }
