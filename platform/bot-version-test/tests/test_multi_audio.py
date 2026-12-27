import io
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from bike_bot.audio_commands import AudioCommandClient, PlaybackSuperseded
from bike_bot.config import AudioPlaybackConfig
from bike_bot import sync_audio_player


def message(prefix, outputs, **extra):
    return prefix + " " + json.dumps({"outputs": outputs, **extra}) + "\n"


@pytest.fixture
def setup_player():
    owner = AudioCommandClient.__new__(AudioCommandClient)
    owner.config = SimpleNamespace(robot=SimpleNamespace(code="multi-test"), audio_playback=AudioPlaybackConfig(
        remote_host="3588", bluetooth_enabled=True,
    ))
    local = Mock()
    local.poll.return_value = 0
    local.stdout.readline.return_value = message("READY", ["nx"], tai_ns=1000000000)
    local.stdout.read.return_value = message("RESULT", ["nx"])
    remote = Mock()
    stdin, stdout, stderr = Mock(), Mock(), Mock()
    stdout.readline.return_value = message("READY", ["3588", "3588_bluetooth"],
                                          tai_ns=1000000000, latency_ms={"3588_bluetooth": 150})
    stdout.read.return_value = message("RESULT", ["3588", "3588_bluetooth"])
    stdout.channel.exit_status_ready.return_value = True
    remote.exec_command.return_value = (stdin, stdout, stderr)
    owner._connect_remote = Mock(return_value=remote)
    owner._local_audio_endpoint = Mock(return_value="hw:CARD=NX,DEV=0")
    owner._remote_audio_endpoints = Mock(return_value=("hw:CARD=USB,DEV=0", "usb-sink"))
    owner._assert_synchronized_clocks = Mock()
    owner._acquire_nx_audio_lease = Mock()
    owner._release_nx_audio_lease = Mock()
    owner._prepare_sync_pcm = Mock(return_value=Mock(spec=Path))
    owner._register_processes = Mock()
    owner._clear_processes = Mock()
    owner._remote_command = Mock(return_value=json.dumps({"speaker": {
        "online": True, "sink": "bluez_sink.test.a2dp_sink",
    }}))
    event = threading.Event()
    with patch("bike_bot.multi_audio.subprocess.Popen", return_value=local), patch(
        "bike_bot.multi_audio.time.clock_gettime_ns", return_value=1000000000
    ), patch("bike_bot.multi_audio.pcm_duration", return_value=1):
        yield SimpleNamespace(owner=owner, local=local, remote=remote, stdin=stdin, stdout=stdout, event=event,
                              play=lambda **kw: owner._play_audio_dual(Path("alert.mp3"), event, **kw))


def test_three_outputs_share_deadline_and_cleanup(setup_player):
    s = setup_player
    result = s.play(allow_single_fallback=True)
    assert result.active_outputs == ("nx", "3588", "3588_bluetooth")
    assert not result.as_response_payload()["degraded"]
    assert s.local.stdin.write.call_args == s.stdin.write.call_args
    assert s.stdin.write.call_args.args[0] == "START 1800000000\n"
    s.remote.close.assert_called_once()
    s.owner._prepare_sync_pcm.return_value.unlink.assert_called_once_with(missing_ok=True)
    s.owner._release_nx_audio_lease.assert_called_once()


def test_bluetooth_only_does_not_require_host_clock_sync(setup_player):
    s = setup_player
    s.owner._local_audio_endpoint.side_effect = RuntimeError("NX offline")
    s.owner._remote_audio_endpoints.side_effect = RuntimeError("USB offline")
    s.stdout.readline.return_value = message("READY", ["3588_bluetooth"], tai_ns=9000000000)
    s.stdout.read.return_value = message("RESULT", ["3588_bluetooth"])
    result = s.play(allow_single_fallback=True)
    assert result.active_outputs == ("3588_bluetooth",)
    assert result.as_response_payload()["degraded"]
    s.owner._assert_synchronized_clocks.assert_not_called()
    s.owner._acquire_nx_audio_lease.assert_not_called()
    assert int(s.stdin.write.call_args.args[0].split()[1]) >= 9800000000


def test_bluetooth_readiness_failure_keeps_other_outputs(setup_player):
    s = setup_player
    s.stdout.readline.return_value = message("READY", ["3588"], errors={"3588_bluetooth": "disconnected"})
    s.stdout.read.return_value = message("RESULT", ["3588"])
    result = s.play(allow_single_fallback=True)
    assert result.active_outputs == ("nx", "3588")
    assert result.unavailable_outputs == {"3588_bluetooth": "disconnected"}


def test_strict_policy_does_not_start_partial_group(setup_player):
    s = setup_player
    s.stdout.readline.return_value = message("READY", ["3588"], errors={"3588_bluetooth": "offline"})
    with pytest.raises(RuntimeError, match="3588_bluetooth=offline"):
        s.play(allow_single_fallback=False)
    s.local.stdin.write.assert_not_called()
    s.stdin.write.assert_not_called()
    s.remote.close.assert_called_once()


