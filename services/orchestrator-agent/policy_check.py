"""Rule-based policy check (idea #9, ``ai-change-advisory-board-that-says-no``).

Evaluates a described change against a small set of explicit rules and
returns a decision (``allow`` / ``warn`` / ``block``) with concrete,
human-readable reasons per finding — the opposite of a board that says
no reflexively. Safe changes come back ``allow`` with an empty finding
list, ready for human approval; risky ones name the exact rule they
tripped.

Advisory only: this module judges, it does not enforce. Wiring the
decision into the deployment path (like deploy_freeze already does for
freeze windows) is a deliberate follow-up decision, because a wrong
``block`` in the hot path costs more than a missing one while the rules
are young.
"""

import logging
import os
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("POLICY_CHECK_ENABLED", "false").lower() == "true"

DESTRUCTIVE_ACTIONS = ("delete", "destroy", "restore", "force-push", "wipe")
SENSITIVE_PORTS = {
    22: "SSH",
    2375: "Docker API",
    2376: "Docker API (TLS)",
    5432: "PostgreSQL",
    6379: "Redis",
    27017: "MongoDB",
}
SECRET_KEY_PATTERN = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|private[_-]?key|credential)",
    re.IGNORECASE,
)


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("policy_check", default=False)
    except Exception:
        return False


def _finding(rule: str, severity: str, reason: str) -> Dict[str, str]:
    return {"rule": rule, "severity": severity, "reason": reason}


# --- rules ------------------------------------------------------------------
# Each rule takes the change dict and returns a finding or None.


def _rule_destructive_without_snapshot(change: Dict[str, Any]):
    action = str(change.get("action", "")).lower()
    if action in DESTRUCTIVE_ACTIONS and change.get("take_safety_snapshot") is False:
        return _finding(
            "destructive-without-snapshot",
            "block",
            f"Action '{action}' is destructive and explicitly skips the "
            "safety snapshot; the current state would be unrecoverable.",
        )
    return None


def _rule_privileged(change: Dict[str, Any]):
    if change.get("privileged") is True:
        return _finding(
            "privileged-container",
            "block",
            "Privileged containers effectively have host root; use specific "
            "capabilities instead.",
        )
    return None


def _rule_host_network(change: Dict[str, Any]):
    if str(change.get("network_mode", "")).lower() == "host":
        return _finding(
            "host-network",
            "warn",
            "Host network mode removes network isolation and port mapping "
            "control; publish explicit ports instead.",
        )
    return None


def _rule_unpinned_image(change: Dict[str, Any]):
    image = change.get("image")
    if not isinstance(image, str) or not image:
        return None
    if "@sha256:" in image:
        return None
    name = image.rsplit("/", 1)[-1]
    if ":" not in name or name.endswith(":latest"):
        return _finding(
            "unpinned-image",
            "warn",
            f"Image '{image}' is not pinned to a version tag or digest; "
            "the same deploy can pull different code tomorrow.",
        )
    return None


def _rule_sensitive_public_port(change: Dict[str, Any]):
    ports = change.get("ports")
    if not isinstance(ports, list):
        return None
    for entry in ports:
        if not isinstance(entry, dict):
            continue
        host_port = entry.get("host_port", entry.get("hostPort"))
        bind = str(entry.get("bind", entry.get("host_ip", "0.0.0.0")))
        if host_port in SENSITIVE_PORTS and bind in ("0.0.0.0", "::", ""):
            return _finding(
                "sensitive-public-port",
                "block",
                f"Port {host_port} ({SENSITIVE_PORTS[host_port]}) would be "
                "published on all interfaces; bind it to localhost or a "
                "private network instead.",
            )
    return None


def _rule_plaintext_secret_env(change: Dict[str, Any]):
    env = change.get("env")
    keys: List[str] = []
    if isinstance(env, dict):
        keys = [str(k) for k in env]
    elif isinstance(env, list):
        keys = [str(k) for k in env]
    secret_keys = [k for k in keys if SECRET_KEY_PATTERN.search(k)]
    if secret_keys:
        return _finding(
            "plaintext-secret-env",
            "warn",
            "Environment passes secret-looking keys in plaintext "
            f"({', '.join(sorted(secret_keys))}); use the secrets manager "
            "so values stay out of change records.",
        )
    return None


def _rule_missing_resource_limits(change: Dict[str, Any]):
    if str(change.get("action", "")).lower() not in ("deploy", "create", "update"):
        return None
    if not change.get("memory_limit") and not change.get("cpu_limit"):
        return _finding(
            "missing-resource-limits",
            "warn",
            "No memory or CPU limit set; one runaway workload can starve "
            "the whole host.",
        )
    return None


def _rule_deploy_freeze(change: Dict[str, Any]):
    if str(change.get("action", "")).lower() not in ("deploy", "create", "update"):
        return None
    try:
        import deploy_freeze

        frozen, reason = deploy_freeze.freeze_active()
    except Exception:
        return None
    if frozen and not change.get("freeze_override"):
        return _finding(
            "deploy-freeze",
            "block",
            f"A deployment freeze is active ({reason}); wait for the "
            "window or use an audited freeze_override with a reason.",
        )
    return None


RULES = (
    _rule_destructive_without_snapshot,
    _rule_privileged,
    _rule_host_network,
    _rule_unpinned_image,
    _rule_sensitive_public_port,
    _rule_plaintext_secret_env,
    _rule_missing_resource_limits,
    _rule_deploy_freeze,
)

RULE_DESCRIPTIONS = [
    {
        "rule": "destructive-without-snapshot",
        "severity": "block",
        "description": "Destructive action explicitly skipping the safety snapshot.",
    },
    {
        "rule": "privileged-container",
        "severity": "block",
        "description": "Container would run privileged (host root equivalent).",
    },
    {
        "rule": "host-network",
        "severity": "warn",
        "description": "Host network mode removes network isolation.",
    },
    {
        "rule": "unpinned-image",
        "severity": "warn",
        "description": "Image not pinned to a version tag or digest.",
    },
    {
        "rule": "sensitive-public-port",
        "severity": "block",
        "description": "Sensitive service port published on all interfaces.",
    },
    {
        "rule": "plaintext-secret-env",
        "severity": "warn",
        "description": "Secret-looking environment keys passed in plaintext.",
    },
    {
        "rule": "missing-resource-limits",
        "severity": "warn",
        "description": "Deploy without memory or CPU limit.",
    },
    {
        "rule": "deploy-freeze",
        "severity": "block",
        "description": "Deploy while a deployment freeze is active.",
    },
]


def evaluate(change: Any) -> Dict[str, Any]:
    """Judge a change dict. Never raises; garbage in -> block with reason."""
    if not isinstance(change, dict) or not change.get("action"):
        return {
            "decision": "block",
            "findings": [
                _finding(
                    "invalid-change",
                    "block",
                    "Change description must be an object with an 'action'.",
                )
            ],
        }
    findings = []
    for rule in RULES:
        try:
            finding = rule(change)
        except Exception:  # a broken rule must not crash the check
            logger.exception("policy rule %s failed", rule.__name__)
            finding = None
        if finding:
            findings.append(finding)
    severities = {f["severity"] for f in findings}
    decision = "block" if "block" in severities else "warn" if findings else "allow"
    return {"decision": decision, "findings": findings}


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def policy_rules(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "policy check disabled"}, status=404)
    return web.json_response({"rules": RULE_DESCRIPTIONS})


async def policy_check(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "policy check disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = evaluate(body)
    status = 200 if result["decision"] != "block" else 422
    return web.json_response(result, status=status)
