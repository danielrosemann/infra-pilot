"""Self-healing operator (idea #5, ``self-healing-coffee-machine-operator``).

Evaluates health-check results for supported workloads and offers
bounded, traceable recovery actions. It consumes the result shape
``MonitoringMixin.run_health_check`` already produces (``status`` of
``passed`` / ``failed`` / ``unknown``, plus ``check_type`` and
``error``) — today nothing calls that method, so health checks never
drive any recovery; this operator is the decision layer above them.

Bounded means, concretely:

- A single failed check never triggers anything. ``FAILURE_THRESHOLD``
  consecutive failures (default 3) are required; a pass resets the
  streak, and ``unknown`` results neither count nor reset (missing
  data must not heal, but must not condemn either).
- Recovery is a *recommendation* (``restart``), never executed here.
  Wiring a recommendation into ``restart_vps`` is a separate, audited
  follow-up, same stance as the resource-hog guard and policy check.
  ``SELF_HEALING_ACTION=off`` downgrades every recommendation to
  ``warn-operator``.
- At most ``MAX_ATTEMPTS`` recommendations per workload inside
  ``ATTEMPT_WINDOW_SECONDS`` (default 3 per hour). A brief pass does
  not refund the budget, so a flapping workload escalates to a human
  instead of restart-looping forever.
- Recommendations are spaced by an exponential cooldown
  (``COOLDOWN_SECONDS`` doubling per attempt, capped at
  ``MAX_COOLDOWN_SECONDS``); failures inside the cooldown get
  ``wait`` with the remaining seconds.
- Workloads in ``SELF_HEALING_PROTECTED`` (comma-separated ids) are
  never recommended for restart, only escalated.

Every decision is appended to a per-workload audit history (capped),
exposed via the status route, so each recommendation can be traced
back to the failures that caused it. State is in-memory: an
orchestrator restart resets streaks and budgets, the safe direction.
"""

import logging
import os
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("SELF_HEALING_ENABLED", "false").lower() == "true"


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


FAILURE_THRESHOLD = max(1, _env_int("SELF_HEALING_FAILURE_THRESHOLD", 3))
MAX_ATTEMPTS = max(1, _env_int("SELF_HEALING_MAX_ATTEMPTS", 3))
ATTEMPT_WINDOW_SECONDS = max(1, _env_int("SELF_HEALING_ATTEMPT_WINDOW_SECONDS", 3600))
COOLDOWN_SECONDS = max(0, _env_int("SELF_HEALING_COOLDOWN_SECONDS", 60))
MAX_COOLDOWN_SECONDS = max(
    COOLDOWN_SECONDS, _env_int("SELF_HEALING_MAX_COOLDOWN_SECONDS", 900)
)
ACTION = os.getenv("SELF_HEALING_ACTION", "restart").lower()
if ACTION not in ("restart", "off"):
    ACTION = "off"
PROTECTED = {
    part.strip()
    for part in os.getenv("SELF_HEALING_PROTECTED", "").split(",")
    if part.strip()
}
HISTORY_LIMIT = 50

# run_health_check statuses, plus the aliases other collectors use.
_PASSED = {"passed", "pass", "healthy", "ok", "up"}
_FAILED = {"failed", "fail", "unhealthy", "critical", "down"}


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("self_healing", default=False)
    except Exception:
        return False


