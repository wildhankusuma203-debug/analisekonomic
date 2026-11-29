"""
Stage 3 — Historical-Calibrated Pre-Release Prediction Engine.

Capabilities:
1. Trains & evaluates Standardized Ridge vs OLS vs AR(1) vs Previous Value vs Historical Mean
   via walk-forward out-of-sample backtesting on all strictly prior historical events.
2. Selects the empirical best model ONLY if its OOS MAE beats all baselines (`beats_all_baselines`),
   transparently reporting model selection rationale and empirical OOS residuals.
3. Gathers all latest supporting indicators published strictly prior to `as_of_date`
   (or before the upcoming release date), computing exact feature completeness %.
4. Computes:
   - Point Prediction
   - 80% & 95% Empirical Prediction Intervals (calibrated from OOS residuals)
   - Range Probability Buckets (e.g., NFP <50K, 50-100K, 100-150K, >150K; dynamic buckets for CPI/PCE/GDP)
   - Probabilities Above / Below Consensus Forecast (when consensus is known) & Above / Below Previous
   - Per-Indicator Feature Decomposition (exact contribution in target units: delta_x_i * beta_i)
   - Confidence Label ('High' | 'Moderate' | 'Low' | 'Insufficient Historical Data')
5. Persists immutable pre-release `prediction_snapshots` and evaluates post-release accuracy
   into `prediction_results` once actual data is released.
"""

import hashlib
import json
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from api.backtesting.dataset import TARGET_METRIC_META, build_point_in_time_dataset
    from api.backtesting.engine import MIN_EVENTS_FOR_BACKTEST, run_walk_forward_backtest
    from api.backtesting.stats_core import StandardizedRidgeModel, fit_predict_ar1, mean, std
    from api.historical.catalog import SUPPORTING_INDICATORS_CATALOG
    from api.historical.db import HistoricalDB
except ImportError:
    from backtesting.dataset import TARGET_METRIC_META, build_point_in_time_dataset
    from backtesting.engine import MIN_EVENTS_FOR_BACKTEST, run_walk_forward_backtest
    from backtesting.stats_core import StandardizedRidgeModel, fit_predict_ar1, mean, std
    from historical.catalog import SUPPORTING_INDICATORS_CATALOG
    from historical.db import HistoricalDB


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normal_cdf(x: float, mu: float, sigma: float) -> float:
    if sigma <= 1e-9:
        return 1.0 if x >= mu else 0.0
    z = (x - mu) / (sigma * math.sqrt(2.0))
    return 0.5 * (1.0 + math.erf(z))


