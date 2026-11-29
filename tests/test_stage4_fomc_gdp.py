"""
Stage 4 — FOMC Policy Rate / Statement NLP Tone & US Real GDP Nowcast Tests.

Verifies:
1. Balanced-Approach Taylor Rule math, US2Y-EFFR spread, and Walk-Forward FOMC Classifier
   (Cut/Hold/Hike probabilities summing to ~100% + OOS accuracy + CME FedWatch note).
2. Deterministic FOMC Statement Hawkish/Dovish NLP Tone Analyzer and Statement-to-Statement Diff.
3. US Real GDP Quantitative Nowcast, 4 growth regime buckets, and Sector Component Bridge.
4. Explicit `Insufficient Historical Data` guard when < 12 observations exist.
"""

import math
import os
import random
import tempfile
import unittest

from api.fomc_gdp.fomc_engine import analyze_fomc_policy, analyze_fomc_statement_tone
from api.fomc_gdp.gdp_engine import generate_gdp_nowcast
from api.historical.db import HistoricalDB


def _seed_fomc_db(db: HistoricalDB, n_months: int = 30, seed: int = 55) -> None:
    rng = random.Random(seed)
    now_iso = "2026-01-01T00:00:00Z"
    effr = 3.00

    for idx in range(n_months):
        year = 2022 + (idx // 12)
        month = (idx % 12) + 1
        ref_period = f"{year:04d}-{month:02d}-01"
        rel_year = year + (1 if month == 12 else 0)
        rel_month = 1 if month == 12 else month + 1
        release_date = f"{rel_year:04d}-{rel_month:02d}-05"
        ind_pub = f"{rel_year:04d}-{rel_month:02d}-02"

        # Cycle: first half hiking, second half holding/cutting
        if idx < 12:
            dgs2 = effr + 0.45 + rng.uniform(-0.05, 0.05)
            delta = 0.25
            unrate = 3.6
            core_pce = 4.2 - idx * 0.1
        elif idx < 20:
            dgs2 = effr + rng.uniform(-0.08, 0.08)
            delta = 0.0
            unrate = 3.9
            core_pce = 2.9
        else:
            dgs2 = effr - 0.55 + rng.uniform(-0.05, 0.05)
            delta = -0.25
            unrate = 4.3
            core_pce = 2.4

        prev_effr = round(effr, 2)
        effr = round(max(0.25, effr + delta), 2)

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
                f"FOMC_RATE:{year:04d}-{month:02d}",
                "Federal Funds Effective Rate",
                "FOMC",
                "DFF_RATE",
                ref_period,
                release_date,
                effr,
                effr,
                0.0,
                None,
                prev_effr,
                "%",
                "Bulanan",
                "TEST_FOMC",
                1,
                now_iso,
                now_iso,
            ),
        )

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
                f"CORE_PCE:{year:04d}-{month:02d}",
                "Core PCE Price Index (YoY)",
                "PCE",
                "CORE_PCE_YOY",
                ref_period,
                ind_pub,
                round(core_pce, 2),
                round(core_pce, 2),
                0.0,
                None,
                round(core_pce, 2),
                "% YoY",
                "Bulanan",
                "TEST_FOMC",
                1,
                now_iso,
                now_iso,
            ),
        )

        for sid, name, val in [
            ("UNRATE", "Unemployment Rate", unrate),
            ("DGS2", "US 2-Year Treasury Yield", round(dgs2, 2)),
            ("DGS10", "US 10-Year Treasury Yield", round(dgs2 + 0.25, 2)),
            ("DFII10", "US 10-Year Real Yield (TIPS)", round(dgs2 - 1.9, 2)),
            ("T5YIE", "5-Year Breakeven Inflation", 2.25),
        ]:
            db.execute(
                """
                INSERT INTO indicator_observations (
                    series_id, indicator_name, indicator_group, reference_period,
                    value, mom_change, publication_date, vintage_start,
                    unit, frequency, source_id, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, name, "FOMC", ref_period, val, 0.0, ind_pub, ind_pub, "%", "Bulanan", "TEST_FOMC", now_iso),
            )


def _seed_gdp_db(db: HistoricalDB, n_quarters: int = 28, seed: int = 77) -> None:
    rng = random.Random(seed)
    now_iso = "2026-01-01T00:00:00Z"
    prev_gdp = 2.2

    for q in range(n_quarters):
        year = 2018 + (q // 4)
        q_num = (q % 4) + 1
        ref_month = (q_num - 1) * 3 + 1
        ref_period = f"{year:04d}-{ref_month:02d}-01"
        rel_year = year + (1 if q_num == 4 else 0)
        rel_month = 1 if q_num == 4 else (q_num * 3) + 1
        release_date = f"{rel_year:04d}-{rel_month:02d}-28"
        ind_pub = f"{rel_year:04d}-{rel_month:02d}-15"

        indpro = round(0.4 + 0.5 * math.sin(q * 0.7) + rng.uniform(-0.1, 0.1), 2)
        dgorder = round(0.8 + 0.9 * math.cos(q * 0.5) + rng.uniform(-0.2, 0.2), 2)
        houst = round(1400.0 + 120.0 * math.sin(q * 0.4), 1)
        gdp_val = round(1.5 + 1.4 * indpro + 0.35 * dgorder + 0.1 * prev_gdp + rng.uniform(-0.15, 0.15), 2)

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
                f"GDP_Q:{year:04d}-Q{q_num}",
                "US Real GDP Growth (QoQ Annualized)",
                "GDP",
                "GDPC1_QOQ",
                ref_period,
                release_date,
                gdp_val,
                gdp_val,
                0.0,
                round(gdp_val + rng.uniform(-0.4, 0.4), 2),
                prev_gdp,
                "% QoQ Ann.",
                "Kuartalan",
                "TEST_GDP",
                1,
                now_iso,
                now_iso,
            ),
        )

        for sid, name, val, unit in [
            ("INDPRO", "Industrial Production (MoM %)", indpro, "% MoM"),
            ("DGORDER", "Durable Goods Orders (MoM %)", dgorder, "% MoM"),
            ("HOUST", "Housing Starts", houst, "K"),
            ("PERMIT", "Building Permits", round(houst + 35.0, 1), "K"),
        ]:
            db.execute(
                """
                INSERT INTO indicator_observations (
                    series_id, indicator_name, indicator_group, reference_period,
                    value, mom_change, publication_date, vintage_start,
                    unit, frequency, source_id, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, name, "GDP", ref_period, val, 0.0, ind_pub, ind_pub, unit, "Bulanan", "TEST_GDP", now_iso),
            )

        prev_gdp = gdp_val


