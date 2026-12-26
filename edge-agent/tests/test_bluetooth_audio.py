import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from roamerx_edge.audio_control_adapter import AudioControlAdapter
from roamerx_edge.config import AudioControlConfig
from roamerx_edge.protocol import ProtocolError, decode_message


ADDRESS = "4B:5C:9B:45:47:B0"


def load_helper():
    spec = importlib.util.spec_from_file_location("bluetooth_audio", Path(__file__).parents[1] / "tools/bluetooth_audio.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper


def helper_class():
    return load_helper().BluetoothAudio


@pytest.mark.parametrize("action", ["scan", "reconnect"])
def test_user_operations_wait_and_background_reconnect_yields(tmp_path, action):
    helper = load_helper()
    with patch.object(helper, "BluetoothAudio") as controller, patch.object(
        helper.fcntl, "flock", side_effect=[BlockingIOError(), None]
    ) as flock, patch.object(helper.time, "sleep") as sleep, patch(
        "sys.argv", ["bluetooth-audio", "--action", action, "--state-path", str(tmp_path / "speaker.json")]
    ):
        controller.return_value.scan.return_value = {"devices": []}
        assert helper.main() == 0
    if action == "scan":
        assert flock.call_count == 2
        sleep.assert_called_once_with(0.1)
        controller.return_value.scan.assert_called_once()
    else:
        assert flock.call_count == 1
        controller.return_value.reconnect.assert_not_called()


def test_saved_selection_retains_volume_and_manual_disconnect_pauses_reconnect(tmp_path):
    cls = helper_class()
    controller = cls.__new__(cls)
    controller.state_path = tmp_path / "speaker.json"
    controller.save(ADDRESS, "TG-117", volume=73)
    controller.save(ADDRESS, "TG-117", auto_connect=False)
    assert controller.saved()["volume_percent"] == 73
    assert controller.reconnect() == {"reconnect": "paused"}
    controller.save(ADDRESS, "TG-117")
    assert controller.saved()["auto_connect"] is True
    controller.save("AA:BB:CC:DD:EE:FF", "Other")
    assert "volume_percent" not in controller.saved()


def test_reconnect_only_connects_when_selected_output_is_offline(tmp_path):
    from unittest.mock import Mock
    cls = helper_class()
    controller = cls.__new__(cls)
    controller.state_path = tmp_path / "speaker.json"
    controller.save(ADDRESS, "TG-117")
    controller.status = Mock(return_value={"speaker": {"online": True}})
    controller.connect = Mock(return_value={"connected": True})
    assert controller.reconnect()["reconnect"] == "connected"
    controller.connect.assert_not_called()
    controller.status.return_value = {"speaker": {"online": False}}
    assert controller.reconnect() == {"connected": True}
    controller.connect.assert_called_once_with(ADDRESS, timeout=6)


def test_bluetooth_volume_uses_helper_and_returns_measured_state():
    snapshot = {"selected_address": ADDRESS, "devices": [],
                "speaker": {"online": True, "volume_percent": 67}}
    with patch("roamerx_edge.audio_control_adapter.subprocess.run", return_value=SimpleNamespace(
        returncode=0, stdout=json.dumps(snapshot), stderr=""
    )) as run:
        result = AudioControlAdapter(AudioControlConfig()).set_volume("speaker_3588_bluetooth", 67)
    assert result["speaker_3588_bluetooth"]["volume_percent"] == 67
    assert result["bluetooth_3588"]["selected_address"] == ADDRESS
    assert "--action volume --volume 67" in run.call_args.args[0][-1]


@pytest.mark.parametrize("address", ["", "x; touch /tmp/injected", "AA:BB:CC:DD:EE"])
def test_invalid_address_never_reaches_ssh(address):
    with patch("roamerx_edge.audio_control_adapter.subprocess.run") as run:
        with pytest.raises(ProtocolError):
            AudioControlAdapter(AudioControlConfig()).bluetooth("connect", address)
    run.assert_not_called()


def test_helper_failure_is_reported():
    with patch("roamerx_edge.audio_control_adapter.subprocess.run", return_value=SimpleNamespace(
        returncode=1, stdout='{"error":"Speaker disconnected"}', stderr=""
    )), pytest.raises(ProtocolError, match="Speaker disconnected"):
        AudioControlAdapter(AudioControlConfig()).bluetooth("status")


def test_protocol_accepts_bluetooth_commands_and_rejects_invalid_operation():
    payload = json.loads((Path(__file__).parent / "fixtures/task_start.json").read_text())
    payload["message_type"] = "audio.bluetooth"
    payload["payload"]["command"] = {"operation": "connect", "address": ADDRESS}
    assert decode_message(payload).message_type == "audio.bluetooth"
    payload["payload"]["command"] = {"operation": "shell"}
    with pytest.raises(ProtocolError):
        decode_message(payload)
    payload["message_type"] = "audio.volume"
    payload["payload"]["command"] = {"target": "speaker_3588_bluetooth", "volume": 50}
    assert decode_message(payload).message_type == "audio.volume"


def test_sink_selection_excludes_usb_and_handsfree_outputs():
    spec = importlib.util.spec_from_file_location("bluetooth_audio", Path(__file__).parents[1] / "tools/bluetooth_audio.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    sinks = [
        {"name": "alsa_output.usb-device"},
        {"name": "bluez_sink.4B_5C_9B_45_47_B0.handsfree", "properties": {"bluetooth.protocol": "headset_head_unit"}},
        {"name": "bluez_sink.4B_5C_9B_45_47_B0.a2dp_sink", "volume": {"left": {"value": 32768}}, "mute": True},
    ]
    sink = helper.speaker_sink(sinks, ADDRESS)
    assert sink is sinks[2]
    assert helper.speaker_sink(sinks, "AA:BB:CC:DD:EE:FF") is None
    snapshot = helper.sink_snapshot(sink, ADDRESS, "TG-117")
    assert snapshot["volume_percent"] == 50
    assert snapshot["muted"] is True