class SelfHealingOperator:
    """Per-workload failure streaks, attempt budgets and audit history."""

    def __init__(self) -> None:
        self._state: Dict[str, Dict[str, Any]] = {}

    def evaluate(self, sample: Any, now: Optional[float] = None) -> Dict[str, Any]:
        if not isinstance(sample, dict):
            return {"verdict": "invalid", "recommended_action": "none"}
        workload_id = str(
            sample.get("workload_id")
            or sample.get("container_id")
            or sample.get("id")
            or ""
        )
        raw_status = str(sample.get("status") or "").strip().lower()
        if not workload_id or not raw_status:
            return {
                "verdict": "invalid",
                "recommended_action": "none",
                "reason": "Sample needs workload_id/container_id and status.",
            }
        now = time.time() if now is None else now
        state = self._state.setdefault(
            workload_id,
            {
                "consecutive_failures": 0,
                "attempt_times": [],
                "next_allowed_at": 0.0,
                "last_verdict": "healthy",
                "history": [],
            },
        )
        # Prune attempts outside the budget window.
        state["attempt_times"] = [
            t for t in state["attempt_times"] if now - t < ATTEMPT_WINDOW_SECONDS
        ]
        attempts_used = len(state["attempt_times"])
        protected = workload_id in PROTECTED
        retry_after: Optional[int] = None

        if raw_status in _PASSED:
            recovered = state["consecutive_failures"] > 0
            state["consecutive_failures"] = 0
            verdict, action = "healthy", "none"
            reason = (
                "Health check passed; failure streak reset."
                if recovered
                else "Health check passed."
            )
        elif raw_status not in _FAILED:
            # unknown / unrecognised: never heal on missing data.
            verdict, action = "unknown", "observe"
            reason = (
                f"Health status {raw_status!r} is not a failure; "
                "streak left unchanged."
            )
        else:
            state["consecutive_failures"] += 1
            failures = state["consecutive_failures"]
            if failures < FAILURE_THRESHOLD:
                verdict, action = "degraded", "observe"
                reason = (
                    f"{failures} consecutive failure(s), below the "
                    f"threshold of {FAILURE_THRESHOLD}."
                )
            elif protected:
                verdict, action = "escalated", "warn-operator"
                reason = (
                    f"{failures} consecutive failures, but workload is "
                    "protected: no restart recommendation."
                )
            elif attempts_used >= MAX_ATTEMPTS:
                verdict, action = "escalated", "warn-operator"
                reason = (
                    f"Attempt budget exhausted ({attempts_used}/"
                    f"{MAX_ATTEMPTS} in {ATTEMPT_WINDOW_SECONDS}s); "
                    "escalating instead of restart-looping."
                )
            elif now < state["next_allowed_at"]:
                verdict, action = "healing", "wait"
                retry_after = int(state["next_allowed_at"] - now) + 1
                reason = (
                    f"Recovery already recommended; cooldown has "
                    f"{retry_after}s left."
                )
            elif ACTION == "off":
                verdict, action = "degraded", "warn-operator"
                reason = (
                    f"{failures} consecutive failures; recovery action "
                    "is configured off, warning only."
                )
            else:
                verdict, action = "healing", "restart"
                state["attempt_times"].append(now)
                attempts_used = len(state["attempt_times"])
                cooldown = min(
                    COOLDOWN_SECONDS * (2 ** (attempts_used - 1)),
                    MAX_COOLDOWN_SECONDS,
                )
                state["next_allowed_at"] = now + cooldown
                reason = (
                    f"{failures} consecutive failures; recommending "
                    f"restart (attempt {attempts_used}/{MAX_ATTEMPTS}, "
                    f"next recommendation in {cooldown}s at the earliest)."
                )

        state["last_verdict"] = verdict
        entry = {
            "at": now,
            "status": raw_status,
            "check_type": sample.get("check_type"),
            "error": sample.get("error"),
            "verdict": verdict,
            "recommended_action": action,
            "consecutive_failures": state["consecutive_failures"],
            "reason": reason,
        }
        state["history"] = (state["history"] + [entry])[-HISTORY_LIMIT:]
        result: Dict[str, Any] = {
            "workload_id": workload_id,
            "verdict": verdict,
            "recommended_action": action,
            "reason": reason,
            "consecutive_failures": state["consecutive_failures"],
            "failure_threshold": FAILURE_THRESHOLD,
            "attempts_used": attempts_used,
            "max_attempts": MAX_ATTEMPTS,
            "protected": protected,
        }
        if retry_after is not None:
            result["retry_after_seconds"] = retry_after
        return result

    def status(self) -> Dict[str, Any]:
        return {
            "failure_threshold": FAILURE_THRESHOLD,
            "max_attempts": MAX_ATTEMPTS,
            "attempt_window_seconds": ATTEMPT_WINDOW_SECONDS,
            "cooldown_seconds": COOLDOWN_SECONDS,
            "max_cooldown_seconds": MAX_COOLDOWN_SECONDS,
            "action": ACTION,
            "workloads": {
                wid: {
                    "last_verdict": state["last_verdict"],
                    "consecutive_failures": state["consecutive_failures"],
                    "attempts_used": len(state["attempt_times"]),
                    "protected": wid in PROTECTED,
                    "history": state["history"][-10:],
                }
                for wid, state in sorted(self._state.items())
            },
        }


operator = SelfHealingOperator()


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def self_healing_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "self-healing disabled"}, status=404)
    return web.json_response(operator.status())


async def self_healing_evaluate(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "self-healing disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = operator.evaluate(body)
    status = 200
    if result["verdict"] == "invalid":
        status = 400
    elif result["verdict"] == "escalated":
        status = 422
    return web.json_response(result, status=status)
