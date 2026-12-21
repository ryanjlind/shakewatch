"""Daily load run status for /admin.

GitHub Actions says whether each scheduled run happened and how it ended, including runs that
failed before reaching MotherDuck. load_runs (written by the loader) adds rows loaded per table.
The two are matched on the Actions run id.
"""

from __future__ import annotations

import os

import duckdb
import requests

API = "https://api.github.com"
WORKFLOW = "daily-load.yml"
MAX_RUNS = 30


def _gh(path: str, **params):
    token = os.getenv("GITHUB_TOKEN")
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    resp = requests.get(f"{API}{path}", headers=headers, params=params, timeout=15)
    resp.raise_for_status()
    return resp.json()


def _failure_message(repo: str, run_id: int) -> str | None:
    """The ::error:: annotation the loader prints, else the name of the step that failed."""
    for job in _gh(f"/repos/{repo}/actions/runs/{run_id}/jobs").get("jobs", []):
        if job.get("conclusion") not in ("failure", "timed_out", "cancelled"):
            continue
        check_run = job.get("check_run_url", "").rsplit("/", 1)[-1]
        if check_run:
            notes = _gh(f"/repos/{repo}/check-runs/{check_run}/annotations")
            msgs = [a["message"] for a in notes if a.get("annotation_level") == "failure"
                    and not a.get("message", "").startswith("Process completed with exit code")]
            if msgs:
                return msgs[0]
        failed = [s["name"] for s in job.get("steps", []) if s.get("conclusion") == "failure"]
        return f"step failed: {failed[0]}" if failed else f"job {job.get('conclusion')}"
    return None


def _load_runs(cur) -> dict[str, dict]:
    try:
        rows = cur.execute(
            "SELECT run_id, started_at, status, error, rows_csv, rows_geojson FROM load_runs "
            "ORDER BY started_at DESC LIMIT 200"
        ).fetchall()
    except duckdb.CatalogException:  # table appears after the first run with the new loader
        return {}
    return {r[0]: {"started": r[1], "status": r[2], "error": r[3], "rows": {"events_csv": r[4], "events_geojson": r[5]}}
            for r in rows}


def runs(cur) -> dict:
    logged = _load_runs(cur)
    repo = os.getenv("SHAKEWATCH_REPO", "ryanjlind/shakewatch")
    try:
        data = _gh(f"/repos/{repo}/actions/workflows/{WORKFLOW}/runs", per_page=MAX_RUNS)
    except requests.RequestException as exc:
        gh_error = str(exc)
        data = None
    if data is None:
        # Fall back to what the loader logged; runs that never connected are invisible here.
        out = [{"id": k, "started": v["started"].isoformat() + "Z", "conclusion": v["status"], "url": None,
                "error": v["error"], "rows": v["rows"]} for k, v in logged.items()]
        out.sort(key=lambda r: r["started"], reverse=True)
        return {"source": f"load_runs only (GitHub unavailable: {gh_error})", "runs": out[:MAX_RUNS]}

    out = []
    for r in data.get("workflow_runs", []):
        conclusion = r.get("conclusion") if r.get("status") == "completed" else None
        log_row = logged.get(str(r["id"]))
        out.append({
            "id": r["id"],
            "started": r.get("run_started_at") or r.get("created_at"),
            "conclusion": conclusion,
            "event": r.get("event"),
            "url": r.get("html_url"),
            "error": log_row["error"] if log_row and log_row["error"] else None,
            "rows": log_row["rows"] if log_row else None,
        })
    # Only the latest failure needs its message; older ones show it on hover if the loader logged it.
    for r in out:
        if r["conclusion"] not in (None, "success"):
            if not r["error"]:
                try:
                    r["error"] = _failure_message(repo, r["id"])
                except requests.RequestException:
                    pass
            break
    return {"source": "GitHub Actions + load_runs", "runs": out}
