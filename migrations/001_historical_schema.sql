-- MacroPulse Historical Macro Intelligence Schema (Migration 001)
-- Compatible with both SQLite (local/dev) and PostgreSQL (Vercel production via DATABASE_URL)

CREATE TABLE IF NOT EXISTS data_sources (
    source_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    provider TEXT NOT NULL,
    category TEXT NOT NULL,
    requires_api_key INTEGER NOT NULL DEFAULT 0,
    api_status TEXT NOT NULL DEFAULT 'active', -- active | snapshot_only | unavailable_free
    docs_url TEXT,
    notes TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS economic_events (
    event_key TEXT PRIMARY KEY,          -- Unique: e.g. 'NFP:2026-10', 'CPI_HEADLINE:2026-10', 'GDP_Q:2026-Q3'
    event_name TEXT NOT NULL,
    event_category TEXT NOT NULL,        -- NFP | CPI | PCE | GDP | FOMC
    target_metric TEXT NOT NULL,         -- e.g. 'PAYEMS_MOM', 'CPI_YOY', 'CORE_CPI_YOY', 'CORE_PCE_YOY', 'GDPC1_QOQ', 'DFF'
    reference_period TEXT NOT NULL,      -- Period measured: 'YYYY-MM' or 'YYYY-QN' (DISTINCT from release date!)
    scheduled_release_date TEXT,         -- ISO date/timestamp when released: 'YYYY-MM-DD' or ISO8601
    publication_timestamp TEXT,          -- Exact UTC/WIB timestamp when data was published
    first_release_actual REAL,           -- First-released actual value (ALFRED vintage or live capture)
    latest_actual REAL,                  -- Latest revised actual value
    revision_delta REAL,                 -- latest_actual - first_release_actual
    forecast REAL,                       -- Consensus forecast captured prior to release (NULL if unavailable)
    previous REAL,                       -- Previous value known prior to release
    revised_previous REAL,               -- Revised previous value if reported
    surprise REAL,                       -- first_release_actual - forecast (NULL if forecast unavailable)
    unit TEXT NOT NULL,
    frequency TEXT NOT NULL,
    release_source TEXT NOT NULL,
    vintage_verified INTEGER NOT NULL DEFAULT 0, -- 1 if first_release_actual verified from vintage/live capture
    data_status TEXT NOT NULL DEFAULT 'valid',   -- valid | waiting_release | incomplete
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_economic_events_cat_ref
    ON economic_events (event_category, reference_period);
CREATE INDEX IF NOT EXISTS idx_economic_events_release
    ON economic_events (scheduled_release_date);

CREATE TABLE IF NOT EXISTS indicator_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    series_id TEXT NOT NULL,
    indicator_name TEXT NOT NULL,
    indicator_group TEXT NOT NULL,       -- NFP | CPI | PCE | FOMC | GDP | MACRO
    reference_period TEXT NOT NULL,      -- Period the observation measures ('YYYY-MM-DD' or 'YYYY-MM')
    value REAL,
    previous_value REAL,
    mom_change REAL,
    yoy_change REAL,
    trend_3p REAL,
    forecast REAL,
    publication_date TEXT NOT NULL,      -- Date/timestamp when this observation became publicly known!
    vintage_start TEXT NOT NULL,         -- Real-time vintage start date (anti-leakage key)
    vintage_end TEXT,                    -- NULL or '9999-12-31' if current
    is_first_release INTEGER NOT NULL DEFAULT 0,
    unit TEXT NOT NULL,
    frequency TEXT NOT NULL,
    source_id TEXT NOT NULL,
    verification_status TEXT NOT NULL DEFAULT 'verified', -- verified | unverified_vintage | missing
    ingested_at TEXT NOT NULL,
    UNIQUE (series_id, reference_period, vintage_start)
);

CREATE INDEX IF NOT EXISTS idx_ind_obs_series_pub
    ON indicator_observations (series_id, publication_date);
CREATE INDEX IF NOT EXISTS idx_ind_obs_group_pub
    ON indicator_observations (indicator_group, publication_date);

CREATE TABLE IF NOT EXISTS indicator_releases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_key TEXT NOT NULL,
    observation_id INTEGER NOT NULL,
    series_id TEXT NOT NULL,
    lead_days INTEGER,                   -- Days published BEFORE event.scheduled_release_date (MUST be > 0)
    captured_at TEXT NOT NULL,
    UNIQUE (event_key, series_id),
    FOREIGN KEY (event_key) REFERENCES economic_events(event_key),
    FOREIGN KEY (observation_id) REFERENCES indicator_observations(id)
);

