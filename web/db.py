"""One shared DuckDB / MotherDuck connection; each request gets its own cursor."""

from __future__ import annotations

import os
import threading

import duckdb

_lock = threading.Lock()
_con: duckdb.DuckDBPyConnection | None = None


def cursor() -> duckdb.DuckDBPyConnection:
    global _con
    with _lock:
        if _con is None:
            _con = duckdb.connect(os.getenv("SHAKEWATCH_DB", "md:shakewatch"))
        return _con.cursor()
