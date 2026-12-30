from types import SimpleNamespace
import threading
from unittest.mock import Mock

import pytest

from roamerx_edge.charge_control_adapter import ChargeControlAdapter
from roamerx_edge.command_processor import CommandProcessor
from roamerx_edge.config import ChargeControlConfig, PowerModeConfig
from roamerx_edge.local_store import LocalStore
from roamerx_edge.power_mode_controller import PowerModeController
from roamerx_edge.protocol import ProtocolError


@pytest.fixture
def adapter(tmp_path):
    controller = PowerModeController(
        PowerModeConfig(state_path=str(tmp_path / "mode.json"), cooling_marker_path=str(tmp_path / "cooling")),
        runner=Mock(return_value=SimpleNamespace(returncode=0, stdout="", stderr="")),
    )
    store = LocalStore(str(tmp_path / "edge.sqlite3"))
    client = ChargeControlAdapter(ChargeControlConfig(), controller, store)
    client._run = Mock(return_value={})
    client._audit = Mock()
    yield client
    for thread in (client._low_battery_alert_thread, client._completion_thread, client._auto_charge_thread):
        if thread:
            thread.join(timeout=2)
    store.close()


def sample(client, percent, **fields):
    for _ in range(2):
        client.observe_power({"available": True, "percent": percent, "charging": False, **fields})
    if client._low_battery_alert_thread:
        client._low_battery_alert_thread.join(timeout=2)


def contact_feedback():
    return {"available": True, "charger_controller_active": True, "dock_feedback_valid": True,
            "dock_feedback_age_seconds": 0.0, "dock_contact_confirmed": True}


def disconnected():
    return {"available": True, "charging": False, "current_a": -1.0,
            "charger_controller_mode": "legacy", "legacy_charge_module": "unknown"}


@pytest.mark.parametrize("mode", ["normal", "cooling_standby"])
@pytest.mark.parametrize("charging", [False, True])
def test_restart_restores_all_four_independent_mode_combinations(adapter, mode, charging):
    adapter.power_mode._update(mode=mode, transition_state="ready", auto_charge_enabled=charging,
                               charge_stage="charging" if charging else "idle")
    adapter.power_mode.reconcile_startup()
    state = adapter.power_mode.snapshot()
    assert state["mode"] == mode
    assert state["auto_charge_enabled"] is charging
    commands = [" ".join(call.args[0]) for call in adapter.power_mode.runner.call_args_list]
    expected = "legacy-lying" if charging else "legacy-unknown" if mode == "cooling_standby" else "arbiter arc"
    assert any(expected in command for command in commands)
    if charging:
        assert not any("arbiter arc;" in command for command in commands)


@pytest.mark.parametrize("mode", ["normal", "cooling_standby"])
def test_disconnect_verifies_unknown_current_before_optional_arc_handoff(adapter, mode):
    adapter.power_mode._update(mode=mode, auto_charge_enabled=True, charge_stage="charging")
    events = []
    hardware = {"mode": "legacy", "module": "lying"}
    def run(action, _command):
        events.append(action)
        if action == "pile_unknown":
            hardware.update(mode="legacy", module="unknown")
        elif action == "arc_restore":
            hardware.update(mode="arc_platform", module=None)
        return {}
    def refresh():
        events.append("sample_" + hardware["mode"])
        return {"available": True, "charging": False, "current_a": -1.0,
                "power_sample_id": str(len(events)), "charger_controller_mode": hardware["mode"],
                "legacy_charge_module": hardware["module"]}
    adapter._run = Mock(side_effect=run)
    adapter._power_refresh = refresh
    result = adapter.stop()
    assert result["power_mode"]["mode"] == mode
    assert events[:3] == ["pile_unknown", "sample_legacy", "sample_legacy"]
    assert hardware["mode"] == ("arc_platform" if mode == "normal" else "legacy")
    if mode == "normal":
        assert events[3:] == ["arc_restore", "sample_arc_platform", "sample_arc_platform", "motion_start"]


