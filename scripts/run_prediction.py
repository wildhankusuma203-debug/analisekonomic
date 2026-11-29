#!/usr/bin/env python3
"""
Offline CLI Runner for MacroPulse Stage 3 — Pre-Release Prediction Engine & Snapshot Archive.

Usage:
  python3 scripts/run_prediction.py --metric PAYEMS_MOM
  python3 scripts/run_prediction.py --metric CPI_YOY --consensus 2.6 --save
  python3 scripts/run_prediction.py --all --save
"""

import argparse
import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from api.backtesting.dataset import TARGET_METRIC_META
from api.historical.db import get_historical_db
from api.prediction.engine import generate_event_prediction, list_prediction_archive


def main() -> None:
    parser = argparse.ArgumentParser(description="MacroPulse Stage 3 Historical-Calibrated Prediction Runner")
    parser.add_argument("--metric", default="PAYEMS_MOM", help="Target metric (e.g., PAYEMS_MOM, CPI_YOY, CORE_CPI_YOY, PCE_YOY, CORE_PCE_YOY, GDPC1_QOQ)")
    parser.add_argument("--consensus", type=float, default=None, help="Optional consensus forecast value to compare against")
    parser.add_argument("--as-of", default=None, help="Optional ISO date cutoff (YYYY-MM-DD) for point-in-time historical prediction")
    parser.add_argument("--event-key", default=None, help="Optional explicit upcoming event_key for immutable snapshot")
    parser.add_argument("--all", action="store_true", help="Run pre-release prediction across all catalog target metrics")
    parser.add_argument("--save", action="store_true", help="Persist immutable pre-release snapshot to prediction_snapshots")
    parser.add_argument("--json", action="store_true", help="Print full JSON output")
    args = parser.parse_args()

    db = get_historical_db()
    metrics = list(TARGET_METRIC_META.keys()) if args.all else [args.metric]

    for tm in metrics:
        pred = generate_event_prediction(
            db,
            target_metric=tm,
            consensus_override=args.consensus,
            as_of_date=args.as_of,
            upcoming_event_key=args.event_key,
            save_snapshot=args.save,
        )

        if args.json:
            print(json.dumps(pred, indent=2, ensure_ascii=False))
            continue

        print("=" * 82)
        print(f"[STAGE 3 PREDICTION] {tm} — {pred.get('event_name', '')}")
        if pred.get("status") != "ok":
            print(f"  Status : {pred.get('status')} | Confidence: {pred.get('confidence_label')}")
            print(f"  Detail : {pred.get('detail')}")
            continue

        sm = pred["selected_model"]
        iv80 = pred["prediction_intervals"]["interval_80"]
        iv95 = pred["prediction_intervals"]["interval_95"]
        dp = pred["directional_probabilities"]
        conf = pred["confidence"]
        top_b = pred["range_probabilities"]["most_likely_bucket"]

        print(f"  Model Dipilih     : {sm['model_name']} (OOS n={sm['oos_sample_size']}, MAE={sm['oos_mae']}, Beats Baselines={sm['beats_all_baselines']})")
        print(f"  Point Prediction  : {pred['point_prediction']} {pred['unit']} (Previous: {dp['previous_actual']} {pred['unit']})")
        print(f"  Interval 80% / 95%: [{iv80['low']}, {iv80['high']}] / [{iv95['low']}, {iv95['high']}] {pred['unit']}")
        print(f"  P(Di Atas Prev)   : {dp['prob_above_previous_pct']}% | P(Di Bawah Prev): {dp['prob_below_previous_pct']}%")
        if dp["consensus_forecast"] is not None:
            print(f"  Consensus Forecast: {dp['consensus_forecast']} {pred['unit']} | P(Beat Consensus): {dp['prob_above_consensus_pct']}%")
        print(f"  Rentang Terkuat   : {top_b['label']} ({top_b['probability_pct']}%) -> {top_b['xauusd_impact']}")
        print(f"  Confidence        : {conf['label']} (Kelengkapan Indikator: {conf['available_indicators']}/{conf['total_catalog_indicators']} = {conf['data_completeness_pct']}%)")
        if pred.get("snapshot_saved"):
            print(f"  Snapshot Disimpan : {pred.get('snapshot_id')}")

    if args.save:
        arch = list_prediction_archive(db, limit=5)
        print("-" * 82)
        print(f"Total Snapshot Tersimpan (5 terbaru): {arch['count']} | Baru Dievaluasi: {arch['newly_evaluated']}")


if __name__ == "__main__":
    main()
