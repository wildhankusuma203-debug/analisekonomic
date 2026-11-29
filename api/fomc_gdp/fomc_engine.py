"""
Stage 4 — FOMC Quantitative Policy Rate & Statement Communication Tone Engine.

Strictly data-driven & transparent:
1. Balanced-Approach Taylor Rule benchmark (Federal Reserve Monetary Policy Report formula):
     i_Taylor = r* + pi + 0.5 * (pi - 2.0) + 1.0 * (u* - u)
   where r* = 0.75%, pi* = 2.0%, u* = 4.2%.
2. Bond-Market Implied Path Signal from US 2-Year Treasury Yield minus Fed Funds Rate (DGS2 - FEDFUNDS).
3. Walk-Forward FOMC Rate Change Model (Cut <= -12.5 bps, Hold, Hike >= +12.5 bps) calibrated on
   historical `DFF_RATE` events using point-in-time macro & yield features.
4. Deterministic FOMC Statement / Minutes Hawkish-Dovish Lexicon & Phrase-Diff NLP Analyzer.
"""

import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

try:
    from api.backtesting.dataset import build_point_in_time_dataset
    from api.backtesting.engine import MIN_EVENTS_FOR_BACKTEST
    from api.backtesting.stats_core import StandardizedRidgeModel, mean, std
    from api.historical.db import HistoricalDB
except ImportError:
    from backtesting.dataset import build_point_in_time_dataset
    from backtesting.engine import MIN_EVENTS_FOR_BACKTEST
    from backtesting.stats_core import StandardizedRidgeModel, mean, std
    from historical.db import HistoricalDB


# Standard Federal Reserve Balanced-Approach Taylor Rule parameters
R_STAR_DEFAULT = 0.75
PI_TARGET_DEFAULT = 2.00
U_STAR_DEFAULT = 4.20

# Transparent Central Bank Communication Lexicon (weighted phrases, checked case-insensitively)
HAWKISH_PHRASES: List[Tuple[str, float, str]] = [
    ("inflation remains elevated", 3.0, "Inflasi masih tinggi"),
    ("elevated inflation", 2.5, "Inflasi tinggi"),
    ("upside risks to inflation", 3.0, "Risiko kenaikan inflasi"),
    ("further firming", 3.0, "Pengetatan lanjutan"),
    ("additional policy firming", 3.0, "Pengetatan kebijakan tambahan"),
    ("higher for longer", 2.5, "Suku bunga tinggi lebih lama"),
    ("restrictive stance", 2.0, "Sikap kebijakan restriktif"),
    ("sufficiently restrictive", 2.0, "Cukup restriktif"),
    ("strongly committed to returning inflation", 2.0, "Komitmen kuat turunkan inflasi"),
    ("rate increase", 2.5, "Kenaikan suku bunga"),
    ("raising the target range", 3.0, "Menaikkan rentang target suku bunga"),
    ("tight labor market", 2.0, "Pasar tenaga kerja ketat"),
    ("robust job gains", 2.0, "Pertumbuhan pekerjaan kuat"),
    ("inflationary pressures", 2.0, "Tekanan inflasi"),
    ("premature to cut", 2.5, "Terlalu dini memangkas suku bunga"),
    ("no rush to cut", 2.5, "Tidak terburu-buru memangkas suku bunga"),
    ("above 2 percent", 1.5, "Inflasi di atas target 2%"),
    ("persistent inflation", 2.5, "Inflasi persisten"),
    ("tightening", 1.5, "Pengetatan moneter"),
    ("overheating", 2.0, "Ekonomi terlalu panas"),
]

