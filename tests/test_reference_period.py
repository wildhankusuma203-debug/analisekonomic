"""
Comprehensive tests for MacroPulse Economic Reference Period Optimization:
- Official publication_date vs reference_period separation (zero hardcoded dates)
- BLS NFP survey week (week including the 12th) & release date math
- Strict anti-leakage & 6-state relevance classification
- 4 separate CPI models + Base Effect (t-12) math + lookback [1,3,6,12,24,36,60]
- 21 modular high-impact news event rule configurations
- Walk-forward comparison of Approaches A vs B vs C vs D + zero-leakage mutation proof
"""

import os
import tempfile
import unittest
from datetime import date, timedelta

from api.historical.db import HistoricalDB
from api.reference_period.comparison import run_reference_period_comparison
from api.reference_period.configs import (
    EVENT_REFERENCE_RULES,
    LOOKBACK_CANDIDATES_MONTHS,
    RELEVANCE_STATUSES,
    get_indicator_rule,
    list_rules_catalog,
)
from api.reference_period.engine import (
    annotate_live_indicator,
    compute_bls_nfp_release_date,
    compute_cpi_base_effect,
    derive_reference_period,
    get_bls_survey_week,
    resolve_target_context,
    select_aligned_observation,
)


class TestEconomicReferencePeriodEngine(unittest.TestCase):
    def test_publication_vs_reference_period_rules(self):
        # NFP released Dec 4, 2026 measures Nov 2026 (PREV_MONTH)
        self.assertEqual(derive_reference_period(date(2026, 12, 4), "PREV_MONTH"), "2026-11")
        # Conference Board Consumer Confidence released Nov 24, 2026 measures Nov 2026 (SAME_MONTH!)
        self.assertEqual(derive_reference_period(date(2026, 11, 24), "SAME_MONTH"), "2026-11")
        # JOLTS released Dec 1, 2026 measures Oct 2026 (TWO_MONTHS_PRIOR!)
        self.assertEqual(derive_reference_period(date(2026, 12, 1), "TWO_MONTHS_PRIOR"), "2026-10")
        # Advance GDP released Jan 29, 2027 measures Q4 2026 (PREV_QUARTER)
        self.assertEqual(derive_reference_period(date(2027, 1, 29), "PREV_QUARTER"), "2026-Q4")
        # Initial Claims released Thursday Nov 19, 2026 measures week ending Saturday Nov 14, 2026
        self.assertEqual(derive_reference_period(date(2026, 11, 19), "WEEK_ENDING_PREV_SATURDAY"), "2026-11-14")
        # Continuing Claims released Thursday Nov 19, 2026 measures week ending Saturday Nov 7, 2026
        self.assertEqual(derive_reference_period(date(2026, 11, 19), "WEEK_ENDING_TWO_SATURDAYS_PRIOR"), "2026-11-07")
        # FOMC meeting date
        self.assertEqual(derive_reference_period(date(2026, 12, 16), "MEETING_DATE"), "2026-12-16")

    def test_bls_nfp_survey_week_and_release_date(self):
        # Nov 2026: Nov 12 is Thursday -> Sun Nov 8 .. Sat Nov 14 -> NFP release Fri Dec 4, 2026
        sw = get_bls_survey_week(2026, 11)
        self.assertEqual(sw["twelfth_date"], "2026-11-12")
        self.assertEqual(sw["week_start"], "2026-11-08")
        self.assertEqual(sw["week_ending_saturday"], "2026-11-14")
        self.assertEqual(compute_bls_nfp_release_date(2026, 11), date(2026, 12, 4))

        # When 12th is Saturday (Dec 2026: Dec 12 is Saturday) -> week ending Dec 12 -> release Jan 1, 2027 (Fri)
        sw_dec = get_bls_survey_week(2026, 12)
        self.assertEqual(sw_dec["week_ending_saturday"], "2026-12-12")
        self.assertEqual(date.fromisoformat(sw_dec["week_ending_saturday"]).weekday(), 5)

        # Dynamic target context on Dec 1, 2026 -> upcoming NFP is Dec 4, 2026 measuring Nov 2026
        ctx = resolve_target_context("NFP", as_of_date=date(2026, 12, 1))
        self.assertEqual(ctx["release_date"], "2026-12-04")
        self.assertEqual(ctx["reference_period"], "2026-11")
        self.assertEqual(ctx["bls_survey_week"]["week_ending_saturday"], "2026-11-14")

    def test_survey_week_alignment_and_anti_leakage(self):
        icsa_rule = get_indicator_rule("NFP", "ICSA")
        # Multiple weekly claims published BEFORE Dec 4, 2026 NFP (measuring Nov 2026)
        obs = [
            {"reference_period": "2026-11-07", "value": 210000.0, "publication_date": "2026-11-12"},
            {"reference_period": "2026-11-14", "value": 225000.0, "publication_date": "2026-11-19"},  # BLS Survey Week!
            {"reference_period": "2026-11-21", "value": 240000.0, "publication_date": "2026-11-26"},
            {"reference_period": "2026-11-28", "value": 260000.0, "publication_date": "2026-12-03"},  # Newer, NOT survey week
            {"reference_period": "2026-12-05", "value": 999999.0, "publication_date": "2026-12-10"},  # Future leak trap
        ]
        res = select_aligned_observation(obs, icsa_rule, target_ref_period="2026-11", cutoff_date="2026-12-04")
        self.assertEqual(res["relevance_status"], "MATCHED PERIOD")
        self.assertEqual(res["indicator_reference_period"], "2026-11-14")
        self.assertEqual(res["value"], 225000.0)

        # JOLTS structural lag: Nov 2026 JOLTS NOT available before Dec 4, 2026; Oct 2026 IS available Dec 1 -> LAGGED DATA
        jolts_rule = get_indicator_rule("NFP", "JTSJOL")
        jolts_obs = [
            {"reference_period": "2026-09-01", "value": 7400.0, "publication_date": "2026-11-03"},
            {"reference_period": "2026-10-01", "value": 7550.0, "publication_date": "2026-12-01"},
            {"reference_period": "2026-11-01", "value": 8100.0, "publication_date": "2027-01-05"},  # Future leak trap!
        ]
        j_res = select_aligned_observation(jolts_obs, jolts_rule, target_ref_period="2026-11", cutoff_date="2026-12-04")
        self.assertEqual(j_res["relevance_status"], "LAGGED DATA")
        self.assertEqual(j_res["indicator_reference_period"], "2026-10")
        self.assertEqual(j_res["value"], 7550.0)

        # Stale data check: if latest JOLTS is 5 months old -> STALE DATA
        stale_obs = [{"reference_period": "2026-05-01", "value": 7200.0, "publication_date": "2026-07-02"}]
        s_res = select_aligned_observation(stale_obs, jolts_rule, target_ref_period="2026-11", cutoff_date="2026-12-04")
        self.assertEqual(s_res["relevance_status"], "STALE DATA")

        # Never select next-month observation (2026-12) for Nov 2026 target even if cutoff is late
        future_month_obs = [
            {"reference_period": "2026-11-01", "value": 51.2, "publication_date": "2026-12-01"},
            {"reference_period": "2026-12-01", "value": 59.9, "publication_date": "2026-12-02"},
        ]
        ism_rule = get_indicator_rule("NFP", "ISM_MFG_EMP")
        m_res = select_aligned_observation(future_month_obs, ism_rule, target_ref_period="2026-11", cutoff_date="2026-12-04")
        self.assertEqual(m_res["value"], 51.2)
        self.assertEqual(m_res["indicator_reference_period"], "2026-11")

    def test_cpi_base_effect_and_four_models_catalog(self):
        # Verify all 21 required high-impact news rules exist
        required_events = {
            "NFP", "CPI_MOM", "CPI_YOY", "CORE_CPI_MOM", "CORE_CPI_YOY",
            "PPI_MOM", "PPI_YOY", "CORE_PPI", "PCE_MOM", "PCE_YOY", "CORE_PCE",
            "FOMC_RATE", "GDP_QOQ", "RETAIL_SALES", "CORE_RETAIL_SALES",
            "UNEMPLOYMENT_RATE", "ADP_EMPLOYMENT", "JOLTS",
            "INITIAL_CLAIMS", "CONTINUING_CLAIMS",
            "ISM_MFG_PMI", "ISM_SRV_PMI", "CONSUMER_CONFIDENCE",
        }
        self.assertTrue(required_events.issubset(set(EVENT_REFERENCE_RULES.keys())))
        self.assertEqual(LOOKBACK_CANDIDATES_MONTHS, [1, 3, 6, 12, 24, 36, 60])
        self.assertEqual(len(list_rules_catalog()), len(EVENT_REFERENCE_RULES))

        # Test CPI Base Effect math: dropping high MoM (+0.55%) vs 3M avg (+0.20%) -> Disinflationary (-0.35 pp)
        mom_hist = [
            {"reference_period": "2025-11", "value": 0.55, "publication_date": "2025-12-12"},
            {"reference_period": "2026-08", "value": 0.20, "publication_date": "2026-09-12"},
            {"reference_period": "2026-09", "value": 0.20, "publication_date": "2026-10-12"},
            {"reference_period": "2026-10", "value": 0.20, "publication_date": "2026-11-12"},
            {"reference_period": "2026-11", "value": 0.99, "publication_date": "2026-12-12"},  # Must be ignored!
        ]
        be = compute_cpi_base_effect(mom_hist, target_ref_period="2026-11", cutoff_date="2026-12-12", latest_yoy_pct=2.80)
        self.assertEqual(be["status"], "ok")
        self.assertEqual(be["dropping_period"], "2025-11")
        self.assertAlmostEqual(be["dropping_mom_pct"], 0.55, places=3)
        self.assertAlmostEqual(be["base_effect_vs_3m_pace_pp"], -0.35, places=3)
        self.assertIn("Disinflationary", be["direction"])

    def test_live_indicator_annotation_all_required_fields(self):
        ctx = resolve_target_context("NFP", as_of_date=date(2026, 12, 1))
        raw_item = {
            "no": 1, "name": "ADP", "function": "Swasta", "source": "Kalender USD",
            "release_status": "waiting", "included_in_score": False,
            "actual_fmt": "Menunggu", "previous_fmt": "140K", "delta_fmt": "-", "date": "2026-12-02",
        }
        annotated = annotate_live_indicator(raw_item, "NFP", "ADP", ctx, cal_event={"forecast": "155K", "wib_date": "02 Des 2026"})
        self.assertEqual(annotated["relevance_status"], "AWAITING RELEASE")
        self.assertEqual(annotated["forecast_fmt"], "155K")
        self.assertEqual(annotated["target_reference_period"], "2026-11")
        self.assertIn("relevance_reason", annotated)
        self.assertIn("historical_contribution", annotated)
        self.assertIn(annotated["relevance_status"], RELEVANCE_STATUSES)