def test_manual_disconnect_pause_survives_adapter_restart(adapter):
    adapter.power_mode._update(mode="cooling_standby")
    adapter._power_refresh = Mock(return_value=disconnected())
    adapter.stop()
    restarted = ChargeControlAdapter(adapter.config, adapter.power_mode)
    import time
    assert restarted._manual_disconnect_inhibit_until > time.monotonic() + 290


def test_normal_restart_keeps_unknown_until_failed_disconnect_is_confirmed(adapter):
    adapter.power_mode._update(mode="normal", normal_restore_pending=True,
                               auto_charge_enabled=False, charge_stage="error")
    adapter.power_mode.reconcile_startup()
    commands = [" ".join(call.args[0]) for call in adapter.power_mode.runner.call_args_list]
    assert any("arbiter legacy-unknown" in command for command in commands)
    assert not any("arbiter arc;" in command for command in commands)
    assert adapter.power_mode.snapshot()["normal_restore_pending"] is True


def test_each_battery_tier_fires_once_and_survives_restart(adapter):
    alerts = Mock()
    adapter.set_battery_alert_handler(alerts)
    for percent in (20, 19, 19, 10, 9, 9, 6, 5, 5):
        sample(adapter, percent)
    assert [call.args[2] for call in alerts.call_args_list] == [20, 10, 6]
    assert len({call.args[0] for call in alerts.call_args_list}) == 1
    restarted = ChargeControlAdapter(adapter.config, adapter.power_mode, adapter.store)
    restarted._audit = Mock()
    restarted.set_battery_alert_handler(alerts)
    sample(restarted, 5)
    assert alerts.call_count == 3
    sample(restarted, 24)
    sample(restarted, 5)
    assert alerts.call_count == 3
    sample(restarted, 25)
    sample(restarted, 19)
    assert alerts.call_count == 4
    assert alerts.call_args.args[0] != alerts.call_args_list[0].args[0]


@pytest.mark.parametrize("percent,tier", [(20, None), (19, 20), (10, 20), (9, 10), (6, 10), (5, 6)])
def test_first_reading_reports_only_the_most_severe_crossed_tier(adapter, percent, tier):
    alerts = Mock()
    adapter.set_battery_alert_handler(alerts)
    sample(adapter, percent)
    assert alerts.call_count == (0 if tier is None else 1)
    if tier is not None:
        assert alerts.call_args.args[2] == tier


def test_skipped_tiers_do_not_fire_after_partial_recovery(adapter):
    alerts = Mock()
    adapter.set_battery_alert_handler(alerts)
    for percent in (5, 9, 19, 5):
        sample(adapter, percent)
    assert alerts.call_count == 1
    assert alerts.call_args.args[2] == 6


def test_severe_tiers_bypass_manual_disconnect_pause_but_charging_suppresses_alerts(adapter):
    alerts = Mock()
    adapter.set_battery_alert_handler(alerts)
    adapter._manual_disconnect_inhibit_until = float("inf")
    sample(adapter, 19)
    sample(adapter, 5, charging=True)
    assert not alerts.called
    adapter.power_mode._update(mode="cooling_standby")
    sample(adapter, 9)
    sample(adapter, 5)
    assert [call.args[2] for call in alerts.call_args_list] == [10, 6]


def test_failed_alert_remains_pending_and_retries_with_the_same_episode(adapter):
    failed = Mock(side_effect=RuntimeError("outbox temporarily unavailable"))
    adapter.set_battery_alert_handler(failed)
    sample(adapter, 9)
    pending = adapter.store.get_metadata("low_battery_episode")["pending_alert"]
    restarted = ChargeControlAdapter(adapter.config, adapter.power_mode, adapter.store)
    restarted._audit = Mock()
    delivered = Mock()
    restarted.set_battery_alert_handler(delivered)
    sample(restarted, 9)
    assert delivered.call_count == 1
    assert delivered.call_args.args == (pending["episode_id"], 9, 10)
    assert "pending_alert" not in adapter.store.get_metadata("low_battery_episode")


