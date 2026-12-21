"""Page and JSON endpoints.

The two tables are queried independently and never joined:
  events_geojson  points, depth, magnitude and impact fields (felt, mmi, PAGER alert, tsunami)
  events_csv      location uncertainty (horizontalError, depthError), which GeoJSON doesn't carry
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from flask import Blueprint, abort, jsonify, render_template, request

from web import quality, runs as run_status
from web.db import cursor

bp = Blueprint("main", __name__)

WINDOWS = {"1d": 1, "7d": 7, "30d": 30, "365d": 365, "3650d": 3650}
MAX_ROWS = 250_000


def _filters() -> tuple[datetime, float | None]:
    window = request.args.get("window", "30d")
    if window not in WINDOWS:
        abort(400, f"window must be one of {sorted(WINDOWS)}")
    min_mag = request.args.get("minmag")
    try:
        min_mag = float(min_mag) if min_mag not in (None, "") else None
    except ValueError:
        abort(400, "minmag must be a number")
    return datetime.now(timezone.utc) - timedelta(days=WINDOWS[window]), min_mag


@bp.get("/")
def index():
    return render_template("index.html")


@bp.get("/api/events")
def events():
    since, min_mag = _filters()
    rows = cursor().execute(
        """
        SELECT id, longitude, latitude, depth, mag, type, alert, tsunami
        FROM events_geojson
        WHERE time >= ? AND longitude IS NOT NULL AND latitude IS NOT NULL
          AND (? IS NULL OR mag >= ?)
        ORDER BY mag DESC NULLS LAST
        LIMIT ?
        """,
        [int(since.timestamp() * 1000), min_mag, min_mag, MAX_ROWS + 1],
    ).fetchall()
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]
    # Columnar to keep the payload small; draw order is smallest first so big events sit on top.
    rows.reverse()
    cols = ["id", "lon", "lat", "depth", "mag", "type", "alert", "tsunami"]
    return jsonify({"truncated": truncated, **{c: [r[i] for r in rows] for i, c in enumerate(cols)}})


@bp.get("/api/uncertainty")
def uncertainty():
    since, min_mag = _filters()
    # CSV values are stored as the text USGS sent; time is ISO-8601 UTC so it compares lexically.
    rows = cursor().execute(
        """
        SELECT lon, lat, h_err FROM (
            SELECT TRY_CAST(NULLIF(longitude, '') AS DOUBLE) AS lon,
                   TRY_CAST(NULLIF(latitude, '') AS DOUBLE) AS lat,
                   TRY_CAST(NULLIF(horizontalError, '') AS DOUBLE) AS h_err,
                   TRY_CAST(NULLIF(mag, '') AS DOUBLE) AS m
            FROM events_csv
            WHERE time >= ?
        )
        WHERE lon IS NOT NULL AND lat IS NOT NULL AND h_err > 0
          AND (? IS NULL OR m >= ?)
        ORDER BY h_err DESC
        LIMIT ?
        """,
        [since.strftime("%Y-%m-%dT%H:%M:%S.000Z"), min_mag, min_mag, MAX_ROWS],
    ).fetchall()
    return jsonify({c: [r[i] for r in rows] for i, c in enumerate(["lon", "lat", "h_err_km"])})


@bp.get("/api/summary")
def summary():
    since, min_mag = _filters()
    geo = cursor().execute(
        """
        SELECT count(*),
               count(*) FILTER (WHERE felt > 0),
               count(*) FILTER (WHERE alert IS NOT NULL),
               count(*) FILTER (WHERE tsunami = 1),
               arg_max(id, mag), max(mag)
        FROM events_geojson
        WHERE time >= ? AND (? IS NULL OR mag >= ?)
        """,
        [int(since.timestamp() * 1000), min_mag, min_mag],
    ).fetchone()
    csv = cursor().execute(
        """
        SELECT count(*) FILTER (WHERE h_err IS NULL), count(*) FILTER (WHERE h_err >= 10),
               median(h_err)
        FROM (
            SELECT TRY_CAST(NULLIF(horizontalError, '') AS DOUBLE) AS h_err,
                   TRY_CAST(NULLIF(mag, '') AS DOUBLE) AS m
            FROM events_csv WHERE time >= ?
        ) WHERE (? IS NULL OR m >= ?)
        """,
        [since.strftime("%Y-%m-%dT%H:%M:%S.000Z"), min_mag, min_mag],
    ).fetchone()
    return jsonify({
        "events": geo[0], "felt": geo[1], "alerts": geo[2], "tsunami": geo[3],
        "largest_id": geo[4], "largest_mag": geo[5],
        "no_h_err": csv[0], "h_err_10km": csv[1], "median_h_err_km": csv[2],
    })


@bp.get("/api/event/<event_id>")
def event(event_id: str):
    cur = cursor()
    row = cur.execute("SELECT * FROM events_geojson WHERE id = ?", [event_id]).fetchone()
    if row is None:
        abort(404)
    return jsonify(dict(zip([d[0] for d in cur.description], row)))


ADMIN_WINDOWS = {**WINDOWS, "all": None}


@bp.get("/admin")
def admin():
    return render_template("admin.html")


@bp.get("/api/admin/runs")
def admin_runs():
    return jsonify(run_status.runs(cursor()))


@bp.get("/api/admin/<section>")
def admin_section(section: str):
    if section not in quality.SECTIONS:
        abort(404)
    window = request.args.get("window", "30d")
    if window not in ADMIN_WINDOWS:
        abort(400, f"window must be one of {sorted(ADMIN_WINDOWS)}")
    days = ADMIN_WINDOWS[window]
    since = None if days is None else (datetime.now(timezone.utc) - timedelta(days=days)).replace(tzinfo=None)
    return jsonify(quality.SECTIONS[section](cursor(), since))
