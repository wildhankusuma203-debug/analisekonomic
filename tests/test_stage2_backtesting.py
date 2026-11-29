"""
Stage 2 — Walk-Forward Backtesting Engine & Historical Indicator Contribution Tests.

Verifies:
1. Pure-Python math primitives (Pearson, Spearman, Lagged r, Ridge, AR(1), Confusion Matrix, Coverage).
2. Strict zero look-ahead bias (point-in-time publication_date < scheduled_release_date AND
   mutating future observations/events never changes earlier walk-forward predictions).
3. Expanding & Rolling walk-forward backtest, baseline comparison (`beats_all_baselines`),
   consensus baseline inclusion, and DB persistence (`model_versions` & `backtest_results`).
4. Explicit `Insufficient Historical Data` guard when < 12 historical events exist.
5. Historical Indicator Contribution separation (Statistical Correlation vs Predictive Importance
   vs Incremental OOS Value) and explicit non-causality warning.
"""

import math
import os
import random
import tempfile
import unittest

from api.backtesting.contribution import analyze_indicator_contributions
from api.backtesting.dataset import build_point_in_time_dataset
from api.backtesting.engine import list_saved_backtests, run_walk_forward_backtest
from api.backtesting.stats_core import (
    StandardizedRidgeModel,
    evaluate_predictions,
    fit_predict_ar1,
    lagged_correlations,
    pearson_corr,
    spearman_corr,
)
from api.historical.db import HistoricalDB


