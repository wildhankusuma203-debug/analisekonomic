"""
Stage 3 — Historical-Calibrated Prediction Engine & Immutable Snapshot Archive Tests.

Verifies:
1. Pre-release point prediction, 80% & 95% empirical intervals, directional probabilities
   (vs previous & vs consensus), and range probability buckets (e.g., NFP <50K, 50-100K, 100-150K, >150K).
2. Exact feature decomposition: `intercept_historical_mean + sum(contribution_in_target_units) == ridge_l2`.
3. Strict point-in-time `as_of_date` cutoff (future observations published on/after `as_of_date` are ignored).
4. Immutable `prediction_snapshots` persistence and automatic post-release accuracy evaluation
   in `prediction_results` once `first_release_actual` becomes available (without modifying the snapshot).
5. Explicit `Insufficient Historical Data` guard when < 12 historical events exist.
"""

import math
import os
import tempfile
import unittest

from api.historical.db import HistoricalDB
from api.prediction.engine import (
    evaluate_released_predictions,
    generate_event_prediction,
    list_prediction_archive,
)
from tests.test_stage2_backtesting import _seed_synthetic_nfp_db


class TestStage3PredictionEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_stage3.sqlite")
        self.db = HistoricalDB(db_path=self.db_path)
        self.db.init_schema()

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_1_calibrated_prediction_and_exact_feature_decomposition(self) -> None:
        _seed_synthetic_nfp_db(self.db, n_months=36, seed=42, include_forecast=True)

        pred = generate_event_prediction(
            self.db,
            target_metric="PAYEMS_MOM",
            consensus_override=175.0,
            save_snapshot=False,
        )
        self.assertEqual(pred["status"], "ok")
        self.assertEqual(pred["target_metric"], "PAYEMS_MOM")
        self.assertTrue(pred["selected_model"]["beats_all_baselines"])

        # Check 80% and 95% intervals
        iv80 = pred["prediction_intervals"]["interval_80"]
        iv95 = pred["prediction_intervals"]["interval_95"]
        self.assertLess(iv80["low"], pred["point_prediction"])
        self.assertGreater(iv80["high"], pred["point_prediction"])
        self.assertLess(iv95["low"], iv80["low"])
        self.assertGreater(iv95["high"], iv80["high"])

        # Check directional probabilities vs previous and vs consensus
        dp = pred["directional_probabilities"]
        self.assertAlmostEqual(
            dp["prob_above_previous_pct"] + dp["prob_below_previous_pct"],
            100.0,
            places=1,
        )
        self.assertIsNotNone(dp["prob_above_consensus_pct"])
        self.assertAlmostEqual(
            dp["prob_above_consensus_pct"] + dp["prob_below_consensus_pct"],
            100.0,
            places=1,
        )

        # Check NFP 4 range buckets (<50K, 50-100K, 100-150K, >150K) sum to ~100%
        buckets = pred["range_probabilities"]["buckets"]
        self.assertEqual(len(buckets), 4)
        bucket_keys = [b["key"] for b in buckets]
        self.assertEqual(bucket_keys, ["under_50k", "50k_100k", "100k_150k", "over_150k"])
        total_prob = sum(b["probability_pct"] for b in buckets)
        self.assertAlmostEqual(total_prob, 100.0, delta=0.5)

        # Verify exact additive feature decomposition:
        # intercept_historical_mean + sum(contribution_in_target_units) == ridge_l2 prediction
        sum_contrib = sum(c["contribution_in_target_units"] for c in pred["feature_contributions"])
        reconstructed_ridge = pred["intercept_historical_mean"] + sum_contrib
        self.assertAlmostEqual(
            reconstructed_ridge,
            pred["model_comparison_predictions"]["ridge_l2"],
            places=2,
        )

    def test_2_immutable_snapshot_and_post_release_evaluation(self) -> None:
        _seed_synthetic_nfp_db(self.db, n_months=36, seed=42, include_forecast=True)

        upcoming_key = "NFP:2024-01_UPCOMING"
        pred = generate_event_prediction(
            self.db,
            target_metric="PAYEMS_MOM",
            consensus_override=160.0,
            upcoming_event_key=upcoming_key,
            save_snapshot=True,
        )
        self.assertEqual(pred["status"], "ok")
        self.assertTrue(pred["snapshot_saved"])
        snap_id = pred["snapshot_id"]
        self.assertIsNotNone(snap_id)

        # Before actual release, archive shows actual_first_release = None
        arch_before = list_prediction_archive(self.db, target_metric="PAYEMS_MOM")
        self.assertEqual(arch_before["count"], 1)
        row_before = arch_before["snapshots"][0]
        self.assertEqual(row_before["snapshot_id"], snap_id)
        self.assertIsNone(row_before["actual_first_release"])
        orig_predicted_val = row_before["predicted_value"]
        orig_created_at = row_before["created_at"]

        # Simulate official release of NFP:2024-01_UPCOMING close to the model prediction
        released_actual = round(orig_predicted_val + 4.0, 2)
        self.db.execute(
            """
            UPDATE economic_events
            SET first_release_actual = ?, latest_actual = ?, data_status = 'valid'
            WHERE event_key = ?
            """,
            (released_actual, released_actual, upcoming_key),
        )

        # Listing the archive automatically evaluates newly released predictions into prediction_results
        arch_after = list_prediction_archive(self.db, target_metric="PAYEMS_MOM")
        self.assertEqual(arch_after["newly_evaluated"], 1)
        row_after = arch_after["snapshots"][0]

        # Snapshot pre-release fields remain 100% immutable!
        self.assertEqual(row_after["predicted_value"], orig_predicted_val)
        self.assertEqual(row_after["created_at"], orig_created_at)

        # Post-release evaluation fields are populated accurately
        self.assertEqual(row_after["actual_first_release"], released_actual)
        self.assertAlmostEqual(row_after["abs_error"], 4.0, places=2)
        self.assertEqual(row_after["beat_consensus"], 1)

    def test_3_strict_as_of_date_anti_leakage(self) -> None:
        _seed_synthetic_nfp_db(self.db, n_months=36, seed=19)

        # Run prediction as of 2023-06-01
        pred_1 = generate_event_prediction(
            self.db,
            target_metric="PAYEMS_MOM",
            as_of_date="2023-06-01",
            save_snapshot=False,
        )
        self.assertEqual(pred_1["status"], "ok")

        # Insert an extreme ICSA observation published ON 2023-06-01 (must be excluded by strict < cutoff)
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
                "2023-05-27",
                999999.0,
                0.0,
                "2023-06-01",
                "2023-06-01",
                "K",
                "Weekly",
                "LEAK_TEST",
                "2026-01-01T00:00:00Z",
            ),
        )

        pred_2 = generate_event_prediction(
            self.db,
            target_metric="PAYEMS_MOM",
            as_of_date="2023-06-01",
            save_snapshot=False,
        )
        self.assertEqual(pred_1["point_prediction"], pred_2["point_prediction"])

    def test_4_insufficient_historical_data_guard(self) -> None:
        _seed_synthetic_nfp_db(self.db, n_months=7, seed=11)

        pred = generate_event_prediction(self.db, target_metric="PAYEMS_MOM")
        self.assertEqual(pred["status"], "insufficient_data")
        self.assertEqual(pred["confidence_label"], "Insufficient Historical Data")
        self.assertIn("Insufficient Historical Data", pred["detail"])


if __name__ == "__main__":
    unittest.main()
