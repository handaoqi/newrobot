"""Sitting on the dock should not drain the battery until someone notices."""

import time
from unittest.mock import Mock

import pytest

from roamerx_edge.charge_control_adapter import ChargeControlAdapter
from roamerx_edge.config import ChargeControlConfig
from roamerx_edge.protocol import ProtocolError


class FakePowerMode:
    def __init__(self, auto=False, stage="idle", mode="normal", transition_state="ready"):
        self.auto = auto
        self.stage = stage
        self.mode = mode
        self.transition_state = transition_state
        self.recovery = {}

    def snapshot(self):
        return {
            "auto_charge_enabled": self.auto,
            "charge_stage": self.stage,
            "mode": self.mode,
            "transition_state": self.transition_state,
            **self.recovery,
        }

    def set_auto_charge_enabled(self, enabled):
        self.auto = enabled

    def set_charge_stage(self, stage, detail=""):
        self.stage = stage

    def set_charge_recovery(self, pending, **fields):
        self.recovery = {"normal_restore_pending": pending,
                         **{f"normal_restore_{key}": value for key, value in fields.items()}}


def dock_power(percent, **overrides):
    power = {
        "available": True,
        "percent": percent,
        "charging": False,
        "charger_controller_mode": "legacy",
        "bluetooth_connected": True,
        "charge_pin": 1,
        "negative_contact": 1,
        "positive_contact": 1,
        "charger_controller_active": True,
        "dock_feedback_valid": True,
        "dock_feedback_age_seconds": 0.0,
        "dock_contact_confirmed": True,
        "thermal_protection": False,
    }
    power.update(overrides)
    return power


