"""
Stage 5 — Market Reaction Event Study & Empirical Surprise Sensitivity Engine.

Measures how DXY, XAUUSD (Gold Futures proxy), US02Y, US10Y, EURUSD, and USDJPY historically
react to economic releases (NFP, CPI, Core CPI, PCE, Core PCE, GDP, FOMC):
- Aligns each release date `T0` with strictly ordered market bars (`T-1`, `T0`, `T+1`, `T+3`).
- Separates BEAT vs MISS vs IN_LINE reactions (using Consensus Surprise when available, or
  Change vs Previous with explicit `surprise_basis` disclosure).
- Computes directional hit rate, T+1 continuation/fade ratio, Pearson r, R², and linear
  surprise beta (expected move per +1 SD of surprise).
- Supports empirical Scenario Impact projection for any user-specified surprise delta.
"""

import bisect
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

try:
    from api.backtesting.dataset import TARGET_METRIC_META
    from api.backtesting.stats_core import mean, pearson_corr, std
    from api.historical.db import HistoricalDB
except ImportError:
    from backtesting.dataset import TARGET_METRIC_META
    from backtesting.stats_core import mean, pearson_corr, std
    from historical.db import HistoricalDB

from .collector import MARKET_INSTRUMENTS_CATALOG

MIN_ALIGNED_EVENTS = 8


def _median(vals: List[float]) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    return round((s[mid - 1] + s[mid]) / 2.0, 4) if n % 2 == 0 else round(s[mid], 4)


def _compute_move(base_price: float, next_price: float, move_unit: str) -> Optional[float]:
    if move_unit == "bps":
        return round((next_price - base_price) * 100.0, 2)
    if abs(base_price) < 1e-9:
        return None
    return round(((next_price - base_price) / base_price) * 100.0, 4)


def _ols_slope_and_sigma(x: List[float], y: List[float]) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """
    Simple OLS y = a + b * x. Returns (slope_b, intercept_a, residual_sigma).
    """
    n = min(len(x), len(y))
    if n < 5:
        return None, None, None
    mx = mean(x[:n])
    my = mean(y[:n])
    var_x = sum((x[i] - mx) ** 2 for i in range(n))
    if var_x < 1e-12:
        return 0.0, my, std(y[:n], ddof=1)
    cov_xy = sum((x[i] - mx) * (y[i] - my) for i in range(n))
    b = cov_xy / var_x
    a = my - b * mx
    resids = [y[i] - (a + b * x[i]) for i in range(n)]
    sig = std(resids, ddof=1) if n >= 3 else 0.0
    return round(b, 6), round(a, 4), round(sig, 4)


