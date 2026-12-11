"""Focused tests for the Living Fleet mood engine and creature store."""

import fleet_collect
import living_fleet
import pytest


@pytest.fixture()
def isolated_store(monkeypatch, tmp_path):
    """Point the JSON store at a temp file so tests never touch real data."""
    monkeypatch.setattr(living_fleet, "STORE_PATH", str(tmp_path / "legacy.json"))
    monkeypatch.setattr(living_fleet, "ENABLED", True)
    return tmp_path


class TestComputeMood:
    def test_ghost_wins_over_everything(self):
        vitals = {"health": 100, "energy": 100, "hunger": 100}
        assert (
            living_fleet.compute_mood(vitals, {"running": True}, down_minutes=400)
            == "ghost"
        )

    def test_confirmed_stopped_is_sick_never_thriving(self):
        vitals = {
            "health": 100,
            "energy": 100,
            "hunger": 100,
            "hygiene": 100,
            "morale": 100,
        }
        assert living_fleet.compute_mood(vitals, {"running": False}) == "sick"

    def test_unknown_running_state_can_thrive(self):
        vitals = {"health": 90, "energy": 90, "hunger": 90, "hygiene": 90, "morale": 90}
        assert living_fleet.compute_mood(vitals, {}) == "thriving"

    def test_all_unknown_vitals_is_content(self):
        vitals = {k: None for k in living_fleet.VITAL_FNS}
        assert living_fleet.compute_mood(vitals, {}) == "content"

    def test_failed_healthcheck_is_sick(self):
        assert (
            living_fleet.compute_mood({"health": None}, {"healthcheck_ok": False})
            == "sick"
        )

    def test_stale_deploy_is_hungry(self):
        vitals = {k: None for k in living_fleet.VITAL_FNS} | {"hunger": 10}
        assert living_fleet.compute_mood(vitals, {}) == "hungry"


class TestVitals:
    def test_no_signals_means_no_scores(self):
        assert all(v is None for v in living_fleet.compute_vitals({}).values())

    def test_restarts_drag_health_down(self):
        assert living_fleet.vital_health({"restart_count_24h": 0}) == 100
        assert living_fleet.vital_health({"restart_count_24h": 4}) < 50


class TestStore:
    def test_birth_only_on_healthy_first_sighting(self, isolated_store):
        view = living_fleet.refresh("sick-arrival", {"running": False})
        assert view["mood"] == "sick"
        assert "sick-arrival" not in living_fleet._load_all()

    def test_healthy_first_sighting_births_and_persists(self, isolated_store):
        view = living_fleet.refresh("w1", {"running": True, "display_name": "api"})
        assert view["display_name"] == "api"
        assert view["stage"] == "egg"
        assert living_fleet._load_all()["w1"]["display_name"] == "api"

    def test_rename_rejects_non_string_names(self, isolated_store):
        living_fleet.refresh("w1", {"running": True})
        assert living_fleet.rename("w1", None) is None
        assert living_fleet.rename("w1", "   ") is None
        assert living_fleet.rename("unknown", "x") is None

    def test_rename_accepts_valid_name(self, isolated_store):
        living_fleet.refresh("w1", {"running": True})
        view = living_fleet.rename("w1", "Sir Deploys-a-Lot")
        assert view is not None
        assert view["display_name"] == "Sir Deploys-a-Lot"

    def test_legacy_json_imports_once(self, isolated_store, tmp_path):
        import json

        legacy = {
            "old": {
                "workload_id": "old",
                "display_name": "old",
                "born_at": 0,
                "retired": False,
                "down_since": None,
                "vitals": {},
                "mood": "content",
                "stage": "adult",
            }
        }
        (tmp_path / "legacy.json").write_text(json.dumps(legacy))
        assert living_fleet._load_all()["old"]["stage"] == "adult"

    def test_explanation_traces_raw_signals(self, isolated_store):
        view = living_fleet.refresh("w1", {"running": True, "restart_count_24h": 2})
        by_vital = {e["vital"]: e for e in view["explanation"]}
        assert by_vital["health"]["signals"]["restart_count_24h"] == 2


