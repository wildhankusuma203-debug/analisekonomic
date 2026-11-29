"""
Stage 5 — Market Reaction Event Study & Cross-Asset Surprise Sensitivity Tests.

Verifies:
1. Cross-asset event alignment (`T-1`, `T0`, `T+1`, `T+3`), BEAT vs MISS separation,
   directional hit rate %, T+1 continuation rate %, Pearson r, and Surprise Beta.
2. Empirical Surprise Scenario projection (positive NFP surprise -> DXY/US02Y up, XAUUSD down).
3. Explicit `Insufficient Historical Data` guard when market prices or events are missing.
"""

import os
import random
import tempfile
import unittest
from datetime import datetime, timedelta

from api.historical.db import HistoricalDB
from api.market_reaction.event_study import run_market_reaction_study


def _seed_market_reaction_db(db: HistoricalDB, n_events: int = 20, seed: int = 101) -> None:
    rng = random.Random(seed)
    now_iso = "2026-01-01T00:00:00Z"

    # Seed NFP events + surrounding trading days (T-1, T0, T+1, T+2, T+3)
    base_date = datetime(2023, 1, 6)
    for i in range(n_events):
        rel_dt = base_date + timedelta(days=28 * i)
        ref_period = (rel_dt - timedelta(days=30)).strftime("%Y-%m-01")
        rel_str = rel_dt.strftime("%Y-%m-%d")

        # Alternate strong BEAT (+40K..+80K) and strong MISS (-40K..-80K)
        forecast = 160.0
        surprise = (50.0 + rng.uniform(-15.0, 25.0)) if (i % 2 == 0) else (-50.0 - rng.uniform(-15.0, 25.0))
        actual = round(forecast + surprise, 2)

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
                f"NFP_MR:{i:02d}",
                "Non-Farm Payrolls (Headline MoM)",
                "NFP",
                "PAYEMS_MOM",
                ref_period,
                rel_str,
                actual,
                actual,
                0.0,
                forecast,
                160.0,
                "K",
                "Bulanan",
                "TEST_MR",
                1,
                now_iso,
                now_iso,
            ),
        )

        # Insert market bars at T-1, T0, T+1, T+2, T+3
        dxy_prev = 104.0
        xau_prev = 2350.0
        us2y_prev = 4.50

        dxy_t0 = round(dxy_prev * (1.0 + 0.00012 * surprise + rng.uniform(-0.0005, 0.0005)), 4)
        xau_t0 = round(xau_prev * (1.0 - 0.00022 * surprise + rng.uniform(-0.0008, 0.0008)), 2)
        us2y_t0 = round(us2y_prev + 0.0018 * surprise + rng.uniform(-0.01, 0.01), 4)

        # T+1 continues in same direction
        dxy_t1 = round(dxy_t0 * (1.0 + 0.00004 * surprise), 4)
        xau_t1 = round(xau_t0 * (1.0 - 0.00006 * surprise), 2)
        us2y_t1 = round(us2y_t0 + 0.0004 * surprise, 4)

        for offset, dxy_c, xau_c, us2y_c in [
            (-1, dxy_prev, xau_prev, us2y_prev),
            (0, dxy_t0, xau_t0, us2y_t0),
            (1, dxy_t1, xau_t1, us2y_t1),
            (2, dxy_t1, xau_t1, us2y_t1),
            (3, dxy_t1, xau_t1, us2y_t1),
        ]:
            bar_d = (rel_dt + timedelta(days=offset)).strftime("%Y-%m-%d")
            for inst, val, src in [
                ("DXY", dxy_c, "YAHOO:DX-Y.NYB"),
                ("XAUUSD", xau_c, "YAHOO:GC=F"),
                ("US02Y", us2y_c, "FRED:DGS2"),
            ]:
                db.execute(
                    """
                    INSERT OR REPLACE INTO historical_market_prices (
                        instrument, timeframe, bar_timestamp,
                        open_price, high_price, low_price, close_price, source_id
                    ) VALUES (?, '1d', ?, ?, ?, ?, ?, ?)
                    """,
                    (inst, bar_d, val, val * 1.003, val * 0.997, val, src),
                )


class TestStage5MarketReaction(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_stage5.sqlite")
        self.db = HistoricalDB(db_path=self.db_path)
        self.db.init_schema()

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_1_cross_asset_event_study_and_scenario_projection(self) -> None:
        _seed_market_reaction_db(self.db, n_events=20, seed=101)

        study = run_market_reaction_study(
            self.db,
            target_metric="PAYEMS_MOM",
            surprise_scenario=50.0,
        )
        self.assertEqual(study["status"], "ok")
        self.assertEqual(study["total_events_analyzed"], 20)
        self.assertEqual(len(study["recent_events"]), 15)

        by_inst = {i["instrument"]: i for i in study["instruments"]}
        dxy = by_inst["DXY"]
        xau = by_inst["XAUUSD"]
        us2y = by_inst["US02Y"]

        self.assertEqual(dxy["status"], "ok")
        self.assertEqual(xau["status"], "ok")
        self.assertEqual(us2y["status"], "ok")

        # BEAT -> DXY & US02Y rise, XAUUSD falls
        self.assertGreater(dxy["beat_reaction"]["avg_t0"], 0.0)
        self.assertLess(dxy["miss_reaction"]["avg_t0"], 0.0)
        self.assertGreater(dxy["directional_hit_rate_pct"], 85.0)
        self.assertGreater(dxy["surprise_sensitivity"]["pearson_r"], 0.85)

        self.assertLess(xau["beat_reaction"]["avg_t0"], 0.0)
        self.assertGreater(xau["miss_reaction"]["avg_t0"], 0.0)
        self.assertGreater(xau["directional_hit_rate_pct"], 85.0)
        self.assertLess(xau["surprise_sensitivity"]["pearson_r"], -0.85)

        self.assertGreater(us2y["beat_reaction"]["avg_t0"], 0.0)
        self.assertLess(us2y["miss_reaction"]["avg_t0"], 0.0)
        self.assertGreater(us2y["t1_continuation_rate_pct"], 85.0)

        # Scenario projection for +50K NFP surprise
        self.assertGreater(dxy["scenario_projection"]["expected_move_t0"], 0.0)
        self.assertLess(xau["scenario_projection"]["expected_move_t0"], 0.0)
        self.assertGreater(us2y["scenario_projection"]["expected_move_t0"], 0.0)

    def test_2_insufficient_data_guards(self) -> None:
        # Empty DB -> Insufficient Historical Data
        empty_study = run_market_reaction_study(self.db, target_metric="PAYEMS_MOM")
        self.assertEqual(empty_study["status"], "insufficient_data")
        self.assertIn("Insufficient Historical Data", empty_study["detail"])


if __name__ == "__main__":
    unittest.main()
