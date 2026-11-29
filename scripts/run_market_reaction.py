#!/usr/bin/env python3
"""
Offline CLI Runner for MacroPulse Stage 5 — Market Reaction Event Study & Historical Price Ingestion.

Usage:
  python3 scripts/run_market_reaction.py --ingest --years 5
  python3 scripts/run_market_reaction.py --metric PAYEMS_MOM --surprise 50
  python3 scripts/run_market_reaction.py --metric CPI_YOY --surprise 0.2
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from api.historical.db import get_historical_db
from api.market_reaction.collector import ingest_market_prices_fred, ingest_market_prices_yahoo
from api.market_reaction.event_study import run_market_reaction_study


async def _run_ingest(years: int) -> None:
    db = get_historical_db()
    range_str = f"{max(1, min(years, 10))}y"
    start_date = (datetime.now(timezone.utc) - timedelta(days=years * 366)).strftime("%Y-%m-%d")
    api_key = os.getenv("FRED_API_KEY", "").strip()

    print(f"[STAGE 5 INGEST] Mengambil bar harian {range_str} dari Yahoo Finance (DXY, GC=F, EURUSD, USDJPY)...")
    y_res = await ingest_market_prices_yahoo(db, range_str=range_str, interval="1d")
    print(f"  Yahoo ingested bars: {y_res.get('ingested_bars')}")

    print(f"[STAGE 5 INGEST] Mengambil daily Treasury Yields (US02Y, US10Y) dari FRED sejak {start_date}...")
    f_res = await ingest_market_prices_fred(db, api_key, observation_start=start_date)
    print(f"  FRED ingested bars : {f_res.get('ingested_bars')}")


def main() -> None:
    parser = argparse.ArgumentParser(description="MacroPulse Stage 5 — Market Reaction Event Study CLI")
    parser.add_argument("--ingest", action="store_true", help="Ingest historical daily market prices (Yahoo + FRED)")
    parser.add_argument("--years", type=int, default=5, help="Years of daily bars to ingest (default: 5)")
    parser.add_argument("--metric", default="PAYEMS_MOM", help="Target event metric (e.g., PAYEMS_MOM, CPI_YOY, GDPC1_QOQ)")
    parser.add_argument("--surprise", type=float, default=None, help="Optional hypothetical surprise delta for scenario projection")
    parser.add_argument("--json", action="store_true", help="Print raw JSON output")
    args = parser.parse_args()

    if args.ingest:
        asyncio.run(_run_ingest(args.years))

    db = get_historical_db()
    study = run_market_reaction_study(db, target_metric=args.metric, surprise_scenario=args.surprise)

    if args.json:
        print(json.dumps(study, indent=2, ensure_ascii=False))
        return

    print("=" * 84)
    print(f"[STAGE 5 EVENT STUDY] {args.metric} — {study.get('event_name', '')}")
    if study.get("status") != "ok":
        print(f"  Status : {study.get('status')}")
        print(f"  Detail : {study.get('detail')}")
        return

    print(f"  Total Event    : {study['total_events_analyzed']} | Surprise SD: {study['surprise_std_dev']} {study['unit']}")
    print(f"  Basis Surprise : {study['surprise_basis_note']}")
    print("-" * 84)
    for inst in study["instruments"]:
        if inst.get("status") != "ok":
            print(f"  {inst['instrument']:8s} | {inst.get('status')}")
            continue
        br = inst["beat_reaction"]
        mr = inst["miss_reaction"]
        ss = inst["surprise_sensitivity"]
        u = inst["move_unit"]
        line = (
            f"  {inst['instrument']:8s} (n={inst['sample_size']:2d}) | "
            f"BEAT T0: {str(br['avg_t0']):>7s}{u} | MISS T0: {str(mr['avg_t0']):>7s}{u} | "
            f"HitRate: {inst['directional_hit_rate_pct']}% | r={ss['pearson_r']}"
        )
        if inst.get("scenario_projection"):
            sp = inst["scenario_projection"]
            line += f" | Skenario: {sp['expected_move_t0']:+.2f}{u} [{sp['range_low_1sd']:+.2f}, {sp['range_high_1sd']:+.2f}]"
        print(line)


if __name__ == "__main__":
    main()