def run_market_reaction_study(
    db: HistoricalDB,
    target_metric: str = "PAYEMS_MOM",
    surprise_scenario: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Run a full cross-asset historical event study for `target_metric` using real market bars
    stored in `historical_market_prices` and economic releases in `economic_events`.
    """
    meta = TARGET_METRIC_META.get(target_metric)
    if not meta:
        return {"status": "error", "detail": f"Target metric '{target_metric}' tidak dikenal."}

    events = db.query_all(
        """
        SELECT
            event_key, event_name, reference_period, scheduled_release_date,
            first_release_actual, latest_actual, forecast, previous, unit
        FROM economic_events
        WHERE target_metric = ?
          AND scheduled_release_date IS NOT NULL
          AND (first_release_actual IS NOT NULL OR latest_actual IS NOT NULL)
        ORDER BY scheduled_release_date ASC
        """,
        (target_metric,),
    )

    if len(events) < MIN_ALIGNED_EVENTS:
        return {
            "status": "insufficient_data",
            "stage": "Stage 5 — Market Reaction Event Study",
            "target_metric": target_metric,
            "event_name": meta["event_name"],
            "unit": meta["unit_label"],
            "detail": (
                f"Insufficient Historical Data: hanya {len(events)} event historis tersedia "
                f"(minimal {MIN_ALIGNED_EVENTS} diperlukan untuk event study reaksi pasar)."
            ),
            "instruments": [],
            "recent_events": [],
        }

    # Preload daily bars for all instruments in catalog
    inst_bars: Dict[str, Tuple[List[str], List[Dict[str, Any]]]] = {}
    for cfg in MARKET_INSTRUMENTS_CATALOG:
        inst = cfg["instrument"]
        rows = db.query_all(
            """
            SELECT bar_timestamp, open_price, high_price, low_price, close_price
            FROM historical_market_prices
            WHERE instrument = ? AND timeframe = '1d' AND close_price IS NOT NULL
            ORDER BY bar_timestamp ASC
            """,
            (inst,),
        )
        # Deduplicate by date keeping last entry
        by_date: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            by_date[r["bar_timestamp"][:10]] = r
        sorted_dates = sorted(by_date.keys())
        inst_bars[inst] = (sorted_dates, [by_date[d] for d in sorted_dates])

    total_bars = sum(len(v[0]) for v in inst_bars.values())
    if total_bars == 0:
        return {
            "status": "insufficient_data",
            "stage": "Stage 5 — Market Reaction Event Study",
            "target_metric": target_metric,
            "event_name": meta["event_name"],
            "unit": meta["unit_label"],
            "detail": (
                "Insufficient Historical Data: tabel `historical_market_prices` masih kosong. "
                "Klik 'Sync Harga Pasar (2Y)' atau jalankan `python3 scripts/run_market_reaction.py --ingest` terlebih dahulu."
            ),
            "instruments": [],
            "recent_events": [],
        }

    # Build surprise series for events
    enriched_events: List[Dict[str, Any]] = []
    consensus_used_count = 0
    for ev in events:
        actual = ev["first_release_actual"] if ev["first_release_actual"] is not None else ev["latest_actual"]
        if actual is None:
            continue
        actual_f = float(actual)
        if ev.get("forecast") is not None:
            surp = round(actual_f - float(ev["forecast"]), 4)
            basis = "consensus"
            consensus_used_count += 1
        elif ev.get("previous") is not None:
            surp = round(actual_f - float(ev["previous"]), 4)
            basis = "previous"
        else:
            continue

        enriched_events.append({
            "event_key": ev["event_key"],
            "reference_period": ev["reference_period"],
            "release_date": ev["scheduled_release_date"][:10],
            "actual": actual_f,
            "benchmark": float(ev["forecast"]) if basis == "consensus" else float(ev["previous"]),
            "surprise": surp,
            "surprise_basis": basis,
        })

    if len(enriched_events) < MIN_ALIGNED_EVENTS:
        return {
            "status": "insufficient_data",
            "stage": "Stage 5 — Market Reaction Event Study",
            "target_metric": target_metric,
            "event_name": meta["event_name"],
            "unit": meta["unit_label"],
            "detail": f"Insufficient Historical Data: hanya {len(enriched_events)} event memiliki benchmark forecast/previous.",
            "instruments": [],
            "recent_events": [],
        }

    all_surprises = [e["surprise"] for e in enriched_events]
    surp_sigma = std(all_surprises, ddof=1)
    inline_band = max(surp_sigma * 0.25, 1e-4)

    for e in enriched_events:
        if e["surprise"] > inline_band:
            e["surprise_class"] = "BEAT"
        elif e["surprise"] < -inline_band:
            e["surprise_class"] = "MISS"
        else:
            e["surprise_class"] = "IN_LINE"

    # Event Study per instrument
    instrument_reports: List[Dict[str, Any]] = []
    per_event_moves: Dict[str, Dict[str, Optional[float]]] = {e["event_key"]: {} for e in enriched_events}

    for cfg in MARKET_INSTRUMENTS_CATALOG:
        inst = cfg["instrument"]
        move_unit = cfg["move_unit"]
        exp_sign = cfg["expected_beat_sign"]
        dates, bars = inst_bars.get(inst, ([], []))

        if len(dates) < 10:
            instrument_reports.append({
                "instrument": inst,
                "label": cfg["label"],
                "move_unit": move_unit,
                "status": "Insufficient Market Price Data",
                "sample_size": 0,
            })
            continue

        paired_surp: List[float] = []
        paired_t0: List[float] = []
        beat_t0: List[float] = []
        miss_t0: List[float] = []
        beat_t1: List[float] = []
        miss_t1: List[float] = []
        beat_t3: List[float] = []
        miss_t3: List[float] = []
        intraday_ranges: List[float] = []

        dir_hits = 0
        dir_total = 0
        cont_hits = 0
        cont_total = 0

        for ev in enriched_events:
            rd = ev["release_date"]
            # Find index of first trading bar on or after release_date (T0)
            idx = bisect.bisect_left(dates, rd)
            if idx <= 0 or idx >= len(dates):
                continue
            # Ensure T0 is within 3 calendar days of release_date (avoid mismatched gaps)
            try:
                d_rel = datetime.strptime(rd, "%Y-%m-%d")
                d_bar = datetime.strptime(dates[idx], "%Y-%m-%d")
                if abs((d_bar - d_rel).days) > 4:
                    continue
            except ValueError:
                continue

            prev_bar = bars[idx - 1]
            t0_bar = bars[idx]
            prev_c = float(prev_bar["close_price"])
            t0_c = float(t0_bar["close_price"])

            m_t0 = _compute_move(prev_c, t0_c, move_unit)
            if m_t0 is None:
                continue

            per_event_moves[ev["event_key"]][inst] = m_t0
            paired_surp.append(ev["surprise"])
            paired_t0.append(m_t0)

            # Intraday high-low range on T0 (for price instruments)
            if move_unit == "%" and t0_bar.get("high_price") and t0_bar.get("low_price") and prev_c > 1e-9:
                rng_pct = ((float(t0_bar["high_price"]) - float(t0_bar["low_price"])) / prev_c) * 100.0
                intraday_ranges.append(rng_pct)

            m_t1 = _compute_move(prev_c, float(bars[idx + 1]["close_price"]), move_unit) if idx + 1 < len(bars) else None
            m_t3 = _compute_move(prev_c, float(bars[idx + 3]["close_price"]), move_unit) if idx + 3 < len(bars) else None

            if m_t1 is not None and abs(m_t0) > 1e-6:
                cont_total += 1
                if (m_t1 * m_t0) > 0:
                    cont_hits += 1

            s_cls = ev["surprise_class"]
            if s_cls == "BEAT":
                beat_t0.append(m_t0)
                if m_t1 is not None:
                    beat_t1.append(m_t1)
                if m_t3 is not None:
                    beat_t3.append(m_t3)
                dir_total += 1
                if (m_t0 * exp_sign) > 0:
                    dir_hits += 1
            elif s_cls == "MISS":
                miss_t0.append(m_t0)
                if m_t1 is not None:
                    miss_t1.append(m_t1)
                if m_t3 is not None:
                    miss_t3.append(m_t3)
                dir_total += 1
                if (m_t0 * (-exp_sign)) > 0:
                    dir_hits += 1

        n_aligned = len(paired_t0)
        if n_aligned < MIN_ALIGNED_EVENTS:
            instrument_reports.append({
                "instrument": inst,
                "label": cfg["label"],
                "move_unit": move_unit,
                "status": f"Insufficient Aligned Events ({n_aligned}/{MIN_ALIGNED_EVENTS})",
                "sample_size": n_aligned,
            })
            continue

        r_corr = pearson_corr(paired_surp, paired_t0)
        r_sq = round(r_corr * r_corr, 4) if r_corr is not None else None
        slope_per_unit, intercept, resid_sig = _ols_slope_and_sigma(paired_surp, paired_t0)
        beta_per_1sd = round(slope_per_unit * surp_sigma, 4) if slope_per_unit is not None else None

        scenario_proj: Optional[Dict[str, Any]] = None
        if surprise_scenario is not None and slope_per_unit is not None and intercept is not None:
            exp_mv = round(intercept + slope_per_unit * float(surprise_scenario), 3)
            sig = resid_sig or 0.0
            scenario_proj = {
                "expected_move_t0": exp_mv,
                "range_low_1sd": round(exp_mv - sig, 3),
                "range_high_1sd": round(exp_mv + sig, 3),
                "unit": move_unit,
            }

        instrument_reports.append({
            "instrument": inst,
            "label": cfg["label"],
            "move_unit": move_unit,
            "status": "ok",
            "sample_size": n_aligned,
            "expected_beat_direction": "NAIK" if exp_sign > 0 else "TURUN",
            "beat_reaction": {
                "count": len(beat_t0),
                "avg_t0": round(mean(beat_t0), 3) if beat_t0 else None,
                "median_t0": _median(beat_t0),
                "avg_t1": round(mean(beat_t1), 3) if beat_t1 else None,
                "avg_t3": round(mean(beat_t3), 3) if beat_t3 else None,
            },
            "miss_reaction": {
                "count": len(miss_t0),
                "avg_t0": round(mean(miss_t0), 3) if miss_t0 else None,
                "median_t0": _median(miss_t0),
                "avg_t1": round(mean(miss_t1), 3) if miss_t1 else None,
                "avg_t3": round(mean(miss_t3), 3) if miss_t3 else None,
            },
            "directional_hit_rate_pct": round(dir_hits / dir_total * 100.0, 1) if dir_total > 0 else None,
            "t1_continuation_rate_pct": round(cont_hits / cont_total * 100.0, 1) if cont_total > 0 else None,
            "avg_intraday_range_pct": round(mean(intraday_ranges), 3) if intraday_ranges else None,
            "surprise_sensitivity": {
                "pearson_r": r_corr,
                "r_squared": r_sq,
                "beta_per_1_unit": slope_per_unit,
                "beta_per_1sd_surprise": beta_per_1sd,
                "residual_sigma": resid_sig,
            },
            "scenario_projection": scenario_proj,
        })

    # Recent event-by-event reaction log (latest 15 releases)
    recent_log = []
    for ev in reversed(enriched_events[-15:]):
        mv_map = per_event_moves.get(ev["event_key"], {})
        recent_log.append({
            "event_key": ev["event_key"],
            "reference_period": ev["reference_period"],
            "release_date": ev["release_date"],
            "actual": ev["actual"],
            "benchmark": ev["benchmark"],
            "surprise": ev["surprise"],
            "surprise_basis": ev["surprise_basis"],
            "surprise_class": ev["surprise_class"],
            "moves": mv_map,
        })

    basis_note = (
        f"Surprise dihitung terhadap Consensus Forecast pada {consensus_used_count}/{len(enriched_events)} event "
        f"(sisanya memakai selisih Actual vs Previous secara transparan)."
        if consensus_used_count > 0
        else "Consensus Forecast historis belum tersedia untuk seluruh arsip; surprise dihitung dari selisih Actual vs Previous secara transparan."
    )

    return {
        "status": "ok",
        "stage": "Stage 5 — Market Reaction Event Study & Surprise Sensitivity",
        "target_metric": target_metric,
        "event_name": meta["event_name"],
        "unit": meta["unit_label"],
        "total_events_analyzed": len(enriched_events),
        "surprise_std_dev": round(surp_sigma, 4),
        "surprise_scenario_input": surprise_scenario,
        "surprise_basis_note": basis_note,
        "intraday_limitation_note": (
            "Event study multi-tahun menggunakan bar harian (1d) resmi dari Yahoo Finance (DXY, GC=F, EURUSD, USDJPY) "
            "dan FRED (US02Y, US10Y) karena arsip 1m/5m multi-tahun tidak tersedia gratis via API publik."
        ),
        "instruments": instrument_reports,
        "recent_events": recent_log,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
