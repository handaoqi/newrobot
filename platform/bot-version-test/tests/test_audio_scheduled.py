from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from bike_bot.audio_commands import AudioCommandClient, PlaybackSuperseded  # noqa: E402


class ScheduledAudioTests(unittest.TestCase):
    def setUp(self):
        self.cancel = threading.Event()
        self.client = AudioCommandClient.__new__(AudioCommandClient)
        self.client.config = SimpleNamespace(audio_playback=SimpleNamespace(
            remote_host="3588",
            remote_temp_dir="/tmp",
            sync_enabled=True,
            sync_ready_timeout_seconds=1,
            sync_lead_time_ms=800,
            local_latency_compensation_ms=0,
            remote_latency_compensation_ms=0,
            pulse_server="",
        ))
        self.client.config.robot = SimpleNamespace(code="test-robot")
        self.local = Mock(returncode=0)
        self.local.poll.return_value = 0
        self.local.stdout.readline.return_value = "READY\n"
        self.local.stdout.read.return_value = "STARTED 1800000000 DELTA_NS 0\n"
        self.local.stderr.read.return_value = ""
        self.remote = Mock()
        self.remote_stdin = Mock()
        self.remote_stdout = Mock()
        self.remote_stdout.readline.return_value = "READY\n"
        self.remote_stdout.read.return_value = b"STARTED 1800100000 DELTA_NS 100000\n"
        self.remote_stdout.channel.exit_status_ready.return_value = True
        self.remote_stdout.channel.recv_exit_status.return_value = 0
        self.remote_stderr = Mock()
        self.remote_stderr.read.return_value = b""
        self.remote.exec_command.return_value = (
            self.remote_stdin, self.remote_stdout, self.remote_stderr,
        )
        self.client._connect_remote = Mock(return_value=self.remote)
        self.client._local_audio_endpoint = Mock(return_value="hw:CARD=NX,DEV=0")
        self.client._remote_audio_endpoints = Mock(return_value=("hw:CARD=Remote,DEV=0", "usb-sink"))
        self.client._assert_synchronized_clocks = Mock()
        self.client._acquire_nx_audio_lease = Mock()
        self.client._release_nx_audio_lease = Mock()
        self.pcm_path = Mock(spec=Path)
        self.client._prepare_sync_pcm = Mock(return_value=self.pcm_path)
        self.client._register_processes = Mock()
        self.client._clear_processes = Mock()
        self.client._remote_command = Mock()
        self.client._stop_remote_playback = Mock()
        self.client._play_audio_local = Mock(return_value="nx-player")
        self.client._play_audio_remote = Mock(return_value="3588-player")
        popen_patch = patch("bike_bot.audio_commands.subprocess.Popen", return_value=self.local)
        self.popen = popen_patch.start()
        self.addCleanup(popen_patch.stop)
        clock_patch = patch("bike_bot.audio_commands.time.clock_gettime_ns", return_value=1_000_000_000)
        self.clock = clock_patch.start()
        self.addCleanup(clock_patch.stop)

    def play(self, *, allow_single_fallback=True):
        return self.client._play_audio_dual(
            Path("alert.wav"), self.cancel, allow_single_fallback=allow_single_fallback,
        )

    def assert_no_start(self):
        self.local.stdin.write.assert_not_called()
        self.remote_stdin.write.assert_not_called()

    def assert_cleaned_up(self):
        self.remote.close.assert_called_once()
        self.pcm_path.unlink.assert_called_once_with(missing_ok=True)
        self.client._release_nx_audio_lease.assert_called_once_with(
            self.client._acquire_nx_audio_lease.return_value,
        )

    def test_both_ready_use_common_start_time_and_latency_compensation(self):
        self.client.config.audio_playback.local_latency_compensation_ms = 12.5
        self.client.config.audio_playback.remote_latency_compensation_ms = 35.25

        result = self.play()

        self.assertEqual(result.playback_mode, "dual")
        self.assertEqual(result.active_outputs, ("nx", "3588"))
        self.assertFalse(result.as_response_payload()["degraded"])
        self.assertEqual(result.unavailable_outputs, {})
        self.clock.assert_called_once()
        self.local.stdin.write.assert_called_once_with("START 1787500000\n")
        self.remote_stdin.write.assert_called_once_with("START 1764750000\n")
        self.local.stdin.flush.assert_called_once()
        self.remote_stdin.flush.assert_called_once()
        self.assertIn("trigger_skew_ms=0.1", result.player)
        self.assertIn("setsid --wait", self.remote.exec_command.call_args.args[0])
        self.client._play_audio_local.assert_not_called()
        self.client._play_audio_remote.assert_not_called()
        self.assert_cleaned_up()

    def test_without_latency_compensation_both_receive_the_same_start_time(self):
        result = self.play()

        self.assertEqual(result.playback_mode, "dual")
        self.local.stdin.write.assert_called_once_with("START 1800000000\n")
        self.remote_stdin.write.assert_called_once_with("START 1800000000\n")
        self.clock.assert_called_once()

    def test_only_nx_online_plays_without_sync_preparation(self):
        self.client._connect_remote.side_effect = OSError("3588 SSH offline")

        result = self.play()

        self.assertEqual(result.active_outputs, ("nx",))
        self.assertEqual(result.playback_mode, "single_nx")
        self.assertEqual(result.unavailable_outputs, {"3588": "3588 SSH offline"})
        self.client._play_audio_local.assert_called_once_with(Path("alert.wav"), self.cancel, alert_mode=True)
        self.client._assert_synchronized_clocks.assert_not_called()
        self.client._prepare_sync_pcm.assert_not_called()
        self.popen.assert_not_called()

    def test_only_3588_online_plays_without_requiring_synchronized_clocks(self):
        self.client._local_audio_endpoint.side_effect = RuntimeError("NX offline")

        result = self.play()

        self.assertEqual(result.active_outputs, ("3588",))
        self.assertEqual(result.playback_mode, "single_3588")
        self.assertEqual(result.unavailable_outputs, {"nx": "NX offline"})
        self.client._play_audio_remote.assert_called_once_with(Path("alert.wav"), self.cancel, alert_mode=True)
        self.client._assert_synchronized_clocks.assert_not_called()
        self.client._prepare_sync_pcm.assert_not_called()
        self.remote.close.assert_called_once()
        self.popen.assert_not_called()

    def test_both_offline_report_both_reasons_without_starting_players(self):
        self.client._local_audio_endpoint.side_effect = RuntimeError("NX offline")
        self.client._remote_audio_endpoints.side_effect = RuntimeError("3588 offline")

        with self.assertRaisesRegex(RuntimeError, "nx=NX offline; 3588=3588 offline"):
            self.play()

        self.client._play_audio_local.assert_not_called()
        self.client._play_audio_remote.assert_not_called()
        self.client._prepare_sync_pcm.assert_not_called()
        self.remote.close.assert_called_once()
        self.assert_no_start()

    def test_clock_failure_uses_nx_without_scheduled_playback(self):
        self.client._assert_synchronized_clocks.side_effect = RuntimeError("clock offset exceeds limit")

        result = self.play()

        self.assertEqual(result.playback_mode, "single_nx")
        self.assertEqual(result.unavailable_outputs, {"3588": "clock offset exceeds limit"})
        self.client._play_audio_local.assert_called_once()
        self.client._prepare_sync_pcm.assert_not_called()
        self.remote.close.assert_called_once()
        self.assert_no_start()

    def test_nx_readiness_failure_still_starts_3588(self):
        self.local.stdout.readline.return_value = "ERROR ALSA open failed\n"
        self.local.returncode = 1

        result = self.play()

        self.assertEqual(result.playback_mode, "single_3588")
        self.assertEqual(result.active_outputs, ("3588",))
        self.assertEqual(result.unavailable_outputs, {"nx": "ERROR ALSA open failed"})
        self.local.stdin.write.assert_not_called()
        self.remote_stdin.write.assert_called_once_with("START 1800000000\n")
        self.assert_cleaned_up()

    def test_3588_readiness_failure_still_starts_nx(self):
        self.remote_stdout.readline.return_value = "ERROR ALSA open failed\n"

        result = self.play()

        self.assertEqual(result.playback_mode, "single_nx")
        self.assertEqual(result.active_outputs, ("nx",))
        self.assertEqual(result.unavailable_outputs, {"3588": "ERROR ALSA open failed"})
        self.local.stdin.write.assert_called_once_with("START 1800000000\n")
        self.remote_stdin.write.assert_not_called()
        self.client._stop_remote_playback.assert_called_once()
        self.assert_cleaned_up()

    def test_neither_ready_fails_without_sending_start(self):
        self.local.stdout.readline.return_value = "ERROR NX busy\n"
        self.remote_stdout.readline.return_value = "ERROR 3588 busy\n"

        with self.assertRaisesRegex(RuntimeError, "neither speaker became ready"):
            self.play()

        self.assert_no_start()
        self.assert_cleaned_up()

    def test_strict_mode_preserves_failure_when_only_one_speaker_is_ready(self):
        self.remote_stdout.readline.return_value = "ERROR 3588 busy\n"

        with self.assertRaisesRegex(RuntimeError, "dual-speaker readiness failed"):
            self.play(allow_single_fallback=False)

        self.assert_no_start()
        self.assert_cleaned_up()

    def test_strict_mode_closes_remote_when_nx_precheck_fails(self):
        self.client._local_audio_endpoint.side_effect = RuntimeError("NX offline")

        with self.assertRaisesRegex(RuntimeError, "nx=NX offline"):
            self.play(allow_single_fallback=False)

        self.remote.close.assert_called_once()
        self.client._play_audio_remote.assert_not_called()
        self.popen.assert_not_called()

    def test_playback_failure_reports_the_speaker_that_finished_successfully(self):
        self.remote_stdout.channel.recv_exit_status.return_value = 1
        self.remote_stderr.read.return_value = b"ALSA write failed"

        result = self.play()

        self.assertEqual(result.playback_mode, "single_nx")
        self.assertEqual(result.active_outputs, ("nx",))
        self.assertIn("ALSA write failed", result.unavailable_outputs["3588"])
        self.assert_cleaned_up()

    def test_cancellation_after_both_ready_does_not_send_start(self):
        def remote_ready():
            self.cancel.set()
            return "READY\n"

        def immediate_reader(*, target, args, **_kwargs):
            return SimpleNamespace(start=lambda: target(*args))

        self.remote_stdout.readline.side_effect = remote_ready
        with patch("bike_bot.audio_commands.threading.Thread", side_effect=immediate_reader):
            with self.assertRaises(PlaybackSuperseded):
                self.play()

        self.assert_no_start()
        self.assert_cleaned_up()

    def test_cancellation_during_single_output_precheck_closes_remote(self):
        self.client._local_audio_endpoint.side_effect = RuntimeError("NX offline")
        self.client._remote_audio_endpoints.side_effect = lambda _client: (
            self.cancel.set() or ("hw:CARD=Remote,DEV=0", "usb-sink")
        )

        with self.assertRaises(PlaybackSuperseded):
            self.play()

        self.remote.close.assert_called_once()
        self.client._play_audio_local.assert_not_called()
        self.client._play_audio_remote.assert_not_called()

    def test_already_cancelled_command_does_not_probe_or_start_players(self):
        self.cancel.set()

        with self.assertRaises(PlaybackSuperseded):
            self.play()

        self.client._connect_remote.assert_not_called()
        self.client._local_audio_endpoint.assert_not_called()
        self.popen.assert_not_called()
        self.assert_no_start()


if __name__ == "__main__":
    unittest.main()
