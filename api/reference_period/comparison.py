"""
Historical Analysis & Walk-Forward Comparison Engine for Economic Reference Period Optimization.

Compares 4 approaches strictly out-of-sample on the exact same chronological test set
(ZERO look-ahead bias: every observation must satisfy `publication_date < scheduled_release_date`):

  Approach A : Latest available observation prior to release (no reference-period alignment)
  Approach B : Same reference-period alignment (survey week for NFP claims, period avg for
               high-frequency prices, explicit lagged fallback for structurally lagged series)
  Approach C : Approach B + historical trend features (3P/6P/12P momentum + CPI Base Effect)
  Approach D : Walk-forward backtest-optimized combination of reference period, historical
               lookback window [1, 3, 6, 12, 24, 36, 60] months, and lag [0, 1, 2]

Evaluates all approaches against:
  - Previous Period Baseline (Naive)
  - Consensus Forecast Baseline (when captured in DB; honestly flagged when unavailable)
  - Historical Mean Baseline
using MAE, RMSE, Mean Error (Bias), R², Directional Accuracy, Incremental Predictive Value,
and 80% Prediction Interval Coverage.
"""

from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from api.backtesting.stats_core import (
        StandardizedRidgeModel,
        evaluate_predictions,
        mean,
        pearson_corr,
        std,
    )
    from api.historical.catalog import TARGET_EVENTS_CATALOG
    from api.historical.db import HistoricalDB
except ImportError:
    from backtesting.stats_core import (
        StandardizedRidgeModel,
        evaluate_predictions,
        mean,
        pearson_corr,
        std,
    )
    from historical.catalog import TARGET_EVENTS_CATALOG
    from historical.db import HistoricalDB

from .configs import (
    EVENT_REFERENCE_RULES,
    LAG_CANDIDATES_PERIODS,
    LOOKBACK_CANDIDATES_MONTHS,
    RELEVANCE_STATUSES,
    TARGET_METRIC_TO_EVENT,
)
from .engine import (
    compute_cpi_base_effect,
    get_bls_survey_week,
    get_month_saturdays,
    months_diff,
    normalize_obs_reference_period,
    parse_iso_date,
    parse_period_to_ym,
    select_aligned_observation,
)

MIN_EVENTS_FOR_COMPARISON = 14
TARGET_META_BY_METRIC: Dict[str, Dict[str, Any]] = {
    t["target_metric"]: t for t in TARGET_EVENTS_CATALOG
}


