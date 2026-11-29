import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent.parent
MIGRATION_FILE = BASE_DIR / "migrations" / "001_historical_schema.sql"


def _resolve_sqlite_path(explicit_path: Optional[str] = None) -> Path:
    if explicit_path:
        p = Path(explicit_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    if os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        return Path("/tmp/macropulse_history.db")
    data_dir = BASE_DIR / "data"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        return data_dir / "macropulse_history.db"
    except OSError:
        return Path("/tmp/macropulse_history.db")


def _adapt_sql_for_postgres(sql: str) -> str:
    pg_sql = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
    return pg_sql


class HistoricalDB:
    """
    Unified persistence layer for MacroPulse Historical Event Database.
    - Uses PostgreSQL when DATABASE_URL is configured and psycopg/psycopg2 is installed.
    - Falls back cleanly to SQLite (local data/macropulse_history.db or /tmp on Vercel)
      so existing features never break when DATABASE_URL is not configured.
    """

    def __init__(self, db_path: Optional[str] = None, database_url: Optional[str] = None):
        self.database_url = (database_url if database_url is not None else os.getenv("DATABASE_URL", "")).strip()
        self.backend = "sqlite"
        self.persistence_mode = "local_sqlite"
        self.sqlite_path: Optional[Path] = None
        self._pg_driver = None
        self._initialized = False

        if self.database_url.startswith(("postgres://", "postgresql://")) and not db_path:
            try:
                import psycopg  # type: ignore
                self._pg_driver = ("psycopg", psycopg)
                self.backend = "postgres"
                self.persistence_mode = "postgres"
            except ImportError:
                try:
                    import psycopg2  # type: ignore
                    self._pg_driver = ("psycopg2", psycopg2)
                    self.backend = "postgres"
                    self.persistence_mode = "postgres"
                except ImportError:
                    # Graceful fallback to SQLite if Postgres driver not installed
                    self.backend = "sqlite"

        if self.backend == "sqlite":
            self.sqlite_path = _resolve_sqlite_path(db_path)
            if str(self.sqlite_path).startswith("/tmp"):
                self.persistence_mode = "ephemeral_tmp_sqlite"
            else:
                self.persistence_mode = "local_sqlite"

    def get_info(self) -> Dict[str, Any]:
        return {
            "backend": self.backend,
            "persistence_mode": self.persistence_mode,
            "persistent_in_vercel": self.backend == "postgres",
            "location": "DATABASE_URL (PostgreSQL)" if self.backend == "postgres" else str(self.sqlite_path),
            "note": (
                "Database PostgreSQL persisten aktif."
                if self.backend == "postgres"
                else (
                    "Mode SQLite ephemeral (/tmp) pada Vercel. Konfigurasikan DATABASE_URL (PostgreSQL) "
                    "agar data historis persisten antar serverless cold start."
                    if self.persistence_mode == "ephemeral_tmp_sqlite"
                    else "Mode SQLite lokal persisten aktif."
                )
            ),
        }

    def _translate_query(self, sql: str) -> str:
        if self.backend == "postgres":
            return sql.replace("?", "%s")
        return sql

    @contextmanager
    def connect(self):
        if self.backend == "postgres" and self._pg_driver:
            driver_name, mod = self._pg_driver
            conn = mod.connect(self.database_url)
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        else:
            assert self.sqlite_path is not None
            conn = sqlite3.connect(str(self.sqlite_path), timeout=15.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def init_schema(self) -> None:
        if self._initialized:
            return
        if not MIGRATION_FILE.exists():
            raise FileNotFoundError(f"Migration file not found: {MIGRATION_FILE}")
        raw_sql = MIGRATION_FILE.read_text(encoding="utf-8")

        with self.connect() as conn:
            if self.backend == "postgres":
                pg_sql = _adapt_sql_for_postgres(raw_sql)
                cur = conn.cursor()
                for stmt in [s.strip() for s in pg_sql.split(";") if s.strip()]:
                    cur.execute(stmt)
                cur.close()
            else:
                conn.executescript(raw_sql)
        self._initialized = True

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        self.init_schema()
        q = self._translate_query(sql)
        with self.connect() as conn:
            cur = conn.cursor()
            cur.execute(q, params)
            rc = cur.rowcount
            cur.close()
            return rc

    def execute_many(self, sql: str, params_list: Sequence[Sequence[Any]]) -> int:
        if not params_list:
            return 0
        self.init_schema()
        q = self._translate_query(sql)
        with self.connect() as conn:
            cur = conn.cursor()
            cur.executemany(q, params_list)
            rc = cur.rowcount
            cur.close()
            return rc

    def query_all(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        self.init_schema()
        q = self._translate_query(sql)
        with self.connect() as conn:
            cur = conn.cursor()
            cur.execute(q, params)
            cols = [desc[0] for desc in cur.description] if cur.description else []
            rows = cur.fetchall()
            cur.close()
            return [dict(zip(cols, row)) for row in rows]

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        rows = self.query_all(sql, params)
        return rows[0] if rows else None


_DEFAULT_DB: Optional[HistoricalDB] = None


def get_historical_db() -> HistoricalDB:
    global _DEFAULT_DB
    if _DEFAULT_DB is None:
        _DEFAULT_DB = HistoricalDB()
        _DEFAULT_DB.init_schema()
    return _DEFAULT_DB
