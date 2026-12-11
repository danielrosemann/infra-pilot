"""Tests for CLI log follow/filter (idea #78)."""

from unittest.mock import MagicMock

from cli.ipilot.commands.infrastructure import logs as logs_module


def _client_with_pages(pages):
    client = MagicMock()
    client.get_logs.side_effect = pages
    return client


class TestFollowLogs:
    def test_emits_only_new_lines_across_polls(self):
        client = _client_with_pages(
            [
                [{"id": 1, "message": "boot"}, {"id": 2, "message": "ready"}],
                [{"id": 2, "message": "ready"}, {"id": 3, "message": "request"}],
            ]
        )
        out = []
        emitted = logs_module._follow_logs(
            client, "srv-1", 50, max_polls=2, sleep=lambda s: None, emit=out.append
        )
        assert emitted == 3
        assert out == ["boot", "ready", "request"]
        client.get_logs.assert_called_with("srv-1", 50, True)

    def test_filter_keeps_only_matching_lines(self):
        client = _client_with_pages(
            [["INFO ok", "ERROR boom", {"id": 9, "message": "another error"}]]
        )
        out = []
        emitted = logs_module._follow_logs(
            client,
            "srv-1",
            50,
            filter_text="error",
            max_polls=1,
            sleep=lambda s: None,
            emit=out.append,
        )
        assert emitted == 2
        assert out == ["ERROR boom", "another error"]

    def test_non_list_result_emits_nothing(self):
        client = _client_with_pages([{"logs": []}])
        out = []
        emitted = logs_module._follow_logs(
            client, "srv-1", 50, max_polls=1, sleep=lambda s: None, emit=out.append
        )
        assert emitted == 0
        assert out == []

    def test_dict_without_message_and_id(self):
        client = _client_with_pages([[{"level": "INFO"}]])
        out = []
        logs_module._follow_logs(
            client, "srv-1", 50, max_polls=1, sleep=lambda s: None, emit=out.append
        )
        assert out == [str({"level": "INFO"})]

    def test_sleep_between_polls_uses_interval(self):
        client = _client_with_pages([[], []])
        sleeps = []
        logs_module._follow_logs(
            client,
            "srv-1",
            50,
            interval=0.25,
            max_polls=2,
            sleep=sleeps.append,
            emit=lambda line: None,
        )
        assert sleeps == [0.25]