DOVISH_PHRASES: List[Tuple[str, float, str]] = [
    ("lowering the target range", 3.0, "Menurunkan rentang target suku bunga"),
    ("rate cut", 2.5, "Pemangkasan suku bunga"),
    ("downside risks to employment", 3.0, "Risiko penurunan tenaga kerja"),
    ("cooling labor market", 2.5, "Pendinginan pasar kerja"),
    ("labor market has cooled", 2.5, "Pasar kerja telah mendingin"),
    ("greater confidence that inflation is moving sustainably toward 2 percent", 3.0, "Keyakinan lebih besar inflasi menuju 2%"),
    ("greater confidence", 2.0, "Keyakinan disinflasi meningkat"),
    ("disinflation", 2.0, "Proses disinflasi berjalan"),
    ("inflation has eased", 2.5, "Inflasi telah mereda"),
    ("moderating", 1.5, "Aktivitas/inflasi melandai"),
    ("slower pace", 1.5, "Laju pertumbuhan melambat"),
    ("accommodative", 2.0, "Sikap kebijakan akomodatif"),
    ("easing", 1.5, "Pelonggaran moneter"),
    ("recalibration", 2.0, "Rekalibrasi (penurunan) suku bunga"),
    ("unemployment rate has moved up", 2.5, "Tingkat pengangguran meningkat"),
    ("softening", 1.5, "Pelemahan aktivitas ekonomi"),
    ("support maximum employment", 2.0, "Mendukung mandat lapangan kerja"),
    ("balanced risks", 1.0, "Risiko inflasi & tenaga kerja seimbang"),
    ("slowing growth", 2.0, "Perlambatan pertumbuhan ekonomi"),
    ("less restrictive", 2.5, "Mengurangi tingkat restriktif"),
]


def _normal_cdf(x: float, mu: float, sigma: float) -> float:
    if sigma <= 1e-9:
        return 1.0 if x >= mu else 0.0
    z = (x - mu) / (sigma * math.sqrt(2.0))
    return 0.5 * (1.0 + math.erf(z))


def _latest_indicator_value(db: HistoricalDB, series_id: str, cutoff_date: str = "9999-12-31") -> Optional[Dict[str, Any]]:
    return db.query_one(
        """
        SELECT series_id, indicator_name, reference_period, value, publication_date, unit
        FROM indicator_observations
        WHERE series_id = ? AND value IS NOT NULL AND publication_date < ?
        ORDER BY publication_date DESC, reference_period DESC
        LIMIT 1
        """,
        (series_id, cutoff_date),
    )


def _latest_event_value(db: HistoricalDB, target_metric: str, cutoff_date: str = "9999-12-31") -> Optional[Dict[str, Any]]:
    return db.query_one(
        """
        SELECT event_key, event_name, reference_period, scheduled_release_date,
               COALESCE(first_release_actual, latest_actual) AS val, unit
        FROM economic_events
        WHERE target_metric = ?
          AND scheduled_release_date IS NOT NULL
          AND scheduled_release_date < ?
          AND (first_release_actual IS NOT NULL OR latest_actual IS NOT NULL)
        ORDER BY reference_period DESC, scheduled_release_date DESC
        LIMIT 1
        """,
        (target_metric, cutoff_date),
    )


