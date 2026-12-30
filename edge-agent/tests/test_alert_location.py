from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from roamerx_edge.alert_bridge import AlertBridge
from roamerx_edge.alert_location import capture_alert_location
from roamerx_edge.app import EdgeAgentApplication


NOW = 1800000000.0


def fixtures():
    diagnostics = {
        "raw_pose": {"x": 4, "y": 1, "yaw": 0, "localization_status": "normal",
                     "sampled_at": datetime.fromtimestamp(NOW, timezone.utc).isoformat()},
        "raw_rtk": {"latitude": 31.2, "longitude": 121.4, "quality": "fixed",
                    "sample_age_seconds": 0.1, "received_at": NOW - 0.2},
    }
    telemetry = SimpleNamespace(
        robot=SimpleNamespace(current_map_id="map-1", current_map_version="v1"),
        localization_diagnostics=lambda: diagnostics,
        latest_pose=lambda: SimpleNamespace(x=4, y=1, yaw=0),
    )
    context = SimpleNamespace(
        task_execution_id="task-1", state="running", current_waypoint_index=1,
        route_snapshot={"map": {"map_id": "map-1", "map_name": "东区"}, "route_name": "巡检线",
                        "waypoints": [{"x": 0, "y": 0, "name": "A"}, {"x": 10, "y": 0, "name": "B"}]},
    )
    return telemetry, SimpleNamespace(context=context), diagnostics


def test_navigation_snapshot_contains_distances_and_is_immutable():
    telemetry, executor, diagnostics = fixtures()
    snapshot = capture_alert_location(telemetry, executor, now=NOW)
    assert snapshot["map_name"] == "东区"
    assert snapshot["nearest_waypoint"]["name"] == "A"
    assert snapshot["segment"]["along_m"] == 4
    assert snapshot["segment"]["remaining_m"] == 6
    assert snapshot["segment"]["cross_track_m"] == 1
    assert "A至B航段" in snapshot["location_description"]
    assert snapshot["rtk"]["sample_age_seconds"] == pytest.approx(0.3)
    executor.context.route_snapshot["waypoints"][0]["name"] = "changed"
    diagnostics["raw_rtk"]["latitude"] = 50
    assert snapshot["nearest_waypoint"]["name"] == "A"
    assert snapshot["rtk"]["latitude"] == 31.2


def test_alert_freezes_detailed_address_and_nearby_units_from_the_same_coordinate():
    telemetry, executor, _ = fixtures()
    position = {"latitude": 31.2, "longitude": 121.4, "source": "cellular", "status": "valid",
                "coordinate_system": "WGS84", "sampled_at": NOW, "accuracy_m": 104.5}
    description = {"status": "valid", "coordinate_key": "31.200,121.400", "provider": "google",
                   "formatted_address": "上海市浦东新区示例路10号", "road": "示例路", "street_number": "10号",
                   "units": [{"name": "示例研究院", "address": "示例路12号", "distance_m": 169}]}
    telemetry.geo_tracker = object()
    telemetry.update_geo_location = lambda: {"selected": position, "description": description}
    snapshot = capture_alert_location(telemetry, executor, now=NOW)
    assert "示例路10号" in snapshot["location_description"]
    assert "示例研究院" in snapshot["location_description"]
    assert "104.5" in snapshot["location_description"]
    assert "A至B航段" in snapshot["location_description"]
    description["formatted_address"] = "later address"
    description["units"][0]["name"] = "later unit"
    assert snapshot["geo_description"]["units"][0]["name"] == "示例研究院"
    description["coordinate_key"] = "40.000,116.000"
    mismatched = capture_alert_location(telemetry, executor, now=NOW)
    assert "geo_description" not in mismatched
    assert "later address" not in mismatched["location_description"]