CREATE TABLE IF NOT EXISTS consensus_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_key TEXT NOT NULL,
    event_title TEXT NOT NULL,
    forecast_raw TEXT,
    forecast_value REAL,
    previous_raw TEXT,
    previous_value REAL,
    actual_raw TEXT,
    actual_value REAL,
    scheduled_release_iso TEXT,
    source_id TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    UNIQUE (event_key, source_id, captured_at)
);

CREATE INDEX IF NOT EXISTS idx_consensus_event
    ON consensus_snapshots (event_key, captured_at);

CREATE TABLE IF NOT EXISTS data_quality_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_type TEXT NOT NULL,            -- missing_value | duplicate | outlier | unit_mismatch | publication_delay | revision | vintage_unavailable | api_failure
    severity TEXT NOT NULL,              -- info | warning | error
    entity_type TEXT NOT NULL,           -- event | indicator | source
    entity_key TEXT NOT NULL,
    message TEXT NOT NULL,
    details_json TEXT,
    logged_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_quality_type_time
    ON data_quality_logs (check_type, logged_at);

-- =====================================================================
-- Forward-compatible tables for Stages 2-5 (Backtesting, Prediction, Market Reaction)
-- Created cleanly now so schema remains stable across all 5 roadmap stages
-- =====================================================================
CREATE TABLE IF NOT EXISTS model_versions (
    model_id TEXT PRIMARY KEY,
    event_category TEXT NOT NULL,
    model_type TEXT NOT NULL,
    feature_set_json TEXT NOT NULL,
    hyperparams_json TEXT,
    train_start TEXT,
    train_end TEXT,
    is_active INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prediction_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    event_key TEXT NOT NULL,
    model_id TEXT NOT NULL,
    predicted_value REAL,
    prediction_low REAL,
    prediction_high REAL,
    prob_above_consensus REAL,
    prob_below_consensus REAL,
    confidence_label TEXT NOT NULL,      -- High | Moderate | Low | Insufficient Data
    data_completeness_pct REAL NOT NULL,
    features_snapshot_json TEXT NOT NULL,
    created_at TEXT NOT NULL,            -- Immutable pre-release timestamp!
    FOREIGN KEY (event_key) REFERENCES economic_events(event_key),
    FOREIGN KEY (model_id) REFERENCES model_versions(model_id)
);

CREATE TABLE IF NOT EXISTS prediction_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id TEXT NOT NULL UNIQUE,
    event_key TEXT NOT NULL,
    actual_first_release REAL,
    prediction_error REAL,
    abs_error REAL,
    consensus_error REAL,
    beat_consensus INTEGER,
    direction_correct INTEGER,
    evaluated_at TEXT NOT NULL,
    FOREIGN KEY (snapshot_id) REFERENCES prediction_snapshots(snapshot_id)
);

CREATE TABLE IF NOT EXISTS backtest_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id TEXT NOT NULL,
    event_category TEXT NOT NULL,
    validation_method TEXT NOT NULL,     -- walk_forward | expanding | rolling
    sample_size INTEGER NOT NULL,
    test_start TEXT NOT NULL,
    test_end TEXT NOT NULL,
    mae REAL,
    rmse REAL,
    mape REAL,
    mean_bias REAL,
    r_squared REAL,
    directional_accuracy REAL,
    baseline_mae REAL,
    beats_baseline INTEGER NOT NULL DEFAULT 0,
    details_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (model_id) REFERENCES model_versions(model_id)
);

CREATE TABLE IF NOT EXISTS historical_market_prices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument TEXT NOT NULL,            -- DXY | XAUUSD | US02Y | US10Y | EURUSD | USDJPY
    timeframe TEXT NOT NULL,             -- 1m | 5m | 15m | 1h | 1d
    bar_timestamp TEXT NOT NULL,
    open_price REAL,
    high_price REAL,
    low_price REAL,
    close_price REAL,
    source_id TEXT NOT NULL,
    UNIQUE (instrument, timeframe, bar_timestamp, source_id)
);
