"""Cronjob manager (idea #45, ``cursed-cronjob``).

Registry + run bookkeeping for scheduled jobs: schedules are validated
with croniter, overlapping runs are refused (unless explicitly allowed),
runs that exceed their runtime bound are reaped as timeouts, missed
firings are counted, and repeated failures raise an alert flag.

Deliberately no command execution here: a job carries a ``target``
identifier naming what an external runner executes, never a shell
string. Executing privileged actions belongs behind authenticated,
audited jobs (idea #43), not in a cron registry.
"""

import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from croniter import croniter

logger = logging.getLogger(__name__)

ENABLED = os.getenv("CRON_JOBS_ENABLED", "false").lower() == "true"
STORE_PATH = os.getenv(
    "CRON_JOBS_STORE", os.path.join(os.path.dirname(__file__), "cron_jobs.json")
)

OVERLAP_POLICIES = ("skip", "allow")
DEFAULT_MAX_RUNTIME_SECONDS = 3600
DEFAULT_FAILURE_ALERT_THRESHOLD = 3
# A firing younger than this is "due", not yet "missed".
MISSED_GRACE_SECONDS = 120
MAX_RUNS_KEPT = 50


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("cron_jobs", default=False)
    except Exception:
        return False


# --- schedule validation -------------------------------------------------


def validate_schedule(schedule: Any) -> Optional[str]:
    """Return an error message, or None when the schedule is usable.

    Only classic 5-field expressions: a 6th (seconds) field would allow
    sub-minute jobs, which is exactly the runaway-cron failure mode
    this manager exists to prevent.
    """
    if not isinstance(schedule, str) or not schedule.strip():
        return "schedule required"
    expr = schedule.strip()
    if len(expr.split()) != 5:
        return "schedule must be a 5-field cron expression"
    if not croniter.is_valid(expr):
        return "invalid cron expression"
    return None


def next_run_ts(schedule: str, after_ts: float) -> float:
    base = datetime.fromtimestamp(after_ts, tz=timezone.utc)
    return croniter(schedule, base).get_next(datetime).timestamp()


def _firings_between(schedule: str, start_ts: float, end_ts: float) -> List[float]:
    """Scheduled firing times in (start_ts, end_ts]."""
    out: List[float] = []
    cursor = start_ts
    # Bound the scan: a minutely job over a long outage must not loop
    # forever; 10000 firings is ~7 days of minutely runs.
    for _ in range(10000):
        nxt = next_run_ts(schedule, cursor)
        if nxt > end_ts:
            break
        out.append(nxt)
        cursor = nxt
    return out


# --- persistence (JSON file, same pattern as living_fleet) ---------------


def _load_all() -> Dict[str, Any]:
    try:
        with open(STORE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_all(data: Dict[str, Any]) -> None:
    tmp = STORE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, STORE_PATH)


# --- job lifecycle --------------------------------------------------------


