import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from roamerx_edge.app import EdgeAgentApplication
from roamerx_edge.lifecycle import StartupPresence
from roamerx_edge.ros_adapter import RosRuntime


def runtime(*, alive=False, callbacks_done=True):
    value = object.__new__(RosRuntime)
    value._stopped = threading.Event()
    value._stop_lock = threading.Lock()
    value._destroyed = False
    value.thread = Mock(ident=123)
    value.thread.is_alive.return_value = alive
    value.executor = Mock()
    value.executor.shutdown.return_value = callbacks_done
    value.node = Mock()
    return value


def test_executor_and_callbacks_finish_before_destroying_handles():
    value = runtime()
    events = []
    value.executor.wake.side_effect = lambda: events.append("wake")
    value.thread.join.side_effect = lambda **_: events.append("join")
    value.executor.shutdown.side_effect = lambda **_: events.append("shutdown") or True
    value.executor._executor.shutdown.side_effect = lambda **_: events.append("pool")
    value.executor.remove_node.side_effect = lambda _: events.append("remove")
    value.node.destroy_node.side_effect = lambda: events.append("destroy")
    value.stop()
    value.stop()
    assert events == ["wake", "join", "shutdown", "pool", "remove", "destroy"]


@pytest.mark.parametrize("alive,callbacks_done", [(True, True), (False, False)])
def test_shutdown_never_destroys_a_node_still_in_use(alive, callbacks_done):
    value = runtime(alive=alive, callbacks_done=callbacks_done)
    with pytest.raises(RuntimeError, match="retaining live node"):
        value.stop()
    value.node.destroy_node.assert_not_called()


def test_startup_publishes_not_ready_without_waiting_for_ros():
    mqtt = Mock()
    config = SimpleNamespace(robot=SimpleNamespace(id="test", current_map_id="map", current_map_version="v1", agent_version="test"))
    value = StartupPresence(mqtt, config, threading.Event(), Mock())
    mqtt.wait_connected.return_value = True
    mqtt.publish_status.side_effect = lambda _: value.finished.set()
    value._run()
    assert mqtt.publish_status.call_args.args[0]["runtime"] == {
        "ros_ready": False, "nav_ready": False, "startup_phase": "initializing",
    }
    assert mqtt.publish_presence.call_args_list[0].args[0] == "presence.online"


def test_initializing_commands_are_rejected_instead_of_silently_dropped():
    raw = json.loads((Path(__file__).parent / "fixtures/task_start.json").read_text())
    mqtt = Mock()
    config = SimpleNamespace(robot=SimpleNamespace(id=raw["robot_id"]))
    value = StartupPresence(mqtt, config, threading.Event(), Mock())
    value.reject_command(raw)
    payload = mqtt.publish_ack.call_args.args[1]["payload"]
    assert payload["ack"] == "rejected"
    assert payload["reason_code"] == "EDGE_INITIALIZING"


@pytest.mark.parametrize("stale,executor_alive", [(True, True), (False, False)])
def test_watchdog_does_not_mask_a_stuck_status_loop_or_dead_executor(monkeypatch, stale, executor_alive):
    value = object.__new__(EdgeAgentApplication)
    value.stop_event = Mock()
    value.stop_event.wait.side_effect = [False, True]
    value._loop_progress = {name: time.monotonic() - (100 if stale else 0) for name in ("heartbeat", "status")}
    value.ros_runtime = Mock()
    value.ros_runtime.is_alive.return_value = executor_alive
    ping = Mock()
    monkeypatch.setattr("roamerx_edge.app._watchdog_ping", ping)
    value._watchdog_loop()
    ping.assert_not_called()


def test_bms_loop_does_not_wait_for_network_audio_or_service_status_probes():
    value = object.__new__(EdgeAgentApplication)
    value.stop_event = Mock()
    value.stop_event.wait.side_effect = [False, True]
    value.system_telemetry = Mock()
    value.system_telemetry.poll_power.return_value = {"available": True, "percent": 19}
    value.charge_control_adapter = Mock()
    value.power_mode_controller = Mock()
    value._power_telemetry_loop()
    value.charge_control_adapter.observe_power.assert_called_once_with({"available": True, "percent": 19})
    value.system_telemetry.poll.assert_not_called()
    value.power_mode_controller.refresh_service_status.assert_not_called()


def test_bms_loop_recovers_after_a_transient_collection_failure():
    value = object.__new__(EdgeAgentApplication)
    value.stop_event = Mock()
    value.stop_event.wait.side_effect = [False, False, True]
    value.system_telemetry = Mock()
    value.system_telemetry.poll_power.side_effect = [RuntimeError("SSH timeout"), {"available": True}]
    value.charge_control_adapter = Mock()
    value._power_telemetry_loop()
    value.charge_control_adapter.observe_power.assert_called_once_with({"available": True})
