"""
Walk-Forward Backtesting Engine (Stage 2).
- Supports Expanding Window and Rolling Window validation (NEVER random train-test split!).
- Zero look-ahead bias: all feature imputation, standardization, and model fitting use ONLY
  observations strictly prior to step t.
- Compares Ridge Regression, OLS Linear Regression, AR(1), Previous Value (Naive),
  Historical Mean, and Consensus Forecast (when captured).
- Persists model_versions & backtest_results to the Historical DB when requested.
"""

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from api.historical.db import HistoricalDB
except ImportError:
    from historical.db import HistoricalDB

from .dataset import build_point_in_time_dataset
from .stats_core import (
    StandardizedRidgeModel,
    evaluate_predictions,
    fit_predict_ar1,
    mean,
    std,
)

MIN_EVENTS_FOR_BACKTEST = 12


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _prepare_train_test_matrix(
    train_rows: Sequence[Dict[str, Any]],
    test_row: Dict[str, Any],
    feature_ids: Sequence[str],
) -> Tuple[List[List[float]], List[float], List[float]]:
    """
    Build standardized-ready X_train, y_train, x_test using ONLY training-window means
    for missing-value imputation (zero test-set leakage!).
    """
    col_means: List[float] = []
    for fid in feature_ids:
        vals = [r["features"][fid] for r in train_rows if r["features"].get(fid) is not None]
        col_means.append(mean(vals) if vals else 0.0)

    X_train: List[List[float]] = []
    y_train: List[float] = []
    for r in train_rows:
        prev_y = r["previous_y"] if r["previous_y"] is not None else mean([tr["y"] for tr in train_rows])
        row_vec = [prev_y] + [
            r["features"][fid] if r["features"].get(fid) is not None else col_means[idx]
            for idx, fid in enumerate(feature_ids)
        ]
        X_train.append(row_vec)
        y_train.append(r["y"])

    test_prev = test_row["previous_y"] if test_row["previous_y"] is not None else mean(y_train)
    x_test = [test_prev] + [
        test_row["features"][fid] if test_row["features"].get(fid) is not None else col_means[idx]
        for idx, fid in enumerate(feature_ids)
    ]
    return X_train, y_train, x_test


