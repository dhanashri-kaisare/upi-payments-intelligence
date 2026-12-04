"""Tiny warehouse abstraction: the same ETL and SQL run on PostgreSQL (prod / Neon)
and DuckDB (local dev / CI).

URL forms:
    postgresql+psycopg2://user:pass@host:5432/db     (also postgresql:// and postgres://)
    duckdb:///data/upi.duckdb                        (file)  or  duckdb:///:memory:
"""
from __future__ import annotations

import os
from contextlib import contextmanager

import pandas as pd

DEFAULT_URL = "duckdb:///data/upi.duckdb"


def resolve_url(url: str | None = None) -> str:
    return url or os.getenv("DATABASE_URL") or DEFAULT_URL


class _Tx:
    """Handle for statements that run inside one transaction."""

    def __init__(self, dialect: str, conn):
        self.dialect = dialect
        self._conn = conn

    def execute(self, sql: str) -> None:
        if self.dialect == "duckdb":
            self._conn.execute(sql)
        else:
            from sqlalchemy import text
            self._conn.execute(text(sql))

    def df(self, sql: str) -> pd.DataFrame:
        if self.dialect == "duckdb":
            return self._conn.execute(sql).df()
        from sqlalchemy import text
        return pd.read_sql(text(sql), self._conn)

    def write_df(self, table: str, df: pd.DataFrame) -> None:
        """Create-or-replace `table` from a DataFrame (used for staging)."""
        if self.dialect == "duckdb":
            self._conn.register("_stage_df", df)
            try:
                self._conn.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM _stage_df")
            finally:
                self._conn.unregister("_stage_df")
        else:
            df.to_sql(table, self._conn, if_exists="replace", index=False)

    def append_df(self, table: str, df: pd.DataFrame) -> None:
        if df.empty:
            return
        if self.dialect == "duckdb":
            cols = ", ".join(df.columns)
            self._conn.register("_append_df", df)
            try:
                self._conn.execute(f"INSERT INTO {table} ({cols}) SELECT {cols} FROM _append_df")
            finally:
                self._conn.unregister("_append_df")
        else:
            df.to_sql(table, self._conn, if_exists="append", index=False)


class Warehouse:
    def __init__(self, url: str | None = None):
        self.url = resolve_url(url)
        if self.url.startswith("duckdb:///"):
            import duckdb
            self.dialect = "duckdb"
            path = self.url[len("duckdb:///"):]
            if path != ":memory:":
                os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            self._con = duckdb.connect(path)
        else:
            from sqlalchemy import create_engine
            self.dialect = "postgres"
            url = self.url.replace("postgres://", "postgresql://", 1)
            self._engine = create_engine(url, pool_pre_ping=True)

    @contextmanager
    def transaction(self):
        if self.dialect == "duckdb":
            self._con.execute("BEGIN TRANSACTION")
            try:
                yield _Tx("duckdb", self._con)
                self._con.execute("COMMIT")
            except Exception:
                self._con.execute("ROLLBACK")
                raise
        else:
            with self._engine.begin() as conn:
                yield _Tx("postgres", conn)

    def query(self, sql: str) -> pd.DataFrame:
        with self.transaction() as tx:
            return tx.df(sql)

    def query_readonly(self, sql: str, timeout_ms: int = 3000) -> pd.DataFrame:
        """Run an already-validated SELECT with defence in depth.

        PostgreSQL: READ ONLY transaction + statement_timeout (use a role that only has
        SELECT on the analytics tables for the real guarantee).
        DuckDB (local/CI only): relies on the SQL guard.
        """
        if self.dialect == "duckdb":
            return self._con.cursor().execute(sql).df()
        from sqlalchemy import text
        with self._engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))
            df = pd.read_sql(text(sql), conn)
            conn.rollback()
            return df

    def close(self) -> None:
        if self.dialect == "duckdb":
            self._con.close()
        else:
            self._engine.dispose()
