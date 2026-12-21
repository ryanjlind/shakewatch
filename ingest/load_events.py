"""Load the USGS earthquake event catalog into DuckDB / MotherDuck.

Pulls the FDSN event query endpoint in two formats and stores each in its own
table, with values kept as USGS returns them:

  events_csv      every CSV column, as VARCHAR (the text USGS sent)
  events_geojson  every GeoJSON property plus id and geometry coordinates,
                  typed per the JSON value (time/updated stay epoch ms)

Rows are keyed on event id; a revised event overwrites its existing row.

Usage:
  python ingest/load_events.py backfill [--years 10] [--db md:shakewatch]
  python ingest/load_events.py daily [--db md:shakewatch]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone

import duckdb
import requests
from dotenv import load_dotenv

BASE_URL = "https://earthquake.usgs.gov/fdsnws/event/1"
MAX_PER_REQUEST = 20000  # USGS rejects searches matching more than this
MIN_WINDOW = timedelta(minutes=1)

CSV_COLUMNS = [
    "time", "latitude", "longitude", "depth", "mag", "magType", "nst", "gap",
    "dmin", "rms", "net", "id", "updated", "place", "type", "horizontalError",
    "depthError", "magError", "magNst", "status", "locationSource", "magSource",
]

GEOJSON_COLUMNS = {
    "id": "VARCHAR",
    "longitude": "DOUBLE",
    "latitude": "DOUBLE",
    "depth": "DOUBLE",
    "mag": "DOUBLE",
    "place": "VARCHAR",
    "time": "BIGINT",
    "updated": "BIGINT",
    "tz": "INTEGER",
    "url": "VARCHAR",
    "detail": "VARCHAR",
    "felt": "INTEGER",
    "cdi": "DOUBLE",
    "mmi": "DOUBLE",
    "alert": "VARCHAR",
    "status": "VARCHAR",
    "tsunami": "INTEGER",
    "sig": "INTEGER",
    "net": "VARCHAR",
    "code": "VARCHAR",
    "ids": "VARCHAR",
    "sources": "VARCHAR",
    "types": "VARCHAR",
    "nst": "INTEGER",
    "dmin": "DOUBLE",
    "rms": "DOUBLE",
    "gap": "DOUBLE",
    "magType": "VARCHAR",
    "type": "VARCHAR",
    "title": "VARCHAR",
}

log = logging.getLogger("load_events")
session = requests.Session()


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]


def get(path: str, params: dict) -> requests.Response:
    for attempt in range(6):
        try:
            resp = session.get(f"{BASE_URL}/{path}", params=params, timeout=300)
        except requests.RequestException as exc:
            err = str(exc)
        else:
            if resp.status_code == 200:
                return resp
            if resp.status_code == 204:  # no events matched
                return resp
            if resp.status_code < 500 and resp.status_code != 429:
                raise RuntimeError(f"{resp.status_code} for {resp.url}: {resp.text[:500]}")
            err = f"HTTP {resp.status_code}"
        wait = 2 ** attempt
        log.warning("%s on %s %s, retrying in %ss", err, path, params, wait)
        time.sleep(wait)
    raise RuntimeError(f"giving up on {path} {params}")


def count(params: dict) -> int:
    resp = get("count", params)
    return int(resp.text.strip()) if resp.status_code == 200 else 0


def windows(start: datetime, end: datetime, extra: dict):
    """Yield (start, end) windows covering [start, end) that each match at most MAX_PER_REQUEST events."""
    params = {"starttime": iso(start), "endtime": iso(end), **extra}
    n = count(params)
    if n == 0:
        return
    if n <= MAX_PER_REQUEST or end - start <= MIN_WINDOW:
        yield start, end, n
        return
    mid = start + (end - start) / 2
    yield from windows(start, mid, extra)
    yield from windows(mid, end, extra)


def fetch(fmt: str, start: datetime, end: datetime, extra: dict) -> requests.Response:
    params = {"format": fmt, "starttime": iso(start), "endtime": iso(end), "orderby": "time-asc", **extra}
    return get("query", params)


def ensure_tables(con: duckdb.DuckDBPyConnection) -> None:
    csv_cols = ", ".join(f"{q(c)} VARCHAR" for c in CSV_COLUMNS)
    con.execute(f"CREATE TABLE IF NOT EXISTS events_csv ({csv_cols}, PRIMARY KEY (id))")
    geo_cols = ", ".join(f"{q(c)} {t}" for c, t in GEOJSON_COLUMNS.items())
    con.execute(f"CREATE TABLE IF NOT EXISTS events_geojson ({geo_cols}, PRIMARY KEY (id))")


def load_csv(con, body: bytes, tmpdir: str) -> int:
    path = os.path.join(tmpdir, "batch.csv")
    with open(path, "wb") as f:
        f.write(body)
    header = body.split(b"\n", 1)[0].decode().strip().split(",")
    if header != CSV_COLUMNS:
        raise RuntimeError(f"USGS CSV header changed: {header}")
    cols = ", ".join(q(c) for c in CSV_COLUMNS)
    types = "{" + ", ".join(f"'{c}': 'VARCHAR'" for c in CSV_COLUMNS) + "}"
    con.execute(
        f"INSERT OR REPLACE INTO events_csv ({cols}) "
        f"SELECT {cols} FROM read_csv(?, header=true, columns={types}, quote='\"', escape='\"')",
        [path],
    )
    return con.execute("SELECT count(*) FROM read_csv(?, header=true, all_varchar=true)", [path]).fetchone()[0]


def load_geojson(con, body: bytes, tmpdir: str) -> int:
    features = json.loads(body)["features"]
    path = os.path.join(tmpdir, "batch.ndjson")
    expected = set(GEOJSON_COLUMNS) - {"id", "longitude", "latitude", "depth"}
    with open(path, "w") as f:
        for feat in features:
            props = feat["properties"]
            unknown = set(props) - expected
            if unknown:
                raise RuntimeError(f"USGS GeoJSON has new properties {sorted(unknown)} on {feat['id']}")
            lon, lat, depth = (feat.get("geometry") or {}).get("coordinates") or (None, None, None)
            row = {**props, "id": feat["id"], "longitude": lon, "latitude": lat, "depth": depth}
            f.write(json.dumps(row) + "\n")
    if not features:
        return 0
    cols = ", ".join(q(c) for c in GEOJSON_COLUMNS)
    types = "{" + ", ".join(f"'{c}': '{t}'" for c, t in GEOJSON_COLUMNS.items()) + "}"
    con.execute(
        f"INSERT OR REPLACE INTO events_geojson ({cols}) "
        f"SELECT {cols} FROM read_json(?, format='newline_delimited', columns={types})",
        [path],
    )
    return len(features)


LOADERS = {"csv": load_csv, "geojson": load_geojson}


def load_range(con, fmt: str, start: datetime, end: datetime, extra: dict, tmpdir: str) -> int:
    total = 0
    for w_start, w_end, n in windows(start, end, extra):
        resp = fetch(fmt, w_start, w_end, extra)
        if resp.status_code == 204:
            continue
        loaded = LOADERS[fmt](con, resp.content, tmpdir)
        log.info("%s %s..%s: expected %d, loaded %d", fmt, iso(w_start), iso(w_end), n, loaded)
        total += loaded
    return total


def month_starts(start: datetime, end: datetime):
    cur = start
    while cur < end:
        nxt = (cur.replace(day=1) + timedelta(days=32)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        yield cur, min(nxt, end)
        cur = nxt


def backfill(con, years: int, tmpdir: str, rows: dict) -> None:
    end = datetime.now(timezone.utc)
    start = end.replace(year=end.year - years)
    for fmt in LOADERS:
        total = 0
        for m_start, m_end in month_starts(start, end):
            total += load_range(con, fmt, m_start, m_end, {}, tmpdir)
        rows[fmt] = total
        log.info("%s backfill done: %d events", fmt, total)


def daily(con, tmpdir: str, rows: dict) -> None:
    end = datetime.now(timezone.utc) + timedelta(days=1)
    bounds = {
        "csv": "SELECT min(time), max(updated) FROM events_csv",
        "geojson": "SELECT epoch_ms(min(time)), epoch_ms(max(updated)) FROM events_geojson",
    }
    for fmt, sql in bounds.items():
        min_time, max_updated = con.execute(sql).fetchone()
        if min_time is None:
            raise RuntimeError(f"events_{fmt} is empty; run backfill first")
        if isinstance(min_time, str):
            min_time = datetime.fromisoformat(min_time)
            max_updated = datetime.fromisoformat(max_updated)
        min_time = min_time.replace(tzinfo=timezone.utc) if min_time.tzinfo is None else min_time
        max_updated = max_updated.replace(tzinfo=timezone.utc) if max_updated.tzinfo is None else max_updated
        # starttime must be explicit: USGS defaults it to 30 days ago, which would miss older revisions.
        total = load_range(con, fmt, min_time, end, {"updatedafter": iso(max_updated)}, tmpdir)
        rows[fmt] = total
        log.info("%s daily done: %d events updated after %s", fmt, total, iso(max_updated))


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=["backfill", "daily"])
    parser.add_argument("--years", type=int, default=10)
    parser.add_argument("--db", default=os.environ.get("SHAKEWATCH_DB", "md:shakewatch"))
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.db.startswith("md:"):
        name = args.db[3:]
        con = duckdb.connect("md:")
        con.execute(f"CREATE DATABASE IF NOT EXISTS {q(name)}")
        con.execute(f"USE {q(name)}")
    else:
        con = duckdb.connect(args.db)
    ensure_tables(con)
    started = datetime.now(timezone.utc)
    rows: dict[str, int] = {}
    error = None
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            if args.mode == "backfill":
                backfill(con, args.years, tmpdir, rows)
            else:
                daily(con, tmpdir, rows)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        record_run(con, args.mode, started, rows, error)
    return 0


def record_run(con, mode: str, started: datetime, rows: dict, error: str | None) -> None:
    """One row per loader run in load_runs. Runs that fail before connecting can't write here;
    the /admin page gets those from the GitHub Actions API."""
    try:
        con.execute("""
            CREATE TABLE IF NOT EXISTS load_runs (
                run_id VARCHAR, mode VARCHAR, started_at TIMESTAMP, finished_at TIMESTAMP,
                status VARCHAR, error VARCHAR, rows_csv BIGINT, rows_geojson BIGINT)
        """)
        run_id = os.environ.get("GITHUB_RUN_ID") or f"local-{uuid.uuid4()}"
        con.execute(
            "INSERT INTO load_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [run_id, mode, started.replace(tzinfo=None), datetime.now(timezone.utc).replace(tzinfo=None),
             "failure" if error else "success", error, rows.get("csv"), rows.get("geojson")],
        )
    except Exception:  # never mask the load's own outcome
        log.exception("could not record run in load_runs")


def run() -> int:
    try:
        return main()
    except Exception as exc:
        if os.environ.get("GITHUB_ACTIONS"):
            # An ::error:: line becomes a check-run annotation, which /admin shows for failed runs.
            msg = f"{type(exc).__name__}: {exc}".replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::error title=Daily load failed::{msg}", flush=True)
        raise


if __name__ == "__main__":
    sys.exit(run())