def run_walk_forward_backtest(
    db: HistoricalDB,
    target_metric: str = "PAYEMS_MOM",
    window_type: str = "expanding",
    rolling_window: int = 36,
    min_train: int = 18,
    ridge_alpha: float = 3.0,
    save_results: bool = False,
) -> Dict[str, Any]:
    """
    Execute strict chronological walk-forward out-of-sample backtesting for `target_metric`.
    """
    ds = build_point_in_time_dataset(db, target_metric)
    if ds["status"] != "ok":
        return ds

    rows = ds["rows"]
    n_total = len(rows)
    if n_total < MIN_EVENTS_FOR_BACKTEST:
        return {
            "status": "insufficient_data",
            "target_metric": target_metric,
            "event_name": ds["event_name"],
            "category": ds["category"],
            "total_events": n_total,
            "detail": f"Insufficient Historical Data: hanya {n_total} event tersedia (minimal {MIN_EVENTS_FOR_BACKTEST} event untuk walk-forward backtesting).",
        }

    # Adjust min_train cleanly if dataset has 12..24 rows
    eff_min_train = max(8, min(int(min_train), n_total - 4))
    eff_rolling = max(eff_min_train, int(rolling_window))
    w_type = "rolling" if window_type == "rolling" else "expanding"
    feature_ids = [f["series_id"] for f in ds["features"]]

    # Collectors for each model's out-of-sample predictions
    actuals: List[float] = []
    prev_actuals: List[Optional[float]] = []
    periods: List[str] = []
    release_dates: List[str] = []
    event_keys: List[str] = []

    preds_ridge: List[float] = []
    preds_ols: List[float] = []
    preds_ar1: List[float] = []
    preds_prev: List[float] = []
    preds_mean: List[float] = []

    ridge_lows: List[float] = []
    ridge_highs: List[float] = []
    ridge_oos_residuals: List[float] = []

    # Optional consensus baseline (only where forecast was captured)
    cons_actuals: List[float] = []
    cons_preds: List[float] = []
    cons_prevs: List[Optional[float]] = []

    for t in range(eff_min_train, n_total):
        start_idx = max(0, t - eff_rolling) if w_type == "rolling" else 0
        train_slice = rows[start_idx:t]
        test_row = rows[t]

        y_train_only = [r["y"] for r in train_slice]
        y_true = test_row["y"]
        prev_v = test_row["previous_y"] if test_row["previous_y"] is not None else y_train_only[-1]

        # 1. Baselines
        p_prev = prev_v
        p_mean = mean(y_train_only)
        p_ar1 = fit_predict_ar1(y_train_only)

        # 2. Multivariate Ridge & OLS (using ONLY indicators published strictly before test_row.release_date)
        X_tr, y_tr, x_te = _prepare_train_test_matrix(train_slice, test_row, feature_ids)

        ridge_m = StandardizedRidgeModel(alpha=ridge_alpha)
        ridge_m.fit(X_tr, y_tr)
        p_ridge = ridge_m.predict_one(x_te)

        ols_m = StandardizedRidgeModel(alpha=1e-4)
        ols_m.fit(X_tr, y_tr)
        p_ols = ols_m.predict_one(x_te)

        # Calibrated 80% prediction interval using strictly past OOS residuals (z=1.2816)
        if len(ridge_oos_residuals) >= 5:
            sigma_hat = std(ridge_oos_residuals, ddof=1)
        else:
            sigma_hat = std(y_train_only, ddof=1) * 0.75
        half_w = 1.2816 * max(sigma_hat, 1e-4)
        ridge_lows.append(round(p_ridge - half_w, 4))
        ridge_highs.append(round(p_ridge + half_w, 4))
        ridge_oos_residuals.append(y_true - p_ridge)

        actuals.append(y_true)
        prev_actuals.append(prev_v)
        periods.append(test_row["reference_period"])
        release_dates.append(test_row["scheduled_release_date"])
        event_keys.append(test_row["event_key"])

        preds_ridge.append(round(p_ridge, 4))
        preds_ols.append(round(p_ols, 4))
        preds_ar1.append(round(p_ar1, 4))
        preds_prev.append(round(p_prev, 4))
        preds_mean.append(round(p_mean, 4))

        if test_row.get("forecast") is not None:
            cons_actuals.append(y_true)
            cons_preds.append(float(test_row["forecast"]))
            cons_prevs.append(prev_v)

    eval_ridge = evaluate_predictions(actuals, preds_ridge, prev_actuals, ridge_lows, ridge_highs)
    eval_ols = evaluate_predictions(actuals, preds_ols, prev_actuals)
    eval_ar1 = evaluate_predictions(actuals, preds_ar1, prev_actuals)
    eval_prev = evaluate_predictions(actuals, preds_prev, prev_actuals)
    eval_mean = evaluate_predictions(actuals, preds_mean, prev_actuals)

    models_comparison: List[Dict[str, Any]] = [
        {"model": "Ridge Regression (L2)", "is_baseline": False, **eval_ridge},
        {"model": "OLS Linear Regression", "is_baseline": False, **eval_ols},
        {"model": "AR(1) Baseline", "is_baseline": True, **eval_ar1},
        {"model": "Previous Value (Naive)", "is_baseline": True, **eval_prev},
        {"model": "Historical Mean Baseline", "is_baseline": True, **eval_mean},
    ]

    if len(cons_actuals) >= 5:
        eval_cons = evaluate_predictions(cons_actuals, cons_preds, cons_prevs)
        models_comparison.append({"model": "Consensus Forecast Baseline", "is_baseline": True, **eval_cons})

    # Best simple baseline MAE (strictly compares model against ALL baselines!)
    baseline_maes = [m["mae"] for m in models_comparison if m["is_baseline"] and m.get("mae") is not None]
    best_baseline_mae = min(baseline_maes) if baseline_maes else None

    for m in models_comparison:
        if not m["is_baseline"] and best_baseline_mae is not None and m.get("mae") is not None:
            m["beats_all_baselines"] = m["mae"] < best_baseline_mae
            m["mae_improvement_vs_best_baseline"] = round(best_baseline_mae - m["mae"], 4)
        else:
            m["beats_all_baselines"] = None
            m["mae_improvement_vs_best_baseline"] = None

    best_ml = min(
        [m for m in models_comparison if not m["is_baseline"]],
        key=lambda x: x["mae"],
    )

    timeline = [
        {
            "event_key": event_keys[i],
            "reference_period": periods[i],
            "release_date": release_dates[i],
            "actual": actuals[i],
            "ridge_pred": preds_ridge[i],
            "ridge_low": ridge_lows[i],
            "ridge_high": ridge_highs[i],
            "ols_pred": preds_ols[i],
            "ar1_pred": preds_ar1[i],
            "prev_baseline": preds_prev[i],
            "ridge_error": round(preds_ridge[i] - actuals[i], 4),
        }
        for i in range(len(actuals))
    ]

    result = {
        "status": "ok",
        "stage": "Stage 2 — Walk-Forward Backtesting Engine",
        "target_metric": target_metric,
        "event_name": ds["event_name"],
        "category": ds["category"],
        "unit": ds["unit"],
        "validation_config": {
            "window_type": w_type,
            "min_train": eff_min_train,
            "rolling_window": eff_rolling if w_type == "rolling" else None,
            "ridge_alpha": ridge_alpha,
            "total_events_in_db": n_total,
            "oos_sample_size": len(actuals),
            "test_start": periods[0],
            "test_end": periods[-1],
            "feature_count": len(feature_ids),
            "features_used": ds["features"],
        },
        "vintage_limitation_note": ds["vintage_limitation_note"],
        "best_baseline_mae": best_baseline_mae,
        "best_ml_model": best_ml["model"],
        "ml_beats_all_baselines": bool(best_ml.get("beats_all_baselines")),
        "consensus_baseline_available": len(cons_actuals) >= 5,
        "models": models_comparison,
        "timeline": timeline,
    }

    if save_results:
        _persist_backtest_result(db, result, best_ml, feature_ids)

    return result


