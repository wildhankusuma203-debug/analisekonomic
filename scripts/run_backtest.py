#!/usr/bin/env python3
"""
MacroPulse Stage 2 — Offline Walk-Forward Backtesting CLI.

Usage:
    python3 scripts/run_backtest.py --metric ALL --window expanding --save
    python3 scripts/run_backtest.py --metric PAYEMS_MOM --window rolling --rolling-window 36 --save
"""

import argparse
import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from dotenv import load_dotenv

load_dotenv(BASE_DIR / ".env")

from api.backtesting.contribution import analyze_indicator_contributions
from api.backtesting.engine import run_walk_forward_backtest
from api.historical.db import HistoricalDB

ALL_METRICS = ["PAYEMS_MOM", "CPI_YOY", "CORE_CPI_YOY", "PCE_YOY", "CORE_PCE_YOY", "GDPC1_QOQ"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Run strict walk-forward backtesting on MacroPulse Historical DB.")
    parser.add_argument("--metric", default="ALL", help="Target metric (e.g. PAYEMS_MOM, CPI_YOY, CORE_CPI_YOY, or ALL)")
    parser.add_argument("--window", default="expanding", choices=["expanding", "rolling"], help="Walk-forward window type")
    parser.add_argument("--rolling-window", type=int, default=36, help="Rolling window size (when --window rolling)")
    parser.add_argument("--min-train", type=int, default=18, help="Minimum training observations before first OOS test")
    parser.add_argument("--save", action="store_true", help="Persist backtest results to backtest_results table")
    parser.add_argument("--db-path", default=None, help="Optional explicit SQLite file path")
    args = parser.parse_args()

    db = HistoricalDB(db_path=args.db_path)
    db.init_schema()
    print(f"[MacroPulse Stage 2] Database: {json.dumps(db.get_info(), ensure_ascii=False)}")

    metrics = ALL_METRICS if args.metric.upper() == "ALL" else [args.metric.upper()]
    for m in metrics:
        print(f"\n=== Walk-Forward Backtest: {m} ({args.window}) ===")
        res = run_walk_forward_backtest(
            db,
            target_metric=m,
            window_type=args.window,
            rolling_window=args.rolling_window,
            min_train=args.min_train,
            save_results=args.save,
        )
        if res["status"] != "ok":
            print(f"  Status: {res['status']} — {res.get('detail', '')}")
            continue

        cfg = res["validation_config"]
        print(f"  Period: {cfg['test_start']} .. {cfg['test_end']} (OOS n={cfg['oos_sample_size']}, features={cfg['feature_count']})")
        print(f"  Best ML: {res['best_ml_model']} | Beats All Baselines: {res['ml_beats_all_baselines']}")
        for mod in res["models"]:
            print(
                f"    - {mod['model']:26s} | MAE={mod['mae']} | RMSE={mod['rmse']} | "
                f"DirAcc={mod['directional_accuracy_pct']}% | R2={mod['r_squared']}"
            )

        contrib = analyze_indicator_contributions(db, target_metric=m)
        if contrib["status"] == "ok" and contrib["indicators"]:
            print("  Top 3 Indicators by Incremental OOS MAE Gain:")
            for ind in contrib["indicators"][:3]:
                inc = (ind.get("incremental_oos_value") or {}).get("mae_improvement")
                r = (ind.get("statistical_correlation") or {}).get("pearson_r")
                print(f"    * {ind['series_id']:18s} | Pearson r={r} | OOS MAE Gain={inc}")


if __name__ == "__main__":
    main()
