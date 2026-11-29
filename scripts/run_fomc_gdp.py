#!/usr/bin/env python3
"""
Offline CLI Runner for MacroPulse Stage 4 — FOMC Policy Rate / Tone NLP & GDP Nowcast.

Usage:
  python3 scripts/run_fomc_gdp.py --fomc
  python3 scripts/run_fomc_gdp.py --gdp
  python3 scripts/run_fomc_gdp.py --tone "Inflation remains elevated and the Committee is strongly committed..."
"""

import argparse
import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from api.fomc_gdp.fomc_engine import analyze_fomc_policy, analyze_fomc_statement_tone
from api.fomc_gdp.gdp_engine import generate_gdp_nowcast
from api.historical.db import get_historical_db


def main() -> None:
    parser = argparse.ArgumentParser(description="MacroPulse Stage 4 — FOMC & GDP Analysis CLI")
    parser.add_argument("--fomc", action="store_true", help="Run quantitative FOMC policy rate analysis (Taylor Rule + US2Y + Walk-Forward)")
    parser.add_argument("--gdp", action="store_true", help="Run US Real GDP Nowcast & Component Bridge")
    parser.add_argument("--tone", type=str, default=None, help="Analyze FOMC statement/speech text for Hawkish/Dovish tone")
    parser.add_argument("--prev-tone", type=str, default=None, help="Optional previous FOMC statement text for tone shift diff")
    parser.add_argument("--consensus", type=float, default=None, help="Optional GDP consensus forecast (%)")
    parser.add_argument("--json", action="store_true", help="Print full JSON output")
    args = parser.parse_args()

    run_all = not (args.fomc or args.gdp or args.tone)
    db = get_historical_db()

    if args.fomc or run_all:
        res = analyze_fomc_policy(db)
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print("=" * 80)
            print("[STAGE 4 — FOMC QUANTITATIVE POLICY ANALYSIS]")
            tr = res["taylor_rule"]
            bm = res["bond_market_signal"]
            wf = res["walk_forward_model"]
            print(f"  Status         : {res['status']} | {res['detail']}")
            print(f"  EFFR Aktual    : {res['macro_inputs']['fed_funds_rate_pct']}% | Core PCE: {res['macro_inputs']['core_pce_yoy_pct']}% | UNRATE: {res['macro_inputs']['unemployment_rate_pct']}%")
            print(f"  Taylor Rule    : {tr['implied_rate_pct']}% (Gap: {tr['policy_gap_bps']} bps) -> {tr['signal']}")
            print(f"  US2Y - EFFR    : {bm['spread_us2y_minus_effr_bps']} bps -> {bm['signal']}")
            if wf["most_likely_decision"]:
                mld = wf["most_likely_decision"]
                print(f"  WF Decision    : {mld['label']} ({mld['probability_pct']}%) | Pred Delta: {wf['predicted_rate_change_bps']} bps")

    if args.gdp or run_all:
        res = generate_gdp_nowcast(db, consensus_override=args.consensus)
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print("=" * 80)
            print("[STAGE 4 — US REAL GDP NOWCAST & COMPONENT BRIDGE]")
            if res.get("status") != "ok":
                print(f"  Status : {res.get('status')} | {res.get('detail')}")
            else:
                iv80 = res["prediction_intervals"]["interval_80"]
                print(f"  Nowcast GDP    : {res['nowcast_point_pct']}% QoQ Ann. (80% CI: [{iv80['low']}%, {iv80['high']}%])")
                print(f"  Growth Regime  : {res['growth_regime']}")
                print(f"  Confidence     : {res['confidence']['label']} ({res['confidence']['data_completeness_pct']}%)")
                for sec in res["component_bridge"]:
                    print(f"    - {sec['sector']}: {sec['contribution_pct_pts']:+.3f} pts")

    if args.tone:
        res = analyze_fomc_statement_tone(args.tone, args.prev_tone)
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print("=" * 80)
            print("[STAGE 4 — FOMC STATEMENT HAWKISH/DOVISH TONE ANALYZER]")
            cur = res["current"]
            print(f"  Tone Score     : {cur['net_tone_score']:+.1f} / 100 -> {cur['tone_label']} ({cur['gold_bias']})")
            print(f"  Hawkish Weight : {cur['hawkish_weight']} | Dovish Weight: {cur['dovish_weight']}")
            if res.get("comparison_vs_previous"):
                cmp = res["comparison_vs_previous"]
                print(f"  Shift vs Prev  : {cmp['tone_shift_delta']:+.1f} -> {cmp['shift_label']}")


if __name__ == "__main__":
    main()