def wait_for(predicate, timeout=2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def make_adapter(**config_overrides):
    mode = config_overrides.pop("mode", "normal")
    transition_state = config_overrides.pop("transition_state", "ready")
    config = ChargeControlConfig(
        auto_charge_on_dock_enabled=config_overrides.pop("enabled", True),
        auto_charge_on_dock_percent=config_overrides.pop("percent", 30),
        auto_charge_on_dock_confirmation_samples=config_overrides.pop("samples", 2),
        auto_charge_on_dock_cooldown_seconds=config_overrides.pop("cooldown", 120.0),
        auto_charge_idle_seconds=config_overrides.pop("idle_seconds", 600.0),
        auto_charge_blind_attempt=config_overrides.pop("blind", True),
        auto_charge_lie_down_settle_seconds=config_overrides.pop("settle", 0.0),
    )
    adapter = ChargeControlAdapter(config, FakePowerMode(mode=mode, transition_state=transition_state))
    adapter._audit = Mock()
    started = []
    adapter.start = lambda: started.append("start") or {
        "charge_stage": "waiting_for_dock",
        "dock_ready": False,
    }
    return adapter, started


def test_start_constructor_failure_clears_pending_request_and_retains_error():
    mode = FakePowerMode()
    adapter = ChargeControlAdapter(ChargeControlConfig(), mode)
    error = ProtocolError("CHARGE_AT_UNRESPONSIVE", "AT+ROLE? timeout")
    adapter._set_legacy_pile_state = Mock(side_effect=error)
    adapter._audit = Mock()
    with pytest.raises(ProtocolError) as caught:
        adapter.start()
    assert caught.value is error
    assert not adapter._pending_charge
    assert adapter._pending_charge_started_at is None
    assert mode.stage == "error"
    assert not mode.auto
    adapter._audit.assert_called_once_with("charge_start_error", error=str(error))


@pytest.mark.parametrize("state,action", [
    ("lying", "legacy-lying"),
    ("return", "legacy-return"),
    ("unknown", "legacy-unknown"),
])
def test_state_commands_are_distinct_from_read_only_status(state, action):
    adapter = ChargeControlAdapter(ChargeControlConfig(), FakePowerMode())
    adapter._run = Mock(return_value={"ok": True})
    adapter._set_legacy_pile_state(state)
    assert adapter._run.call_args.args[1].endswith(" " + action)


def record_posture(adapter):
    posture = []
    adapter.set_posture_handlers(
        lambda: posture.append("lie_down"),
        lambda: posture.append("stand_up"),
    )
    return posture


def make_idle_for(adapter, seconds):
    adapter._idle_since = time.monotonic() - seconds


def test_auto_charge_blind_attempt_starts_after_idle_window():
    """狗只是停在桩上、没趴下时接触永远不成立，空闲够久就必须盲试一次。"""
    adapter, started = make_adapter(idle_seconds=600)
    posture = record_posture(adapter)
    adapter.set_idle_provider(lambda: True)
    make_idle_for(adapter, 700)

    for _ in range(3):
        adapter.observe_power(dock_power(25, charge_pin=0))

    assert wait_for(lambda: started)
    assert started == ["start"]
    assert posture == ["lie_down"]
    assert adapter._pending_contact_timeout is not None


def test_auto_charge_with_confirmed_contact_does_not_lie_down():
    """已经趴在桩上（接触已确认）时不该再下发趴下。"""
    adapter, started = make_adapter()
    posture = record_posture(adapter)
    adapter.set_idle_provider(lambda: True)

    for _ in range(3):
        adapter.observe_power(dock_power(25))

    assert wait_for(lambda: started)
    assert posture == []


def test_standby_unknown_uses_bounded_protocol_probe_without_posture():
    adapter, started = make_adapter(mode="cooling_standby", percent=20, samples=3)
    posture = record_posture(adapter)
    for index in range(3):
        adapter.observe_power(dock_power(19, power_sample_id=str(index), legacy_charge_module="unknown",
                                        charge_pin=0, positive_contact=0, dock_contact_confirmed=False))
    assert wait_for(lambda: started)
    assert started == ["start"]
    assert posture == []
    assert adapter._pending_contact_timeout == 20
    assert adapter.power_mode.snapshot()["mode"] == "cooling_standby"


@pytest.mark.parametrize("changes", [
    {"dock_feedback_age_seconds": 11}, {"bluetooth_connected": False},
    {"dock_feedback_valid": False}, {"positive_contact": None},
])
def test_standby_probe_requires_complete_fresh_live_communication(changes):
    adapter, started = make_adapter(mode="cooling_standby", percent=20)
    power = dock_power(19, legacy_charge_module="unknown", charge_pin=0,
                       positive_contact=0, dock_contact_confirmed=False)
    power.update(changes)
    for _ in range(3):
        adapter.observe_power(power)
    assert not started


def test_waiting_for_current_times_out_without_changing_work_mode():
    mode = FakePowerMode(auto=True, stage="waiting_current", mode="normal")
    adapter = ChargeControlAdapter(ChargeControlConfig(), mode)
    adapter._waiting_current_since = time.monotonic() - 31
    adapter._rollback_charge_async = Mock()
    adapter.observe_power(dock_power(19))
    adapter._rollback_charge_async.assert_called_once_with("等待充电电流超时")
    assert mode.mode == "normal"


@pytest.mark.parametrize("stage", ["waiting_for_dock", "starting_charge", "waiting_current"])
def test_restart_resumes_bounded_contact_or_current_confirmation(stage):
    mode = FakePowerMode(auto=stage == "waiting_current", stage=stage, mode="cooling_standby")
    adapter = ChargeControlAdapter(ChargeControlConfig(), mode)
    adapter._start_dock_monitor = Mock()
    adapter.reconcile_startup()
    if stage == "waiting_current":
        assert adapter._waiting_current_since is not None
        adapter._start_dock_monitor.assert_not_called()
    else:
        assert adapter._pending_charge
        assert adapter._pending_contact_timeout == 20
        adapter._start_dock_monitor.assert_called_once()


def test_rollback_does_not_automatically_stand_up():
    adapter, started = make_adapter()
    posture = record_posture(adapter)
    adapter.stop = lambda **_kwargs: {"ok": True}
    adapter._auto_charge_active = True

    adapter._rollback_charge("unit test")

    assert posture == []
    assert adapter._auto_charge_active is False


def test_auto_charge_blind_attempt_waits_for_idle_window():
    adapter, started = make_adapter(idle_seconds=600)
    adapter.set_idle_provider(lambda: True)
    make_idle_for(adapter, 60)

    for _ in range(5):
        adapter.observe_power(dock_power(25, charge_pin=0))
    time.sleep(0.1)
    assert started == []


def test_auto_charge_blind_attempt_can_be_disabled():
    adapter, started = make_adapter(idle_seconds=600, blind=False)
    adapter.set_idle_provider(lambda: True)
    make_idle_for(adapter, 5000)

    for _ in range(5):
        adapter.observe_power(dock_power(25, charge_pin=0))
    time.sleep(0.1)
    assert started == []


def test_auto_charge_is_not_armed_while_robot_is_moving():
    adapter, started = make_adapter(idle_seconds=600)
    adapter.set_idle_provider(lambda: False)
    make_idle_for(adapter, 5000)

    for _ in range(5):
        adapter.observe_power(dock_power(25, charge_pin=0))
    time.sleep(0.1)
    assert started == []


def test_auto_charge_starts_when_docked_and_below_threshold():
    adapter, started = make_adapter()
    adapter.set_idle_provider(lambda: True)

    for _ in range(3):
        adapter.observe_power(dock_power(25))

    assert wait_for(lambda: started)
    assert started == ["start"]


def test_auto_charge_waits_for_confirmation_samples():
    adapter, started = make_adapter(samples=3)
    adapter.set_idle_provider(lambda: True)

    adapter.observe_power(dock_power(25))
    time.sleep(0.1)
    assert started == []

    adapter.observe_power(dock_power(25))
    adapter.observe_power(dock_power(25))
    assert wait_for(lambda: started)


def test_auto_charge_skipped_without_confirmed_contact():
    adapter, started = make_adapter()
    adapter.set_idle_provider(lambda: True)

    for _ in range(5):
        adapter.observe_power(dock_power(25, charge_pin=0))
    time.sleep(0.1)
    assert started == []


def test_auto_charge_skipped_when_battery_is_above_threshold():
    adapter, started = make_adapter(percent=30)
    adapter.set_idle_provider(lambda: True)

    for _ in range(5):
        adapter.observe_power(dock_power(45))
    time.sleep(0.1)
    assert started == []


@pytest.mark.parametrize("mode", ["normal", "cooling_standby"])
def test_idle_window_includes_time_before_battery_crosses_threshold(monkeypatch, mode):
    adapter, started = make_adapter(mode=mode, percent=20, samples=3)
    adapter.set_idle_provider(lambda: True)
    posture = record_posture(adapter)
    now = [1000.0]
    monkeypatch.setattr("roamerx_edge.charge_control_adapter.time.monotonic", lambda: now[0])

    adapter.observe_power(dock_power(25, charger_controller_mode="arc_platform"))
    now[0] += 600
    adapter.observe_power(dock_power(20, charger_controller_mode="arc_platform"))
    assert started == []
    assert adapter._idle_since == 1000.0

    for _ in range(3):
        adapter.observe_power(dock_power(19, charger_controller_mode="arc_platform"))
    if adapter._auto_charge_thread:
        adapter._auto_charge_thread.join(timeout=2)

    if mode == "cooling_standby":
        assert started == []
        assert posture == []
        return
    assert started == ["start"]
    assert posture == ["lie_down"]
    audit = adapter._audit.call_args
    assert audit.args == ("auto_charge_attempt",)
    assert audit.kwargs["idle_s"] == 600.0
    assert audit.kwargs["blind"] is True


@pytest.mark.parametrize("idle_failure", [False, RuntimeError("navigation unavailable")])
def test_activity_above_battery_threshold_resets_accumulated_idle(monkeypatch, idle_failure):
    adapter, started = make_adapter(percent=20, samples=3)
    provider = Mock(return_value=True)
    adapter.set_idle_provider(provider)
    now = [1000.0]
    monkeypatch.setattr("roamerx_edge.charge_control_adapter.time.monotonic", lambda: now[0])
    adapter.observe_power(dock_power(25))
    assert adapter._idle_since == 1000.0

    now[0] += 700
    provider.return_value = False
    provider.side_effect = idle_failure if isinstance(idle_failure, Exception) else None
    adapter.observe_power(dock_power(25))
    assert adapter._idle_since is None

    now[0] += 1
    provider.side_effect = None
    provider.return_value = True
    adapter.observe_power(dock_power(20))
    now[0] += 1
    for _ in range(3):
        adapter.observe_power(dock_power(19, charger_controller_mode="arc_platform"))

    assert started == []
    assert adapter._auto_charge_thread is None
    assert adapter._idle_since == 1701.0
    assert adapter._audit.call_args.kwargs["reason"] == "waiting_idle_for_blind"


def test_auto_charge_skipped_while_a_task_is_active():
    adapter, started = make_adapter()
    adapter.set_idle_provider(lambda: False)

    for _ in range(5):
        adapter.observe_power(dock_power(25))
    time.sleep(0.1)
    assert started == []


def test_auto_charge_disabled_by_default():
    adapter, started = make_adapter(enabled=False)
    adapter.set_idle_provider(lambda: True)

    for _ in range(5):
        adapter.observe_power(dock_power(15))
    time.sleep(0.1)
    assert started == []


def test_auto_charge_respects_manual_disconnect_pause():
    adapter, started = make_adapter()
    adapter.set_idle_provider(lambda: True)
    adapter.stop = lambda manual=True: {}  # avoid touching the dock in this test
    with adapter._lock:
        adapter._manual_disconnect_inhibit_until = time.monotonic() + 60

    for _ in range(5):
        adapter.observe_power(dock_power(25))
    time.sleep(0.1)
    assert started == []


@pytest.mark.parametrize("provider_raises", [False, True])
def test_ready_standby_skips_idle_provider_and_requires_three_low_battery_samples(provider_raises):
    adapter, started = make_adapter(mode="cooling_standby", percent=20, samples=3)
    idle_provider = Mock(return_value=False, side_effect=RuntimeError("navigation unavailable") if provider_raises else None)
    adapter.set_idle_provider(idle_provider)

    for _ in range(3):
        adapter.observe_power(dock_power(20))
    assert started == []

    for _ in range(2):
        adapter.observe_power(dock_power(19))
    assert adapter._auto_charge_thread is None

    adapter.observe_power(dock_power(19))
    if adapter._auto_charge_thread:
        adapter._auto_charge_thread.join(timeout=2)

    assert started == ["start"]
    idle_provider.assert_not_called()
    audit = adapter._audit.call_args
    assert audit.args == ("auto_charge_attempt",)
    assert audit.kwargs["mode"] == "cooling_standby"
    assert audit.kwargs["transition_state"] == "ready"
    assert audit.kwargs["idle_source"] == "cooling_standby"


@pytest.mark.parametrize("transition_state", ["entering", "restoring", "error", None])
def test_standby_transition_does_not_allow_auto_charge(transition_state):
    adapter, started = make_adapter(mode="cooling_standby", transition_state=transition_state, percent=20)
    adapter.set_idle_provider(Mock(return_value=True))
    make_idle_for(adapter, 700)

    for _ in range(3):
        adapter.observe_power(dock_power(19))

    assert started == []
    assert adapter._idle_since is None
    audit = adapter._audit.call_args
    assert audit.args == ("auto_charge_skip",)
    assert audit.kwargs["idle_source"] == "mode_transition"


def test_returning_to_normal_mode_restores_idle_check_and_resets_samples():
    adapter, started = make_adapter(mode="cooling_standby", percent=20, samples=3)
    idle_provider = Mock(return_value=False)
    adapter.set_idle_provider(idle_provider)
    adapter.observe_power(dock_power(19))

    adapter.power_mode.mode = "normal"
    for _ in range(3):
        adapter.observe_power(dock_power(19))

    assert started == []
    assert idle_provider.call_count == 3
    assert adapter._auto_charge_samples == 0
    assert adapter._idle_since is None
    audit = adapter._audit.call_args
    assert audit.kwargs["mode"] == "normal"
    assert audit.kwargs["idle_source"] == "idle_provider"


def test_standby_without_contact_does_not_request_posture_after_the_idle_window():
    adapter, started = make_adapter(mode="cooling_standby", percent=20, idle_seconds=600, samples=3)
    adapter.set_idle_provider(Mock(return_value=False))
    posture = record_posture(adapter)
    make_idle_for(adapter, 60)
    for _ in range(3):
        adapter.observe_power(dock_power(19, charge_pin=0))
    assert started == []
    assert adapter._audit.call_args.kwargs["reason"] == "waiting_idle_for_blind"
    assert adapter._audit.call_args.kwargs["idle_source"] == "cooling_standby"

    make_idle_for(adapter, 700)
    for _ in range(3):
        adapter.observe_power(dock_power(19, charge_pin=0))
    assert adapter._auto_charge_thread is None

    assert started == []
    assert posture == []


@pytest.mark.parametrize("state", [1, 2])
def test_arc_confirmed_contact_starts_low_battery_charge_without_blind_wait_or_posture(state):
    adapter, started = make_adapter(percent=20, samples=3, blind=False)
    posture = record_posture(adapter)
    adapter.set_idle_provider(lambda: True)
    power = dock_power(19, charger_controller_mode="arc_platform", arc_platform_active=True,
                       arc_dock_state=state, arc_dock_error_code=0, arc_dock_error="")
    for _ in range(3):
        adapter.observe_power(power)
    adapter._auto_charge_thread.join(timeout=2)
    assert started == ["start"]
    assert posture == []
    assert adapter._audit.call_args.kwargs["blind"] is False


@pytest.mark.parametrize("mode", ["arc_platform", "legacy"])
@pytest.mark.parametrize("fault", [
    {"charger_controller_active": False}, {"dock_feedback_valid": False},
    {"dock_feedback_age_seconds": 11.0}, {"dock_feedback_age_seconds": None},
    {"dock_contact_confirmed": None}, {"available": False},
])
def test_stale_or_unavailable_contact_does_not_start_automatic_charge(mode, fault):
    adapter, started = make_adapter(percent=20, samples=3, blind=False)
    adapter.set_idle_provider(lambda: True)
    power = dock_power(19, charger_controller_mode=mode, arc_platform_active=True,
                       arc_dock_state=1, arc_dock_error_code=0, **fault)
    for _ in range(3):
        adapter.observe_power(power)
    assert started == []
    assert adapter._auto_charge_thread is None


@pytest.mark.parametrize("state,error", [(0, 0), (3, 0), (4, 0), (5, 0), (1, 1)])
def test_arc_noncontact_or_error_does_not_accept_cached_legacy_poles(state, error):
    adapter, started = make_adapter(percent=20, samples=3, blind=False)
    adapter.set_idle_provider(lambda: True)
    power = dock_power(19, charger_controller_mode="arc_platform", arc_platform_active=True,
                       arc_dock_state=state, arc_dock_error_code=error)
    for _ in range(3):
        adapter.observe_power(power)
    assert started == []


def test_repeated_observation_of_one_power_sample_does_not_satisfy_confirmation():
    adapter, started = make_adapter(percent=20, samples=3)
    adapter.set_idle_provider(lambda: True)
    for _ in range(10):
        adapter.observe_power(dock_power(19, power_sample_id="same"))
    assert started == []
    adapter.observe_power(dock_power(19, power_sample_id="second"))
    assert started == []
    adapter.observe_power(dock_power(19, power_sample_id="third"))
    adapter._auto_charge_thread.join(timeout=2)
    assert started == ["start"]


def test_already_charging_bms_does_not_start_another_charge_request():
    adapter, started = make_adapter(percent=20, samples=3)
    adapter.set_idle_provider(lambda: True)
    for _ in range(5):
        adapter.observe_power(dock_power(19, charging=True))
    assert started == []


def test_failed_blind_attempt_posture_does_not_enable_the_charge_controller():
    adapter, started = make_adapter(percent=20, samples=3)
    adapter.set_idle_provider(lambda: True)
    adapter.set_posture_handlers(Mock(side_effect=RuntimeError("motion unavailable")), Mock())
    make_idle_for(adapter, 700)
    for _ in range(3):
        adapter.observe_power(dock_power(19, charge_pin=0))
    adapter._auto_charge_thread.join(timeout=2)
    assert started == []
    assert adapter._auto_charge_active is False


def test_manual_disconnect_while_auto_charge_prepares_prevents_a_late_start():
    adapter, started = make_adapter(percent=20, samples=3)
    adapter.set_idle_provider(lambda: True)
    adapter._latest_power = dock_power(19)
    adapter._manual_disconnect_inhibit_until = time.monotonic() + 300
    adapter._auto_charge_on_dock(19)
    assert started == []
    assert adapter._auto_charge_active is False


@pytest.mark.parametrize("missing", [
    {"charger_controller_mode": "arc_platform"},
    {"bluetooth_connected": False},
    {"charge_pin": 0},
    {"negative_contact": 0},
    {"positive_contact": 0},
])
def test_standby_still_checks_all_contact_conditions(missing):
    adapter, started = make_adapter(mode="cooling_standby", percent=20, blind=False)
    adapter.set_idle_provider(Mock(return_value=False))
    make_idle_for(adapter, 700)

    for _ in range(3):
        adapter.observe_power(dock_power(19, **missing))

    assert started == []


@pytest.mark.parametrize("restriction", ["disabled", "power_unavailable", "manual_pause", "retry_cooldown", "pending", "charging_enabled"])
def test_standby_preserves_other_auto_charge_gates(restriction):
    adapter, started = make_adapter(mode="cooling_standby", percent=20)
    adapter.set_idle_provider(Mock(return_value=False))
    power = dock_power(19)
    if restriction == "disabled":
        adapter.config.auto_charge_on_dock_enabled = False
    elif restriction == "power_unavailable":
        power["available"] = False
    elif restriction == "manual_pause":
        adapter._manual_disconnect_inhibit_until = time.monotonic() + 300
    elif restriction == "retry_cooldown":
        adapter._last_auto_charge_attempt_at = time.monotonic()
    elif restriction == "pending":
        adapter._pending_charge = True
    elif restriction == "charging_enabled":
        adapter.power_mode.auto = True
    for _ in range(3):
        adapter._maybe_auto_charge_on_dock(power)

    assert started == []


def test_standby_auto_charge_does_not_repeat_during_retry_cooldown():
    adapter, started = make_adapter(mode="cooling_standby", percent=20)
    adapter.set_idle_provider(Mock(return_value=False))
    for _ in range(3):
        adapter.observe_power(dock_power(19))
    adapter._auto_charge_thread.join(timeout=2)
    for _ in range(5):
        adapter.observe_power(dock_power(19))

    assert started == ["start"]


def test_normal_mode_idle_provider_failure_still_blocks_auto_charge():
    adapter, started = make_adapter(percent=20)
    idle_provider = Mock(side_effect=RuntimeError("navigation unavailable"))
    adapter.set_idle_provider(idle_provider)
    for _ in range(3):
        adapter.observe_power(dock_power(19))

    assert started == []
    assert idle_provider.call_count == 3


def test_charge_skip_audit_records_mode_changes_without_repeating_the_same_reason():
    adapter, _ = make_adapter()
    standby = {"mode": "cooling_standby", "transition_state": "entering", "idle_source": "mode_transition"}
    normal = {"mode": "normal", "transition_state": "ready", "idle_source": "idle_provider"}

    adapter._audit_skip("not_idle", **standby)
    adapter._audit_skip("not_idle", **standby)
    adapter._audit_skip("not_idle", **normal)

    assert adapter._audit.call_count == 2
    assert adapter._audit.call_args_list[0].kwargs["mode"] == "cooling_standby"
    assert adapter._audit.call_args_list[1].kwargs["mode"] == "normal"



def test_full_charge_stays_down_when_stand_up_disabled():
    """无人值守：充满后留在桩上，不再恢复站立。"""
    adapter, _ = make_adapter()
    adapter.config.auto_charge_stand_up_after_full_charge = False
    posture = record_posture(adapter)
    adapter.stop = Mock(return_value={"ok": True})
    adapter._set_charge_recovery(True, source="full_charge")
    adapter._auto_charge_active = True

    adapter._finish_full_charge()

    assert posture == []
    assert adapter._auto_charge_active is False
    adapter.stop.assert_called_once_with(manual=False)


def test_full_charge_does_not_stand_up_even_with_legacy_option_enabled():
    adapter, _ = make_adapter()
    posture = record_posture(adapter)
    adapter.stop = Mock(return_value={"ok": True})
    adapter._set_charge_recovery(True, source="full_charge")
    adapter._auto_charge_active = True
    adapter.config.auto_charge_stand_up_after_full_charge = True

    adapter._finish_full_charge()

    assert posture == []
    adapter.stop.assert_called_once_with(manual=False)