def analyze_fomc_policy(
    db: HistoricalDB,
    as_of_date: Optional[str] = None,
    r_star: float = R_STAR_DEFAULT,
    pi_target: float = PI_TARGET_DEFAULT,
    u_star: float = U_STAR_DEFAULT,
) -> Dict[str, Any]:
    """
    Quantitative FOMC Policy Rate Analysis:
    1. Balanced-Approach Taylor Rule vs Effective Fed Funds Rate (EFFR)
    2. Bond-Market Implied Path (US2Y - EFFR spread in bps)
    3. Walk-Forward OOS Rate-Change Classifier (Cut / Hold / Hike) calibrated on historical `DFF_RATE`.
    """
    cutoff = as_of_date or "9999-12-31"

    effr_ev = _latest_event_value(db, "DFF_RATE", cutoff)
    core_pce_ev = _latest_event_value(db, "CORE_PCE_YOY", cutoff)
    unrate_obs = _latest_indicator_value(db, "UNRATE", cutoff)
    dgs2_obs = _latest_indicator_value(db, "DGS2", cutoff)
    dgs10_obs = _latest_indicator_value(db, "DGS10", cutoff)
    dfii10_obs = _latest_indicator_value(db, "DFII10", cutoff)
    t5yie_obs = _latest_indicator_value(db, "T5YIE", cutoff)

    effr = float(effr_ev["val"]) if effr_ev and effr_ev.get("val") is not None else None
    core_pce = float(core_pce_ev["val"]) if core_pce_ev and core_pce_ev.get("val") is not None else None
    unrate = float(unrate_obs["value"]) if unrate_obs and unrate_obs.get("value") is not None else None
    dgs2 = float(dgs2_obs["value"]) if dgs2_obs and dgs2_obs.get("value") is not None else None
    dgs10 = float(dgs10_obs["value"]) if dgs10_obs and dgs10_obs.get("value") is not None else None
    dfii10 = float(dfii10_obs["value"]) if dfii10_obs and dfii10_obs.get("value") is not None else None
    t5yie = float(t5yie_obs["value"]) if t5yie_obs and t5yie_obs.get("value") is not None else None

    # 1. Balanced-Approach Taylor Rule
    taylor_rate: Optional[float] = None
    taylor_gap_bps: Optional[float] = None
    taylor_signal = "Data Tidak Lengkap"
    if core_pce is not None and unrate is not None:
        taylor_rate = round(r_star + core_pce + 0.5 * (core_pce - pi_target) + 1.0 * (u_star - unrate), 2)
        if effr is not None:
            taylor_gap_bps = round((taylor_rate - effr) * 100.0, 1)
            if taylor_gap_bps <= -35.0:
                taylor_signal = "Kebijakan Terlalu Ketat (Ruang Rate Cut)"
            elif taylor_gap_bps >= 35.0:
                taylor_signal = "Kebijakan Terlalu Longgar (Tekanan Rate Hike)"
            else:
                taylor_signal = "Mendekati Keseimbangan (Cenderung Hold)"

    # 2. Bond-Market Implied Path (DGS2 - EFFR)
    spread_2y_effr_bps: Optional[float] = None
    curve_10y_2y_bps: Optional[float] = None
    bond_signal = "Data Tidak Lengkap"
    if dgs2 is not None and effr is not None:
        spread_2y_effr_bps = round((dgs2 - effr) * 100.0, 1)
        if spread_2y_effr_bps <= -25.0:
            bond_signal = f"Pasar Obligasi Mem-price-in Rate Cut ({spread_2y_effr_bps:+.0f} bps vs EFFR)"
        elif spread_2y_effr_bps >= 25.0:
            bond_signal = f"Pasar Obligasi Mem-price-in Rate Hike ({spread_2y_effr_bps:+.0f} bps vs EFFR)"
        else:
            bond_signal = f"Pasar Obligasi Cenderung Hold ({spread_2y_effr_bps:+.0f} bps vs EFFR)"
    if dgs10 is not None and dgs2 is not None:
        curve_10y_2y_bps = round((dgs10 - dgs2) * 100.0, 1)

    # 3. Walk-Forward OOS FOMC Rate-Change Model (predicting next delta_rate in bps)
    ds = build_point_in_time_dataset(db, "DFF_RATE")
    rows = [r for r in ds.get("rows", []) if r["scheduled_release_date"] < cutoff]

    wf_status = "insufficient_data"
    wf_detail = (
        f"Insufficient Historical Data: tersedia {len(rows)} observasi historis DFF_RATE "
        f"(minimal {MIN_EVENTS_FOR_BACKTEST} diperlukan untuk kalibrasi walk-forward FOMC)."
    )
    decision_probs: List[Dict[str, Any]] = []
    most_likely_decision: Optional[Dict[str, Any]] = None
    predicted_delta_bps: Optional[float] = None
    oos_metrics: Dict[str, Any] = {}

    if ds.get("status") == "ok" and len(rows) >= MIN_EVENTS_FOR_BACKTEST:
        feature_ids = [f["series_id"] for f in ds["features"]]
        # Build delta_rate_bps target = (y_t - previous_y_t) * 100
        valid_rows = [r for r in rows if r.get("previous_y") is not None]
        if len(valid_rows) >= MIN_EVENTS_FOR_BACKTEST:
            eff_min_train = max(8, min(18, len(valid_rows) - 4))
            oos_actual_cls: List[str] = []
            oos_pred_cls: List[str] = []
            oos_residuals_bps: List[float] = []

            def _rate_class(delta_bps: float) -> str:
                if delta_bps <= -12.5:
                    return "cut"
                if delta_bps >= 12.5:
                    return "hike"
                return "hold"

            def _build_xy(sub: List[Dict[str, Any]], col_m: List[float]) -> Tuple[List[List[float]], List[float]]:
                X_m, y_m = [], []
                for r in sub:
                    # Features: [previous_effr, spread_2y_effr if DGS2 available, ...all FOMC indicators]
                    feats = [float(r["previous_y"])] + [
                        float(r["features"][fid]) if r["features"].get(fid) is not None else col_m[idx]
                        for idx, fid in enumerate(feature_ids)
                    ]
                    X_m.append(feats)
                    y_m.append((float(r["y"]) - float(r["previous_y"])) * 100.0)
                return X_m, y_m

            for t in range(eff_min_train, len(valid_rows)):
                tr = valid_rows[:t]
                te = valid_rows[t]
                cm = [
                    mean([r["features"][fid] for r in tr if r["features"].get(fid) is not None])
                    if any(r["features"].get(fid) is not None for r in tr)
                    else 0.0
                    for fid in feature_ids
                ]
                X_tr, y_tr = _build_xy(tr, cm)
                X_te, y_te = _build_xy([te], cm)

                m = StandardizedRidgeModel(alpha=4.0)
                m.fit(X_tr, y_tr)
                p_bps = m.predict_one(X_te[0])
                a_bps = y_te[0]

                oos_residuals_bps.append(a_bps - p_bps)
                oos_actual_cls.append(_rate_class(a_bps))
                oos_pred_cls.append(_rate_class(p_bps))

            # Fit final model on all valid_rows for next FOMC meeting
            final_cm = [
                mean([r["features"][fid] for r in valid_rows if r["features"].get(fid) is not None])
                if any(r["features"].get(fid) is not None for r in valid_rows)
                else 0.0
                for fid in feature_ids
            ]
            X_all, y_all = _build_xy(valid_rows, final_cm)
            final_m = StandardizedRidgeModel(alpha=4.0)
            final_m.fit(X_all, y_all)

            latest_feat_vec = [effr if effr is not None else float(valid_rows[-1]["y"])]
            for idx, fid in enumerate(feature_ids):
                obs = _latest_indicator_value(db, fid, cutoff)
                latest_feat_vec.append(float(obs["value"]) if obs and obs.get("value") is not None else final_cm[idx])

            predicted_delta_bps = round(final_m.predict_one(latest_feat_vec), 1)
            sigma_bps = std(oos_residuals_bps, ddof=1) if len(oos_residuals_bps) >= 5 else 20.0
            sigma_bps = max(sigma_bps, 8.0)

            p_cut = _normal_cdf(-12.5, predicted_delta_bps, sigma_bps)
            p_hike = 1.0 - _normal_cdf(12.5, predicted_delta_bps, sigma_bps)
            p_hold = max(0.0, 1.0 - p_cut - p_hike)

            decision_probs = [
                {
                    "key": "cut",
                    "label": "Rate Cut (≤ -25 bps)",
                    "probability_pct": round(p_cut * 100.0, 1),
                    "regime": "Pelonggaran Moneter (Dovish)",
                    "xauusd_impact": "STRONG BULLISH XAUUSD",
                    "tone": "dovish_strong",
                },
                {
                    "key": "hold",
                    "label": "Hold / Tahan Suku Bunga",
                    "probability_pct": round(p_hold * 100.0, 1),
                    "regime": "Wait-and-See / Fokus Nada Powell",
                    "xauusd_impact": "NETRAL / FOKUS STATEMENT",
                    "tone": "neutral",
                },
                {
                    "key": "hike",
                    "label": "Rate Hike (≥ +25 bps)",
                    "probability_pct": round(p_hike * 100.0, 1),
                    "regime": "Pengetatan Moneter (Hawkish)",
                    "xauusd_impact": "STRONG BEARISH XAUUSD",
                    "tone": "hawkish_strong",
                },
            ]
            most_likely_decision = max(decision_probs, key=lambda b: b["probability_pct"])

            cls_hits = sum(1 for i in range(len(oos_actual_cls)) if oos_actual_cls[i] == oos_pred_cls[i])
            oos_mae_bps = round(mean([abs(e) for e in oos_residuals_bps]), 2) if oos_residuals_bps else None
            oos_metrics = {
                "oos_sample_size": len(oos_actual_cls),
                "oos_class_accuracy_pct": round(cls_hits / len(oos_actual_cls) * 100.0, 1) if oos_actual_cls else None,
                "oos_mae_bps": oos_mae_bps,
                "oos_residual_sigma_bps": round(sigma_bps, 2),
                "features_used": feature_ids,
            }
            wf_status = "ok"
            wf_detail = (
                f"Model Walk-Forward FOMC terkalibrasi pada {len(valid_rows)} observasi historis "
                f"(Akurasi Klasifikasi OOS: {oos_metrics['oos_class_accuracy_pct']}%, MAE OOS: {oos_mae_bps} bps)."
            )

    return {
        "status": wf_status,
        "stage": "Stage 4 — FOMC Policy Rate & Communication Engine",
        "as_of_cutoff": cutoff if as_of_date else datetime.now(timezone.utc).isoformat()[:10],
        "detail": wf_detail,
        "cme_fedwatch_note": (
            "CME FedWatch implied probabilities tidak tersedia gratis via FRED API; "
            "probabilitas di bawah murni berasal dari model walk-forward historis + spread obligasi US2Y-EFFR."
        ),
        "macro_inputs": {
            "fed_funds_rate_pct": effr,
            "core_pce_yoy_pct": core_pce,
            "unemployment_rate_pct": unrate,
            "us2y_yield_pct": dgs2,
            "us10y_yield_pct": dgs10,
            "us10y_real_yield_tips_pct": dfii10,
            "breakeven_5y_pct": t5yie,
        },
        "taylor_rule": {
            "formula": "i_Taylor = r* + CorePCE + 0.5*(CorePCE - 2.0) + 1.0*(u* - UNRATE)",
            "parameters": {"r_star": r_star, "pi_target": pi_target, "u_star": u_star},
            "implied_rate_pct": taylor_rate,
            "policy_gap_bps": taylor_gap_bps,
            "signal": taylor_signal,
        },
        "bond_market_signal": {
            "spread_us2y_minus_effr_bps": spread_2y_effr_bps,
            "yield_curve_10y_minus_2y_bps": curve_10y_2y_bps,
            "signal": bond_signal,
        },
        "walk_forward_model": {
            "status": wf_status,
            "predicted_rate_change_bps": predicted_delta_bps,
            "most_likely_decision": most_likely_decision,
            "decision_probabilities": decision_probs,
            "oos_metrics": oos_metrics,
        },
    }


