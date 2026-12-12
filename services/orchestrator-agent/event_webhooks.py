"""Signed event webhooks (idea #36, ``ufo-sighting-webhook``).

Subscriptions receive selected operational events as signed HTTP POSTs.
The signature mirrors the inbound GitOps webhook format so receivers
can verify both directions with one recipe:

    X-Signature-256: sha256=<hex HMAC-SHA256(secret, "{X-Timestamp}\\n{body}")>

Every delivery attempt is logged on the subscription; failed deliveries
retry with exponential backoff up to ``MAX_ATTEMPTS`` and a subscription
that keeps failing is auto-disabled instead of hammering a dead endpoint
forever. Retries are driven by ``dispatch_due`` (a periodic task in
``webhook_server.start_webhook_server``, plus an explicit dispatch route);
there is no hidden thread in this module.

SSRF guard: subscription URLs must be https, except loopback http for
local development. Literal private/link-local IPs are refused; hostnames
are not resolved here, so DNS-rebinding defence belongs to the egress
layer, not this registry.
"""

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

ENABLED = os.getenv("EVENT_WEBHOOKS_ENABLED", "false").lower() == "true"
STORE_PATH = os.getenv(
    "EVENT_WEBHOOKS_STORE",
    os.path.join(os.path.dirname(__file__), "event_webhooks.json"),
)

MAX_ATTEMPTS = 5
BACKOFF_BASE_SECONDS = 30
BACKOFF_CAP_SECONDS = 3600
DELIVERY_TIMEOUT_SECONDS = 5
MAX_DELIVERIES_KEPT = 50
DEFAULT_FAILURE_DISABLE_THRESHOLD = 10
MAX_PAYLOAD_BYTES = 64 * 1024

# transport(url, body_bytes, headers) -> HTTP status code; raises on
# connection-level failure. Injectable so tests never touch the network.
Transport = Callable[[str, bytes, Dict[str, str]], int]


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("event_webhooks", default=False)
    except Exception:
        return False


# --- validation -----------------------------------------------------------


def validate_url(url: Any) -> Optional[str]:
    """Return an error message, or None when the URL may be subscribed."""
    if not isinstance(url, str) or not url.strip():
        return "url required"
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return "url must be an absolute http(s) URL"
    host = parsed.hostname.lower()
    if host == "localhost":
        return None
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        addr = None
    if addr is not None:
        if addr.is_loopback:
            return None
        if addr.is_private or addr.is_link_local or addr.is_reserved:
            return "url host must not be a private/link-local address"
    if parsed.scheme != "https":
        return "url must use https (http only for loopback)"
    return None


def validate_event_types(event_types: Any) -> Optional[str]:
    if not isinstance(event_types, list) or not event_types:
        return "event_types must be a non-empty list"
    for entry in event_types:
        if not isinstance(entry, str) or not entry.strip():
            return "event_types entries must be non-empty strings"
    return None


def _matches(subscription: Dict[str, Any], event_type: str) -> bool:
    types = subscription["event_types"]
    return "*" in types or event_type in types


# --- persistence (JSON file, same pattern as cron_jobs) -------------------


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


# --- signing ----------------------------------------------------------------


def sign(secret: str, timestamp: int, body: bytes) -> str:
    """GitOps-compatible signature header value for one delivery."""
    digest = hmac.new(
        secret.encode(), ("%d\n" % timestamp).encode() + body, hashlib.sha256
    ).hexdigest()
    return "sha256=" + digest


def verify(secret: str, timestamp: int, body: bytes, header: str) -> bool:
    return hmac.compare_digest(header or "", sign(secret, timestamp, body))


# --- subscription lifecycle -------------------------------------------------


