"""
Stage 1 — Historical Analysis Automated Verification Suite.
Tests database schema, anti-leakage point-in-time queries, first-release vs revision tracking,
data quality validation, and honest missing-data reporting (zero fabricated numbers).
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from api.historical.collector import (
    _derive_reference_period_from_release,
    _format_reference_period,
    capture_calendar_snapshot,
    seed_data_sources,
)
from api.historical.db import HistoricalDB
from api.historical.quality import check_event_revision, validate_series_observations
from api.historical.service import (
    get_event_case_study,
    get_historical_status,
    get_quality_logs,
    list_historical_events,
)


class TestStage1HistoricalAnalysis(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_hist.db")
        self.db = HistoricalDB(db_path=self.db_path, database_url="")
        self.db.init_schema()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_01_schema_and_data_sources_seeded(self):
        seeded = seed_data_sources(self.db)
        self.assertGreaterEqual(seeded, 8)
        status = get_historical_status(self.db)
        self.assertEqual(status["database"]["backend"], "sqlite")
        self.assertGreaterEqual(status["table_counts"]["data_sources"], 8)
        # Ensure all 11 tables exist
        tables = self.db.query_all("SELECT name FROM sqlite_master WHERE type='table'")
        names = {t["name"] for t in tables}
        for expected in (
            "data_sources", "economic_events", "indicator_observations",
            "indicator_releases", "consensus_snapshots", "data_quality_logs",
            "model_versions", "prediction_snapshots", "prediction_results",
            "backtest_results", "historical_market_prices",
        ):
            self.assertIn(expected, names)

    def test_02_reference_period_vs_release_date_separation(self):
        # NFP released in Nov 2026 measures Oct 2026
        self.assertEqual(_derive_reference_period_from_release("2026-11-06T13:30:00+00:00"), "2026-10")
        self.assertEqual(_format_reference_period("2026-10-01", "Bulanan"), "2026-10")
        self.assertEqual(_format_reference_period("2026-07-01", "Kuartalan"), "2026-Q3")

    def test_03_strict_anti_leakage_point_in_time_case_study(self):
        seed_data_sources(self.db)
        # Insert NFP:2026-10 released on 2026-11-06
        self.db.execute(
            """
            INSERT INTO economic_events (
                event_key, event_name, event_category, target_metric,
                reference_period, scheduled_release_date, publication_timestamp,
                first_release_actual, latest_actual, revision_delta,
                forecast, previous, revised_previous, surprise,
                unit, frequency, release_source, vintage_verified, data_status,
                created_at, updated_at
            ) VALUES (
                'NFP:2026-10', 'Non-Farm Payrolls (Headline MoM)', 'NFP', 'PAYEMS_MOM',
                '2026-10', '2026-11-06', '2026-11-06T13:30:00+00:00',
                112.0, 125.0, 13.0,
                100.0, 140.0, 135.0, 12.0,
                'K (Ribuan Pekerja)', 'Bulanan', 'FRED_BLS', 1, 'valid',
                '2026-11-06T13:31:00Z', '2026-12-04T13:31:00Z'
            )
            """
        )

        # Observation 1: ICSA published BEFORE 2026-11-06 -> MUST BE INCLUDED
        self.db.execute(
            """
            INSERT INTO indicator_observations (
                series_id, indicator_name, indicator_group, reference_period,
                value, previous_value, mom_change, yoy_change, trend_3p, forecast,
                publication_date, vintage_start, vintage_end, is_first_release,
                unit, frequency, source_id, verification_status, ingested_at
            ) VALUES (
                'ICSA', 'Initial Jobless Claims', 'NFP', '2026-10-31',
                218000.0, 222000.0, -4000.0, NULL, -3000.0, NULL,
                '2026-11-05', '2026-11-05', NULL, 1,
                'Claims', 'Mingguan', 'FRED_DOL', 'verified', '2026-11-05T14:00:00Z'
            )
            """
        )

        # Observation 2: ICSA published AFTER 2026-11-06 -> MUST BE STRICTLY EXCLUDED (ANTI-LEAKAGE!)
        self.db.execute(
            """
            INSERT INTO indicator_observations (
                series_id, indicator_name, indicator_group, reference_period,
                value, previous_value, mom_change, yoy_change, trend_3p, forecast,
                publication_date, vintage_start, vintage_end, is_first_release,
                unit, frequency, source_id, verification_status, ingested_at
            ) VALUES (
                'ICSA', 'Initial Jobless Claims', 'NFP', '2026-11-07',
                999999.0, 218000.0, 781999.0, NULL, NULL, NULL,
                '2026-11-12', '2026-11-12', NULL, 1,
                'Claims', 'Mingguan', 'FRED_DOL', 'verified', '2026-11-12T14:00:00Z'
            )
            """
        )

        case = get_event_case_study(self.db, "NFP:2026-10")
        self.assertIsNotNone(case)
        self.assertEqual(case["anti_leakage_cutoff"], "2026-11-06")

        icsa = next(i for i in case["supporting_indicators_before_release"] if i["series_id"] == "ICSA")
        self.assertTrue(icsa["available"])
        self.assertEqual(icsa["value"], 218000.0)
        self.assertEqual(icsa["publication_date"], "2026-11-05")
        self.assertEqual(icsa["lead_days_before_event"], 1)

        # Proprietary / unavailable indicator MUST NOT have fabricated values
        cb = next(i for i in case["supporting_indicators_before_release"] if i["series_id"] == "UNAVAIL_CB_JOBS")
        self.assertFalse(cb["available"])
        self.assertIsNone(cb["value"])
        self.assertEqual(cb["status"], "Data tidak tersedia")

    def test_04_data_quality_checker_and_revisions(self):
        raw = [
            {"date": "2025-01-01", "value": "."},          # missing
            {"date": "2025-02-01", "value": "100.0"},
            {"date": "2025-02-01", "value": "100.0"},      # duplicate
            {"date": "2025-03-01", "value": "101.0"},
            {"date": "2025-04-01", "value": "102.0"},
            {"date": "2025-05-01", "value": "100.5"},
            {"date": "2025-06-01", "value": "101.5"},
            {"date": "2025-07-01", "value": "100.2"},
            {"date": "2025-08-01", "value": "101.8"},
            {"date": "2025-09-01", "value": "100.9"},
            {"date": "2025-10-01", "value": "101.1"},
            {"date": "2025-11-01", "value": "100.6"},
            {"date": "2025-12-01", "value": "101.3"},
            {"date": "2026-01-01", "value": "100.7"},
            {"date": "2026-02-01", "value": "101.2"},
            {"date": "2026-03-01", "value": "100.8"},
            {"date": "2026-04-01", "value": "101.4"},
            {"date": "2026-05-01", "value": "100.9"},
            {"date": "2026-06-01", "value": "101.0"},
            {"date": "2026-07-01", "value": "950.0"},      # >4 SD outlier
        ]
        clean, counts = validate_series_observations(self.db, "TEST_SERIES", raw, "Index")
        self.assertEqual(counts["missing_value"], 1)
        self.assertEqual(counts["duplicate"], 1)
        self.assertEqual(counts["outlier"], 1)
        self.assertEqual(len(clean), 18)

        rev = check_event_revision(self.db, "NFP:2026-10", 112.0, 125.0)
        self.assertEqual(rev, 13.0)
        logs = get_quality_logs(self.db, check_type="revision")
        self.assertGreaterEqual(logs["count"], 1)

    def test_05_calendar_snapshot_preserves_first_release_and_consensus(self):
        sample_cal = [
            {
                "title": "Non-Farm Employment Change",
                "date_raw": "2026-11-06T13:30:00+00:00",
                "forecast": "100K",
                "previous": "140K",
                "actual": "112K",
            },
            {
                "title": "ADP Non-Farm Employment Change",
                "date_raw": "2026-11-04T13:15:00+00:00",
                "forecast": "95K",
                "previous": "110K",
                "actual": "108K",
            },
        ]
        res = capture_calendar_snapshot(self.db, sample_cal)
        self.assertEqual(res["events_updated"], 1)
        self.assertEqual(res["snapshots_saved"], 1)

        ev_list = list_historical_events(self.db, category="NFP", year="2026", month="10")
        self.assertEqual(ev_list["count"], 1)
        ev = ev_list["events"][0]
        self.assertEqual(ev["event_key"], "NFP:2026-10")
        self.assertEqual(ev["first_release_actual"], 112.0)
        self.assertEqual(ev["forecast"], 100.0)
        self.assertEqual(ev["surprise"], 12.0)

        # Case study must now include ADP published on 2026-11-04 (2 days before 2026-11-06!)
        case = get_event_case_study(self.db, "NFP:2026-10")
        adp = next(i for i in case["supporting_indicators_before_release"] if i["series_id"] == "CAL_ADP_NFP")
        self.assertTrue(adp["available"])
        self.assertEqual(adp["value"], 108.0)
        self.assertEqual(adp["lead_days_before_event"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