def _score_single_statement(text: str) -> Dict[str, Any]:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    low = clean.lower()
    word_count = len(clean.split()) if clean else 0

    hawk_hits: List[Dict[str, Any]] = []
    dove_hits: List[Dict[str, Any]] = []
    hawk_weight = 0.0
    dove_weight = 0.0

    for phrase, weight, desc in HAWKISH_PHRASES:
        cnt = low.count(phrase)
        if cnt > 0:
            pts = round(cnt * weight, 2)
            hawk_weight += pts
            hawk_hits.append({"phrase": phrase, "count": cnt, "weight": weight, "score": pts, "meaning": desc})

    for phrase, weight, desc in DOVISH_PHRASES:
        cnt = low.count(phrase)
        if cnt > 0:
            pts = round(cnt * weight, 2)
            dove_weight += pts
            dove_hits.append({"phrase": phrase, "count": cnt, "weight": weight, "score": pts, "meaning": desc})

    hawk_hits.sort(key=lambda x: x["score"], reverse=True)
    dove_hits.sort(key=lambda x: x["score"], reverse=True)

    total_w = hawk_weight + dove_weight
    if total_w > 0:
        # Smooth saturation into [-100, +100] scaled by signal strength
        raw_ratio = (hawk_weight - dove_weight) / total_w
        strength = min(1.0, total_w / 8.0)
        net_score = round(raw_ratio * strength * 100.0, 1)
    else:
        net_score = 0.0

    if net_score >= 35.0:
        label, gold_bias = "STRONGLY HAWKISH", "STRONG BEARISH XAUUSD (PRO-USD)"
    elif net_score >= 12.0:
        label, gold_bias = "HAWKISH", "BEARISH XAUUSD (PRO-USD)"
    elif net_score <= -35.0:
        label, gold_bias = "STRONGLY DOVISH", "STRONG BULLISH XAUUSD (ANTI-USD)"
    elif net_score <= -12.0:
        label, gold_bias = "DOVISH", "BULLISH XAUUSD (ANTI-USD)"
    else:
        label, gold_bias = "NETRAL / DATA-DEPENDENT", "NETRAL / FOKUS Q&A POWELL"

    return {
        "word_count": word_count,
        "hawkish_weight": round(hawk_weight, 2),
        "dovish_weight": round(dove_weight, 2),
        "net_tone_score": net_score,
        "tone_label": label,
        "gold_bias": gold_bias,
        "hawkish_matches": hawk_hits,
        "dovish_matches": dove_hits,
    }


