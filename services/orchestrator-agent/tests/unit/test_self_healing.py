"""Tests for the self-healing operator (idea #5)."""

import self_healing as healing


def _fail(op, workload="w1", times=3, now=1000.0):
    result = None
    for _ in range(times):
        result = op.evaluate(
            {"workload_id": workload, "status": "failed", "check_type": "api"},
            now=now,
        )
    return result


def test_single_failure_only_observes():
    op = healing.SelfHealingOperator()
    result = _fail(op, times=1)
    assert result["verdict"] == "degraded"
    assert result["recommended_action"] == "observe"


def test_threshold_recommends_restart_with_budget():
    op = healing.SelfHealingOperator()
    result = _fail(op)
    assert result["verdict"] == "healing"
    assert result["recommended_action"] == "restart"
    assert result["attempts_used"] == 1
    assert result["max_attempts"] == healing.MAX_ATTEMPTS


def test_cooldown_blocks_repeat_recommendation():
    op = healing.SelfHealingOperator()
    _fail(op, now=1000.0)
    result = _fail(op, times=1, now=1010.0)
    assert result["recommended_action"] == "wait"
    assert result["retry_after_seconds"] > 0
    assert result["attempts_used"] == 1
    # After the cooldown the next recommendation is allowed again.
    later = _fail(op, times=1, now=1000.0 + healing.COOLDOWN_SECONDS + 1)
    assert later["recommended_action"] == "restart"
    assert later["attempts_used"] == 2


def test_pass_resets_streak_but_not_attempt_budget():
    op = healing.SelfHealingOperator()
    _fail(op, now=1000.0)
    passed = op.evaluate({"workload_id": "w1", "status": "passed"}, now=1001.0)
    assert passed["verdict"] == "healthy"
    assert passed["consecutive_failures"] == 0
    assert passed["attempts_used"] == 1  # flapping must not refund budget
    again = _fail(op, now=1000.0 + healing.COOLDOWN_SECONDS + 1)
    assert again["recommended_action"] == "restart"
    assert again["attempts_used"] == 2


def test_budget_exhaustion_escalates():
    op = healing.SelfHealingOperator()
    now = 1000.0
    result = _fail(op, now=now)  # reach threshold, first recommendation
    assert result["recommended_action"] == "restart"
    for _ in range(healing.MAX_ATTEMPTS - 1):
        now += healing.MAX_COOLDOWN_SECONDS + 1
        result = _fail(op, times=1, now=now)
        assert result["recommended_action"] == "restart"
    now += healing.MAX_COOLDOWN_SECONDS + 1
    result = _fail(op, times=1, now=now)
    assert result["verdict"] == "escalated"
    assert result["recommended_action"] == "warn-operator"


def test_unknown_neither_counts_nor_resets():
    op = healing.SelfHealingOperator()
    _fail(op, times=2)
    unknown = op.evaluate({"workload_id": "w1", "status": "unknown"}, now=1000.0)
    assert unknown["verdict"] == "unknown"
    assert unknown["consecutive_failures"] == 2
    result = _fail(op, times=1)
    assert result["recommended_action"] == "restart"


def test_protected_workload_is_never_restarted(monkeypatch):
    monkeypatch.setattr(healing, "PROTECTED", {"keep-me"})
    op = healing.SelfHealingOperator()
    result = _fail(op, workload="keep-me")
    assert result["verdict"] == "escalated"
    assert result["recommended_action"] == "warn-operator"
    assert result["protected"] is True


def test_action_off_warns_only(monkeypatch):
    monkeypatch.setattr(healing, "ACTION", "off")
    op = healing.SelfHealingOperator()
    result = _fail(op)
    assert result["verdict"] == "degraded"
    assert result["recommended_action"] == "warn-operator"
    assert result["attempts_used"] == 0


def test_invalid_samples_and_aliases():
    op = healing.SelfHealingOperator()
    assert op.evaluate(None)["verdict"] == "invalid"
    assert op.evaluate({"status": "failed"})["verdict"] == "invalid"
    assert op.evaluate({"workload_id": "w1"})["verdict"] == "invalid"
    result = op.evaluate({"container_id": "abc", "status": "unhealthy"}, now=1.0)
    assert result["workload_id"] == "abc"
    assert result["consecutive_failures"] == 1


def test_status_carries_audit_history():
    op = healing.SelfHealingOperator()
    _fail(op)
    status = op.status()
    workload = status["workloads"]["w1"]
    assert workload["last_verdict"] == "healing"
    assert workload["attempts_used"] == 1
    assert [h["recommended_action"] for h in workload["history"]] == [
        "observe",
        "observe",
        "restart",
    ]