class TestStage4FomcAndGdp(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_stage4.sqlite")
        self.db = HistoricalDB(db_path=self.db_path)
        self.db.init_schema()

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_1_fomc_taylor_rule_bond_signal_and_walk_forward(self) -> None:
        _seed_fomc_db(self.db, n_months=30, seed=55)

        res = analyze_fomc_policy(self.db)
        self.assertEqual(res["status"], "ok")
        self.assertIn("CME FedWatch", res["cme_fedwatch_note"])

        # Verify Taylor Rule exact formula on latest inputs:
        # i_Taylor = 0.75 + CorePCE + 0.5*(CorePCE - 2.0) + 1.0*(4.2 - UNRATE)
        mi = res["macro_inputs"]
        expected_taylor = round(0.75 + mi["core_pce_yoy_pct"] + 0.5 * (mi["core_pce_yoy_pct"] - 2.0) + 1.0 * (4.2 - mi["unemployment_rate_pct"]), 2)
        self.assertEqual(res["taylor_rule"]["implied_rate_pct"], expected_taylor)
        self.assertIsNotNone(res["bond_market_signal"]["spread_us2y_minus_effr_bps"])

        # Walk-forward decision probabilities sum to ~100%
        wf = res["walk_forward_model"]
        self.assertEqual(wf["status"], "ok")
        self.assertEqual(len(wf["decision_probabilities"]), 3)
        prob_sum = sum(b["probability_pct"] for b in wf["decision_probabilities"])
        self.assertAlmostEqual(prob_sum, 100.0, delta=0.5)
        self.assertGreater(wf["oos_metrics"]["oos_sample_size"], 5)

    def test_2_fomc_statement_nlp_tone_and_diff(self) -> None:
        hawk_stmt = (
            "Inflation remains elevated with upside risks to inflation. "
            "The Committee is strongly committed to returning inflation to 2 percent and "
            "anticipates that additional policy firming and a restrictive stance will be appropriate."
        )
        dove_stmt = (
            "Inflation has eased and the labor market has cooled with downside risks to employment. "
            "The Committee gained greater confidence and decided on lowering the target range to be less restrictive."
        )

        res_hawk = analyze_fomc_statement_tone(hawk_stmt)
        self.assertEqual(res_hawk["status"], "ok")
        self.assertGreater(res_hawk["current"]["net_tone_score"], 50.0)
        self.assertIn("HAWKISH", res_hawk["current"]["tone_label"])

        res_shift = analyze_fomc_statement_tone(dove_stmt, previous_statement_text=hawk_stmt)
        self.assertEqual(res_shift["status"], "ok")
        self.assertLess(res_shift["current"]["net_tone_score"], -50.0)
        self.assertIn("DOVISH", res_shift["current"]["tone_label"])

        cmp = res_shift["comparison_vs_previous"]
        self.assertIsNotNone(cmp)
        self.assertLess(cmp["tone_shift_delta"], -100.0)
        self.assertEqual(cmp["shift_label"], "BERGESER LEBIH DOVISH")
        self.assertGreater(len(cmp["newly_added_dovish_phrases"]), 0)

    def test_3_gdp_nowcast_and_component_bridge(self) -> None:
        _seed_gdp_db(self.db, n_quarters=28, seed=77)

        res = generate_gdp_nowcast(self.db, consensus_override=2.0)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["target_metric"], "GDPC1_QOQ")
        self.assertIn("GDPNow", res["gdpnow_note"])

        # 4 Growth regime buckets sum to ~100%
        buckets = res["range_probabilities"]["buckets"]
        self.assertEqual(len(buckets), 4)
        self.assertAlmostEqual(sum(b["probability_pct"] for b in buckets), 100.0, delta=0.5)

        # Component bridge groups indicators into macro sectors
        bridge = res["component_bridge"]
        self.assertGreaterEqual(len(bridge), 3)
        bridge_sum = sum(s["contribution_pct_pts"] for s in bridge)
        reconstructed = res["intercept_historical_mean_pct"] + bridge_sum
        self.assertAlmostEqual(reconstructed, res["model_comparison_predictions"]["ridge_l2"], places=2)

    def test_4_insufficient_data_guards(self) -> None:
        _seed_fomc_db(self.db, n_months=6, seed=1)
        _seed_gdp_db(self.db, n_quarters=6, seed=2)

        fomc_res = analyze_fomc_policy(self.db)
        self.assertEqual(fomc_res["status"], "insufficient_data")
        self.assertIn("Insufficient Historical Data", fomc_res["detail"])

        gdp_res = generate_gdp_nowcast(self.db)
        self.assertEqual(gdp_res["status"], "insufficient_data")
        self.assertIn("Insufficient Historical Data", gdp_res["detail"])


if __name__ == "__main__":
    unittest.main()