class TestIdentity:
    """Plan §2.1: creature identity is the workload, not the container."""

    def test_refresh_records_current_container_id(self, isolated_store):
        view = living_fleet.refresh(
            "w1", {"running": True, "container_id": "c-1", "display_name": "api"}
        )
        assert view["container_id"] == "c-1"
        assert living_fleet._load_all()["w1"]["container_id"] == "c-1"

    def test_rebuild_keeps_creature_and_updates_container(self, isolated_store):
        living_fleet.refresh("w1", {"running": True, "container_id": "c-1"})
        born_at = living_fleet._load_all()["w1"]["born_at"]
        living_fleet.rename("w1", "Sir Deploys-a-Lot")
        # Container rebuilt: same workload id, new container id.
        view = living_fleet.refresh("w1", {"running": True, "container_id": "c-2"})
        assert view["container_id"] == "c-2"
        assert view["display_name"] == "Sir Deploys-a-Lot"
        assert living_fleet._load_all()["w1"]["born_at"] == born_at

    def test_adopt_rekeys_and_preserves_history(self, isolated_store):
        # Creature born before workload ids existed: keyed by container id.
        living_fleet.refresh(
            "c-1", {"running": True, "container_id": "c-1", "display_name": "api"}
        )
        born_at = living_fleet._load_all()["c-1"]["born_at"]
        assert living_fleet.adopt("c-1", "w1") is True
        data = living_fleet._load_all()
        assert "c-1" not in data
        assert data["w1"]["workload_id"] == "w1"
        assert data["w1"]["container_id"] == "c-1"
        assert data["w1"]["display_name"] == "api"
        assert data["w1"]["born_at"] == born_at

    def test_adopt_noops(self, isolated_store):
        living_fleet.refresh("w1", {"running": True})
        assert living_fleet.adopt("missing", "w2") is False
        assert living_fleet.adopt("w1", "w1") is False
        living_fleet.refresh("w2", {"running": True})
        assert living_fleet.adopt("w1", "w2") is False
        assert set(living_fleet._load_all()) == {"w1", "w2"}

    def test_retire_missing_and_refresh_unretires(self, isolated_store):
        living_fleet.refresh("w1", {"running": True})
        living_fleet.refresh("w2", {"running": True})
        assert living_fleet.retire_missing({"w1"}) == 1
        data = living_fleet._load_all()
        assert data["w1"]["retired"] is False
        assert data["w2"]["retired"] is True
        # Already retired: not counted again.
        assert living_fleet.retire_missing({"w1"}) == 0
        # Workload seen again: it was not permanently deleted.
        view = living_fleet.refresh("w2", {"running": True})
        assert view["retired"] is False


class TestResolveWorkloadId:
    def test_existing_workload_id_is_kept(self, isolated_store):
        record = {"workload_id": "w1"}
        assert fleet_collect.resolve_workload_id(record, "c-1") == ("w1", False)
        assert record == {"workload_id": "w1"}

    def test_missing_id_is_minted_and_creature_adopted(self, isolated_store):
        living_fleet.refresh("c-1", {"running": True, "display_name": "api"})
        record = {"status": "running"}
        workload_id, minted = fleet_collect.resolve_workload_id(record, "c-1")
        assert minted is True
        assert record["workload_id"] == workload_id
        assert workload_id != "c-1"
        data = living_fleet._load_all()
        assert "c-1" not in data
        assert data[workload_id]["display_name"] == "api"

    def test_invalid_id_is_replaced(self, isolated_store):
        for bad in (None, "", 42):
            record = {"workload_id": bad}
            workload_id, minted = fleet_collect.resolve_workload_id(record, "c-1")
            assert minted is True
            assert record["workload_id"] == workload_id

    def test_non_dict_record_keeps_legacy_keying(self, isolated_store):
        assert fleet_collect.resolve_workload_id(None, "c-1") == ("c-1", False)