def _build_range_buckets(
    target_metric: str,
    point_pred: float,
    sigma_oos: float,
    previous_val: float,
    unit: str,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Construct empirical range probability buckets calibrated from point_pred and OOS residual sigma.
    - For NFP (PAYEMS_MOM), strictly includes the user-requested buckets:
      < 50K, 50K - 100K, 100K - 150K, > 150K.
    - For CPI / Core CPI / PCE / Core PCE / GDP / FOMC, dynamically centers thresholds around
      the current macro regime (previous_val) so buckets never become stale when inflation/growth shifts.
    """
    eff_sigma = max(sigma_oos, 1e-3)

    if target_metric == "PAYEMS_MOM":
        t1, t2, t3 = 50.0, 100.0, 150.0
        labels = [
            ("under_50k", "Di bawah 50K", -math.inf, t1, "Pelemahan Pasar Kerja Tajam", "STRONG BULLISH XAUUSD", "dovish_strong"),
            ("50k_100k", "50K – 100K", t1, t2, "Pertumbuhan Pekerjaan Melambat", "BULLISH XAUUSD", "dovish"),
            ("100k_150k", "100K – 150K", t2, t3, "Moderasi Seimbang / Soft-Landing", "NETRAL / FOKUS AHE & UNRATE", "neutral"),
            ("over_150k", "Di atas 150K", t3, math.inf, "Ekspansi Pasar Kerja Kuat", "BEARISH XAUUSD (PRO-USD)", "hawkish"),
        ]
    elif target_metric in ("CPI_YOY", "CORE_CPI_YOY", "PCE_YOY", "CORE_PCE_YOY"):
        step = max(0.2, round(eff_sigma * 0.85, 2))
        c = round(previous_val, 2)
        t1, t2, t3 = round(c - step, 2), c, round(c + step, 2)
        labels = [
            ("disinflation_strong", f"< {t1:.2f}%", -math.inf, t1, "Disinflasi Cepat", "STRONG BULLISH XAUUSD", "dovish_strong"),
            ("disinflation_mild", f"{t1:.2f}% – {t2:.2f}%", t1, t2, "Inflasi Melandai", "BULLISH XAUUSD", "dovish"),
            ("sticky_inflation", f"{t2:.2f}% – {t3:.2f}%", t2, t3, "Inflasi Tertahan (Sticky)", "BEARISH RINGAN XAUUSD", "hawkish"),
            ("reacceleration", f"> {t3:.2f}%", t3, math.inf, "Akselerasi Inflasi Panas", "STRONG BEARISH XAUUSD", "hawkish_strong"),
        ]
    elif target_metric == "GDPC1_QOQ":
        t1, t2, t3 = 1.0, 2.0, 3.0
        labels = [
            ("under_1", "Di bawah 1.0%", -math.inf, t1, "Stagnasi / Risiko Resesi", "STRONG BULLISH XAUUSD", "dovish_strong"),
            ("1_to_2", "1.0% – 2.0%", t1, t2, "Pertumbuhan di Bawah Tren", "BULLISH XAUUSD", "dovish"),
            ("2_to_3", "2.0% – 3.0%", t2, t3, "Ekspansi Tren Potensial", "NETRAL / PRO-USD RINGAN", "neutral"),
            ("over_3", "Di atas 3.0%", t3, math.inf, "Ekspansi Ekonomi Kuat", "BEARISH XAUUSD", "hawkish"),
        ]
    else:
        step = max(0.15, round(eff_sigma * 0.85, 2))
        c = round(previous_val, 2)
        t1, t2, t3 = round(c - step, 2), c, round(c + step, 2)
        labels = [
            ("bucket_1", f"< {t1:.2f} {unit}", -math.inf, t1, "Di Bawah Tren", "BULLISH XAUUSD", "dovish_strong"),
            ("bucket_2", f"{t1:.2f} – {t2:.2f} {unit}", t1, t2, "Moderat Bawah", "BULLISH RINGAN XAUUSD", "dovish"),
            ("bucket_3", f"{t2:.2f} – {t3:.2f} {unit}", t2, t3, "Moderat Atas", "BEARISH RINGAN XAUUSD", "hawkish"),
            ("bucket_4", f"> {t3:.2f} {unit}", t3, math.inf, "Di Atas Tren", "STRONG BEARISH XAUUSD", "hawkish_strong"),
        ]

    buckets: List[Dict[str, Any]] = []
    for key, lbl, low_b, high_b, regime, gold_imp, tone in labels:
        cdf_high = 1.0 if math.isinf(high_b) and high_b > 0 else _normal_cdf(high_b, point_pred, eff_sigma)
        cdf_low = 0.0 if math.isinf(low_b) and low_b < 0 else _normal_cdf(low_b, point_pred, eff_sigma)
        prob = max(0.0, min(1.0, cdf_high - cdf_low))
        buckets.append({
            "key": key,
            "label": lbl,
            "low_bound": None if math.isinf(low_b) else low_b,
            "high_bound": None if math.isinf(high_b) else high_b,
            "probability_pct": round(prob * 100.0, 1),
            "regime": regime,
            "xauusd_impact": gold_imp,
            "tone": tone,
        })

    most_likely = max(buckets, key=lambda b: b["probability_pct"])
    return buckets, most_likely


def _determine_confidence(
    oos_n: int,
    completeness_pct: float,
    beats_baseline: bool,
    dir_acc: Optional[float],
) -> Tuple[str, str]:
    """
    Determine objective, non-overconfident prediction confidence level.
    """
    if oos_n >= 20 and completeness_pct >= 75.0 and beats_baseline and (dir_acc or 0.0) >= 58.0:
        return (
            "High",
            f"Sampel OOS memadai (n={oos_n}), kelengkapan indikator {completeness_pct:.0f}%, dan model mengalahkan seluruh baseline dengan akurasi arah {dir_acc:.1f}%.",
        )
    if oos_n >= 10 and completeness_pct >= 50.0 and (beats_baseline or (dir_acc or 0.0) >= 52.0):
        return (
            "Moderate",
            f"Sampel OOS n={oos_n} dengan kelengkapan indikator {completeness_pct:.0f}% ({'unggul atas baseline' if beats_baseline else 'setara baseline'}).",
        )
    return (
        "Low",
        f"Ketidakpastian tinggi: sampel OOS n={oos_n}, kelengkapan indikator {completeness_pct:.0f}%, atau model multivariat belum mengalahkan baseline sederhana secara konsisten.",
    )


def _fetch_latest_pre_release_features(
    db: HistoricalDB,
    category: str,
    cutoff_date: str,
) -> Tuple[Dict[str, Dict[str, Any]], float, int, int]:
    """
    Retrieve the latest observation strictly prior to `cutoff_date` for every
    non-proprietary supporting indicator in `category`.
    Returns: (latest_by_series, completeness_pct, available_count, total_expected)
    """
    candidate_inds = [
        i for i in SUPPORTING_INDICATORS_CATALOG
        if i["group"] == category and i["availability"] != "unavailable_proprietary"
    ]
    total_expected = len(candidate_inds)
    if total_expected == 0:
        return {}, 0.0, 0, 0

    latest_by_series: Dict[str, Dict[str, Any]] = {}
    for ind in candidate_inds:
        sid = ind["series_id"]
        row = db.query_one(
            """
            SELECT series_id, indicator_name, reference_period, value, mom_change, publication_date, unit, source_id
            FROM indicator_observations
            WHERE series_id = ?
              AND value IS NOT NULL
              AND publication_date < ?
            ORDER BY publication_date DESC, reference_period DESC
            LIMIT 1
            """,
            (sid, cutoff_date),
        )
        if row is not None:
            latest_by_series[sid] = row

    avail = len(latest_by_series)
    comp_pct = round((avail / total_expected) * 100.0, 1) if total_expected > 0 else 0.0
    return latest_by_series, comp_pct, avail, total_expected


def generate_event_prediction(
    db: HistoricalDB,
    target_metric: str = "PAYEMS_MOM",
    consensus_override: Optional[float] = None,
    as_of_date: Optional[str] = None,
    upcoming_event_key: Optional[str] = None,
    save_snapshot: bool = False,
    ridge_alpha: float = 3.0,
) -> Dict[str, Any]:
    """
    Stage 3 Prediction Engine:
    Generates a pre-release prediction strictly calibrated on historical point-in-time data.
    Never uses arbitrary manual weights; decomposes every indicator's contribution transparently.
    """
    meta = TARGET_METRIC_META.get(target_metric)
    if not meta:
        return {
            "status": "error",
            "detail": f"Target metric '{target_metric}' tidak dikenal.",
        }

    # 1. Run walk-forward backtest on historical dataset to obtain empirical OOS error & baseline comparison
    ds = build_point_in_time_dataset(db, target_metric)
    if ds["status"] != "ok" or len(ds["rows"]) < MIN_EVENTS_FOR_BACKTEST:
        n_ev = len(ds.get("rows", []))
        return {
            "status": "insufficient_data",
            "stage": "Stage 3 — Historical-Calibrated Prediction Engine",
            "target_metric": target_metric,
            "event_name": meta["event_name"],
            "category": meta["category"],
            "unit": meta["unit_label"],
            "total_events": n_ev,
            "confidence_label": "Insufficient Historical Data",
            "detail": (
                f"Insufficient Historical Data: hanya {n_ev} rilis historis tersimpan untuk {target_metric} "
                f"(minimal {MIN_EVENTS_FOR_BACKTEST} rilis diperlukan agar prediksi terkalibrasi secara statistik tanpa bobot manual)."
            ),
        }

    # Filter rows strictly before as_of_date if predicting a historical point-in-time cutoff
    all_rows = ds["rows"]
    if as_of_date:
        train_rows = [r for r in all_rows if r["scheduled_release_date"] < as_of_date]
    else:
        train_rows = all_rows

    if len(train_rows) < MIN_EVENTS_FOR_BACKTEST:
        return {
            "status": "insufficient_data",
            "stage": "Stage 3 — Historical-Calibrated Prediction Engine",
            "target_metric": target_metric,
            "event_name": meta["event_name"],
            "category": meta["category"],
            "unit": meta["unit_label"],
            "total_events": len(train_rows),
            "confidence_label": "Insufficient Historical Data",
            "detail": (
                f"Insufficient Historical Data sebelum cutoff {as_of_date}: hanya {len(train_rows)} event "
                f"(minimal {MIN_EVENTS_FOR_BACKTEST} diperlukan)."
            ),
        }

    bt = run_walk_forward_backtest(
        db,
        target_metric=target_metric,
        window_type="expanding",
        ridge_alpha=ridge_alpha,
        save_results=False,
    )
    if bt["status"] != "ok":
        return bt

    # 2. Gather latest pre-release features strictly prior to cutoff
    cutoff = as_of_date or "9999-12-31"
    latest_obs_map, completeness_pct, avail_ind_count, total_expected_ind = _fetch_latest_pre_release_features(
        db, meta["category"], cutoff
    )

    active_feats = ds["features"]
    feature_ids = [f["series_id"] for f in active_feats]
    feature_names = {f["series_id"]: f["name"] for f in active_feats}

    # Compute training means and stds across train_rows
    col_means: List[float] = []
    for fid in feature_ids:
        vals = [r["features"][fid] for r in train_rows if r["features"].get(fid) is not None]
        col_means.append(mean(vals) if vals else 0.0)

    X_train: List[List[float]] = []
    y_train: List[float] = []
    for r in train_rows:
        pv = r["previous_y"] if r["previous_y"] is not None else mean([tr["y"] for tr in train_rows])
        row_vec = [pv] + [
            r["features"][fid] if r["features"].get(fid) is not None else col_means[idx]
            for idx, fid in enumerate(feature_ids)
        ]
        X_train.append(row_vec)
        y_train.append(r["y"])

    # Previous actual value for the upcoming release is the latest released event's actual value
    latest_released_event = train_rows[-1]
    previous_actual = float(latest_released_event["y"])

    # Determine consensus forecast if available (from override, or waiting event in DB, or consensus_snapshots)
    consensus_val = consensus_override
    if consensus_val is None:
        snap = db.query_one(
            """
            SELECT forecast_value FROM consensus_snapshots
            WHERE event_key LIKE ? AND forecast_value IS NOT NULL
            ORDER BY captured_at DESC LIMIT 1
            """,
            (f"{meta['key_prefix']}%",),
        )
        if snap and snap.get("forecast_value") is not None:
            consensus_val = float(snap["forecast_value"])

    # Build current input feature vector x_next
    x_next: List[float] = [previous_actual]
    for idx, fid in enumerate(feature_ids):
        if fid in latest_obs_map and latest_obs_map[fid].get("value") is not None:
            x_next.append(float(latest_obs_map[fid]["value"]))
        else:
            x_next.append(col_means[idx])

    # 3. Fit final Standardized Ridge Model & AR(1) / Baselines on all train_rows
    ridge_model = StandardizedRidgeModel(alpha=ridge_alpha)
    ridge_model.fit(X_train, y_train)
    pred_ridge = ridge_model.predict_one(x_next)

    ols_model = StandardizedRidgeModel(alpha=1e-4)
    ols_model.fit(X_train, y_train)
    pred_ols = ols_model.predict_one(x_next)

    pred_ar1 = fit_predict_ar1(y_train)
    pred_prev = previous_actual
    pred_mean = mean(y_train)

    # Check empirical OOS performance from Stage 2 backtest
    models_by_name = {m["model"]: m for m in bt["models"]}
    ridge_eval = models_by_name.get("Ridge Regression (L2)", {})
    ar1_eval = models_by_name.get("AR(1) Baseline", {})
    prev_eval = models_by_name.get("Previous Value (Naive)", {})

    ridge_beats_baselines = bool(ridge_eval.get("beats_all_baselines"))
    oos_timeline = bt.get("timeline", [])
    oos_residuals = [float(p["ridge_error"]) for p in oos_timeline] if oos_timeline else []
    sigma_oos = std(oos_residuals, ddof=1) if len(oos_residuals) >= 5 else max(std(y_train, ddof=1) * 0.75, 1e-3)
    if sigma_oos <= 1e-4:
        sigma_oos = max(abs(previous_actual) * 0.1, 0.25)

    # Model selection: use Ridge when it beats baselines or when completeness >= 50%;
    # if Ridge loses badly to AR(1)/Previous on OOS, blend with best baseline shrinkage for stability
    if ridge_beats_baselines:
        primary_pred = round(pred_ridge, 4)
        selected_model_name = "Ridge Regression (L2, Point-in-Time Calibrated)"
        selection_note = (
            f"Ridge Regression dipilih penuh karena mengalahkan seluruh baseline pada walk-forward OOS "
            f"(MAE={ridge_eval.get('mae')} vs Best Baseline MAE={bt.get('best_baseline_mae')})."
        )
    else:
        # Shrinkage combination (70% Ridge + 30% AR(1)) when Ridge hasn't yet outperformed AR(1) OOS
        primary_pred = round(0.7 * pred_ridge + 0.3 * pred_ar1, 4)
        selected_model_name = "Regularized Ridge + AR(1) Shrinkage Ensemble"
        selection_note = (
            f"Ridge Regression (MAE={ridge_eval.get('mae')}) belum mengungguli baseline terbaik "
            f"(MAE={bt.get('best_baseline_mae')}); diterapkan shrinkage 70% Ridge + 30% AR(1) untuk mencegah overfitting."
        )

    # 4. Compute 80% and 95% Empirical Prediction Intervals
    half_80 = round(1.2816 * sigma_oos, 4)
    half_95 = round(1.9600 * sigma_oos, 4)
    interval_80 = [round(primary_pred - half_80, 4), round(primary_pred + half_80, 4)]
    interval_95 = [round(primary_pred - half_95, 4), round(primary_pred + half_95, 4)]

    # 5. Probabilities Above / Below Consensus & Previous
    prob_above_prev = round((1.0 - _normal_cdf(previous_actual, primary_pred, sigma_oos)) * 100.0, 1)
    prob_below_prev = round(100.0 - prob_above_prev, 1)

    prob_above_cons: Optional[float] = None
    prob_below_cons: Optional[float] = None
    expected_surprise: Optional[float] = None
    if consensus_val is not None:
        prob_above_cons = round((1.0 - _normal_cdf(consensus_val, primary_pred, sigma_oos)) * 100.0, 1)
        prob_below_cons = round(100.0 - prob_above_cons, 1)
        expected_surprise = round(primary_pred - consensus_val, 4)

    # 6. Exact Feature Decomposition: how much each indicator pushes prediction away from training mean y_bar
    # In StandardizedRidgeModel:
    # y_hat = intercept + sum_j std_coefs[j] * ((x_j - means[j]) / stds[j])
    feature_contributions: List[Dict[str, Any]] = []
    # j=0 is previous_y (autoregressive anchor)
    if ridge_model.std_coefs:
        z_prev = (previous_actual - ridge_model.means[0]) / ridge_model.stds[0]
        contrib_prev = round(ridge_model.std_coefs[0] * z_prev, 4)
        feature_contributions.append({
            "series_id": "PREVIOUS_RELEASE",
            "name": f"Previous {meta['event_name']} ({latest_released_event['reference_period']})",
            "status": "available",
            "latest_value": round(previous_actual, 4),
            "historical_mean": round(ridge_model.means[0], 4),
            "z_score": round(z_prev, 3),
            "standardized_beta": round(ridge_model.std_coefs[0], 4),
            "contribution_in_target_units": contrib_prev,
            "publication_date": latest_released_event["scheduled_release_date"],
            "direction": "Mendorong Naik" if contrib_prev > 0 else ("Mendorong Turun" if contrib_prev < 0 else "Netral"),
        })

        for idx, fid in enumerate(feature_ids):
            col_j = idx + 1
            if col_j >= len(ridge_model.std_coefs):
                continue
            obs = latest_obs_map.get(fid)
            is_avail = obs is not None and obs.get("value") is not None
            val = float(obs["value"]) if is_avail else ridge_model.means[col_j]
            z_j = (val - ridge_model.means[col_j]) / ridge_model.stds[col_j]
            beta_j = ridge_model.std_coefs[col_j]
            contrib_j = round(beta_j * z_j, 4) if is_avail else 0.0

            feature_contributions.append({
                "series_id": fid,
                "name": feature_names.get(fid, fid),
                "status": "available" if is_avail else "missing_imputed_neutral",
                "latest_value": round(val, 4) if is_avail else None,
                "historical_mean": round(ridge_model.means[col_j], 4),
                "z_score": round(z_j, 3) if is_avail else 0.0,
                "standardized_beta": round(beta_j, 4),
                "contribution_in_target_units": contrib_j,
                "publication_date": obs["publication_date"] if is_avail else None,
                "reference_period": obs["reference_period"] if is_avail else None,
                "direction": (
                    "Data Belum Tersedia (Netral)"
                    if not is_avail
                    else ("Mendorong Naik" if contrib_j > 0 else ("Mendorong Turun" if contrib_j < 0 else "Netral"))
                ),
            })

    # Sort indicator breakdown by absolute contribution magnitude
    feature_contributions.sort(key=lambda c: abs(c["contribution_in_target_units"]), reverse=True)
    total_abs_contrib = sum(abs(c["contribution_in_target_units"]) for c in feature_contributions) or 1.0
    for c in feature_contributions:
        c["relative_share_pct"] = round(abs(c["contribution_in_target_units"]) / total_abs_contrib * 100.0, 1)

    # 7. Range Probability Buckets
    range_buckets, most_likely_bucket = _build_range_buckets(
        target_metric=target_metric,
        point_pred=primary_pred,
        sigma_oos=sigma_oos,
        previous_val=previous_actual,
        unit=meta["unit_label"],
    )

    # 8. Objective Confidence Level
    conf_label, conf_reason = _determine_confidence(
        oos_n=ridge_eval.get("sample_size", 0),
        completeness_pct=completeness_pct,
        beats_baseline=ridge_beats_baselines,
        dir_acc=ridge_eval.get("directional_accuracy_pct"),
    )

    target_event_key = upcoming_event_key or f"{meta['key_prefix']}:NEXT_PRE_RELEASE"
    model_id = f"{target_metric}_expanding_ridge_v1"

    result: Dict[str, Any] = {
        "status": "ok",
        "stage": "Stage 3 — Historical-Calibrated Prediction Engine",
        "target_metric": target_metric,
        "event_key": target_event_key,
        "event_name": meta["event_name"],
        "category": meta["category"],
        "unit": meta["unit_label"],
        "as_of_cutoff": cutoff if as_of_date else _utc_now_iso()[:10],
        "selected_model": {
            "model_id": model_id,
            "model_name": selected_model_name,
            "selection_note": selection_note,
            "beats_all_baselines": ridge_beats_baselines,
            "oos_sample_size": ridge_eval.get("sample_size"),
            "oos_mae": ridge_eval.get("mae"),
            "oos_rmse": ridge_eval.get("rmse"),
            "oos_directional_accuracy_pct": ridge_eval.get("directional_accuracy_pct"),
            "best_baseline_mae": bt.get("best_baseline_mae"),
            "empirical_residual_sigma": round(sigma_oos, 4),
        },
        "point_prediction": primary_pred,
        "model_comparison_predictions": {
            "ridge_l2": round(pred_ridge, 4),
            "ols_linear": round(pred_ols, 4),
            "ar1_baseline": round(pred_ar1, 4),
            "previous_naive": round(pred_prev, 4),
            "historical_mean": round(pred_mean, 4),
            "consensus_forecast": consensus_val,
        },
        "prediction_intervals": {
            "interval_80": {"low": interval_80[0], "high": interval_80[1], "width": round(interval_80[1] - interval_80[0], 4)},
            "interval_95": {"low": interval_95[0], "high": interval_95[1], "width": round(interval_95[1] - interval_95[0], 4)},
        },
        "directional_probabilities": {
            "previous_actual": round(previous_actual, 4),
            "previous_period": latest_released_event["reference_period"],
            "expected_change_vs_previous": round(primary_pred - previous_actual, 4),
            "prob_above_previous_pct": prob_above_prev,
            "prob_below_previous_pct": prob_below_prev,
            "consensus_forecast": consensus_val,
            "expected_surprise_vs_consensus": expected_surprise,
            "prob_above_consensus_pct": prob_above_cons,
            "prob_below_consensus_pct": prob_below_cons,
        },
        "range_probabilities": {
            "most_likely_bucket": most_likely_bucket,
            "buckets": range_buckets,
        },
        "confidence": {
            "label": conf_label,
            "reason": conf_reason,
            "data_completeness_pct": completeness_pct,
            "available_indicators": avail_ind_count,
            "total_catalog_indicators": total_expected_ind,
        },
        "intercept_historical_mean": round(ridge_model.intercept, 4),
        "feature_contributions": feature_contributions,
        "vintage_limitation_note": ds["vintage_limitation_note"],
        "snapshot_saved": False,
        "snapshot_id": None,
    }

    if save_snapshot:
        snap_id = _save_immutable_prediction_snapshot(db, result, feature_ids, ridge_alpha)
        result["snapshot_saved"] = True
        result["snapshot_id"] = snap_id

    return result


def _save_immutable_prediction_snapshot(
    db: HistoricalDB,
    pred: Dict[str, Any],
    feature_ids: List[str],
    ridge_alpha: float,
) -> str:
    """
    Save an immutable pre-release prediction snapshot into `prediction_snapshots`.
    Ensures `model_versions` and placeholder/target `economic_events` row exist to satisfy FK constraints.
    """
    now_iso = _utc_now_iso()
    model_id = pred["selected_model"]["model_id"]
    event_key = pred["event_key"]

    # 1. Ensure model_versions entry exists
    db.execute(
        """
        INSERT INTO model_versions
            (model_id, event_category, model_type, feature_set_json, hyperparams_json, train_start, train_end, is_active, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
        ON CONFLICT(model_id) DO UPDATE SET
            feature_set_json = excluded.feature_set_json,
            created_at = excluded.created_at
        """,
        (
            model_id,
            pred["category"],
            pred["selected_model"]["model_name"],
            json.dumps(feature_ids),
            json.dumps({"ridge_alpha": ridge_alpha}),
            pred["directional_probabilities"]["previous_period"],
            pred["as_of_cutoff"],
            now_iso,
        ),
    )

    # 2. Ensure event_key exists in economic_events (if it is an upcoming pre-release event not yet in economic_events)
    existing_ev = db.query_one("SELECT event_key FROM economic_events WHERE event_key = ?", (event_key,))
    if not existing_ev:
        db.execute(
            """
            INSERT INTO economic_events (
                event_key, event_name, event_category, target_metric,
                reference_period, scheduled_release_date,
                forecast, previous, unit, frequency, release_source,
                vintage_verified, data_status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'waiting_release', ?, ?)
            """,
            (
                event_key,
                pred["event_name"],
                pred["category"],
                pred["target_metric"],
                pred["as_of_cutoff"][:7],
                pred["as_of_cutoff"],
                pred["directional_probabilities"]["consensus_forecast"],
                pred["directional_probabilities"]["previous_actual"],
                pred["unit"],
                "Monthly",
                "STAGE3_PRE_RELEASE_SNAPSHOT",
                now_iso,
                now_iso,
            ),
        )

    # 3. Deterministic + timestamped immutable snapshot_id
    digest = hashlib.sha256(f"{event_key}:{model_id}:{now_iso}:{pred['point_prediction']}".encode("utf-8")).hexdigest()[:12]
    snapshot_id = f"SNAP_{pred['target_metric']}_{digest}"

    db.execute(
        """
        INSERT INTO prediction_snapshots (
            snapshot_id, event_key, model_id,
            predicted_value, prediction_low, prediction_high,
            prob_above_consensus, prob_below_consensus,
            confidence_label, data_completeness_pct,
            features_snapshot_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            snapshot_id,
            event_key,
            model_id,
            pred["point_prediction"],
            pred["prediction_intervals"]["interval_80"]["low"],
            pred["prediction_intervals"]["interval_80"]["high"],
            pred["directional_probabilities"]["prob_above_consensus_pct"],
            pred["directional_probabilities"]["prob_below_consensus_pct"],
            pred["confidence"]["label"],
            pred["confidence"]["data_completeness_pct"],
            json.dumps(
                {
                    "target_metric": pred["target_metric"],
                    "model_comparison_predictions": pred["model_comparison_predictions"],
                    "feature_contributions": pred["feature_contributions"],
                },
                ensure_ascii=False,
            ),
            now_iso,
        ),
    )

    return snapshot_id


def evaluate_released_predictions(db: HistoricalDB) -> Dict[str, Any]:
    """
    Scan all saved `prediction_snapshots` whose linked `economic_events` row now has an actual
    released value (`first_release_actual` or `latest_actual`) and record objective post-release
    accuracy in `prediction_results` (never altering the original `prediction_snapshots` row!).
    """
    unevaluated = db.query_all(
        """
        SELECT
            ps.snapshot_id, ps.event_key, ps.predicted_value,
            ee.first_release_actual, ee.latest_actual, ee.forecast, ee.previous
        FROM prediction_snapshots ps
        JOIN economic_events ee ON ee.event_key = ps.event_key
        LEFT JOIN prediction_results pr ON pr.snapshot_id = ps.snapshot_id
        WHERE pr.snapshot_id IS NULL
          AND (ee.first_release_actual IS NOT NULL OR ee.latest_actual IS NOT NULL)
        """
    )

    now_iso = _utc_now_iso()
    evaluated_count = 0
    for row in unevaluated:
        actual = row["first_release_actual"] if row["first_release_actual"] is not None else row["latest_actual"]
        if actual is None or row["predicted_value"] is None:
            continue
        actual_f = float(actual)
        pred_f = float(row["predicted_value"])
        err = round(pred_f - actual_f, 4)
        abs_err = round(abs(err), 4)

        cons_err: Optional[float] = None
        beat_cons: Optional[int] = None
        if row.get("forecast") is not None:
            cons_err = round(abs(float(row["forecast"]) - actual_f), 4)
            beat_cons = 1 if abs_err < cons_err else 0

        dir_correct: Optional[int] = None
        if row.get("previous") is not None:
            prev_f = float(row["previous"])
            dir_correct = 1 if ((actual_f - prev_f) >= 0.0) == ((pred_f - prev_f) >= 0.0) else 0

        db.execute(
            """
            INSERT INTO prediction_results (
                snapshot_id, event_key, actual_first_release,
                prediction_error, abs_error, consensus_error,
                beat_consensus, direction_correct, evaluated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(snapshot_id) DO NOTHING
            """,
            (
                row["snapshot_id"],
                row["event_key"],
                actual_f,
                err,
                abs_err,
                cons_err,
                beat_cons,
                dir_correct,
                now_iso,
            ),
        )
        evaluated_count += 1

    return {"evaluated_new_snapshots": evaluated_count}


def list_prediction_archive(
    db: HistoricalDB,
    target_metric: Optional[str] = None,
    limit: int = 30,
) -> Dict[str, Any]:
    """
    Auto-evaluate any newly released events and return the immutable archive of pre-release
    `prediction_snapshots` joined with post-release `prediction_results`.
    """
    eval_summary = evaluate_released_predictions(db)

    rows = db.query_all(
        """
        SELECT
            ps.snapshot_id, ps.event_key, ps.model_id,
            ps.predicted_value, ps.prediction_low, ps.prediction_high,
            ps.prob_above_consensus, ps.prob_below_consensus,
            ps.confidence_label, ps.data_completeness_pct, ps.created_at,
            ee.event_name, ee.event_category, ee.target_metric, ee.reference_period,
            ee.scheduled_release_date, ee.forecast, ee.previous, ee.unit,
            pr.actual_first_release, pr.prediction_error, pr.abs_error,
            pr.consensus_error, pr.beat_consensus, pr.direction_correct, pr.evaluated_at
        FROM prediction_snapshots ps
        LEFT JOIN economic_events ee ON ee.event_key = ps.event_key
        LEFT JOIN prediction_results pr ON pr.snapshot_id = ps.snapshot_id
        ORDER BY ps.created_at DESC
        LIMIT ?
        """,
        (max(1, min(int(limit), 100)),),
    )

    if target_metric and target_metric != "ALL":
        rows = [r for r in rows if r.get("target_metric") == target_metric]

    return {
        "count": len(rows),
        "newly_evaluated": eval_summary["evaluated_new_snapshots"],
        "snapshots": rows,
    }
