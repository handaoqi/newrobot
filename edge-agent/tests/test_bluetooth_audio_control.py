import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from roamerx_edge.audio_control_adapter import AudioControlAdapter
from roamerx_edge.config import AudioControlConfig
from roamerx_edge.protocol import ProtocolError


ADDRESS = "4B:5C:9B:45:47:B0"
SINK = "bluez_sink.4B_5C_9B_45_47_B0.a2dp_sink"


def test_connect_returns_separate_bluetooth_and_speaker_status(monkeypatch):
    snapshot = {"available": True, "selected_address": ADDRESS,
                "speaker": {"online": True, "sink": SINK, "volume_percent": 65}}
    runner = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(snapshot), stderr=""))
    monkeypatch.setattr("roamerx_edge.audio_control_adapter.subprocess.run", runner)

    result = AudioControlAdapter(AudioControlConfig()).bluetooth("connect", ADDRESS.lower())

    assert result["bluetooth_3588"]["selected_address"] == ADDRESS
    assert "speaker" not in result["bluetooth_3588"]
    assert result["speaker_3588_bluetooth"] == snapshot["speaker"]
    assert f"--address {ADDRESS}" in runner.call_args.args[0][-1]


@pytest.mark.parametrize("operation,address", [("reset", ADDRESS), ("connect", "bad; address"), ("disconnect", "")])
def test_invalid_operations_never_reach_ssh(monkeypatch, operation, address):
    runner = Mock()
    monkeypatch.setattr("roamerx_edge.audio_control_adapter.subprocess.run", runner)
    with pytest.raises(ProtocolError):
        AudioControlAdapter(AudioControlConfig()).bluetooth(operation, address)
    runner.assert_not_called()


@pytest.mark.parametrize("stdout,code", [("not json", 0), ("[]", 0), ('{"error":"disconnected"}', 1)])
def test_helper_failures_are_reported_as_failed_commands(monkeypatch, stdout, code):
    monkeypatch.setattr("roamerx_edge.audio_control_adapter.subprocess.run", Mock(
        return_value=SimpleNamespace(returncode=code, stdout=stdout, stderr="helper failed"),
    ))
    with pytest.raises(ProtocolError):
        AudioControlAdapter(AudioControlConfig()).bluetooth("status")


def test_bluetooth_volume_uses_its_own_target():
    adapter = AudioControlAdapter(AudioControlConfig())
    adapter.bluetooth = Mock(return_value={"speaker_3588_bluetooth": {"volume_percent": 65}})
    result = adapter.set_volume("speaker_3588_bluetooth", 65)
    adapter.bluetooth.assert_called_once_with("volume", volume=65)
    assert result["target"] == "speaker_3588_bluetooth"


def test_helper_selects_only_the_requested_a2dp_speaker():
    path = Path(__file__).parents[1] / "tools" / "bluetooth_audio.py"
    spec = importlib.util.spec_from_file_location("bluetooth_audio_helper", path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    expected = {"name": SINK, "properties": {"bluetooth.protocol": "a2dp_sink"}}
    sinks = [
        {"name": "alsa_output.usb-speaker"},
        {"name": "bluez_sink.11_22_33_44_55_66.a2dp_sink"},
        {"name": SINK, "properties": {"bluetooth.protocol": "headset_head_unit"}},
        expected,
    ]
    assert helper.speaker_sink(sinks, ADDRESS) is expected
    assert helper.speaker_sink(sinks, "") is None