def test_crossing_route_uses_current_target_and_return_direction():
    telemetry, executor, _ = fixtures()
    executor.context.route_snapshot["waypoints"] += [{"x": 10, "y": 0, "name": "C"}, {"x": 0, "y": 0, "name": "D"}]
    executor.context.current_waypoint_index = 3
    snapshot = capture_alert_location(telemetry, executor, now=NOW)
    assert snapshot["segment"]["start"]["name"] == "C"
    assert snapshot["segment"]["end"]["name"] == "D"
    assert snapshot["segment"]["along_m"] == 6


@pytest.mark.parametrize("changes", [
    {"received_at": NOW - 30}, {"quality": "invalid"}, {"latitude": float("nan")},
    {"longitude": 181}, {"sample_age_seconds": 10}, {"fix_status": -1},
    {"measurement_time_valid": False}, {"received_at": NOW + 20},
])
def test_invalid_or_stale_rtk_has_no_map_fix(changes):
    telemetry, executor, diagnostics = fixtures()
    diagnostics["raw_rtk"].update(changes)
    assert "rtk" not in capture_alert_location(telemetry, executor, now=NOW)


def test_zero_coordinate_is_not_treated_as_missing():
    telemetry, executor, diagnostics = fixtures()
    diagnostics["raw_rtk"].update(latitude=0, longitude=0)
    assert capture_alert_location(telemetry, executor, now=NOW)["rtk"]["latitude"] == 0


def test_stale_pose_does_not_invent_waypoint_or_segment():
    telemetry, executor, diagnostics = fixtures()
    diagnostics["raw_pose"]["sampled_at"] = "2020-01-01T00:00:00+00:00"
    snapshot = capture_alert_location(telemetry, executor, now=NOW)
    assert "nearest_waypoint" not in snapshot
    assert "segment" not in snapshot
    assert snapshot["location_description"] == "东区；巡检线"
    executor.context = None
    assert capture_alert_location(telemetry, executor, now=NOW)["location_description"] == ""


def test_duplicate_waypoints_do_not_divide_by_zero():
    telemetry, executor, _ = fixtures()
    executor.context.route_snapshot["waypoints"][1].update(x=0, y=0)
    assert "segment" not in capture_alert_location(telemetry, executor, now=NOW)


def test_alert_bridge_includes_frozen_context(monkeypatch):
    telemetry, executor, _ = fixtures()
    monkeypatch.setattr("roamerx_edge.alert_location.time.time", lambda: NOW)
    alerts = []
    AlertBridge(telemetry, executor, alerts.append).emit_system_alert("localization_lost", "high", "LOST")
    assert alerts[0]["navigation_context"]["segment"]["along_m"] == 4


def test_low_battery_captures_route_before_force_exit(monkeypatch):
    telemetry, executor, _ = fixtures()
    monkeypatch.setattr("roamerx_edge.alert_location.time.time", lambda: NOW)
    expected = deepcopy(executor.context.route_snapshot)
    executor.context.docking = {}
    executor.has_active_task = lambda: True

    def force_exit(*args, **kwargs):
        executor.context.route_snapshot.clear()
        executor.context = None
        return {"robot_stopped": True, "cleared": True}

    executor.force_exit = force_exit
    application = object.__new__(EdgeAgentApplication)
    application.telemetry, application.task_executor = telemetry, executor
    application.navigation = SimpleNamespace(latest_pose=lambda: None)
    application.safety_state = telemetry.robot
    application.config = SimpleNamespace(robot=SimpleNamespace(agent_version="test"),
        charge_control=SimpleNamespace(low_battery_start_percent=20, low_battery_rearm_percent=25))
    alerts = []
    application.mqtt = SimpleNamespace(publish_alert=alerts.append)
    application.obstacle_evidence = SimpleNamespace(schedule=lambda payload: None)
    application._handle_low_battery_alert("episode", 19)
    assert executor.context is None
    assert alerts[0]["navigation_context"]["route_name"] == expected["route_name"]
    assert alerts[0]["navigation_context"]["segment"]["along_m"] == 4
