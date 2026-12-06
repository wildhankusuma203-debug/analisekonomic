"""
Economic Reference Period Engine (MacroPulse).

Centralised, modular module that decides — for every high-impact US economic event —
which reference period each supporting indicator must come from, when that data was
published, whether it was genuinely available before the target release, and how
relevant / fresh / complete it is.

Sub-modules:
- configs.py    : modular per-event reference period rules (no hardcoded dates)
- engine.py     : pure date/period math, alignment selection, relevance classification,
                  CPI base effect, live indicator annotation
- comparison.py : walk-forward comparison of Approaches A/B/C/D + lookback optimisation
"""