def create_job(
    name: Any,
    schedule: Any,
    target: Any,
    max_runtime_seconds: Any = DEFAULT_MAX_RUNTIME_SECONDS,
    overlap_policy: Any = "skip",
    failure_alert_threshold: Any = DEFAULT_FAILURE_ALERT_THRESHOLD,
    now: Optional[float] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate and register a job. Returns (job, error)."""
    if not isinstance(name, str) or not name.strip():
        return None, "name required"
    if not isinstance(target, str) or not target.strip():
        return None, "target required"
    error = validate_schedule(schedule)
    if error:
        return None, error
    if overlap_policy not in OVERLAP_POLICIES:
        return None, "overlap_policy must be one of %s" % (OVERLAP_POLICIES,)
    try:
        max_runtime = int(max_runtime_seconds)
        threshold = int(failure_alert_threshold)
    except (TypeError, ValueError):
        return None, "max_runtime_seconds/failure_alert_threshold must be integers"
    if max_runtime <= 0 or threshold <= 0:
        return None, "max_runtime_seconds/failure_alert_threshold must be positive"

    now = time.time() if now is None else now
    job = {
        "id": uuid.uuid4().hex[:12],
        "name": name.strip()[:64],
        "schedule": schedule.strip(),
        "target": target.strip()[:128],
        "max_runtime_seconds": max_runtime,
        "overlap_policy": overlap_policy,
        "failure_alert_threshold": threshold,
        "created_at": now,
        "consecutive_failures": 0,
        "runs": [],
    }
    data = _load_all()
    data[job["id"]] = job
    _save_all(data)
    logger.info("cron job created: %s (%s)", job["id"], job["schedule"])
    return public_view(job, now), None


def _reap_stale_runs(job: Dict[str, Any], now: float) -> int:
    """Mark running runs past their runtime bound as timed out."""
    reaped = 0
    for run in job["runs"]:
        if run["status"] != "running":
            continue
        if now - run["started_at"] > job["max_runtime_seconds"]:
            run["status"] = "timeout"
            run["finished_at"] = now
            run["error"] = "exceeded max_runtime_seconds=%d" % (
                job["max_runtime_seconds"]
            )
            job["consecutive_failures"] += 1
            reaped += 1
    if reaped:
        logger.warning("cron job %s: %d run(s) timed out", job["id"], reaped)
    return reaped


def start_run(
    job_id: str, now: Optional[float] = None
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Begin a run, refusing overlaps under the default ``skip`` policy."""
    now = time.time() if now is None else now
    data = _load_all()
    job = data.get(job_id)
    if job is None:
        return None, "unknown job"
    _reap_stale_runs(job, now)
    running = [r for r in job["runs"] if r["status"] == "running"]
    if running and job["overlap_policy"] == "skip":
        _save_all(data)
        return None, "overlap: run %s still running" % running[-1]["id"]
    run = {
        "id": uuid.uuid4().hex[:12],
        "started_at": now,
        "finished_at": None,
        "status": "running",
        "error": None,
    }
    job["runs"] = (job["runs"] + [run])[-MAX_RUNS_KEPT:]
    _save_all(data)
    return run, None


def finish_run(
    job_id: str,
    run_id: str,
    success: Any,
    error: Any = None,
    now: Optional[float] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    now = time.time() if now is None else now
    if not isinstance(success, bool):
        return None, "success (bool) required"
    data = _load_all()
    job = data.get(job_id)
    if job is None:
        return None, "unknown job"
    _reap_stale_runs(job, now)
    run = next((r for r in job["runs"] if r["id"] == run_id), None)
    if run is None:
        return None, "unknown run"
    if run["status"] != "running":
        _save_all(data)
        return None, "run already %s" % run["status"]
    run["status"] = "success" if success else "failure"
    run["finished_at"] = now
    run["error"] = None if success else (str(error)[:512] if error else "failed")
    if success:
        job["consecutive_failures"] = 0
    else:
        job["consecutive_failures"] += 1
        if job["consecutive_failures"] >= job["failure_alert_threshold"]:
            logger.warning(
                "cron job %s: %d consecutive failures",
                job["id"],
                job["consecutive_failures"],
            )
    _save_all(data)
    return run, None


def missed_count(job: Dict[str, Any], now: float) -> int:
    """Firings that came due (past the grace window) with no run started.

    Anchored at the last run start (or job creation): firings after the
    anchor, up to now-grace, minus runs started in that window.
    """
    starts = [r["started_at"] for r in job["runs"]]
    anchor = max(starts) if starts else job["created_at"]
    due = _firings_between(job["schedule"], anchor, now - MISSED_GRACE_SECONDS)
    started_after_anchor = [s for s in starts if s > anchor]
    return max(0, len(due) - len(started_after_anchor))


def public_view(job: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    _reap_stale_runs(job, now)
    runs = job["runs"]
    return {
        "id": job["id"],
        "name": job["name"],
        "schedule": job["schedule"],
        "target": job["target"],
        "max_runtime_seconds": job["max_runtime_seconds"],
        "overlap_policy": job["overlap_policy"],
        "failure_alert_threshold": job["failure_alert_threshold"],
        "created_at": job["created_at"],
        "next_run_at": next_run_ts(job["schedule"], now),
        "missed_runs": missed_count(job, now),
        "consecutive_failures": job["consecutive_failures"],
        "failure_alert": job["consecutive_failures"] >= job["failure_alert_threshold"],
        "running_runs": sum(1 for r in runs if r["status"] == "running"),
        "last_run": runs[-1] if runs else None,
    }


def list_jobs(now: Optional[float] = None) -> List[Dict[str, Any]]:
    now = time.time() if now is None else now
    data = _load_all()
    views = [public_view(job, now) for job in data.values()]
    _save_all(data)  # persist any timeouts reaped while viewing
    return views


def get_job(job_id: str, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    now = time.time() if now is None else now
    data = _load_all()
    job = data.get(job_id)
    if job is None:
        return None
    view = public_view(job, now)
    _save_all(data)
    return view


def delete_job(job_id: str) -> bool:
    data = _load_all()
    if job_id not in data:
        return False
    del data[job_id]
    _save_all(data)
    logger.info("cron job deleted: %s", job_id)
    return True


# --- aiohttp handlers (registered in webhook_server.py) -------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def cron_job_list(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "cron jobs disabled"}, status=404)
    return web.json_response(list_jobs())


async def cron_job_create(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "cron jobs disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    job, error = create_job(
        body.get("name"),
        body.get("schedule"),
        body.get("target"),
        body.get("max_runtime_seconds", DEFAULT_MAX_RUNTIME_SECONDS),
        body.get("overlap_policy", "skip"),
        body.get("failure_alert_threshold", DEFAULT_FAILURE_ALERT_THRESHOLD),
    )
    if error:
        return web.json_response({"error": error}, status=400)
    return web.json_response(job, status=201)


async def cron_job_detail(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "cron jobs disabled"}, status=404)
    view = get_job(request.match_info["job_id"])
    if view is None:
        return web.json_response({"error": "unknown job"}, status=404)
    return web.json_response(view)


async def cron_job_delete(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "cron jobs disabled"}, status=404)
    if not delete_job(request.match_info["job_id"]):
        return web.json_response({"error": "unknown job"}, status=404)
    return web.json_response({"deleted": True})


async def cron_run_start(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "cron jobs disabled"}, status=404)
    run, error = start_run(request.match_info["job_id"])
    if error == "unknown job":
        return web.json_response({"error": error}, status=404)
    if error:
        return web.json_response({"error": error}, status=409)
    return web.json_response(run, status=201)


async def cron_run_finish(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "cron jobs disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    run, error = finish_run(
        request.match_info["job_id"],
        request.match_info["run_id"],
        body.get("success"),
        body.get("error"),
    )
    if error in ("unknown job", "unknown run"):
        return web.json_response({"error": error}, status=404)
    if error:
        return web.json_response({"error": error}, status=409)
    return web.json_response(run)