def _load_target_events(db: HistoricalDB, target_metric: str) -> List[Dict[str, Any]]:
    return db.query_all(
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


def _load_indicator_observations(
    db: HistoricalDB, series_ids: Sequence[str]
) -> Dict[str, List[Dict[str, Any]]]:
    obs_by_series: Dict[str, List[Dict[str, Any]]] = {sid: [] for sid in series_ids}
    if not series_ids:
        return obs_by_series
    placeholders = ",".join(["?"] * len(series_ids))
    rows = db.query_all(
        f"""
        SELECT series_id, reference_period, value, publication_date, frequency
        FROM indicator_observations
        WHERE series_id IN ({placeholders})
          AND value IS NOT NULL
          AND publication_date IS NOT NULL
        ORDER BY series_id ASC, publication_date ASC, reference_period ASC
        """,
        tuple(series_ids),
    )
    for r in rows:
        obs_by_series[r["series_id"]].append(r)
    return obs_by_series


def _load_history_event_series(db: HistoricalDB, target_metric: str) -> List[Dict[str, Any]]:
    """Load an economic_events target metric as pseudo-observations for cross-event / base-effect features."""
    rows = _load_target_events(db, target_metric)
    out: List[Dict[str, Any]] = []
    for ev in rows:
        use_first = bool(ev.get("vintage_verified")) and ev.get("first_release_actual") is not None
        val = float(ev["first_release_actual"]) if use_first else float(ev["latest_actual"])
        out.append({
            "series_id": f"HIST:{target_metric}",
            "reference_period": str(ev["reference_period"]),
            "value": val,
            "publication_date": str(ev["scheduled_release_date"])[:10],
            "frequency": "monthly" if "-Q" not in str(ev["reference_period"]) else "quarterly",
        })
    return out


def _select_unaligned_latest(
    observations: Sequence[Dict[str, Any]], cutoff_date: str
) -> Optional[Dict[str, Any]]:
    """Approach A: latest observation published strictly before cutoff_date, ignoring reference period."""
    cutoff_iso = str(cutoff_date)[:10]
    best = None
    for o in observations:
        if o.get("value") is None:
            continue
        pub_d = str(o.get("publication_date") or "")[:10]
        if not pub_d or pub_d >= cutoff_iso:
            continue
        best = o
    return best


def _compute_lookback_mean(
    observations: Sequence[Dict[str, Any]],
    ind_freq: str,
    target_ref_period: str,
    cutoff_date: str,
    lookback_months: int,
    lag_periods: int = 0,
) -> Optional[float]:
    """
    Compute the trailing average of an indicator over `lookback_months` ending at
    `target_ref_period - lag_periods`, strictly filtering `publication_date < cutoff_date`
    and never touching periods after `target_ref_period`.
    """
    cutoff_iso = str(cutoff_date)[:10]
    vals: List[float] = []
    min_months_back = lag_periods
    max_months_back = lag_periods + max(1, lookback_months) - 1

    for o in observations:
        if o.get("value") is None:
            continue
        pub_d = str(o.get("publication_date") or "")[:10]
        if not pub_d or pub_d >= cutoff_iso:
            continue
        obs_p = normalize_obs_reference_period(str(o["reference_period"]), "monthly" if ind_freq != "quarterly" else "quarterly")
        dm = months_diff(target_ref_period, obs_p)
        if dm is None:
            continue
        if min_months_back <= dm <= max_months_back:
            vals.append(float(o["value"]))

    if not vals:
        return None
    return round(sum(vals) / len(vals), 4)


def _walk_forward_ridge_eval(
    rows: Sequence[Dict[str, Any]],
    feature_getter,
    feature_names: Sequence[str],
    min_train: int,
    ridge_alpha: float = 3.0,
) -> Tuple[List[float], List[float], List[float]]:
    """
    Run strict expanding-window walk-forward Ridge regression for rows[min_train:].
    Returns (preds, interval_lows, interval_highs).
    All missing-value imputation uses ONLY training-window means (zero leakage).
    """
    preds: List[float] = []
    lows: List[float] = []
    highs: List[float] = []
    oos_residuals: List[float] = []

    for t in range(min_train, len(rows)):
        train_rows = rows[:t]
        test_row = rows[t]
        y_train = [r["y"] for r in train_rows]

        # Compute training column means strictly on train_rows
        col_means: List[float] = []
        for fn in feature_names:
            vs = [feature_getter(r, fn) for r in train_rows]
            clean = [v for v in vs if v is not None]
            col_means.append(mean(clean) if clean else 0.0)

        X_tr: List[List[float]] = []
        for r in train_rows:
            prev_v = r["previous_y"] if r["previous_y"] is not None else mean(y_train)
            vec = [prev_v] + [
                feature_getter(r, fn) if feature_getter(r, fn) is not None else col_means[idx]
                for idx, fn in enumerate(feature_names)
            ]
            X_tr.append(vec)

        test_prev = test_row["previous_y"] if test_row["previous_y"] is not None else mean(y_train)
        x_te = [test_prev] + [
            feature_getter(test_row, fn) if feature_getter(test_row, fn) is not None else col_means[idx]
            for idx, fn in enumerate(feature_names)
        ]

        model = StandardizedRidgeModel(alpha=ridge_alpha)
        model.fit(X_tr, y_train)
        pred = model.predict_one(x_te)

        # Calibrated 80% OOS interval using strictly past residuals
        if len(oos_residuals) >= 5:
            sigma = std(oos_residuals, ddof=1)
        else:
            sigma = std(y_train, ddof=1) * 0.75
        half_w = 1.2816 * max(sigma, 1e-4)

        preds.append(round(pred, 4))
        lows.append(round(pred - half_w, 4))
        highs.append(round(pred + half_w, 4))
        oos_residuals.append(test_row["y"] - pred)

    return preds, lows, highs


def _evaluate_lookback_windows(
    rows: Sequence[Dict[str, Any]],
    ind_key: str,
    ind_name: str,
    min_train: int,
) -> Dict[str, Any]:
    """
    Empirically test candidate lookback windows [1, 3, 6, 12, 24, 36, 60] months
    out-of-sample (single indicator + previous_y vs Previous Value Baseline).
    Never guesses or fabricates metrics when history is shorter than the window.
    """
    n_events = len(rows)
    window_results: List[Dict[str, Any]] = []
    best_win: Optional[Dict[str, Any]] = None

    # Precompute naive baseline MAE on the same OOS slice
    oos_actuals = [rows[t]["y"] for t in range(min_train, n_events)]
    oos_prevs = [rows[t]["previous_y"] if rows[t]["previous_y"] is not None else rows[t - 1]["y"] for t in range(min_train, n_events)]
    base_mae = evaluate_predictions(oos_actuals, oos_prevs, oos_prevs).get("mae")

    for lb in LOOKBACK_CANDIDATES_MONTHS:
        # Check whether dataset actually spans at least `lb` months for meaningful evaluation
        if n_events < lb + 6 and lb >= 24:
            # Still test if enough non-null OOS rows exist with genuine >= lb span
            valid_span = sum(
                1 for t in range(min_train, n_events)
                if rows[t]["lookbacks"].get(ind_key, {}).get(lb) is not None and t >= lb
            )
            if valid_span < 6:
                window_results.append({
                    "lookback_months": lb,
                    "status": "insufficient_history",
                    "sample_size": valid_span,
                    "oos_mae": None,
                    "mae_improvement_vs_prev": None,
                    "pearson_r": None,
                })
                continue

        # Collect OOS predictions for this single indicator at lookback `lb`
        feat_key = (ind_key, lb)
        non_null_total = sum(1 for r in rows if r["lookbacks"].get(ind_key, {}).get(lb) is not None)
        if non_null_total < max(8, int(n_events * 0.4)):
            window_results.append({
                "lookback_months": lb,
                "status": "insufficient_coverage",
                "sample_size": non_null_total,
                "oos_mae": None,
                "mae_improvement_vs_prev": None,
                "pearson_r": None,
            })
            continue

        preds, _, _ = _walk_forward_ridge_eval(
            rows,
            lambda r, fk: r["lookbacks"].get(fk[0], {}).get(fk[1]),
            [feat_key],
            min_train=min_train,
            ridge_alpha=3.0,
        )
        ev = evaluate_predictions(oos_actuals, preds, oos_prevs)
        paired_x = [r["lookbacks"][ind_key][lb] for r in rows if r["lookbacks"].get(ind_key, {}).get(lb) is not None]
        paired_y = [r["y"] for r in rows if r["lookbacks"].get(ind_key, {}).get(lb) is not None]
        p_r = pearson_corr(paired_x, paired_y)
        mae_val = ev.get("mae")
        imp = round(base_mae - mae_val, 4) if (base_mae is not None and mae_val is not None) else None

        entry = {
            "lookback_months": lb,
            "status": "ok",
            "sample_size": ev.get("sample_size", 0),
            "oos_mae": mae_val,
            "oos_rmse": ev.get("rmse"),
            "directional_accuracy_pct": ev.get("directional_accuracy_pct"),
            "mae_improvement_vs_prev": imp,
            "pearson_r": p_r,
        }
        window_results.append(entry)
        if mae_val is not None and (best_win is None or mae_val < best_win["oos_mae"]):
            best_win = entry

    return {
        "indicator_key": ind_key,
        "indicator_name": ind_name,
        "best_lookback_months": best_win["lookback_months"] if best_win else None,
        "best_oos_mae": best_win["oos_mae"] if best_win else None,
        "best_mae_improvement_vs_prev": best_win["mae_improvement_vs_prev"] if best_win else None,
        "windows": window_results,
    }


def _evaluate_nfp_weekly_relevance(
    events: Sequence[Dict[str, Any]],
    obs_by_series: Dict[str, List[Dict[str, Any]]],
    min_train: int,
) -> List[Dict[str, Any]]:
    """
    For NFP (PAYEMS_MOM), empirically compare the BLS survey reference week (week containing the 12th)
    against Week 1, Week 2, Week 3, Week 4, Monthly Average, and Unaligned Latest for ICSA & CCSA.
    """
    reports: List[Dict[str, Any]] = []
    for sid, label in [("ICSA", "Initial Jobless Claims"), ("CCSA", "Continuing Jobless Claims")]:
        obs = obs_by_series.get(sid, [])
        if not obs:
            continue

        week_modes = [
            ("survey_week_12th", "Minggu Survei BLS (mencakup tgl 12)"),
            ("week_1", "Pekan ke-1 bulan referensi"),
            ("week_2", "Pekan ke-2 bulan referensi"),
            ("week_3", "Pekan ke-3 bulan referensi"),
            ("week_4", "Pekan ke-4 bulan referensi"),
            ("month_avg", "Rata-rata seluruh pekan bulan referensi"),
            ("latest_unaligned", "Pekan terbaru sebelum rilis (tanpa penyelarasan)"),
        ]

        # Build rows per mode strictly enforcing publication_date < scheduled_release_date
        mode_rows: List[Dict[str, Any]] = []
        prev_y = None
        for ev in events:
            rel_d = str(ev["scheduled_release_date"])[:10]
            ref_p = str(ev["reference_period"])[:7]
            use_first = bool(ev.get("vintage_verified")) and ev.get("first_release_actual") is not None
            y_val = float(ev["first_release_actual"]) if use_first else float(ev["latest_actual"])

            visible = [o for o in obs if str(o["publication_date"])[:10] < rel_d]
            ym = parse_period_to_ym(ref_p)
            vals_by_mode: Dict[str, Optional[float]] = {m[0]: None for m in week_modes}

            if visible:
                vals_by_mode["latest_unaligned"] = float(visible[-1]["value"])

            if ym and visible:
                sw_sat = date.fromisoformat(get_bls_survey_week(ym[0], ym[1])["week_ending_saturday"])
                in_m = [o for o in visible if str(o["reference_period"])[:7] == ref_p]
                if in_m:
                    vals_by_mode["month_avg"] = round(sum(float(o["value"]) for o in in_m) / len(in_m), 4)
                    # Find closest to survey Saturday within ±2 days
                    best_sw = min(
                        in_m,
                        key=lambda o: abs((parse_iso_date(o["reference_period"]) - sw_sat).days)
                        if parse_iso_date(o["reference_period"]) else 999,
                    )
                    best_d = parse_iso_date(best_sw["reference_period"])
                    if best_d and abs((best_d - sw_sat).days) <= 2:
                        vals_by_mode["survey_week_12th"] = float(best_sw["value"])

                    sats = get_month_saturdays(ym[0], ym[1])
                    for w_idx, w_key in enumerate(["week_1", "week_2", "week_3", "week_4"]):
                        if w_idx < len(sats):
                            target_sat = sats[w_idx]
                            for o in in_m:
                                od = parse_iso_date(o["reference_period"])
                                if od and abs((od - target_sat).days) <= 2:
                                    vals_by_mode[w_key] = float(o["value"])
                                    break

            mode_rows.append({
                "y": y_val,
                "previous_y": prev_y if prev_y is not None else ev.get("previous"),
                "modes": vals_by_mode,
            })
            prev_y = y_val

        oos_actuals = [mode_rows[t]["y"] for t in range(min_train, len(mode_rows))]
        oos_prevs = [
            mode_rows[t]["previous_y"] if mode_rows[t]["previous_y"] is not None else mode_rows[t - 1]["y"]
            for t in range(min_train, len(mode_rows))
        ]
        base_mae = evaluate_predictions(oos_actuals, oos_prevs, oos_prevs).get("mae")

        mode_results: List[Dict[str, Any]] = []
        for m_key, m_label in week_modes:
            non_null = sum(1 for r in mode_rows if r["modes"].get(m_key) is not None)
            if non_null < max(8, int(len(mode_rows) * 0.4)):
                mode_results.append({
                    "mode": m_key, "label": m_label, "status": "insufficient_coverage",
                    "coverage_pct": round(non_null / len(mode_rows) * 100.0, 1),
                    "oos_mae": None, "mae_improvement_vs_prev": None, "pearson_r": None,
                })
                continue
            preds, _, _ = _walk_forward_ridge_eval(
                mode_rows,
                lambda r, mk: r["modes"].get(mk),
                [m_key],
                min_train=min_train,
                ridge_alpha=3.0,
            )
            ev = evaluate_predictions(oos_actuals, preds, oos_prevs)
            px = [r["modes"][m_key] for r in mode_rows if r["modes"].get(m_key) is not None]
            py = [r["y"] for r in mode_rows if r["modes"].get(m_key) is not None]
            mode_results.append({
                "mode": m_key,
                "label": m_label,
                "status": "ok",
                "coverage_pct": round(non_null / len(mode_rows) * 100.0, 1),
                "oos_mae": ev.get("mae"),
                "oos_rmse": ev.get("rmse"),
                "directional_accuracy_pct": ev.get("directional_accuracy_pct"),
                "mae_improvement_vs_prev": round(base_mae - ev["mae"], 4) if (base_mae is not None and ev.get("mae") is not None) else None,
                "pearson_r": pearson_corr(px, py),
            })

        ok_modes = [m for m in mode_results if m["status"] == "ok" and m["oos_mae"] is not None]
        best_mode = min(ok_modes, key=lambda m: m["oos_mae"]) if ok_modes else None
        reports.append({
            "series_id": sid,
            "name": label,
            "best_week_mode": best_mode["mode"] if best_mode else None,
            "best_week_label": best_mode["label"] if best_mode else None,
            "best_oos_mae": best_mode["oos_mae"] if best_mode else None,
            "modes": mode_results,
        })
    return reports


def run_reference_period_comparison(
    db: HistoricalDB,
    target_metric: str = "PAYEMS_MOM",
    min_train: int = 18,
    ridge_alpha: float = 3.0,
) -> Dict[str, Any]:
    """
    Execute full out-of-sample comparison of Approaches A, B, C, and D plus
    lookback window optimization [1, 3, 6, 12, 24, 36, 60] months and period validation.
    """
    event_id = TARGET_METRIC_TO_EVENT.get(target_metric)
    if not event_id or event_id not in EVENT_REFERENCE_RULES:
        return {
            "status": "error",
            "detail": f"Target metric '{target_metric}' belum memiliki konfigurasi reference period backtesting.",
            "supported_metrics": list(TARGET_METRIC_TO_EVENT.keys()),
        }

    cfg = EVENT_REFERENCE_RULES[event_id]
    meta = TARGET_META_BY_METRIC.get(target_metric, {"event_name": cfg["name"], "unit_label": ""})
    events = _load_target_events(db, target_metric)
    n_total = len(events)
    if n_total < MIN_EVENTS_FOR_COMPARISON:
        return {
            "status": "insufficient_data",
            "target_metric": target_metric,
            "event_id": event_id,
            "event_name": meta["event_name"],
            "total_events": n_total,
            "detail": (
                f"Insufficient Historical Data: tersedia {n_total} event untuk {target_metric} "
                f"(minimal {MIN_EVENTS_FOR_COMPARISON} event dibutuhkan untuk perbandingan A/B/C/D out-of-sample)."
            ),
        }

    eff_min_train = max(8, min(int(min_train), n_total - 4))
    target_freq = cfg["frequency"]
    stale_after = int(cfg.get("stale_after_periods", 2))

    # Load all available FRED / Calendar observations for this event's indicators
    fred_cal_rules = [i for i in cfg["indicators"] if i["source"] in ("FRED", "CALENDAR") and i.get("series_id")]
    series_ids = sorted({i["series_id"] for i in fred_cal_rules})
    obs_by_series = _load_indicator_observations(db, series_ids)

    # Load cross-event TARGET_HISTORY observations (e.g., CPI/Core CPI for PCE or FOMC, CPI MoM for Base Effect)
    hist_rules = [i for i in cfg["indicators"] if i["source"] == "TARGET_HISTORY" and i.get("series_id")]
    hist_series_map: Dict[str, List[Dict[str, Any]]] = {}
    for hr in hist_rules:
        m_name = str(hr["series_id"]).replace("HIST:", "")
        if m_name != target_metric:
            hist_series_map[hr["series_id"]] = _load_history_event_series(db, m_name)

    # Load CPI MoM series for exact Base Effect on CPI_YOY / CORE_CPI_YOY
    base_effect_mom_obs: List[Dict[str, Any]] = []
    if target_metric == "CPI_YOY":
        base_effect_mom_obs = _load_history_event_series(db, "CPI_MOM")
    elif target_metric == "CORE_CPI_YOY":
        base_effect_mom_obs = _load_history_event_series(db, "CORE_CPI_MOM")

    # Build aligned + unaligned + trend + lookback rows chronologically (STRICT anti-leakage)
    rows: List[Dict[str, Any]] = []
    status_tally = {s: 0 for s in RELEVANCE_STATUSES}
    indicator_status_tally: Dict[str, Dict[str, Any]] = {}
    leakage_violations = 0
    vintage_verified_count = 0
    past_ys: List[float] = []

    # Active indicator rules that have real DB observations
    evaluable_rules: List[Dict[str, Any]] = []
    unavailable_rules: List[Dict[str, Any]] = []
    for ind in cfg["indicators"]:
        sid = ind.get("series_id")
        if ind["source"] in ("FRED", "CALENDAR") and sid and obs_by_series.get(sid):
            evaluable_rules.append(ind)
        elif ind["source"] == "TARGET_HISTORY" and sid in hist_series_map and hist_series_map[sid]:
            evaluable_rules.append(ind)
        elif ind["source"] not in ("TARGET_HISTORY", "DERIVED"):
            unavailable_rules.append({
                "key": ind["key"],
                "name": ind["name"],
                "series_id": sid,
                "source": ind["source"],
                "relevance_status": "UNAVAILABLE",
                "reason": (
                    "Arsip historis tidak tersedia gratis / belum terekam di DB (tidak dikarang)."
                    if ind["source"] in ("CALENDAR", "UNAVAILABLE")
                    else "Belum ada observasi FRED di database untuk seri ini."
                ),
            })

    for ind in evaluable_rules:
        indicator_status_tally[ind["key"]] = {
            "key": ind["key"],
            "name": ind["name"],
            "series_id": ind["series_id"],
            "alignment": ind["alignment"],
            "counts": {s: 0 for s in RELEVANCE_STATUSES},
        }

    # Pre-cache aligned history per indicator to compute 3-period trend without re-scanning
    aligned_history: Dict[str, List[float]] = {ind["key"]: [] for ind in evaluable_rules}

    for ev in events:
        rel_date = str(ev["scheduled_release_date"])[:10]
        ref_period = str(ev["reference_period"])
        use_first = bool(ev.get("vintage_verified")) and ev.get("first_release_actual") is not None
        y_val = float(ev["first_release_actual"]) if use_first else float(ev["latest_actual"])
        if use_first:
            vintage_verified_count += 1

        feats_a: Dict[str, Optional[float]] = {}
        feats_b: Dict[str, Optional[float]] = {}
        feats_c: Dict[str, Optional[float]] = {}
        lookbacks_map: Dict[str, Dict[int, Optional[float]]] = {}
        lags_map: Dict[str, Dict[int, Optional[float]]] = {}

        # Historical target trend features (strictly from past_ys released prior to this step)
        feats_c["y_ma3"] = round(mean(past_ys[-3:]), 4) if len(past_ys) >= 3 else (past_ys[-1] if past_ys else None)
        feats_c["y_ma6"] = round(mean(past_ys[-6:]), 4) if len(past_ys) >= 6 else feats_c["y_ma3"]
        feats_c["y_ma12"] = round(mean(past_ys[-12:]), 4) if len(past_ys) >= 12 else feats_c["y_ma6"]

        # Exact CPI Base Effect feature (t-12 MoM dropping out of YoY window)
        if base_effect_mom_obs:
            be = compute_cpi_base_effect(base_effect_mom_obs, ref_period, cutoff_date=rel_date)
            feats_c["base_effect_drop_t12"] = be.get("dropping_mom_pct")

        for ind in evaluable_rules:
            ikey = ind["key"]
            sid = ind["series_id"]
            series_obs = (
                obs_by_series[sid] if ind["source"] in ("FRED", "CALENDAR") else hist_series_map[sid]
            )

            # Approach A: latest published < rel_date (unaligned)
            latest_a = _select_unaligned_latest(series_obs, rel_date)
            if latest_a is not None:
                if str(latest_a["publication_date"])[:10] >= rel_date:
                    leakage_violations += 1
                feats_a[ikey] = float(latest_a["value"])
            else:
                feats_a[ikey] = None

            # Approach B: reference-period aligned
            aligned = select_aligned_observation(
                series_obs,
                ind,
                target_ref_period=ref_period,
                cutoff_date=rel_date,
                target_freq=target_freq,
                stale_after_periods=stale_after,
                exclude_same_period=(ind["alignment"] == "HISTORY"),
            )
            if aligned["publication_date"] and str(aligned["publication_date"])[:10] >= rel_date:
                leakage_violations += 1

            st = aligned["relevance_status"]
            status_tally[st] = status_tally.get(st, 0) + 1
            indicator_status_tally[ikey]["counts"][st] += 1

            b_val = aligned["value"]
            feats_b[ikey] = b_val
            feats_c[ikey] = b_val

            # Approach C indicator momentum (strictly vs trailing aligned readings)
            hist_vals = aligned_history[ikey]
            if b_val is not None and len(hist_vals) >= 3:
                feats_c[f"{ikey}_trend3"] = round(b_val - mean(hist_vals[-3:]), 4)
            else:
                feats_c[f"{ikey}_trend3"] = None
            if b_val is not None:
                hist_vals.append(b_val)

            # Approach D precomputed lookbacks [1, 3, 6, 12, 24, 36, 60] & lags [0, 1, 2]
            lb_dict: Dict[int, Optional[float]] = {}
            for lb in LOOKBACK_CANDIDATES_MONTHS:
                if lb == 1:
                    lb_dict[1] = b_val
                else:
                    lb_dict[lb] = _compute_lookback_mean(
                        series_obs, ind["frequency"], ref_period, rel_date, lookback_months=lb, lag_periods=0
                    )
            lookbacks_map[ikey] = lb_dict

            lag_dict: Dict[int, Optional[float]] = {0: b_val}
            for lg in LAG_CANDIDATES_PERIODS:
                if lg > 0:
                    lag_dict[lg] = _compute_lookback_mean(
                        series_obs, ind["frequency"], ref_period, rel_date, lookback_months=1, lag_periods=lg
                    )
            lags_map[ikey] = lag_dict

        rows.append({
            "event_key": ev["event_key"],
            "reference_period": ref_period,
            "scheduled_release_date": rel_date,
            "y": y_val,
            "previous_y": past_ys[-1] if past_ys else ev.get("previous"),
            "forecast": ev.get("forecast"),
            "vintage_verified": use_first,
            "feats_a": feats_a,
            "feats_b": feats_b,
            "feats_c": feats_c,
            "lookbacks": lookbacks_map,
            "lags": lags_map,
        })
        past_ys.append(y_val)

    # Filter features with >= 40% coverage (consistent across approaches)
    min_cov = max(6, int(n_total * 0.40))
    active_a = [ind["key"] for ind in evaluable_rules if sum(1 for r in rows if r["feats_a"].get(ind["key"]) is not None) >= min_cov]
    active_b = [ind["key"] for ind in evaluable_rules if sum(1 for r in rows if r["feats_b"].get(ind["key"]) is not None) >= min_cov]
    c_candidates = list(active_b) + ["y_ma3", "y_ma6", "y_ma12"] + (["base_effect_drop_t12"] if base_effect_mom_obs else []) + [f"{k}_trend3" for k in active_b]
    active_c = [k for k in c_candidates if sum(1 for r in rows if r["feats_c"].get(k) is not None) >= min_cov]

    # Common OOS target & baselines
    oos_actuals = [rows[t]["y"] for t in range(eff_min_train, n_total)]
    oos_prevs = [rows[t]["previous_y"] if rows[t]["previous_y"] is not None else rows[t - 1]["y"] for t in range(eff_min_train, n_total)]
    oos_means = [round(mean([r["y"] for r in rows[:t]]), 4) for t in range(eff_min_train, n_total)]

    # Consensus baseline (only if captured in DB)
    cons_actuals = [rows[t]["y"] for t in range(eff_min_train, n_total) if rows[t].get("forecast") is not None]
    cons_preds = [float(rows[t]["forecast"]) for t in range(eff_min_train, n_total) if rows[t].get("forecast") is not None]
    cons_prevs = [
        rows[t]["previous_y"] if rows[t]["previous_y"] is not None else rows[t - 1]["y"]
        for t in range(eff_min_train, n_total)
        if rows[t].get("forecast") is not None
    ]

    # Run Approaches A, B, C
    preds_a, lows_a, highs_a = _walk_forward_ridge_eval(rows, lambda r, k: r["feats_a"].get(k), active_a, eff_min_train, ridge_alpha)
    preds_b, lows_b, highs_b = _walk_forward_ridge_eval(rows, lambda r, k: r["feats_b"].get(k), active_b, eff_min_train, ridge_alpha)
    preds_c, lows_c, highs_c = _walk_forward_ridge_eval(rows, lambda r, k: r["feats_c"].get(k), active_c, eff_min_train, ridge_alpha)

    # Run Approach D: Walk-forward backtest-optimized lookback + lag + alpha (strictly inside train[:t]!)
    preds_d: List[float] = []
    lows_d: List[float] = []
    highs_d: List[float] = []
    oos_res_d: List[float] = []
    last_selected_cfg: Dict[str, Any] = {}

    # Candidate choices per indicator: (mode, param) -> ('lb', L) or ('lag', g)
    d_candidates: List[Tuple[str, int]] = [("lb", lb) for lb in LOOKBACK_CANDIDATES_MONTHS] + [("lag", lg) for lg in LAG_CANDIDATES_PERIODS if lg > 0]

    def _get_d_val(r: Dict[str, Any], ikey: str, choice: Tuple[str, int]) -> Optional[float]:
        kind, param = choice
        if kind == "lb":
            return r["lookbacks"].get(ikey, {}).get(param)
        return r["lags"].get(ikey, {}).get(param)

    cached_choices: Dict[str, Tuple[str, int]] = {k: ("lb", 1) for k in active_b}
    cached_alpha = ridge_alpha
    cached_use_base = bool(base_effect_mom_obs)

    for step_idx, t in enumerate(range(eff_min_train, n_total)):
        train_rows = rows[:t]
        test_row = rows[t]
        y_train = [r["y"] for r in train_rows]

        # Re-optimize per-indicator lookback/lag strictly on train_rows every 3 steps (zero leakage!)
        if step_idx % 3 == 0 and len(train_rows) >= 10:
            inner_min = max(6, int(len(train_rows) * 0.65))
            inner_actuals = [train_rows[i]["y"] for i in range(inner_min, len(train_rows))]
            inner_prevs = [
                train_rows[i]["previous_y"] if train_rows[i]["previous_y"] is not None else train_rows[i - 1]["y"]
                for i in range(inner_min, len(train_rows))
            ]

            new_choices: Dict[str, Tuple[str, int]] = {}
            for ikey in active_b:
                best_ch = ("lb", 1)
                best_inner_mae = float("inf")
                for ch in d_candidates:
                    non_n = sum(1 for r in train_rows if _get_d_val(r, ikey, ch) is not None)
                    if non_n < max(6, int(len(train_rows) * 0.5)):
                        continue
                    in_preds, _, _ = _walk_forward_ridge_eval(
                        train_rows,
                        lambda r, pair: _get_d_val(r, pair[0], pair[1]),
                        [(ikey, ch)],
                        min_train=inner_min,
                        ridge_alpha=3.0,
                    )
                    m_err = mean([abs(in_preds[i] - inner_actuals[i]) for i in range(len(inner_actuals))])
                    if m_err < best_inner_mae:
                        best_inner_mae = m_err
                        best_ch = ch
                new_choices[ikey] = best_ch
            cached_choices = new_choices

            # Select best regularization alpha inside train_rows using chosen features
            best_a = ridge_alpha
            best_a_mae = float("inf")
            opt_specs = [(k, cached_choices[k]) for k in active_b]
            if cached_use_base:
                opt_specs.append(("__base__", ("base", 0)))

            def _spec_getter(r: Dict[str, Any], sp: Tuple[str, Tuple[str, int]]) -> Optional[float]:
                if sp[0] == "__base__":
                    return r["feats_c"].get("base_effect_drop_t12")
                return _get_d_val(r, sp[0], sp[1])

            for cand_alpha in (1.5, 4.0, 10.0):
                in_p, _, _ = _walk_forward_ridge_eval(
                    train_rows, _spec_getter, opt_specs, min_train=inner_min, ridge_alpha=cand_alpha
                )
                mae_a = mean([abs(in_p[i] - inner_actuals[i]) for i in range(len(inner_actuals))])
                if mae_a < best_a_mae:
                    best_a_mae = mae_a
                    best_a = cand_alpha
            cached_alpha = best_a
            last_selected_cfg = {
                "alpha": cached_alpha,
                "indicator_specs": {
                    k: (f"lookback_{v[1]}m" if v[0] == "lb" else f"lag_{v[1]}p")
                    for k, v in cached_choices.items()
                },
            }

        # Fit final step-t model on train_rows with selected specs and predict test_row
        opt_specs = [(k, cached_choices[k]) for k in active_b]
        if cached_use_base:
            opt_specs.append(("__base__", ("base", 0)))

        def _get_step(r: Dict[str, Any], sp: Tuple[str, Tuple[str, int]]) -> Optional[float]:
            if sp[0] == "__base__":
                return r["feats_c"].get("base_effect_drop_t12")
            return _get_d_val(r, sp[0], sp[1])

        col_means = []
        for sp in opt_specs:
            vs = [_get_step(r, sp) for r in train_rows]
            clean = [v for v in vs if v is not None]
            col_means.append(mean(clean) if clean else 0.0)

        X_tr = []
        for r in train_rows:
            pv = r["previous_y"] if r["previous_y"] is not None else mean(y_train)
            X_tr.append([pv] + [_get_step(r, sp) if _get_step(r, sp) is not None else col_means[idx] for idx, sp in enumerate(opt_specs)])

        te_pv = test_row["previous_y"] if test_row["previous_y"] is not None else mean(y_train)
        x_te = [te_pv] + [_get_step(test_row, sp) if _get_step(test_row, sp) is not None else col_means[idx] for idx, sp in enumerate(opt_specs)]

        m_d = StandardizedRidgeModel(alpha=cached_alpha)
        m_d.fit(X_tr, y_train)
        p_d = m_d.predict_one(x_te)

        sigma_d = std(oos_res_d, ddof=1) if len(oos_res_d) >= 5 else std(y_train, ddof=1) * 0.75
        hw_d = 1.2816 * max(sigma_d, 1e-4)
        preds_d.append(round(p_d, 4))
        lows_d.append(round(p_d - hw_d, 4))
        highs_d.append(round(p_d + hw_d, 4))
        oos_res_d.append(test_row["y"] - p_d)

    # Evaluate all approaches & baselines
    ev_prev = evaluate_predictions(oos_actuals, oos_prevs, oos_prevs)
    ev_mean = evaluate_predictions(oos_actuals, oos_means, oos_prevs)
    ev_cons = evaluate_predictions(cons_actuals, cons_preds, cons_prevs) if len(cons_actuals) >= 5 else None

    ev_a = evaluate_predictions(oos_actuals, preds_a, oos_prevs, lows_a, highs_a)
    ev_b = evaluate_predictions(oos_actuals, preds_b, oos_prevs, lows_b, highs_b)
    ev_c = evaluate_predictions(oos_actuals, preds_c, oos_prevs, lows_c, highs_c)
    ev_d = evaluate_predictions(oos_actuals, preds_d, oos_prevs, lows_d, highs_d)

    prev_mae = ev_prev.get("mae")
    a_mae = ev_a.get("mae")
    cons_mae = ev_cons.get("mae") if ev_cons else None

    def _pack(code: str, name: str, desc: str, ev_dict: Dict[str, Any], feat_count: int) -> Dict[str, Any]:
        m_val = ev_dict.get("mae")
        return {
            "approach": code,
            "name": name,
            "description": desc,
            "feature_count": feat_count,
            "sample_size": ev_dict.get("sample_size"),
            "mae": m_val,
            "rmse": ev_dict.get("rmse"),
            "mean_error": ev_dict.get("mean_bias"),
            "r_squared": ev_dict.get("r_squared"),
            "directional_accuracy_pct": ev_dict.get("directional_accuracy_pct"),
            "interval_coverage_pct": ev_dict.get("interval_coverage_pct"),
            "avg_interval_width": ev_dict.get("avg_interval_width"),
            "incremental_predictive_value": {
                "mae_gain_vs_previous": round(prev_mae - m_val, 4) if (prev_mae is not None and m_val is not None) else None,
                "mae_gain_vs_approach_a": round(a_mae - m_val, 4) if (a_mae is not None and m_val is not None) else None,
                "mae_gain_vs_consensus": round(cons_mae - m_val, 4) if (cons_mae is not None and m_val is not None) else None,
                "beats_previous_baseline": bool(prev_mae is not None and m_val is not None and m_val < prev_mae),
                "beats_approach_a": bool(a_mae is not None and m_val is not None and m_val < a_mae),
                "beats_consensus_baseline": (
                    bool(cons_mae is not None and m_val is not None and m_val < cons_mae) if cons_mae is not None else None
                ),
            },
        }

    approaches = [
        _pack("A", "Pendekatan A — Data Terbaru (Tanpa Penyelarasan)", "Mengambil nilai terbaru sebelum rilis secara seragam (metode lama).", ev_a, len(active_a)),
        _pack("B", "Pendekatan B — Periode Referensi yang Sama", "Menyelaraskan setiap indikator ke periode referensi target (survey week / period avg / lag eksplisit).", ev_b, len(active_b)),
        _pack("C", "Pendekatan C — Periode Referensi + Tren Historis", "Pendekatan B + momentum historis 3P/6P/12P" + (" + Base Effect t-12." if base_effect_mom_obs else "."), ev_c, len(active_c)),
        _pack("D", "Pendekatan D — Optimasi Lookback & Lag (Walk-Forward)", "Memilih rentang lookback (1–60 bln), lag (0–2), dan regularisasi secara empiris di dalam jendela latih.", ev_d, len(active_b)),
    ]

    baselines = [
        {
            "baseline": "previous_period",
            "name": "Baseline Nilai Periode Sebelumnya (Naive)",
            "available": True,
            "sample_size": ev_prev.get("sample_size"),
            "mae": ev_prev.get("mae"),
            "rmse": ev_prev.get("rmse"),
            "mean_error": ev_prev.get("mean_bias"),
            "r_squared": ev_prev.get("r_squared"),
            "directional_accuracy_pct": ev_prev.get("directional_accuracy_pct"),
        },
        {
            "baseline": "historical_mean",
            "name": "Baseline Rata-Rata Historis",
            "available": True,
            "sample_size": ev_mean.get("sample_size"),
            "mae": ev_mean.get("mae"),
            "rmse": ev_mean.get("rmse"),
            "mean_error": ev_mean.get("mean_bias"),
            "r_squared": ev_mean.get("r_squared"),
            "directional_accuracy_pct": ev_mean.get("directional_accuracy_pct"),
        },
        {
            "baseline": "consensus_forecast",
            "name": "Baseline Konsensus Pasar",
            "available": ev_cons is not None,
            "sample_size": ev_cons.get("sample_size") if ev_cons else len(cons_actuals),
            "mae": ev_cons.get("mae") if ev_cons else None,
            "rmse": ev_cons.get("rmse") if ev_cons else None,
            "mean_error": ev_cons.get("mean_bias") if ev_cons else None,
            "r_squared": ev_cons.get("r_squared") if ev_cons else None,
            "directional_accuracy_pct": ev_cons.get("directional_accuracy_pct") if ev_cons else None,
            "note": (
                None if ev_cons is not None
                else "Arsip konsensus historis gratis belum tersedia (< 5 event memiliki forecast); sistem merekam snapshot ke depan secara jujur."
            ),
        },
    ]

    best_approach = min(approaches, key=lambda x: x["mae"] if x["mae"] is not None else float("inf"))

    # Per-indicator lookback window evaluation [1, 3, 6, 12, 24, 36, 60] months
    name_by_key = {ind["key"]: ind["name"] for ind in evaluable_rules}
    lookback_analysis = [
        _evaluate_lookback_windows(rows, k, name_by_key[k], min_train=eff_min_train)
        for k in active_b
    ]

    # NFP weekly survey-week vs other weeks relevance test
    weekly_survey_analysis = (
        _evaluate_nfp_weekly_relevance(events, obs_by_series, min_train=eff_min_train)
        if target_metric == "PAYEMS_MOM"
        else []
    )

    # Latest CPI base effect snapshot (for YoY CPI targets)
    latest_base_effect = None
    if base_effect_mom_obs and rows:
        latest_base_effect = compute_cpi_base_effect(
            base_effect_mom_obs,
            rows[-1]["reference_period"],
            cutoff_date=rows[-1]["scheduled_release_date"],
            latest_yoy_pct=rows[-2]["y"] if len(rows) >= 2 else None,
            label=meta["event_name"],
        )

    # Empirical honesty conclusion
    beats_a = best_approach["incremental_predictive_value"]["beats_approach_a"]
    beats_prev = best_approach["incremental_predictive_value"]["beats_previous_baseline"]
    if best_approach["approach"] == "A":
        verdict = (
            f"Pada sampel historis {rows[eff_min_train]['reference_period']}–{rows[-1]['reference_period']} "
            f"(n={len(oos_actuals)}), Pendekatan A mencatat OOS MAE terendah ({best_approach['mae']}). "
            + ("Mengalahkan baseline periode sebelumnya." if beats_prev else "Belum mengalahkan baseline periode sebelumnya.")
        )
    else:
        gain_a = best_approach["incremental_predictive_value"]["mae_gain_vs_approach_a"]
        verdict = (
            f"Pada sampel OOS {rows[eff_min_train]['reference_period']}–{rows[-1]['reference_period']} "
            f"(n={len(oos_actuals)}), {best_approach['name']} unggul dengan OOS MAE {best_approach['mae']} "
            f"(perbaikan {gain_a:+.4f} vs Pendekatan A). "
            + ("Mengalahkan baseline periode sebelumnya." if beats_prev else "Catatan: belum mengalahkan baseline periode sebelumnya (diungkapkan secara transparan).")
        )

    return {
        "status": "ok",
        "target_metric": target_metric,
        "event_id": event_id,
        "event_name": meta["event_name"],
        "category": cfg["category"],
        "unit": meta.get("unit_label", ""),
        "reference_rule": cfg["reference_rule"],
        "approach_rule": cfg["approach"],
        "validation_config": {
            "total_events_in_db": n_total,
            "min_train": eff_min_train,
            "oos_sample_size": len(oos_actuals),
            "test_start": rows[eff_min_train]["reference_period"],
            "test_end": rows[-1]["reference_period"],
            "vintage_verified_count": vintage_verified_count,
            "vintage_limitation_note": (
                f"{vintage_verified_count}/{n_total} event terverifikasi ALFRED first-release vintage."
                if vintage_verified_count > 0
                else "Keterbatasan Data Vintage: target menggunakan nilai terbaru FRED (bukan ALFRED first-release). Jalankan scripts/ingest_history.py --vintages untuk rilis pertama."
            ),
            "anti_leakage_audit": {
                "strict_pub_before_release": True,
                "leakage_violations": leakage_violations,
                "passed": leakage_violations == 0,
            },
        },
        "recommended_approach": {
            "approach": best_approach["approach"],
            "name": best_approach["name"],
            "oos_mae": best_approach["mae"],
            "beats_approach_a": beats_a,
            "beats_previous_baseline": beats_prev,
            "verdict": verdict,
        },
        "approaches": approaches,
        "baselines": baselines,
        "approach_d_selected_config": last_selected_cfg,
        "lookback_candidates_months": LOOKBACK_CANDIDATES_MONTHS,
        "lookback_analysis": lookback_analysis,
        "weekly_survey_week_analysis": weekly_survey_analysis,
        "base_effect_latest": latest_base_effect,
        "period_validation_summary": {
            "status_totals": status_tally,
            "per_indicator": list(indicator_status_tally.values()),
            "unavailable_indicators": unavailable_rules,
        },
    }