def test_low_battery_samples_must_be_consecutive_and_valid(adapter):
    alerts = Mock()
    adapter.set_battery_alert_handler(alerts)
    adapter.observe_power({"available": True, "percent": 9})
    adapter.observe_power({"available": False, "percent": 9})
    adapter.observe_power({"available": True, "percent": 9})
    assert not alerts.called
    sample(adapter, 9)
    assert alerts.call_count == 1


@pytest.mark.parametrize("restore_normal", [None, True])
def test_manual_disconnect_preserves_standby_after_bms_confirmation(adapter, restore_normal):
    adapter.power_mode._update(mode="cooling_standby", transition_state="ready")
    adapter._power_refresh = Mock(return_value=disconnected())
    adapter.power_mode.restore_normal = Mock(wraps=adapter.power_mode.restore_normal)
    result = adapter.stop(restore_normal=restore_normal)
    assert result["power_mode"]["mode"] == "cooling_standby"
    assert result["power_mode"]["transition_state"] == "ready"
    assert result["motion"]["skipped"]
    assert adapter._power_refresh.call_count == 2
    adapter._run.assert_called_once_with("pile_unknown", "sudo /usr/local/sbin/roamerx-charge-pile-arbiter legacy-unknown")
    adapter.power_mode.restore_normal.assert_not_called()


def test_internal_charge_cancel_can_keep_standby(adapter):
    adapter.power_mode._update(mode="cooling_standby")
    adapter._power_refresh = Mock(return_value=disconnected())
    adapter.power_mode.restore_normal = Mock()
    result = adapter.stop(manual=False, restore_normal=False)
    assert result["power_mode"]["mode"] == "cooling_standby"
    adapter.power_mode.restore_normal.assert_not_called()


def test_normal_button_preserves_charging_while_restoring_services(adapter):
    adapter.power_mode._update(mode="cooling_standby", auto_charge_enabled=True, charge_stage="charging")
    adapter._latest_power = {"charging": True}
    adapter._power_refresh = Mock(side_effect=[
        {"available": True, "charging": True, "charger_controller_mode": "legacy"},
        {"available": True, "charging": False, "charger_controller_mode": "arc_platform"},
    ])
    events = []
    adapter._return_legacy_and_restore_arc = lambda: events.append("disconnect") or {}
    def restore():
        events.append("restore")
        adapter.power_mode._update(mode="normal", transition_state="ready")
        return adapter.power_mode.snapshot()
    adapter.power_mode.restore_normal = restore
    result = adapter.set_work_mode("normal")
    assert events == ["restore"]
    assert result["power_mode"]["mode"] == "normal"
    assert result["power_mode"]["auto_charge_enabled"] is True


def test_normal_mode_button_does_not_call_charge_disconnect(adapter):
    adapter.power_mode._update(mode="cooling_standby", charge_stage="charging")
    adapter._return_legacy_and_restore_arc = Mock(side_effect=ProtocolError("CHARGE_CONTROL_FAILED", "disconnect failed"))
    adapter.power_mode.restore_normal = Mock()
    adapter.set_work_mode("normal")
    adapter._return_legacy_and_restore_arc.assert_not_called()
    adapter.power_mode.restore_normal.assert_called_once()
    assert adapter.power_mode.snapshot()["mode"] == "cooling_standby"


