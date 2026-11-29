"""
Stage 4 — Quantitative US Real GDP Nowcast & Activity Component Bridge Engine.

Combines:
1. Strict Point-in-Time Quarterly GDP (`GDPC1_QOQ`) walk-forward prediction calibrated via Stage 3 engine.
2. Multi-component Activity Bridge grouping indicators by economic sector:
   - Konsumsi Rumah Tangga (RSAFS Retail Sales, PCE, PI, UMCSENT)
   - Produksi Industri & Capex (INDPRO Industrial Production, DGORDER Durable Goods)
   - Sektor Perumahan (HOUST Housing Starts, PERMIT Building Permits)
   - Momentum Kuartal Sebelumnya (Previous GDPC1_QOQ)
3. Transparent disclosure that Atlanta Fed GDPNow historical archive is proprietary/unavailable via FRED.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

try:
    from api.historical.db import HistoricalDB
    from api.prediction.engine import generate_event_prediction
except ImportError:
    from historical.db import HistoricalDB
    from prediction.engine import generate_event_prediction


GDP_COMPONENT_SECTORS: Dict[str, str] = {
    "PREVIOUS_RELEASE": "Momentum Kuartal Sebelumnya",
    "RSAFS": "Konsumsi Rumah Tangga (~68% GDP)",
    "PCE": "Konsumsi Rumah Tangga (~68% GDP)",
    "PI": "Konsumsi Rumah Tangga (~68% GDP)",
    "UMCSENT": "Sentimen & Ekspektasi Konsumen",
    "INDPRO": "Produksi Industri & Manufaktur",
    "DGORDER": "Investasi Bisnis / Capex",
    "HOUST": "Investasi Perumahan (Residential)",
    "PERMIT": "Investasi Perumahan (Residential)",
}


def generate_gdp_nowcast(
    db: HistoricalDB,
    consensus_override: Optional[float] = None,
    as_of_date: Optional[str] = None,
    save_snapshot: bool = False,
) -> Dict[str, Any]:
    """
    Generate an empirically calibrated US Real GDP (QoQ Annualized %) nowcast with
    sector-level component bridge and OOS backtest transparency.
    """
    base_pred = generate_event_prediction(
        db,
        target_metric="GDPC1_QOQ",
        consensus_override=consensus_override,
        as_of_date=as_of_date,
        save_snapshot=save_snapshot,
    )

    if base_pred.get("status") != "ok":
        return {
            **base_pred,
            "stage": "Stage 4 — US Real GDP Nowcast & Component Bridge",
            "gdpnow_note": (
                "Atlanta Fed GDPNow tidak tersedia gratis melalui FRED API; "
                "nowcast ini sepenuhnya terkalibrasi pada data resmi BEA/FRED (`GDPC1`) dan indikator aktivitas bulanan."
            ),
        }

    # Aggregate feature contributions by macro GDP sector
    sector_totals: Dict[str, Dict[str, Any]] = {}
    for fc in base_pred.get("feature_contributions", []):
        sid = fc["series_id"]
        sector = GDP_COMPONENT_SECTORS.get(sid, "Indikator Aktivitas Lainnya")
        if sector not in sector_totals:
            sector_totals[sector] = {
                "sector": sector,
                "contribution_pct_pts": 0.0,
                "available_count": 0,
                "indicators": [],
            }
        sector_totals[sector]["contribution_pct_pts"] = round(
            sector_totals[sector]["contribution_pct_pts"] + float(fc.get("contribution_in_target_units", 0.0)),
            4,
        )
        if fc.get("status") == "available":
            sector_totals[sector]["available_count"] += 1
        sector_totals[sector]["indicators"].append({
            "series_id": sid,
            "name": fc["name"],
            "latest_value": fc.get("latest_value"),
            "contribution_pct_pts": fc.get("contribution_in_target_units", 0.0),
            "status": fc.get("status"),
        })

    component_bridge = sorted(
        sector_totals.values(),
        key=lambda s: abs(s["contribution_pct_pts"]),
        reverse=True,
    )

    point_gdp = base_pred["point_prediction"]
    if point_gdp < 1.0:
        growth_regime = "PERLAMBATAN TAJAM / RISIKO RESESI (< 1.0%)"
    elif point_gdp < 2.0:
        growth_regime = "PERTUMBUHAN DI BAWAH TREN (1.0% – 2.0%)"
    elif point_gdp <= 3.0:
        growth_regime = "EKSPANSI SEIMBANG / SOFT-LANDING (2.0% – 3.0%)"
    else:
        growth_regime = "EKSPANSI EKONOMI KUAT (> 3.0%)"

    return {
        "status": "ok",
        "stage": "Stage 4 — US Real GDP Nowcast & Component Bridge",
        "as_of_cutoff": base_pred["as_of_cutoff"],
        "target_metric": "GDPC1_QOQ",
        "unit": base_pred["unit"],
        "growth_regime": growth_regime,
        "nowcast_point_pct": point_gdp,
        "intercept_historical_mean_pct": base_pred["intercept_historical_mean"],
        "prediction_intervals": base_pred["prediction_intervals"],
        "directional_probabilities": base_pred["directional_probabilities"],
        "range_probabilities": base_pred["range_probabilities"],
        "selected_model": base_pred["selected_model"],
        "model_comparison_predictions": base_pred["model_comparison_predictions"],
        "confidence": base_pred["confidence"],
        "component_bridge": component_bridge,
        "feature_contributions": base_pred["feature_contributions"],
        "vintage_limitation_note": base_pred["vintage_limitation_note"],
        "gdpnow_note": (
            "Atlanta Fed GDPNow tidak tersedia gratis melalui FRED API; "
            "nowcast ini sepenuhnya terkalibrasi secara walk-forward pada data resmi BEA/FRED (`GDPC1`) dan komponen aktivitas bulanan."
        ),
        "snapshot_saved": base_pred.get("snapshot_saved", False),
        "snapshot_id": base_pred.get("snapshot_id"),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