def create_subscription(
    name: Any,
    url: Any,
    event_types: Any,
    secret: Any = None,
    failure_disable_threshold: Any = DEFAULT_FAILURE_DISABLE_THRESHOLD,
    now: Optional[float] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Register a subscription. Returns (view_with_secret_once, error).

    The secret is generated when not supplied and returned exactly once,
    in this response; stored views never carry it again.
    """
    if not isinstance(name, str) or not name.strip():
        return None, "name required"
    error = validate_url(url) or validate_event_types(event_types)
    if error:
        return None, error
    if secret is not None and (not isinstance(secret, str) or len(secret) < 16):
        return None, "secret must be at least 16 characters"
    try:
        threshold = int(failure_disable_threshold)
    except (TypeError, ValueError):
        return None, "failure_disable_threshold must be an integer"
    if threshold < 0:
        return None, "failure_disable_threshold must be >= 0 (0 = never)"

    now = time.time() if now is None else now
    sub = {
        "id": uuid.uuid4().hex[:12],
        "name": name.strip()[:64],
        "url": url.strip(),
        "event_types": [entry.strip() for entry in event_types],
        "secret": secret or secrets.token_hex(32),
        "enabled": True,
        "failure_disable_threshold": threshold,
        "consecutive_failures": 0,
        "created_at": now,
        "deliveries": [],
    }
    data = _load_all()
    data[sub["id"]] = sub
    _save_all(data)
    logger.info("event webhook created: %s -> %s", sub["id"], sub["url"])
    view = public_view(sub)
    view["secret"] = sub["secret"]
    return view, None


def public_view(sub: Dict[str, Any]) -> Dict[str, Any]:
    deliveries = sub["deliveries"]
    return {
        "id": sub["id"],
        "name": sub["name"],
        "url": sub["url"],
        "event_types": sub["event_types"],
        "enabled": sub["enabled"],
        "failure_disable_threshold": sub["failure_disable_threshold"],
        "consecutive_failures": sub["consecutive_failures"],
        "created_at": sub["created_at"],
        "pending_deliveries": sum(1 for d in deliveries if d["status"] == "pending"),
        "last_delivery": deliveries[-1] if deliveries else None,
    }


def list_subscriptions() -> List[Dict[str, Any]]:
    return [public_view(sub) for sub in _load_all().values()]


def get_subscription(sub_id: str) -> Optional[Dict[str, Any]]:
    sub = _load_all().get(sub_id)
    return public_view(sub) if sub else None


def delete_subscription(sub_id: str) -> bool:
    data = _load_all()
    if sub_id not in data:
        return False
    del data[sub_id]
    _save_all(data)
    logger.info("event webhook deleted: %s", sub_id)
    return True


def list_deliveries(sub_id: str) -> Optional[List[Dict[str, Any]]]:
    sub = _load_all().get(sub_id)
    if sub is None:
        return None
    return [
        {key: value for key, value in d.items() if key != "body"}
        for d in sub["deliveries"]
    ]


# --- delivery -----------------------------------------------------------------


def _default_transport(url: str, body: bytes, headers: Dict[str, str]) -> int:
    # Scheme is restricted by validate_subscription_url (https, or
    # loopback http for local development) before a subscription can
    # exist, so urlopen never sees file:/custom schemes here.
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(  # nosec B310
            request, timeout=DELIVERY_TIMEOUT_SECONDS
        ) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def _backoff_seconds(attempt: int) -> float:
    return min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)))


def _attempt(
    sub: Dict[str, Any],
    delivery: Dict[str, Any],
    transport: Transport,
    now: float,
) -> None:
    body = delivery["body"].encode()
    timestamp = int(now)
    headers = {
        "Content-Type": "application/json",
        "X-Timestamp": str(timestamp),
        "X-Signature-256": sign(sub["secret"], timestamp, body),
        "X-Event-Type": delivery["event_type"],
        "X-Delivery-Id": delivery["id"],
    }
    delivery["attempts"] += 1
    delivery["last_attempt_at"] = now
    try:
        status = transport(sub["url"], body, headers)
        error = None if 200 <= status < 300 else "HTTP %d" % status
    except Exception as exc:  # connection-level failure: retry like a 5xx
        status, error = None, str(exc)[:256]
    delivery["last_status"] = status
    delivery["last_error"] = error
    if error is None:
        delivery["status"] = "delivered"
        delivery["next_attempt_at"] = None
        sub["consecutive_failures"] = 0
        return
    if delivery["attempts"] >= MAX_ATTEMPTS:
        delivery["status"] = "failed"
        delivery["next_attempt_at"] = None
        sub["consecutive_failures"] += 1
        threshold = sub["failure_disable_threshold"]
        if threshold and sub["consecutive_failures"] >= threshold and sub["enabled"]:
            sub["enabled"] = False
            logger.warning(
                "event webhook %s auto-disabled after %d failed deliveries",
                sub["id"],
                sub["consecutive_failures"],
            )
    else:
        delivery["status"] = "pending"
        delivery["next_attempt_at"] = now + _backoff_seconds(delivery["attempts"])


def emit(
    event_type: Any,
    payload: Any,
    transport: Optional[Transport] = None,
    now: Optional[float] = None,
    only_subscription_id: Optional[str] = None,
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    """Fan one event out to matching enabled subscriptions, first attempt now.

    ``only_subscription_id`` targets one subscription and bypasses its
    event-type filter (the test-send path); the enabled check still
    applies. Returns (delivery summaries without bodies, error).
    """
    if not isinstance(event_type, str) or not event_type.strip():
        return None, "event_type required"
    if not isinstance(payload, dict):
        return None, "payload must be an object"
    now = time.time() if now is None else now
    transport = transport or _default_transport
    event = {
        "id": uuid.uuid4().hex,
        "type": event_type.strip(),
        "created_at": now,
        "data": payload,
    }
    body = json.dumps(event, sort_keys=True)
    if len(body.encode()) > MAX_PAYLOAD_BYTES:
        return None, "payload too large"
    data = _load_all()
    summaries = []
    for sub in data.values():
        if not sub["enabled"]:
            continue
        if only_subscription_id is not None:
            if sub["id"] != only_subscription_id:
                continue
        elif not _matches(sub, event["type"]):
            continue
        delivery = {
            "id": uuid.uuid4().hex[:12],
            "event_id": event["id"],
            "event_type": event["type"],
            "body": body,
            "status": "pending",
            "attempts": 0,
            "created_at": now,
            "last_attempt_at": None,
            "next_attempt_at": now,
            "last_status": None,
            "last_error": None,
        }
        _attempt(sub, delivery, transport, now)
        sub["deliveries"] = (sub["deliveries"] + [delivery])[-MAX_DELIVERIES_KEPT:]
        summaries.append(
            {key: value for key, value in delivery.items() if key != "body"}
            | {"subscription_id": sub["id"]}
        )
    _save_all(data)
    return summaries, None


def dispatch_due(
    transport: Optional[Transport] = None, now: Optional[float] = None
) -> int:
    """Retry every pending delivery whose backoff has elapsed. Returns count."""
    now = time.time() if now is None else now
    transport = transport or _default_transport
    data = _load_all()
    attempted = 0
    for sub in data.values():
        for delivery in sub["deliveries"]:
            if delivery["status"] != "pending":
                continue
            if (delivery["next_attempt_at"] or 0) > now:
                continue
            _attempt(sub, delivery, transport, now)
            attempted += 1
    if attempted:
        _save_all(data)
    return attempted


# --- aiohttp handlers (registered in webhook_server.py) ---------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _disabled() -> Any:
    from aiohttp import web

    return web.json_response({"error": "event webhooks disabled"}, status=404)


async def webhook_list(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    return web.json_response(list_subscriptions())


async def webhook_create(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    view, error = create_subscription(
        body.get("name"),
        body.get("url"),
        body.get("event_types"),
        body.get("secret"),
        body.get("failure_disable_threshold", DEFAULT_FAILURE_DISABLE_THRESHOLD),
    )
    if error:
        return web.json_response({"error": error}, status=400)
    return web.json_response(view, status=201)


async def webhook_detail(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    view = get_subscription(request.match_info["sub_id"])
    if view is None:
        return web.json_response({"error": "unknown subscription"}, status=404)
    return web.json_response(view)


async def webhook_delete(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    if not delete_subscription(request.match_info["sub_id"]):
        return web.json_response({"error": "unknown subscription"}, status=404)
    return web.json_response({"deleted": True})


async def webhook_deliveries(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    deliveries = list_deliveries(request.match_info["sub_id"])
    if deliveries is None:
        return web.json_response({"error": "unknown subscription"}, status=404)
    return web.json_response(deliveries)


async def webhook_test(request) -> Any:  # type: ignore[no-untyped-def]
    """Send a ``webhook.test`` event to one subscription, ignoring its filter."""
    import asyncio

    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    sub_id = request.match_info["sub_id"]
    if get_subscription(sub_id) is None:
        return web.json_response({"error": "unknown subscription"}, status=404)
    summaries, error = await asyncio.to_thread(
        emit,
        "webhook.test",
        {"subscription_id": sub_id},
        None,
        None,
        sub_id,
    )
    if error:
        return web.json_response({"error": error}, status=400)
    mine = [s for s in summaries or [] if s["subscription_id"] == sub_id]
    if not mine:
        return web.json_response(
            {"error": "subscription disabled; test not sent"}, status=409
        )
    return web.json_response(mine[0], status=201)


async def event_emit(request) -> Any:  # type: ignore[no-untyped-def]
    import asyncio

    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    summaries, error = await asyncio.to_thread(
        emit, body.get("event_type"), body.get("payload", {})
    )
    if error:
        return web.json_response({"error": error}, status=400)
    return web.json_response({"deliveries": summaries}, status=201)


async def webhook_dispatch(request) -> Any:  # type: ignore[no-untyped-def]
    import asyncio

    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    attempted = await asyncio.to_thread(dispatch_due)
    return web.json_response({"attempted": attempted})