@pytest.mark.parametrize("power", [
    {"available": False, "charging": False, "charger_controller_mode": "arc_platform"},
    {"available": True, "charging": True, "charger_controller_mode": "arc_platform"},
    {"available": True, "charging": False, "charger_controller_mode": "legacy"},
    {"available": True, "charger_controller_mode": "arc_platform"},
])
def test_unconfirmed_disconnect_does_not_restore_normal(adapter, monkeypatch, power):
    adapter.power_mode._update(mode="cooling_standby", charge_stage="charging", auto_charge_enabled=True)
    adapter._power_refresh = Mock(return_value=power)
    adapter.power_mode.restore_normal = Mock()
    clock = iter(range(0, 1000, 30))
    monkeypatch.setattr("roamerx_edge.charge_control_adapter.time.monotonic", lambda: next(clock))
    with pytest.raises(ProtocolError, match="confirmed disconnected"):
        adapter.stop()
    adapter.power_mode.restore_normal.assert_not_called()
    assert adapter.power_mode.snapshot()["mode"] == "cooling_standby"
    assert adapter.power_mode.snapshot()["charge_stage"] == "error"


def test_disconnect_requires_a_power_refresh_provider(adapter):
    adapter.power_mode._update(mode="cooling_standby", charge_stage="charging")
    adapter.power_mode.restore_normal = Mock()
    with pytest.raises(ProtocolError, match="power telemetry"):
        adapter.stop()
    adapter.power_mode.restore_normal.assert_not_called()


def fail_disconnect(client, *, manual=True):
    client.power_mode._update(mode="cooling_standby", transition_state="ready", auto_charge_enabled=True)
    client._power_refresh = Mock(return_value={"available": True, "charging": True, "charger_controller_mode": "legacy"})
    client._set_legacy_pile_state = Mock(side_effect=ProtocolError("CHARGE_CONTROL_FAILED", "AT+ROLE? timeout"))
    with pytest.raises(ProtocolError, match="AT\\+ROLE"):
        client.stop(manual=manual)


def test_failed_disconnect_and_pending_intent_survive_telemetry_and_restart(adapter):
    fail_disconnect(adapter)
    state = adapter.power_mode.snapshot()
    for charging in (True, False):
        adapter.observe_power({"available": True, "percent": 98, "charging": charging,
                               "charger_controller_mode": "arc_platform"})
        assert adapter.power_mode.snapshot()["charge_stage"] == "error"
        assert adapter.power_mode.snapshot()["charge_error"] == state["charge_error"]
    restarted = PowerModeController(adapter.power_mode.config, runner=adapter.power_mode.runner)
    assert restarted.snapshot()["normal_restore_pending"] is True
    assert restarted.snapshot()["normal_restore_attempts"] == 1
    restored = restarted.reconcile_startup()
    assert restored["mode"] == "cooling_standby"
    assert restored["transition_state"] == "ready"
    assert restored["charge_error"] == state["charge_error"]


