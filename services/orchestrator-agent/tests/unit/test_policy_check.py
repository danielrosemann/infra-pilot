"""Tests for the rule-based policy check (idea #9)."""

import policy_check


def test_safe_change_is_allowed():
    result = policy_check.evaluate(
        {
            "action": "deploy",
            "image": "nginx:1.27.3",
            "memory_limit": "512m",
            "ports": [{"host_port": 8080, "bind": "127.0.0.1"}],
        }
    )
    assert result == {"decision": "allow", "findings": []}


def test_invalid_change_blocks():
    for bad in (None, "deploy", {}, {"action": ""}):
        result = policy_check.evaluate(bad)
        assert result["decision"] == "block"
        assert result["findings"][0]["rule"] == "invalid-change"


def test_destructive_without_snapshot_blocks():
    result = policy_check.evaluate({"action": "delete", "take_safety_snapshot": False})
    assert result["decision"] == "block"
    assert result["findings"][0]["rule"] == "destructive-without-snapshot"
    # Default (snapshot on) is fine.
    assert policy_check.evaluate({"action": "delete"})["decision"] == "allow"


def test_privileged_blocks():
    result = policy_check.evaluate(
        {"action": "deploy", "privileged": True, "memory_limit": "1g"}
    )
    assert result["decision"] == "block"
    assert any(f["rule"] == "privileged-container" for f in result["findings"])


def test_host_network_and_unpinned_image_warn():
    result = policy_check.evaluate(
        {
            "action": "deploy",
            "network_mode": "host",
            "image": "redis",
            "memory_limit": "256m",
        }
    )
    assert result["decision"] == "warn"
    rules = {f["rule"] for f in result["findings"]}
    assert rules == {"host-network", "unpinned-image"}


def test_pinned_images_pass():
    for image in ("redis:7.4", "ghcr.io/x/y@sha256:abc", "localhost:5000/app:1.0"):
        result = policy_check.evaluate(
            {"action": "deploy", "image": image, "cpu_limit": "0.5"}
        )
        assert result["decision"] == "allow", image


def test_sensitive_public_port_blocks_but_localhost_ok():
    result = policy_check.evaluate(
        {
            "action": "deploy",
            "memory_limit": "1g",
            "ports": [{"host_port": 5432, "bind": "0.0.0.0"}],
        }
    )
    assert result["decision"] == "block"
    assert result["findings"][0]["rule"] == "sensitive-public-port"
    ok = policy_check.evaluate(
        {
            "action": "deploy",
            "memory_limit": "1g",
            "ports": [{"host_port": 5432, "bind": "127.0.0.1"}],
        }
    )
    assert ok["decision"] == "allow"


def test_plaintext_secret_env_warns_without_values():
    result = policy_check.evaluate(
        {
            "action": "deploy",
            "memory_limit": "1g",
            "env": {"DB_PASSWORD": "hunter2", "MODE": "prod"},
        }
    )
    assert result["decision"] == "warn"
    finding = result["findings"][0]
    assert finding["rule"] == "plaintext-secret-env"
    assert "DB_PASSWORD" in finding["reason"]
    assert "hunter2" not in finding["reason"]


def test_missing_resource_limits_warns_on_deploy_only():
    result = policy_check.evaluate({"action": "deploy", "image": "app:1.0"})
    assert result["decision"] == "warn"
    assert result["findings"][0]["rule"] == "missing-resource-limits"
    assert policy_check.evaluate({"action": "restart"})["decision"] == "allow"


def test_deploy_freeze_blocks(monkeypatch):
    monkeypatch.setenv("DEPLOY_FREEZE", "1")
    result = policy_check.evaluate(
        {"action": "deploy", "image": "app:1.0", "memory_limit": "1g"}
    )
    assert result["decision"] == "block"
    assert any(f["rule"] == "deploy-freeze" for f in result["findings"])
    override = policy_check.evaluate(
        {
            "action": "deploy",
            "image": "app:1.0",
            "memory_limit": "1g",
            "freeze_override": True,
        }
    )
    assert override["decision"] == "allow"


def test_block_beats_warn():
    result = policy_check.evaluate(
        {"action": "deploy", "privileged": True, "image": "redis"}
    )
    assert result["decision"] == "block"
    severities = {f["severity"] for f in result["findings"]}
    assert severities == {"block", "warn"}