class TestApproachesABCDWalkForward(unittest.TestCase):
    def _build_synthetic_db(self, db_path: str, n_months: int = 44) -> HistoricalDB:
        """Build a chronological synthetic SQLite DB for NFP & CPI with known ground-truth signal."""
        db = HistoricalDB(db_path=db_path)
        db.init_schema()
        now_iso = "2026-01-01T00:00:00+00:00"

        ev_rows = []
        ind_rows = []
        y_start, m_start = 2022, 1

        prev_nfp = 180.0
        prev_cpi_yoy = 3.0
        mom_series = []

        for idx in range(n_months):
            total_m = (y_start * 12 + (m_start - 1)) + idx
            y, m = total_m // 12, (total_m % 12) + 1
            ref_p = f"{y:04d}-{m:02d}"
            nfp_rel = compute_bls_nfp_release_date(y, m).isoformat()
            cpi_rel = (date(y, m, 1) + timedelta(days=43)).isoformat()

            # Weekly ICSA & CCSA across the month: make BLS survey week drive NFP signal
            sw = get_bls_survey_week(y, m)
            sw_sat = date.fromisoformat(sw["week_ending_saturday"])
            signal_sw = 210000.0 + ((idx % 7) - 3) * 8000.0
            noise_late = 220000.0 + (((idx * 5) % 9) - 4) * 18000.0

            # Survey week observation (published Thursday +5d after Saturday)
            ind_rows.append((
                "ICSA", "Initial Jobless Claims", "NFP", sw_sat.isoformat(),
                signal_sw, None, None, None, None, None,
                (sw_sat + timedelta(days=5)).isoformat(), (sw_sat + timedelta(days=5)).isoformat(),
                None, 1, "Claims", "Mingguan", "FRED_DOL", "verified", now_iso,
            ))
            # Later week in same month (noisy! Approach A picks this, Approach B picks survey week!)
            late_sat = sw_sat + timedelta(days=14)
            ind_rows.append((
                "ICSA", "Initial Jobless Claims", "NFP", late_sat.isoformat(),
                noise_late, None, None, None, None, None,
                (late_sat + timedelta(days=5)).isoformat(), (late_sat + timedelta(days=5)).isoformat(),
                None, 1, "Claims", "Mingguan", "FRED_DOL", "verified", now_iso,
            ))
            # CCSA survey week
            ind_rows.append((
                "CCSA", "Continuing Jobless Claims", "NFP", sw_sat.isoformat(),
                1750000.0 + (signal_sw - 210000.0) * 3.0, None, None, None, None, None,
                (sw_sat + timedelta(days=12)).isoformat(), (sw_sat + timedelta(days=12)).isoformat(),
                None, 1, "Claims", "Mingguan", "FRED_DOL", "verified", now_iso,
            ))
            # JOLTS lagged by 62 days (month m published after month m+1 NFP)
            ind_rows.append((
                "JTSJOL", "JOLTS Job Openings", "NFP", f"{ref_p}-01",
                8000.0 - idx * 12.0, None, None, None, None, None,
                (date(y, m, 1) + timedelta(days=62)).isoformat(), (date(y, m, 1) + timedelta(days=62)).isoformat(),
                None, 1, "K", "Bulanan", "FRED_BLS", "verified", now_iso,
            ))

            # Ground-truth NFP driven inversely by survey-week claims
            nfp_val = round(200.0 - (signal_sw - 210000.0) / 500.0 + (idx % 3) * 4.0, 2)
            nfp_fc = round(nfp_val + ((idx % 2) * 18.0 - 9.0), 2)
            ev_rows.append((
                f"NFP:{ref_p}", "Non-Farm Payrolls", "NFP", "PAYEMS_MOM",
                ref_p, nfp_rel, f"{nfp_rel}T12:30:00+00:00",
                nfp_val, nfp_val, 0.0, nfp_fc, prev_nfp, None, round(nfp_val - nfp_fc, 2),
                "K", "Bulanan", "FRED_BLS", 1, "valid", now_iso, now_iso,
            ))
            prev_nfp = nfp_val

            # CPI MoM + CPI YoY + Gasoline (weekly) + PPI
            gas_val = round(3.10 + ((idx % 6) - 2.5) * 0.12, 3)
            ind_rows.append((
                "GASREGW", "US Regular Gasoline", "CPI", f"{ref_p}-15",
                gas_val, None, None, None, None, None,
                f"{ref_p}-18", f"{ref_p}-18", None, 1, "USD/gal", "Mingguan", "FRED_FED", "verified", now_iso,
            ))
            ind_rows.append((
                "WPSFD49207", "PPI Final Demand (YoY)", "CPI", f"{ref_p}-01",
                round(2.0 + (gas_val - 3.0) * 1.5, 3), None, None, None, None, None,
                (date(y, m, 1) + timedelta(days=41)).isoformat(), (date(y, m, 1) + timedelta(days=41)).isoformat(),
                None, 1, "% YoY", "Bulanan", "FRED_BLS", "verified", now_iso,
            ))

            cpi_mom = round(0.18 + (gas_val - 3.10) * 0.60, 3)
            mom_series.append(cpi_mom)
            drop_t12 = mom_series[idx - 12] if idx >= 12 else 0.22
            cpi_yoy = round(prev_cpi_yoy + cpi_mom - drop_t12, 3)

            ev_rows.append((
                f"CPI_HEADLINE_MOM:{ref_p}", "Headline CPI (MoM SA)", "CPI", "CPI_MOM",
                ref_p, cpi_rel, f"{cpi_rel}T12:30:00+00:00",
                cpi_mom, cpi_mom, 0.0, None, mom_series[-2] if len(mom_series) >= 2 else 0.2, None, None,
                "% MoM", "Bulanan", "FRED_BLS", 1, "valid", now_iso, now_iso,
            ))
            ev_rows.append((
                f"CPI_HEADLINE:{ref_p}", "Headline CPI (YoY)", "CPI", "CPI_YOY",
                ref_p, cpi_rel, f"{cpi_rel}T12:30:00+00:00",
                cpi_yoy, cpi_yoy, 0.0, None, prev_cpi_yoy, None, None,
                "% YoY", "Bulanan", "FRED_BLS", 1, "valid", now_iso, now_iso,
            ))
            prev_cpi_yoy = cpi_yoy

        db.execute_many(
            """
            INSERT INTO economic_events (
                event_key, event_name, event_category, target_metric,
                reference_period, scheduled_release_date, publication_timestamp,
                first_release_actual, latest_actual, revision_delta,
                forecast, previous, revised_previous, surprise,
                unit, frequency, release_source, vintage_verified, data_status,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ev_rows,
        )
        db.execute_many(
            """
            INSERT INTO indicator_observations (
                series_id, indicator_name, indicator_group, reference_period,
                value, previous_value, mom_change, yoy_change, trend_3p, forecast,
                publication_date, vintage_start, vintage_end, is_first_release,
                unit, frequency, source_id, verification_status, ingested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ind_rows,
        )
        return db

    def test_nfp_approaches_abcd_and_survey_week_beats_unaligned(self):
        with tempfile.TemporaryDirectory() as td:
            db = self._build_synthetic_db(os.path.join(td, "nfp.db"), n_months=42)
            res = run_reference_period_comparison(db, target_metric="PAYEMS_MOM", min_train=16)
            self.assertEqual(res["status"], "ok")
            self.assertTrue(res["validation_config"]["anti_leakage_audit"]["passed"])
            self.assertEqual(res["validation_config"]["anti_leakage_audit"]["leakage_violations"], 0)

            by_app = {a["approach"]: a for a in res["approaches"]}
            self.assertEqual(set(by_app.keys()), {"A", "B", "C", "D"})
            # Survey-week aligned Approach B MUST beat unaligned Approach A on this survey-week-driven signal!
            self.assertLess(by_app["B"]["mae"], by_app["A"]["mae"])
            # Consensus baseline captured -> available=True
            cons = next(b for b in res["baselines"] if b["baseline"] == "consensus_forecast")
            self.assertTrue(cons["available"])
            # Weekly survey week test present for ICSA & CCSA
            self.assertGreaterEqual(len(res["weekly_survey_week_analysis"]), 1)
            icsa_sw = next(w for w in res["weekly_survey_week_analysis"] if w["series_id"] == "ICSA")
            self.assertEqual(icsa_sw["best_week_mode"], "survey_week_12th")

    def test_cpi_yoy_base_effect_lookback_and_zero_leakage_mutation(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "cpi.db")
            db = self._build_synthetic_db(db_path, n_months=44)
            res_before = run_reference_period_comparison(db, target_metric="CPI_YOY", min_train=16)
            self.assertEqual(res_before["status"], "ok")
            self.assertIsNotNone(res_before["base_effect_latest"])
            self.assertEqual(res_before["base_effect_latest"]["status"], "ok")
            self.assertTrue(len(res_before["lookback_analysis"]) >= 1)

            # Approach C (includes Base Effect t-12) should beat Approach A on YoY identity
            by_app = {a["approach"]: a for a in res_before["approaches"]}
            self.assertLess(by_app["C"]["mae"], by_app["A"]["mae"])

            # Anti-leakage mutation proof: drastically corrupt the VERY LAST event & observation;
            # confirm earlier OOS horizon (running on first 36 rows) is 100% unaffected!
            db.execute("UPDATE economic_events SET first_release_actual = 99.0, latest_actual = 99.0 WHERE event_key = 'CPI_HEADLINE:2025-08'")
            db.execute("UPDATE indicator_observations SET value = 999.0 WHERE reference_period = '2025-08-15'")
            res_after = run_reference_period_comparison(db, target_metric="CPI_YOY", min_train=16)
            self.assertTrue(res_after["validation_config"]["anti_leakage_audit"]["passed"])
            # Delete that mutated final row and confirm exact reproduction of earlier rows
            db.execute("DELETE FROM economic_events WHERE reference_period = '2025-08'")
            res_trim_a = run_reference_period_comparison(db, target_metric="CPI_YOY", min_train=16)
            # Corrupting 2025-08 observations MUST NOT change any 2022-01..2025-07 prediction!
            db.execute("UPDATE indicator_observations SET value = -888.0 WHERE reference_period = '2025-08-15'")
            res_trim_b = run_reference_period_comparison(db, target_metric="CPI_YOY", min_train=16)
            self.assertEqual(res_trim_a["approaches"], res_trim_b["approaches"])


if __name__ == "__main__":
    unittest.main()