def test_recovery_retries_have_a_cooldown_and_a_persistent_attempt_limit(adapter, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("roamerx_edge.charge_control_adapter.time.time", lambda: now[0])
    fail_disconnect(adapter)
    power = {"available": True, "percent": 98, "charging": True, "charger_controller_mode": "legacy"}
    now[0] += 59
    adapter.observe_power(power)
    assert adapter._set_legacy_pile_state.call_count == 1
    for attempt in (2, 3):
        now[0] = 1000 + (attempt - 1) * 60
        adapter.observe_power(power)
        adapter._completion_thread.join(timeout=2)
        assert not adapter._completion_thread.is_alive()
        assert adapter.power_mode.snapshot()["normal_restore_attempts"] == attempt
    now[0] += 600
    adapter.observe_power(power)
    assert adapter._set_legacy_pile_state.call_count == 3
    assert "自动重试次数已用尽" in adapter.power_mode.snapshot()["charge_error"]


def test_delayed_bms_disconnect_recovers_without_repeating_return_or_posture(adapter, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("roamerx_edge.charge_control_adapter.time.time", lambda: now[0])
    fail_disconnect(adapter, manual=False)
    adapter._power_refresh = Mock(return_value=disconnected())
    adapter._set_legacy_pile_state = Mock(return_value={})
    adapter._lie_down_handler = Mock()
    adapter._stand_up_handler = Mock()
    completed = Mock()
    adapter.set_full_charge_handler(completed)
    now[0] += 60
    adapter.observe_power({"available": True, "percent": 100, "charging": False,
                           "charger_controller_mode": "arc_platform"})
    adapter._completion_thread.join(timeout=2)
    assert not adapter._completion_thread.is_alive()
    assert adapter.power_mode.snapshot()["mode"] == "cooling_standby"
    assert adapter.power_mode.snapshot()["normal_restore_pending"] is False
    assert adapter.power_mode.snapshot()["charge_error"] == ""
    adapter._set_legacy_pile_state.assert_called_once_with("unknown")
    adapter._run.assert_not_called()
    completed.assert_called_once()
    adapter._lie_down_handler.assert_not_called()
    adapter._stand_up_handler.assert_not_called()


def test_work_mode_change_preserves_pending_disconnect_recovery(adapter, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("roamerx_edge.charge_control_adapter.time.time", lambda: now[0])
    fail_disconnect(adapter)
    now[0] += 60
    adapter.observe_power({"available": False, "charging": False, "percent": 98})
    assert adapter._completion_thread is None
    adapter.set_work_mode("cooling_standby")
    assert adapter.power_mode.snapshot()["normal_restore_pending"] is True
    adapter.observe_power({"available": True, "charging": False, "percent": 98})
    adapter._completion_thread.join(timeout=2)
    assert adapter._set_legacy_pile_state.call_count == 2


def test_normal_service_restore_error_is_retained_and_retried(adapter):
    adapter.power_mode._update(mode="normal")
    adapter._power_refresh = Mock(return_value=disconnected())
    def run(action, command):
        if action == "arc_restore":
            raise RuntimeError("ARC exited 134")
        return {}
    adapter._run = Mock(side_effect=run)
    with pytest.raises(ProtocolError, match="ARC exited 134"):
        adapter.stop()
    state = adapter.power_mode.snapshot()
    assert state["normal_restore_pending"] is True
    assert state["charge_stage"] == "error"
    assert "切换正常模式充电控制器失败" in state["charge_error"]


def test_return_shell_cannot_mask_the_arbiter_exit_status(adapter):
    adapter._return_legacy_and_restore_arc()
    command = adapter._run.call_args.args[1]
    assert command.startswith("set -e; ")


def test_native_at_timeout_has_an_actionable_error_and_retains_diagnostics(adapter, monkeypatch):
    monkeypatch.setattr("roamerx_edge.charge_control_adapter.subprocess.run", Mock(return_value=SimpleNamespace(
        returncode=1, stdout="", stderr="Timeout waiting for OK response to command: AT+ROLE?",
    )))
    with pytest.raises(ProtocolError) as caught:
        ChargeControlAdapter._run(adapter, "arc_restore", "sudo fake-arbiter arc")
    assert caught.value.code == "CHARGE_AT_UNRESPONSIVE"
    assert "模块供电及串口连接" in str(caught.value)
    assert caught.value.details["action"] == "arc_restore"
    assert "AT+ROLE?" in caught.value.details["stderr"]


def test_concurrent_observations_do_not_queue_duplicate_restore_workers(adapter, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("roamerx_edge.charge_control_adapter.time.time", lambda: now[0])
    fail_disconnect(adapter)
    entered, release = threading.Event(), threading.Event()

    def blocked_return(_state):
        entered.set()
        assert release.wait(timeout=2)
        raise ProtocolError("CHARGE_CONTROL_FAILED", "AT+ROLE? timeout")

    adapter._set_legacy_pile_state = Mock(side_effect=blocked_return)
    power = {"available": True, "percent": 98, "charging": True, "charger_controller_mode": "legacy"}
    now[0] += 60
    try:
        adapter.observe_power(power)
        assert entered.wait(timeout=1)
        for _ in range(10):
            adapter.observe_power(power)
        adapter._set_legacy_pile_state.assert_called_once()
    finally:
        release.set()
        adapter._completion_thread.join(timeout=2)
    assert adapter.power_mode.snapshot()["normal_restore_attempts"] == 2


def test_standby_confirms_task_stop_before_stopping_services(adapter):
    events = []
    adapter.power_mode.enter_cooling = lambda: events.append("standby") or {"mode": "cooling_standby"}
    adapter.set_work_mode("cooling_standby", lambda: events.append("stopped") or {})
    assert events == ["stopped", "standby"]


def test_work_mode_changes_are_serialized(adapter):
    adapter._mode_transition_lock.acquire()
    try:
        with pytest.raises(ProtocolError, match="already running"):
            adapter.set_work_mode("normal")
    finally:
        adapter._mode_transition_lock.release()


def test_standby_stops_task_and_continuous_recording(adapter):
    processor = object.__new__(CommandProcessor)
    processor.charge_control_adapter = adapter
    processor.mapping_adapter = Mock(status=Mock(return_value={"state": "idle"}))
    processor.person_follow_controller = Mock()
    processor.task_executor = Mock()
    processor.task_executor.context = SimpleNamespace(task_execution_id="task-1", loop_session_id="loop-1")
    processor.task_executor.force_exit.return_value = {"robot_stopped": True}
    processor._prepare_power_standby()
    processor.task_executor.force_exit.assert_called_once_with("task-1", reason_code="POWER_STANDBY", reason_message="操作员切换省电待机")
    processor.task_executor.stop_loop_rosbag.assert_called_once_with("loop-1")
    processor.task_executor.force_exit.return_value = {"robot_stopped": False}
    with pytest.raises(ProtocolError, match="停车尚未确认"):
        processor._prepare_power_standby()


def test_standby_rejects_active_mapping_and_blocks_task_start(adapter):
    processor = object.__new__(CommandProcessor)
    processor.charge_control_adapter = adapter
    processor.mapping_adapter = Mock(status=Mock(return_value={"state": "recording"}))
    processor.task_executor = Mock(context=None)
    with pytest.raises(ProtocolError, match="建图"):
        processor._prepare_power_standby()
    adapter.power_mode._update(mode="cooling_standby")
    with pytest.raises(ProtocolError, match="正常工作"):
        processor._assert_normal_work_mode()


def test_only_below_twenty_percent_starts_automatic_charge(adapter):
    adapter.config.auto_charge_on_dock_enabled = True
    adapter.config.auto_charge_on_dock_confirmation_samples = 2
    adapter.start = Mock(return_value={})
    adapter.set_idle_provider(lambda: True)
    power = {**contact_feedback(), "charger_controller_mode": "legacy", "bluetooth_connected": True,
             "charge_pin": 1, "negative_contact": 1, "positive_contact": 1}
    sample(adapter, 20, **power)
    assert not adapter.start.called
    sample(adapter, 19, **power)
    adapter._auto_charge_thread.join(timeout=2)
    adapter.start.assert_called_once()


def test_confirmed_charge_preserves_normal_mode_and_keeps_bms_enabled(adapter):
    adapter._power_refresh = Mock(return_value={**contact_feedback(), "charger_controller_mode": "legacy",
                                               "bluetooth_connected": True, "charge_pin": 1,
                                               "negative_contact": 1, "positive_contact": 1})
    adapter.start()
    state = adapter.power_mode.snapshot()
    assert state["mode"] == "normal"
    assert state["auto_charge_enabled"] is True


def test_controller_start_waits_for_bms_current_before_reporting_charging(adapter):
    power = {**contact_feedback(), "percent": 19, "charging": False,
             "charger_controller_mode": "legacy", "bluetooth_connected": True,
             "charge_pin": 1, "negative_contact": 1, "positive_contact": 1}
    adapter._power_refresh = Mock(return_value=power)

    adapter.start()
    assert adapter.power_mode.snapshot()["charge_stage"] == "waiting_current"

    adapter.observe_power({**power, "charging": True})
    state = adapter.power_mode.snapshot()
    assert state["mode"] == "normal"
    assert state["charge_stage"] == "charging"


@pytest.mark.parametrize("mode", ["normal", "cooling_standby"])
def test_above_ninety_five_stops_charge_and_preserves_mode(adapter, mode):
    adapter.power_mode._update(mode=mode, transition_state="ready", auto_charge_enabled=True,
                               charge_stage="charging")
    adapter.power_mode.restore_normal = Mock(wraps=adapter.power_mode.restore_normal)
    adapter._power_refresh = (Mock(side_effect=[disconnected(), disconnected(),
        {"available": True, "charging": False, "current_a": -1.0, "charger_controller_mode": "arc_platform"},
        {"available": True, "charging": False, "current_a": -1.0, "charger_controller_mode": "arc_platform"},
    ]) if mode == "normal" else Mock(return_value=disconnected()))
    stand_up = Mock()
    adapter.set_posture_handlers(Mock(), stand_up)
    adapter.stop = Mock(wraps=adapter.stop)
    power = {"available": True, "percent": 95, "charging": True,
             "charger_controller_active": True, "charger_controller_mode": "legacy"}

    for _ in range(3):
        adapter.observe_power(power)
    adapter.stop.assert_not_called()

    for _ in range(3):
        adapter.observe_power({**power, "percent": 96})
    adapter._completion_thread.join(timeout=2)

    adapter.stop.assert_called_once_with(manual=False)
    state = adapter.power_mode.snapshot()
    assert state["mode"] == mode
    assert state["transition_state"] == "ready"
    assert state["auto_charge_enabled"] is False
    adapter.power_mode.restore_normal.assert_not_called()
    stand_up.assert_not_called()


def test_standby_bms_charging_is_adopted_into_full_charge_management(adapter):
    adapter.power_mode._update(mode="cooling_standby", transition_state="ready", auto_charge_enabled=False)
    power = {"available": True, "percent": 50, "charging": True,
             "charger_controller_active": True, "charger_controller_mode": "legacy",
             "legacy_charge_module": "lying"}
    adapter.observe_power(power)
    assert adapter.power_mode.snapshot()["auto_charge_enabled"] is True
    adapter.stop = Mock(return_value={})
    for index in range(3):
        adapter.observe_power({**power, "percent": 96, "power_sample_id": str(index)})
    adapter._completion_thread.join(timeout=2)
    adapter.stop.assert_called_once_with(manual=False)


def test_one_repeated_full_bms_sample_cannot_trigger_disconnect(adapter):
    adapter.power_mode._update(mode="cooling_standby", transition_state="ready", auto_charge_enabled=True)
    adapter.stop = Mock()
    for _ in range(10):
        adapter.observe_power({"available": True, "percent": 96, "charging": True,
                               "charger_controller_active": True, "power_sample_id": "same"})
    adapter.stop.assert_not_called()
    assert adapter._completion_thread is None


def test_restart_preserves_normal_charging_mode(adapter):
    adapter.power_mode._update(mode="normal", charge_stage="charging", auto_charge_enabled=True)
    state = adapter.power_mode.reconcile_startup()
    assert state["mode"] == "normal"
    assert state["auto_charge_enabled"] is True


def test_failed_normal_start_exposes_an_error_state(adapter):
    adapter.power_mode.runner = Mock(side_effect=RuntimeError("service unavailable"))
    with pytest.raises(RuntimeError):
        adapter.set_work_mode("normal")
    assert adapter.power_mode.snapshot()["transition_state"] == "error"


def test_full_charge_callback_never_moves_even_if_normal_mode_was_selected_concurrently():
    from roamerx_edge.app import EdgeAgentApplication
    app = object.__new__(EdgeAgentApplication)
    app._docking_undock_pending = True
    app.navigation = Mock()
    app._finish_docking_undock()
    assert app._docking_undock_pending is False
    assert app.navigation.mock_calls == []
