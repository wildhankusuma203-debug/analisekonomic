#!/usr/bin/env python3
"""
MacroPulse Stage 1 — Offline / Scheduled Historical Data Ingestion CLI.

Usage:
    python3 scripts/ingest_history.py --start 2016-01-01 --vintages
    python3 scripts/ingest_history.py --start 2020-01-01 --no-vintages

Requires:
    FRED_API_KEY in .env or environment variables.
    Optional DATABASE_URL (PostgreSQL) — falls back to local SQLite data/macropulse_history.db.
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from dotenv import load_dotenv

load_dotenv(BASE_DIR / ".env")

from api.historical.collector import (
    ingest_fred_supporting_indicators,
    ingest_fred_target_events,
    seed_data_sources,
)
from api.historical.db import HistoricalDB
from api.historical.service import get_historical_status


async def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest real FRED/ALFRED historical macro data into MacroPulse DB.")
    parser.add_argument("--start", default="2016-01-01", help="Observation start date (YYYY-MM-DD), default 2016-01-01")
    parser.add_argument("--vintages", dest="vintages", action="store_true", default=True, help="Fetch ALFRED initial-release vintages for target events")
    parser.add_argument("--no-vintages", dest="vintages", action="store_false", help="Skip ALFRED initial-release vintages (faster)")
    parser.add_argument("--db-path", default=None, help="Optional explicit SQLite file path")
    args = parser.parse_args()

    api_key = os.getenv("FRED_API_KEY", "").strip()
    if not api_key:
        print("ERROR: FRED_API_KEY tidak ditemukan di environment/.env.", file=sys.stderr)
        sys.exit(1)

    db = HistoricalDB(db_path=args.db_path)
    db.init_schema()
    print(f"[MacroPulse Stage 1] Database: {json.dumps(db.get_info(), ensure_ascii=False)}")

    seeded = seed_data_sources(db)
    print(f"[MacroPulse Stage 1] Seeded {seeded} official data sources.")

    print(f"[MacroPulse Stage 1] Ingesting FRED target events from {args.start} (vintages={args.vintages})...")
    ev_res = await ingest_fred_target_events(db, api_key, observation_start=args.start, include_vintages=args.vintages)
    print(f"  -> Target events result: {json.dumps(ev_res, ensure_ascii=False)}")

    print(f"[MacroPulse Stage 1] Ingesting FRED supporting indicators from {args.start}...")
    ind_res = await ingest_fred_supporting_indicators(db, api_key, observation_start=args.start, include_vintages=False)
    print(f"  -> Supporting indicators result: {json.dumps(ind_res, ensure_ascii=False)}")

    status = get_historical_status(db)
    print("\n[MacroPulse Stage 1] Final Historical Database Summary:")
    print(json.dumps({
        "table_counts": status["table_counts"],
        "event_coverage": status["event_coverage"],
        "quality_summary": status["quality_summary"],
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
