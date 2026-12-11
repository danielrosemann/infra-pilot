"""Focused tests for the cronjob manager (idea #45)."""

import cron_jobs
import pytest

# 2026-12-11T00:00:00Z
T0 = 1796947200.0


@pytest.fixture()
def isolated_store(monkeypatch, tmp_path):
    monkeypatch.setattr(cron_jobs, "STORE_PATH", str(tmp_path / "cron.json"))
    monkeypatch.setattr(cron_jobs, "ENABLED", True)
    return tmp_path


def _job(**kwargs):
    job, error = cron_jobs.create_job(
        kwargs.pop("name", "backup"),
        kwargs.pop("schedule", "0 * * * *"),
        kwargs.pop("target", "backup:vps-1"),
        now=T0,
        **kwargs,
    )
    assert error is None
    return job


class TestValidateSchedule:
    def test_valid_expressions_pass(self):
        assert cron_jobs.validate_schedule("*/5 * * * *") is None
        assert cron_jobs.validate_schedule("0 3 * * 1") is None

    def test_garbage_rejected(self):
        assert cron_jobs.validate_schedule("not a cron") is not None
        assert cron_jobs.validate_schedule("99 * * * *") is not None
        assert cron_jobs.validate_schedule("") is not None
        assert cron_jobs.validate_schedule(None) is not None

    def test_seconds_field_rejected(self):
        # Sub-minute jobs are the runaway-cron failure mode.
        assert cron_jobs.validate_schedule("* * * * * *") is not None


class TestCreateJob:
    def test_create_and_next_run(self, isolated_store):
        job = _job()
        assert job["next_run_at"] == T0 + 3600
        assert job["missed_runs"] == 0
        assert job["failure_alert"] is False

    def test_invalid_inputs_rejected(self, isolated_store):
        assert cron_jobs.create_job("", "* * * * *", "x")[1]
        assert cron_jobs.create_job("x", "* * * * *", "")[1]
        assert cron_jobs.create_job("x", "bogus", "y")[1]
        assert cron_jobs.create_job("x", "* * * * *", "y", overlap_policy="queue")[1]
        assert cron_jobs.create_job("x", "* * * * *", "y", max_runtime_seconds=0)[1]


class TestOverlapAndTimeout:
    def test_overlap_refused_by_default(self, isolated_store):
        job = _job()
        run, error = cron_jobs.start_run(job["id"], now=T0)
        assert error is None and run["status"] == "running"
        run2, error2 = cron_jobs.start_run(job["id"], now=T0 + 60)
        assert run2 is None and "overlap" in error2

    def test_overlap_allowed_when_configured(self, isolated_store):
        job = _job(overlap_policy="allow")
        assert cron_jobs.start_run(job["id"], now=T0)[1] is None
        assert cron_jobs.start_run(job["id"], now=T0 + 60)[1] is None

    def test_stale_run_reaped_as_timeout_and_unblocks(self, isolated_store):
        job = _job(max_runtime_seconds=600)
        run, _ = cron_jobs.start_run(job["id"], now=T0)
        # Past the runtime bound the stuck run no longer blocks the next.
        run2, error = cron_jobs.start_run(job["id"], now=T0 + 601)
        assert error is None and run2["status"] == "running"
        view = cron_jobs.get_job(job["id"], now=T0 + 601)
        assert view["consecutive_failures"] == 1
        # Finishing the reaped run is refused, not silently accepted.
        _, error = cron_jobs.finish_run(job["id"], run["id"], True, now=T0 + 602)
        assert "timeout" in error


class TestFailureAlerting:
    def test_repeated_failures_raise_alert_success_resets(self, isolated_store):
        job = _job(failure_alert_threshold=3)
        for i in range(3):
            run, _ = cron_jobs.start_run(job["id"], now=T0 + i * 3600)
            cron_jobs.finish_run(
                job["id"], run["id"], False, "boom", now=T0 + i * 3600 + 10
            )
        view = cron_jobs.get_job(job["id"], now=T0 + 3 * 3600)
        assert view["consecutive_failures"] == 3
        assert view["failure_alert"] is True
        run, _ = cron_jobs.start_run(job["id"], now=T0 + 3 * 3600)
        cron_jobs.finish_run(job["id"], run["id"], True, now=T0 + 3 * 3600 + 5)
        view = cron_jobs.get_job(job["id"], now=T0 + 3 * 3600 + 6)
        assert view["consecutive_failures"] == 0
        assert view["failure_alert"] is False


class TestMissedRuns:
    def test_missed_firings_counted_after_grace(self, isolated_store):
        job = _job(schedule="0 * * * *")  # hourly, created at T0
        # 3h10m later: firings at +1h, +2h, +3h are past grace, none ran.
        view = cron_jobs.get_job(job["id"], now=T0 + 3 * 3600 + 600)
        assert view["missed_runs"] == 3

    def test_firing_inside_grace_not_missed_yet(self, isolated_store):
        job = _job(schedule="0 * * * *")
        view = cron_jobs.get_job(job["id"], now=T0 + 3600 + 60)
        assert view["missed_runs"] == 0

    def test_run_resets_missed_anchor(self, isolated_store):
        job = _job(schedule="0 * * * *")
        run, _ = cron_jobs.start_run(job["id"], now=T0 + 3600)
        cron_jobs.finish_run(job["id"], run["id"], True, now=T0 + 3610)
        view = cron_jobs.get_job(job["id"], now=T0 + 3600 + 600)
        assert view["missed_runs"] == 0


class TestStore:
    def test_delete_and_unknown_job(self, isolated_store):
        job = _job()
        assert cron_jobs.delete_job(job["id"]) is True
        assert cron_jobs.get_job(job["id"]) is None
        assert cron_jobs.delete_job(job["id"]) is False
        assert cron_jobs.start_run("nope")[1] == "unknown job"
