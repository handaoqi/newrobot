import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from bike_bot.standby_audio import run


class StandbyAudioTests(unittest.TestCase):
    def test_worker_plays_commands_and_shuts_down_without_vision(self):
        stop = Mock()
        stop.is_set.side_effect = [False, True]
        client = Mock()
        client.poll_once.return_value = {"id": 1, "action": "play_audio"}
        run(stop, client)
        client.replace_command.assert_called_once_with(client.poll_once.return_value)
        client.shutdown.assert_called_once()
        stop.wait.assert_called_once_with(0.5)

    def test_transport_failure_is_retried_and_shutdown_remains_available(self):
        stop = Mock()
        stop.is_set.side_effect = [False, True]
        client = Mock()
        client.poll_once.side_effect = RuntimeError("offline")
        run(stop, client)
        client.shutdown.assert_called_once()
        stop.wait.assert_called_once_with(2)

    def test_systemd_prevents_the_standby_and_vision_consumers_from_running_together(self):
        unit = SRC_DIR.parents[0] / "systemd" / "roamerx-standby-audio.service"
        self.assertIn("Conflicts=roamerx-bike-bot.service", unit.read_text())
        self.assertIn("-m bike_bot.standby_audio", unit.read_text())
