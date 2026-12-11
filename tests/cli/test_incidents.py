"""Unit tests for the `ipilot incident` command group."""

import importlib
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner


@pytest.fixture
def client():
    return MagicMock()


@pytest.fixture
def runner(client, monkeypatch, tmp_path):
    module = importlib.import_module("cli.ipilot.commands.incidents")
    monkeypatch.setattr(module, "_get_client", lambda ctx: client)
    config_dir = tmp_path / ".ipilot"
    monkeypatch.setattr("cli.ipilot.config.CONFIG_DIR", str(config_dir))
    monkeypatch.setattr(
        "cli.ipilot.config.CONFIG_FILE", str(config_dir / "config.json")
    )
    return CliRunner()


@pytest.fixture
def invoke(runner):
    from cli.ipilot.main import app as main_app

    return lambda args, **kwargs: runner.invoke(main_app, args, **kwargs)


class TestIncidents:
    def test_list_dict_response(self, client, invoke):
        client.list_incidents.return_value = {"incidents": [{"id": "inc-1"}]}
        result = invoke(["incident", "list"])
        assert result.exit_code == 0, result.output
        client.list_incidents.assert_called_once_with(status=None, service=None)

    def test_list_plain_list_response(self, client, invoke):
        client.list_incidents.return_value = [{"id": "inc-1"}]
        result = invoke(["incident", "list", "--status", "open"])
        assert result.exit_code == 0, result.output
        client.list_incidents.assert_called_once_with(status="open", service=None)

    def test_show(self, client, invoke):
        client.get_incident.return_value = {"id": "inc-1"}
        result = invoke(["incident", "show", "inc-1"])
        assert result.exit_code == 0, result.output
        client.get_incident.assert_called_once_with("inc-1")

    def test_create(self, client, invoke):
        client.create_incident.return_value = {"id": "inc-1"}
        result = invoke(
            ["incident", "create", "payments", "checkout 500s", "--severity", "critical"]
        )
        assert result.exit_code == 0, result.output
        client.create_incident.assert_called_once_with(
            "payments", "checkout 500s", "critical", "", ""
        )

    def test_ack(self, client, invoke):
        client.set_incident_status.return_value = {"id": "inc-1"}
        result = invoke(["incident", "ack", "inc-1"])
        assert result.exit_code == 0, result.output
        client.set_incident_status.assert_called_once_with(
            "inc-1", "acknowledged", actor=""
        )

    def test_resolve(self, client, invoke):
        client.set_incident_status.return_value = {"id": "inc-1"}
        result = invoke(["incident", "resolve", "inc-1", "--note", "hotfix deployed"])
        assert result.exit_code == 0, result.output
        client.set_incident_status.assert_called_once_with(
            "inc-1", "resolved", note="hotfix deployed", actor=""
        )

    def test_note(self, client, invoke):
        client.add_incident_note.return_value = {"id": "inc-1"}
        result = invoke(["incident", "note", "inc-1", "still investigating"])
        assert result.exit_code == 0, result.output
        client.add_incident_note.assert_called_once_with(
            "inc-1", "still investigating", ""
        )

    def test_assign(self, client, invoke):
        client.assign_incident.return_value = {"id": "inc-1"}
        result = invoke(["incident", "assign", "inc-1", "daniel"])
        assert result.exit_code == 0, result.output
        client.assign_incident.assert_called_once_with("inc-1", "daniel", "")

    def test_escalate(self, client, invoke):
        client.escalate_incident.return_value = {"id": "inc-1"}
        result = invoke(["incident", "escalate", "inc-1"])
        assert result.exit_code == 0, result.output
        client.escalate_incident.assert_called_once_with("inc-1", "", False)

    def test_postmortem(self, client, invoke):
        client.get_postmortem_draft.return_value = {"draft": "# postmortem"}
        result = invoke(["incident", "postmortem", "inc-1"])
        assert result.exit_code == 0, result.output
        client.get_postmortem_draft.assert_called_once_with("inc-1")


class TestGetClient:
    def test_builds_from_config(self, monkeypatch):
        module = importlib.import_module("cli.ipilot.commands.incidents")
        monkeypatch.setattr(
            module, "load_config", lambda profile=None: {"api_url": "http://x", "token": "t"}
        )
        fake = MagicMock()
        monkeypatch.setattr(module, "ApiClient", lambda url, token: fake)
        ctx = MagicMock()
        ctx.obj = {"profile": None}
        assert module._get_client(ctx) is fake


class FakeSession:
    headers = {}

    def __init__(self):
        self.calls = []

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        response = MagicMock()
        response.status_code = 200
        response.content = b"{}"
        response.json.return_value = {}
        response.text = "{}"
        response.raise_for_status.return_value = None
        return response


@pytest.fixture
def api():
    from cli.ipilot import client as client_module

    api = client_module.ApiClient("http://localhost:3001", "tok")
    api.session = FakeSession()
    return api


class TestIncidentClient:
    def test_list_incidents_paths(self, api):
        api.list_incidents()
        api.list_incidents(status="open", service="payments")
        urls = [c[0][1] for c in api.session.calls]
        assert urls == [
            "http://localhost:3001/api/v1/incidents",
            "http://localhost:3001/api/v1/incidents?status=open&service=payments",
        ]

    def test_incident_methods(self, api):
        api.get_incident("inc-1")
        api.create_incident("payments", "checkout 500s")
        api.set_incident_status("inc-1", "resolved", note="hotfix", actor="daniel")
        api.add_incident_note("inc-1", "update", "daniel")
        api.assign_incident("inc-1", "daniel", "ops")
        api.escalate_incident("inc-1", "daniel", True)
        api.get_postmortem_draft("inc-1")
        calls = [(c[0][0], c[0][1], c[1].get("json")) for c in api.session.calls]
        assert calls == [
            ("GET", "http://localhost:3001/api/v1/incidents/inc-1", None),
            (
                "POST",
                "http://localhost:3001/api/v1/incidents",
                {
                    "service": "payments",
                    "title": "checkout 500s",
                    "severity": "medium",
                    "runbook": "",
                    "reporter": "",
                },
            ),
            (
                "POST",
                "http://localhost:3001/api/v1/incidents/inc-1/status",
                {"status": "resolved", "note": "hotfix", "actor": "daniel"},
            ),
            (
                "POST",
                "http://localhost:3001/api/v1/incidents/inc-1/notes",
                {"note": "update", "actor": "daniel"},
            ),
            (
                "POST",
                "http://localhost:3001/api/v1/incidents/inc-1/assign",
                {"owner": "daniel", "actor": "ops"},
            ),
            (
                "POST",
                "http://localhost:3001/api/v1/incidents/inc-1/escalate",
                {"actor": "daniel", "force": True},
            ),
            ("GET", "http://localhost:3001/api/v1/incidents/inc-1/postmortem", None),
        ]