def _persist_backtest_result(
    db: HistoricalDB,
    bt: Dict[str, Any],
    best_ml: Dict[str, Any],
    feature_ids: List[str],
) -> None:
    now_iso = _utc_now_iso()
    cfg = bt["validation_config"]
    model_id = f"{bt['target_metric']}_{cfg['window_type']}_ridge_v1"

    db.execute(
        """
        INSERT INTO model_versions
            (model_id, event_category, model_type, feature_set_json, hyperparams_json, train_start, train_end, is_active, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
        ON CONFLICT(model_id) DO UPDATE SET
            feature_set_json = excluded.feature_set_json,
            train_end = excluded.train_end,
            created_at = excluded.created_at
        """,
        (
            model_id,
            bt["category"],
            best_ml["model"],
            json.dumps(feature_ids),
            json.dumps({"ridge_alpha": cfg["ridge_alpha"], "window_type": cfg["window_type"]}),
            cfg["test_start"],
            cfg["test_end"],
            now_iso,
        ),
    )

    db.execute(
        """
        INSERT INTO backtest_results (
            model_id, event_category, validation_method, sample_size,
            test_start, test_end, mae, rmse, mape, mean_bias, r_squared,
            directional_accuracy, baseline_mae, beats_baseline, details_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            model_id,
            bt["category"],
            cfg["window_type"],
            cfg["oos_sample_size"],
            cfg["test_start"],
            cfg["test_end"],
            best_ml.get("mae"),
            best_ml.get("rmse"),
            best_ml.get("mape"),
            best_ml.get("mean_bias"),
            best_ml.get("r_squared"),
            best_ml.get("directional_accuracy_pct"),
            bt.get("best_baseline_mae"),
            1 if bt.get("ml_beats_all_baselines") else 0,
            json.dumps({"target_metric": bt["target_metric"], "models": bt["models"]}, ensure_ascii=False),
            now_iso,
        ),
    )


def list_saved_backtests(db: HistoricalDB, limit: int = 30) -> Dict[str, Any]:
    rows = db.query_all(
        """
        SELECT
            id, model_id, event_category, validation_method, sample_size,
            test_start, test_end, mae, rmse, mape, mean_bias, r_squared,
            directional_accuracy, baseline_mae, beats_baseline, created_at
        FROM backtest_results
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (max(1, min(int(limit), 100)),),
    )
    return {"count": len(rows), "results": rows}
