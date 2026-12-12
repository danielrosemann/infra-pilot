"""Focused tests for signed event webhooks (idea #36)."""

import hashlib
import hmac
import json

import event_webhooks
import pytest

# 2026-12-12T00:00:00Z
T0 = 1797033600.0


@pytest.fixture()
def isolated_store(monkeypatch, tmp_path):
    monkeypatch.setattr(event_webhooks, "STORE_PATH", str(tmp_path / "webhooks.json"))
    monkeypatch.setattr(event_webhooks, "ENABLED", True)
    return tmp_path


def _sub(**kwargs):
    view, error = event_webhooks.create_subscription(
        kwargs.pop("name", "ops"),
        kwargs.pop("url", "https://hooks.example.org/infra"),
        kwargs.pop("event_types", ["deploy.failed"]),
        now=T0,
        **kwargs,
    )
    assert error is None
    return view


class _Recorder:
    """Fake transport: records calls, replies with scripted statuses."""

    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.calls = []

    def __call__(self, url, body, headers):
        self.calls.append((url, body, headers))
        status = self.statuses.pop(0) if self.statuses else 200
        if isinstance(status, Exception):
            raise status
        return status


class TestValidation:
    def test_https_and_loopback_http_allowed(self):
        assert event_webhooks.validate_url("https://hooks.example.org/x") is None
        assert event_webhooks.validate_url("http://localhost:9999/x") is None
        assert event_webhooks.validate_url("http://127.0.0.1:9999/x") is None

    def test_plain_http_and_private_hosts_refused(self):
        assert event_webhooks.validate_url("http://hooks.example.org/x")
        assert event_webhooks.validate_url("https://169.254.169.254/latest")
        assert event_webhooks.validate_url("https://192.168.1.10/x")
        assert event_webhooks.validate_url("https://10.0.0.5/x")
        assert event_webhooks.validate_url("ftp://example.org/x")
        assert event_webhooks.validate_url("")

    def test_create_rejects_bad_fields(self, isolated_store):
        assert event_webhooks.create_subscription("", "https://e.org", ["a"])[1]
        assert event_webhooks.create_subscription("n", "https://e.org", [])[1]
        assert event_webhooks.create_subscription("n", "https://e.org", [""])[1]
        assert event_webhooks.create_subscription(
            "n", "https://e.org", ["a"], secret="short"
        )[1]


class TestSecretHandling:
    def test_secret_returned_once_then_never(self, isolated_store):
        view = _sub()
        assert len(view["secret"]) >= 32
        listed = event_webhooks.list_subscriptions()
        assert "secret" not in listed[0]
        assert "secret" not in event_webhooks.get_subscription(view["id"])

    def test_supplied_secret_is_used_for_signing(self, isolated_store):
        _sub(secret="s" * 32)
        transport = _Recorder([200])
        event_webhooks.emit("deploy.failed", {"app": "x"}, transport, now=T0)
        _, body, headers = transport.calls[0]
        expected = (
            "sha256="
            + hmac.new(
                ("s" * 32).encode(),
                ("%d\n" % int(T0)).encode() + body,
                hashlib.sha256,
            ).hexdigest()
        )
        assert headers["X-Signature-256"] == expected
        assert headers["X-Timestamp"] == str(int(T0))
        assert event_webhooks.verify(
            "s" * 32, int(T0), body, headers["X-Signature-256"]
        )
        assert not event_webhooks.verify("s" * 32, int(T0), body + b"x", expected)


class TestDelivery:
    def test_emit_matches_filter_and_wildcard(self, isolated_store):
        _sub(name="a", event_types=["deploy.failed"])
        _sub(name="b", event_types=["*"], url="https://hooks.example.org/all")
        _sub(name="c", event_types=["backup.done"], url="https://h.example.org/c")
        transport = _Recorder([200, 200])
        summaries, error = event_webhooks.emit(
            "deploy.failed", {"app": "x"}, transport, now=T0
        )
        assert error is None
        assert len(summaries) == 2
        assert all(s["status"] == "delivered" for s in summaries)
        body = json.loads(transport.calls[0][1])
        assert body["type"] == "deploy.failed"
        assert body["data"] == {"app": "x"}

    def test_failure_retries_with_backoff_then_succeeds(self, isolated_store):
        view = _sub()
        transport = _Recorder([500, 200])
        summaries, _ = event_webhooks.emit("deploy.failed", {}, transport, now=T0)
        assert summaries[0]["status"] == "pending"
        assert summaries[0]["next_attempt_at"] == T0 + 30
        # Not due yet, then due.
        assert event_webhooks.dispatch_due(transport, now=T0 + 10) == 0
        assert event_webhooks.dispatch_due(transport, now=T0 + 31) == 1
        deliveries = event_webhooks.list_deliveries(view["id"])
        assert deliveries[0]["status"] == "delivered"
        assert deliveries[0]["attempts"] == 2
        assert "body" not in deliveries[0]

    def test_exhausted_retries_mark_failed_and_count_streak(self, isolated_store):
        view = _sub()
        transport = _Recorder([ConnectionError("refused")] * 10)
        event_webhooks.emit("deploy.failed", {}, transport, now=T0)
        now = T0
        for _ in range(event_webhooks.MAX_ATTEMPTS):
            now += 7200
            event_webhooks.dispatch_due(transport, now=now)
        deliveries = event_webhooks.list_deliveries(view["id"])
        assert deliveries[0]["status"] == "failed"
        assert deliveries[0]["attempts"] == event_webhooks.MAX_ATTEMPTS
        assert event_webhooks.get_subscription(view["id"])["consecutive_failures"] == 1

    def test_auto_disable_after_threshold(self, isolated_store):
        view = _sub(failure_disable_threshold=1)
        transport = _Recorder([503] * 10)
        event_webhooks.emit("deploy.failed", {}, transport, now=T0)
        now = T0
        for _ in range(event_webhooks.MAX_ATTEMPTS):
            now += 7200
            event_webhooks.dispatch_due(transport, now=now)
        assert event_webhooks.get_subscription(view["id"])["enabled"] is False
        # Disabled subscriptions receive nothing further.
        summaries, _ = event_webhooks.emit(
            "deploy.failed", {}, _Recorder([200]), now=now + 1
        )
        assert summaries == []

    def test_test_send_bypasses_filter_but_not_disabled(self, isolated_store):
        view = _sub(event_types=["backup.done"])
        transport = _Recorder([200])
        summaries, error = event_webhooks.emit(
            "webhook.test",
            {"subscription_id": view["id"]},
            transport,
            now=T0,
            only_subscription_id=view["id"],
        )
        assert error is None
        assert len(summaries) == 1
        assert summaries[0]["status"] == "delivered"

    def test_emit_rejects_bad_input(self, isolated_store):
        assert event_webhooks.emit("", {}, _Recorder([]))[1]
        assert event_webhooks.emit("x.y", "not-a-dict", _Recorder([]))[1]
        big = {"blob": "x" * (event_webhooks.MAX_PAYLOAD_BYTES + 1)}
        assert event_webhooks.emit("x.y", big, _Recorder([]))[1]