def analyze_fomc_statement_tone(
    statement_text: str,
    previous_statement_text: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Deterministic FOMC Statement / Minutes / Speech Hawkish-Dovish Tone Analyzer.
    When `previous_statement_text` is also provided, computes exact tone shift and
    highlights newly introduced hawkish/dovish phrases.
    """
    if not statement_text or not statement_text.strip():
        return {
            "status": "error",
            "detail": "Teks FOMC Statement / Pidato tidak boleh kosong.",
        }

    current = _score_single_statement(statement_text)
    comparison: Optional[Dict[str, Any]] = None

    if previous_statement_text and previous_statement_text.strip():
        prev = _score_single_statement(previous_statement_text)
        shift = round(current["net_tone_score"] - prev["net_tone_score"], 1)

        prev_hawk_set = {h["phrase"] for h in prev["hawkish_matches"]}
        prev_dove_set = {d["phrase"] for d in prev["dovish_matches"]}
        added_hawk = [h["phrase"] for h in current["hawkish_matches"] if h["phrase"] not in prev_hawk_set]
        added_dove = [d["phrase"] for d in current["dovish_matches"] if d["phrase"] not in prev_dove_set]

        if shift >= 10.0:
            shift_label = "BERGESER LEBIH HAWKISH"
        elif shift <= -10.0:
            shift_label = "BERGESER LEBIH DOVISH"
        else:
            shift_label = "RELATIF STABIL (MINIM PERUBAHAN NADA)"

        comparison = {
            "previous_net_tone_score": prev["net_tone_score"],
            "previous_tone_label": prev["tone_label"],
            "tone_shift_delta": shift,
            "shift_label": shift_label,
            "newly_added_hawkish_phrases": added_hawk,
            "newly_added_dovish_phrases": added_dove,
        }

    return {
        "status": "ok",
        "method": "Deterministic Central-Bank Lexicon & Phrase-Diff Analyzer (Transparent, Reproducible)",
        "current": current,
        "comparison_vs_previous": comparison,
    }
