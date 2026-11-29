"""
Stage 5 — Market Reaction Event Study & Cross-Asset Surprise Sensitivity Engine.
"""

from .collector import MARKET_INSTRUMENTS_CATALOG, ingest_market_prices_fred, ingest_market_prices_yahoo
from .event_study import run_market_reaction_study

__all__ = [
    "MARKET_INSTRUMENTS_CATALOG",
    "ingest_market_prices_yahoo",
    "ingest_market_prices_fred",
    "run_market_reaction_study",
]
