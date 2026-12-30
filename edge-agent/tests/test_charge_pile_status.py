import importlib.util
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location(
    "charge_pile_status", Path(__file__).parents[2] / "robot/script/robot/charge_pile_status.py",
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def record(message, stamp=99.0, **overrides):
    return {"MESSAGE": message, "__MONOTONIC_TIMESTAMP": str(int(stamp * 1_000_000)),
            "_BOOT_ID": "boot", "_SYSTEMD_INVOCATION_ID": "current", "_PID": "42", **overrides}


def legacy(records, **overrides):
    kwargs = dict(owners=[{"pid": 42, "name": "dog_lying_down"}], data_mode=True,
                  unit={"ActiveState": "active", "InvocationID": "current"}, records=records,
                  arc=None, boot_id="boot", monotonic_now=100.0, wall_now=1000.0)
    kwargs.update(overrides)
    return probe.feedback_snapshot(**kwargs)


def contacts(stamp=99.0, positive=1):
    return record(f"charge pin=1,c-adc=3.2,c+adc=1.7,c-status=1,c+status={positive},tagid=65535", stamp)


def test_legacy_requires_live_heartbeat_and_contacts_from_the_current_uart_owner():
    result = legacy([contacts(), record("connected=yes")])
    assert result["charger_controller_mode"] == "legacy"
    assert result["legacy_charge_module"] == "lying"
    assert result["dock_contact_confirmed"] is True
    assert result["dock_feedback_age_seconds"] == 1.0
    assert all(result[key] == 1 for key in ("charge_pin", "negative_contact", "positive_contact"))


@pytest.mark.parametrize("overrides", [{"_PID": "41"}, {"_BOOT_ID": "old-boot"},
                                       {"_SYSTEMD_INVOCATION_ID": "previous"}])
def test_previous_pid_boot_or_service_invocation_never_confirms_contact(overrides):
    result = legacy([{**entry, **overrides} for entry in (contacts(), record("connected=yes"))])
    assert result["dock_contact_confirmed"] is None
    assert result["bluetooth_connected"] is None


@pytest.mark.parametrize("stamp", [89.0, 101.0])
def test_expired_or_future_feedback_never_confirms_contact(stamp):
    result = legacy([contacts(stamp), record("connected=yes", stamp)])
    assert result["dock_feedback_valid"] is False
    assert result["positive_contact"] is None


def test_fresh_heartbeat_does_not_refresh_old_pole_feedback():
    result = legacy([contacts(80.0), record("connected=yes")])
    assert result["bluetooth_connected"] is True
    assert result["positive_contact"] is None
    assert result["dock_contact_confirmed"] is None


def test_negative_contact_and_bluetooth_disconnect_are_explicit():
    assert legacy([contacts(positive=0), record("connected=yes")])["dock_contact_confirmed"] is False
    result = legacy([contacts(), record("connected=no")])
    assert result["bluetooth_connected"] is False
    assert result["dock_contact_confirmed"] is False
    assert result["charge_pin"] is None


@pytest.mark.parametrize("overrides", [
    {"owners": []}, {"owners": [{"pid": 42, "name": "dog_lying_down"}, {"pid": 43, "name": "arc_platform"}]},
    {"data_mode": False}, {"unit": {"ActiveState": "failed", "InvocationID": "current"}},
])
def test_stopped_initializing_or_conflicting_controllers_are_not_legacy(overrides):
    result = legacy([contacts(), record("connected=yes")], **overrides)
    assert result["charger_controller_mode"] == "none"
    assert result["charger_controller_active"] is False
    assert result["dock_contact_confirmed"] is None


@pytest.mark.parametrize("state,expected", [(0, False), (1, True), (2, True), (3, False), (4, False), (5, False)])
def test_arc_uses_its_fresh_combined_contact_state_without_fabricating_pole_values(state, expected):
    result = legacy([], owners=[{"pid": 43, "name": "arc_platform"}],
                    arc={"stamp": {"sec": 999, "nanosec": 0}, "state": state,
                         "error_code": 0, "error_msg": ""})
    assert result["charger_controller_mode"] == "arc_platform"
    assert result["dock_feedback_valid"] is True
    assert result["dock_contact_confirmed"] is expected
    assert result["bluetooth_connected"] is None
    assert result["positive_contact"] is None


@pytest.mark.parametrize("stamp,error,expected_valid", [(980, 0, False), (1001, 0, False), (999, 1, True)])
def test_arc_expiry_clock_anomaly_and_errors_do_not_authorize_charging(stamp, error, expected_valid):
    result = legacy([], owners=[{"pid": 43, "name": "arc_platform"}],
                    arc={"stamp": {"sec": stamp, "nanosec": 0}, "state": 1,
                         "error_code": error, "error_msg": ""})
    assert result["dock_feedback_valid"] is expected_valid
    assert result["dock_contact_confirmed"] is not True


def test_collect_without_an_owner_reads_status_without_starting_a_controller(monkeypatch):
    calls = []
    monkeypatch.setattr(probe, "run", lambda command, **kwargs: calls.append(command) or "")
    result = probe.collect()
    assert result["charger_controller_mode"] == "none"
    assert [command[0] for command in calls] == ["lsof", "systemctl"]
    assert "show" in calls[1]
