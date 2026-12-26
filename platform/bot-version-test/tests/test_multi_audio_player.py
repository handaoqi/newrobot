import io
import json
import sys
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from bike_bot import sync_audio_player


@pytest.mark.parametrize("available", [
    {"nx"}, {"3588"}, {"3588_bluetooth"}, {"nx", "3588"},
    {"nx", "3588_bluetooth"}, {"3588", "3588_bluetooth"},
    {"nx", "3588", "3588_bluetooth"}, set(),
])
def test_scheduled_player_reports_successful_outputs_and_closes_each_player(monkeypatch, capsys, available):
    closed = []
    starts = {}

    class Player:
        latency_ms = 200

        def __init__(self, device, _path):
            if device not in available:
                raise RuntimeError("output unavailable")
            self.device = device

        def play_at(self, target):
            starts[self.device] = target
            return target

        def close(self):
            closed.append(self.device)

    monkeypatch.setattr(sync_audio_player, "AlsaPlayer", Player)
    monkeypatch.setattr(sync_audio_player, "PulsePlayer", Player)
    monkeypatch.setattr(sys, "stdin", io.StringIO("START 1000000000\n"))
    outputs = [
        {"name": "nx", "backend": "alsa", "device": "nx"},
        {"name": "3588", "backend": "alsa", "device": "3588"},
        {"name": "3588_bluetooth", "backend": "pulse", "device": "3588_bluetooth", "latency_ms": 150},
    ]

    code = sync_audio_player.run_outputs(outputs, Path("unused.wav"))

    messages = capsys.readouterr().out.splitlines()
    ready = json.loads(messages[0].removeprefix("READY "))
    result = json.loads(messages[1].removeprefix("RESULT "))
    assert code == (0 if available else 1)
    assert set(ready["outputs"]) == set(result["outputs"]) == available
    assert set(result["errors"]) == {"nx", "3588", "3588_bluetooth"} - available
    assert set(closed) == available
    if "3588_bluetooth" in available:
        assert starts["3588_bluetooth"] == 800000000
    for name in available - {"3588_bluetooth"}:
        assert starts[name] == 1000000000