def _seed_synthetic_nfp_db(db: HistoricalDB, n_months: int = 36, seed: int = 123, include_forecast: bool = True) -> None:
    """
    Populate a temporary SQLite DB with strictly chronological NFP events and two
    supporting indicators:
      - ICSA: genuine strong leading inverse signal published 3 days before NFP release
      - CCSA: pure independent noise published 3 days before NFP release
    """
    rng = random.Random(seed)
    prev_y = 180.0

    for idx in range(n_months):
        year = 2021 + (idx // 12)
        month = (idx % 12) + 1
        ref_period = f"{year:04d}-{month:02d}-01"
        # Next month's first Friday approx: 7th of next month
        rel_year = year + (1 if month == 12 else 0)
        rel_month = 1 if month == 12 else month + 1
        release_date = f"{rel_year:04d}-{rel_month:02d}-07"
        ind_pub_date = f"{rel_year:04d}-{rel_month:02d}-04"  # Strictly < release_date

        # ICSA oscillates between 190 and 260
        icsa_val = 225.0 + 25.0 * math.sin(idx * 0.6) + rng.uniform(-5.0, 5.0)
        ccsa_noise = 1750.0 + rng.uniform(-120.0, 120.0)

        # True NFP strongly driven by previous NFP + inverse ICSA + tiny noise
        y_true = round(420.0 - 1.15 * icsa_val + 0.15 * prev_y + rng.uniform(-6.0, 6.0), 2)
        forecast_val = round(y_true + rng.uniform(-25.0, 25.0), 2) if include_forecast else None

        now_iso = "2026-01-01T00:00:00Z"
        db.execute(
            """
            INSERT INTO economic_events (
                event_key, event_name, event_category, target_metric,
                reference_period, scheduled_release_date,
                first_release_actual, latest_actual, revision_delta,
                forecast, previous, unit, frequency, release_source,
                vintage_verified, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"PAYEMS_MOM:{year:04d}-{month:02d}",
                "US Non-Farm Payrolls (NFP Headline)",
                "NFP",
                "PAYEMS_MOM",
                ref_period,
                release_date,
                y_true,
                y_true,
                0.0,
                forecast_val,
                prev_y,
                "K",
                "Monthly",
                "TEST_SYNTH",
                1,
                now_iso,
                now_iso,
            ),
        )

        # Supporting indicator 1: ICSA (strong inverse signal)
        db.execute(
            """
            INSERT INTO indicator_observations (
                series_id, indicator_name, indicator_group, reference_period,
                value, mom_change, publication_date, vintage_start,
                unit, frequency, source_id, ingested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("ICSA", "Initial Jobless Claims", "NFP", ref_period, round(icsa_val, 2), 0.0, ind_pub_date, ind_pub_date, "K", "Weekly", "TEST_SYNTH", now_iso),
        )

        # Supporting indicator 2: CCSA (pure noise)
        db.execute(
            """
            INSERT INTO indicator_observations (
                series_id, indicator_name, indicator_group, reference_period,
                value, mom_change, publication_date, vintage_start,
                unit, frequency, source_id, ingested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("CCSA", "Continuing Jobless Claims", "NFP", ref_period, round(ccsa_noise, 2), 0.0, ind_pub_date, ind_pub_date, "K", "Weekly", "TEST_SYNTH", now_iso),
        )

        prev_y = y_true


class TestStage2Backtesting(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_stage2.sqlite")
        self.db = HistoricalDB(db_path=self.db_path)
        self.db.init_schema()

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_1_stats_core_primitives(self) -> None:
        x = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
        y = [2.0, 4.0, 6.0, 8.0, 10.0, 12.0]
        self.assertAlmostEqual(pearson_corr(x, y), 1.0, places=4)
        self.assertAlmostEqual(spearman_corr(x, y), 1.0, places=4)
        lags = lagged_correlations(x, y, max_lag=2)
        self.assertAlmostEqual(lags["lag_0"], 1.0, places=4)
        self.assertAlmostEqual(lags["lag_1"], 1.0, places=4)

        # Standardized Ridge recovers linear relation accurately
        X_tr = [[float(i), float(i % 3)] for i in range(1, 25)]
        y_tr = [3.0 * row[0] - 2.0 * row[1] + 5.0 for row in X_tr]
        m = StandardizedRidgeModel(alpha=1e-4)
        m.fit(X_tr, y_tr)
        pred = m.predict_one([25.0, 1.0])
        self.assertAlmostEqual(pred, 3.0 * 25.0 - 2.0 * 1.0 + 5.0, places=2)

        # AR(1) accurately recovers stationary y_t = 10 + 0.5 * y_{t-1}
        seq = [100.0]
        for _ in range(8):
            seq.append(10.0 + 0.5 * seq[-1])
        ar_pred = fit_predict_ar1(seq)
        self.assertAlmostEqual(ar_pred, 10.0 + 0.5 * seq[-1], places=2)

        # Evaluation metrics + Confusion Matrix + 80% coverage
        ev = evaluate_predictions(
            actuals=[10.0, 12.0, 8.0, 14.0],
            preds=[11.0, 11.0, 9.0, 13.0],
            prev_actuals=[9.0, 10.0, 12.0, 8.0],
            interval_lows=[9.5, 9.5, 7.5, 11.5],
            interval_highs=[12.5, 12.5, 10.5, 14.5],
        )
        self.assertEqual(ev["mae"], 1.0)
        self.assertEqual(ev["directional_accuracy_pct"], 100.0)
        self.assertEqual(ev["interval_coverage_pct"], 100.0)
        self.assertEqual(ev["confusion_matrix"]["tp"], 3)
        self.assertEqual(ev["confusion_matrix"]["tn"], 1)
        self.assertEqual(ev["confusion_matrix"]["fp"], 0)
        self.assertEqual(ev["confusion_matrix"]["fn"], 0)

    def test_2_strict_zero_lookahead_bias(self) -> None:
        _seed_synthetic_nfp_db(self.db, n_months=28, seed=7)

        # Insert a future-published observation ON the exact release date of event #10
        # It MUST be invisible to event #10 (strict publication_date < scheduled_release_date)
        ds_before = build_point_in_time_dataset(self.db, "PAYEMS_MOM")
        ev10 = ds_before["rows"][10]
        self.db.execute(
            """
            INSERT INTO indicator_observations (
                series_id, indicator_name, indicator_group, reference_period,
                value, mom_change, publication_date, vintage_start,
                unit, frequency, source_id, ingested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "ICSA",
                "Initial Jobless Claims",
                "NFP",
                ev10["reference_period"],
                999999.0,
                0.0,
                ev10["scheduled_release_date"],
                ev10["scheduled_release_date"],
                "K",
                "Weekly",
                "LEAK_TEST",
                "2026-01-01T00:00:00Z",
            ),
        )
        ds_after = build_point_in_time_dataset(self.db, "PAYEMS_MOM")
        self.assertNotEqual(ds_after["rows"][10]["features"]["ICSA"], 999999.0)

        # Now run walk-forward backtest, then mutate the LAST 3 events wildly and re-run:
        # Predictions for all earlier OOS steps MUST remain 100% bit-for-bit identical!
        bt_orig = run_walk_forward_backtest(self.db, "PAYEMS_MOM", window_type="expanding", min_train=14)
        self.assertEqual(bt_orig["status"], "ok")
        orig_early = bt_orig["timeline"][:-3]

        # Mutate the last 3 events in DB
        last_keys = [p["event_key"] for p in bt_orig["timeline"][-3:]]
        for k in last_keys:
            self.db.execute(
                "UPDATE economic_events SET first_release_actual = 5000.0, latest_actual = 5000.0 WHERE event_key = ?",
                (k,),
            )

        bt_mut = run_walk_forward_backtest(self.db, "PAYEMS_MOM", window_type="expanding", min_train=14)
        mut_early = bt_mut["timeline"][:-3]
        self.assertEqual(orig_early, mut_early)

    def test_3_walk_forward_expanding_rolling_and_persistence(self) -> None:
        _seed_synthetic_nfp_db(self.db, n_months=40, seed=42, include_forecast=True)

        bt_exp = run_walk_forward_backtest(
            self.db,
            target_metric="PAYEMS_MOM",
            window_type="expanding",
            min_train=16,
            save_results=True,
        )
        self.assertEqual(bt_exp["status"], "ok")
        self.assertEqual(bt_exp["validation_config"]["window_type"], "expanding")
        self.assertEqual(bt_exp["validation_config"]["oos_sample_size"], 24)

        model_names = [m["model"] for m in bt_exp["models"]]
        self.assertIn("Ridge Regression (L2)", model_names)
        self.assertIn("OLS Linear Regression", model_names)
        self.assertIn("AR(1) Baseline", model_names)
        self.assertIn("Previous Value (Naive)", model_names)
        self.assertIn("Historical Mean Baseline", model_names)
        self.assertIn("Consensus Forecast Baseline", model_names)

        # Because ICSA genuinely drives NFP in this test fixture, Ridge must beat all baselines
        ridge_row = next(m for m in bt_exp["models"] if m["model"] == "Ridge Regression (L2)")
        self.assertTrue(ridge_row["beats_all_baselines"])
        self.assertGreater(ridge_row["mae_improvement_vs_best_baseline"], 0.0)

        # Persistence check in backtest_results & model_versions
        saved = list_saved_backtests(self.db, limit=10)
        self.assertGreaterEqual(saved["count"], 1)
        self.assertEqual(saved["results"][0]["event_category"], "NFP")
        self.assertEqual(saved["results"][0]["beats_baseline"], 1)

        # Rolling window execution
        bt_roll = run_walk_forward_backtest(
            self.db,
            target_metric="PAYEMS_MOM",
            window_type="rolling",
            rolling_window=18,
            min_train=16,
            save_results=False,
        )
        self.assertEqual(bt_roll["status"], "ok")
        self.assertEqual(bt_roll["validation_config"]["window_type"], "rolling")
        self.assertEqual(bt_roll["validation_config"]["oos_sample_size"], 24)

    def test_4_insufficient_historical_data_guard(self) -> None:
        _seed_synthetic_nfp_db(self.db, n_months=8, seed=99)

        bt = run_walk_forward_backtest(self.db, "PAYEMS_MOM")
        self.assertEqual(bt["status"], "insufficient_data")
        self.assertIn("Insufficient Historical Data", bt["detail"])

        contrib = analyze_indicator_contributions(self.db, "PAYEMS_MOM")
        self.assertEqual(contrib["status"], "insufficient_data")
        self.assertIn("Insufficient Historical Data", contrib["detail"])

    def test_5_indicator_contribution_separation(self) -> None:
        _seed_synthetic_nfp_db(self.db, n_months=36, seed=42)

        contrib = analyze_indicator_contributions(self.db, "PAYEMS_MOM")
        self.assertEqual(contrib["status"], "ok")
        self.assertIn("bukan hubungan sebab-akibat", contrib["non_causality_disclaimer"])

        by_id = {ind["series_id"]: ind for ind in contrib["indicators"]}
        self.assertIn("ICSA", by_id)
        self.assertIn("CCSA", by_id)

        icsa = by_id["ICSA"]
        ccsa = by_id["CCSA"]

        # Verify strict structural separation of the 3 pillars
        for pillar in ("statistical_correlation", "predictive_importance", "incremental_oos_value"):
            self.assertIn(pillar, icsa)

        # ICSA has strong negative correlation & strong positive OOS MAE improvement
        self.assertLess(icsa["statistical_correlation"]["pearson_r"], -0.8)
        self.assertTrue(icsa["incremental_oos_value"]["improves_oos"])
        self.assertGreater(
            icsa["incremental_oos_value"]["mae_improvement"],
            ccsa["incremental_oos_value"]["mae_improvement"],
        )
        self.assertGreater(
            icsa["predictive_importance"]["oos_permutation_mae_increase"],
            ccsa["predictive_importance"]["oos_permutation_mae_increase"],
        )


if __name__ == "__main__":
    unittest.main()