def test_cancel_after_remote_copy_cleans_up_without_start(setup_player):
    s = setup_player
    s.remote.open_sftp.return_value.put.side_effect = lambda *_: s.event.set()
    with pytest.raises(PlaybackSuperseded):
        s.play(allow_single_fallback=True)
    s.stdin.write.assert_not_called()
    assert any("rm -f" in call.args[1] for call in s.owner._remote_command.call_args_list)
    s.remote.close.assert_called_once()


def test_busy_nx_still_plays_remote_outputs(setup_player):
    s = setup_player
    s.owner._acquire_nx_audio_lease.side_effect = RuntimeError("NX busy")
    result = s.play(allow_single_fallback=True)
    assert result.active_outputs == ("3588", "3588_bluetooth")
    assert result.unavailable_outputs == {"nx": "NX busy"}
    s.owner._release_nx_audio_lease.assert_not_called()


def test_missing_nx_keeps_two_remote_outputs_and_reports_timing(setup_player):
    s = setup_player
    s.owner._local_audio_endpoint.side_effect = RuntimeError("NX USB missing")
    s.stdout.readline.return_value = message("READY", ["3588", "3588_bluetooth"],
        tai_ns=9000000000, latency_ms={"3588": 0, "3588_bluetooth": 1100})
    s.stdout.read.return_value = message("RESULT", ["3588", "3588_bluetooth"],
        starts={"3588": 10200000000, "3588_bluetooth": 9104000000},
        latency_ms={"3588": 0, "3588_bluetooth": 1100})
    result = s.play(allow_single_fallback=True)
    assert result.active_outputs == ("3588", "3588_bluetooth")
    assert result.playback_mode == "dual"
    assert result.as_response_payload()["degraded"]
    assert result.unavailable_outputs == {"nx": "NX USB missing"}
    assert result.synchronization["estimated_skew_ms"] == 4
    assert int(s.stdin.write.call_args.args[0].split()[1]) >= 10200000000
    s.owner._assert_synchronized_clocks.assert_not_called()
    s.owner._acquire_nx_audio_lease.assert_not_called()


def test_large_bluetooth_queue_extends_shared_three_output_deadline(setup_player):
    s = setup_player
    s.stdout.readline.return_value = message("READY", ["3588", "3588_bluetooth"],
        tai_ns=1000000000, latency_ms={"3588_bluetooth": 1500})
    s.play(allow_single_fallback=True)
    assert s.local.stdin.write.call_args == s.stdin.write.call_args
    assert s.stdin.write.call_args.args[0] == "START 2600000000\n"


@pytest.mark.parametrize("remote_tai,valid", [(1005000000, True), (38005000000, False)])
def test_clock_domain_check_rejects_tai_epoch_mismatch(setup_player, remote_tai, valid):
    s = setup_player
    tracking = Mock()
    tracking.read.return_value = b"System time : 0.000001 seconds fast of NTP time"
    tracking.channel.recv_exit_status.return_value = 0
    timestamp = Mock()
    timestamp.read.return_value = str(remote_tai).encode()
    timestamp.channel.recv_exit_status.return_value = 0
    s.remote.exec_command.side_effect = [(Mock(), tracking, Mock()), (Mock(), timestamp, Mock())]
    with patch("bike_bot.audio_commands.subprocess.run", return_value=SimpleNamespace(
        returncode=0, stdout="System time : 0.000001 seconds fast of NTP time"
    )), patch("bike_bot.audio_commands.time.clock_gettime_ns", side_effect=[1000000000, 1010000000]):
        if valid:
            AudioCommandClient._assert_synchronized_clocks(s.owner, s.remote)
        else:
            with pytest.raises(RuntimeError, match="CLOCK_TAI domains differ"):
                AudioCommandClient._assert_synchronized_clocks(s.owner, s.remote)


def test_output_failure_after_start_is_reported(setup_player):
    s = setup_player
    s.stdout.read.return_value = message("RESULT", ["3588"], errors={"3588_bluetooth": "link lost"})
    result = s.play(allow_single_fallback=True)
    assert result.active_outputs == ("nx", "3588")
    assert result.unavailable_outputs["3588_bluetooth"] == "link lost"


def test_player_applies_bluetooth_latency_and_closes_all_players(monkeypatch, capsys):
    alsa, pulse = Mock(), Mock(latency_ms=180)
    alsa.play_at.return_value = pulse.play_at.return_value = 1
    monkeypatch.setattr(sync_audio_player, "AlsaPlayer", Mock(return_value=alsa))
    monkeypatch.setattr(sync_audio_player, "PulsePlayer", Mock(return_value=pulse))
    monkeypatch.setattr(sys, "stdin", io.StringIO("START 1000000000\n"))
    result = sync_audio_player.run_outputs([
        {"name": "usb", "backend": "alsa", "device": "hw:1", "latency_ms": 0},
        {"name": "bt", "backend": "pulse", "device": "bluez_sink.test", "latency_ms": 150},
    ], Path("alert.wav"))
    assert result == 0
    alsa.play_at.assert_called_once_with(1000000000)
    pulse.play_at.assert_called_once_with(820000000)
    alsa.close.assert_called_once()
    pulse.close.assert_called_once()
    assert set(json.loads(capsys.readouterr().out.split("RESULT ")[1])["outputs"]) == {"usb", "bt"}
