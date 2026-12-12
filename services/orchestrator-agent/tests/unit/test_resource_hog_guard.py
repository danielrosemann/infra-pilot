"""Tests for the resource-hog guard (idea #95)."""

import resource_hog_guard as guard


def _feed(tracker, sample, times=3):
    result = None
    for _ in range(times):
        result = tracker.evaluate(sample)
    return result


def test_single_spike_does_not_warn():
    tracker = guard.HogTracker()
    result = tracker.evaluate({"workload_id": "w1", "cpu_percent": 99.0})
    assert result["verdict"] == "ok"
    assert result["recommended_action"] == "none"


def test_sustained_warn_then_critical():
    tracker = guard.HogTracker()
    warn = _feed(tracker, {"workload_id": "w1", "cpu_percent": 90.0})
    assert warn["verdict"] == "warn"
    assert warn["recommended_action"] == "warn-operator"
    critical = tracker.evaluate({"workload_id": "w1", "cpu_percent": 99.0})
    assert critical["verdict"] == "critical"
    # Enforcement defaults to off: warn, never throttle/stop.
    assert critical["recommended_action"] == "warn-operator"
    assert critical["findings"][0]["sustained_samples"] == 4


def test_streak_resets_below_warn():
    tracker = guard.HogTracker()
    _feed(tracker, {"workload_id": "w1", "memory_percent": 90.0}, times=2)
    tracker.evaluate({"workload_id": "w1", "memory_percent": 10.0})
    result = _feed(tracker, {"workload_id": "w1", "memory_percent": 90.0}, times=2)
    assert result["verdict"] == "ok"


def test_resource_monitor_sample_shape_accepted():
    tracker = guard.HogTracker()
    result = _feed(
        tracker,
        {
            "container_id": "abc",
            "cpu_usage": 10.0,
            "memory_usage": 96.0,
            "disk_usage": 50.0,
        },
    )
    assert result["workload_id"] == "abc"
    assert result["verdict"] == "critical"
    assert result["findings"][0]["metric"] == "memory"


def test_invalid_samples():
    tracker = guard.HogTracker()
    assert tracker.evaluate(None)["verdict"] == "invalid"
    assert tracker.evaluate({"cpu_percent": 99.0})["verdict"] == "invalid"


def test_enforcement_recommendation_is_opt_in_and_protected(monkeypatch):
    monkeypatch.setattr(guard, "ENFORCEMENT", "throttle")
    monkeypatch.setattr(guard, "PROTECTED", {"keep-me"})
    tracker = guard.HogTracker()
    hog = _feed(tracker, {"workload_id": "hog", "cpu_percent": 99.0})
    assert hog["recommended_action"] == "throttle"
    protected = _feed(tracker, {"workload_id": "keep-me", "cpu_percent": 99.0})
    assert protected["verdict"] == "critical"
    assert protected["recommended_action"] == "warn-operator"
    assert protected["protected"] is True


def test_threshold_env_override_and_inversion_guard(monkeypatch):
    monkeypatch.setenv("RESOURCE_HOG_CPU_WARN", "50")
    monkeypatch.setenv("RESOURCE_HOG_CPU_CRITICAL", "40")
    limits = guard.thresholds()
    assert limits["cpu"] == {"warn": 50.0, "critical": 50.0}
    assert limits["memory"] == {"warn": 85.0, "critical": 95.0}


def test_status_reports_streaks():
    tracker = guard.HogTracker()
    _feed(tracker, {"workload_id": "w1", "disk_percent": 90.0}, times=2)
    status = tracker.status()
    assert status["sustained_samples"] == guard.SUSTAINED_SAMPLES
    assert status["workloads"]["w1"]["streaks"]["disk"] == 2
    assert status["workloads"]["w1"]["samples"] == 2
