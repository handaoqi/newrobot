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


def test_reconnect_failure_backoff_is_persisted_bounded_and_cleared_on_success(tmp_path):
    from unittest.mock import Mock
    helper = load_helper()
    controller = helper.BluetoothAudio.__new__(helper.BluetoothAudio)
    controller.state_path = tmp_path / "speaker.json"
    controller.save(ADDRESS, "TG-117")
    controller.status = Mock(return_value={"speaker": {"online": False}})
    controller.connect = Mock(side_effect=RuntimeError("Host is down"))
    clock = [1000.0]
    with patch.object(helper.time, "time", side_effect=lambda: clock[0]):
        for delay in (8, 16, 32, 60, 60):
            with pytest.raises(RuntimeError, match="Host is down"):
                controller.reconnect()
            retry = controller.saved()["reconnect_retry"]
            assert retry["not_before_unix"] == clock[0] + delay
            attempts = controller.connect.call_count
            clock[0] += 1
            assert controller.reconnect()["reconnect"] == "backoff"
            assert controller.connect.call_count == attempts
            clock[0] = retry["not_before_unix"]
        controller.status.return_value = {"speaker": {"online": True}}
        assert controller.reconnect()["reconnect"] == "connected"
        assert "reconnect_retry" not in controller.saved()


def test_manual_selection_resets_retry_and_clock_shift_does_not_block_reconnect(tmp_path):
    from unittest.mock import Mock
    helper = load_helper()
    controller = helper.BluetoothAudio.__new__(helper.BluetoothAudio)
    controller.state_path = tmp_path / "speaker.json"
    controller.save(ADDRESS, "TG-117")
    saved = controller.saved()
    saved["reconnect_retry"] = {"failures": 3, "not_before_unix": 9999999}
    controller._write_saved(saved)
    controller.status = Mock(return_value={"speaker": {"online": False}})
    controller.connect = Mock(return_value={"connected": True})
    with patch.object(helper.time, "time", return_value=1000):
        assert controller.reconnect() == {"connected": True}
    controller.connect.assert_called_once_with(ADDRESS, timeout=6)
    controller.save(ADDRESS, "TG-117")
    assert "reconnect_retry" not in controller.saved()


def test_discovery_is_rejected_before_adapter_changes_while_audio_is_active():
    from unittest.mock import Mock
    helper = load_helper()
    controller = helper.BluetoothAudio.__new__(helper.BluetoothAudio)
    controller.objects = Mock(return_value={"transport": {"org.bluez.MediaTransport1": {"State": "active"}}})
    controller.adapter = Mock()
    with pytest.raises(RuntimeError, match="Stop Bluetooth playback"):
        controller.scan()
    controller.adapter.assert_not_called()


def test_speaker_discovery_uses_classic_bluetooth_and_always_stops():
    from unittest.mock import Mock
    helper = load_helper()
    controller = helper.BluetoothAudio.__new__(helper.BluetoothAudio)
    controller.objects = Mock(return_value={})
    adapter = Mock()
    controller.adapter = Mock(return_value=("adapter", adapter))
    controller.status = Mock(side_effect=RuntimeError("status failed"))
    with patch.object(helper.time, "sleep"), pytest.raises(RuntimeError, match="status failed"):
        controller.scan()
    adapter.SetDiscoveryFilter.assert_called_once_with({"Transport": "bredr"}, timeout=5)
    adapter.StopDiscovery.assert_called_once_with(timeout=5)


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


def test_reconnect_restores_saved_volume_once_per_pulse_sink_instance(tmp_path):
    from unittest.mock import Mock
    helper = load_helper()
    controller = helper.BluetoothAudio.__new__(helper.BluetoothAudio)
    controller.state_path = tmp_path / "speaker.json"
    controller.save(ADDRESS, "TG-117", volume=65)
    controller.status = Mock(return_value={"speaker": {
        "online": True, "sink": "bluez_sink.test", "sink_index": 4, "volume_percent": 100,
    }})
    controller._pulse_instance = Mock(return_value="boot:100")
    with patch.object(helper, "pulse") as pulse:
        controller.reconnect()
        controller.reconnect()
        assert pulse.call_count == 2
        pulse.assert_any_call("set-sink-volume", "bluez_sink.test", "65%")
        controller._pulse_instance.return_value = "boot:200"
        controller.reconnect()
        assert pulse.call_count == 4


def test_session_volume_restore_does_not_override_manual_adjustments(tmp_path):
    from unittest.mock import Mock
    helper = load_helper()
    controller = helper.BluetoothAudio.__new__(helper.BluetoothAudio)
    controller.state_path = tmp_path / "speaker.json"
    controller.save(ADDRESS, "TG-117", volume=65)
    controller._pulse_instance = Mock(return_value="boot:100")
    speaker = {"online": True, "sink": "bluez_sink.test", "sink_index": 4}
    with patch.object(helper, "pulse") as pulse:
        controller._restore_session_volume(speaker, controller.saved())
        speaker["volume_percent"] = 50
        controller._restore_session_volume(speaker, controller.saved())
        assert pulse.call_count == 2


@pytest.mark.parametrize("codec,state,switched", [
    ("sbc", "IDLE", False), ("sbc_xq_512", "RUNNING", False),
    ("sbc_xq_512", "SUSPENDED", True), ("sbc_xq_453", "IDLE", True),
    ("aac", "IDLE", False),
])
def test_restore_speech_codec_only_switches_idle_xq_outputs(codec, state, switched):
    helper = load_helper()
    with patch.object(helper, "pulse") as pulse:
        assert helper.BluetoothAudio._restore_speech_codec({
            "codec": codec, "sink_state": state, "address": ADDRESS,
        }) is switched
        if switched:
            pulse.assert_called_once_with("send-message",
                "/card/bluez_card.4B_5C_9B_45_47_B0/bluez", "switch-codec", '"sbc"')
        else:
            pulse.assert_not_called()


def test_sink_snapshot_exposes_negotiated_codec_and_format():
    helper = load_helper()
    snapshot = helper.sink_snapshot({"name": "bluez_sink.test", "state": "IDLE",
        "properties": {"bluetooth.codec": "sbc"}, "sample_specification": "s16le 2ch 44100Hz"},
        ADDRESS, "TG-117")
    assert snapshot["codec"] == "sbc"
    assert snapshot["sample_specification"] == "s16le 2ch 44100Hz"
    assert snapshot["sink_state"] == "IDLE"


def test_reconnect_refreshes_sink_after_codec_change_before_restoring_volume(tmp_path):
    from unittest.mock import Mock
    helper = load_helper()
    controller = helper.BluetoothAudio.__new__(helper.BluetoothAudio)
    controller.state_path = tmp_path / "speaker.json"
    controller.save(ADDRESS, "TG-117", volume=65)
    old = {"online": True, "address": ADDRESS, "codec": "sbc_xq_512", "sink_state": "IDLE"}
    new = {"online": True, "address": ADDRESS, "codec": "sbc", "sink_state": "IDLE"}
    controller.status = Mock(side_effect=[{"speaker": old}, {"speaker": new}])
    controller._restore_session_volume = Mock()
    with patch.object(helper, "pulse"):
        assert controller.reconnect()["reconnect"] == "connected"
    controller._restore_session_volume.assert_called_once_with(new, controller.saved())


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
