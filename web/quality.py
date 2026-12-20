"""Data quality checks for the /admin dashboard.

Each section function returns {"checks": [...], ...extra panels}. A check is:
  id, title, detail   what it tests
  severity            fail | warn | info: the status shown when count > 0
  count, total        rows flagged out of rows examined
  breakdown           optional [[label, n, ...], ...] with breakdown_cols
  samples             optional {"columns": [...], "rows": [...]} (at most SAMPLE_ROWS)

events_csv holds USGS text, so it is cast here with TRY_CAST; events_geojson is typed,
with time/updated in epoch ms. The tables are stored separately and only joined on id
at query time, for the cross-source checks.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import requests

SAMPLE_ROWS = 25
USGS_COUNT_URL = "https://earthquake.usgs.gov/fdsnws/event/1/count"

# Thresholds; all are starting points to tune.
RANGES = {  # field: (min, max), inclusive
    "lat": (-90, 90),
    "lon": (-180, 180),
    "depth": (-10, 800),  # km; negative = above sea level
    "mag": (-2, 10),
}
NEW_VALUE_DAYS = 30  # an enum value first seen this recently is "new"
FLOAT_TOLERANCE = 1e-9  # CSV rounds to 12 decimals; anything past this is a real difference
GAP_MAX = 180  # degrees of azimuthal gap
NST_MIN = 4  # stations
RMS_MAX = 1.0  # seconds
FIXED_DEPTHS = (0, 5, 10, 33)  # km values networks fix depth to
STALE_AUTOMATIC_DAYS = 7
VOLUME_BASELINE_DAYS = 28
VOLUME_SIGMA = 3
VOLUME_MIN_DAYS = 90  # the volume chart always covers at least this much history
MC_MIN_EVENTS = 50  # per (network, month) cell

CSV_NUMERIC = ["latitude", "longitude", "depth", "mag", "nst", "gap", "dmin", "rms",
               "horizontalError", "depthError", "magError", "magNst"]
CSV_TIMES = ["time", "updated"]
ENUM_COLUMNS = ["magType", "type", "status", "net"]


def _num(col: str) -> str:
    return f'TRY_CAST(NULLIF(TRIM("{col}"), \'\') AS DOUBLE)'


def _csv_typed(since: datetime | None) -> str:
    where = f"WHERE time >= '{since:%Y-%m-%dT%H:%M:%S.000Z}'" if since else ""
    return f"""
        SELECT id, net, magType, type, status, place, time AS time_raw, updated AS updated_raw,
               TRY_CAST(NULLIF(time, '') AS TIMESTAMP) AS t,
               TRY_CAST(NULLIF(updated, '') AS TIMESTAMP) AS u,
               {_num('latitude')} AS lat, {_num('longitude')} AS lon, {_num('depth')} AS depth,
               {_num('mag')} AS mag, {_num('nst')} AS nst, {_num('gap')} AS gap,
               {_num('dmin')} AS dmin, {_num('rms')} AS rms,
               {_num('horizontalError')} AS h_err, {_num('depthError')} AS d_err,
               {_num('magError')} AS m_err, {_num('magNst')} AS mag_nst
        FROM events_csv {where}
    """


def _geo_typed(since: datetime | None) -> str:
    where = f"WHERE time >= {int(since.timestamp() * 1000)}" if since else ""
    return f"""
        SELECT id, net, magType, type, status, place,
               make_timestamp(time * 1000) AS t, make_timestamp(updated * 1000) AS u,
               latitude AS lat, longitude AS lon, depth, mag, nst, gap, dmin, rms
        FROM events_geojson {where}
    """


SOURCES = {"csv": _csv_typed, "geojson": _geo_typed}


def _rows(cur, sql: str, params=None) -> tuple[list[str], list[list]]:
    res = cur.execute(sql, params or [])
    cols = [d[0] for d in res.description]
    return cols, [[_json(v) for v in r] for r in res.fetchall()]


def _json(v):
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return v


def _samples(cur, sql: str) -> dict:
    cols, rows = _rows(cur, f"{sql} LIMIT {SAMPLE_ROWS}")
    return {"columns": cols, "rows": rows}


# What to do when a check flags rows. The action decides the status a non-zero count gets.
ACTIONS = {
    "investigate": ("fail", ["missing", "range", "unparseable", "future", "updated_before",
                             "only_csv", "only_geojson", "field_diff"]),
    "pipeline": ("warn", ["freshness", "revision_skew", "reconcile"]),
    "tune": ("info", ["poor_geometry", "stale_automatic", "volume"]),
    "review": ("info", ["new_enum_values", "fixed_depth", "no_error"]),
}
ACTION_OF = {base: action for action, (_, bases) in ACTIONS.items() for base in bases}


def _thresholds() -> dict:
    return {
        "range": ", ".join(f"{f} {lo}..{hi}" for f, (lo, hi) in RANGES.items()),
        "field_diff": f"numeric tolerance {FLOAT_TOLERANCE}",
        "poor_geometry": f"gap > {GAP_MAX}\u00b0 \u00b7 nst < {NST_MIN} \u00b7 rms > {RMS_MAX} s",
        "stale_automatic": f"automatic > {STALE_AUTOMATIC_DAYS} days",
        "volume": f"> {VOLUME_SIGMA}\u03c3 from {VOLUME_BASELINE_DAYS}-day mean",
        "new_enum_values": f"first seen < {NEW_VALUE_DAYS} days ago",
        "fixed_depth": "depth in " + ", ".join(map(str, FIXED_DEPTHS)) + " km or depthError 0",
    }


def _check(id_, title, detail, severity, count, total, **extra) -> dict:
    base = id_.removesuffix("_csv").removesuffix("_geojson") if id_ not in ("only_csv", "only_geojson") else id_
    action = ACTION_OF[base]
    return {"id": id_, "title": title, "detail": detail, "action": action, "severity": ACTIONS[action][0],
            "threshold": _thresholds().get(base), "count": int(count or 0), "total": int(total or 0), **extra}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


STEPS = {"hour": timedelta(hours=1), "day": timedelta(days=1), "week": timedelta(weeks=1)}


def _step(since: datetime | None) -> str:
    if since is None or (_now() - since).days > 400:
        return "week"
    return "hour" if (_now() - since).days <= 7 else "day"


def _floor(dt: datetime, step: str) -> datetime:
    dt = dt.replace(minute=0, second=0, microsecond=0)
    if step != "hour":
        dt = dt.replace(hour=0)
    if step == "week":
        dt -= timedelta(days=dt.weekday())  # matches date_trunc('week'): Monday
    return dt


def _trace(cur, flagged_sql: str, since: datetime | None) -> dict:
    """Flagged rows per time bucket over the window. flagged_sql selects one column, t."""
    step = _step(since)
    rows = dict(cur.execute(
        f"SELECT date_trunc('{step}', t), count(*) FROM ({flagged_sql}) WHERE t IS NOT NULL GROUP BY 1"
    ).fetchall())
    end = _floor(_now(), step)
    start = _floor(since, step) if since else min(rows, default=end)
    counts, cur_b = [], start
    while cur_b <= end:
        counts.append(int(rows.get(cur_b, 0)))
        cur_b += STEPS[step]
    return {"start": _json(start), "step": step, "counts": counts}


# ---------------------------------------------------------------- errors

def errors(cur, since: datetime | None) -> dict:
    checks = []
    now = _now()
    for src, typed in SOURCES.items():
        base = typed(since)
        total = cur.execute(f"SELECT count(*) FROM ({base})").fetchone()[0]

        # Missing required fields. For CSV, "missing" is empty text; unparseable text is its own check.
        if src == "csv":
            missing = {f: f"NULLIF(TRIM(\"{c}\"), '') IS NULL" for f, c in
                       [("time", "time"), ("latitude", "latitude"), ("longitude", "longitude"), ("mag", "mag")]}
            raw = f"SELECT * FROM events_csv" + (f" WHERE time >= '{since:%Y-%m-%dT%H:%M:%S.000Z}'" if since else "")
        else:
            missing = {"time": "time IS NULL", "latitude": "latitude IS NULL",
                       "longitude": "longitude IS NULL", "mag": "mag IS NULL"}
            raw = "SELECT * FROM events_geojson" + (f" WHERE time >= {int(since.timestamp() * 1000)}" if since else "")
        t_raw = "TRY_CAST(NULLIF(time, '') AS TIMESTAMP)" if src == "csv" else "make_timestamp(time * 1000)"
        any_missing = " OR ".join(missing.values())
        per_field = ", ".join(f"count(*) FILTER (WHERE {cond})" for cond in missing.values())
        counts = cur.execute(f"SELECT count(*) FILTER (WHERE {any_missing}), {per_field} FROM ({raw})").fetchone()
        checks.append(_check(
            f"missing_{src}", f"Missing required fields ({src})",
            "time, latitude, longitude or mag is null/empty.", "fail", counts[0], total,
            breakdown_cols=["field", "rows"], breakdown=[[f, n] for f, n in zip(missing, counts[1:])],
            samples=_samples(cur, f"SELECT id, net, type, status, time, latitude, longitude, mag FROM ({raw}) WHERE {any_missing}"),
            trace=_trace(cur, f"SELECT {t_raw} AS t FROM ({raw}) WHERE {any_missing}", since),
        ))

        # Out-of-range values.
        conds = {f: f"{f} NOT BETWEEN {lo} AND {hi}" for f, (lo, hi) in RANGES.items()}
        any_bad = " OR ".join(conds.values())
        per_field = ", ".join(f"count(*) FILTER (WHERE {c})" for c in conds.values())
        counts = cur.execute(f"SELECT count(*) FILTER (WHERE {any_bad}), {per_field} FROM ({base})").fetchone()
        checks.append(_check(
            f"range_{src}", f"Out-of-range values ({src})",
            "; ".join(f"{f} outside [{lo}, {hi}]" for f, (lo, hi) in RANGES.items()) + ".",
            "fail", counts[0], total,
            breakdown_cols=["field", "rows"], breakdown=[[f, n] for f, n in zip(conds, counts[1:])],
            samples=_samples(cur, f"SELECT id, net, type, t AS time, lat, lon, depth, mag FROM ({base}) WHERE {any_bad}"),
            trace=_trace(cur, f"SELECT t FROM ({base}) WHERE {any_bad}", since),
        ))

        # Future-dated events and updated < time.
        cnt = cur.execute(f"SELECT count(*) FROM ({base}) WHERE t > ?", [now]).fetchone()[0]
        checks.append(_check(
            f"future_{src}", f"Event time in the future ({src})", "time is later than now.", "fail", cnt, total,
            samples=_samples(cur, f"SELECT id, net, t AS time, u AS updated FROM ({base}) WHERE t > TIMESTAMP '{now}'"),
            trace=_trace(cur, f"SELECT u AS t FROM ({base}) WHERE t > TIMESTAMP '{now}'", since),
        ))
        cnt = cur.execute(f"SELECT count(*) FROM ({base}) WHERE u < t").fetchone()[0]
        checks.append(_check(
            f"updated_before_{src}", f"Updated before event time ({src})", "updated is earlier than time.",
            "fail", cnt, total,
            samples=_samples(cur, f"SELECT id, net, t AS time, u AS updated FROM ({base}) WHERE u < t"),
            trace=_trace(cur, f"SELECT t FROM ({base}) WHERE u < t", since),
        ))

    # Unparseable CSV text.
    raw = "SELECT * FROM events_csv" + (f" WHERE time >= '{since:%Y-%m-%dT%H:%M:%S.000Z}'" if since else "")
    conds = {c: f"NULLIF(TRIM(\"{c}\"), '') IS NOT NULL AND {_num(c)} IS NULL" for c in CSV_NUMERIC}
    conds |= {c: f"NULLIF(\"{c}\", '') IS NOT NULL AND TRY_CAST(\"{c}\" AS TIMESTAMP) IS NULL" for c in CSV_TIMES}
    any_bad = " OR ".join(f"({c})" for c in conds.values())
    per_field = ", ".join(f"count(*) FILTER (WHERE {c})" for c in conds.values())
    counts = cur.execute(f"SELECT count(*), count(*) FILTER (WHERE {any_bad}), {per_field} FROM ({raw})").fetchone()
    checks.append(_check(
        "unparseable_csv", "Unparseable CSV values",
        "Non-empty CSV text that does not parse as a number (numeric columns) or timestamp (time, updated).",
        "fail", counts[1], counts[0],
        breakdown_cols=["column", "rows"], breakdown=[[c, n] for c, n in zip(conds, counts[2:]) if n],
        samples=_samples(cur, f"SELECT id, {', '.join(chr(34) + c + chr(34) for c in conds)} FROM ({raw}) WHERE {any_bad}"),
        trace=_trace(cur, f"SELECT TRY_CAST(NULLIF(time, '') AS TIMESTAMP) AS t FROM ({raw}) WHERE {any_bad}", since),
    ))

    # Enum values first seen recently, across all history (ignores the window).
    cutoff = now - timedelta(days=NEW_VALUE_DAYS)
    parts = []
    for src, typed in SOURCES.items():
        for col in ENUM_COLUMNS:
            parts.append(f"SELECT '{src}' AS source, '{col}' AS column_name, {col} AS value, "
                         f"min(t) AS first_seen, count(*) AS events FROM ({typed(None)}) GROUP BY {col}")
    new_sql = f"SELECT * FROM ({' UNION ALL '.join(parts)}) WHERE first_seen >= TIMESTAMP '{cutoff}' ORDER BY first_seen DESC"
    cols, rows = _rows(cur, new_sql)
    checks.append(_check(
        "new_enum_values", f"New categorical values (first seen in last {NEW_VALUE_DAYS} days)",
        f"Values of {', '.join(ENUM_COLUMNS)} whose earliest event is within the last {NEW_VALUE_DAYS} days. "
        "Uses all history, not the selected window.",
        "warn", len(rows), None, samples={"columns": cols, "rows": rows[:SAMPLE_ROWS]},
        trace=_trace(cur, f"SELECT first_seen AS t FROM ({new_sql})", since),
    ))
    return {"checks": checks}


# ---------------------------------------------------------------- mismatches

# field: (csv expression, geojson expression, numeric?)
SHARED_FIELDS = {
    "time": ("c.t", "g.t", False),
    "updated": ("c.u", "g.u", False),
    "latitude": ("c.lat", "g.lat", True),
    "longitude": ("c.lon", "g.lon", True),
    "depth": ("c.depth", "g.depth", True),
    "mag": ("c.mag", "g.mag", True),
    "nst": ("c.nst", "g.nst", True),
    "gap": ("c.gap", "g.gap", True),
    "dmin": ("c.dmin", "g.dmin", True),
    "rms": ("c.rms", "g.rms", True),
    "magType": ("c.magType", "g.magType", False),
    "net": ("c.net", "g.net", False),
    "type": ("c.type", "g.type", False),
    "status": ("c.status", "g.status", False),
    "place": ("c.place", "g.place", False),
}


def _differs(c: str, g: str, numeric: bool) -> str:
    if numeric:
        return f"(({c}) IS NULL) <> (({g}) IS NULL) OR abs(({c}) - ({g})) > {FLOAT_TOLERANCE}"
    return f"({c}) IS DISTINCT FROM ({g})"


def _text_differs(field: str, numeric: bool) -> str:
    """The CSV text against the GeoJSON value rendered as text."""
    if field in ("time", "updated"):
        return (f"c_raw.\"{field}\" IS DISTINCT FROM "
                f"strftime(make_timestamp(g_raw.\"{field}\" * 1000), '%Y-%m-%dT%H:%M:%S.%gZ')")
    if numeric:
        return f"NULLIF(c_raw.\"{field}\", '') IS DISTINCT FROM CAST(g_raw.\"{field}\" AS VARCHAR)"
    return f"c_raw.\"{field}\" IS DISTINCT FROM g_raw.\"{field}\""


def mismatches(cur, since: datetime | None) -> dict:
    checks = []
    # Window on either side's time so an event whose time differs between tables isn't dropped.
    if since:
        win = f"(c.t >= TIMESTAMP '{since:%Y-%m-%d %H:%M:%S}' OR g.t >= TIMESTAMP '{since:%Y-%m-%d %H:%M:%S}')"
    else:
        win = "TRUE"
    joined = f"FROM ({_csv_typed(None)}) c FULL JOIN ({_geo_typed(None)}) g ON c.id = g.id WHERE {win}"

    total, only_csv, only_geo, both = cur.execute(
        f"SELECT count(*), count(*) FILTER (WHERE g.id IS NULL), count(*) FILTER (WHERE c.id IS NULL), "
        f"count(*) FILTER (WHERE c.id IS NOT NULL AND g.id IS NOT NULL) {joined}"
    ).fetchone()
    checks.append(_check(
        "only_csv", "In CSV, missing from GeoJSON", "Event id present in events_csv only.", "warn", only_csv, total,
        samples=_samples(cur, f"SELECT c.id, c.net, c.t AS time, c.u AS updated, c.status {joined} AND g.id IS NULL"),
        trace=_trace(cur, f"SELECT c.t AS t {joined} AND g.id IS NULL", since),
    ))
    checks.append(_check(
        "only_geojson", "In GeoJSON, missing from CSV", "Event id present in events_geojson only.", "warn",
        only_geo, total,
        samples=_samples(cur, f"SELECT g.id, g.net, g.t AS time, g.u AS updated, g.status {joined} AND c.id IS NULL"),
        trace=_trace(cur, f"SELECT g.t AS t {joined} AND c.id IS NULL", since),
    ))

    matched = f"{joined} AND c.id IS NOT NULL AND g.id IS NOT NULL"
    any_diff = " OR ".join(f"({_differs(c, g, n)})" for c, g, n in SHARED_FIELDS.values())
    per_field = ", ".join(f"count(*) FILTER (WHERE {_differs(c, g, n)})" for c, g, n in SHARED_FIELDS.values())
    counts = cur.execute(f"SELECT count(*) FILTER (WHERE {any_diff}), {per_field} {matched}").fetchone()

    # Text-level differences need the raw rows.
    raw_win = (f"(c_raw.time >= '{since:%Y-%m-%dT%H:%M:%S.000Z}' OR g_raw.time >= {int(since.timestamp() * 1000)})"
               if since else "TRUE")
    text_per_field = ", ".join(f"count(*) FILTER (WHERE {_text_differs(f, n)})" for f, (_, _, n) in SHARED_FIELDS.items())
    text_counts = cur.execute(
        f"SELECT {text_per_field} FROM events_csv c_raw JOIN events_geojson g_raw ON c_raw.id = g_raw.id WHERE {raw_win}"
    ).fetchone()

    sample_cols = ", ".join(f"{c} AS csv_{f}, {g} AS geojson_{f}" for f, (c, g, _) in SHARED_FIELDS.items()
                            if f in ("updated", "mag", "latitude", "longitude", "depth", "status", "magType"))
    checks.append(_check(
        "field_diff", "Shared fields disagree",
        f"Matched events where any shared field differs by value (numbers beyond {FLOAT_TOLERANCE}). "
        "Text-level differences count the CSV text against the GeoJSON value rendered as text; "
        "these include formatting and precision (CSV rounds to 12 decimals).",
        "warn", counts[0], both,
        breakdown_cols=["field", "value differs", "text differs"],
        breakdown=[[f, n, t] for f, n, t in zip(SHARED_FIELDS, counts[1:], text_counts)],
        samples=_samples(cur, f"SELECT c.id, {sample_cols} {matched} AND ({any_diff}) ORDER BY c.u DESC"),
        trace=_trace(cur, f"SELECT coalesce(g.t, c.t) AS t {matched} AND ({any_diff})", since),
    ))

    csv_newer, geo_newer = cur.execute(
        f"SELECT count(*) FILTER (WHERE c.u > g.u), count(*) FILTER (WHERE g.u > c.u) {matched}"
    ).fetchone()
    checks.append(_check(
        "revision_skew", "Tables hold different revisions",
        "Matched events whose updated timestamp differs: one table has loaded a newer revision than the other.",
        "warn", csv_newer + geo_newer, both,
        breakdown_cols=["newer in", "rows"], breakdown=[["csv", csv_newer], ["geojson", geo_newer]],
        samples=_samples(cur, f"SELECT c.id, c.net, c.u AS csv_updated, g.u AS geojson_updated, "
                              f"c.mag AS csv_mag, g.mag AS geojson_mag {matched} AND c.u <> g.u ORDER BY greatest(c.u, g.u) DESC"),
        trace=_trace(cur, f"SELECT g.t AS t {matched} AND c.u <> g.u", since),
    ))
    return {"checks": checks}


# ---------------------------------------------------------------- uncertainty

ERROR_FIELDS = {"h_err": "horizontalError (km)", "d_err": "depthError (km)", "m_err": "magError"}


def uncertainty(cur, since: datetime | None) -> dict:
    base = _csv_typed(since)
    checks = []
    total = cur.execute(f"SELECT count(*) FROM ({base})").fetchone()[0]

    per = ", ".join(f"count(*) FILTER (WHERE {f} IS NULL)" for f in ERROR_FIELDS)
    counts = cur.execute(f"SELECT count(*) FILTER (WHERE {' OR '.join(f + ' IS NULL' for f in ERROR_FIELDS)}), {per} FROM ({base})").fetchone()
    checks.append(_check(
        "no_error", "No uncertainty reported", "horizontalError, depthError or magError is empty.", "info",
        counts[0], total, breakdown_cols=["field", "rows"],
        breakdown=[[label, n] for label, n in zip(ERROR_FIELDS.values(), counts[1:])],
        samples=_samples(cur, f"SELECT id, net, magType, h_err, d_err, m_err FROM ({base}) "
                              f"WHERE h_err IS NULL OR d_err IS NULL OR m_err IS NULL"),
        trace=_trace(cur, f"SELECT t FROM ({base}) WHERE h_err IS NULL OR d_err IS NULL OR m_err IS NULL", since),
    ))

    conds = {f"gap > {GAP_MAX}°": f"gap > {GAP_MAX}", f"nst < {NST_MIN}": f"nst < {NST_MIN}",
             f"rms > {RMS_MAX} s": f"rms > {RMS_MAX}"}
    any_c = " OR ".join(conds.values())
    per = ", ".join(f"count(*) FILTER (WHERE {c})" for c in conds.values())
    counts = cur.execute(f"SELECT count(*) FILTER (WHERE {any_c}), {per} FROM ({base})").fetchone()
    checks.append(_check(
        "poor_geometry", "Poor solution geometry", "Wide azimuthal gap, few stations, or high travel-time residual.",
        "info", counts[0], total, breakdown_cols=["condition", "rows"],
        breakdown=[[k, n] for k, n in zip(conds, counts[1:])],
        samples=_samples(cur, f"SELECT id, net, mag, gap, nst, rms, h_err FROM ({base}) WHERE {any_c} ORDER BY gap DESC NULLS LAST"),
        trace=_trace(cur, f"SELECT t FROM ({base}) WHERE {any_c}", since),
    ))

    depths = ", ".join(str(d) for d in FIXED_DEPTHS)
    per = ", ".join(f"count(*) FILTER (WHERE depth = {d})" for d in FIXED_DEPTHS)
    counts = cur.execute(
        f"SELECT count(*) FILTER (WHERE depth IN ({depths}) OR d_err = 0), {per}, count(*) FILTER (WHERE d_err = 0) FROM ({base})"
    ).fetchone()
    checks.append(_check(
        "fixed_depth", "Fixed-depth solutions",
        f"depth exactly {', '.join(map(str, FIXED_DEPTHS))} km, or depthError 0: depth was held fixed rather than solved.",
        "info", counts[0], total, breakdown_cols=["condition", "rows"],
        breakdown=[[f"depth = {d} km", n] for d, n in zip(FIXED_DEPTHS, counts[1:-1])] + [["depthError = 0", counts[-1]]],
        samples=_samples(cur, f"SELECT id, net, mag, depth, d_err FROM ({base}) WHERE depth IN ({depths}) OR d_err = 0"),
        trace=_trace(cur, f"SELECT t FROM ({base}) WHERE depth IN ({depths}) OR d_err = 0", since),
    ))

    stale = _now() - timedelta(days=STALE_AUTOMATIC_DAYS)
    reviewed, automatic, other, stale_auto = cur.execute(
        f"SELECT count(*) FILTER (WHERE status = 'reviewed'), count(*) FILTER (WHERE status = 'automatic'), "
        f"count(*) FILTER (WHERE status NOT IN ('reviewed', 'automatic') OR status IS NULL), "
        f"count(*) FILTER (WHERE status = 'automatic' AND t < TIMESTAMP '{stale}') FROM ({base})"
    ).fetchone()
    checks.append(_check(
        "stale_automatic", f"Still automatic after {STALE_AUTOMATIC_DAYS} days",
        "Events never reviewed by an analyst. Breakdown shows the overall review status mix.", "info",
        stale_auto, total, breakdown_cols=["status", "rows"],
        breakdown=[["reviewed", reviewed], ["automatic", automatic], ["other", other]],
        samples=_samples(cur, f"SELECT id, net, t AS time, mag, status FROM ({base}) "
                              f"WHERE status = 'automatic' AND t < TIMESTAMP '{stale}' ORDER BY t"),
        trace=_trace(cur, f"SELECT t FROM ({base}) WHERE status = 'automatic' AND t < TIMESTAMP '{stale}'", since),
    ))

    # Histograms on log10 bins; magError uses linear 0.05 bins.
    histograms = {}
    for f, label in ERROR_FIELDS.items():
        if f == "m_err":
            sql = f"SELECT floor({f} / 0.05) * 0.05 AS lo, count(*) FROM ({base}) WHERE {f} >= 0 GROUP BY 1 ORDER BY 1"
            _, rows = _rows(cur, sql)
            bins = [[lo, round(lo + 0.05, 2), n] for lo, n in rows if lo <= 1.0]
            over = sum(n for lo, n in rows if lo > 1.0)
            if over:
                bins.append([1.05, None, over])
        else:
            sql = (f"SELECT floor(log10({f}) * 4) AS b, count(*) FROM ({base}) WHERE {f} > 0 GROUP BY 1 ORDER BY 1")
            _, rows = _rows(cur, sql)
            bins = [[round(10 ** (b / 4), 4), round(10 ** ((b + 1) / 4), 4), n] for b, n in rows]
            zero = cur.execute(f"SELECT count(*) FROM ({base}) WHERE {f} = 0").fetchone()[0]
            if zero:
                bins.insert(0, [0, 0, zero])
        histograms[f] = {"label": label, "bins": bins, "log": f != "m_err"}

    by = {}
    for key, col in (("net", "net"), ("magType", "magType")):
        _, rows = _rows(cur, f"""
            SELECT {col} AS grp, count(*) AS n,
                   round(100.0 * count(*) FILTER (WHERE h_err IS NULL) / count(*), 1) AS pct_no_h_err,
                   round(median(h_err), 2) AS h_err_p50, round(quantile_cont(h_err, 0.9), 2) AS h_err_p90,
                   round(median(d_err), 2) AS d_err_p50, round(quantile_cont(d_err, 0.9), 2) AS d_err_p90,
                   round(median(m_err), 3) AS m_err_p50, round(quantile_cont(m_err, 0.9), 3) AS m_err_p90
            FROM ({base}) GROUP BY 1 ORDER BY n DESC
        """)
        by[key] = {"columns": [key, "events", "% no hErr", "hErr p50", "hErr p90", "dErr p50", "dErr p90",
                               "magErr p50", "magErr p90"], "rows": rows}
    return {"checks": checks, "histograms": histograms, "breakdowns": by}


# ---------------------------------------------------------------- other

def _usgs_count(params: dict) -> int | None:
    try:
        resp = requests.get(USGS_COUNT_URL, params=params, timeout=30)
        resp.raise_for_status()
        return int(resp.text.strip())
    except (requests.RequestException, ValueError):
        return None


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]


def other(cur, since: datetime | None) -> dict:
    checks = []
    now = _now()

    # Freshness: how old the newest revision is, and how many USGS revisions are newer than it.
    fresh = []
    for src, typed in SOURCES.items():
        min_t, max_u = cur.execute(f"SELECT min(t), max(u) FROM ({typed(None)})").fetchone()
        pending = _usgs_count({"starttime": _iso(min_t), "endtime": _iso(now + timedelta(days=1)),
                               "updatedafter": _iso(max_u)}) if max_u else None
        age_h = round((now - max_u).total_seconds() / 3600, 1) if max_u else None
        fresh.append([src, _json(max_u), age_h, pending])
    worst = max((p for *_, p in fresh if p is not None), default=0)
    checks.append(_check(
        "freshness", "Revisions not yet loaded",
        "Per table: newest updated value, its age, and the USGS count of events revised after it "
        "(what the next daily run would pick up). Ignores the window.",
        "warn", worst, None, breakdown_cols=["table", "max(updated)", "age (h)", "pending at USGS"], breakdown=fresh,
    ))

    # Reconciliation against the USGS count endpoint over the window.
    start = since or cur.execute(f"SELECT min(t) FROM ({_geo_typed(None)})").fetchone()[0]
    usgs = _usgs_count({"starttime": _iso(start), "endtime": _iso(now)})
    recon = []
    for src, typed in SOURCES.items():
        n = cur.execute(f"SELECT count(*) FROM ({typed(None)}) WHERE t >= ? AND t < ?", [start, now]).fetchone()[0]
        recon.append([src, n, usgs, None if usgs is None else n - usgs])
    diff = max((abs(d) for *_, d in recon if d is not None), default=0)
    checks.append(_check(
        "reconcile", "Row count vs USGS",
        f"Events with time in [{_iso(start)}, now) in each table against the USGS count endpoint for the same range. "
        "Positive = rows USGS no longer returns (e.g. deleted); negative = rows not loaded.",
        "warn", diff, usgs, breakdown_cols=["table", "rows", "USGS count", "difference"], breakdown=recon,
    ))

    # Daily volume against a trailing baseline (always at least VOLUME_MIN_DAYS of history).
    vol_since = min(since or now, now - timedelta(days=VOLUME_MIN_DAYS))
    vol_since = vol_since.replace(hour=0, minute=0, second=0, microsecond=0)
    fetch_since = vol_since - timedelta(days=VOLUME_BASELINE_DAYS)
    _, rows = _rows(cur, f"""
        WITH days AS (
            SELECT CAST(range AS DATE) AS day FROM range(TIMESTAMP '{fetch_since}', TIMESTAMP '{now:%Y-%m-%d}', INTERVAL 1 DAY)
        ), counts AS (
            SELECT CAST(t AS DATE) AS day, count(*) AS n FROM ({_geo_typed(fetch_since)}) GROUP BY 1
        ), filled AS (
            SELECT d.day, coalesce(c.n, 0) AS n FROM days d LEFT JOIN counts c USING (day)
        ), stats AS (
            SELECT day, n,
                   avg(n) OVER w AS mean, stddev_samp(n) OVER w AS sd
            FROM filled
            WINDOW w AS (ORDER BY day ROWS BETWEEN {VOLUME_BASELINE_DAYS} PRECEDING AND 1 PRECEDING)
        )
        SELECT strftime(day, '%Y-%m-%d') AS day, n, round(mean, 1) AS mean, round(sd, 1) AS sd,
               abs(n - mean) > {VOLUME_SIGMA} * sd AS anomaly
        FROM stats WHERE day >= DATE '{vol_since:%Y-%m-%d}' ORDER BY day
    """)
    anomalies = [r for r in rows if r[4]]
    checks.append(_check(
        "volume", "Daily volume anomalies",
        f"Days (complete UTC days, events_geojson) whose count is more than {VOLUME_SIGMA} standard deviations "
        f"from the previous {VOLUME_BASELINE_DAYS} days' mean. Real seismic sequences show up here too.",
        "warn", len(anomalies), len(rows),
        samples={"columns": ["day", "events", "baseline mean", "baseline sd"], "rows": [r[:4] for r in anomalies[-SAMPLE_ROWS:]]},
    ))

    # Magnitude of completeness by network and month, maximum-curvature method on 0.1 bins.
    _, mc = _rows(cur, f"""
        WITH b AS (
            SELECT net, strftime(date_trunc('month', t), '%Y-%m') AS month, floor(mag * 10 + 1e-9) / 10 AS bin, count(*) AS n
            FROM ({_geo_typed(since)}) WHERE mag IS NOT NULL AND type = 'earthquake' GROUP BY ALL
        ), cell AS (
            SELECT net, month, sum(n) AS events, arg_max(bin, n) AS mc FROM b GROUP BY ALL
        )
        SELECT net, month, round(mc, 1), events FROM cell WHERE events >= {MC_MIN_EVENTS} ORDER BY net, month
    """)
    return {"checks": checks, "volume": {"columns": ["day", "n", "mean", "sd", "anomaly"], "rows": rows},
            "mc": {"rows": mc, "min_events": MC_MIN_EVENTS}}


SECTIONS = {"errors": errors, "mismatches": mismatches, "uncertainty": uncertainty, "other": other}
