"""Resource-hog guard (idea #95, ``jabba-the-hutt-resource-hog-killer``).

Identifies workloads that sustain excessive CPU / memory / disk usage
and warns first. A single spike never triggers anything: a metric must
stay over its threshold for ``SUSTAINED_SAMPLES`` consecutive samples
before it counts as hogging, and it must fall back under the warn
threshold to reset the streak.

Enforcement is deliberately bounded, per the idea text: throttling or
stopping a workload has to be explicitly configured
(``RESOURCE_HOG_ENFORCEMENT=throttle|stop``, default ``off``) and even
then this module only *recommends* the action in its verdict — it never
kills or throttles anything itself. Workloads listed in
``RESOURCE_HOG_PROTECTED`` (comma-separated ids) are never recommended
for enforcement. Wiring a verdict into an actual docker action is a
separate, audited follow-up, same as policy_check's advisory stance.

Samples accept the shape ``resource_monitor.collect_container_stats``
already produces (``cpu_usage`` / ``memory_usage`` / ``disk_usage``,
percent values) as well as explicit ``*_percent`` keys. Note that
nothing imports ResourceMonitor today; this guard is the threshold /
streak layer it never had, usable by any collector that POSTs samples.
"""

import logging
import os
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("RESOURCE_HOG_GUARD_ENABLED", "false").lower() == "true"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


# metric -> (sample keys in priority order, warn %, critical %)
METRICS = {
    "cpu": (("cpu_percent", "cpu_usage"), 85.0, 95.0),
    "memory": (("memory_percent", "memory_usage"), 85.0, 95.0),
    "disk": (("disk_percent", "disk_usage"), 85.0, 95.0),
}

SUSTAINED_SAMPLES = max(1, _env_int("RESOURCE_HOG_SUSTAINED_SAMPLES", 3))
ENFORCEMENT = os.getenv("RESOURCE_HOG_ENFORCEMENT", "off").lower()
if ENFORCEMENT not in ("off", "throttle", "stop"):
    ENFORCEMENT = "off"
PROTECTED = {
    part.strip()
    for part in os.getenv("RESOURCE_HOG_PROTECTED", "").split(",")
    if part.strip()
}


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("resource_hog_guard", default=False)
    except Exception:
        return False


def thresholds() -> Dict[str, Dict[str, float]]:
    """Effective per-metric thresholds (env-overridable, warn < critical)."""
    result = {}
    for metric, (_, warn, critical) in METRICS.items():
        warn = _env_float(f"RESOURCE_HOG_{metric.upper()}_WARN", warn)
        critical = _env_float(f"RESOURCE_HOG_{metric.upper()}_CRITICAL", critical)
        if critical < warn:  # a misconfiguration must not invert severity
            critical = warn
        result[metric] = {"warn": warn, "critical": critical}
    return result


class HogTracker:
    """Per-workload streak state. In-memory; a restart resets streaks,
    which is the safe direction (warn-first, never act on stale data)."""

    def __init__(self) -> None:
        self._state: Dict[str, Dict[str, Any]] = {}

    def evaluate(self, sample: Any) -> Dict[str, Any]:
        if not isinstance(sample, dict):
            return {"verdict": "invalid", "findings": [], "recommended_action": "none"}
        workload_id = str(
            sample.get("workload_id")
            or sample.get("container_id")
            or sample.get("id")
            or ""
        )
        if not workload_id:
            return {
                "verdict": "invalid",
                "findings": [
                    {
                        "metric": "identity",
                        "severity": "warn",
                        "reason": "Sample needs workload_id or container_id.",
                    }
                ],
                "recommended_action": "none",
            }
        limits = thresholds()
        state = self._state.setdefault(
            workload_id, {"streaks": {}, "samples": 0, "last_verdict": "ok"}
        )
        state["samples"] += 1
        findings: List[Dict[str, Any]] = []
        for metric, (keys, _, _) in METRICS.items():
            value = next(
                (sample[k] for k in keys if isinstance(sample.get(k), (int, float))),
                None,
            )
            if value is None:
                continue
            warn, critical = limits[metric]["warn"], limits[metric]["critical"]
            streak = state["streaks"].get(metric, 0)
            if value >= warn:
                streak += 1
            else:
                streak = 0
            state["streaks"][metric] = streak
            if streak >= SUSTAINED_SAMPLES:
                severity = "critical" if value >= critical else "warn"
                findings.append(
                    {
                        "metric": metric,
                        "severity": severity,
                        "value_percent": round(float(value), 2),
                        "threshold_percent": (
                            critical if severity == "critical" else warn
                        ),
                        "sustained_samples": streak,
                        "reason": (
                            f"{metric} at {float(value):.1f}% for {streak} "
                            f"consecutive samples (warn >= {warn:.0f}%, "
                            f"critical >= {critical:.0f}%)."
                        ),
                    }
                )
        severities = {f["severity"] for f in findings}
        verdict = (
            "critical" if "critical" in severities else "warn" if findings else "ok"
        )
        state["last_verdict"] = verdict
        action = "none"
        if verdict == "warn":
            action = "warn-operator"
        elif verdict == "critical":
            if ENFORCEMENT == "off" or workload_id in PROTECTED:
                action = "warn-operator"
            else:
                action = ENFORCEMENT  # recommendation only, never executed here
        return {
            "workload_id": workload_id,
            "verdict": verdict,
            "findings": findings,
            "recommended_action": action,
            "enforcement": ENFORCEMENT,
            "protected": workload_id in PROTECTED,
        }

    def status(self) -> Dict[str, Any]:
        return {
            "thresholds": thresholds(),
            "sustained_samples": SUSTAINED_SAMPLES,
            "enforcement": ENFORCEMENT,
            "workloads": {
                wid: {
                    "samples": state["samples"],
                    "streaks": dict(state["streaks"]),
                    "last_verdict": state["last_verdict"],
                }
                for wid, state in sorted(self._state.items())
            },
        }


tracker = HogTracker()


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def resource_guard_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "resource hog guard disabled"}, status=404)
    return web.json_response(tracker.status())


async def resource_guard_evaluate(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "resource hog guard disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = tracker.evaluate(body)
    status = 422 if result["verdict"] == "critical" else 200
    if result["verdict"] == "invalid":
        status = 400
    return web.json_response(result, status=status)
