"""Sitting on the dock should not drain the battery until someone notices."""

import time
from unittest.mock import Mock

import pytest

from roamerx_edge.charge_control_adapter import ChargeControlAdapter
from roamerx_edge.config import ChargeControlConfig


class FakePowerMode:
    def __init__(self, auto=False, stage="idle", mode="normal", transition_state="ready"):
        self.auto = auto
        self.stage = stage
        self.mode = mode
        self.transition_state = transition_state

    def snapshot(self):
        return {
            "auto_charge_enabled": self.auto,
            "charge_stage": self.stage,
            "mode": self.mode,
            "transition_state": self.transition_state,
        }

    def set_auto_charge_enabled(self, enabled):
        self.auto = enabled

    def set_charge_stage(self, stage, detail=""):
        self.stage = stage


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
        "charger_controller_active": False,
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


def test_standby_preserves_blind_attempt_wait_and_contact_timeout():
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
    adapter._auto_charge_thread.join(timeout=2)

    assert started == ["start"]
    assert posture == ["lie_down"]
    assert adapter._pending_contact_timeout == adapter.config.dock_contact_wait_timeout_seconds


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
    adapter.stop = lambda manual=False: {"ok": True}
    adapter._auto_charge_active = True

    adapter._finish_full_charge()

    assert posture == []
    assert adapter._auto_charge_active is False


def test_full_charge_does_not_stand_up_even_with_legacy_option_enabled():
    adapter, _ = make_adapter()
    posture = record_posture(adapter)
    adapter.stop = lambda manual=False: {"ok": True}
    adapter._auto_charge_active = True
    adapter.config.auto_charge_stand_up_after_full_charge = True

    adapter._finish_full_charge()

    assert posture == []
